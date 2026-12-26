"""Button entities to check, update, and reboot Proxmox targets."""
from __future__ import annotations

import asyncio

import aiohttp
from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import DOMAIN


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up button entities dynamically from a config entry."""
    data = hass.data[DOMAIN][entry.entry_id]
    coordinator = data["coordinator"]
    url = data["url"]
    headers = data["headers"]
    known_lxcs: set[str] = set()
    known_vms: set[str] = set()

    async_add_entities([
        ProxmoxActionButton(coordinator, url, headers, "Proxmox Updates jetzt prüfen", "proxmox_updates_check_now", "mdi:refresh", "/check"),
        ProxmoxActionButton(coordinator, url, headers, "Proxmox alle aktualisieren", "proxmox_updates_install_all", "mdi:update", "/update/all"),
        ProxmoxActionButton(coordinator, url, headers, "Proxmox Host Neustart", "proxmox_host_reboot_btn", "mdi:restart", "/reboot/host"),
    ])

    @callback
    def _discover_new() -> None:
        new_buttons: list[ButtonEntity] = []
        for vmid, info in ((coordinator.data or {}).get("lxcs") or {}).items():
            if vmid not in known_lxcs:
                known_lxcs.add(vmid)
                new_buttons.append(
                    ProxmoxActionButton(coordinator, url, headers, f"Proxmox LXC {vmid} ({info.get('name', vmid)}) Neustart", f"proxmox_lxc_reboot_{vmid}", "mdi:restart", f"/reboot/lxc/{vmid}")
                )
        for vmid, info in ((coordinator.data or {}).get("vms") or {}).items():
            if vmid not in known_vms:
                known_vms.add(vmid)
                new_buttons.append(
                    ProxmoxActionButton(coordinator, url, headers, f"Proxmox VM {vmid} ({info.get('name', vmid)}) Neustart", f"proxmox_vm_reboot_{vmid}", "mdi:restart", f"/reboot/vm/{vmid}")
                )
        if new_buttons:
            async_add_entities(new_buttons)

    _discover_new()
    entry.async_on_unload(coordinator.async_add_listener(_discover_new))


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
