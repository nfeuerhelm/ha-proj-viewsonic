"""Media player platform for ViewSonic projectors."""
from __future__ import annotations

import asyncio
import itertools
import logging
import time
from collections.abc import Callable
from datetime import datetime, timedelta

from homeassistant.components.media_player import (
    MediaPlayerEntity,
    MediaPlayerEntityFeature,
    MediaPlayerState,
)
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import async_track_time_interval

from .api import ViewSonicClient, bytes_to_readable_string
from .const import (
    CMD_LIST,
    CONF_HOST,
    CONF_MODEL,
    CONF_NAME,
    CONF_REDUCE_TRAFFIC,
    DEFAULT_MODEL,
    DEFAULT_PORT,
    DISABLED_REPLY,
    DOMAIN,
    INTERVALS,
    POWER_STATES,
    PROJECTOR_MODELS,
    SOURCE_STATES,
)
from .models import ViewSonicConfigEntry

_LOGGER = logging.getLogger(__name__)

# How long to trust an optimistic on/off before accepting the projector's reported power state
STATE_CHANGE_GRACE = 60.0

# Replies carrying a value start with this type byte; the value is at byte 7
VALUE_REPLY_TYPE = 0x05
VALUE_INDEX = 7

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
    # Icons per state come from icons.json
    _attr_translation_key = "projector"
    # Polling is driven by our own interval timer (see async_added_to_hass)
    _attr_should_poll = False
    _attr_supported_features = (
        MediaPlayerEntityFeature.TURN_ON
        | MediaPlayerEntityFeature.TURN_OFF
        | MediaPlayerEntityFeature.VOLUME_SET
        | MediaPlayerEntityFeature.VOLUME_MUTE
        | MediaPlayerEntityFeature.SELECT_SOURCE
    )

    def __init__(self, config_entry: ViewSonicConfigEntry) -> None:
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

        self._client = ViewSonicClient(self._host, DEFAULT_PORT, INTERVALS["timeout"])
        self._polling = False
        # Start one short of the threshold so a projector that's unreachable at startup
        # goes unavailable on the first failed poll instead of the third
        self._failed_polls = UNAVAILABLE_AFTER_FAILED_POLLS - 1

        self._state_change: str | None = None
        self._state_change_start: float | None = None
        # Last power status reported by the projector (off/on/pwr_warming/pwr_cooling)
        self._power_status: str | None = None
        # Callbacks run after each poll (used by entities that mirror projector data)
        self._update_listeners: list[Callable[[], None]] = []

        # Reduce-traffic mode queries one of these per poll, in turn
        self._round_robin_updates = itertools.cycle(
            (self.async_update_volume, self.async_update_mute, self.async_update_source)
        )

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
        return self._client.is_connected

    async def async_added_to_hass(self) -> None:
        """Start the polling timer once the entity is registered."""
        interval = INTERVALS["slow_update"] if self._reduce_traffic else INTERVALS["update"]
        self.async_on_remove(
            async_track_time_interval(self.hass, self._async_poll, timedelta(seconds=interval))
        )
        # The first update ran just before this; sensors added before it still show their
        # pre-connection state, so refresh them now rather than at the first poll
        self._async_notify_listeners()

    @callback
    def _async_notify_listeners(self) -> None:
        """Let the sensors that mirror projector data write their state."""
        for update_callback in list(self._update_listeners):
            update_callback()

    async def async_will_remove_from_hass(self) -> None:
        """Close the persistent connection when removing the entity."""
        self._client.close()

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
        response = await self._client.async_send(command)
        if response is None:
            raise HomeAssistantError(f'Failed to {action}: projector at {self._host} did not respond')
        if response == DISABLED_REPLY:
            raise HomeAssistantError(f'Cannot {action}: the function is currently disabled on the projector')

    async def _async_poll(self, now: datetime | None = None) -> None:
        """Timer callback: refresh state and push it to HA."""
        if self._polling:
            # Previous poll still running (e.g. projector unreachable); don't pile up
            return
        self._polling = True
        try:
            await self.async_update()
            if self._client.closed:
                return
            self.async_write_ha_state()
            self._async_notify_listeners()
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
                await next(self._round_robin_updates)()
            else:
                await asyncio.sleep(INTERVALS['command'])
                await self.async_update_volume()
                await asyncio.sleep(INTERVALS['command'])
                await self.async_update_mute()
                await asyncio.sleep(INTERVALS['command'])
                await self.async_update_source()

    async def _async_query_value(self, command: bytes, what: str) -> tuple[bool, int | None]:
        """Send a query and return (got_reply, value). See _parse_value."""
        response = await self._client.async_send(command)
        if response is None:
            return False, None
        return self._parse_value(response, what)

    @staticmethod
    def _parse_value(response: bytes, what: str) -> tuple[bool, int | None]:
        """Return (got_reply, value) for a query reply.

        value is None when the projector reports the function as disabled (e.g. no input).
        got_reply is False when the reply isn't usable, so the caller keeps its last value.
        """
        if len(response) > VALUE_INDEX and response[0] == VALUE_REPLY_TYPE:
            return True, response[VALUE_INDEX]
        if response == DISABLED_REPLY:
            return True, None
        _LOGGER.warning('Unexpected %s response: %s', what, bytes_to_readable_string(response))
        return False, None

    async def async_update_source(self) -> None:
        got_reply, value = await self._async_query_value(CMD_LIST['src?'], 'source')
        if not got_reply:
            return
        if value is not None and value not in SOURCE_STATES:
            _LOGGER.warning('Unknown source code: %s', value)
            return
        self._attr_source = None if value is None else SOURCE_STATES[value]

    async def async_update_mute(self) -> None:
        got_reply, value = await self._async_query_value(CMD_LIST['mute?'], 'mute')
        if got_reply:
            self._attr_is_volume_muted = None if value is None else bool(value)

    async def async_update_volume(self) -> None:
        got_reply, value = await self._async_query_value(CMD_LIST['volume?'], 'volume')
        if got_reply:
            # Clamp in case a model reports a wider range than 0-20
            self._attr_volume_level = None if value is None else min(value, self._max_vol) / self._max_vol

    async def async_update_power(self) -> None:
        pwr_status = await self._client.async_send(CMD_LIST['pwr?'])
        # The power query runs on every poll, so it decides availability
        if pwr_status is None:
            self._failed_polls += 1
            if self._failed_polls >= UNAVAILABLE_AFTER_FAILED_POLLS:
                self._set_available(False)
            return
        # Any reply means the projector is reachable, even one we can't use
        self._failed_polls = 0
        self._set_available(True)
        got_reply, value = self._parse_value(pwr_status, 'power')
        if not got_reply or value is None:
            return
        power_status = POWER_STATES.get(value)
        if power_status is None:
            _LOGGER.warning('Unknown power status code: %s', value)
            return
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
