#!/usr/bin/env python3
"""Proxmox update agent. Network requests may only select fixed maintenance actions."""

from __future__ import annotations

import copy
import hashlib
import hmac
import ipaddress
import json
import logging
import os
import re
import signal
import socket
import ssl
import subprocess
import tempfile
import threading
import time
import uuid
from collections import OrderedDict
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path, PurePosixPath
from urllib.error import URLError
from urllib.parse import unquote, urlsplit
from urllib.request import Request, urlopen

from compose_rollback import ComposeRollback, RollbackError, RollbackUnavailable
from maintenance import MaintenanceError, cluster_readiness
from pbs import load_pbs_bindings, pbs_backup, scan_pbs

API_VERSION = 2
AGENT_VERSION = "2.1.0"
KINDS = {"lxc": "lxcs", "vm": "vms", "docker": "docker"}
COMPOSE_FILES = (
    "compose.yaml",
    "compose.yml",
    "docker-compose.yml",
    "docker-compose.yaml",
)
APT = ("env", "LC_ALL=C", "DEBIAN_FRONTEND=noninteractive")
APT_REFRESH = (*APT, "apt-get", "-o", "APT::Update::Error-Mode=any", "update", "-qq")
APT_SIMULATE = (*APT, "apt-get", "-s", "dist-upgrade")
APT_INSTALL = (
    *APT,
    "apt-get",
    "-y",
    "--no-remove",
    "-o",
    "Dpkg::Options::=--force-confdef",
    "-o",
    "Dpkg::Options::=--force-confold",
    "dist-upgrade",
)
RUNNING = {"queued", "running"}
MAX_JOBS = 64
BACKUP_NAME = re.compile(
    r"vzdump-(lxc|qemu)-([1-9][0-9]*)-\d{4}_\d{2}_\d{2}-\d{2}_\d{2}_\d{2}"
    r"\.(?:tar|vma)(?:\.(?:zst|lzo|gz|bz2|xz))?\Z"
)
DIGEST = re.compile(r"sha256:[0-9a-f]{64}\Z")
REPOSITORY = re.compile(r"[A-Za-z0-9-]+/[A-Za-z0-9_.-]+\Z")
LOGGER = logging.getLogger("pve-update-agent")


class AgentError(Exception):
    """A safe, user-facing operation failure."""


class UnsupportedTarget(AgentError):
    """The guest is deliberately outside the update policy."""


class RequestError(AgentError):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class Settings:
    token: str
    write_token: str
    bind_host: str
    port: int
    cert: str
    key: str
    state_file: Path
    stacks_file: Path
    backup_dir: Path
    check_interval: int
    max_backup_age: float | None
    allow_host_updates: bool
    node_name: str
    pbs_storages: tuple[str, ...] = ()
    pbs_bindings: Path = Path("/opt/pve-update-agent/pbs-bindings.json")
    require_verified_pbs: bool = False

    @classmethod
    def from_env(cls, env=None):
        env = os.environ if env is None else env
        token = env.get("API_TOKEN", "")
        write_token = env.get("API_WRITE_TOKEN", "")
        if re.fullmatch(r"[!-~]{1,256}", token) is None:
            raise ValueError("Configure a non-empty printable ASCII API_TOKEN")
        if write_token and (
            re.fullmatch(r"[!-~]{1,256}", write_token) is None
            or hmac.compare_digest(token, write_token)
        ):
            raise ValueError(
                "API_WRITE_TOKEN must be printable ASCII and different from API_TOKEN"
            )
        bind_host = env.get("BIND_HOST", "127.0.0.1")
        address = ipaddress.ip_address(bind_host)
        cert = env.get("TLS_CERT_FILE", "")
        key = env.get("TLS_KEY_FILE", "")
        if bool(cert) != bool(key) or (not address.is_loopback and not cert):
            raise ValueError(
                "Configure both TLS_CERT_FILE and TLS_KEY_FILE for non-loopback access"
            )
        port = int(env.get("PORT", "8099"))
        check_interval = int(env.get("CHECK_INTERVAL_SEC", "21600"))
        if not 1 <= port <= 65535 or check_interval < 60:
            raise ValueError(
                "PORT must be valid and CHECK_INTERVAL_SEC must be at least 60"
            )
        backup_age = env.get("UPDATE_MAX_BACKUP_AGE_DAYS", "")
        max_backup_age = float(backup_age) if backup_age else None
        if max_backup_age is not None and not 0 < max_backup_age < float("inf"):
            raise ValueError("UPDATE_MAX_BACKUP_AGE_DAYS must be positive and finite")
        host_updates = env.get("ALLOW_HOST_UPDATES", "false").lower()
        if host_updates not in {"true", "false"}:
            raise ValueError("ALLOW_HOST_UPDATES must be true or false")
        pbs_storages = tuple(
            part.strip()
            for part in env.get("PBS_STORAGE_IDS", "").split(",")
            if part.strip()
        )
        require_pbs = env.get("PBS_REQUIRE_VERIFIED", "false").lower()
        if require_pbs not in {"true", "false"} or (
            require_pbs == "true" and not pbs_storages
        ):
            raise ValueError("PBS_REQUIRE_VERIFIED requires explicit PBS_STORAGE_IDS")
        if len(set(pbs_storages)) != len(pbs_storages) or any(
            not re.fullmatch(r"[A-Za-z][A-Za-z0-9_.-]{0,63}", storage)
            for storage in pbs_storages
        ):
            raise ValueError("Invalid PBS_STORAGE_IDS")
        return cls(
            token,
            write_token,
            bind_host,
            port,
            cert,
            key,
            Path(env.get("STATE_FILE", "/var/lib/pve-update-agent/status.json")),
            Path(env.get("STACKS_FILE", "/opt/pve-update-agent/stacks.json")),
            Path(env.get("BACKUP_DIR", "/var/lib/vz/dump")),
            check_interval,
            max_backup_age,
            host_updates == "true",
            socket.gethostname().split(".", 1)[0],
            pbs_storages,
            Path(
                env.get("PBS_BINDINGS_FILE", "/opt/pve-update-agent/pbs-bindings.json")
            ),
            require_pbs == "true",
        )


@dataclass(frozen=True)
class Target:
    kind: str
    identifier: str = ""
    name: str = ""
    running: bool = True
    vmid: str = ""
    directory: str = ""
    compose_file: str = ""
    profiles: tuple[str, ...] = ()
    approved: bool = True
    repository: str = ""
    guest_name: str = ""
    guest_generation: tuple[int, int] | None = None
    guest_identity: str | None = None
    guest_locked: bool = False

    @property
    def route(self):
        return "host" if self.kind == "host" else f"{self.kind}/{self.identifier}"

    @property
    def guest(self):
        if self.kind == "docker":
            return "lxc", self.vmid
        return self.kind, self.identifier


def now_iso():
    return datetime.now(UTC).isoformat()


