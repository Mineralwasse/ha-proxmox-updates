"""Status sensors for Proxmox LXC & Docker Updates."""
from __future__ import annotations

from homeassistant.components.sensor import SensorEntity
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
    """Set up status sensors from a config entry."""
    coordinator = hass.data[DOMAIN][entry.entry_id]["coordinator"]
    async_add_entities([
        ProxmoxStatusSensor(coordinator, "Proxmox Updates Gesamt", "proxmox_updates_total", "total_updates", "mdi:package-up"),
        ProxmoxStatusSensor(coordinator, "Proxmox Update Status", "proxmox_updates_last_result", "last_result", "mdi:information-outline"),
        ProxmoxStatusSensor(coordinator, "Proxmox Letzte Prüfung", "proxmox_updates_last_check", "last_check", "mdi:clock-check-outline"),
        ProxmoxStatusSensor(coordinator, "Proxmox Letzter Fehler", "proxmox_updates_last_error", "last_error", "mdi:alert-circle-outline"),
    ])


class ProxmoxStatusSensor(CoordinatorEntity, SensorEntity):
    """Simple sensor exposing a field from the agent /status JSON."""

    def __init__(self, coordinator, name: str, unique_id: str, field: str, icon: str) -> None:
        super().__init__(coordinator)
        self._attr_name = name
        self._attr_unique_id = unique_id
        self._field = field
        self._attr_icon = icon

    @property
    def native_value(self):
        return (self.coordinator.data or {}).get(self._field)
