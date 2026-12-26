"""Binary sensors for Proxmox reboot, checking, and active update state."""
from __future__ import annotations

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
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
    """Set up binary sensors from a config entry."""
    coordinator = hass.data[DOMAIN][entry.entry_id]["coordinator"]
    async_add_entities([
        ProxmoxRebootRequiredSensor(coordinator),
        ProxmoxUpdatingSensor(coordinator),
        ProxmoxCheckingSensor(coordinator),
    ])


class ProxmoxRebootRequiredSensor(CoordinatorEntity, BinarySensorEntity):
    """True when the Proxmox host needs a reboot."""

    _attr_name = "Proxmox Neustart erforderlich"
    _attr_unique_id = "proxmox_host_reboot_required"
    _attr_device_class = BinarySensorDeviceClass.PROBLEM

    def __init__(self, coordinator) -> None:
        super().__init__(coordinator)

    @property
    def is_on(self) -> bool:
        return bool(((self.coordinator.data or {}).get("host") or {}).get("reboot_required"))


class ProxmoxUpdatingSensor(CoordinatorEntity, BinarySensorEntity):
    """True while an update job is currently running."""

    _attr_name = "Proxmox Update läuft"
    _attr_unique_id = "proxmox_updates_running"
    _attr_device_class = BinarySensorDeviceClass.RUNNING

    def __init__(self, coordinator) -> None:
        super().__init__(coordinator)

    @property
    def is_on(self) -> bool:
        return bool((self.coordinator.data or {}).get("updating"))


class ProxmoxCheckingSensor(CoordinatorEntity, BinarySensorEntity):
    """True while an update check is currently running."""

    _attr_name = "Proxmox Prüfung läuft"
    _attr_unique_id = "proxmox_updates_checking"
    _attr_device_class = BinarySensorDeviceClass.RUNNING

    def __init__(self, coordinator) -> None:
        super().__init__(coordinator)

    @property
    def is_on(self) -> bool:
        return bool((self.coordinator.data or {}).get("checking"))
