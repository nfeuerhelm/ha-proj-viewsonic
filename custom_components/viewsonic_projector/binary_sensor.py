"""Binary sensor platform for ViewSonic projectors."""
from __future__ import annotations

from homeassistant.components.binary_sensor import (  # type: ignore
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.config_entries import ConfigEntry  # type: ignore
from homeassistant.const import EntityCategory  # type: ignore
from homeassistant.core import HomeAssistant  # type: ignore
from homeassistant.helpers.device_registry import DeviceInfo  # type: ignore
from homeassistant.helpers.entity_platform import AddEntitiesCallback  # type: ignore

from .const import DOMAIN


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the projector connection binary sensor."""
    projector = hass.data[DOMAIN][config_entry.entry_id]["projector"]
    connection = ProjectorConnectionSensor(projector)
    hass.data[DOMAIN][config_entry.entry_id]["connection"] = connection
    async_add_entities([connection], True)


class ProjectorConnectionSensor(BinarySensorEntity):
    """Binary sensor to indicate projector connection status."""

    _attr_has_entity_name = True
    _attr_name = "Connection"
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, projector) -> None:
        """Initialize the sensor."""
        self._projector = projector
        self._attr_unique_id = f"{projector.unique_id}_connection"
        # Attach to the same device as the media player
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, projector.unique_id)})
        self._attr_is_on = None

    async def async_update(self) -> None:
        """Update the connection status from the projector."""
        self._attr_is_on = self._projector.is_connected
