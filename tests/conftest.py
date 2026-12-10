"""Shared fixtures for the unit tests.

The tests run a real Home Assistant core in-process (pytest-homeassistant-custom-component)
and talk to an in-process MockProjector over localhost, so the integration's real socket code
and protocol handling are exercised end to end.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator, Generator
from datetime import timedelta
from typing import Any
from unittest.mock import PropertyMock, patch

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed

from custom_components.viewsonic_projector.const import (
    CONF_HOST,
    CONF_MODEL,
    CONF_NAME,
    CONF_REDUCE_TRAFFIC,
    DOMAIN,
    INTERVALS,
)
from mock_projector import MockProjector

HOST = "127.0.0.1"
NAME = "Test Projector"
MEDIA_PLAYER = "media_player.test_projector"
CONNECTION_SENSOR = "binary_sensor.test_projector_connection"
POWER_SENSOR = "sensor.test_projector_power_status"


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations: None) -> None:
    """Let Home Assistant load the integration from custom_components/."""


@pytest.fixture(autouse=True)
def fast_intervals() -> Generator[None]:
    """No pauses between commands, and a short socket timeout so 'silent' tests are quick."""
    with patch.dict(INTERVALS, {"command": 0, "slow_command": 0, "timeout": 0.3}):
        yield


@pytest.fixture
def enable_all_entities() -> Generator[None]:
    """Create entities that are disabled by default (e.g. the power status sensor) as enabled."""
    with patch(
        "homeassistant.helpers.entity.Entity.entity_registry_enabled_default",
        new_callable=PropertyMock,
        return_value=True,
    ):
        yield


@pytest.fixture
async def projector(socket_enabled: None) -> AsyncGenerator[MockProjector]:
    """A running fake projector on a free localhost port; the integration is pointed at it.

    socket_enabled lifts the test harness's socket block; it still only allows 127.0.0.1.
    """
    mock = MockProjector(HOST, 0)
    await mock.start()
    with (
        patch("custom_components.viewsonic_projector.media_player.DEFAULT_PORT", mock.port),
        patch("custom_components.viewsonic_projector.config_flow.DEFAULT_PORT", mock.port),
    ):
        yield mock
    await mock.close()


def make_entry(
    data: dict[str, Any] | None = None,
    options: dict[str, Any] | None = None,
    **kwargs: Any,
) -> MockConfigEntry:
    """A config entry for the projector at HOST, at the current config version (1.2)."""
    kwargs.setdefault("unique_id", HOST)
    kwargs.setdefault("version", 1)
    kwargs.setdefault("minor_version", 2)
    return MockConfigEntry(
        domain=DOMAIN,
        title=NAME,
        data={
            CONF_HOST: HOST,
            CONF_NAME: NAME,
            CONF_MODEL: "px749-4k",
            CONF_REDUCE_TRAFFIC: False,
            **(data or {}),
        },
        options=options or {},
        **kwargs,
    )


async def setup_entry(hass: HomeAssistant, entry: MockConfigEntry | None = None) -> MockConfigEntry:
    """Add an entry (default: make_entry()) and set it up."""
    entry = entry or make_entry()
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def poll(hass: HomeAssistant, times: int = 1) -> None:
    """Advance time past the polling interval and wait for each poll to finish."""
    for _ in range(times):
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=INTERVALS["slow_update"] + 1))
        await hass.async_block_till_done(wait_background_tasks=True)
