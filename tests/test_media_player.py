"""Tests for the media player entity: polling, state, availability and commands."""

from __future__ import annotations

from datetime import timedelta

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.components.media_player import (
    ATTR_INPUT_SOURCE,
    ATTR_INPUT_SOURCE_LIST,
    ATTR_MEDIA_VOLUME_LEVEL,
    ATTR_MEDIA_VOLUME_MUTED,
)
from homeassistant.components.media_player import DOMAIN as MP_DOMAIN
from homeassistant.const import ATTR_ENTITY_ID, STATE_OFF, STATE_ON, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.icon import async_get_icons

from custom_components.viewsonic_projector.const import CONF_MODEL, CONF_REDUCE_TRAFFIC, DOMAIN, PROJECTOR_MODELS
from mock_projector import MockProjector

from .conftest import MEDIA_PLAYER, make_entry, poll, setup_entry

# Read commands end with two bytes naming what they read
QUERY_NAMES = {"11 00": "power", "14 03": "volume", "14 00": "mute", "13 01": "source"}


def queries(projector: MockProjector) -> list[str]:
    """Names of the read commands the projector received, in order."""
    return [QUERY_NAMES[c.hex(" ")[-8:-3]] for c in projector.commands if c[0] == 0x07]


async def call(hass: HomeAssistant, service: str, **data) -> None:
    await hass.services.async_call(MP_DOMAIN, service, {ATTR_ENTITY_ID: MEDIA_PLAYER, **data}, blocking=True)


@pytest.fixture
async def on_projector(projector: MockProjector) -> MockProjector:
    """The mock projector, powered on, with known volume/mute/source."""
    projector.update({"power": "on", "volume": 8, "mute": True, "source": "HDMI2"})
    return projector


# ----- state from polling -----


async def test_state_when_off(hass: HomeAssistant, projector: MockProjector) -> None:
    await setup_entry(hass)
    state = hass.states.get(MEDIA_PLAYER)
    assert state.state == STATE_OFF
    assert state.attributes[ATTR_INPUT_SOURCE_LIST] == PROJECTOR_MODELS["px749-4k"]
    # Volume, mute and source are only queried when the projector is on
    assert queries(projector) == ["power"]


async def test_state_when_on(hass: HomeAssistant, on_projector: MockProjector) -> None:
    await setup_entry(hass)
    state = hass.states.get(MEDIA_PLAYER)
    assert state.state == STATE_ON
    assert state.attributes[ATTR_MEDIA_VOLUME_LEVEL] == 0.4
    assert state.attributes[ATTR_MEDIA_VOLUME_MUTED] is True
    assert state.attributes[ATTR_INPUT_SOURCE] == "HDMI2"
    assert queries(on_projector) == ["power", "volume", "mute", "source"]


@pytest.mark.parametrize(("power", "expected"), [("warming", STATE_ON), ("cooling", STATE_OFF)])
async def test_transitional_power_states(
    hass: HomeAssistant, projector: MockProjector, power: str, expected: str
) -> None:
    projector.power = power
    await setup_entry(hass)
    assert hass.states.get(MEDIA_PLAYER).state == expected
    assert queries(projector) == ["power"]  # not fully on yet


async def test_poll_picks_up_changes(hass: HomeAssistant, on_projector: MockProjector) -> None:
    await setup_entry(hass)
    on_projector.update({"volume": 20, "mute": False, "source": "USB-C"})
    await poll(hass)
    state = hass.states.get(MEDIA_PLAYER)
    assert state.attributes[ATTR_MEDIA_VOLUME_LEVEL] == 1.0
    assert state.attributes[ATTR_MEDIA_VOLUME_MUTED] is False
    assert state.attributes[ATTR_INPUT_SOURCE] == "USB-C"

    on_projector.power = "off"
    await poll(hass)
    assert hass.states.get(MEDIA_PLAYER).state == STATE_OFF


