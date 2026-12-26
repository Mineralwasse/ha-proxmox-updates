"""Proxmox LXC & Docker Updates integration."""
from __future__ import annotations

import logging
from datetime import timedelta

import aiohttp
from homeassistant.core import HomeAssistant
from homeassistant.helpers.typing import ConfigType
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

DOMAIN = "proxmox_updates"
PLATFORMS = ["update", "button"]
_LOGGER = logging.getLogger(__name__)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up Proxmox Updates from configuration.yaml."""
    conf = config.get(DOMAIN)
    if not conf:
        return True

    url = conf["url"].rstrip("/")
    api_key = conf.get("api_key", "")
    interval = conf.get("scan_interval", 300)
    headers = {"X-API-Key": api_key} if api_key else {}

    async def _async_fetch():
        try:
            async with aiohttp.ClientSession() as session:
                async with session.get(f"{url}/status", headers=headers, timeout=aiohttp.ClientTimeout(total=15)) as resp:
                    resp.raise_for_status()
                    return await resp.json()
        except Exception as err:
            raise UpdateFailed(f"Error fetching {url}/status: {err}") from err

    coordinator = DataUpdateCoordinator(
        hass,
        _LOGGER,
        name=DOMAIN,
        update_method=_async_fetch,
        update_interval=timedelta(seconds=interval),
    )
    await coordinator.async_refresh()

    hass.data[DOMAIN] = {
        "coordinator": coordinator,
        "url": url,
        "headers": headers,
    }

    for platform in PLATFORMS:
        hass.async_create_task(
            hass.helpers.discovery.async_load_platform(platform, DOMAIN, {}, config)
        )
    return True
