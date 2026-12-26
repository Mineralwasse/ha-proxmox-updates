"""Button entities to check and update all Proxmox targets."""
from __future__ import annotations

import asyncio

import aiohttp
from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import DOMAIN


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up button entities from a config entry."""
    data = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([
        ProxmoxActionButton(
            data["coordinator"],
            data["url"],
            data["headers"],
            "Proxmox Updates jetzt prüfen",
            "proxmox_updates_check_now",
            "mdi:refresh",
            "/check",
        ),
        ProxmoxActionButton(
            data["coordinator"],
            data["url"],
            data["headers"],
            "Proxmox alle aktualisieren",
            "proxmox_updates_install_all",
            "mdi:update",
            "/update/all",
        ),
    ])


class ProxmoxActionButton(ButtonEntity):
    """Generic action button for the Proxmox update agent."""

    def __init__(self, coordinator, url: str, headers: dict, name: str, unique_id: str, icon: str, path: str) -> None:
        self._coordinator = coordinator
        self._url = url
        self._headers = headers
        self._attr_name = name
        self._attr_unique_id = unique_id
        self._attr_icon = icon
        self._path = path

    async def async_press(self) -> None:
        async with aiohttp.ClientSession() as session:
            async with session.post(f"{self._url}{self._path}", headers=self._headers, timeout=aiohttp.ClientTimeout(total=15)) as resp:
                resp.raise_for_status()
        await asyncio.sleep(3)
        await self._coordinator.async_request_refresh()
