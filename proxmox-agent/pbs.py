"""Read Proxmox Backup Server snapshot metadata through configured PVE storages."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
import json
import os
import re
import stat
import time

_STORAGE_ID = re.compile(r"[A-Za-z][A-Za-z0-9_.-]*\Z")
_GUEST_ROUTE = re.compile(r"(?:vm|lxc)/[1-9][0-9]{0,8}\Z")
_IDENTITY = re.compile(r"[0-9a-f]{64}\Z")
_SNAPSHOT = re.compile(
    r"backup/(vm|ct)/([1-9][0-9]{0,8})/(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z)\Z"
)
_MAX_BINDING_BYTES = 1 << 20


class PBSConfigError(ValueError):
    """Invalid local PBS association configuration."""


@dataclass(frozen=True)
class Snapshot:
    storage: str
    volume: str
    kind: str
    vmid: str
    created: int
    verification: str


@dataclass(frozen=True)
class Binding:
    storage: str
    storage_identity: str
    identity: str
    not_before: int


@dataclass(frozen=True)
class PBSInventory:
    snapshots: tuple[Snapshot, ...] = ()
    unavailable_storages: tuple[str, ...] = ()
    storages: tuple[str, ...] = ()
    storage_identities: tuple[tuple[str, str], ...] = ()


def _unique_fields(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise PBSConfigError("Duplicate field in PBS association configuration")
        result[key] = value
    return result


def load_pbs_bindings(path):
    """Load a separately approved PBS storage and time boundary for each guest."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return {}
    except OSError as err:
        raise PBSConfigError("Cannot open PBS association configuration") from err
    try:
        with os.fdopen(fd, "rb") as handle:
            info = os.fstat(handle.fileno())
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.geteuid()
                or info.st_mode & 0o022
            ):
                raise PBSConfigError(
                    "PBS association file must be owned by the agent user and protected from other writers"
                )
            data = handle.read(_MAX_BINDING_BYTES + 1)
        if len(data) > _MAX_BINDING_BYTES:
            raise PBSConfigError("PBS association configuration is too large")
        raw = json.loads(data, object_pairs_hook=_unique_fields)
    except PBSConfigError:
        raise
    except (OSError, ValueError, RecursionError) as err:
        raise PBSConfigError("Cannot read PBS association configuration") from err
    if not isinstance(raw, dict):
        raise PBSConfigError("PBS association configuration must contain an object")
    bindings = {}
    for target, item in raw.items():
        if not _GUEST_ROUTE.fullmatch(target) or not isinstance(item, dict):
            raise PBSConfigError("Invalid guest route in PBS association configuration")
        storage, storage_identity, identity, lower_bound = (
            item.get("storage"),
            item.get("storage_identity"),
            item.get("identity"),
            item.get("not_before"),
        )
        if (
            set(item) != {"storage", "storage_identity", "identity", "not_before"}
            or not isinstance(storage, str)
            or not _STORAGE_ID.fullmatch(storage)
            or not isinstance(storage_identity, str)
            or not _IDENTITY.fullmatch(storage_identity)
            or not isinstance(identity, str)
            or not _IDENTITY.fullmatch(identity)
            or type(lower_bound) is not int
            or lower_bound < 1
        ):
            raise PBSConfigError(
                "Invalid storage, identity or timestamp in PBS association configuration"
            )
        bindings[target] = Binding(storage, storage_identity, identity, lower_bound)
    return bindings


def _snapshot(storage, row):
    if not isinstance(row, dict):
        raise ValueError("Invalid PBS snapshot row")
    volid = row.get("volid")
    if not isinstance(volid, str):
        raise ValueError("Missing PBS volume ID")
    prefix, _, path = volid.partition(":")
    match = _SNAPSHOT.fullmatch(path)
    if prefix != storage or match is None:
        raise ValueError("Unexpected PBS volume ID")
    backup_type, vmid, timestamp = match.groups()
    ctime = int(datetime.fromisoformat(timestamp).timestamp())
    if (
        row.get("format") != f"pbs-{backup_type}"
        or type(row.get("vmid")) is not int
        or str(row["vmid"]) != vmid
        or type(row.get("ctime")) is not int
        or row["ctime"] != ctime
        or ctime <= 0
    ):
        raise ValueError("PBS volume metadata does not match its ID")
    verify = row.get("verification")
    verification = "unknown"
    if (
        isinstance(verify, dict)
        and isinstance(verify.get("upid"), str)
        and verify["upid"].startswith("UPID:")
    ):
        if verify.get("state") in ("ok", "failed"):
            verification = verify["state"]
    return Snapshot(
        storage,
        volid,
        "vm" if backup_type == "vm" else "lxc",
        vmid,
        ctime,
        verification,
    )


