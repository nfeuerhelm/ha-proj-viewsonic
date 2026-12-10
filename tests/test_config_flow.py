"""Tests for the setup (config) flow and the options flow."""

from __future__ import annotations

from unittest.mock import patch

from homeassistant import config_entries
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from custom_components.viewsonic_projector.const import (
    CONF_HOST,
    CONF_MODEL,
    CONF_NAME,
    CONF_REDUCE_TRAFFIC,
    DOMAIN,
)
from mock_projector import MockProjector

from .conftest import HOST, NAME, make_entry, setup_entry

USER_INPUT = {
    CONF_HOST: HOST,
    CONF_NAME: NAME,
    CONF_MODEL: "px749-4k",
    CONF_REDUCE_TRAFFIC: False,
}


async def _start_user_flow(hass: HomeAssistant):
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    return result


# ----- setup flow -----


async def test_user_flow_creates_entry(hass: HomeAssistant, projector: MockProjector) -> None:
    result = await _start_user_flow(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {**USER_INPUT, CONF_HOST: f"  {HOST} "})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == NAME
    assert result["data"] == USER_INPUT  # host trimmed
    assert result["result"].unique_id == HOST
    await hass.async_block_till_done()


async def test_user_flow_cannot_connect_then_recovers(hass: HomeAssistant, projector: MockProjector) -> None:
    await projector.stop()
    result = await _start_user_flow(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], USER_INPUT)
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}

    await projector.start()
    result = await hass.config_entries.flow.async_configure(result["flow_id"], USER_INPUT)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()


async def test_user_flow_duplicate_unique_id(hass: HomeAssistant, projector: MockProjector) -> None:
    make_entry().add_to_hass(hass)
    result = await _start_user_flow(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], USER_INPUT)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_user_flow_duplicate_legacy_entry(hass: HomeAssistant, projector: MockProjector) -> None:
    """Entries created before unique IDs existed are matched on their host."""
    make_entry(unique_id=None).add_to_hass(hass)
    result = await _start_user_flow(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], USER_INPUT)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_user_flow_duplicate_host_changed_in_options(hass: HomeAssistant, projector: MockProjector) -> None:
    """A projector whose host was changed in options is matched on its current host."""
    make_entry(data={CONF_HOST: "10.0.0.9"}, options={CONF_HOST: HOST}, unique_id="10.0.0.9").add_to_hass(hass)
    result = await _start_user_flow(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], USER_INPUT)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


# ----- options flow -----


async def test_options_flow_shows_current_values(hass: HomeAssistant, projector: MockProjector) -> None:
    entry = await setup_entry(hass, make_entry(options={CONF_REDUCE_TRAFFIC: True}))
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    suggested = {str(key): key.description["suggested_value"] for key in result["data_schema"].schema}
    assert suggested == {CONF_HOST: HOST, CONF_MODEL: "px749-4k", CONF_REDUCE_TRAFFIC: True}


async def test_options_flow_without_host_change(hass: HomeAssistant, projector: MockProjector) -> None:
    """Changing only the model or polling skips the connection test, and reloads the entry."""
    entry = await setup_entry(hass)
    await projector.stop()  # would fail a connection test
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_HOST: HOST, CONF_MODEL: "ls510w", CONF_REDUCE_TRAFFIC: True}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert entry.options == {CONF_HOST: HOST, CONF_MODEL: "ls510w", CONF_REDUCE_TRAFFIC: True}
    assert hass.states.get("media_player.test_projector").attributes["source_list"] == ["HDMI1", "VGA1"]


async def test_options_flow_host_change(hass: HomeAssistant, projector: MockProjector) -> None:
    """The projector moved: the new host is tested, saved, and used on the next setup."""
    # Not set up yet: the tests may only connect to 127.0.0.1, so the old address must stay unused
    entry = make_entry(data={CONF_HOST: "10.0.0.9"}, unique_id="10.0.0.9")
    entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_HOST: f" {HOST} ", CONF_MODEL: "px749-4k", CONF_REDUCE_TRAFFIC: False}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options[CONF_HOST] == HOST

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    # Setup moved the entry's unique ID to the new host; entity and device IDs keep the original
    assert entry.unique_id == HOST
    assert hass.states.get("media_player.test_projector").state == "off"


async def test_options_flow_host_change_cannot_connect(hass: HomeAssistant, projector: MockProjector) -> None:
    entry = await setup_entry(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    # Only 127.0.0.1 is reachable in tests, so fake the failed connection to the new host
    with patch("custom_components.viewsonic_projector.config_flow.async_can_connect", return_value=False):
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {CONF_HOST: "10.0.0.7", CONF_MODEL: "px749-4k", CONF_REDUCE_TRAFFIC: False}
        )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_HOST: "cannot_connect"}
    assert entry.options == {}


async def test_options_flow_host_in_use(hass: HomeAssistant, projector: MockProjector) -> None:
    entry = await setup_entry(hass)
    # Added after setup so it isn't set up (and doesn't try to reach 10.0.0.8)
    make_entry(data={CONF_HOST: "10.0.0.8", CONF_NAME: "Other"}, unique_id="10.0.0.8").add_to_hass(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_HOST: "10.0.0.8", CONF_MODEL: "px749-4k", CONF_REDUCE_TRAFFIC: False}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_HOST: "already_configured"}