def subprocess_result(argv, timeout):
    # The service credentials must never be inherited by package hooks or child commands.
    env = {
        key: os.environ[key]
        for key in (
            "PATH",
            "HOME",
            "LANG",
            "HTTP_PROXY",
            "HTTPS_PROXY",
            "NO_PROXY",
            "http_proxy",
            "https_proxy",
            "no_proxy",
        )
        if key in os.environ
    }
    try:
        return subprocess.run(
            argv,
            capture_output=True,
            stdin=subprocess.DEVNULL,
            text=True,
            errors="replace",
            timeout=timeout,
            env=env,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise AgentError(
            "Command timed out; verify the target before retrying"
        ) from exc
    except OSError as exc:
        raise AgentError(f"Cannot start {argv[0]}") from exc


def external(argv, *, timeout=30, operation=None, accepted=(0,)):
    res = subprocess_result(argv, timeout)
    if res.returncode not in accepted:
        raise AgentError(f"{operation or argv[0]} failed (exit {res.returncode})")
    return res.stdout


def json_payload(raw, operation):
    try:
        return json.loads(raw)
    except (ValueError, TypeError) as exc:
        raise AgentError(f"{operation} returned invalid JSON") from exc


def target_command(target, command, *, timeout=30, operation=None, accepted=(0,)):
    kind, identifier = target.guest
    if kind == "host":
        return external(
            command, timeout=timeout, operation=operation, accepted=accepted
        )
    if kind == "lxc":
        return external(
            ("pct", "exec", identifier, "--", *command),
            timeout=timeout,
            operation=operation or command[0],
            accepted=accepted,
        )
    raw = external(
        (
            "qm",
            "guest",
            "exec",
            identifier,
            "--timeout",
            str(timeout or 0),
            "--",
            *command,
        ),
        timeout=timeout + 10 if timeout is not None else None,
        operation="QEMU Guest Agent",
    )
    result = json_payload(raw, "QEMU Guest Agent")
    if not isinstance(result, dict):
        raise AgentError("QEMU Guest Agent returned invalid command status")
    if not result.get("exited"):
        raise AgentError(
            "Guest command is still running; verify the target before retrying"
        )
    if result.get("signal") or result.get("exitcode") not in accepted:
        raise AgentError(f"{operation or command[0]} failed in guest")
    if result.get("out-truncated") or result.get("err-truncated"):
        raise AgentError("QEMU Guest Agent truncated command output")
    output = result.get("out-data", "")
    if not isinstance(output, str):
        raise AgentError("QEMU Guest Agent returned invalid command output")
    return output


def parse_apt(output):
    count_line = re.search(
        r"^(\d+) upgraded, (\d+) newly installed, (\d+) to remove and \d+ not upgraded\.",
        output,
        re.MULTILINE,
    )
    if count_line is None:
        raise AgentError("APT simulation did not return a valid package plan")
    packages, removals = [], []
    for line in output.splitlines():
        installed = re.match(r"^Inst (\S+)(?: \[([^\]]+)\])? \((\S+)", line)
        removed = re.match(r"^(?:Remv|Purg) (\S+)", line)
        if installed:
            name, old, latest = installed.groups()
            packages.append({"name": name, "installed": old or "", "latest": latest})
        if removed:
            removals.append(removed[1])
    upgrades, installs, remove = map(int, count_line.groups())
    if len(packages) != upgrades + installs or len(removals) != remove:
        raise AgentError("APT simulation did not enumerate all package actions")
    return {"packages": packages, "removals": removals}


def apt_plan(target, refresh=False):
    if refresh:
        target_command(target, APT_REFRESH, timeout=120, operation="APT index refresh")
    return parse_apt(
        target_command(target, APT_SIMULATE, timeout=120, operation="APT simulation")
    )


def apt_supported(target):
    if target.kind == "vm":
        config = external(
            ("qm", "config", target.identifier, "--current", "1"),
            operation="VM configuration",
        )
        options = next(
            (
                line[7:].strip()
                for line in config.splitlines()
                if line.startswith("agent: ")
            ),
            "",
        )
        enabled = options.split(",")
        if not ({"1", "enabled=1"} & set(enabled)):
            raise UnsupportedTarget("QEMU Guest Agent is disabled")
        if any(line.startswith("ostype: win") for line in config.splitlines()):
            raise UnsupportedTarget("Windows guests do not support APT")
    os_release = target_command(
        target, ("cat", "/etc/os-release"), operation="Linux identification"
    )
    os_id = re.search(r'^ID=["\']?([^"\'\s]+)', os_release, re.MULTILINE)
    if not os_id or os_id[1] in {"haos", "hassos", "home-assistant-os"}:
        raise UnsupportedTarget("Unsupported operating system")
    available = target_command(
        target,
        (
            "sh",
            "-c",
            "if command -v apt-get >/dev/null; then echo yes; else echo no; fi",
        ),
        operation="APT detection",
    ).strip()
    if available == "no":
        raise UnsupportedTarget("Guest does not provide APT")
    if available != "yes":
        raise AgentError("APT detection returned an unknown result")
    name = re.search(r"^PRETTY_NAME=(.*)$", os_release, re.MULTILINE)
    return name[1].strip("\"'") if name else os_id[1]


def best_effort(fn):
    try:
        return fn()
    except (AgentError, ValueError, IndexError, OSError):
        return None


def target_metrics(target):
    def disk():
        raw = target_command(target, ("df", "--output=pcent", "/"), timeout=15)
        return int(raw.splitlines()[-1].strip().rstrip("%"))

    def ram():
        raw = target_command(target, ("free", "-b"), timeout=15)
        fields = next(
            (line.split() for line in raw.splitlines() if line.startswith("Mem:")), []
        )
        return round(100 * int(fields[2]) / max(1, int(fields[1])), 1)

    def reboot_required():
        # A wrapper exit code alone is ambiguous for pct; distinguish explicit output.
        raw = target_command(
            target,
            (
                "sh",
                "-c",
                "if test -e /run/reboot-required; then echo yes; else echo no; fi",
            ),
            timeout=10,
        ).strip()
        return {"yes": True, "no": False}.get(raw)

    return {
        "disk_pct": best_effort(disk),
        "ram_pct": best_effort(ram),
        "reboot_required": best_effort(reboot_required),
    }


def scan_backup_ages(directory):
    """Report only completed-looking local archives, never sidecar logs or symlinks."""
    ages = {}
    try:
        for path in directory.iterdir():
            match = BACKUP_NAME.fullmatch(path.name)
            if not match or path.is_symlink() or not path.is_file():
                continue
            stat = path.stat()
            age = (time.time() - stat.st_mtime) / 86400
            if stat.st_size <= 0 or age < 0:
                continue
            kind, identifier = match.groups()
            target = ("vm" if kind == "qemu" else kind, identifier)
            ages[target] = min(age, ages.get(target, age))
    except OSError:
        return None
    return ages


def valid_guest_id(identifier):
    return re.fullmatch(r"[1-9][0-9]{2,8}", identifier) is not None


def valid_stack_id(identifier):
    return (
        isinstance(identifier, str)
        and 1 <= len(identifier) <= 128
        and identifier not in {".", ".."}
        and all(
            character.isprintable() and character not in "/\\"
            for character in identifier
        )
    )


def absolute_guest_path(value):
    return (
        isinstance(value, str)
        and value.startswith("/")
        and "\x00" not in value
        and all(part != ".." for part in PurePosixPath(value).parts)
    )


def guest_config_identity(kind, identifier, config):
    """Fingerprint active guest config independently of vzdump locks and snapshots."""
    fields = {}
    locked = False
    for line in config.splitlines():
        if line.startswith("["):
            break
        name, separator, value = line.partition(":")
        if not separator or name.startswith("#"):
            continue
        if name == "lock":
            locked = bool(value.strip())
        elif name not in {"digest", "parent"}:
            fields[name] = value.strip()
    if not fields:
        return None, locked
    canonical = json.dumps(
        [kind, identifier, fields], sort_keys=True, separators=(",", ":")
    )
    return hashlib.sha256(canonical.encode()).hexdigest(), locked


def guest_config_evidence(node, kind, identifier):
    config = (
        Path("/etc/pve/nodes")
        / node
        / ("lxc" if kind == "lxc" else "qemu-server")
        / f"{identifier}.conf"
    )
    try:
        with config.open() as handle:
            before = os.fstat(handle.fileno())
            identity, locked = guest_config_identity(kind, identifier, handle.read())
            after = config.stat()
        if (before.st_ino, before.st_mtime_ns) == (after.st_ino, after.st_mtime_ns):
            return (after.st_ino, after.st_mtime_ns), identity, locked
    except (OSError, UnicodeError):
        pass
    return None, None, False


def discover_guests(node_name):
    raw = external(
        (
            "pvesh",
            "get",
            "/cluster/resources",
            "--type",
            "vm",
            "--output-format",
            "json",
        )
    )
    inventory = json_payload(raw, "Proxmox inventory")
    if not isinstance(inventory, list):
        raise AgentError("Proxmox inventory returned an invalid object")
    guests = []
    for item in inventory:
        if (
            not isinstance(item, dict)
            or item.get("node") != node_name
            or item.get("template")
        ):
            continue
        kind = {"lxc": "lxc", "qemu": "vm"}.get(item.get("type"))
        identifier = str(item.get("vmid", ""))
        if kind is not None and valid_guest_id(identifier):
            name = str(item.get("name") or identifier)
            generation, identity, locked = guest_config_evidence(
                node_name, kind, identifier
            )
            guests.append(
                Target(
                    kind,
                    identifier,
                    name,
                    item.get("status") == "running",
                    guest_name=name,
                    guest_generation=generation,
                    guest_identity=identity,
                    guest_locked=locked,
                )
            )
    return sorted(guests, key=lambda target: (target.kind, target.identifier))


def configured_stacks(path):
    try:
        raw = path.read_text()
    except FileNotFoundError:
        return []
    except OSError as exc:
        raise AgentError("Cannot read the Docker approval configuration") from exc
    entries = json_payload(raw, "Docker approval configuration")
    if not isinstance(entries, dict):
        raise AgentError("Docker approval configuration must contain an object")
    stacks = []
    seen = set()
    for name, info in entries.items():
        if not valid_stack_id(name) or not isinstance(info, dict):
            raise AgentError("Invalid Docker stack entry")
        vmid, directory = str(info.get("vmid", "")), info.get("dir")
        profiles = info.get("profiles", [])
        compose_file = info.get("file", "")
        if not valid_guest_id(vmid) or not absolute_guest_path(directory):
            raise AgentError(f"Invalid guest ID or directory for Docker stack {name}")
        directory = str(PurePosixPath(directory))
        if compose_file and (
            not isinstance(compose_file, str)
            or compose_file.startswith("/")
            or ".." in PurePosixPath(compose_file).parts
            or "\x00" in compose_file
        ):
            raise AgentError(f"Invalid Compose file for Docker stack {name}")
        if not isinstance(profiles, list) or not all(
            isinstance(profile, str)
            and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", profile)
            for profile in profiles
        ):
            raise AgentError(f"Invalid Compose profile for Docker stack {name}")
        key = (vmid, directory)
        if key in seen:
            raise AgentError(
                "Each guest and Compose project directory may only be approved once"
            )
        seen.add(key)
        stacks.append(
            Target(
                "docker",
                name,
                str(info.get("label") or name),
                vmid=vmid,
                directory=directory,
                compose_file=compose_file,
                profiles=tuple(profiles),
                repository=str(info.get("repo") or ""),
            )
        )
    return stacks


def discovered_stacks(guest, occupied):
    available = target_command(
        guest,
        (
            "sh",
            "-c",
            "if command -v docker >/dev/null; then echo yes; else echo no; fi",
        ),
        timeout=10,
        operation="Docker detection",
    ).strip()
    if available == "no":
        return []
    if available != "yes":
        raise AgentError("Docker detection returned an unknown result")
    target_command(
        guest,
        ("docker", "compose", "version"),
        timeout=10,
        operation="Docker Compose detection",
    )
    names = []
    for filename in COMPOSE_FILES:
        if names:
            names.append("-o")
        names.extend(("-name", filename))
    # The script only selects existing fixed roots. Find receives arguments without evaluation.
    script = (
        "for dir in /opt /srv /root /home; do "
        'if test -d "$dir"; then find "$dir" "$@" || exit $?; fi; done'
    )
    raw = target_command(
        guest,
        (
            "sh",
            "-c",
            script,
            "compose-discovery",
            "-xdev",
            "-maxdepth",
            "4",
            "-type",
            "f",
            "(",
            *names,
            ")",
            "-print0",
        ),
        timeout=45,
        operation="Compose discovery",
    )
    files = sorted(
        (
            PurePosixPath(path)
            for path in raw.split("\x00")
            if absolute_guest_path(path)
        ),
        key=lambda path: (
            str(path.parent),
            COMPOSE_FILES.index(path.name) if path.name in COMPOSE_FILES else 99,
        ),
    )
    results = []
    for path in files:
        if (
            path.name not in COMPOSE_FILES
            or (guest.identifier, str(path.parent)) in occupied
        ):
            continue
        directory = str(path.parent)
        key = (guest.identifier, directory)
        identifier = f"auto-{guest.identifier}-{hashlib.sha256(directory.encode()).hexdigest()[:16]}"
        results.append(
            Target(
                "docker",
                identifier,
                f"{path.parent.name} (CT {guest.identifier})",
                vmid=guest.identifier,
                directory=directory,
                compose_file=path.name,
                approved=False,
                guest_name=guest.guest_name,
                guest_generation=guest.guest_generation,
                guest_identity=guest.guest_identity,
                guest_locked=guest.guest_locked,
            )
        )
        occupied.add(key)
    return results


def compose(target, args, *, timeout=30):
    command = ["docker", "compose", "--project-directory", target.directory]
    if target.compose_file:
        command.extend(
            ("-f", str(PurePosixPath(target.directory) / target.compose_file))
        )
    # Set even for no selected profiles so a guest .env cannot opt into extra services.
    command = [
        "env",
        f"COMPOSE_PROFILES={','.join(target.profiles)}",
        "COMPOSE_REMOVE_ORPHANS=false",
        *command,
    ]
    for profile in target.profiles:
        command.extend(("--profile", profile))
    return target_command(
        target,
        (*command, *args),
        timeout=timeout,
        operation=f"Docker Compose {args[0]}",
    )


def compose_config(target):
    configuration = json_payload(
        compose(target, ("config", "--format", "json")), "Docker Compose config"
    )
    if not isinstance(configuration, dict) or not isinstance(
        configuration.get("services"), dict
    ):
        raise AgentError("Docker Compose returned invalid service data")
    return configuration


def compose_fingerprint(configuration):
    # Keep only an in-memory digest. The resolved Compose configuration can include secrets.
    return hashlib.sha256(
        json.dumps(configuration, sort_keys=True).encode()
    ).hexdigest()


def compose_services(target, configuration):
    services = {
        name: info
        for name, info in configuration["services"].items()
        if isinstance(info, dict)
        and (not info.get("profiles") or set(info["profiles"]) & set(target.profiles))
    }
    if not services:
        raise AgentError("No active Compose services found")
    return services


def compose_ps(target):
    raw = compose(target, ("ps", "--all", "--format", "json"))
    if not raw.strip():
        return []
    try:
        rows = json.loads(raw)
    except ValueError:
        rows = [
            json_payload(line, "Docker Compose status")
            for line in raw.splitlines()
            if line.strip()
        ]
    if isinstance(rows, dict):
        rows = [rows]
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise AgentError("Docker Compose returned invalid container status")
    return rows


def docker_inspect(target, image):
    raw = target_command(
        target, ("docker", "image", "inspect", "--format", "{{json .}}", "--", image)
    )
    info = json_payload(raw, "Docker image information")
    if not isinstance(info, dict) or not isinstance(info.get("Id"), str):
        raise AgentError("Docker returned invalid local image information")
    return info


def remote_digests(target, image, installed):
    raw = target_command(
        target,
        (
            "docker",
            "buildx",
            "imagetools",
            "inspect",
            "--format",
            "{{json .Manifest}}",
            "--",
            image,
        ),
        timeout=40,
        operation="Registry manifest lookup",
    )
    manifest = json_payload(raw, "Registry manifest")
    if not isinstance(manifest, dict):
        raise AgentError("Registry returned invalid image manifest")
    values = [manifest.get("digest")]
    for item in manifest.get("manifests", []):
        platform = item.get("platform") or {}
        if platform.get("os") == installed.get("Os") and platform.get(
            "architecture"
        ) == installed.get("Architecture"):
            variant = installed.get("Variant")
            if not variant or variant == platform.get("variant"):
                values.append(item.get("digest"))
    values = {
        value for value in values if isinstance(value, str) and DIGEST.fullmatch(value)
    }
    if not values:
        raise AgentError("Registry did not return a usable image digest")
    return values


def github_repo(source):
    try:
        parsed = urlsplit(source)
    except ValueError:
        return ""
    if parsed.scheme != "https" or parsed.hostname != "github.com" or parsed.username:
        return ""
    repository = "/".join(parsed.path.strip("/").split("/")[:2]).removesuffix(".git")
    return repository if REPOSITORY.fullmatch(repository) else ""


def release_notes(repository):
    if not REPOSITORY.fullmatch(repository):
        return "", "", ""
    req = Request(
        f"https://api.github.com/repos/{repository}/releases/latest",
        headers={
            "User-Agent": "pve-update-agent",
            "Accept": "application/vnd.github+json",
        },
    )
    try:
        with urlopen(req, timeout=5) as response:
            data = json.loads(response.read(256 * 1024))
        if not isinstance(data, dict):
            return "", "", ""
        tag = str(data.get("tag_name") or "")[:120]
        url = str(data.get("html_url") or "")
        body = str(data.get("body") or "")[:1200]
        return tag, url if github_repo(url) else "", body
    except (OSError, URLError, ValueError):
        return "", "", ""


def image_services(services):
    return {
        name: info["image"]
        for name, info in services.items()
        if not info.get("build") and isinstance(info.get("image"), str)
    }


def docker_plan(target, *, notes=False):
    configuration = compose_config(target)
    services = compose_services(target, configuration)
    rows = compose_ps(target)
    remote_images = image_services(services)
    images = sorted(set(remote_images.values()))
    expected, outdated, sections = {}, [], []
    installed_version = latest_version = release_url = ""
    release_cache = {}
    for image in images:
        inspected = docker_inspect(target, image)
        config = inspected.get("Config") or {}
        labels = config.get("Labels") or {}
        image_version = str(labels.get("org.opencontainers.image.version") or "")
        installed_version = installed_version or image_version
        local = {item.rsplit("@", 1)[-1] for item in inspected.get("RepoDigests") or []}
        if "@" in image:
            # A pinned reference is deliberately immutable.
            expected[image] = [image.rsplit("@", 1)[-1]]
            continue
        if not local:
            raise AgentError(f"Cannot determine the local digest for {image}")
        remote = remote_digests(target, image, inspected)
        expected[image] = sorted(remote)
        # Compare the actual service container as well as today's local tag.
        service_names = {
            service for service, ref in remote_images.items() if ref == image
        }
        for row in rows:
            if row.get("Service") in service_names and row.get("ID"):
                actual = target_command(
                    target,
                    (
                        "docker",
                        "container",
                        "inspect",
                        "--format",
                        "{{.Image}}",
                        "--",
                        row["ID"],
                    ),
                ).strip()
                if actual != inspected["Id"]:
                    local = set()
                    break
        if not remote & local:
            outdated.append(image)
            if notes:
                repo = (
                    github_repo(labels.get("org.opencontainers.image.source", ""))
                    or target.repository
                )
                if repo not in release_cache:
                    release_cache[repo] = release_notes(repo)
                tag, url, body = release_cache[repo]
                latest_version = latest_version or tag
                release_url = release_url or url
                sections.append(
                    f"### `{image}`\n{body or 'New registry digest available.'}"
                )
    return {
        "services": remote_images,
        "images": images,
        "outdated": outdated,
        "expected": expected,
        "installed_version": installed_version or "current",
        "latest_version": latest_version
        or ("New image" if outdated else installed_version or "current"),
        "changelog": "\n\n".join(sections),
        "release_url": release_url,
        "containers_running": sum(row.get("State") == "running" for row in rows),
        "containers_total": len(rows),
        "managed_services": sorted(services),
        "config_fingerprint": compose_fingerprint(configuration),
    }


def compose_replicas(services, rows):
    running = {service: [] for service in services}
    for row in rows:
        service = row.get("Service")
        if service in running:
            identifier = row.get("ID")
            if (
                row.get("State") != "running"
                or not isinstance(identifier, str)
                or not identifier
            ):
                raise AgentError(
                    f"Compose service {service} has a stopped or unidentifiable replica"
                )
            running[service].append(identifier)
    for service, replicas in running.items():
        if not replicas:
            raise AgentError(
                f"Compose service {service} is not running; explicitly start it before updating"
            )
        replicas.sort()
    return running


def docker_update_plan(target):
    plan = docker_plan(target)
    images_by_service = plan["services"]
    if not images_by_service:
        raise AgentError("No registry-backed Compose services can be updated")
    if set(images_by_service) != set(plan["managed_services"]):
        raise AgentError(
            "Stack uses local builds; separate registry-backed services before updating"
        )
    plan["running_replicas"] = compose_replicas(images_by_service, compose_ps(target))
    return plan


def install_docker(target, plan, progress, save_checkpoint=None):
    if not plan["outdated"]:
        return {"updated_images": [], "services": [], "skipped": "Images are current"}
    images_by_service = plan["services"]
    if compose_fingerprint(compose_config(target)) != plan["config_fingerprint"]:
        raise AgentError("Compose configuration changed after the preflight")
    if (
        compose_replicas(images_by_service, compose_ps(target))
        != plan["running_replicas"]
    ):
        raise AgentError("Running Compose containers changed after the preflight")
    progress("Pulling registry images")
    compose(target, ("pull", "--policy", "always"), timeout=600)
    expected_ids = {}
    for image in plan["images"]:
        details = docker_inspect(target, image)
        pulled = {
            value.rsplit("@", 1)[-1] for value in details.get("RepoDigests") or []
        }
        if not pulled.intersection(plan["expected"][image]):
            raise AgentError(
                f"Pulled digest no longer matches the plan for {image}; retry with a fresh plan"
            )
        expected_ids[image] = details["Id"]
    progress("Starting and verifying Compose services")
    if compose_fingerprint(compose_config(target)) != plan["config_fingerprint"]:
        raise AgentError("Compose configuration changed during the image pull")
    if (
        compose_replicas(images_by_service, compose_ps(target))
        != plan["running_replicas"]
    ):
        raise AgentError("Running Compose containers changed during the image pull")
    if save_checkpoint is not None:
        save_checkpoint(expected_ids)
        for image, expected in expected_ids.items():
            if docker_inspect(target, image)["Id"] != expected:
                raise AgentError("A local image tag changed during checkpoint creation")
        if compose_fingerprint(compose_config(target)) != plan["config_fingerprint"]:
            raise AgentError("Compose configuration changed during checkpoint creation")
        if (
            compose_replicas(images_by_service, compose_ps(target))
            != plan["running_replicas"]
        ):
            raise AgentError(
                "Running Compose containers changed during checkpoint creation"
            )
    scales = [
        item
        for name, ids in plan["running_replicas"].items()
        for item in ("--scale", f"{name}={len(ids)}")
    ]
    compose(
        target,
        (
            "up",
            "-d",
            "--no-deps",
            "--no-build",
            "--pull",
            "never",
            "--wait",
            "--wait-timeout",
            "120",
            *scales,
            "--",
            *images_by_service,
        ),
        timeout=None,
    )
    rows = compose_ps(target)
    for service, image in images_by_service.items():
        replicas = [row for row in rows if row.get("Service") == service]
        if len(replicas) != len(plan["running_replicas"][service]):
            raise AgentError(
                f"Compose service {service} has a different replica count after update"
            )
        for row in replicas:
            if row.get("State") != "running" or row.get("Health") not in (
                None,
                "",
                "healthy",
            ):
                raise AgentError(f"Compose service {service} failed its health check")
            actual = target_command(
                target,
                (
                    "docker",
                    "container",
                    "inspect",
                    "--format",
                    "{{.Image}}",
                    "--",
                    row["ID"],
                ),
            ).strip()
            if actual != expected_ids[image]:
                raise AgentError(
                    f"Compose service {service} is not using the verified image"
                )
    return {"updated_images": plan["images"], "services": sorted(images_by_service)}


def atomic_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    name = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.name}.",
            delete=False,
        ) as handle:
            name = handle.name
            json.dump(value, handle, allow_nan=False)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(name, path)
    finally:
        if name:
            Path(name).unlink(missing_ok=True)


