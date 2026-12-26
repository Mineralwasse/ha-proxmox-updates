# Proxmox LXC & Docker Updates (Home Assistant Integration)

Native `update.*`-Entities und ein **„Jetzt prüfen“**-Button für alle Proxmox LXCs und Docker-Compose-Stacks.

## Installation via HACS
1. **HACS → Benutzerdefinierte Repositories**
2. URL: `https://github.com/Mineralwasse/ha-proxmox-updates` (Typ: **Integration**)
3. **Herunterladen** & Home Assistant neu starten

## `configuration.yaml`
```yaml
proxmox_updates:
  url: http://192.168.1.99:8099
  api_key: "DEIN_API_KEY"
  scan_interval: 300
```
