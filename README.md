# Proxmox LXC & Docker Updates for Home Assistant

Manage **Proxmox Host (PVE)**, **LXC container OS updates (`apt`)**, and **Docker Compose stacks** directly from Home Assistant — with **zero-config auto-discovery**, **native `update.*` entities**, **version diffs & changelogs**, **Disk/RAM/Backup monitoring**, and a built-in **Proxmox Center** sidebar UI.

---

## Features

- **100% Auto-Discovery:** Automatically discovers all running LXC containers **and** all Docker Compose stacks (`docker-compose.yml` / `compose.yml` in `/opt`, `/srv`, `/root`, `/home`) — new containers and stacks are automatically added to Home Assistant live without restarting.
- **Built-in Sidebar Frontend („Proxmox Center“):** Automatically registered in the Home Assistant sidebar on setup — no YAML or Lovelace dashboard setup required.
- **Native `update.*` Entities:** Appear under **Settings → System → Updates** with working **Install** buttons.
- **Real Version Diffs & Changelogs:**
  - **Host & LXCs:** Exact `old → new` `apt` package list directly inside Home Assistant's Release Notes dialog.
  - **Docker Compose Stacks:** Multi-arch OCI digest comparison (`docker buildx imagetools inspect`) + automatic GitHub Release Notes per outdated container.
- **Auto Cleanup & Instant Refresh:** Runs `docker image prune -f` after Docker updates and refreshes the updated target within ~2 seconds.
- **System Monitoring & Controls:** Disk % & RAM % sensors for Host + every running LXC, `vzdump` backup age sensor, Reboot Required binary sensor, **Check Now**, **Update All**, and **Reboot** buttons (with confirmation dialogs).

---

## Step 1: Install the Agent on your Proxmox Host (`pve`)

Run this one-liner as `root` on your Proxmox VE host:

```bash
bash -c "$(curl -fsSL https://raw.githubusercontent.com/Mineralwasse/ha-proxmox-updates/main/proxmox-agent/install.sh)"
```

This installs `/opt/pve-update-agent/agent.py` as a `systemd` service on port **`8099`** and generates a random `API_TOKEN` in `/opt/pve-update-agent/.env`.

### Optional Tweaks

- **Backup directory:** If your `vzdump` backups are on external storage (e.g. `/mnt/pve/UsbSSD/dump`), set `BACKUP_DIR` in `/opt/pve-update-agent/.env` and run `systemctl restart pve-update-agent`.
- **Custom Docker stacks:** All stacks in `/opt`, `/srv`, `/root`, `/home` are detected automatically. Only if you keep a stack elsewhere, add it to `/opt/pve-update-agent/stacks.json`.

---

## Step 2: Install the Integration in Home Assistant (via HACS)

1. Open **HACS** in Home Assistant → Menu (top right) → **Custom repositories**.
2. Add URL: `https://github.com/Mineralwasse/ha-proxmox-updates` (Category: **Integration**) → **Add**.
3. Search for **Proxmox LXC & Docker Updates** → **Download** → **Restart Home Assistant**.

---

## Step 3: Set Up via UI Dialog (No YAML Required)

1. **Settings → Devices & Services → Add Integration → Proxmox LXC & Docker Updates**
2. Enter:
   - **Agent URL:** `http://<YOUR_PROXMOX_IP>:8099`
   - **API Key:** the `API_TOKEN` from `/opt/pve-update-agent/.env`
   - **Check interval:** `300` (seconds)
3. Click **Submit** and open **Proxmox Center** from the sidebar!