class Agent:
    def __init__(self, settings):
        self.settings = settings
        self.lock = threading.Lock()
        self.targets = {}
        self.inventory_generation = uuid.uuid4().hex
        self.jobs = OrderedDict()
        self.plans = {}
        self.checkpoints = {}
        self.pbs_inventory = None
        self.pbs_assignments = {}
        self.rollback = ComposeRollback(
            compose_config=compose_config,
            compose_ps=compose_ps,
            compose_replicas=compose_replicas,
            compose_fingerprint=compose_fingerprint,
            docker_inspect=docker_inspect,
            target_command=target_command,
            command_error=AgentError,
        )
        self.active_id = None
        self.closing = False
        self.idle = threading.Event()
        self.idle.set()
        self.last_check = None
        self.last_result = "idle"
        self.last_error = None
        self.backup_ages = None
        self.inventory_error = None
        self.agent_id = self._identity()
        self._load_cache()

    def _identity(self):
        path = self.settings.state_file.with_name("agent-id.json")
        try:
            value = json.loads(path.read_text())
        except FileNotFoundError:
            value = uuid.uuid4().hex
            atomic_json(path, value)
        if not isinstance(value, str) or not re.fullmatch(r"[a-f0-9]{32}", value):
            raise ValueError("Invalid agent identity file")
        return value

    def _load_cache(self):
        self.cache = {"host": {}, "lxcs": {}, "vms": {}, "docker": {}}
        try:
            cached = json.loads(self.settings.state_file.read_text())
            if not isinstance(cached, dict):
                raise TypeError("Status cache must contain an object")
            self.last_check = (
                cached.get("last_check")
                if isinstance(cached.get("last_check"), str)
                else None
            )
            self.last_result = cached.get("last_result", "idle")
            self.last_error = cached.get("last_error")
            for key in self.cache:
                if isinstance(cached.get(key), dict):
                    self.cache[key] = cached[key]
            if isinstance(cached.get("checkpoints"), dict):
                self.checkpoints = cached["checkpoints"]
            for job in cached.get("recent_jobs", [])[-MAX_JOBS:]:
                if not isinstance(job, dict) or not isinstance(job.get("id"), str):
                    continue
                if job.get("state") in RUNNING:
                    job.update(
                        state="failed",
                        progress=None,
                        error="Agent restarted before job completion",
                    )
                self.jobs[job["id"]] = job
        except FileNotFoundError:
            pass
        except (OSError, ValueError, TypeError):
            LOGGER.warning("Ignoring unreadable update status cache")

    def _persist(self, *, require_storage=False):
        try:
            with self.lock:
                snapshot = copy.deepcopy(
                    {
                        **self.cache,
                        "last_check": self.last_check,
                        "last_result": self.last_result,
                        "last_error": self.last_error,
                        "recent_jobs": list(self.jobs.values()),
                        "checkpoints": self.checkpoints,
                    }
                )
            atomic_json(self.settings.state_file, snapshot)
        except (OSError, ValueError) as exc:
            LOGGER.error("Cannot save update status")
            if require_storage:
                raise RequestError(503, "Cannot store the maintenance job") from exc

    def permission(self, key):
        # Bytes comparison accepts arbitrary header characters without raising on non-ASCII text.
        candidate = key.encode()
        if self.settings.write_token and hmac.compare_digest(
            candidate, self.settings.write_token.encode()
        ):
            return "write"
        if hmac.compare_digest(candidate, self.settings.token.encode()):
            return "read"
        return None

    def _active(self):
        return self.jobs.get(self.active_id)

    def _is_stale(self, checked_at):
        try:
            age = time.time() - datetime.fromisoformat(checked_at).timestamp()
            return not 0 <= age < self.settings.check_interval * 2
        except (ValueError, TypeError, OverflowError, OSError):
            return True

    def _decorate(self, data, target, *, maintenance):
        info = copy.deepcopy(data) if isinstance(data, dict) else {}
        info.setdefault("updates", 0)
        info.setdefault("update_available", False)
        info.setdefault("error", None)
        info.setdefault("inspection_state", "unknown")
        info.setdefault("backup_age_days", None)
        present = target is not None and target.running and not self.inventory_error
        info["available"] = bool(
            present and info.get("supported", False) and info.get("available", False)
        )
        info["stale"] = not info["available"] or self._is_stale(info.get("checked_at"))
        backup_ok = target is not None and self._backup_ok(target)
        writable = maintenance and not info["stale"] and not info["error"] and backup_ok
        info["can_update"] = bool(
            writable and target.approved and not info.get("planned_removals")
        )
        if target and target.kind == "host":
            info["can_update"] &= self.settings.allow_host_updates
        info["can_reboot"] = bool(writable and target.kind in {"lxc", "vm"})
        info["can_preview"] = bool(
            maintenance and not info["stale"] and not info["error"]
        )
        if target and target.kind != "host":
            if self.settings.pbs_storages:
                info["pbs_backup"] = self._pbs_info(target)
            checkpoint = self.checkpoints.get(target.route)
            if (
                maintenance
                and target.kind == "docker"
                and target.approved
                and present
                and backup_ok
                and target.guest_identity is not None
                and not self._is_stale(self.last_check)
                and isinstance(checkpoint, dict)
                and checkpoint.get("target_identity")
                == self._checkpoint_identity(target)
            ):
                info["rollback"] = {
                    key: checkpoint[key]
                    for key in ("id", "created_at")
                    if key in checkpoint
                }
        return info

    @staticmethod
    def _checkpoint_identity(target):
        return [
            target.guest_name,
            target.guest_identity,
            target.vmid,
            target.directory,
            target.compose_file,
            list(target.profiles),
        ]

    def _pbs_scan(self):
        try:
            return (
                scan_pbs(self.settings.node_name, self.settings.pbs_storages, external),
                load_pbs_bindings(self.settings.pbs_bindings),
            )
        except (ValueError, OSError, AgentError):
            LOGGER.warning("Cannot read PBS inventory or guest bindings")
            return None, {}

    def _pbs_info(self, target, scan=None):
        inventory, bindings = (
            (self.pbs_inventory, self.pbs_assignments) if scan is None else scan
        )
        if inventory is None:
            return {"state": "unavailable", "verified": False}
        kind, identifier = target.guest
        result = pbs_backup(
            inventory, bindings, kind, identifier, target.guest_identity
        )
        return dict(result, verified=result.get("state") == "verified")

    def _pbs_policy_ok(self, info):
        age = info.get("age_days")
        maximum = self.settings.max_backup_age
        return info["verified"] and (
            maximum is None or (age is not None and age <= maximum)
        )

    def _backup_ok(self, target):
        threshold = self.settings.max_backup_age
        if target.kind == "host":
            return True
        if self.settings.require_verified_pbs:
            return self._pbs_policy_ok(self._pbs_info(target))
        if threshold is None:
            return True
        age = (self.backup_ages or {}).get(target.guest)
        return age is not None and age <= threshold

    def status(self, maintenance):
        with self.lock:
            current = self._active()
            home = self._decorate(
                self.cache["host"], self.targets.get("host"), maintenance=maintenance
            )
            categories = {
                bucket: {
                    identifier: self._decorate(
                        data,
                        self.targets.get(f"{kind}/{identifier}"),
                        maintenance=maintenance,
                    )
                    for identifier, data in values.items()
                }
                for kind, bucket in KINDS.items()
                if isinstance(values := self.cache[bucket], dict)
            }
            targets = [home] + [
                item for values in categories.values() for item in values.values()
            ]
            available = [
                item for item in targets if not item["stale"] and not item["error"]
            ]
            return {
                "api_version": API_VERSION,
                "agent_version": AGENT_VERSION,
                "agent_id": self.agent_id,
                "inventory_generation": self.inventory_generation,
                "node_name": self.settings.node_name,
                "stale": bool(
                    not self.targets
                    or self.inventory_error
                    or self._is_stale(self.last_check)
                ),
                "capabilities": {
                    "maintenance": maintenance,
                    "maintenance_plan": maintenance,
                    "preview": maintenance,
                    "host_update": maintenance and self.settings.allow_host_updates,
                },
                "last_check": self.last_check,
                "checking": bool(current and current["action"] == "check"),
                "updating": bool(
                    current
                    and current["action"]
                    in {"update", "reboot", "execute-plan", "rollback"}
                ),
                "last_error": self.inventory_error or self.last_error,
                "last_result": self.last_result,
                "host": home,
                **categories,
                "total_updates": sum(
                    bool(item["update_available"]) for item in available
                ),
                "backup_age_days": min((self.backup_ages or {}).values(), default=None),
                "progress": current["progress"] if current else None,
                "progress_text": current["detail"] if current else None,
                "active_job": current["id"] if current else None,
            }

    def job(self, identifier):
        with self.lock:
            return copy.deepcopy(self.jobs.get(identifier))

    def _record(self, target, record):
        if target.kind == "host":
            self.cache["host"] = record
        else:
            self.cache[KINDS[target.kind]][target.identifier] = record

    def _cached(self, target):
        if target.kind == "host":
            return self.cache["host"]
        return self.cache[KINDS[target.kind]].get(target.identifier, {})

    def _inspect(self, target):
        age = (self.backup_ages or {}).get(target.guest)
        info = {
            "name": target.name,
            "backup_age_days": round(age, 2) if age is not None else None,
            "backup_state": "unknown"
            if self.backup_ages is None or target.kind == "host"
            else "found"
            if age is not None
            else "missing",
            "available": target.running,
            "supported": False,
            "error": None,
            "reason": None,
        }
        if target.kind == "docker":
            info.update(
                label=target.name,
                dir=target.directory,
                vmid=target.vmid,
                approved=target.approved,
            )
        if not target.running:
            info.update(
                available=False,
                inspection_state="stopped",
                reason="Guest is not running",
            )
            return info
        try:
            if target.kind == "docker":
                result = docker_plan(target, notes=True)
                info.update(
                    {
                        key: value
                        for key, value in result.items()
                        if key
                        not in {
                            "services",
                            "expected",
                            "managed_services",
                            "config_fingerprint",
                        }
                    }
                )
                count = len(result["outdated"])
            else:
                if target.kind != "host":
                    info["os"] = apt_supported(target)
                    info["vmid"] = target.identifier
                else:
                    info["pve_version"] = best_effort(
                        lambda: external(("pveversion",), timeout=10).splitlines()[0]
                    )
                    info["kernel"] = os.uname().release
                plan = apt_plan(target, refresh=True)
                info.update(target_metrics(target))
                info["packages"] = plan["packages"][:25]
                info["planned_removals"] = plan["removals"][:50]
                info["changelog"] = "\n".join(
                    f"- **{package['name']}**: `{package['installed'] or 'new'}` → `{package['latest']}`"
                    for package in info["packages"]
                )
                count = len(plan["packages"]) + len(plan["removals"])
            info.update(
                checked_at=now_iso(),
                supported=True,
                updates=count,
                update_available=count > 0,
                inspection_state="current",
            )
        except UnsupportedTarget as exc:
            info.update(
                available=False, inspection_state="unsupported", reason=str(exc)
            )
        except AgentError as exc:
            info.update(available=False, inspection_state="failed", error=str(exc))
        return info

    def _record_inspection(self, target, info):
        with self.lock:
            previous = self._cached(target)
            if not info.get("supported"):
                info = dict(previous, **info)
            self._record(target, info)

    def _continue_job(self):
        if self.closing:
            raise AgentError("Agent is shutting down; remaining targets were skipped")

    def _check(self, progress):
        progress("Reading Proxmox inventory")
        guests = discover_guests(self.settings.node_name)
        by_vmid = {guest.identifier: guest for guest in guests if guest.kind == "lxc"}
        configuration_error = None
        discovery_errors = {}
        try:
            stacks = []
            for stack in configured_stacks(self.settings.stacks_file):
                guest = by_vmid.get(stack.vmid)
                stacks.append(
                    replace(
                        stack,
                        running=bool(guest and guest.running),
                        guest_name=guest.guest_name if guest else "",
                        guest_generation=guest.guest_generation if guest else None,
                        guest_identity=guest.guest_identity if guest else None,
                        guest_locked=bool(guest and guest.guest_locked),
                    )
                )
        except AgentError as exc:
            stacks = []
            configuration_error = str(exc)
        occupied = {(stack.vmid, stack.directory) for stack in stacks}
        manual_ids = {stack.identifier for stack in stacks}
        for guest in by_vmid.values():
            self._continue_job()
            if guest.running:
                progress(f"Looking for Compose projects in CT {guest.identifier}")
                try:
                    discovered = discovered_stacks(guest, occupied)
                    stacks.extend(
                        stack
                        for stack in discovered
                        if stack.identifier not in manual_ids
                    )
                except AgentError as exc:
                    discovery_errors[guest.identifier] = str(exc)
        targets = [Target("host", name=self.settings.node_name), *guests, *stacks]
        backups = scan_backup_ages(self.settings.backup_dir)
        pbs_scan = self._pbs_scan() if self.settings.pbs_storages else (None, {})
        with self.lock:
            self.backup_ages = backups
        records = []
        for index, target in enumerate(targets):
            self._continue_job()
            progress(
                f"Checking {target.name or target.route}", 100 * index / len(targets)
            )
            records.append((target, self._inspect(target)))
        progress("Recording check results", 100)
        with self.lock:
            old = self.cache
            self.targets = {target.route: target for target, _ in records}
            self.cache = {"host": {}, "lxcs": {}, "vms": {}, "docker": {}}
            for target, record in records:
                if not record.get("supported"):
                    previous = (
                        old["host"]
                        if target.kind == "host"
                        else old[KINDS[target.kind]].get(target.identifier, {})
                    )
                    record = dict(previous, **record)
                self._record(target, record)
            for identifier, record in old["docker"].items():
                if identifier in self.cache["docker"] or not isinstance(record, dict):
                    continue
                vmid = record.get("vmid")
                error = (
                    configuration_error
                    if record.get("approved", True)
                    else discovery_errors.get(vmid)
                )
                stopped = vmid in by_vmid and not by_vmid[vmid].running
                if error or stopped:
                    self.cache["docker"][identifier] = dict(
                        record,
                        available=False,
                        supported=False,
                        inspection_state="failed" if error else "stopped",
                        error=error,
                        reason=None if error else "Guest is not running",
                    )
            self.last_check = now_iso()
            self.inventory_error = None
            self.inventory_generation = uuid.uuid4().hex
            self.plans.clear()
            self.pbs_inventory, self.pbs_assignments = pbs_scan
        return {
            "checked_targets": len(records),
            "errors": sum(bool(record["error"]) for _, record in records),
            "docker_configuration_error": configuration_error,
            "docker_discovery_errors": discovery_errors,
        }

    def _verify_target(self, target, *, backup):
        # Re-read inventory and allowlist immediately before privileged work.
        if target.kind == "host":
            if backup:
                if not self.settings.allow_host_updates:
                    raise AgentError("Host updates are disabled")
                readiness = self._cluster_readiness()
                if readiness["blockers"]:
                    raise AgentError("; ".join(readiness["blockers"]))
            return
        kind, identifier = target.guest
        current = next(
            (
                item
                for item in discover_guests(self.settings.node_name)
                if item.kind == kind and item.identifier == identifier and item.running
            ),
            None,
        )
        if current is None:
            raise AgentError("The target is no longer running on this node")
        if (
            current.guest_name != target.guest_name
            or (
                target.guest_generation is not None
                and current.guest_generation != target.guest_generation
            )
            or (
                target.guest_identity is not None
                and current.guest_identity != target.guest_identity
            )
        ):
            raise AgentError(
                "Guest identity or Proxmox configuration changed; check again before applying"
            )
        if backup and (current.guest_identity is None or target.guest_identity is None):
            raise AgentError("Guest identity could not be established")
        if backup and current.guest_locked:
            raise AgentError("The Proxmox guest configuration is locked")
        if target.kind == "docker" and backup:
            configuration = replace(
                target,
                guest_name="",
                guest_generation=None,
                guest_identity=None,
                guest_locked=False,
            )
            if configuration not in configured_stacks(self.settings.stacks_file):
                raise AgentError(
                    "The Compose configuration changed; check again before applying"
                )
        if backup and self.settings.require_verified_pbs:
            if not self._pbs_policy_ok(self._pbs_info(current, self._pbs_scan())):
                raise AgentError("The target has no eligible verified PBS backup")
        elif backup and self.settings.max_backup_age is not None:
            ages = scan_backup_ages(self.settings.backup_dir)
            age = (ages or {}).get(target.guest)
            if age is None or age > self.settings.max_backup_age:
                raise AgentError("The target has no recent local backup")

    def _prepare_update(self, target, progress):
        self._verify_target(target, backup=True)
        progress(f"Planning updates for {target.name}")
        if target.kind == "docker":
            return docker_update_plan(target)
        plan = apt_plan(target, refresh=True)
        if plan["removals"]:
            raise AgentError(
                "APT plans package removals; review the preview before continuing manually"
            )
        return plan

    def _apply(self, action, target, progress):
        self._verify_target(target, backup=action == "reboot")
        if action == "reboot":
            progress(f"Rebooting {target.name}")
            command = "pct" if target.kind == "lxc" else "qm"
            external(
                (command, "reboot", target.identifier, "--timeout", "120"),
                timeout=None,
                operation="Guest reboot",
            )
            return None
        if target.kind == "docker":
            progress("Reading Compose services and registry digests")
            plan = docker_plan(target)
            plan.pop("config_fingerprint")
            return plan
        progress(f"Simulating APT on {target.name}")
        return apt_plan(target, refresh=True)

    def _update_one(self, target, plan, progress):
        try:
            self._verify_target(target, backup=True)
            if target.kind == "docker":
                result = install_docker(
                    target,
                    plan,
                    progress,
                    lambda expected: self._capture_checkpoint(target, plan, expected),
                )
            else:
                if apt_plan(target) != plan:
                    raise AgentError("APT package plan changed after preflight")
                progress(f"Installing packages on {target.name}")
                target_command(
                    target, APT_INSTALL, timeout=None, operation="APT installation"
                )
                result = {"planned_packages": len(plan["packages"])}
        except AgentError:
            self._invalidate(target)
            raise
        progress(f"Checking {target.name} after installation")
        status = self._inspect(target)
        self._record_inspection(target, status)
        if status["error"]:
            raise AgentError(f"Post-update check failed: {status['error']}")
        return result

    def _invalidate(self, target):
        with self.lock:
            self._cached(target).update(available=False, inspection_state="unknown")

    def _update_all(self, targets, progress, expected=None):
        plans, outcomes = {}, {}
        failures = []
        units = 2 * len(targets)

        def at_step(step):
            def report(detail):
                progress(detail, 100 * step / units)

            return report

        for index, target in enumerate(targets):
            try:
                self._continue_job()
                prepared = self._prepare_update(target, at_step(index))
                if expected is not None and prepared != expected[target.route]:
                    raise AgentError("Update details changed since the approved plan")
                plans[target.route] = prepared
            except AgentError as exc:
                outcomes[target.route] = {"state": "failed", "error": str(exc)}
                failures.append(target.route)
        if failures:
            for route in plans:
                outcomes[route] = {
                    "state": "skipped",
                    "detail": "Another target failed preflight",
                }
            return {"targets": outcomes, "failed_targets": failures}

        for index, target in enumerate(targets, start=len(targets)):
            try:
                self._continue_job()
                outcomes[target.route] = {
                    "state": "succeeded",
                    "result": self._update_one(
                        target, plans[target.route], at_step(index)
                    ),
                }
            except AgentError as exc:
                outcomes[target.route] = {"state": "failed", "error": str(exc)}
                failures.append(target.route)
                if expected is not None:
                    for remaining in targets[index - len(targets) + 1 :]:
                        outcomes[remaining.route] = {
                            "state": "skipped",
                            "detail": "A planned target failed",
                        }
                    break
        progress("Recording batch results", 100)
        return {"targets": outcomes, "failed_targets": failures}

    def _cluster_readiness(self):
        try:
            return cluster_readiness(self.settings.node_name, external)
        except (AgentError, MaintenanceError, ValueError, KeyError) as exc:
            raise AgentError("Proxmox cluster readiness could not be verified") from exc

    def _capture_checkpoint(self, target, plan, expected):
        checkpoint = None
        try:
            if target.guest_identity is not None:
                checkpoint = self.rollback.capture(target, plan, expected)
        except RollbackUnavailable:
            LOGGER.info("No reliable rollback checkpoint could be captured")
        with self.lock:
            self.checkpoints.pop(target.route, None)
            if checkpoint is not None:
                self.checkpoints[target.route] = dict(
                    checkpoint, target_identity=self._checkpoint_identity(target)
                )
        self._persist(require_storage=True)

    def _apply_rollback(self, target, checkpoint_id, progress):
        self._verify_target(target, backup=True)
        checkpoint = self.checkpoints[target.route]
        if checkpoint.get("id") != checkpoint_id:
            raise AgentError("Rollback checkpoint changed")
        try:
            result = self.rollback.apply(target, checkpoint, progress)
        except (RollbackError, AgentError) as exc:
            self._invalidate(target)
            raise AgentError(str(exc)) from exc
        with self.lock:
            self.checkpoints.pop(target.route, None)
        self._persist(require_storage=True)
        self._record_inspection(target, self._inspect(target))
        return result

    def _plan(self, targets, progress):
        cluster = {"node": self.settings.node_name, "blockers": []}
        if any(target.kind == "host" for target in targets):
            cluster = self._cluster_readiness()
        summaries = [
            {"target": t.route, "name": t.name, "updates": self._cached(t)["updates"]}
            for t in targets
        ]
        result = {
            "targets": summaries,
            "cluster": cluster,
            "executable": False,
            "inventory_generation": self.inventory_generation,
        }
        if cluster["blockers"]:
            return result
        plans = {}
        for target, summary in zip(targets, summaries, strict=True):
            self._continue_job()
            plan = self._prepare_update(target, progress)
            plans[target.route] = plan
            summary["updates"] = len(plan.get("outdated", plan.get("packages", [])))
            for key in ("packages", "outdated", "expected"):
                if key in plan:
                    summary[key] = plan[key]
        if len(json.dumps(summaries).encode()) > 1_000_000:
            raise AgentError("The plan is too large to review. Select fewer targets.")
        identifier = uuid.uuid4().hex
        with self.lock:
            self.plans = {
                identifier: (
                    time.monotonic() + 900,
                    self.inventory_generation,
                    targets,
                    plans,
                )
            }
        return dict(result, plan_id=identifier, executable=True)

    def _execute(self, action, route, targets, progress, payload=None):
        self._continue_job()
        if action == "check":
            return self._check(progress)
        if action == "plan":
            return self._plan(targets, progress)
        if action == "execute-plan":
            return self._update_all(targets, progress, expected=payload)
        if action == "rollback":
            return self._apply_rollback(targets[0], payload, progress)
        if action == "update" and route == "all":
            return self._update_all(targets, progress)
        target = targets[0]
        if action == "update":
            plan = self._prepare_update(target, progress)
            self._continue_job()
            return self._update_one(target, plan, progress)
        result = self._apply(action, target, progress)
        if action == "reboot":
            self._invalidate(target)
        return result

    def _worker(self, identifier, action, targets, payload=None):
        def progress(detail, percentage=None):
            with self.lock:
                self.jobs[identifier].update(
                    detail=detail,
                    progress=round(percentage, 1) if percentage is not None else None,
                )

        with self.lock:
            self.jobs[identifier]["state"] = "running"
            route = self.jobs[identifier]["target"]
        self._persist()
        result = None
        error = None
        try:
            result = (
                self._execute(action, route, targets, progress)
                if payload is None
                else self._execute(action, route, targets, progress, payload)
            )
            if isinstance(result, dict):
                if result.get("failed_targets"):
                    error = "One or more targets failed"
                elif action == "check" and (
                    result.get("errors")
                    or result.get("docker_configuration_error")
                    or result.get("docker_discovery_errors")
                ):
                    error = (
                        "Some targets could not be checked; inspect the check results"
                    )
        except AgentError as exc:
            error = str(exc)
        except Exception:
            LOGGER.exception("Unexpected maintenance job error")
            error = "Unexpected agent error; inspect system logs"
        finally:
            with self.lock:
                job = self.jobs[identifier]
                job.update(
                    state="failed" if error else "succeeded",
                    detail=error or "Completed",
                    result=result,
                    error=error,
                )
                self.last_error = error
                self.last_result = f"{job['state']}:{job['target']}"
                if error and action == "check" and result is None:
                    self.inventory_error = error
            # Keep the reservation until completion is recorded on disk.
            self._persist()
            with self.lock:
                self.active_id = None
                self.idle.set()

    def queue(
        self,
        action,
        route,
        *,
        selection=None,
        inventory_generation=None,
        chosen=None,
        checkpoint=None,
    ):
        payload = None
        with self.lock:
            if self.closing:
                raise RequestError(503, "Agent is shutting down")
            if self.active_id:
                raise RequestError(409, "Another Proxmox operation is in progress")
            # Bind confirmation to the inventory the caller actually saw, before resolving IDs.
            if action != "check" and inventory_generation != self.inventory_generation:
                raise RequestError(
                    409, "Proxmox inventory changed; confirm the refreshed target"
                )
            if action == "check":
                targets = []
            elif action == "plan":
                if (
                    not chosen
                    or len(set(chosen)) != len(chosen)
                    or ("host" in chosen and len(chosen) != 1)
                ):
                    raise RequestError(
                        422, "Select distinct targets, or select the host on its own"
                    )
                targets = [self.targets.get(name) for name in chosen]
                for target in targets:
                    if target is None:
                        raise RequestError(404, "Unknown maintenance target")
                    info = self._decorate(
                        self._cached(target), target, maintenance=True
                    )
                    if not info["can_update"] or not info["update_available"]:
                        raise RequestError(
                            409, "A selected target is no longer eligible"
                        )
            elif action == "execute-plan":
                plan = self.plans.get(route)
                if (
                    plan is None
                    or plan[0] <= time.monotonic()
                    or plan[1] != inventory_generation
                ):
                    raise RequestError(409, "The maintenance plan expired or was used")
                _, _, targets, payload = plan
                for target in targets:
                    info = self._decorate(
                        self._cached(target), target, maintenance=True
                    )
                    if not info["can_update"] or not info["update_available"]:
                        raise RequestError(
                            409, "A planned target is no longer eligible"
                        )
                del self.plans[route]
            elif action == "update" and route == "all":
                targets = [
                    target
                    for target in self.targets.values()
                    if (
                        info := self._decorate(
                            self._cached(target), target, maintenance=True
                        )
                    )["can_update"]
                    and info["update_available"]
                ]
                if not targets:
                    raise RequestError(409, "No fresh and eligible updates available")
                if len(targets) > 1 and any(
                    target.kind == "host" for target in targets
                ):
                    raise RequestError(409, "Plan host maintenance separately")
                names = "\n".join(sorted(target.route for target in targets))
                fingerprint = hashlib.sha256(names.encode()).hexdigest()
                if (
                    not isinstance(selection, str)
                    or not re.fullmatch(r"[a-f0-9]{64}", selection)
                    or not hmac.compare_digest(selection, fingerprint)
                ):
                    raise RequestError(
                        409, "Eligible targets changed; confirm the refreshed selection"
                    )
            else:
                target = self.targets.get(route)
                if target is None:
                    raise RequestError(
                        404, "Unknown target; check the current Proxmox inventory"
                    )
                info = self._decorate(self._cached(target), target, maintenance=True)
                if action == "rollback":
                    if (
                        not checkpoint
                        or info.get("rollback", {}).get("id") != checkpoint
                    ):
                        raise RequestError(409, "No matching rollback checkpoint")
                    payload = checkpoint
                elif not info[f"can_{action}"]:
                    raise RequestError(
                        409,
                        "Target is unavailable, stale or not approved for this operation",
                    )
                if action == "update" and not info["update_available"]:
                    raise RequestError(409, "No available update for this target")
                targets = [target]
            identifier = uuid.uuid4().hex
            while len(self.jobs) >= MAX_JOBS:
                self.jobs.popitem(last=False)
            self.jobs[identifier] = {
                "id": identifier,
                "action": action,
                "target": route,
                "state": "queued",
                "progress": None,
                "detail": "Queued",
                "error": None,
            }
            self.active_id = identifier
            self.idle.clear()
        worker = threading.Thread(
            target=self._worker,
            args=(identifier, action, targets, payload),
            daemon=True,
        )
        try:
            self._persist(require_storage=True)
            worker.start()
        except (RequestError, RuntimeError) as exc:
            with self.lock:
                self.active_id = None
                self.jobs.pop(identifier, None)
                self.idle.set()
            if isinstance(exc, RequestError):
                raise
            raise RequestError(503, "Cannot start another worker") from exc
        return identifier

    def background(self):
        while not self.closing:
            try:
                self.queue("check", "all")
            except RequestError as exc:
                if exc.status != 409:
                    LOGGER.error("Cannot start scheduled inventory check")
                time.sleep(60)
            else:
                time.sleep(self.settings.check_interval)


