"""Native, node-scoped Proxmox update entities."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from homeassistant.components.update import UpdateEntity, UpdateEntityFeature
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .agent_client import (
    AgentError,
    AgentJob,
    TargetKind,
    TargetStatus,
    safe_release_url,
    target_is_current,
)
from .coordinator import ProxmoxConfigEntry, ProxmoxCoordinator
from .entity import ProxmoxEntity, async_discover_targets, target_label, target_path

_ATTRIBUTES = (
    "pve_version",
    "kernel",
    "uptime",
    "load",
    "cpu_temp",
    "disk_text",
    "ram_text",
    "os",
    "ip",
    "reboot_required",
    "dir",
    "vmid",
    "images",
    "containers_running",
    "containers_total",
    "backup_age_days",
    "pbs_backup",
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ProxmoxConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Expose one native UpdateEntity per known target."""

    def factory(
        kind: TargetKind, identifier: str, info: TargetStatus
    ) -> Iterable[UpdateEntity]:
        yield ProxmoxTargetUpdate(entry.runtime_data, kind, identifier, info)

    async_discover_targets(entry, async_add_entities, factory)


def _string(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def update_versions(info: TargetStatus, kind: TargetKind) -> tuple[str, str]:
    """Represent the agent's result without guessing version order."""
    installed = (
        _string(info.get("installed_version"))
        or _string(info.get("pve_version"))
        or "Current"
    )
    if not info["update_available"]:
        return installed, installed

    count = info["updates"]
    if kind == "docker":
        latest = _string(info.get("latest_version"))
        if latest and latest != installed:
            return installed, latest
        return installed, f"{count} image update(s)"

    packages = info.get("packages")
    if (
        count == 1
        and isinstance(packages, list)
        and packages
        and isinstance(packages[0], dict)
    ):
        old = _string(packages[0].get("installed"))
        new = _string(packages[0].get("latest"))
        if old and new and old != new:
            return old, new
    return installed, f"{count} package update(s)"


class ProxmoxTargetUpdate(ProxmoxEntity, UpdateEntity):
    """Expose Agent decisions in HA and await real completion on install."""

    def __init__(
        self,
        coordinator: ProxmoxCoordinator,
        kind: TargetKind,
        identifier: str,
        info: TargetStatus,
    ) -> None:
        legacy_id = f"proxmox_{kind}_update" + (f"_{identifier}" if identifier else "")
        super().__init__(
            coordinator,
            target_path(kind, identifier),
            legacy_id,
            target_label(kind, identifier, info),
        )
        self.kind = kind
        self._target_identity = self._identity(info)
        self._in_progress = False
        self._progress: float | None = None

    def _identity(self, info: TargetStatus) -> tuple[str | None, ...]:
        if self.kind == "host":
            return ()
        if self.kind == "docker":
            return _string(info.get("vmid")), _string(info.get("dir"))
        return (_string(info.get("name")),)

    @property
    def available(self) -> bool:
        info = self.info
        return bool(
            super().available
            and info
            and target_is_current(self.coordinator.data, info)
            and self._identity(info) == self._target_identity
        )

    @property
    def supported_features(self) -> UpdateEntityFeature:
        support = UpdateEntityFeature.RELEASE_NOTES
        if self._in_progress:
            support |= UpdateEntityFeature.PROGRESS
        info = self.info
        if (
            self.available
            and info
            and info["can_update"]
            and self.coordinator.data["capabilities"]["maintenance"]
        ):
            support |= UpdateEntityFeature.INSTALL | UpdateEntityFeature.PROGRESS
        return support

    @property
    def installed_version(self) -> str | None:
        info = self.info
        return update_versions(info, self.kind)[0] if self.available and info else None

    @property
    def latest_version(self) -> str | None:
        info = self.info
        return update_versions(info, self.kind)[1] if self.available and info else None

    def version_is_newer(self, latest_version: str, installed_version: str) -> bool:
        """Take availability from the agent, including image digest changes."""
        return bool(self.info and self.info["update_available"])

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        info = self.info or {}
        return {key: info[key] for key in _ATTRIBUTES if key in info}

    @property
    def release_url(self) -> str | None:
        return safe_release_url(_string((self.info or {}).get("release_url")))

    @property
    def release_summary(self) -> str | None:
        notes = _string((self.info or {}).get("changelog"))
        return notes[:255] if notes else None

    @property
    def in_progress(self) -> bool:
        return self._in_progress

    @property
    def update_percentage(self) -> float | None:
        return self._progress

    async def async_release_notes(self) -> str | None:
        return _string((self.info or {}).get("changelog"))

    def _apply_progress(self, job: AgentJob) -> None:
        self._progress = job["progress"]
        self.async_write_ha_state()

    async def async_install(
        self, version: str | None, backup: bool, **kwargs: Any
    ) -> None:
        """Install the current update using Home Assistant's admin-only service."""
        if (
            version is not None
            or backup
            or UpdateEntityFeature.INSTALL not in self.supported_features
        ):
            raise HomeAssistantError("The target does not allow this update request")
        self._in_progress = True
        self.async_write_ha_state()
        try:
            job_id = await self.coordinator.client.start(
                "update",
                self.target,
                inventory_generation=self.coordinator.data["inventory_generation"],
            )
            await self.coordinator.async_request_refresh()
            job = await self.coordinator.client.wait(
                job_id, on_update=self._apply_progress
            )
            if job["state"] == "failed":
                raise HomeAssistantError(
                    "The Proxmox update failed. See Proxmox Center for details."
                )
        except AgentError as err:
            raise HomeAssistantError(
                "The Proxmox agent could not complete the update"
            ) from err
        except TimeoutError as err:
            raise HomeAssistantError(
                "The agent did not report completion within 30 minutes. Check the job before retrying."
            ) from err
        finally:
            self._in_progress = False
            self._progress = None
            self.async_write_ha_state()
            await self.coordinator.async_request_refresh()
