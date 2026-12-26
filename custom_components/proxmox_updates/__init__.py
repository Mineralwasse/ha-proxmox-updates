"""Proxmox LXC & Docker Updates integration."""
from __future__ import annotations

import json
import logging
from datetime import timedelta
from pathlib import Path

import aiohttp
from homeassistant.components import panel_custom
from homeassistant.components.http import StaticPathConfig
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

DOMAIN = "proxmox_updates"
PLATFORMS = ["update", "button", "sensor", "binary_sensor"]
_MANIFEST = json.loads((Path(__file__).parent / "manifest.json").read_text(encoding="utf-8"))
PANEL_URL = f"/proxmox_updates_frontend/proxmox-updates-panel.js?v={_MANIFEST.get('version', '1')}"
_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Proxmox Updates from a config entry."""
    url = entry.data["url"].rstrip("/")
    api_key = entry.data.get("api_key", "")
    normal_interval = timedelta(seconds=entry.data.get("scan_interval", 300))
    fast_interval = timedelta(seconds=3)
    headers = {"X-API-Key": api_key} if api_key else {}

    coordinator: DataUpdateCoordinator | None = None

    async def _async_fetch():
        try:
            async with aiohttp.ClientSession() as session:
                async with session.get(
                    f"{url}/status",
                    headers=headers,
                    timeout=aiohttp.ClientTimeout(total=15),
                ) as resp:
                    resp.raise_for_status()
                    data = await resp.json()
                    if coordinator is not None:
                        active = bool(data.get("checking") or data.get("updating"))
                        coordinator.update_interval = fast_interval if active else normal_interval
                    return data
        except Exception as err:
            raise UpdateFailed(f"Error fetching {url}/status: {err}") from err

    coordinator = DataUpdateCoordinator(
        hass,
        _LOGGER,
        name=DOMAIN,
        update_method=_async_fetch,
        update_interval=normal_interval,
    )
    await coordinator.async_config_entry_first_refresh()

    domain_data = hass.data.setdefault(DOMAIN, {})
    domain_data[entry.entry_id] = {
        "coordinator": coordinator,
        "url": url,
        "headers": headers,
    }

    if not domain_data.get("_panel_registered"):
        frontend_dir = Path(__file__).parent / "frontend"
        await hass.http.async_register_static_paths([
            StaticPathConfig("/proxmox_updates_frontend", str(frontend_dir), False)
        ])
        await panel_custom.async_register_panel(
            hass,
            webcomponent_name="proxmox-updates-panel",
            frontend_url_path="proxmox-center",
            sidebar_title="Proxmox Center",
            sidebar_icon="mdi:server-network",
            module_url=PANEL_URL,
            embed_iframe=False,
            require_admin=False,
        )
        domain_data["_panel_registered"] = True

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        hass.data[DOMAIN].pop(entry.entry_id, None)
    return unload_ok