def split_route(path):
    # Decode components once so encoded delimiters cannot introduce a route segment.
    raw = urlsplit(path)
    if raw.query or raw.fragment or not raw.path.startswith("/") or raw.netloc:
        return ()
    return tuple(unquote(part) for part in raw.path[1:].split("/"))


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        self.request.settimeout(8)
        super().setup()

    def log_message(self, fmt, *args):
        return

    def _send(self, status, payload):
        body = json.dumps(payload, allow_nan=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def _route(self):
        try:
            return split_route(self.path)
        except ValueError:
            return ()

    def _permission(self):
        keys = self.headers.get_all("X-API-Key", [])
        return self.server.agent.permission(keys[0]) if len(keys) == 1 else None

    def do_GET(self):
        route = self._route()
        if route == ("health",):
            return self._send(
                200,
                {
                    "status": "ok",
                    "api_version": API_VERSION,
                    "agent_version": AGENT_VERSION,
                },
            )
        permission = self._permission()
        if permission is None:
            return self._send(401, {"error": "Unauthorized"})
        if route == ("status",):
            return self._send(200, self.server.agent.status(permission == "write"))
        if len(route) == 2 and route[0] == "jobs":
            job = self.server.agent.job(route[1])
            if job is not None:
                return self._send(200, job)
        return self._send(404, {"error": "Unknown route"})

    def do_POST(self):
        permission = self._permission()
        if permission != "write":
            return self._send(
                403 if permission else 401,
                {"error": "Maintenance credentials required"},
            )
        if (
            self.headers.get("Transfer-Encoding")
            or self.headers.get("Content-Length", "0") != "0"
        ):
            return self._send(400, {"error": "Requests must have an empty body"})
        route = self._route()
        if route == ("check",):
            action, target = "check", "all"
        elif route in {("update", "host"), ("update", "all"), ("preview", "host")}:
            action, target = route
        elif route == ("plan",):
            action, target = "plan", "all"
        elif (
            len(route) == 2
            and route[0] == "execute-plan"
            and re.fullmatch(r"[a-f0-9]{32}", route[1])
        ):
            action, target = route
        elif len(route) == 3:
            action, kind, identifier = route
            if (
                action not in {"update", "preview", "reboot", "rollback"}
                or kind not in KINDS
            ):
                return self._send(404, {"error": "Unknown route"})
            if kind == "docker":
                if action == "reboot" or not valid_stack_id(identifier):
                    return self._send(404, {"error": "Unknown route"})
            elif action == "rollback" or not valid_guest_id(identifier):
                return self._send(404, {"error": "Unknown guest"})
            target = f"{kind}/{identifier}"
        else:
            return self._send(404, {"error": "Unknown route"})
        selections = self.headers.get_all("X-Update-Selection", [])
        selection = selections[0] if len(selections) == 1 else None
        generations = self.headers.get_all("X-Inventory-Generation", [])
        generation = generations[0] if len(generations) == 1 else None
        chosen = None
        checkpoints = self.headers.get_all("X-Rollback-Checkpoint", [])
        if action == "plan":
            encoded = self.headers.get_all("X-Maintenance-Targets", [])
            if len(encoded) != 1 or len(encoded[0]) > 4096:
                return self._send(422, {"error": "Select maintenance targets"})
            chosen = [unquote(value) for value in encoded[0].split(",")]
            if len(chosen) > 64:
                return self._send(
                    422, {"error": "Select at most 64 maintenance targets"}
                )
        try:
            identifier = self.server.agent.queue(
                action,
                target,
                selection=selection,
                inventory_generation=generation,
                chosen=chosen,
                checkpoint=checkpoints[0] if len(checkpoints) == 1 else None,
            )
        except RequestError as exc:
            return self._send(exc.status, {"error": str(exc)})
        return self._send(202, {"job_id": identifier})


class Server(ThreadingHTTPServer):
    """Bound connections, including TLS handshakes, before spawning request threads."""

    daemon_threads = True
    request_queue_size = 32

    def __init__(self, agent, tls):
        self.agent = agent
        self.tls = tls
        self.slots = threading.BoundedSemaphore(16)
        if ipaddress.ip_address(agent.settings.bind_host).version == 6:
            self.address_family = socket.AF_INET6
        super().__init__((agent.settings.bind_host, agent.settings.port), Handler)

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            if self.tls is not None:
                request.settimeout(8)
                try:
                    request = self.tls.wrap_socket(request, server_side=True)
                except (ssl.SSLError, OSError):
                    self.shutdown_request(request)
                    return
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()


def main():
    logging.basicConfig(level=logging.INFO)
    try:
        settings = Settings.from_env()
        context = None
        if settings.cert:
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.minimum_version = ssl.TLSVersion.TLSv1_2
            context.load_cert_chain(settings.cert, settings.key)
        agent = Agent(settings)
        with Server(agent, context) as server:

            def begin_shutdown(_signal, _frame):
                agent.closing = True

            signal.signal(signal.SIGTERM, begin_shutdown)
            signal.signal(signal.SIGINT, begin_shutdown)
            server.timeout = 0.5
            threading.Thread(target=agent.background, daemon=True).start()
            LOGGER.info(
                "Proxmox update agent listening on %s:%d",
                settings.bind_host,
                settings.port,
            )
            while not agent.closing:
                server.handle_request()
        agent.idle.wait()
    except (OSError, ValueError) as exc:
        LOGGER.error("Cannot start Proxmox update agent: %s", exc)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
