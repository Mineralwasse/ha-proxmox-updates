"""Talk to the Proxmox agent through its versioned API."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from hashlib import sha256
from ipaddress import ip_address
import json
import math
import re
from typing import Any, Literal, NotRequired, TypeGuard, TypedDict
from urllib.parse import quote

from aiohttp import ClientError, ClientSession, ClientTimeout
from yarl import URL

from .const import API_VERSION

TargetKind = Literal["host", "lxc", "vm", "docker"]
Action = Literal[
    "check", "update", "reboot", "preview", "plan", "execute-plan", "rollback"
]
JOB_ACTIONS = {
    "check",
    "update",
    "reboot",
    "preview",
    "plan",
    "execute-plan",
    "rollback",
}
TARGET_COLLECTIONS: dict[TargetKind, str] = {
    "lxc": "lxcs",
    "vm": "vms",
    "docker": "docker",
}
_SAFE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}\Z")
_GUEST_ID = re.compile(r"[1-9][0-9]{2,8}\Z")
_INVENTORY_GENERATION = re.compile(r"[0-9a-f]{32}\Z")
_MAX_RESPONSE_BYTES = 8 * 1024 * 1024
_REQUEST_TIMEOUT = ClientTimeout(total=15)
MAX_MAINTENANCE_TARGETS = 64


class PbsBackup(TypedDict, total=False):
    state: str
    verified: bool | None
    age_days: float | None
    storage: str | None
    detail: str | None
    identity: str | None
    storage_identity: str | None
    snapshot: str | None
    verification: str


class RollbackCheckpoint(TypedDict, total=False):
    id: str
    created_at: str


class TargetStatus(TypedDict):
    """Update and availability information for one target."""

    available: bool
    stale: bool
    can_update: bool
    can_reboot: bool
    updates: int
    update_available: bool
    error: str | None
    backup_age_days: float | None
    inspection_state: NotRequired[
        Literal["current", "stopped", "unsupported", "failed", "unknown"]
    ]
    reason: NotRequired[str | None]
    can_preview: NotRequired[bool]
    name: NotRequired[str]
    label: NotRequired[str]
    vmid: NotRequired[str]
    dir: NotRequired[str]
    packages: NotRequired[list[dict[str, str]]]
    changelog: NotRequired[str]
    installed_version: NotRequired[str]
    latest_version: NotRequired[str]
    release_url: NotRequired[str]
    pve_version: NotRequired[str]
    reboot_required: NotRequired[bool]
    disk_pct: NotRequired[float | None]
    ram_pct: NotRequired[float | None]
    pbs_backup: NotRequired[PbsBackup | None]
    rollback: NotRequired[RollbackCheckpoint | None]


class AgentCapabilities(TypedDict):
    """Actions permitted by the configured API key."""

    maintenance: bool
    maintenance_plan: NotRequired[bool]


class AgentStatus(TypedDict):
    """Response from the versioned status API."""

    api_version: int
    agent_id: str
    node_name: str
    inventory_generation: str
    capabilities: AgentCapabilities
    last_check: str | None
    last_error: str | None
    last_result: str
    checking: bool
    updating: bool
    total_updates: int
    progress: float | None
    progress_text: str | None
    backup_age_days: NotRequired[float | None]
    stale: NotRequired[bool]
    active_job: NotRequired[str | None]
    host: TargetStatus
    lxcs: dict[str, TargetStatus]
    vms: dict[str, TargetStatus]
    docker: dict[str, TargetStatus]


class AgentJob(TypedDict):
    """State and result of an agent operation."""

    id: str
    action: Action
    target: str
    state: Literal["queued", "running", "succeeded", "failed"]
    progress: float | None
    detail: str
    error: str | None
    result: NotRequired[dict[str, Any] | None]


class AgentError(Exception):
    """The agent is unavailable or refused a request."""

    def __init__(self, status: int | None = None) -> None:
        super().__init__("The Proxmox agent request failed")
        self.status = status


class AgentAuthError(AgentError):
    """The provided API key is invalid."""


class AgentProtocolError(AgentError):
    """The response does not match the supported agent contract."""


def validate_url(value: str) -> URL:
    """Get an HTTP or HTTPS base URL. Cleartext is limited to loopback."""
    try:
        url = URL(value.strip().rstrip("/"))
        host = url.host
        port = url.port
        if (
            url.scheme not in {"http", "https"}
            or not host
            or url.user is not None
            or url.password is not None
            or url.query_string
            or url.fragment
            or not port
            or port > 65535
            or "\\" in value
            or any(ord(char) < 32 or ord(char) == 127 for char in value)
        ):
            raise ValueError
        if url.scheme == "http" and not ip_address(host).is_loopback:
            raise ValueError
    except ValueError:
        raise ValueError("Use HTTPS, or HTTP to a literal loopback address") from None
    return url


def validate_key(value: str) -> str:
    """Accept an API key that is safe as an HTTP header value."""
    if not 1 <= len(value) <= 256 or any(not 33 <= ord(char) <= 126 for char in value):
        raise ValueError("Enter a valid API key")
    return value


def valid_inventory_generation(value: object) -> TypeGuard[str]:
    """Validate the opaque generation token issued by the agent."""
    return isinstance(value, str) and _INVENTORY_GENERATION.fullmatch(value) is not None


def split_target(target: str) -> tuple[TargetKind, str] | None:
    """Return a canonical supported individual target."""
    if target == "host":
        return "host", ""
    kind, separator, identifier = target.partition("/")
    if not separator:
        return None
    if kind in {"lxc", "vm"} and _GUEST_ID.fullmatch(identifier):
        return kind, identifier
    if (
        kind == "docker"
        and 1 <= len(identifier) <= 128
        and identifier.isprintable()
        and identifier not in {".", ".."}
        and "/" not in identifier
        and "\\" not in identifier
    ):
        return "docker", identifier
    return None


def action_route(action: Action, target: str | None) -> str | None:
    """Build only supported API routes."""
    if action == "check":
        return "/check" if target is None else None
    if action == "plan":
        return "/plan" if target is None else None
    if action == "execute-plan":
        return f"/execute-plan/{target}" if valid_inventory_generation(target) else None
    if action == "update" and target == "all":
        return "/update/all"
    parsed = split_target(target) if target else None
    if parsed is None:
        return None
    if action == "reboot" and parsed[0] not in {"lxc", "vm"}:
        return None
    if action == "rollback":
        return f"/rollback/{target}" if parsed[0] == "docker" else None
    if action not in {"update", "reboot", "preview"}:
        return None
    return f"/{action}/{target}"


def valid_operation_id(value: object) -> TypeGuard[str]:
    """Validate an opaque agent-issued operation ID."""
    return isinstance(value, str) and _SAFE_ID.fullmatch(value) is not None


def selected_targets(targets: list[str] | None) -> list[str]:
    """Validate an explicit list of distinct individual targets."""
    if (
        not targets
        or len(set(targets)) != len(targets)
        or any(split_target(target) is None for target in targets)
    ):
        raise ValueError(
            "Confirm a non-empty, unique list of individual update targets"
        )
    return targets


def update_selection_digest(targets: list[str] | None) -> str:
    """Bind the final batch to the exact list that the administrator approved."""
    return sha256("\n".join(sorted(selected_targets(targets))).encode()).hexdigest()


def get_target(status: AgentStatus, target: str) -> TargetStatus | None:
    """Find one exact target in a validated status."""
    if target == "host":
        return status["host"]
    parsed = split_target(target)
    if parsed is None:
        return None
    kind, identifier = parsed
    targets = {"lxc": status["lxcs"], "vm": status["vms"], "docker": status["docker"]}
    return targets[kind].get(identifier)


def target_is_current(status: AgentStatus, target: TargetStatus | None) -> bool:
    """Indicate whether status belongs to a successful, usable inspection."""
    return bool(
        status["last_check"]
        and not status.get("stale", False)
        and target
        and target["available"]
        and not target["stale"]
        and not target["error"]
        and target.get("inspection_state", "current") == "current"
    )


def safe_release_url(value: str | None) -> str | None:
    """Return an absolute web URL suitable for a release link."""
    if not value:
        return None
    try:
        url = URL(value)
        if (
            url.scheme in {"http", "https"}
            and url.host
            and url.user is None
            and url.password is None
        ):
            return str(url)
    except ValueError:
        pass
    return None


def _text_or_none(value: object) -> bool:
    return value is None or isinstance(value, str)


def _number_or_none(value: object) -> bool:
    return value is None or (
        type(value) in {int, float} and abs(value) <= 10**12 and math.isfinite(value)
    )


def _target_valid(value: object) -> bool:
    if not isinstance(value, dict):
        return False
    backup = value.get("pbs_backup")
    checkpoint = value.get("rollback")
    return (
        all(
            type(value.get(key)) is bool
            for key in (
                "available",
                "stale",
                "can_update",
                "can_reboot",
                "update_available",
            )
        )
        and type(value.get("updates")) is int
        and value["updates"] >= 0
        and "error" in value
        and _text_or_none(value["error"])
        and "backup_age_days" in value
        and _number_or_none(value["backup_age_days"])
        and ("reason" not in value or _text_or_none(value["reason"]))
        and (
            backup is None
            or (
                isinstance(backup, dict)
                and isinstance(backup.get("state"), str)
                and (backup.get("verified") is None or type(backup["verified"]) is bool)
                and _number_or_none(backup.get("age_days"))
                and _text_or_none(backup.get("storage"))
                and _text_or_none(backup.get("detail"))
                and _text_or_none(backup.get("identity"))
                and _text_or_none(backup.get("storage_identity"))
                and _text_or_none(backup.get("snapshot"))
                and _text_or_none(backup.get("verification"))
            )
        )
        and (
            checkpoint is None
            or (
                isinstance(checkpoint, dict)
                and valid_operation_id(checkpoint.get("id"))
                and _text_or_none(checkpoint.get("created_at"))
            )
        )
        and (
            "inspection_state" not in value
            or value["inspection_state"]
            in ("current", "stopped", "unsupported", "failed", "unknown")
        )
    )


def _status_valid(value: dict[str, Any]) -> bool:
    if type(value.get("api_version")) is not int or value["api_version"] != API_VERSION:
        return False
    agent_id = value.get("agent_id")
    capabilities = value.get("capabilities")
    if (
        not isinstance(agent_id, str)
        or not _SAFE_ID.fullmatch(agent_id)
        or not valid_inventory_generation(value.get("inventory_generation"))
        or not isinstance(value.get("node_name"), str)
        or not value["node_name"]
        or not isinstance(capabilities, dict)
        or type(capabilities.get("maintenance")) is not bool
        or not isinstance(value.get("last_result"), str)
        or type(value.get("total_updates")) is not int
        or value["total_updates"] < 0
        or not all(type(value.get(key)) is bool for key in ("checking", "updating"))
        or ("stale" in value and type(value["stale"]) is not bool)
        or not all(
            key in value and _text_or_none(value[key])
            for key in ("last_check", "last_error", "progress_text")
        )
        or "progress" not in value
        or not _number_or_none(value["progress"])
        or not _target_valid(value.get("host"))
        or (
            value.get("active_job") is not None
            and not (
                isinstance(value["active_job"], str)
                and _SAFE_ID.fullmatch(value["active_job"])
            )
        )
    ):
        return False
    for kind, collection in TARGET_COLLECTIONS.items():
        targets = value.get(collection)
        if not isinstance(targets, dict) or not all(
            split_target(f"{kind}/{identifier}") and _target_valid(target)
            for identifier, target in targets.items()
        ):
            return False
    return True


class AgentClient:
    """An authenticated API session without credential-bearing redirects."""

    def __init__(self, session: ClientSession, url: str, api_key: str) -> None:
        self._session = session
        self._url = validate_url(url)
        self._headers = {"X-API-Key": validate_key(api_key)}

    async def _request(
        self,
        method: str,
        path: str,
        expected: int,
        *,
        extra_headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        url = self._url.with_path(self._url.path.rstrip("/") + path)
        headers = self._headers | (extra_headers or {})
        try:
            async with self._session.request(
                method,
                url,
                headers=headers,
                timeout=_REQUEST_TIMEOUT,
                allow_redirects=False,
            ) as response:
                if response.status == 401:
                    raise AgentAuthError(response.status)
                if response.status != expected:
                    raise AgentError(response.status)
                if response.content_type != "application/json":
                    raise AgentProtocolError
                body = bytearray()
                async for chunk in response.content.iter_chunked(64 * 1024):
                    body.extend(chunk)
                    if len(body) > _MAX_RESPONSE_BYTES:
                        raise AgentProtocolError
                result = json.loads(body, parse_constant=self._reject_json_constant)
        except (ClientError, TimeoutError) as err:
            raise AgentError from err
        except (ValueError, RecursionError) as err:
            raise AgentProtocolError from err
        if not isinstance(result, dict):
            raise AgentProtocolError
        return result

    @staticmethod
    def _reject_json_constant(value: str) -> None:
        raise ValueError(f"{value} is not valid JSON")

    async def status(self) -> AgentStatus:
        """Fetch and validate an agent status response."""
        result = await self._request("GET", "/status", 200)
        if not _status_valid(result):
            raise AgentProtocolError
        return result

    async def start(
        self,
        action: Action,
        target: str | None = None,
        *,
        expected_targets: list[str] | None = None,
        inventory_generation: str | None = None,
        checkpoint_id: str | None = None,
    ) -> str:
        """Request one supported operation and return its job ID."""
        path = action_route(action, target)
        if path is None:
            raise ValueError("The operation does not support this target")
        headers = {}
        if action != "check":
            if not valid_inventory_generation(inventory_generation):
                raise ValueError(
                    "Refresh the Proxmox inventory before submitting a maintenance action"
                )
            headers["X-Inventory-Generation"] = inventory_generation
        if action == "update" and target == "all":
            headers["X-Update-Selection"] = update_selection_digest(expected_targets)
        elif action == "plan":
            targets = selected_targets(expected_targets)
            encoded = ",".join(quote(item, safe="") for item in targets)
            if (
                len(targets) > MAX_MAINTENANCE_TARGETS
                or len(encoded) > 4096
                or ("host" in targets and len(targets) != 1)
            ):
                raise ValueError(
                    "Select up to 64 targets and plan host maintenance separately"
                )
            headers["X-Maintenance-Targets"] = encoded
        elif expected_targets is not None:
            raise ValueError("The operation does not support a batch target selection")
        if action == "rollback":
            if not valid_operation_id(checkpoint_id):
                raise ValueError("Confirm a valid rollback checkpoint")
            headers["X-Rollback-Checkpoint"] = checkpoint_id
        elif checkpoint_id is not None:
            raise ValueError("The operation does not support a rollback checkpoint")
        result = await self._request("POST", path, 202, extra_headers=headers)
        job_id = result.get("job_id")
        if not isinstance(job_id, str) or not _SAFE_ID.fullmatch(job_id):
            raise AgentProtocolError
        return job_id

    async def job(self, job_id: str) -> AgentJob:
        """Fetch the current state of one previously accepted job."""
        if not _SAFE_ID.fullmatch(job_id):
            raise ValueError("Invalid job ID")
        result = await self._request("GET", f"/jobs/{job_id}", 200)
        if (
            result.get("id") != job_id
            or result.get("state") not in {"queued", "running", "succeeded", "failed"}
            or not isinstance(result.get("detail"), str)
            or not isinstance(result.get("target"), str)
            or result.get("action") not in JOB_ACTIONS
            or "error" not in result
            or not _text_or_none(result["error"])
            or "progress" not in result
            or not _number_or_none(result["progress"])
            or (
                "result" in result
                and result["result"] is not None
                and not isinstance(result["result"], dict)
            )
        ):
            raise AgentProtocolError
        return result

    async def wait(
        self,
        job_id: str,
        timeout: int = 1800,
        *,
        on_update: Callable[[AgentJob], None] | None = None,
    ) -> AgentJob:
        """Wait for a specific job to finish without re-submitting the operation."""
        async with asyncio.timeout(timeout):
            while True:
                try:
                    job = await self.job(job_id)
                except AgentError as err:
                    if isinstance(err, AgentProtocolError) or (
                        err.status is not None and err.status < 500
                    ):
                        raise
                    await asyncio.sleep(2)
                    continue
                if on_update is not None:
                    on_update(job)
                if job["state"] in {"succeeded", "failed"}:
                    return job
                await asyncio.sleep(2)
