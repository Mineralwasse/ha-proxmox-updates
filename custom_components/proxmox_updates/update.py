"""Native Update entities for Proxmox Host, LXCs, and Docker Compose stacks."""
from __future__ import annotations

import asyncio
from typing import Any

import aiohttp
from homeassistant.components.update import UpdateEntity, UpdateEntityFeature
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import DOMAIN


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Proxmox update entities from a config entry."""
    data = hass.data[DOMAIN][entry.entry_id]
    coordinator = data["coordinator"]
    url = data["url"]
    headers = data["headers"]

    entities: list[UpdateEntity] = [ProxmoxHostUpdate(coordinator, url, headers)]
    status = coordinator.data or {}
    for vmid, info in (status.get("lxcs") or {}).items():
        entities.append(ProxmoxLxcUpdate(coordinator, url, headers, vmid, info.get("name", vmid)))
    for stack, info in (status.get("docker") or {}).items():
        entities.append(ProxmoxDockerUpdate(coordinator, url, headers, stack, info.get("label", stack)))
    async_add_entities(entities, True)


class ProxmoxHostUpdate(CoordinatorEntity, UpdateEntity):
    """Update entity for the Proxmox host (PVE)."""

    _attr_supported_features = UpdateEntityFeature.INSTALL
    _attr_name = "Proxmox Host (PVE)"
    _attr_unique_id = "proxmox_host_update"

    def __init__(self, coordinator, url: str, headers: dict) -> None:
        super().__init__(coordinator)
        self._url = url
        self._headers = headers

    @property
    def _info(self) -> dict[str, Any]:
        return (self.coordinator.data or {}).get("host") or {}

    @property
    def installed_version(self) -> str | None:
        return "aktuell" if not self._info.get("update_available") else "veraltet"

    @property
    def latest_version(self) -> str | None:
        count = self._info.get("updates", 0)
        return f"{count} Paket(e)" if count > 0 else "aktuell"

    @property
    def release_summary(self) -> str | None:
        pkgs = self._info.get("packages") or []
        return "Ausstehende Pakete:\n- " + "\n- ".join(pkgs) if pkgs else None

    async def async_install(self, version: str | None, backup: bool, **kwargs: Any) -> None:
        async with aiohttp.ClientSession() as session:
            async with session.post(f"{self._url}/update/host", headers=self._headers, timeout=aiohttp.ClientTimeout(total=15)) as resp:
                resp.raise_for_status()
        await asyncio.sleep(5)
        await self.coordinator.async_request_refresh()


class ProxmoxLxcUpdate(CoordinatorEntity, UpdateEntity):
    """Update entity for a Proxmox LXC container."""

    _attr_supported_features = UpdateEntityFeature.INSTALL

    def __init__(self, coordinator, url: str, headers: dict, vmid: str, name: str) -> None:
        super().__init__(coordinator)
        self._url = url
        self._headers = headers
        self._vmid = vmid
        self._attr_name = f"Proxmox LXC {vmid} ({name})"
        self._attr_unique_id = f"proxmox_lxc_update_{vmid}"

    @property
    def _info(self) -> dict[str, Any]:
        return ((self.coordinator.data or {}).get("lxcs") or {}).get(self._vmid, {})

    @property
    def installed_version(self) -> str | None:
        return "aktuell" if not self._info.get("update_available") else "veraltet"

    @property
    def latest_version(self) -> str | None:
        count = self._info.get("updates", 0)
        return f"{count} Paket(e)" if count > 0 else "aktuell"

    @property
    def release_summary(self) -> str | None:
        pkgs = self._info.get("packages") or []
        return "Ausstehende Pakete:\n- " + "\n- ".join(pkgs) if pkgs else None

    async def async_install(self, version: str | None, backup: bool, **kwargs: Any) -> None:
        async with aiohttp.ClientSession() as session:
            async with session.post(f"{self._url}/update/lxc/{self._vmid}", headers=self._headers, timeout=aiohttp.ClientTimeout(total=15)) as resp:
                resp.raise_for_status()
        await asyncio.sleep(5)
        await self.coordinator.async_request_refresh()


class ProxmoxDockerUpdate(CoordinatorEntity, UpdateEntity):
    """Update entity for a Docker Compose stack inside a Proxmox LXC."""

    _attr_supported_features = UpdateEntityFeature.INSTALL

    def __init__(self, coordinator, url: str, headers: dict, stack: str, label: str) -> None:
        super().__init__(coordinator)
        self._url = url
        self._headers = headers
        self._stack = stack
        self._attr_name = f"Proxmox Docker {label}"
        self._attr_unique_id = f"proxmox_docker_update_{stack}"

    @property
    def _info(self) -> dict[str, Any]:
        return ((self.coordinator.data or {}).get("docker") or {}).get(self._stack, {})

    @property
    def installed_version(self) -> str | None:
        return "aktuell" if not self._info.get("update_available") else "veraltet"

    @property
    def latest_version(self) -> str | None:
        count = self._info.get("updates", 0)
        return f"{count} Image(s)" if count > 0 else "aktuell"

    @property
    def release_summary(self) -> str | None:
        imgs = self._info.get("outdated") or []
        return "Neue Images:\n- " + "\n- ".join(imgs) if imgs else None

    async def async_install(self, version: str | None, backup: bool, **kwargs: Any) -> None:
        async with aiohttp.ClientSession() as session:
            async with session.post(f"{self._url}/update/docker/{self._stack}", headers=self._headers, timeout=aiohttp.ClientTimeout(total=15)) as resp:
                resp.raise_for_status()
        await asyncio.sleep(5)
        await self.coordinator.async_request_refresh()
