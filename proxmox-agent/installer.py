#!/usr/bin/env python3
"""Install the agent from a reviewed local checkout on a systemd Proxmox node."""

import argparse
import fcntl
import ipaddress
import json
import os
import re
import secrets
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from ast import parse
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

INSTALL_DIR = Path("/opt/pve-update-agent")
STATE_DIR = Path("/var/lib/pve-update-agent")
UNIT = Path("/etc/systemd/system/pve-update-agent.service")
UNIT_NAME = UNIT.name
API_VERSION = 2
SOURCE_ROOT = Path(__file__).resolve().parents[1]
AGENT_SETTINGS = {
    "API_TOKEN", "API_WRITE_TOKEN", "PORT", "BIND_HOST", "TLS_CERT_FILE", "TLS_KEY_FILE",
}
SERVICE = b"""[Unit]
Description=Proxmox LXC and Docker Update Agent for Home Assistant
Wants=network-online.target
After=network-online.target

[Service]
Type=simple
UMask=0077
EnvironmentFile=/opt/pve-update-agent/.env
ExecStart=/usr/bin/python3 /opt/pve-update-agent/agent.py
StateDirectory=pve-update-agent
StateDirectoryMode=0700
Restart=on-failure
RestartSec=10
KillMode=mixed
TimeoutStopSec=infinity

[Install]
WantedBy=multi-user.target
"""


class InstallError(Exception):
    """An installer failure safe to display without exposing configuration values."""


class NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def systemctl(*args, check=True):
    return subprocess.run(["systemctl", *args], check=check).returncode


def atomic_write(path, data, mode):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        temp_path = Path(handle.name)
        try:
            os.fchmod(handle.fileno(), mode)
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
            temp_path.replace(path)
        finally:
            temp_path.unlink(missing_ok=True)


def read_managed_file(path):
    if path.is_symlink():
        raise InstallError(f"Refusing symbolic link at {path}")
    if not path.exists():
        return None
    info = path.stat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
        raise InstallError(f"Expected a regular, root-owned file at {path}")
    return path.read_bytes()


def parse_settings(data):
    """Read the fields needed for probes without sourcing the EnvironmentFile."""
    settings = {}
    for line in data.decode().splitlines():
        name, sep, value = line.strip().partition("=")
        name = name.strip()
        if not sep or name not in AGENT_SETTINGS:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        if not re.fullmatch(r"[A-Za-z0-9._~+/:=\[\]-]*", value):
            raise InstallError(f"Unsupported formatting for {name} in the agent environment file")
        if name in settings:
            raise InstallError(f"Duplicate setting {name} in the agent environment file")
        settings[name] = value
    return settings


def configure(data, enable_maintenance):
    data = data or b""
    settings = parse_settings(data)
    additions = {}
    if not settings.get("API_TOKEN"):
        additions["API_TOKEN"] = secrets.token_hex(32)
    if enable_maintenance and not settings.get("API_WRITE_TOKEN"):
        additions["API_WRITE_TOKEN"] = secrets.token_hex(32)
    if "BIND_HOST" not in settings:
        additions["BIND_HOST"] = "127.0.0.1"
    if "PORT" not in settings:
        additions["PORT"] = "8099"
    if settings.get("API_TOKEN") and settings.get("API_TOKEN") == settings.get("API_WRITE_TOKEN"):
        raise InstallError("Configure different read and maintenance keys before retrying")
    if not additions:
        return data

    changed_keys = set(additions) & set(settings)
    lines = [line for line in data.decode().splitlines(keepends=True)
             if line.lstrip().partition("=")[0].strip() not in changed_keys]
    original = "".join(lines)
    if original and not original.endswith("\n"):
        original += "\n"
    return (original + "".join(f"{key}={value}\n" for key, value in additions.items())).encode()


