"""Helpers shared by the end-to-end test modules."""

from __future__ import annotations

from typing import Any

from .clients import HomeAssistantClient, wait_for
from .conftest import MEDIA_PLAYER

POLL_WAIT = 15  # a few 5 s polls
OUTAGE_WAIT = 40  # 3 failed polls before unavailable, plus slack


def state_of(ha: HomeAssistantClient, entity_id: str = MEDIA_PLAYER) -> str | None:
    state = ha.state(entity_id)
    return state["state"] if state else None


def wait_state(ha: HomeAssistantClient, expected: str, entity_id: str = MEDIA_PLAYER, timeout: float = POLL_WAIT):
    return wait_for(lambda: state_of(ha, entity_id) == expected, timeout, f"{entity_id} to be {expected}")


def attr(ha: HomeAssistantClient, name: str) -> Any:
    return ha.state(MEDIA_PLAYER)["attributes"].get(name)