async def test_volume_above_range_is_clamped(hass: HomeAssistant, on_projector: MockProjector) -> None:
    on_projector.state.volume = 25  # bypasses the mock's own range check
    await setup_entry(hass)
    assert hass.states.get(MEDIA_PLAYER).attributes[ATTR_MEDIA_VOLUME_LEVEL] == 1.0


async def test_disabled_replies_clear_values(hass: HomeAssistant, on_projector: MockProjector) -> None:
    """'Function disabled' replies (e.g. no input) make volume/mute/source unknown, not unavailable."""
    await setup_entry(hass)
    on_projector.fault = "disabled"
    await poll(hass)
    state = hass.states.get(MEDIA_PLAYER)
    assert state.state == STATE_ON
    for attr in (ATTR_MEDIA_VOLUME_LEVEL, ATTR_MEDIA_VOLUME_MUTED, ATTR_INPUT_SOURCE):
        assert attr not in state.attributes


async def test_unexpected_replies_keep_values(
    hass: HomeAssistant, on_projector: MockProjector, caplog: pytest.LogCaptureFixture
) -> None:
    await setup_entry(hass)
    on_projector.fault = "ack"
    await poll(hass)
    state = hass.states.get(MEDIA_PLAYER)
    assert state.state == STATE_ON
    assert state.attributes[ATTR_MEDIA_VOLUME_LEVEL] == 0.4
    assert "Unexpected power response" in caplog.text


async def test_reduce_traffic_round_robin(hass: HomeAssistant, on_projector: MockProjector) -> None:
    """Reduce-traffic mode queries power plus one other value per poll, in turn."""
    await setup_entry(hass, make_entry(data={CONF_REDUCE_TRAFFIC: True}))
    await poll(hass, 3)
    assert queries(on_projector) == [
        "power", "volume",  # setup
        "power", "mute",
        "power", "source",
        "power", "volume",
    ]  # fmt: skip


async def test_unknown_model_shows_all_sources(
    hass: HomeAssistant, projector: MockProjector, caplog: pytest.LogCaptureFixture
) -> None:
    await setup_entry(hass, make_entry(data={CONF_MODEL: "px999"}))
    assert hass.states.get(MEDIA_PLAYER).attributes[ATTR_INPUT_SOURCE_LIST] == PROJECTOR_MODELS["unknown"]
    assert "Unknown projector model 'px999'" in caplog.text


async def test_icons(hass: HomeAssistant, projector: MockProjector) -> None:
    """The entity's icons come from icons.json via its translation key."""
    await setup_entry(hass)
    assert er.async_get(hass).async_get(MEDIA_PLAYER).translation_key == "projector"
    icons = await async_get_icons(hass, "entity", integrations=[DOMAIN])
    assert icons[DOMAIN]["media_player"]["projector"] == {
        "default": "mdi:projector",
        "state": {"off": "mdi:projector-off"},
    }


# ----- availability -----


async def test_unavailable_after_three_failed_polls(
    hass: HomeAssistant, projector: MockProjector, caplog: pytest.LogCaptureFixture
) -> None:
    await setup_entry(hass)
    await projector.stop()

    await poll(hass, 2)
    assert hass.states.get(MEDIA_PLAYER).state == STATE_OFF  # rides out short outages
    await poll(hass)
    assert hass.states.get(MEDIA_PLAYER).state == STATE_UNAVAILABLE
    assert caplog.text.count("is unavailable") == 1

    await poll(hass)
    assert caplog.text.count("is unavailable") == 1  # logged once per outage

    await projector.start()
    await poll(hass)
    assert hass.states.get(MEDIA_PLAYER).state == STATE_OFF
    assert "is available again" in caplog.text


async def test_one_timeout_does_not_make_unavailable(hass: HomeAssistant, projector: MockProjector) -> None:
    await setup_entry(hass)
    projector.fault = "silent"
    await poll(hass)
    assert hass.states.get(MEDIA_PLAYER).state == STATE_OFF
    projector.fault = None
    await poll(hass)
    assert hass.states.get(MEDIA_PLAYER).state == STATE_OFF