def probe_url(settings, override):
    port = settings.get("PORT", "8099")
    if not port.isdecimal() or not 1 <= int(port) <= 65535:
        raise InstallError("Invalid PORT in the agent environment file")
    tls = bool(settings.get("TLS_CERT_FILE"))
    if tls != bool(settings.get("TLS_KEY_FILE")):
        raise InstallError("Configure both TLS_CERT_FILE and TLS_KEY_FILE")
    if tls and not override:
        raise InstallError("Supply --health-url with the HTTPS name on the agent certificate")
    bind_host = settings.get("BIND_HOST", "127.0.0.1")
    try:
        address = ipaddress.ip_address(bind_host)
    except ValueError:
        raise InstallError("BIND_HOST must be an IPv4 or IPv6 address") from None
    if not address.is_loopback and not tls:
        raise InstallError("Binding outside loopback requires direct TLS")
    default_host = "127.0.0.1" if bind_host in {"0.0.0.0", "::"} else bind_host
    host = f"[{default_host}]" if ":" in default_host else default_host
    url = (override or f"http://{host}:{port}").rstrip("/")
    try:
        parts = urlsplit(url)
        if not parts.hostname or parts.username or parts.password or parts.query or parts.fragment or parts.path:
            raise ValueError
        if parts.port == 0:
            raise ValueError
        if parts.scheme == "https":
            return url
        if not tls and parts.scheme == "http" and ipaddress.ip_address(parts.hostname).is_loopback:
            return url
    except ValueError:
        pass
    raise InstallError("Health URL must be an HTTPS origin or an HTTP loopback origin")


def get_json(url, path, token=None):
    opener = build_opener(ProxyHandler({}), NoRedirects())
    headers = {"X-API-Key": token} if token else {}
    response = opener.open(Request(url + path, headers=headers), timeout=2)
    with response:
        data = json.loads(response.read(2_000_000))
    if not isinstance(data, dict):
        raise ValueError("Invalid response")
    return data


def require_idle(url, token):
    try:
        status = get_json(url, "/status", token)
    except (OSError, URLError, ValueError):
        raise InstallError("Cannot verify the running agent is idle. Check its address and credentials.") from None
    if status.get("updating") is not False or status.get("checking") is not False or status.get("active_job"):
        raise InstallError("Agent is busy. Wait for the current job before upgrading.")


def require_healthy(url, token, version, deadline):
    while True:
        try:
            health = get_json(url, "/health")
            status = get_json(url, "/status", token)
            if health.get("status") == "ok" and health.get("api_version") == API_VERSION and (
                status.get("api_version") == API_VERSION and status.get("agent_version") == version
                and status.get("agent_id")
            ):
                return
        except (OSError, URLError, ValueError):
            pass
        if time.monotonic() >= deadline:
            raise InstallError("The installed agent did not pass the health and API checks")
        time.sleep(0.5)


def prepare_directory(path):
    if path.is_symlink():
        raise InstallError(f"Refusing symbolic link at {path}")
    path.mkdir(mode=0o700, exist_ok=True)
    info = path.stat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
        raise InstallError(f"Expected a root-owned, non-writable-by-others directory at {path}")
    path.chmod(0o700)


