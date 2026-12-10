"""Config and options flows for ViewSonic projectors."""
from __future__ import annotations

import logging
import socket
from functools import partial
from typing import Any

import voluptuous as vol  # type: ignore
from homeassistant import config_entries  # type: ignore
from homeassistant.core import HomeAssistant, callback  # type: ignore
from homeassistant.helpers.selector import (  # type: ignore
    BooleanSelector,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
)

from .const import (
    CONF_HOST,
    CONF_MODEL,
    CONF_NAME,
    CONF_REDUCE_TRAFFIC,
    DEFAULT_MODEL,
    DEFAULT_PORT,
    DOMAIN,
    INTERVALS,
    PROJECTOR_MODELS_LIST,
)

_LOGGER = logging.getLogger(__name__)

MODEL_SELECTOR = SelectSelector(
    SelectSelectorConfig(options=PROJECTOR_MODELS_LIST, mode=SelectSelectorMode.DROPDOWN)
)

DATA_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_HOST): TextSelector(),
        vol.Required(CONF_NAME, default="ViewSonic Projector"): TextSelector(),
        vol.Required(CONF_MODEL, default=DEFAULT_MODEL): MODEL_SELECTOR,
        vol.Required(CONF_REDUCE_TRAFFIC, default=False): BooleanSelector(),
    }
)


async def _async_can_connect(hass: HomeAssistant, host: str) -> bool:
    """Return True if the projector's control port accepts a connection."""
    try:
        sock = await hass.async_add_executor_job(
            partial(socket.create_connection, (host, DEFAULT_PORT), timeout=INTERVALS["timeout"])
        )
    except OSError as err:
        _LOGGER.debug("Cannot connect to projector at %s: %s", host, err)
        return False
    sock.close()
    return True


def _host_in_use(flow: config_entries.ConfigFlow | config_entries.OptionsFlow,
                 host: str, exclude_entry_id: str | None = None) -> bool:
    """Return True if another entry already uses `host`, including a host changed in options."""
    for entry in flow.hass.config_entries.async_entries(DOMAIN, include_ignore=False):
        if entry.entry_id == exclude_entry_id:
            continue
        if {**entry.data, **entry.options}.get(CONF_HOST) == host:
            return True
    return False


class ViewSonicProjectorConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a config flow for ViewSonic Projector."""

    VERSION = 1
    # 1.2: renamed the "reduce traffic" key to "reduce_traffic" (see async_migrate_entry)
    MINOR_VERSION = 2

    async def async_step_user(self, user_input: dict[str, Any] | None = None):
        """Handle the initial step."""
        errors: dict[str, str] = {}

        if user_input is not None:
            host = user_input[CONF_HOST].strip()
            user_input[CONF_HOST] = host

            await self.async_set_unique_id(host)
            self._abort_if_unique_id_configured()
            # Older entries have no unique ID, and any entry's host may have been changed in options
            if _host_in_use(self, host):
                return self.async_abort(reason="already_configured")

            if await _async_can_connect(self.hass, host):
                return self.async_create_entry(title=user_input[CONF_NAME], data=user_input)
            errors["base"] = "cannot_connect"

        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(DATA_SCHEMA, user_input or {}),
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(entry):
        return ViewSonicProjectorOptionsFlow(entry)


class ViewSonicProjectorOptionsFlow(config_entries.OptionsFlow):
    """Handle options flow for ViewSonic Projector."""

    def __init__(self, entry):
        """Initialize options flow."""
        self.entry = entry

    async def async_step_init(self, user_input: dict[str, Any] | None = None):
        """Manage the options."""
        errors: dict[str, str] = {}
        current = {**self.entry.data, **self.entry.options}

        if user_input is not None:
            host = user_input[CONF_HOST].strip()
            user_input[CONF_HOST] = host

            if host != current[CONF_HOST]:
                if _host_in_use(self, host, exclude_entry_id=self.entry.entry_id):
                    errors[CONF_HOST] = "already_configured"
                elif not await _async_can_connect(self.hass, host):
                    errors[CONF_HOST] = "cannot_connect"

            if not errors:
                # The entry's unique ID follows the new host on reload (see async_setup_entry)
                return self.async_create_entry(title="", data=user_input)

        data_schema = vol.Schema(
            {
                vol.Required(CONF_HOST): TextSelector(),
                vol.Required(CONF_MODEL): MODEL_SELECTOR,
                vol.Required(CONF_REDUCE_TRAFFIC): BooleanSelector(),
            }
        )
        suggested = {
            CONF_HOST: current[CONF_HOST],
            CONF_MODEL: current.get(CONF_MODEL, DEFAULT_MODEL),
            CONF_REDUCE_TRAFFIC: current.get(CONF_REDUCE_TRAFFIC, False),
            **(user_input or {}),
        }

        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(data_schema, suggested),
            errors=errors,
        )
