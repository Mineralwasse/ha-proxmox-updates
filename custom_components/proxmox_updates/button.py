"""Button entity to trigger an immediate Proxmox update check."""
from __future__ import annotations

import asyncio

import aiohttp
from homeassistant.components.button import ButtonEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.typing import ConfigType, DiscoveryInfoType

from . import DOMAIN


async def async_setup_platform(
    hass: HomeAssistant,
    config: ConfigType,
    async_add_entities: AddEntitiesCallback,
    discovery_info: DiscoveryInfoType | None = None,
) -> None:
    """Set up the manual check button."""
    data = hass.data[DOMAIN]
    async_add_entities([ProxmoxCheckUpdatesButton(data["coordinator"], data["url"], data["headers"])])


class ProxmoxCheckUpdatesButton(ButtonEntity):
    """Button that triggers an immediate update check on Proxmox."""

    _attr_name = "Proxmox Updates jetzt prüfen"
    _attr_unique_id = "proxmox_updates_check_now"
    _attr_icon = "mdi:refresh"

    def __init__(self, coordinator, url: str, headers: dict) -> None:
        self._coordinator = coordinator
        self._url = url
        self._headers = headers

    async def async_press(self) -> None:
        async with aiohttp.ClientSession() as session:
            async with session.post(f"{self._url}/check", headers=self._headers, timeout=aiohttp.ClientTimeout(total=15)) as resp:
                resp.raise_for_status()
        await asyncio.sleep(3)
        await self._coordinator.async_request_refresh()
