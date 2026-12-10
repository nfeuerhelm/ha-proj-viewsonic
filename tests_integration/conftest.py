"""Fixtures for the end-to-end tests: a real Home Assistant plus the mock projector.

By default the Docker Compose stack in this folder is started before the tests and removed after.
Environment variables:
    MANAGE_STACK=0     Use an already-running stack instead (e.g. scripts/develop, or compose up by hand)
    KEEP_STACK=1       Leave the stack running afterwards (for debugging)
    HA_VERSION=...     Home Assistant image tag (default: stable)
    HA_URL             Default http://localhost:18123
    MOCK_URL           Default http://localhost:18080
    PROJECTOR_HOST     Projector address as Home Assistant sees it (default: mock-projector)

Run with the unit-test plugin disabled: scripts/test-integration (or pytest -p no:homeassistant).
"""

from __future__ import annotations

import os
import subprocess
from collections.abc import Generator
from pathlib import Path
from typing import Any

import pytest

from .clients import HomeAssistantClient, MockProjectorClient

HERE = Path(__file__).parent
COMPOSE = ["docker", "compose", "-f", str(HERE / "docker-compose.yml")]
LOG_DIR = HERE / "logs"

DOMAIN = "viewsonic_projector"
NAME = "E2E Projector"
MEDIA_PLAYER = "media_player.e2e_projector"
CONNECTION_SENSOR = "binary_sensor.e2e_projector_connection"


def pytest_configure(config: pytest.Config) -> None:
    if config.pluginmanager.has_plugin("homeassistant"):
        raise pytest.UsageError(
            "The integration tests need the unit-test Home Assistant plugin disabled: "
            "run scripts/test-integration, or add -p no:homeassistant"
        )


def _env(name: str, default: str) -> str:
    return os.environ.get(name) or default


@pytest.fixture(scope="session")
def stack() -> Generator[None]:
    """Bring up the Docker stack (unless MANAGE_STACK=0), and save its logs afterwards."""
    manage = _env("MANAGE_STACK", "1") == "1"
    if manage:
        subprocess.run([*COMPOSE, "up", "-d", "--build", "--wait"], check=True)
    try:
        yield
    finally:
        if manage:
            LOG_DIR.mkdir(exist_ok=True)
            with (LOG_DIR / "stack.log").open("w") as log:
                subprocess.run([*COMPOSE, "logs", "--no-color"], stdout=log, stderr=subprocess.STDOUT, check=False)
            if _env("KEEP_STACK", "0") != "1":
                subprocess.run([*COMPOSE, "down", "-v"], check=False)


@pytest.fixture(scope="session")
def mock(stack: None) -> MockProjectorClient:
    client = MockProjectorClient(_env("MOCK_URL", "http://localhost:18080"))
    client.wait_until_up()
    return client


@pytest.fixture(scope="session")
def ha(stack: None) -> HomeAssistantClient:
    client = HomeAssistantClient(_env("HA_URL", "http://localhost:18123"))
    client.wait_until_up()
    client.log_in()
    return client


@pytest.fixture(scope="session")
def projector_host() -> str:
    return _env("PROJECTOR_HOST", "mock-projector")


@pytest.fixture(autouse=True)
def healthy_mock(request: pytest.FixtureRequest) -> None:
    """Each test starts with the mock online and fault-free (power state is left to the test)."""
    if "mock" in request.fixturenames:
        mock: MockProjectorClient = request.getfixturevalue("mock")
        mock.online()
        mock.set(fault=None)


@pytest.fixture(scope="module")
def entry(ha: HomeAssistantClient, mock: MockProjectorClient, projector_host: str) -> Generator[dict[str, Any]]:
    """The integration set up through the real config flow; removed after the module's tests."""
    for old in ha.entries(DOMAIN):  # left over from an interrupted run on a kept stack
        ha.delete_entry(old["entry_id"])
    mock.reset()
    result = ha.config_flow(
        DOMAIN, {"host": projector_host, "name": NAME, "model": "px749-4k", "reduce_traffic": False}
    )
    assert result["type"] == "create_entry", result
    yield result["result"]
    ha.delete_entry(result["result"]["entry_id"])
