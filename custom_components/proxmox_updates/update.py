"""Native Update entities for Proxmox Host, LXCs, VMs, and Docker Compose stacks."""
from __future__ import annotations

import asyncio
from typing import Any

import aiohttp
from homeassistant.components.update import UpdateEntity, UpdateEntityFeature
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import DOMAIN


def _apt_versions(info: dict[str, Any]) -> tuple[str, str]:
    pkgs = info.get("packages") or []
    count = info.get("updates", 0)
    if count == 1 and pkgs and isinstance(pkgs[0], dict):
        p = pkgs[0]
        if p.get("installed") and p.get("latest"):
            return p["installed"], p["latest"]
    if count > 0:
        return "veraltet", f"{count} Paket(e)"
    return "aktuell", "aktuell"


def _apt_summary(info: dict[str, Any]) -> str | None:
    if info.get("changelog"):
        return info["changelog"]
    pkgs = info.get("packages") or []
    if not pkgs:
        return None
    lines = []
    for p in pkgs:
        if isinstance(p, dict):
            lines.append(f"- **{p.get('name')}**: `{p.get('installed', '')}` → `{p.get('latest', '')}`")
        else:
            lines.append(f"- {p}")
    return "\n".join(lines)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Proxmox update entities dynamically from a config entry."""
    data = hass.data[DOMAIN][entry.entry_id]
    coordinator = data["coordinator"]
    url = data["url"]
    headers = data["headers"]

    known_lxcs: set[str] = set()
    known_vms: set[str] = set()
    known_docker: set[str] = set()

    async_add_entities([ProxmoxHostUpdate(coordinator, url, headers)], True)

    @callback
    def _discover_new() -> None:
        status = coordinator.data or {}
        new_entities: list[UpdateEntity] = []
        for vmid, info in (status.get("lxcs") or {}).items():
            if vmid not in known_lxcs:
                known_lxcs.add(vmid)
                new_entities.append(ProxmoxLxcUpdate(coordinator, url, headers, vmid, info.get("name", vmid)))
        for vmid, info in (status.get("vms") or {}).items():
            if vmid not in known_vms:
                known_vms.add(vmid)
                new_entities.append(ProxmoxVmUpdate(coordinator, url, headers, vmid, info.get("name", vmid)))
        for stack, info in (status.get("docker") or {}).items():
            if stack not in known_docker:
                known_docker.add(stack)
                new_entities.append(ProxmoxDockerUpdate(coordinator, url, headers, stack, info.get("label", stack)))
        if new_entities:
            async_add_entities(new_entities, True)

    _discover_new()
    entry.async_on_unload(coordinator.async_add_listener(_discover_new))


class ProxmoxHostUpdate(CoordinatorEntity, UpdateEntity):
    """Update entity for the Proxmox host (PVE)."""

    _attr_supported_features = UpdateEntityFeature.INSTALL | UpdateEntityFeature.RELEASE_NOTES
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
        if not self._info.get("update_available") and self._info.get("pve_version"):
            return self._info["pve_version"]
        return _apt_versions(self._info)[0]

    @property
    def latest_version(self) -> str | None:
        if not self._info.get("update_available") and self._info.get("pve_version"):
            return self._info["pve_version"]
        return _apt_versions(self._info)[1]

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {
            "pve_version": self._info.get("pve_version"),
            "kernel": self._info.get("kernel"),
            "uptime": self._info.get("uptime"),
            "load": self._info.get("load"),
            "cpu_temp": self._info.get("cpu_temp"),
            "disk_text": self._info.get("disk_text"),
            "ram_text": self._info.get("ram_text"),
        }

    @property
    def release_summary(self) -> str | None:
        return _apt_summary(self._info)

    async def async_release_notes(self) -> str | None:
        return _apt_summary(self._info)

    async def async_install(self, version: str | None, backup: bool, **kwargs: Any) -> None:
        async with aiohttp.ClientSession() as session:
            async with session.post(f"{self._url}/update/host", headers=self._headers, timeout=aiohttp.ClientTimeout(total=15)) as resp:
                resp.raise_for_status()
        await asyncio.sleep(5)
        await self.coordinator.async_request_refresh()


class ProxmoxLxcUpdate(CoordinatorEntity, UpdateEntity):
    """Update entity for a Proxmox LXC container."""

    _attr_supported_features = UpdateEntityFeature.INSTALL | UpdateEntityFeature.RELEASE_NOTES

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
        return _apt_versions(self._info)[0]

    @property
    def latest_version(self) -> str | None:
        return _apt_versions(self._info)[1]

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {
            "os": self._info.get("os"),
            "ip": self._info.get("ip"),
            "uptime": self._info.get("uptime"),
            "disk_text": self._info.get("disk_text"),
            "ram_text": self._info.get("ram_text"),
        }

    @property
    def release_summary(self) -> str | None:
        return _apt_summary(self._info)

    async def async_release_notes(self) -> str | None:
        return _apt_summary(self._info)

    async def async_install(self, version: str | None, backup: bool, **kwargs: Any) -> None:
        async with aiohttp.ClientSession() as session:
            async with session.post(f"{self._url}/update/lxc/{self._vmid}", headers=self._headers, timeout=aiohttp.ClientTimeout(total=15)) as resp:
                resp.raise_for_status()
        await asyncio.sleep(5)
        await self.coordinator.async_request_refresh()


class ProxmoxVmUpdate(CoordinatorEntity, UpdateEntity):
    """Update entity for a compatible Proxmox VM (QEMU Guest Agent + apt)."""

    _attr_supported_features = UpdateEntityFeature.INSTALL | UpdateEntityFeature.RELEASE_NOTES

    def __init__(self, coordinator, url: str, headers: dict, vmid: str, name: str) -> None:
        super().__init__(coordinator)
        self._url = url
        self._headers = headers
        self._vmid = vmid
        self._attr_name = f"Proxmox VM {vmid} ({name})"
        self._attr_unique_id = f"proxmox_vm_update_{vmid}"

    @property
    def _info(self) -> dict[str, Any]:
        return ((self.coordinator.data or {}).get("vms") or {}).get(self._vmid, {})

    @property
    def installed_version(self) -> str | None:
        return _apt_versions(self._info)[0]

    @property
    def latest_version(self) -> str | None:
        return _apt_versions(self._info)[1]

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {
            "os": self._info.get("os"),
            "ip": self._info.get("ip"),
            "uptime": self._info.get("uptime"),
            "disk_text": self._info.get("disk_text"),
            "ram_text": self._info.get("ram_text"),
            "reboot_required": self._info.get("reboot_required"),
        }

    @property
    def release_summary(self) -> str | None:
        return _apt_summary(self._info)

    async def async_release_notes(self) -> str | None:
        return _apt_summary(self._info)

    async def async_install(self, version: str | None, backup: bool, **kwargs: Any) -> None:
        async with aiohttp.ClientSession() as session:
            async with session.post(f"{self._url}/update/vm/{self._vmid}", headers=self._headers, timeout=aiohttp.ClientTimeout(total=15)) as resp:
                resp.raise_for_status()
        await asyncio.sleep(5)
        await self.coordinator.async_request_refresh()


class ProxmoxDockerUpdate(CoordinatorEntity, UpdateEntity):
    """Update entity for a Docker Compose stack inside a Proxmox LXC."""

    _attr_supported_features = UpdateEntityFeature.INSTALL | UpdateEntityFeature.RELEASE_NOTES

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
        return self._info.get("installed_version") or ("veraltet" if self._info.get("update_available") else "aktuell")

    @property
    def latest_version(self) -> str | None:
        if self._info.get("update_available"):
            return self._info.get("latest_version") or f"{self._info.get('updates', 1)} Image(s)"
        return self.installed_version

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {
            "dir": self._info.get("dir"),
            "vmid": self._info.get("vmid"),
            "images": self._info.get("images") or [],
            "containers_running": self._info.get("containers_running"),
            "containers_total": self._info.get("containers_total"),
        }

    @property
    def release_url(self) -> str | None:
        return self._info.get("release_url") or None

    @property
    def release_summary(self) -> str | None:
        return self._info.get("changelog") or None

    async def async_release_notes(self) -> str | None:
        return self._info.get("changelog") or None

    async def async_install(self, version: str | None, backup: bool, **kwargs: Any) -> None:
        async with aiohttp.ClientSession() as session:
            async with session.post(f"{self._url}/update/docker/{self._stack}", headers=self._headers, timeout=aiohttp.ClientTimeout(total=15)) as resp:
                resp.raise_for_status()
        await asyncio.sleep(5)
        await self.coordinator.async_request_refresh()
