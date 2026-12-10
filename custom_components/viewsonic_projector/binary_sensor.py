"""Binary sensor platform for ViewSonic projectors."""
from __future__ import annotations

from homeassistant.components.binary_sensor import (  # type: ignore
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.const import EntityCategory  # type: ignore
from homeassistant.core import HomeAssistant  # type: ignore
from homeassistant.helpers.device_registry import DeviceInfo  # type: ignore
from homeassistant.helpers.entity_platform import AddEntitiesCallback  # type: ignore

from .const import DOMAIN
from .media_player import ViewSonicProjector
from .models import ViewSonicConfigEntry


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ViewSonicConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the projector connection binary sensor."""
    async_add_entities([ProjectorConnectionSensor(config_entry.runtime_data.projector)])


class ProjectorConnectionSensor(BinarySensorEntity):
    """Binary sensor to indicate projector connection status."""

    _attr_has_entity_name = True
    _attr_translation_key = "connection"
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_should_poll = False  # Updated by the projector after each poll

    def __init__(self, projector: ViewSonicProjector) -> None:
        """Initialize the sensor."""
        self._projector = projector
        self._attr_unique_id = f"{projector.unique_id}_connection"
        # Attach to the same device as the media player
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, projector.unique_id)})

    @property
    def is_on(self) -> bool:
        """Return True while the projector's socket is connected."""
        return self._projector.is_connected

    async def async_added_to_hass(self) -> None:
        """Follow projector updates."""
        self.async_on_remove(
            self._projector.async_add_update_listener(self.async_write_ha_state)
        )
