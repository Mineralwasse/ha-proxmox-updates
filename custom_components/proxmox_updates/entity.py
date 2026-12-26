"""Common node identity, target lookup and dynamic discovery."""

from __future__ import annotations

from collections.abc import Callable, Iterable

from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .agent_client import TargetKind, TargetStatus, get_target, split_target
from .const import DOMAIN
from .coordinator import ProxmoxConfigEntry, ProxmoxCoordinator

_TARGET_LABEL = {"host": "Host (PVE)", "lxc": "LXC", "vm": "VM", "docker": "Docker"}


def target_label(kind: TargetKind, identifier: str, info: TargetStatus | None) -> str:
    """Keep the original entity names where known."""
    info = info or {}
    if kind == "host":
        return "Proxmox Host (PVE)"
    if kind == "docker":
        return f"Proxmox Docker {info.get('label') or info.get('name') or identifier}"
    return (
        f"Proxmox {_TARGET_LABEL[kind]} {identifier} ({info.get('name') or identifier})"
    )


class ProxmoxEntity(CoordinatorEntity[ProxmoxCoordinator]):
    """An entity with node-scoped registry identity and device grouping."""

    def __init__(
        self, coordinator: ProxmoxCoordinator, target: str, legacy_id: str, name: str
    ) -> None:
        super().__init__(coordinator)
        status = coordinator.data
        agent_id = status["agent_id"]
        self.target = target
        self._attr_unique_id = f"{agent_id}:{legacy_id}"
        self._attr_name = name
        device_name = status["node_name"]
        if target != "host" and (parsed := split_target(target)):
            device_name = target_label(*parsed, self.info)
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, f"{agent_id}:{target}")},
            name=device_name,
            manufacturer="Proxmox",
            via_device=(DOMAIN, f"{agent_id}:host") if target != "host" else None,
        )

    @property
    def info(self) -> TargetStatus | None:
        """Return the target record, or none if the target has disappeared."""
        return get_target(self.coordinator.data, self.target)


@callback
def async_discover_targets(
    entry: ProxmoxConfigEntry,
    add_entities: AddEntitiesCallback,
    factory: Callable[[TargetKind, str, TargetStatus], Iterable[Entity]],
) -> None:
    """Register entities exactly once per target and keep their stable names."""
    coordinator = entry.runtime_data
    known: set[tuple[TargetKind, str]] = set()

    @callback
    def discover() -> None:
        status = coordinator.data
        new_entities = []
        collections: tuple[tuple[TargetKind, dict[str, TargetStatus]], ...] = (
            ("host", {"": status["host"]}),
            ("lxc", status["lxcs"]),
            ("vm", status["vms"]),
            ("docker", status["docker"]),
        )
        for kind, targets in collections:
            for identifier, info in targets.items():
                key = kind, identifier
                if key not in known:
                    known.add(key)
                    new_entities.extend(factory(kind, identifier, info))
        if new_entities:
            add_entities(new_entities)

    discover()
    entry.async_on_unload(coordinator.async_add_listener(discover))


def target_path(kind: TargetKind, identifier: str) -> str:
    """Produce the agent route identifier for a known target."""
    return f"{kind}/{identifier}" if identifier else kind
