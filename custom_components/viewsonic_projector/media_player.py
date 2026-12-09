"""Media player platform for ViewSonic projectors."""
from __future__ import annotations

import asyncio
import logging
import socket
import time
from collections.abc import Callable
from datetime import datetime, timedelta
from functools import partial

from homeassistant.components.media_player import (  # type: ignore
    MediaPlayerEntity,
    MediaPlayerEntityFeature,
    MediaPlayerState,
)
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback  # type: ignore
from homeassistant.helpers.device_registry import DeviceInfo  # type: ignore
from homeassistant.helpers.entity_platform import AddEntitiesCallback  # type: ignore
from homeassistant.helpers.event import async_track_time_interval  # type: ignore

from .const import (
    CMD_LIST,
    CONF_HOST,
    CONF_NAME,
    DEFAULT_PORT,
    DOMAIN,
    INTERVALS,
    PROJECTOR_MODELS,
    SOURCE_STATES,
    STATUS_LIST,
)
from .models import ViewSonicConfigEntry

_LOGGER = logging.getLogger(__name__)

# How long to trust an optimistic on/off before accepting the projector's reported power state
STATE_CHANGE_GRACE = 60.0


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ViewSonicConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the ViewSonic projector media player."""
    async_add_entities([config_entry.runtime_data.projector], True)


class ViewSonicProjector(MediaPlayerEntity):
    """Representation of a ViewSonic projector controlled over LAN."""

    # Entity takes the device's name (e.g. "ViewSonic Projector")
    _attr_has_entity_name = True
    _attr_name = None
    # Polling is driven by our own interval timer (see async_added_to_hass)
    _attr_should_poll = False
    _attr_supported_features = (
        MediaPlayerEntityFeature.TURN_ON
        | MediaPlayerEntityFeature.TURN_OFF
        | MediaPlayerEntityFeature.VOLUME_SET
        | MediaPlayerEntityFeature.VOLUME_MUTE
        | MediaPlayerEntityFeature.SELECT_SOURCE
    )

    def __init__(self, hass: HomeAssistant, config_entry: ViewSonicConfigEntry) -> None:
        self.hass = hass
        self._config_entry = config_entry
        # Options (set via "Configure") override the values from initial setup
        settings = {**config_entry.data, **config_entry.options}
        self._host: str = settings[CONF_HOST]
        self._model: str = settings.get("model", "unknown")
        self._reduce_traffic: bool = settings.get("reduce traffic", False)

        # Keep the unique ID tied to the host from initial setup so that changing the
        # host in options doesn't orphan the existing entities and device.
        original_host: str = config_entry.data[CONF_HOST]
        self._attr_unique_id = f"viewsonic_{original_host.replace('.', '_')}"
        self._attr_state = None  # unknown until the first poll
        self._attr_volume_level = None
        self._attr_is_volume_muted = None
        self._attr_source = None
        self._attr_source_list = PROJECTOR_MODELS[self._model]
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, self._attr_unique_id)},
            name=config_entry.data.get(CONF_NAME, "ViewSonic Projector"),
            manufacturer="ViewSonic",
            model=self._model,
        )

        self._max_vol = 20
        self._attr_volume_step = 1 / self._max_vol

        self._sock: socket.socket | None = None
        self._connection_est: float | None = None
        self._timeouts = 0
        self._max_timeouts = 5
        self._io_lock = asyncio.Lock()
        self._polling = False

        self._state_change: str | None = None
        self._state_change_start: float | None = None
        # Last power status reported by the projector (off/on/pwr_warming/pwr_cooling)
        self._power_status: str | None = None
        # Callbacks run after each poll (used by entities that mirror projector data)
        self._update_listeners: list[Callable[[], None]] = []

        self._round_robin = 0

    @property
    def icon(self) -> str:
        """Return a custom icon based on power state."""
        if self._attr_state == MediaPlayerState.ON:
            return "mdi:projector"
        return "mdi:projector-off"

    @property
    def power_status(self) -> str | None:
        """Last raw power status reported by the projector."""
        return self._power_status

    @callback
    def async_add_update_listener(self, update_callback: Callable[[], None]) -> CALLBACK_TYPE:
        """Register a callback to run after each poll. Returns an unsubscribe function."""
        self._update_listeners.append(update_callback)

        @callback
        def remove() -> None:
            self._update_listeners.remove(update_callback)

        return remove

    @property
    def is_connected(self) -> bool:
        """Return True if the socket connection is active."""
        return self._sock is not None and self._connection_est is not None

    @property
    def round_robin(self) -> int:
        _max = 2

        rtn = self._round_robin

        self._round_robin += 1
        if self._round_robin > _max:
            self._round_robin = 0

        return rtn

    async def async_added_to_hass(self) -> None:
        """Start the polling timer once the entity is registered."""
        interval = INTERVALS["slow_update"] if self._reduce_traffic else INTERVALS["update"]
        self.async_on_remove(
            async_track_time_interval(self.hass, self._async_poll, timedelta(seconds=interval))
        )

    async def async_will_remove_from_hass(self) -> None:
        """Close the persistent connection when removing the entity."""
        self._disconnect()

    async def async_turn_on(self) -> None:
        await self._send_command(CMD_LIST['pwr_on'])
        self._attr_state = MediaPlayerState.ON
        self._state_change = 'on'
        self._state_change_start = time.time()
        self.async_write_ha_state()

    async def async_turn_off(self) -> None:
        await self._send_command(CMD_LIST['pwr_off'])
        self._attr_state = MediaPlayerState.OFF
        self._state_change = 'off'
        self._state_change_start = time.time()
        self.async_write_ha_state()

    async def async_set_volume_level(self, volume: float) -> None:
        """Set volume level (0..1)."""
        cmd_vol = round(volume * self._max_vol)
        cmd_string = CMD_LIST['vol_set'] + bytes([cmd_vol, (cmd_vol + 137) & 0xFF])
        await self._send_command(cmd_string)
        self._attr_volume_level = cmd_vol / self._max_vol
        self.async_write_ha_state()

    async def async_mute_volume(self, mute: bool) -> None:
        await self._send_command(CMD_LIST['mute_on' if mute else 'mute_off'])
        self._attr_is_volume_muted = mute
        self.async_write_ha_state()

    async def async_select_source(self, source: str) -> None:
        await self._send_command(CMD_LIST[f'src_{source}'])
        self._attr_source = source
        self.async_write_ha_state()

    async def _async_poll(self, now: datetime | None = None) -> None:
        """Timer callback: refresh state and push it to HA."""
        if self._polling:
            # Previous poll still running (e.g. projector unreachable); don't pile up
            return
        self._polling = True
        try:
            await self.async_update()
            self.async_write_ha_state()
            for update_callback in list(self._update_listeners):
                update_callback()
        finally:
            self._polling = False

    async def async_update(self) -> None:
        """Poll the projector for updates."""
        _LOGGER.debug("Running Async Update...")
        await self.async_update_power()

        # Only query volume/mute/source once the projector reports fully on.
        if self._power_status == 'on':
            _LOGGER.debug("Media Player On")
            if self._reduce_traffic:
                await asyncio.sleep(INTERVALS['slow_command'])
                match self.round_robin:
                    case 0:
                        await self.async_update_volume()
                    case 1:
                        await self.async_update_mute()
                    case 2:
                        await self.async_update_source()
            else:
                await asyncio.sleep(INTERVALS['command'])
                await self.async_update_volume()
                await asyncio.sleep(INTERVALS['command'])
                await self.async_update_mute()
                await asyncio.sleep(INTERVALS['command'])
                await self.async_update_source()

        # Update connection binary sensor
        connection = self._config_entry.runtime_data.connection
        if connection is not None:
            await connection.async_update()

    async def async_update_source(self) -> None:
        source_status = await self._send_command(CMD_LIST['src?'])
        if source_status:
            try:
                self._attr_source = SOURCE_STATES[source_status[7]]
            except IndexError:
                if self._process_response(source_status):
                    self._attr_source = None
                else:
                    _LOGGER.warning('Source status not found in response. Response: %s', self._bytes_to_readable_string(source_status))
            except KeyError:
                _LOGGER.warning('Source status not matched. Status: %s', self._bytes_to_readable_string(source_status))

    async def async_update_mute(self) -> None:
        mute_status = await self._send_command(CMD_LIST['mute?'])
        if mute_status:
            mute_output = self._process_response(mute_status)
            if mute_output:
                match mute_output:
                    case 'off':
                        self._attr_is_volume_muted = False
                    case 'on':
                        self._attr_is_volume_muted = True
            else:
                _LOGGER.warning('Unknown mute status. Response: %s', self._bytes_to_readable_string(mute_status))

    async def async_update_volume(self) -> None:
        vol_status = await self._send_command(CMD_LIST['volume?'])
        if vol_status:
            try:
                self._attr_volume_level = vol_status[7] / self._max_vol
            except IndexError:
                if self._process_response(vol_status):
                    self._attr_volume_level = None
                else:
                    _LOGGER.warning('Volume status not found in response. Response: %s', self._bytes_to_readable_string(vol_status))

    async def async_update_power(self) -> None:
        pwr_status = await self._send_command(CMD_LIST['pwr?'])
        if not pwr_status:
            return
        power_status = self._process_response(pwr_status)
        if power_status in ('off', 'on', 'pwr_warming', 'pwr_cooling'):
            self._power_status = power_status
        match power_status:
            # Cooling down is on its way off; warming up is on its way on
            case 'off' | 'pwr_cooling':
                if not self._in_grace_period('on'):
                    self._attr_state = MediaPlayerState.OFF
                    self._state_change = None
                    self._state_change_start = None
            case 'on' | 'pwr_warming':
                if not self._in_grace_period('off'):
                    self._attr_state = MediaPlayerState.ON
                    self._state_change = None
                    self._state_change_start = None

    def _in_grace_period(self, pending: str) -> bool:
        """True if we recently requested `pending` and should ignore a contradicting report."""
        return (
            self._state_change == pending
            and self._state_change_start is not None
            and (time.time() - self._state_change_start) < STATE_CHANGE_GRACE
        )

    async def _connect(self) -> None:
        """Ensure a persistent connection to the projector."""
        if self._sock is not None:
            return
        try:
            self._sock = await self.hass.async_add_executor_job(
                partial(
                    socket.create_connection,
                    (self._host, DEFAULT_PORT),
                    timeout=INTERVALS["timeout"],
                )
            )
            self._connection_est = time.time()
        except OSError as e:
            _LOGGER.error('Failed to connect to projector: %s', e)
            self._sock = None
            self._connection_est = None

    def _disconnect(self) -> None:
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
        self._sock = None
        self._connection_est = None

    @staticmethod
    def _send_recv(sock: socket.socket, command: bytes) -> bytes:
        """Blocking send/receive; run in the executor."""
        sock.sendall(command)
        return sock.recv(1024)

    async def _send_command(self, command: bytes) -> bytes | None:
        """Send a command using the persistent connection."""
        async with self._io_lock:
            await self._connect()
            if self._sock is None:
                return None

            try:
                response = await self.hass.async_add_executor_job(self._send_recv, self._sock, command)
            except TimeoutError:
                _LOGGER.warning('Command (%s) timed out', self._bytes_to_readable_string(command))
                self._timeouts += 1
                if self._timeouts > self._max_timeouts:
                    _LOGGER.error('Maximum timeouts encountered. Reestablishing connection.')
                    self._disconnect()
                return None
            except OSError as e:
                _LOGGER.error('Socket error on command (%s): %s', self._bytes_to_readable_string(command), e)
                self._disconnect()
                return None

            self._timeouts = 0
            return response

    def _process_response(self, response: bytes) -> str | bool:
        return STATUS_LIST.get(response, False)

    @staticmethod
    def _bytes_to_readable_string(data: bytes | None) -> str:
        if data is None:
            return ''
        return ' '.join(format(d, '#04x') for d in data)
