"""Tests for the diagnostic entities: Connection (binary sensor) and Power status (sensor)."""

from __future__ import annotations

import pytest
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity import EntityCategory

from mock_projector import MockProjector

from .conftest import CONNECTION_SENSOR, POWER_SENSOR, poll, setup_entry


async def test_connection_sensor(hass: HomeAssistant, projector: MockProjector) -> None:
    await setup_entry(hass)
    entry = er.async_get(hass).async_get(CONNECTION_SENSOR)
    assert entry.entity_category is EntityCategory.DIAGNOSTIC
    assert hass.states.get(CONNECTION_SENSOR).attributes["friendly_name"] == "Test Projector Connection"
    # Connected straight after setup, not only after the first poll
    assert hass.states.get(CONNECTION_SENSOR).state == STATE_ON

    await projector.stop()
    await poll(hass)
    # Follows the socket immediately, unlike the media player's availability
    assert hass.states.get(CONNECTION_SENSOR).state == STATE_OFF

    await projector.start()
    await poll(hass)
    assert hass.states.get(CONNECTION_SENSOR).state == STATE_ON


async def test_connection_sensor_when_unreachable_at_setup(hass: HomeAssistant, projector: MockProjector) -> None:
    await projector.stop()
    await setup_entry(hass)
    assert hass.states.get(CONNECTION_SENSOR).state == STATE_OFF


async def test_power_sensor_disabled_by_default(hass: HomeAssistant, projector: MockProjector) -> None:
    await setup_entry(hass)
    entry = er.async_get(hass).async_get(POWER_SENSOR)
    assert entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION
    assert hass.states.get(POWER_SENSOR) is None


@pytest.mark.usefixtures("enable_all_entities")
@pytest.mark.parametrize("power", ["off", "on", "warming", "cooling"])
async def test_power_sensor_states(hass: HomeAssistant, projector: MockProjector, power: str) -> None:
    await setup_entry(hass)
    projector.power = power
    await poll(hass)
    state = hass.states.get(POWER_SENSOR)
    assert state.state == power
    assert state.attributes["options"] == ["off", "on", "warming", "cooling"]


@pytest.mark.usefixtures("enable_all_entities")
async def test_power_sensor_name_and_availability(hass: HomeAssistant, projector: MockProjector) -> None:
    await setup_entry(hass)
    assert hass.states.get(POWER_SENSOR).attributes["friendly_name"] == "Test Projector Power status"

    await projector.stop()
    await poll(hass, 3)
    assert hass.states.get(POWER_SENSOR).state == STATE_UNAVAILABLE
