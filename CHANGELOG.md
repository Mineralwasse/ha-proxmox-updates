# Changelog

## v1.6.0
- **Echte Versionsänderungen & Changelogs im Home-Assistant-Update-Dialog:**
  - **Host & LXCs:** Zeigt für jedes ausstehende `apt`-Paket die exakte Versionsänderung (`alt → neu`) als natives Release-Notes-Changelog.
  - **Docker-Compose-Stacks:** Liest installierte OCI-Image-Versionen aus, vergleicht gegen GitHub-Releases und zeigt **Versionssprung**, **GitHub-Release-Notes** sowie direkten **`release_url`-Link** im Update-Dialog (wie bei nativen Home-Assistant-Updates).

## v1.5.0
- **Proxmox Center UI-Redesign:** KPI-Übersichtsleiste (Offene Updates, PVE Disk/RAM, LXCs/Docker, Backup-Alter), Filter-Tabs (*Alle / Updates / LXCs / Docker*), Toast-Rückmeldungen, Sicherheitsabfrage vor Neustarts und Paket-/Image-Vorschau direkt in den Karten.
- **Bugfix LXC-Metriken & Neustart-Buttons:** Entity-ID-Auflösung auf vollständigen Slug (`sensor.<slug>_disk`, `sensor.<slug>_ram`, `button.<slug>_neustart`) korrigiert – alle LXC-Disk-/RAM-Balken und Neustart-Buttons funktionieren jetzt zuverlässig.
- **Bugfix Filter:** HACS-Entity `update.proxmox_lxc_docker_updates` wird nicht mehr fälschlich als LXC gelistet.

## v1.4.1
- Deutsches Datum-/Uhrzeitformat (`TT.MM.JJJJ, HH:MM Uhr`) und Inline-SVG-Power-Icon für Host-Neustart.

## v1.4.0
- Eigenes Frontend-Panel („Proxmox Center“) automatisch in der Home-Assistant-Seitenleiste.

## v1.3.1
- Versionsbump auf `1.3.1` für HACS-Release-Erkennung.

## v1.3.0
- Disk/RAM-Sensoren, Backup-Alter-Sensor, Paketliste im Update-Dialog, Auto-Cleanup (`docker image prune -f`) und Neustart-Buttons.

## v1.2.0
- PVE-Host-Update, Reboot-Sensor, echte Docker-Image-Digest-Prüfung, Alle-aktualisieren-Button und Status-Sensoren.

## v1.1.0
- UI Config Flow (kein YAML nötig), DE/EN-Übersetzungen.

## v1.0.0
- Erstes Release.
