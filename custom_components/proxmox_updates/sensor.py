"""Status, resource, progress, and backup age sensors for Proxmox Host, LXCs, VMs & Docker."""
from __future__ import annotations

from homeassistant.components.sensor import SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import DOMAIN


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up status and metric sensors dynamically from a config entry."""
    coordinator = hass.data[DOMAIN][entry.entry_id]["coordinator"]
    known_lxcs: set[str] = set()
    known_vms: set[str] = set()

    async_add_entities([
        ProxmoxRootSensor(coordinator, "Proxmox Updates Gesamt", "proxmox_updates_total", "total_updates", "mdi:package-up"),
        ProxmoxRootSensor(coordinator, "Proxmox Update Status", "proxmox_updates_last_result", "last_result", "mdi:information-outline"),
        ProxmoxRootSensor(coordinator, "Proxmox Letzte Prüfung", "proxmox_updates_last_check", "last_check", "mdi:clock-check-outline"),
        ProxmoxRootSensor(coordinator, "Proxmox Letzter Fehler", "proxmox_updates_last_error", "last_error", "mdi:alert-circle-outline"),
        ProxmoxRootSensor(coordinator, "Proxmox Backup Alter", "proxmox_backup_age_days", "backup_age_days", "mdi:backup-restore", "Tage"),
        ProxmoxRootSensor(coordinator, "Proxmox Fortschritt", "proxmox_updates_progress", "progress", "mdi:progress-clock", "%"),
        ProxmoxRootSensor(coordinator, "Proxmox Fortschritt Text", "proxmox_updates_progress_text", "progress_text", "mdi:text-short"),
        ProxmoxNestedSensor(coordinator, "Proxmox Host Disk", "proxmox_host_disk_pct", ("host", "disk_pct"), "mdi:harddisk", "%"),
        ProxmoxNestedSensor(coordinator, "Proxmox Host RAM", "proxmox_host_ram_pct", ("host", "ram_pct"), "mdi:memory", "%"),
    ])

    @callback
    def _discover_new() -> None:
        new_entities: list[SensorEntity] = []
        for vmid, info in ((coordinator.data or {}).get("lxcs") or {}).items():
            if vmid not in known_lxcs:
                known_lxcs.add(vmid)
                name = info.get("name", vmid)
                new_entities.append(ProxmoxNestedSensor(coordinator, f"Proxmox LXC {vmid} ({name}) Disk", f"proxmox_lxc_{vmid}_disk_pct", ("lxcs", vmid, "disk_pct"), "mdi:harddisk", "%"))
                new_entities.append(ProxmoxNestedSensor(coordinator, f"Proxmox LXC {vmid} ({name}) RAM", f"proxmox_lxc_{vmid}_ram_pct", ("lxcs", vmid, "ram_pct"), "mdi:memory", "%"))
        for vmid, info in ((coordinator.data or {}).get("vms") or {}).items():
            if vmid not in known_vms:
                known_vms.add(vmid)
                name = info.get("name", vmid)
                new_entities.append(ProxmoxNestedSensor(coordinator, f"Proxmox VM {vmid} ({name}) Disk", f"proxmox_vm_{vmid}_disk_pct", ("vms", vmid, "disk_pct"), "mdi:harddisk", "%"))
                new_entities.append(ProxmoxNestedSensor(coordinator, f"Proxmox VM {vmid} ({name}) RAM", f"proxmox_vm_{vmid}_ram_pct", ("vms", vmid, "ram_pct"), "mdi:memory", "%"))
        if new_entities:
            async_add_entities(new_entities)

    _discover_new()
    entry.async_on_unload(coordinator.async_add_listener(_discover_new))


class ProxmoxRootSensor(CoordinatorEntity, SensorEntity):
    """Sensor exposing a top-level field from /status."""

    def __init__(self, coordinator, name: str, unique_id: str, field: str, icon: str, unit: str | None = None) -> None:
        super().__init__(coordinator)
        self._attr_name = name
        self._attr_unique_id = unique_id
        self._field = field
        self._attr_icon = icon
        self._attr_native_unit_of_measurement = unit

    @property
    def native_value(self):
        return (self.coordinator.data or {}).get(self._field)


class ProxmoxNestedSensor(CoordinatorEntity, SensorEntity):
    """Sensor exposing a nested field from /status."""

    def __init__(self, coordinator, name: str, unique_id: str, path: tuple, icon: str, unit: str | None = None) -> None:
        super().__init__(coordinator)
        self._attr_name = name
        self._attr_unique_id = unique_id
        self._path = path
        self._attr_icon = icon
        self._attr_native_unit_of_measurement = unit

    @property
    def native_value(self):
        val = self.coordinator.data or {}
        for k in self._path:
            if not isinstance(val, dict):
                return None
            val = val.get(k)
        return val
