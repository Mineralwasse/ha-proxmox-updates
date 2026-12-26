# Changelog

## v1.9.1
- **Automatisches Frontend Cache-Busting:** Hängt jetzt automatisch `?v=<version>` aus `manifest.json` an `proxmox-updates-panel.js` an, damit die Home-Assistant-App und Browser nach jedem Update sofort die neueste Oberfläche (inkl. VMs, Live-Suche, Versionen & GB-Werten) laden.

## v1.9.0
- **Unterstützung für kompatible Proxmox-VMs:** Automatische Erkennung über QEMU Guest Agent (`apt`-VMs wie `proxmox-agy`, überspringt HAOS), inkl. Update-, Disk-/RAM- und Neustart-Entities sowie eigener VM-Sektion im Proxmox Center.

## v1.8.0
- Reichhaltiges Proxmox Center Frontend: PVE-Version, Kernel, CPU-Temp, Load, Uptime, GB-Angaben, IP-Adressen, Docker-Versionen, Container-Status, Releases-Links und Live-Suchleiste.