# ----- commands -----


async def test_turn_on_and_off(hass: HomeAssistant, projector: MockProjector) -> None:
    await setup_entry(hass)
    await call(hass, "turn_on")
    assert projector.power == "on"
    assert hass.states.get(MEDIA_PLAYER).state == STATE_ON

    await call(hass, "turn_off")
    assert projector.power == "off"
    assert hass.states.get(MEDIA_PLAYER).state == STATE_OFF


async def test_grace_period_after_turn_on(
    hass: HomeAssistant, projector: MockProjector, freezer: FrozenDateTimeFactory
) -> None:
    """For 60 s after turning on, a stale 'off' report doesn't flip the state back."""
    await setup_entry(hass)
    await call(hass, "turn_on")
    projector.power = "off"  # projector hasn't caught up yet

    await poll(hass)
    assert hass.states.get(MEDIA_PLAYER).state == STATE_ON

    freezer.tick(timedelta(seconds=61))
    await poll(hass)
    assert hass.states.get(MEDIA_PLAYER).state == STATE_OFF


async def test_turn_on_when_unreachable(hass: HomeAssistant, projector: MockProjector) -> None:
    await setup_entry(hass)
    await projector.stop()
    with pytest.raises(HomeAssistantError, match="did not respond"):
        await call(hass, "turn_on")
    assert hass.states.get(MEDIA_PLAYER).state == STATE_OFF


async def test_turn_off_while_warming_is_rejected(hass: HomeAssistant, projector: MockProjector) -> None:
    projector.power = "warming"
    await setup_entry(hass)
    with pytest.raises(HomeAssistantError, match="currently disabled"):
        await call(hass, "turn_off")
    assert hass.states.get(MEDIA_PLAYER).state == STATE_ON


async def test_set_volume(hass: HomeAssistant, on_projector: MockProjector) -> None:
    await setup_entry(hass)
    await call(hass, "volume_set", volume_level=0.35)
    assert on_projector.state.volume == 7
    assert hass.states.get(MEDIA_PLAYER).attributes[ATTR_MEDIA_VOLUME_LEVEL] == 0.35


async def test_volume_up_and_down(hass: HomeAssistant, on_projector: MockProjector) -> None:
    """The README documents volume_up/volume_down; HA implements them via volume_set and volume_step."""
    await setup_entry(hass)
    await call(hass, "volume_up")
    assert on_projector.state.volume == 9
    await call(hass, "volume_down")
    await call(hass, "volume_down")
    assert on_projector.state.volume == 7


async def test_mute(hass: HomeAssistant, on_projector: MockProjector) -> None:
    await setup_entry(hass)
    await call(hass, "volume_mute", is_volume_muted=False)
    assert on_projector.state.mute is False
    assert hass.states.get(MEDIA_PLAYER).attributes[ATTR_MEDIA_VOLUME_MUTED] is False


async def test_select_source(hass: HomeAssistant, on_projector: MockProjector) -> None:
    await setup_entry(hass)
    await call(hass, "select_source", source="USB-C")
    assert on_projector.state.source == "USB-C"
    assert hass.states.get(MEDIA_PLAYER).attributes[ATTR_INPUT_SOURCE] == "USB-C"


async def test_select_source_not_on_this_model(hass: HomeAssistant, on_projector: MockProjector) -> None:
    await setup_entry(hass)
    with pytest.raises(ServiceValidationError, match="Unknown source 'VGA1'"):
        await call(hass, "select_source", source="VGA1")
    assert on_projector.state.source == "HDMI2"


async def test_select_source_while_off_is_rejected(hass: HomeAssistant, projector: MockProjector) -> None:
    await setup_entry(hass)
    with pytest.raises(HomeAssistantError, match="Cannot select source HDMI2: the function is currently disabled"):
        await call(hass, "select_source", source="HDMI2")
