# Proxmox LXC & Docker Updates for Home Assistant

A lightweight Home Assistant custom integration that exposes **native `update.*` entities** for all running **Proxmox LXC containers** (`apt` package updates) and **Docker Compose stacks** inside your LXCs — plus a **manual check button** to refresh all update statuses immediately.

---

## Features

- **Native Update Entities:** Appear directly under **Settings → System → Updates** with a working **Install / Update** button.
- **LXC OS Updates:** Automatically detects all running LXC containers and checks for pending `apt` updates.
- **Docker Compose Updates:** Supports updating configured Docker Compose stacks (`docker compose pull && docker compose up -d`).
- **Manual Check Button:** Includes a **`Proxmox Updates jetzt prüfen`** button to trigger an immediate check at any time.
- **Local & Lightweight:** Uses Python standard library only on the Proxmox host — no SSH keys required inside Home Assistant.

---

## Prerequisites

Run a small HTTP agent (`pve-update-agent`) on your Proxmox host that exposes the following endpoints (secured via `X-API-Key` header):

- `GET /health` – Health check
- `GET /status` – Returns JSON with `lxcs`, `docker`, `total_updates`, `last_check`, and `checking`
- `POST /check` – Triggers an immediate update check
- `POST /update/lxc/<vmid>` – Runs `apt-get dist-upgrade` in the specified LXC
- `POST /update/docker/<stack>` – Runs `docker compose pull && docker compose up -d` for the specified stack

Default port: `8099`.

---

## Installation (via HACS)

1. Open **HACS** in Home Assistant.
2. Click the menu (top right) → **Custom repositories**.
3. Add repository URL:
   ```text
   https://github.com/Mineralwasse/ha-proxmox-updates
   ```
   Category: **Integration**
4. Click **Add**, then search for **Proxmox LXC & Docker Updates** and click **Download**.
5. Restart Home Assistant.

### Manual Installation

Copy the `custom_components/proxmox_updates` folder into your Home Assistant `/config/custom_components/` directory and restart Home Assistant.

---

## Configuration

Add the following block to your `configuration.yaml` and replace the placeholders with your own values:

```yaml
proxmox_updates:
  url: http://<PROXMOX_IP>:8099
  api_key: "<YOUR_API_KEY>"
  scan_interval: 300
```

| Option | Required | Description |
| --- | --- | --- |
| `url` | Yes | Base URL of your `pve-update-agent` (e.g. `http://192.168.1.99:8099`). |
| `api_key` | No | Secret key sent in the `X-API-Key` HTTP header. |
| `scan_interval` | No | Polling interval in seconds (default: `300`). |

After saving `configuration.yaml`, restart Home Assistant.

---

## Usage

- **View & Install Updates:** Go to **Settings → System → Updates** in Home Assistant. Every running LXC and configured Docker stack appears as a native update entity.
- **Check Immediately:** Press the **`Proxmox Updates jetzt prüfen`** button entity (or add it to any dashboard card) to trigger an immediate check on your Proxmox host.
