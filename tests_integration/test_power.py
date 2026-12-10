"""End-to-end power on/off.

In its own module (so with its own config entry) because turning the projector on or off starts
the integration's 60 s grace period, during which other tests' projector states would be ignored.
"""

from __future__ import annotations

from typing import Any

from .clients import HomeAssistantClient, MockProjectorClient, wait_for
from .conftest import MEDIA_PLAYER
from .helpers import POLL_WAIT, attr, state_of, wait_state


def test_turn_on_and_off(ha: HomeAssistantClient, mock: MockProjectorClient, entry: dict[str, Any]) -> None:
    mock.set(power="off")
    wait_state(ha, "off")

    assert ha.call_service("media_player", "turn_on", entity_id=MEDIA_PLAYER).ok
    assert mock.state()["power"] in ("warming", "on")
    assert state_of(ha) == "on"
    # After warming up, the projector's values are polled
    wait_for(lambda: attr(ha, "volume_level") is not None, POLL_WAIT, "volume after warm-up")

    assert ha.call_service("media_player", "turn_off", entity_id=MEDIA_PLAYER).ok
    assert mock.state()["power"] in ("cooling", "off")
    assert state_of(ha) == "off"
