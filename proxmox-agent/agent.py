#!/usr/bin/env python3
"""Lightweight Proxmox LXC & Docker Update Agent for Home Assistant."""
import glob
import json
import os
import re
import subprocess
import threading
import time
import urllib.request
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

STATE_FILE = os.getenv("STATE_FILE", "/var/lib/pve-update-agent/status.json")
CHECK_INTERVAL_SEC = int(os.getenv("CHECK_INTERVAL_SEC", str(6 * 3600)))
API_TOKEN = os.getenv("API_TOKEN", "")
BACKUP_DIR = os.getenv("BACKUP_DIR", "/var/lib/vz/dump")
PORT = int(os.getenv("PORT", "8099"))

# Configure your Docker Compose stacks via /opt/pve-update-agent/stacks.json
# Example:
# {
#   "paperless": {"vmid": "107", "dir": "/opt/paperless", "label": "Paperless-ngx (CT 107)", "repo": "paperless-ngx/paperless-ngx"}
# }
STACKS_FILE = os.getenv("STACKS_FILE", "/opt/pve-update-agent/stacks.json")


def load_docker_stacks():
    if os.path.exists(STACKS_FILE):
        try:
            with open(STACKS_FILE) as f:
                return json.load(f)
        except Exception:
            pass
    return {}


state_lock = threading.Lock()
updating_lock = threading.Lock()
state = {
    "last_check": None,
    "checking": False,
    "updating": False,
    "last_result": "idle",
    "last_error": None,
    "backup_age_days": None,
    "host": {"updates": 0, "update_available": False, "reboot_required": False, "packages": [], "changelog": "", "disk_pct": 0, "ram_pct": 0, "error": None},
    "lxcs": {},
    "docker": {},
    "total_updates": 0,
}


def load_state():
    global state
    if os.path.exists(STATE_FILE):
        try:
            with open(STATE_FILE) as f:
                loaded = json.load(f)
                state.update(loaded)
                state["checking"] = False
                state["updating"] = False
        except Exception:
            pass


def save_state():
    os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
    with open(STATE_FILE, "w") as f:
        json.dump(state, f, indent=2)


def run_cmd(cmd, timeout=300):
    return subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=timeout)


def get_running_lxcs():
    res = run_cmd(["pct", "list"], timeout=30)
    lxcs = []
    for line in res.stdout.splitlines()[1:]:
        parts = line.split()
        if len(parts) >= 3 and parts[1] == "running":
            lxcs.append((parts[0], parts[2]))
    return lxcs


def get_backup_age_days():
    try:
        files = glob.glob(os.path.join(BACKUP_DIR, "vzdump-*"))
        files = [f for f in files if os.path.isfile(f) and not f.endswith(".log")]
        if not files:
            return None
        newest = max(os.path.getmtime(f) for f in files)
        return round((time.time() - newest) / 86400.0, 1)
    except Exception:
        return None


def get_host_metrics():
    disk_pct, ram_pct = 0, 0
    try:
        r = run_cmd(["df", "--output=pcent", "/"], timeout=10)
        disk_pct = int(r.stdout.strip().splitlines()[-1].replace("%", "").strip())
    except Exception:
        pass
    try:
        r = run_cmd(["free"], timeout=10)
        for line in r.stdout.splitlines():
            if line.startswith("Mem:"):
                p = line.split()
                ram_pct = round(int(p[2]) * 100 / max(1, int(p[1])), 1)
    except Exception:
        pass
    return disk_pct, ram_pct


def get_lxc_metrics(vmid):
    disk_pct, ram_pct = 0, 0
    try:
        r = run_cmd(
            ["pct", "exec", vmid, "--", "bash", "-c", "df --output=pcent / | tail -n 1; free | awk '/^Mem:/ {printf \"%.1f\", $3*100/$2}'"],
            timeout=15,
        )
        lines = [l.strip() for l in r.stdout.splitlines() if l.strip()]
        if len(lines) >= 1:
            disk_pct = int(lines[0].replace("%", "").strip())
        if len(lines) >= 2:
            ram_pct = float(lines[1])
    except Exception:
        pass
    return disk_pct, ram_pct


