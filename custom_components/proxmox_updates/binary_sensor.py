"""Binary diagnostics for agent activity and the host reboot flag."""

from __future__ import annotations

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .agent_client import target_is_current
from .coordinator import ProxmoxConfigEntry, ProxmoxCoordinator
from .entity import ProxmoxEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ProxmoxConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Publish agent activity and required reboot as diagnostic entities."""
    async_add_entities(
        [
            ProxmoxFlag(
                entry.runtime_data,
                "Proxmox Neustart erforderlich",
                "proxmox_host_reboot_required",
                "reboot_required",
                BinarySensorDeviceClass.PROBLEM,
                target_flag=True,
            ),
            ProxmoxFlag(
                entry.runtime_data,
                "Proxmox Update läuft",
                "proxmox_updates_running",
                "updating",
                BinarySensorDeviceClass.RUNNING,
            ),
            ProxmoxFlag(
                entry.runtime_data,
                "Proxmox Prüfung läuft",
                "proxmox_updates_checking",
                "checking",
                BinarySensorDeviceClass.RUNNING,
            ),
        ]
    )


class ProxmoxFlag(ProxmoxEntity, BinarySensorEntity):
    """Expose a boolean flag without treating missing target data as healthy."""

    def __init__(
        self,
        coordinator: ProxmoxCoordinator,
        name: str,
        unique_id: str,
        key: str,
        device_class: BinarySensorDeviceClass,
        *,
        target_flag: bool = False,
    ) -> None:
        super().__init__(coordinator, "host", unique_id, name)
        self._key = key
        self._target_flag = target_flag
        self._attr_device_class = device_class

    @property
    def available(self) -> bool:
        return super().available and (
            not self._target_flag or target_is_current(self.coordinator.data, self.info)
        )

    @property
    def is_on(self) -> bool | None:
        data = (self.info or {}) if self._target_flag else self.coordinator.data
        value = data.get(self._key)
        return value if isinstance(value, bool) else None
