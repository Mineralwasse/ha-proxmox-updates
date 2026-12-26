# Changelog

## v1.9.0
- **Unterstützung für kompatible Proxmox-VMs:**
  - Erkennt automatisch laufende VMs mit QEMU Guest Agent und `apt` (z. B. Debian/Ubuntu-VMs wie `proxmox-agy`); nicht-`apt`-VMs wie **Home Assistant OS** werden sauber übersprungen.
  - Eigene `update.proxmox_vm_*`-Entities mit `alt → neu` Paket-Changelogs, Disk-/RAM-Sensoren, Neustart-Buttons und Neustart-Erforderlich-Hinweis.
  - Neuer **VMs**-Filter-Tab und eigene VM-Sektion im **Proxmox Center**.

## v1.8.0
- Reichhaltiges Proxmox Center Frontend: PVE-Version, Kernel, CPU-Temp, Load, Uptime, GB-Angaben, IP-Adressen, Docker-Versionen, Container-Status, Releases-Links und Live-Suchleiste.

## v1.7.0
- Vollautomatische Erkennung neuer LXCs & Docker-Compose-Stacks ohne `stacks.json` und ohne Home-Assistant-Neustart.

## v1.6.0
- Echte Versionsänderungen (`alt → neu`) & GitHub-Changelogs direkt im Home-Assistant-Update-Dialog.