def parse_apt_upgradable(output):
    pkgs = []
    for line in output.splitlines():
        line = line.strip()
        if not line or "/" not in line:
            continue
        name = line.split("/")[0].strip()
        parts = line.split()
        new_ver = parts[1] if len(parts) > 1 else ""
        m = re.search(r"upgradable from:\s*([^\]]+)", line)
        old_ver = m.group(1).strip() if m else ""
        pkgs.append({"name": name, "installed": old_ver, "latest": new_ver})
    lines = []
    for p in pkgs[:25]:
        if p["installed"] and p["latest"]:
            lines.append(f"- **{p['name']}**: `{p['installed']}` → `{p['latest']}`")
        else:
            lines.append(f"- **{p['name']}**")
    if len(pkgs) > 25:
        lines.append(f"- … and {len(pkgs) - 25} more")
    return pkgs, "\n".join(lines)


def _extract_github_repo(source_url):
    if not source_url:
        return None
    m = re.search(r"github\.com[:/]([^/]+/[^/\.]+)", source_url)
    return m.group(1).rstrip("/") if m else None


def fetch_github_release(repo):
    if not repo:
        return None
    try:
        req = urllib.request.Request(
            f"https://api.github.com/repos/{repo}/releases/latest",
            headers={"User-Agent": "pve-update-agent", "Accept": "application/vnd.github+json"},
        )
        with urllib.request.urlopen(req, timeout=8) as resp:
            data = json.loads(resp.read().decode())
            body = (data.get("body") or "").strip()
            if len(body) > 1200:
                body = body[:1200] + "\n…"
            return {"tag": data.get("tag_name", ""), "url": data.get("html_url", ""), "body": body}
    except Exception:
        return None


def check_host():
    disk_pct, ram_pct = get_host_metrics()
    try:
        res = run_cmd(
            ["bash", "-c", "export DEBIAN_FRONTEND=noninteractive; apt-get update -qq >/dev/null 2>&1; apt list --upgradable 2>/dev/null | tail -n +2"],
            timeout=120,
        )
        pkgs, changelog = parse_apt_upgradable(res.stdout)
        return {
            "updates": len(pkgs),
            "update_available": len(pkgs) > 0,
            "packages": pkgs[:25],
            "changelog": changelog,
            "reboot_required": os.path.exists("/var/run/reboot-required"),
            "disk_pct": disk_pct,
            "ram_pct": ram_pct,
            "error": None,
        }
    except Exception as e:
        return {"updates": 0, "update_available": False, "packages": [], "changelog": "", "reboot_required": os.path.exists("/var/run/reboot-required"), "disk_pct": disk_pct, "ram_pct": ram_pct, "error": str(e)}


def check_lxc(vmid):
    disk_pct, ram_pct = get_lxc_metrics(vmid)
    try:
        res = run_cmd(
            ["pct", "exec", vmid, "--", "bash", "-c", "export DEBIAN_FRONTEND=noninteractive; apt-get update -qq >/dev/null 2>&1; apt list --upgradable 2>/dev/null | tail -n +2"],
            timeout=120,
        )
        pkgs, changelog = parse_apt_upgradable(res.stdout)
        return {
            "updates": len(pkgs),
            "update_available": len(pkgs) > 0,
            "packages": pkgs[:25],
            "changelog": changelog,
            "disk_pct": disk_pct,
            "ram_pct": ram_pct,
            "error": None,
        }
    except Exception as e:
        return {"updates": 0, "update_available": False, "packages": [], "changelog": "", "disk_pct": disk_pct, "ram_pct": ram_pct, "error": str(e)}


