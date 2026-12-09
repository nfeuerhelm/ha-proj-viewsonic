"""Sensor platform for ViewSonic projectors."""
from __future__ import annotations

from homeassistant.components.sensor import (  # type: ignore
    SensorDeviceClass,
    SensorEntity,
)
from homeassistant.const import EntityCategory  # type: ignore
from homeassistant.core import HomeAssistant  # type: ignore
from homeassistant.helpers.device_registry import DeviceInfo  # type: ignore
from homeassistant.helpers.entity_platform import AddEntitiesCallback  # type: ignore

from .const import DOMAIN
from .media_player import ViewSonicProjector
from .models import ViewSonicConfigEntry

# Raw projector power status -> sensor state
POWER_STATUS_MAP = {
    'off': 'off',
    'on': 'on',
    'pwr_warming': 'warming',
    'pwr_cooling': 'cooling',
}


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ViewSonicConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the projector power status sensor."""
    async_add_entities([ProjectorPowerStatusSensor(config_entry.runtime_data.projector)])


class ProjectorPowerStatusSensor(SensorEntity):
    """Raw power status reported by the projector, including warm-up and cool-down."""

    _attr_has_entity_name = True
    _attr_translation_key = "power_status"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = list(POWER_STATUS_MAP.values())
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False
    _attr_should_poll = False  # Updated by the projector after each poll

    def __init__(self, projector: ViewSonicProjector) -> None:
        """Initialize the sensor."""
        self._projector = projector
        self._attr_unique_id = f"{projector.unique_id}_power_status"
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, projector.unique_id)})

    @property
    def available(self) -> bool:
        """Unavailable whenever the projector is."""
        return self._projector.available

    @property
    def native_value(self) -> str | None:
        """Return the current power status."""
        return POWER_STATUS_MAP.get(self._projector.power_status)

    async def async_added_to_hass(self) -> None:
        """Follow projector updates."""
        self.async_on_remove(
            self._projector.async_add_update_listener(self.async_write_ha_state)
        )