def _storage_identity(config):
    server, store, namespace = (
        config.get("server"),
        config.get("datastore"),
        config.get("namespace", ""),
    )
    port = config.get("port", 8007)
    if not all(
        isinstance(value, str) and value for value in (server, store)
    ) or not isinstance(namespace, str):
        raise ValueError("Invalid PBS repository configuration")
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("Invalid PBS port")
    return sha256(
        json.dumps((server, port, store, namespace), separators=(",", ":")).encode()
    ).hexdigest()


def scan_pbs(node, storages, external):
    """List PBS snapshots through pvesh and retain individual storage failures."""
    if not isinstance(node, str) or not re.fullmatch(
        r"[A-Za-z0-9][A-Za-z0-9_.-]*", node
    ):
        raise PBSConfigError("Invalid Proxmox node name for PBS inventory")
    storages = tuple(dict.fromkeys(storages))
    if any(
        not isinstance(storage, str) or not _STORAGE_ID.fullmatch(storage)
        for storage in storages
    ):
        raise PBSConfigError("Invalid storage ID in PBS inventory configuration")
    snapshots, unavailable, identities = [], [], []
    for storage in storages:
        try:
            config = json.loads(
                external(
                    ("pvesh", "get", f"/storage/{storage}", "--output-format", "json"),
                    timeout=30,
                    operation="PBS storage configuration",
                )
            )
            if (
                not isinstance(config, dict)
                or config.get("type") != "pbs"
                or config.get("disable")
            ):
                raise ValueError("Storage is not an enabled PBS storage")
            identity = _storage_identity(config)
            data = json.loads(
                external(
                    (
                        "pvesh",
                        "get",
                        f"/nodes/{node}/storage/{storage}/content",
                        "--content",
                        "backup",
                        "--output-format",
                        "json",
                    ),
                    timeout=135,
                    operation="PBS snapshot inventory",
                )
            )
            if not isinstance(data, list):
                raise ValueError("Invalid PBS inventory")
            parsed = [_snapshot(storage, row) for row in data]
            if len({item.volume for item in parsed}) != len(parsed):
                raise ValueError("Duplicate PBS snapshots in inventory")
        except Exception:
            # The injected command runner raises the agent's own error type. Avoid leaking
            # its diagnostic text, which could contain storage configuration details.
            unavailable.append(storage)
        else:
            snapshots.extend(parsed)
            identities.append((storage, identity))
    return PBSInventory(
        tuple(snapshots), tuple(unavailable), storages, tuple(identities)
    )


def pbs_backup(inventory, bindings, kind, vmid, guest_fingerprint, *, now=None):
    """Check PBS evidence against an operator-confirmed guest configuration.

    An identically recreated configuration can have the same fingerprint. After
    reusing a guest ID, the operator must also advance the association's cutoff.
    """
    current = time.time() if now is None else now
    identity = (
        guest_fingerprint
        if isinstance(guest_fingerprint, str) and _IDENTITY.fullmatch(guest_fingerprint)
        else None
    )
    binding = bindings.get(f"{kind}/{vmid}")
    storage = binding.storage if binding else None
    candidates = (
        item
        for item in inventory.snapshots
        if item.kind == kind
        and item.vmid == vmid
        and item.created <= current
        and (storage is None or item.storage == storage)
    )
    latest = max(
        candidates, key=lambda item: (item.created, item.storage), default=None
    )
    if latest is not None:
        storage = latest.storage
    storage_identity = dict(inventory.storage_identities).get(storage)
    result = {
        "storage": storage,
        "storage_identity": storage_identity,
        "snapshot": latest.volume if latest else None,
        "age_days": (current - latest.created) / 86400 if latest else None,
        "identity": identity,
        "verification": latest.verification if latest else "unknown",
    }
    if binding and (
        storage not in inventory.storages or storage in inventory.unavailable_storages
    ):
        state = "unavailable"
    elif not binding and latest is None:
        state = "unavailable" if inventory.unavailable_storages else "missing"
    elif not binding or identity is None:
        state = "unconfirmed"
    elif identity != binding.identity or storage_identity != binding.storage_identity:
        state = "mismatch"
    elif latest is None or latest.created < binding.not_before:
        state = "missing"
    else:
        state = {"ok": "verified", "failed": "failed", "unknown": "unverified"}[
            latest.verification
        ]
    result["state"] = state
    return result