def install(args):
    if os.geteuid() != 0:
        raise InstallError("Run the installer as root on the Proxmox node")
    if not shutil.which("pveversion"):
        raise InstallError("This installer requires a Proxmox VE node")
    files = {}
    for name in ("agent.py", "maintenance.py", "pbs.py", "compose_rollback.py"):
        files[name] = Path(__file__).with_name(name).read_bytes()
        parse(files[name], filename=name)
    manifest = json.loads((SOURCE_ROOT / "custom_components/proxmox_updates/manifest.json").read_bytes())
    version = manifest.get("version") if isinstance(manifest, dict) else None
    if not isinstance(version, str) or not re.fullmatch(r"\d+\.\d+\.\d+", version):
        raise InstallError("The checkout is missing a valid integration version")
    prepare_directory(INSTALL_DIR)
    prepare_directory(STATE_DIR)
    with (INSTALL_DIR / ".install.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        install_locked(args, files, version)


def install_locked(args, sources, version):
    env_path = INSTALL_DIR / ".env"
    old_env = read_managed_file(env_path)
    old_settings = parse_settings(old_env or b"")
    candidate = old_env
    if args.env_file is not None:
        candidate = read_managed_file(args.env_file)
        if (
            candidate is None or args.env_file.resolve() == env_path.resolve()
            or args.env_file.stat().st_mode & 0o077
        ):
            raise InstallError("Provide a separate root-only environment file with --env-file")
    new_env = configure(candidate, args.enable_maintenance)
    new_settings = parse_settings(new_env)
    new_url = probe_url(new_settings, args.health_url)
    stacks_path = INSTALL_DIR / "stacks.json"
    old_stacks = read_managed_file(stacks_path)
    was_active = systemctl("is-active", "--quiet", UNIT_NAME, check=False) == 0
    if was_active:
        previous_origin = args.previous_health_url
        if previous_origin is None and old_settings.get("TLS_CERT_FILE") and all(
            old_settings.get(key) == new_settings.get(key) for key in ("BIND_HOST", "PORT")
        ):
            previous_origin = args.health_url
        old_url = probe_url(old_settings, previous_origin)
        require_idle(old_url, old_settings.get("API_TOKEN"))

    files = {
        **{INSTALL_DIR / name: (content, 0o600) for name, content in sources.items()},
        env_path: (new_env, 0o600),
        UNIT: (SERVICE, 0o644),
    }
    if old_stacks is None:
        files[stacks_path] = (b"{}\n", 0o600)
    originals = {path: read_managed_file(path) for path in files}
    fresh_install = originals[UNIT] is None
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    for path, content in originals.items():
        if content is not None:
            atomic_write(path.with_name(f"{path.name}.bak.{timestamp}"), content, 0o600)

    changed = []
    service_changed = False
    try:
        for path, (content, mode) in files.items():
            atomic_write(path, content, mode)
            changed.append(path)
        systemctl("daemon-reload")
        service_changed = True
        systemctl("restart", UNIT_NAME)
        require_healthy(new_url, new_settings["API_TOKEN"], version, time.monotonic() + 15)
        if fresh_install:
            systemctl("enable", UNIT_NAME)
    except (OSError, subprocess.SubprocessError, InstallError, KeyboardInterrupt):
        try:
            if service_changed:
                systemctl("stop", UNIT_NAME)
                if fresh_install:
                    systemctl("disable", UNIT_NAME, check=False)
            for path in reversed(changed):
                content = originals[path]
                if content is None:
                    path.unlink(missing_ok=True)
                else:
                    atomic_write(path, content, files[path][1])
            systemctl("daemon-reload")
            if service_changed and was_active:
                systemctl("start", UNIT_NAME)
        except (OSError, subprocess.SubprocessError):
            raise InstallError(f"Automatic rollback failed. Retained backups end in .bak.{timestamp}") from None
        raise

    print(f"Agent {version} passed its API v{API_VERSION} health check. Credentials are in {env_path} (root only).")
    if old_env is not None:
        print(f"Previous files retained with suffix .bak.{timestamp}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--enable-maintenance", action="store_true", help="create a separate maintenance key if missing")
    parser.add_argument("--env-file", type=Path, help="install a separate root-only environment file atomically")
    parser.add_argument("--health-url", help="health-check origin with its verified TLS name for direct TLS")
    parser.add_argument("--previous-health-url", help="origin of the currently running agent if different")
    try:
        install(parser.parse_args())
    except (InstallError, OSError, subprocess.SubprocessError, SyntaxError, ValueError) as err:
        message = str(err) if isinstance(err, InstallError) else type(err).__name__
        print(f"Installation failed: {message}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
