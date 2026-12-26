# Proxmox LXC & Docker Updates for Home Assistant

Manage **Proxmox Host (PVE)**, **LXC container OS updates (`apt`)**, and **Docker Compose stacks** directly from Home Assistant — with **native `update.*` entities**, **version diffs & changelogs**, **Disk/RAM/Backup monitoring**, and a built-in **Proxmox Center** sidebar UI.

---

## Features

- **Built-in Sidebar Frontend („Proxmox Center“):** Automatically registered in the Home Assistant sidebar on setup — no YAML or Lovelace dashboard setup required.
- **Native `update.*` Entities:** Appear under **Settings → System → Updates** with working **Install** buttons.
- **Real Version Diffs & Changelogs:**
  - **Host & LXCs:** Exact `old → new` `apt` package list directly inside Home Assistant's Release Notes dialog.
  - **Docker Compose Stacks:** Multi-arch OCI digest comparison (`docker buildx imagetools inspect`) + automatic GitHub Release Notes per outdated container.
- **Auto Cleanup:** Runs `docker image prune -f` automatically after Docker updates.
- **System Monitoring & Controls:** Disk % & RAM % sensors for Host + every running LXC, `vzdump` backup age sensor, Reboot Required binary sensor, **Check Now**, **Update All**, and **Reboot** buttons (with confirmation dialogs).
- **Zero External Dependencies:** The Proxmox host agent uses Python 3 standard library only — no SSH keys inside Home Assistant.

---

## Step 1: Install the Agent on your Proxmox Host (`pve`)

Run this one-liner as `root` on your Proxmox VE host:

```bash
bash -c "$(curl -fsSL https://raw.githubusercontent.com/Mineralwasse/ha-proxmox-updates/main/proxmox-agent/install.sh)"
```

This installs `/opt/pve-update-agent/agent.py` as a `systemd` service on port **`8099`** and generates a random `API_TOKEN` in `/opt/pve-update-agent/.env`.

### Optional: Configure Docker Compose Stacks & Backup Directory

1. **Docker Compose stacks:** Edit `/opt/pve-update-agent/stacks.json`:
   ```json
   {
     "paperless": {
       "vmid": "107",
       "dir": "/opt/paperless",
       "label": "Paperless-ngx (CT 107)",
       "repo": "paperless-ngx/paperless-ngx"
     },
     "immich": {
       "vmid": "106",
       "dir": "/opt/immich",
       "label": "Immich (CT 106)",
       "repo": "immich-app/immich"
     }
   }
   ```
   *(All running LXC containers are discovered automatically via `pct list` — you only need `stacks.json` for Docker Compose stacks.)*

2. **Backup directory:** If your `vzdump` backups are stored on external storage (e.g. `/mnt/pve/UsbSSD/dump`), update `BACKUP_DIR` in `/opt/pve-update-agent/.env`.

3. **Restart the agent:**
   ```bash
   systemctl restart pve-update-agent
   ```

---

## Step 2: Install the Integration in Home Assistant (via HACS)

1. Open **HACS** in Home Assistant.
2. Menu (top right) → **Custom repositories**.
3. Add URL:
   ```text
   https://github.com/Mineralwasse/ha-proxmox-updates
   ```
   Category: **Integration** → **Add**.
4. Search for **Proxmox LXC & Docker Updates** and click **Download**.
5. **Restart Home Assistant**.

---

## Step 3: Set Up via UI Dialog (No YAML Required)

1. Go to **Settings → Devices & Services → Add Integration**.
2. Search for **Proxmox LXC & Docker Updates**.
3. Enter your details:
   - **Agent URL:** `http://<YOUR_PROXMOX_IP>:8099`
   - **API Key:** the `API_TOKEN` from `/opt/pve-update-agent/.env`
   - **Check interval:** `300` (seconds)
4. Click **Submit**.

---

## Step 4: Use Proxmox Center

- Open **Proxmox Center** directly from the Home Assistant sidebar to view live Disk/RAM gauges, filter updates, inspect package/image changelogs, and trigger updates or reboots.
- All updates also appear natively under **Settings → System → Updates**.
