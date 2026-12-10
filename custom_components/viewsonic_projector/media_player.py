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
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError  # type: ignore
from homeassistant.helpers.device_registry import DeviceInfo  # type: ignore
from homeassistant.helpers.entity_platform import AddEntitiesCallback  # type: ignore
from homeassistant.helpers.event import async_track_time_interval  # type: ignore

from .const import (
    CMD_LIST,
    CONF_HOST,
    CONF_MODEL,
    CONF_NAME,
    CONF_REDUCE_TRAFFIC,
    DEFAULT_MODEL,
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

# Every packet is: type, 0x14, 0x00, payload length (2 bytes, little-endian), payload, checksum
PACKET_HEADER_LEN = 5
PACKET_MARKER = 0x14
MAX_PAYLOAD_LEN = 64

# Consecutive failed power polls before the entity is marked unavailable (rides out a single timeout)
UNAVAILABLE_AFTER_FAILED_POLLS = 3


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
        # Options (set via "Configure") override the values from initial setup
        settings = {**config_entry.data, **config_entry.options}
        self._host: str = settings[CONF_HOST]
        self._model: str = settings.get(CONF_MODEL, DEFAULT_MODEL)
        self._reduce_traffic: bool = settings.get(CONF_REDUCE_TRAFFIC, False)

        # Keep the unique ID tied to the host from initial setup so that changing the
        # host in options doesn't orphan the existing entities and device.
        original_host: str = config_entry.data[CONF_HOST]
        self._attr_unique_id = f"viewsonic_{original_host.replace('.', '_')}"
        self._attr_state = None  # unknown until the first poll
        self._attr_volume_level = None
        self._attr_is_volume_muted = None
        self._attr_source = None
        if self._model not in PROJECTOR_MODELS:
            _LOGGER.warning("Unknown projector model '%s'; showing all sources", self._model)
        self._attr_source_list = PROJECTOR_MODELS.get(self._model, PROJECTOR_MODELS[DEFAULT_MODEL])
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
        self._io_lock = asyncio.Lock()
        self._polling = False
        # Set once the entity is being removed; stops in-flight polls from reconnecting
        self._closing = False
        # Start one short of the threshold so a projector that's unreachable at startup
        # goes unavailable on the first failed poll instead of the third
        self._failed_polls = UNAVAILABLE_AFTER_FAILED_POLLS - 1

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
        self._closing = True
        self._disconnect()

    async def async_turn_on(self) -> None:
        await self._async_control(CMD_LIST['pwr_on'], 'turn on')
        self._attr_state = MediaPlayerState.ON
        self._state_change = 'on'
        self._state_change_start = time.time()
        self.async_write_ha_state()

    async def async_turn_off(self) -> None:
        await self._async_control(CMD_LIST['pwr_off'], 'turn off')
        self._attr_state = MediaPlayerState.OFF
        self._state_change = 'off'
        self._state_change_start = time.time()
        self.async_write_ha_state()

    async def async_set_volume_level(self, volume: float) -> None:
        """Set volume level (0..1)."""
        cmd_vol = round(volume * self._max_vol)
        cmd_string = CMD_LIST['vol_set'] + bytes([cmd_vol, (cmd_vol + 137) & 0xFF])
        await self._async_control(cmd_string, 'set volume')
        self._attr_volume_level = cmd_vol / self._max_vol
        self.async_write_ha_state()

    async def async_mute_volume(self, mute: bool) -> None:
        await self._async_control(CMD_LIST['mute_on' if mute else 'mute_off'], 'mute' if mute else 'unmute')
        self._attr_is_volume_muted = mute
        self.async_write_ha_state()

    async def async_select_source(self, source: str) -> None:
        # HA doesn't check the requested source against source_list
        if source not in (self.source_list or []):
            raise ServiceValidationError(
                f"Unknown source '{source}'. Valid sources: {', '.join(self.source_list or [])}"
            )
        await self._async_control(CMD_LIST[f'src_{source}'], f'select source {source}')
        self._attr_source = source
        self.async_write_ha_state()

    async def _async_control(self, command: bytes, action: str) -> None:
        """Send a control command; raise if the projector didn't accept it.

        Raising stops the caller before it updates the entity's state optimistically.
        """
        response = await self._send_command(command)
        if response is None:
            raise HomeAssistantError(f'Failed to {action}: projector at {self._host} did not respond')
        if self._process_response(response) == 'cmd_unavailable':
            # Per the protocol spec, this reply means the function is currently disabled
            # (greyed out in the projector's own menu), e.g. no input or warming up/cooling down
            raise HomeAssistantError(f'Cannot {action}: the function is currently disabled on the projector')

    async def _async_poll(self, now: datetime | None = None) -> None:
        """Timer callback: refresh state and push it to HA."""
        if self._polling:
            # Previous poll still running (e.g. projector unreachable); don't pile up
            return
        self._polling = True
        try:
            await self.async_update()
            if self._closing:
                return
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
        # The power query runs on every poll, so it decides availability
        if pwr_status is None:
            self._failed_polls += 1
            if self._failed_polls >= UNAVAILABLE_AFTER_FAILED_POLLS:
                self._set_available(False)
            return
        self._failed_polls = 0
        self._set_available(True)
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

    def _set_available(self, available: bool) -> None:
        """Update availability, logging only when it changes."""
        if available == self._attr_available:
            return
        if available:
            _LOGGER.info('Projector at %s is available again', self._host)
        else:
            _LOGGER.warning('Projector at %s is unavailable', self._host)
        self._attr_available = available

    def _in_grace_period(self, pending: str) -> bool:
        """True if we recently requested `pending` and should ignore a contradicting report."""
        return (
            self._state_change == pending
            and self._state_change_start is not None
            and (time.time() - self._state_change_start) < STATE_CHANGE_GRACE
        )

    async def _connect(self) -> None:
        """Ensure a persistent connection to the projector."""
        if self._sock is not None or self._closing:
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
            _LOGGER.debug('Failed to connect to projector: %s', e)
            self._sock = None
            self._connection_est = None

    def _disconnect(self) -> None:
        if self._sock is not None:
            try:
                # shutdown() wakes a recv() blocked in the executor; close() alone may not
                self._sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                self._sock.close()
            except OSError:
                pass
        self._sock = None
        self._connection_est = None

    @staticmethod
    def _recv_exact(sock: socket.socket, size: int) -> bytes:
        """Blocking read of exactly `size` bytes; run in the executor."""
        data = b''
        while len(data) < size:
            chunk = sock.recv(size - len(data))
            if not chunk:
                raise ConnectionError('Connection closed by projector')
            data += chunk
        return data

    @classmethod
    def _send_recv(cls, sock: socket.socket, command: bytes) -> bytes:
        """Blocking send, then read one complete response packet; run in the executor."""
        sock.sendall(command)
        header = cls._recv_exact(sock, PACKET_HEADER_LEN)
        payload_len = int.from_bytes(header[3:5], 'little')
        if header[1] != PACKET_MARKER or payload_len > MAX_PAYLOAD_LEN:
            # Not the start of a packet; the stream is out of sync
            raise ConnectionError(f'Malformed response header: {cls._bytes_to_readable_string(header)}')
        packet = header + cls._recv_exact(sock, payload_len + 1)  # payload + checksum
        # Checksum is the low byte of the sum of every byte except the first and the checksum itself
        if sum(packet[1:-1]) & 0xFF != packet[-1]:
            raise ConnectionError(f'Bad checksum in response: {cls._bytes_to_readable_string(packet)}')
        return packet

    async def _send_command(self, command: bytes) -> bytes | None:
        """Send a command using the persistent connection."""
        async with self._io_lock:
            await self._connect()
            if self._sock is None:
                return None

            try:
                response = await self.hass.async_add_executor_job(self._send_recv, self._sock, command)
            except TimeoutError:
                # Reconnect so a late reply to this command can't be read as the reply to the next one
                _LOGGER.warning('Command (%s) timed out; reconnecting', self._bytes_to_readable_string(command))
                self._disconnect()
                return None
            except OSError as e:
                if not self._closing:
                    _LOGGER.error('Socket error on command (%s): %s', self._bytes_to_readable_string(command), e)
                self._disconnect()
                return None

            return response

    def _process_response(self, response: bytes) -> str | bool:
        return STATUS_LIST.get(response, False)

    @staticmethod
    def _bytes_to_readable_string(data: bytes | None) -> str:
        if data is None:
            return ''
        return ' '.join(format(d, '#04x') for d in data)
