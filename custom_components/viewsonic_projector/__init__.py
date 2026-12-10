"""ViewSonic Projector Integration."""
from __future__ import annotations

import logging

from homeassistant.const import Platform  # type: ignore
from homeassistant.core import HomeAssistant  # type: ignore

from .const import CONF_HOST, CONF_REDUCE_TRAFFIC, DOMAIN
from .media_player import ViewSonicProjector
from .models import ViewSonicConfigEntry, ViewSonicData

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [Platform.MEDIA_PLAYER, Platform.BINARY_SENSOR, Platform.SENSOR]


async def async_setup_entry(hass: HomeAssistant, config_entry: ViewSonicConfigEntry) -> bool:
    """Set up ViewSonic Projector from a config entry."""
    _LOGGER.debug('Entry ID: %s', config_entry.entry_id)
    _async_sync_unique_id(hass, config_entry)
    # Create the projector before forwarding platforms so every platform can rely on it
    # regardless of the order the platforms are set up in.
    config_entry.runtime_data = ViewSonicData(projector=ViewSonicProjector(hass, config_entry))

    await hass.config_entries.async_forward_entry_setups(config_entry, PLATFORMS)

    # Reload when options change so the new host/model/polling settings take effect
    config_entry.async_on_unload(config_entry.add_update_listener(_async_update_listener))
    return True


def _async_sync_unique_id(hass: HomeAssistant, config_entry: ViewSonicConfigEntry) -> None:
    """Keep the entry's unique ID on the projector's current host.

    The host can change in options, and entries created before unique IDs were set have none.
    Runs before the update listener is added, so it doesn't trigger a reload.
    Entity and device IDs stay on the original host and are not affected.
    """
    host = {**config_entry.data, **config_entry.options}[CONF_HOST]
    if config_entry.unique_id == host:
        return
    if any(
        entry.unique_id == host
        for entry in hass.config_entries.async_entries(DOMAIN)
        if entry.entry_id != config_entry.entry_id
    ):
        _LOGGER.warning('Another ViewSonic entry already uses host %s', host)
        return
    hass.config_entries.async_update_entry(config_entry, unique_id=host)


async def async_migrate_entry(hass: HomeAssistant, config_entry: ViewSonicConfigEntry) -> bool:
    """Migrate old config entries."""
    if config_entry.version > 1:
        # Downgraded from a future version we can't read
        return False

    if config_entry.minor_version < 2:
        # 1.2: "reduce traffic" key renamed to "reduce_traffic"
        def rename(values):
            values = dict(values)
            if "reduce traffic" in values:
                values[CONF_REDUCE_TRAFFIC] = values.pop("reduce traffic")
            return values

        hass.config_entries.async_update_entry(
            config_entry,
            data=rename(config_entry.data),
            options=rename(config_entry.options),
            minor_version=2,
        )
        _LOGGER.debug('Migrated entry %s to version 1.2', config_entry.entry_id)

    return True


async def _async_update_listener(hass: HomeAssistant, config_entry: ViewSonicConfigEntry) -> None:
    """Reload the entry after its options are updated."""
    await hass.config_entries.async_reload(config_entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, config_entry: ViewSonicConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(config_entry, PLATFORMS)
