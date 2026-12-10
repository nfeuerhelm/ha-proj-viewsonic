"""End-to-end tests: the integration running in a real Home Assistant, against the mock projector.

These cover what the unit tests can't: loading in an unmodified HA (manifest, translations, icons),
the real polling timer, and the REST/service layer users and automations go through.
Timings follow the real 5 s poll interval, so waits are generous.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest

from .clients import HomeAssistantClient, MockProjectorClient, wait_for
from .conftest import CONNECTION_SENSOR, DOMAIN, MEDIA_PLAYER, NAME
from .helpers import OUTAGE_WAIT, POLL_WAIT, attr, state_of, wait_state


@pytest.fixture
def projector_on(ha: HomeAssistantClient, mock: MockProjectorClient, entry: dict[str, Any]) -> None:
    """Projector fully on and HA showing it, with known values."""
    mock.set(power="on", volume=10, mute=False, source="HDMI1")
    wait_for(lambda: attr(ha, "source") == "HDMI1" and attr(ha, "volume_level") == 0.5, POLL_WAIT, "values")


# ----- setup -----


def test_entry_created(ha: HomeAssistantClient, entry: dict[str, Any]) -> None:
    [stored] = ha.entries(DOMAIN)
    assert stored["entry_id"] == entry["entry_id"]
    assert stored["title"] == NAME
    assert stored["state"] == "loaded"


def test_entities_created(ha: HomeAssistantClient, entry: dict[str, Any]) -> None:
    player = wait_for(lambda: ha.state(MEDIA_PLAYER), POLL_WAIT, "media player")
    assert player["attributes"]["friendly_name"] == NAME
    assert player["attributes"]["source_list"] == ["HDMI1", "HDMI2", "USB-C"]
    # Name from translations/en.json
    assert ha.state(CONNECTION_SENSOR)["attributes"]["friendly_name"] == f"{NAME} Connection"
    wait_state(ha, "on", CONNECTION_SENSOR)


def test_duplicate_is_rejected(ha: HomeAssistantClient, entry: dict[str, Any], projector_host: str) -> None:
    result = ha.config_flow(
        DOMAIN, {"host": projector_host, "name": "Again", "model": "unknown", "reduce_traffic": False}
    )
    assert result["type"] == "abort"
    assert result["reason"] == "already_configured"


def test_unreachable_host_is_rejected(ha: HomeAssistantClient) -> None:
    # Unique per run: a flow left open by an interrupted run would otherwise abort this one
    host = f"projector-{uuid.uuid4().hex[:8]}.invalid"
    result = ha.config_flow(DOMAIN, {"host": host, "name": "Nope", "model": "unknown", "reduce_traffic": False})
    ha.abort_flow(result["flow_id"])
    assert result["type"] == "form", result
    assert result["errors"] == {"base": "cannot_connect"}


# ----- polling and controls -----


def test_external_changes_are_polled(ha: HomeAssistantClient, mock: MockProjectorClient, projector_on: None) -> None:
    """Changes made with the remote show up in HA."""
    mock.set(volume=4, mute=True, source="USB-C")
    wait_for(lambda: attr(ha, "source") == "USB-C", POLL_WAIT, "source change")
    assert attr(ha, "volume_level") == 0.2
    assert attr(ha, "is_volume_muted") is True


def test_controls(ha: HomeAssistantClient, mock: MockProjectorClient, projector_on: None) -> None:
    assert ha.call_service("media_player", "volume_set", entity_id=MEDIA_PLAYER, volume_level=0.75).ok
    assert ha.call_service("media_player", "volume_mute", entity_id=MEDIA_PLAYER, is_volume_muted=True).ok
    assert ha.call_service("media_player", "select_source", entity_id=MEDIA_PLAYER, source="HDMI2").ok
    state = mock.state()
    assert (state["volume"], state["mute"], state["source"]) == (15, True, "HDMI2")
    assert attr(ha, "volume_level") == 0.75
    assert attr(ha, "source") == "HDMI2"


def test_invalid_source_is_rejected(ha: HomeAssistantClient, mock: MockProjectorClient, projector_on: None) -> None:
    response = ha.call_service("media_player", "select_source", entity_id=MEDIA_PLAYER, source="VGA1")
    assert response.status_code == 400
    assert "Unknown source 'VGA1'" in response.text
    assert mock.state()["source"] == "HDMI1"


def test_command_while_warming_is_rejected(
    ha: HomeAssistantClient, mock: MockProjectorClient, entry: dict[str, Any]
) -> None:
    mock.set(power="warming", warmup=30)
    wait_state(ha, "on")
    response = ha.call_service("media_player", "turn_off", entity_id=MEDIA_PLAYER)
    assert not response.ok
    assert "currently disabled" in response.text
    mock.set(power="off", warmup=2)


# ----- outages -----


def test_outage_and_recovery(ha: HomeAssistantClient, mock: MockProjectorClient, entry: dict[str, Any]) -> None:
    mock.set(power="off")
    wait_state(ha, "off")

    mock.offline()
    wait_state(ha, "off", CONNECTION_SENSOR)
    wait_state(ha, "unavailable", timeout=OUTAGE_WAIT)

    mock.online()
    wait_state(ha, "off")
    wait_state(ha, "on", CONNECTION_SENSOR)


def test_short_glitch_keeps_entity_available(
    ha: HomeAssistantClient, mock: MockProjectorClient, entry: dict[str, Any]
) -> None:
    """One unanswered poll doesn't make the entity unavailable."""
    mock.set(power="off")
    wait_state(ha, "off")
    mock.set(fault="silent")
    # Wait for one poll to hit the fault, then clear it
    commands = len(mock.state()["commands"])
    wait_for(lambda: len(mock.state()["commands"]) > commands, POLL_WAIT, "a poll during the fault")
    mock.set(fault=None)
    for _ in range(3):
        assert state_of(ha) != "unavailable"
        wait_for(lambda: True, 1, "")
    wait_state(ha, "on", CONNECTION_SENSOR)


def test_dropped_connection_is_retried(
    ha: HomeAssistantClient, mock: MockProjectorClient, entry: dict[str, Any], projector_on: None
) -> None:
    """A command on a connection the projector dropped while idle reconnects and succeeds."""
    wait_state(ha, "on", CONNECTION_SENSOR)
    connections = mock.state()["connections"]
    mock.drop()
    response = ha.call_service("media_player", "volume_set", entity_id=MEDIA_PLAYER, volume_level=0.75)
    assert response.ok, response.text
    assert mock.state()["volume"] == 15
    assert mock.state()["connections"] > connections
    assert state_of(ha) == "on"


# ----- options -----


def test_options_change_reloads(
    ha: HomeAssistantClient, mock: MockProjectorClient, entry: dict[str, Any], projector_host: str
) -> None:
    result = ha.options_flow(entry["entry_id"], {"host": projector_host, "model": "ls510w", "reduce_traffic": True})
    assert result["type"] == "create_entry", result
    wait_for(lambda: attr(ha, "source_list") == ["HDMI1", "VGA1"], POLL_WAIT, "reloaded source list")
    [stored] = ha.entries(DOMAIN)
    assert stored["state"] == "loaded"
    # Put it back for any later tests
    ha.options_flow(entry["entry_id"], {"host": projector_host, "model": "px749-4k", "reduce_traffic": False})
    wait_for(lambda: attr(ha, "source_list") == ["HDMI1", "HDMI2", "USB-C"], POLL_WAIT, "restored source list")
