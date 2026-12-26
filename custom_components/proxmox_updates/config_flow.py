"""Config flow for Proxmox LXC & Docker Updates."""
from __future__ import annotations

import aiohttp
import voluptuous as vol
from homeassistant import config_entries

from . import DOMAIN

STEP_USER_DATA_SCHEMA = vol.Schema(
    {
        vol.Required("url", default="http://192.168.1.99:8099"): str,
        vol.Optional("api_key", default=""): str,
        vol.Optional("scan_interval", default=300): int,
    }
)


class ProxmoxUpdatesConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Proxmox LXC & Docker Updates."""

    VERSION = 1

    async def async_step_user(self, user_input=None):
        """Handle the initial step."""
        errors: dict[str, str] = {}
        if user_input is not None:
            url = user_input["url"].rstrip("/")
            api_key = user_input.get("api_key", "")
            headers = {"X-API-Key": api_key} if api_key else {}
            try:
                async with aiohttp.ClientSession() as session:
                    async with session.get(
                        f"{url}/status",
                        headers=headers,
                        timeout=aiohttp.ClientTimeout(total=10),
                    ) as resp:
                        if resp.status == 401:
                            errors["base"] = "invalid_auth"
                        elif resp.status != 200:
                            errors["base"] = "cannot_connect"
            except Exception:
                errors["base"] = "cannot_connect"

            if not errors:
                await self.async_set_unique_id(url)
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=f"Proxmox Updates ({url})",
                    data={
                        "url": url,
                        "api_key": api_key,
                        "scan_interval": user_input.get("scan_interval", 300),
                    },
                )

        return self.async_show_form(
            step_id="user",
            data_schema=STEP_USER_DATA_SCHEMA,
            errors=errors,
        )