def check_docker(name, info):
    d = info["dir"]
    vmid = str(info["vmid"])
    try:
        res = run_cmd(["pct", "exec", vmid, "--", "bash", "-c", f"cd {d} && docker compose config --images 2>/dev/null | sort -u"], timeout=60)
        images = [l.strip() for l in res.stdout.splitlines() if l.strip()]
        outdated, installed_ver, changelog_sections = [], "", []
        first_release_url, first_latest_ver = "", ""

        for img in images:
            if "/" not in img and ":" not in img:
                continue
            insp = run_cmd(
                [
                    "pct", "exec", vmid, "--", "docker", "image", "inspect", img,
                    "--format", '{{json .RepoDigests}}|||{{index .Config.Labels "org.opencontainers.image.version"}}|||{{index .Config.Labels "org.opencontainers.image.source"}}',
                ],
                timeout=20,
            )
            if insp.returncode != 0:
                continue
            parts = insp.stdout.strip().split("|||")
            try:
                digests = json.loads(parts[0]) if parts[0] else []
            except Exception:
                digests = []
            img_ver = parts[1].strip() if len(parts) > 1 and parts[1].strip() not in ("", "<no value>") else ""
            img_src = parts[2].strip() if len(parts) > 2 and parts[2].strip() not in ("", "<no value>") else ""

            if img_ver and (name in img.lower() or not installed_ver):
                installed_ver = img_ver

            local_shas = [dg.split("@")[-1] for dg in digests if "@" in dg]
            if not local_shas:
                continue

            rem_res = run_cmd(["pct", "exec", vmid, "--", "docker", "buildx", "imagetools", "inspect", img], timeout=30)
            if rem_res.returncode != 0:
                rem_res = run_cmd(["pct", "exec", vmid, "--", "docker", "manifest", "inspect", "-v", img], timeout=30)

            if rem_res.returncode == 0 and not any(sha in rem_res.stdout for sha in local_shas):
                outdated.append(img)
                repo = _extract_github_repo(img_src) or (info.get("repo") if name in img.lower() else None)
                gh = fetch_github_release(repo)
                new_ver = (gh or {}).get("tag") or "new"
                if not first_latest_ver:
                    first_latest_ver = new_ver
                if not first_release_url and gh and gh.get("url"):
                    first_release_url = gh["url"]
                header = f"### `{img}` (`{img_ver or 'local'}` → `{new_ver}`)"
                if gh and gh.get("body"):
                    changelog_sections.append(f"{header}\n{gh['body']}")
                else:
                    changelog_sections.append(f"{header}\nNewer image available in registry.")

        if not first_release_url and info.get("repo"):
            gh_main = fetch_github_release(info.get("repo"))
            if gh_main:
                first_release_url = gh_main.get("url", "")

        latest_display = (
            f"{len(outdated)} Images" if len(outdated) > 1
            else (first_latest_ver if outdated else (installed_ver or "aktuell"))
        )
        return {
            "label": info.get("label", name),
            "vmid": vmid,
            "images": images,
            "outdated": outdated,
            "updates": len(outdated),
            "update_available": len(outdated) > 0,
            "installed_version": installed_ver or "aktuell",
            "latest_version": latest_display,
            "release_url": first_release_url,
            "changelog": "\n\n---\n\n".join(changelog_sections),
            "error": None,
        }
    except Exception as e:
        return {"label": info.get("label", name), "vmid": vmid, "images": [], "outdated": [], "updates": 0, "update_available": False, "installed_version": "aktuell", "latest_version": "aktuell", "release_url": "", "changelog": "", "error": str(e)}


def _recalc_total():
    total = 1 if state.get("host", {}).get("update_available") else 0
    total += sum(1 for v in state.get("lxcs", {}).values() if v.get("update_available"))
    total += sum(1 for v in state.get("docker", {}).values() if v.get("update_available"))
    state["total_updates"] = total


def run_full_check():
    with state_lock:
        if state.get("checking"):
            return
        state["checking"] = True
    try:
        host_info = check_host()
        lxcs = {}
        for vmid, name in get_running_lxcs():
            info = check_lxc(vmid)
            info["name"] = name
            info["vmid"] = vmid
            lxcs[vmid] = info
        docker = {}
        for dname, dinfo in load_docker_stacks().items():
            docker[dname] = check_docker(dname, dinfo)
        backup_age = get_backup_age_days()
        with state_lock:
            state["host"] = host_info
            state["lxcs"] = lxcs
            state["docker"] = docker
            state["backup_age_days"] = backup_age
            state["last_check"] = datetime.now(timezone.utc).isoformat()
            _recalc_total()
            save_state()
    finally:
        with state_lock:
            state["checking"] = False


def refresh_single(label):
    if label == "host":
        info = check_host()
        with state_lock:
            state["host"] = info
            _recalc_total()
            save_state()
    elif label.startswith("lxc/"):
        vmid = label.split("/")[-1]
        info = check_lxc(vmid)
        with state_lock:
            old_name = state.get("lxcs", {}).get(vmid, {}).get("name", vmid)
            info["name"] = old_name
            info["vmid"] = vmid
            state.setdefault("lxcs", {})[vmid] = info
            _recalc_total()
            save_state()
    elif label.startswith("docker/"):
        name = label.split("/")[-1]
        dinfo = load_docker_stacks().get(name)
        if dinfo:
            info = check_docker(name, dinfo)
            with state_lock:
                state.setdefault("docker", {})[name] = info
                _recalc_total()
                save_state()
    else:
        run_full_check()


def set_job_status(updating, result=None, error=None):
    with state_lock:
        state["updating"] = updating
        if result is not None:
            state["last_result"] = result
        state["last_error"] = error
        save_state()


def update_host_sync():
    res = run_cmd(
        ["bash", "-c", "export DEBIAN_FRONTEND=noninteractive; apt-get update && apt-get dist-upgrade -y -o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold && apt-get autoremove -y && apt-get clean"],
        timeout=600,
    )
    if res.returncode != 0:
        raise RuntimeError(res.stderr[-300:] or "host update failed")


