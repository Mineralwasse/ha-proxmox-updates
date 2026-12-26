"""Diagnostic sensors for node status and discovered guest resources."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.sensor import SensorEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .agent_client import TargetKind, TargetStatus, target_is_current
from .coordinator import ProxmoxConfigEntry, ProxmoxCoordinator
from .entity import ProxmoxEntity, async_discover_targets, target_label, target_path


@dataclass(frozen=True)
class SensorField:
    name: str
    legacy_id: str
    key: str
    icon: str
    unit: str | None = None


_ROOT_FIELDS = (
    SensorField(
        "Proxmox Updates Gesamt",
        "proxmox_updates_total",
        "total_updates",
        "mdi:package-up",
    ),
    SensorField(
        "Proxmox Update Status",
        "proxmox_updates_last_result",
        "last_result",
        "mdi:information-outline",
    ),
    SensorField(
        "Proxmox Letzte Prüfung",
        "proxmox_updates_last_check",
        "last_check",
        "mdi:clock-check-outline",
    ),
    SensorField(
        "Proxmox Letzter Fehler",
        "proxmox_updates_last_error",
        "last_error",
        "mdi:alert-circle-outline",
    ),
    SensorField(
        "Proxmox Backup Alter",
        "proxmox_backup_age_days",
        "backup_age_days",
        "mdi:backup-restore",
        "d",
    ),
    SensorField(
        "Proxmox Fortschritt",
        "proxmox_updates_progress",
        "progress",
        "mdi:progress-clock",
        "%",
    ),
    SensorField(
        "Proxmox Fortschritt Text",
        "proxmox_updates_progress_text",
        "progress_text",
        "mdi:text-short",
    ),
)
_RESOURCE_FIELDS = (
    ("Disk", "disk_pct", "mdi:harddisk", "%"),
    ("RAM", "ram_pct", "mdi:memory", "%"),
    ("Backup Alter", "backup_age_days", "mdi:backup-restore", "d"),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ProxmoxConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Expose the node summary and available target metrics."""
    coordinator = entry.runtime_data
    async_add_entities(
        ProxmoxStatusSensor(coordinator, "host", field, root=True)
        for field in _ROOT_FIELDS
    )

    def factory(
        kind: TargetKind, identifier: str, info: TargetStatus
    ) -> Iterable[SensorEntity]:
        if kind == "docker":
            return
        path = target_path(kind, identifier)
        for suffix, key, icon, unit in _RESOURCE_FIELDS:
            if kind == "host" and key == "backup_age_days":
                continue
            prefix = (
                "Proxmox Host"
                if kind == "host"
                else target_label(kind, identifier, info)
            )
            identity = f"{kind}_{identifier}" if identifier else kind
            field = SensorField(
                f"{prefix} {suffix}", f"proxmox_{identity}_{key}", key, icon, unit
            )
            yield ProxmoxStatusSensor(coordinator, path, field)

    async_discover_targets(entry, async_add_entities, factory)


class ProxmoxStatusSensor(ProxmoxEntity, SensorEntity):
    """Use one field mapping for all status and resource sensors."""

    def __init__(
        self,
        coordinator: ProxmoxCoordinator,
        target: str,
        field: SensorField,
        *,
        root: bool = False,
    ) -> None:
        super().__init__(coordinator, target, field.legacy_id, field.name)
        self._field = field
        self._root = root
        self._attr_icon = field.icon
        self._attr_native_unit_of_measurement = field.unit

    @property
    def available(self) -> bool:
        return super().available and (
            self._root or target_is_current(self.coordinator.data, self.info)
        )

    @property
    def native_value(self) -> Any:
        key = self._field.key
        status = self.coordinator.data
        if not self._root:
            return (self.info or {}).get(key)
        if key == "total_updates":
            if not status["last_check"] or status.get("stale"):
                return None
            targets = (
                status["host"],
                *status["lxcs"].values(),
                *status["vms"].values(),
                *status["docker"].values(),
            )
            if any(
                info["error"]
                or info.get("inspection_state") in {"failed", "unknown"}
                or (info["available"] and info["stale"])
                for info in targets
            ):
                return None
        return status.get(key)
