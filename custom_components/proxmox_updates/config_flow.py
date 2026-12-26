"""Connection and credential configuration for Proxmox Updates."""

from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .agent_client import (
    AgentAuthError,
    AgentClient,
    AgentError,
    AgentProtocolError,
    validate_key,
    validate_url,
)
from .const import DEFAULT_SCAN_INTERVAL, DOMAIN, MAX_SCAN_INTERVAL, MIN_SCAN_INTERVAL


class ProxmoxUpdatesConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Connect an authenticated API v2 agent to Home Assistant."""

    VERSION = 2

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> config_entries.ConfigFlowResult:
        return await self._async_configure("user", user_input)

    async def async_step_reauth(
        self, entry_data: dict[str, Any]
    ) -> config_entries.ConfigFlowResult:
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> config_entries.ConfigFlowResult:
        return await self._async_configure(
            "reauth_confirm", user_input, self._get_reauth_entry()
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> config_entries.ConfigFlowResult:
        return await self._async_configure(
            "reconfigure", user_input, self._get_reconfigure_entry()
        )

    async def _async_configure(
        self,
        step: str,
        user_input: dict[str, Any] | None,
        entry: config_entries.ConfigEntry | None = None,
    ) -> config_entries.ConfigFlowResult:
        errors = {}
        existing = entry.data if entry else {}
        if user_input is not None:
            try:
                url = str(validate_url(user_input["url"]))
            except ValueError:
                errors["url"] = "invalid_url"
            try:
                key = validate_key(user_input["api_key"])
            except ValueError:
                errors["api_key"] = "invalid_auth"
            if not errors:
                try:
                    status = await AgentClient(
                        async_get_clientsession(self.hass), url, key
                    ).status()
                except AgentAuthError:
                    errors["api_key"] = "invalid_auth"
                except AgentProtocolError:
                    errors["base"] = "unsupported_api"
                except AgentError:
                    errors["base"] = "cannot_connect"
                else:
                    agent_id = status["agent_id"]
                    data = {
                        "url": url,
                        "api_key": key,
                        "scan_interval": user_input["scan_interval"],
                        "agent_id": agent_id,
                    }
                    if entry is not None:
                        if existing.get("agent_id") not in (None, agent_id):
                            return self.async_abort(reason="wrong_agent")
                        if any(
                            other.entry_id != entry.entry_id
                            and other.unique_id == agent_id
                            for other in self._async_current_entries()
                        ):
                            return self.async_abort(reason="already_configured")
                        return self.async_update_reload_and_abort(
                            entry, data_updates=data, unique_id=agent_id
                        )
                    await self.async_set_unique_id(agent_id)
                    self._abort_if_unique_id_configured()
                    return self.async_create_entry(title=status["node_name"], data=data)

        schema = vol.Schema(
            {
                vol.Required(
                    "url", default=existing.get("url", "https://proxmox-host:8099")
                ): str,
                vol.Required("api_key"): TextSelector(
                    TextSelectorConfig(type=TextSelectorType.PASSWORD)
                ),
                vol.Required(
                    "scan_interval",
                    default=existing.get("scan_interval", DEFAULT_SCAN_INTERVAL),
                ): vol.All(
                    int, vol.Range(min=MIN_SCAN_INTERVAL, max=MAX_SCAN_INTERVAL)
                ),
            }
        )
        return self.async_show_form(step_id=step, data_schema=schema, errors=errors)
