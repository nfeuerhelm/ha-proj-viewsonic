"""Tests for entry setup, unload, reload, migration and unique-ID upkeep (__init__.py)."""

from __future__ import annotations

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.viewsonic_projector.const import CONF_HOST, CONF_MODEL, CONF_NAME, CONF_REDUCE_TRAFFIC, DOMAIN
from mock_projector import MockProjector

from .conftest import CONNECTION_SENSOR, HOST, MEDIA_PLAYER, POWER_SENSOR, make_entry, poll, setup_entry


async def test_setup_and_unload(hass: HomeAssistant, projector: MockProjector) -> None:
    entry = await setup_entry(hass)
    assert entry.state is ConfigEntryState.LOADED
    assert hass.states.get(MEDIA_PLAYER).state == "off"
    assert hass.states.get(CONNECTION_SENSOR).state == "on"

    # All three entities hang off one device
    [device] = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    assert device.identifiers == {(DOMAIN, "viewsonic_127_0_0_1")}
    assert device.manufacturer == "ViewSonic"
    assert device.model == "px749-4k"
    entities = er.async_entries_for_device(er.async_get(hass), device.id, include_disabled_entities=True)
    assert {e.entity_id for e in entities} == {MEDIA_PLAYER, CONNECTION_SENSOR, POWER_SENSOR}

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.NOT_LOADED
    assert hass.states.get(MEDIA_PLAYER).state == "unavailable"


async def test_unload_stops_polling(hass: HomeAssistant, projector: MockProjector) -> None:
    entry = await setup_entry(hass)
    await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    sent = len(projector.commands)
    await poll(hass, 2)
    assert len(projector.commands) == sent


async def test_setup_with_projector_unreachable(hass: HomeAssistant, projector: MockProjector) -> None:
    """Setup still succeeds; the entity starts unavailable and recovers when the projector appears."""
    await projector.stop()
    entry = await setup_entry(hass)
    assert entry.state is ConfigEntryState.LOADED
    assert hass.states.get(MEDIA_PLAYER).state == "unavailable"

    await projector.start()
    await poll(hass)
    assert hass.states.get(MEDIA_PLAYER).state == "off"


async def test_migrate_1_1_renames_reduce_traffic(hass: HomeAssistant, projector: MockProjector) -> None:
    # As stored by 1.0.x
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=1,
        minor_version=1,
        unique_id=HOST,
        data={CONF_HOST: HOST, CONF_NAME: "Test Projector", CONF_MODEL: "px749-4k", "reduce traffic": True},
        options={"reduce traffic": False},
    )
    entry = await setup_entry(hass, entry)

    assert entry.state is ConfigEntryState.LOADED
    assert entry.minor_version == 2
    assert entry.data[CONF_REDUCE_TRAFFIC] is True
    assert "reduce traffic" not in entry.data
    assert entry.options == {CONF_REDUCE_TRAFFIC: False}


async def test_migrate_from_future_version_fails(hass: HomeAssistant, projector: MockProjector) -> None:
    entry = await setup_entry(hass, make_entry(version=2))
    assert entry.state is ConfigEntryState.MIGRATION_ERROR


async def test_legacy_entry_gets_unique_id(hass: HomeAssistant, projector: MockProjector) -> None:
    entry = await setup_entry(hass, make_entry(unique_id=None))
    assert entry.unique_id == HOST


async def test_unique_id_conflict_is_left_alone(
    hass: HomeAssistant, projector: MockProjector, caplog: pytest.LogCaptureFixture
) -> None:
    """Two old entries for the same projector: the one without a unique ID doesn't take the other's."""
    other = make_entry()
    other.add_to_hass(hass)
    entry = make_entry(unique_id=None)
    entry.add_to_hass(hass)
    # Sets up both entries
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert other.unique_id == HOST
    assert entry.unique_id is None
    assert "Another ViewSonic entry already uses host" in caplog.text


async def test_options_change_reloads_entry(hass: HomeAssistant, projector: MockProjector) -> None:
    entry = await setup_entry(hass)
    first_client = entry.runtime_data.projector._client
    hass.config_entries.async_update_entry(entry, options={**entry.options, CONF_REDUCE_TRAFFIC: True})
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert first_client.closed  # old connection closed
    assert entry.runtime_data.projector._client is not first_client