def update_lxc_sync(vmid):
    res = run_cmd(
        ["pct", "exec", vmid, "--", "bash", "-c", "export DEBIAN_FRONTEND=noninteractive; apt-get update && apt-get dist-upgrade -y -o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold && apt-get autoremove -y && apt-get clean"],
        timeout=600,
    )
    if res.returncode != 0:
        raise RuntimeError(res.stderr[-300:] or f"lxc {vmid} update failed")


def update_docker_sync(name, info):
    d = info["dir"]
    res = run_cmd(
        ["pct", "exec", str(info["vmid"]), "--", "bash", "-c", f"cd {d} && docker compose pull --ignore-pull-failures && docker compose up -d && docker image prune -f"],
        timeout=600,
    )
    if res.returncode != 0:
        raise RuntimeError(res.stderr[-300:] or f"docker {name} update failed")


def run_update_job(label, fn):
    def _job():
        with updating_lock:
            set_job_status(True, f"updating:{label}", None)
            try:
                fn()
                set_job_status(False, f"ok:{label}", None)
            except Exception as e:
                set_job_status(False, f"failed:{label}", str(e))
            finally:
                refresh_single(label)
    threading.Thread(target=_job, daemon=True).start()


def background_loop():
    while True:
        try:
            run_full_check()
        except Exception:
            pass
        time.sleep(CHECK_INTERVAL_SEC)


class Handler(BaseHTTPRequestHandler):
    def _send(self, code, payload):
        body = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _auth_ok(self):
        if not API_TOKEN:
            return True
        return self.headers.get("X-API-Key") == API_TOKEN

    def log_message(self, fmt, *args):
        return

    def do_GET(self):
        if self.path == "/health":
            return self._send(200, {"status": "ok"})
        if not self._auth_ok():
            return self._send(401, {"error": "unauthorized"})
        if self.path == "/status":
            with state_lock:
                return self._send(200, state)
        return self._send(404, {"error": "not found"})

    def do_POST(self):
        if not self._auth_ok():
            return self._send(401, {"error": "unauthorized"})
        if self.path == "/check":
            threading.Thread(target=run_full_check, daemon=True).start()
            return self._send(202, {"status": "check_started"})
        if self.path == "/update/host":
            run_update_job("host", update_host_sync)
            return self._send(202, {"status": "update_started", "target": "host"})
        if self.path == "/reboot/host":
            threading.Thread(target=lambda: (time.sleep(2), run_cmd(["reboot"])), daemon=True).start()
            return self._send(202, {"status": "reboot_started", "target": "host"})
        if self.path.startswith("/reboot/lxc/"):
            vmid = self.path.split("/")[-1]
            if not vmid.isdigit():
                return self._send(400, {"error": "invalid vmid"})
            threading.Thread(target=lambda: run_cmd(["pct", "reboot", vmid], timeout=120), daemon=True).start()
            return self._send(202, {"status": "reboot_started", "target": f"lxc/{vmid}"})
        if self.path == "/update/all":
            def _all():
                if state.get("host", {}).get("update_available"):
                    update_host_sync()
                for vmid, info in list(state.get("lxcs", {}).items()):
                    if info.get("update_available"):
                        update_lxc_sync(vmid)
                for dname, dinfo in load_docker_stacks().items():
                    if state.get("docker", {}).get(dname, {}).get("update_available"):
                        update_docker_sync(dname, dinfo)
            run_update_job("all", _all)
            return self._send(202, {"status": "update_started", "target": "all"})
        if self.path.startswith("/update/lxc/"):
            vmid = self.path.split("/")[-1]
            if not vmid.isdigit():
                return self._send(400, {"error": "invalid vmid"})
            run_update_job(f"lxc/{vmid}", lambda: update_lxc_sync(vmid))
            return self._send(202, {"status": "update_started", "target": f"lxc/{vmid}"})
        if self.path.startswith("/update/docker/"):
            name = self.path.split("/")[-1]
            info = load_docker_stacks().get(name)
            if not info:
                return self._send(404, {"error": "unknown stack"})
            run_update_job(f"docker/{name}", lambda: update_docker_sync(name, info))
            return self._send(202, {"status": "update_started", "target": f"docker/{name}"})
        return self._send(404, {"error": "not found"})


if __name__ == "__main__":
    load_state()
    threading.Thread(target=background_loop, daemon=True).start()
    server = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    server.serve_forever()
