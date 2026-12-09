"""ViewSonic Projector Integration."""
from __future__ import annotations

import logging

from homeassistant.const import Platform  # type: ignore
from homeassistant.core import HomeAssistant  # type: ignore

from .media_player import ViewSonicProjector
from .models import ViewSonicConfigEntry, ViewSonicData

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [Platform.MEDIA_PLAYER, Platform.BINARY_SENSOR, Platform.SENSOR]


async def async_setup_entry(hass: HomeAssistant, config_entry: ViewSonicConfigEntry) -> bool:
    """Set up ViewSonic Projector from a config entry."""
    _LOGGER.debug('Entry ID: %s', config_entry.entry_id)
    # Create the projector before forwarding platforms so every platform can rely on it
    # regardless of the order the platforms are set up in.
    config_entry.runtime_data = ViewSonicData(projector=ViewSonicProjector(hass, config_entry))

    await hass.config_entries.async_forward_entry_setups(config_entry, PLATFORMS)

    # Reload when options change so the new host/model/polling settings take effect
    config_entry.async_on_unload(config_entry.add_update_listener(_async_update_listener))
    return True


async def _async_update_listener(hass: HomeAssistant, config_entry: ViewSonicConfigEntry) -> None:
    """Reload the entry after its options are updated."""
    await hass.config_entries.async_reload(config_entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, config_entry: ViewSonicConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(config_entry, PLATFORMS)
