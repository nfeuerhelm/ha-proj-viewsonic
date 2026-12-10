"""Small HTTP clients for Home Assistant's REST API and the mock projector's control API."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

import requests

USERNAME = "integration-test"
PASSWORD = "integration-test-password"


class HomeAssistantClient:
    """Authenticated access to a running Home Assistant's REST API."""

    def __init__(self, base_url: str) -> None:
        self.base_url = base_url.rstrip("/")
        self.client_id = f"{self.base_url}/"
        self.session = requests.Session()

    # ----- startup and auth -----

    def wait_until_up(self, timeout: float = 180) -> None:
        """Wait for HA's HTTP server to answer (onboarding is available before login)."""
        deadline = time.monotonic() + timeout
        while True:
            try:
                if self.session.get(f"{self.base_url}/api/onboarding", timeout=5).ok:
                    return
            except requests.ConnectionError:
                pass
            if time.monotonic() > deadline:
                raise TimeoutError(f"Home Assistant at {self.base_url} didn't start within {timeout}s")
            time.sleep(1)

    def log_in(self) -> None:
        """Create the test user on a fresh instance (onboarding), or log in, and keep the token."""
        steps = self.session.get(f"{self.base_url}/api/onboarding", timeout=10).json()
        user_step_done = next((s["done"] for s in steps if s["step"] == "user"), True)
        code = self._onboard_user() if not user_step_done else self._login_flow()
        response = self.session.post(
            f"{self.base_url}/auth/token",
            data={"grant_type": "authorization_code", "code": code, "client_id": self.client_id},
            timeout=10,
        )
        response.raise_for_status()
        self.session.headers["Authorization"] = f"Bearer {response.json()['access_token']}"

    def _onboard_user(self) -> str:
        response = self.session.post(
            f"{self.base_url}/api/onboarding/users",
            json={
                "client_id": self.client_id,
                "name": "Integration Test",
                "username": USERNAME,
                "password": PASSWORD,
                "language": "en",
            },
            timeout=10,
        )
        response.raise_for_status()
        return response.json()["auth_code"]

    def _login_flow(self) -> str:
        flow = self.session.post(
            f"{self.base_url}/auth/login_flow",
            json={"client_id": self.client_id, "handler": ["homeassistant", None], "redirect_uri": self.client_id},
            timeout=10,
        ).json()
        result = self.session.post(
            f"{self.base_url}/auth/login_flow/{flow['flow_id']}",
            json={"client_id": self.client_id, "username": USERNAME, "password": PASSWORD},
            timeout=10,
        ).json()
        if result.get("type") != "create_entry":
            raise RuntimeError(f"Login failed: {result}")
        return result["result"]

    # ----- REST helpers -----

    def get(self, path: str) -> Any:
        response = self.session.get(f"{self.base_url}{path}", timeout=30)
        response.raise_for_status()
        return response.json()

    def post(self, path: str, body: dict[str, Any] | None = None) -> requests.Response:
        return self.session.post(f"{self.base_url}{path}", json=body or {}, timeout=30)

    def state(self, entity_id: str) -> dict[str, Any] | None:
        response = self.session.get(f"{self.base_url}/api/states/{entity_id}", timeout=10)
        if response.status_code == 404:
            return None
        response.raise_for_status()
        return response.json()

    def call_service(self, domain: str, service: str, **data: Any) -> requests.Response:
        return self.post(f"/api/services/{domain}/{service}", data)

    def config_flow(self, handler: str, user_input: dict[str, Any]) -> dict[str, Any]:
        """Run a one-step config flow; returns the final result."""
        flow = self.post("/api/config/config_entries/flow", {"handler": handler, "show_advanced_options": False})
        flow.raise_for_status()
        result = self.post(f"/api/config/config_entries/flow/{flow.json()['flow_id']}", user_input)
        result.raise_for_status()
        return result.json()

    def abort_flow(self, flow_id: str) -> None:
        """Close a config flow left on a form (e.g. after an error), so it doesn't block a retry."""
        response = self.session.delete(f"{self.base_url}/api/config/config_entries/flow/{flow_id}", timeout=10)
        if response.status_code != 404:  # already finished
            response.raise_for_status()

    def options_flow(self, entry_id: str, user_input: dict[str, Any]) -> dict[str, Any]:
        flow = self.post("/api/config/config_entries/options/flow", {"handler": entry_id})
        flow.raise_for_status()
        result = self.post(f"/api/config/config_entries/options/flow/{flow.json()['flow_id']}", user_input)
        result.raise_for_status()
        return result.json()

    def entries(self, domain: str) -> list[dict[str, Any]]:
        return self.get(f"/api/config/config_entries/entry?domain={domain}")

    def delete_entry(self, entry_id: str) -> None:
        self.session.delete(
            f"{self.base_url}/api/config/config_entries/entry/{entry_id}", timeout=30
        ).raise_for_status()


class MockProjectorClient:
    """The mock projector's HTTP control API (see mock_projector/projector.py)."""

    def __init__(self, base_url: str) -> None:
        self.base_url = base_url.rstrip("/")

    def wait_until_up(self, timeout: float = 60) -> None:
        wait_for(lambda: self._healthy(), timeout, "mock projector control API")

    def _healthy(self) -> bool:
        try:
            return requests.get(f"{self.base_url}/health", timeout=2).ok
        except requests.ConnectionError:
            return False

    def state(self) -> dict[str, Any]:
        return requests.get(f"{self.base_url}/state", timeout=5).json()

    def set(self, **values: Any) -> dict[str, Any]:
        response = requests.post(f"{self.base_url}/state", json=values, timeout=5)
        response.raise_for_status()
        return response.json()

    def reset(self, **values: Any) -> None:
        requests.post(f"{self.base_url}/reset", timeout=5).raise_for_status()
        if values:
            self.set(**values)

    def offline(self) -> None:
        requests.post(f"{self.base_url}/offline", timeout=5).raise_for_status()

    def online(self) -> None:
        requests.post(f"{self.base_url}/online", timeout=5).raise_for_status()

    def drop(self) -> None:
        """Close open connections, as if the projector dropped an idle one."""
        requests.post(f"{self.base_url}/drop", timeout=5).raise_for_status()


def wait_for[T](check: Callable[[], T], timeout: float, what: str, interval: float = 0.5) -> T:
    """Call check() until it returns something truthy; return that value."""
    deadline = time.monotonic() + timeout
    last: T = check()
    while not last:
        if time.monotonic() > deadline:
            raise TimeoutError(f"Timed out after {timeout}s waiting for {what}")
        time.sleep(interval)
        last = check()
    return last
