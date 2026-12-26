# Changelog

## v1.10.1
- **Host-Neustart-Button entfernt** (sowohl aus dem Proxmox Center als auch aus `button.py`).
- **Redundanzen bereinigt:** Doppelte KPI-Kacheln im Hero-Banner entfernt – alle Zähler stehen übersichtlich in den Filter-Tabs, PVE-Metriken einmalig auf der Host-Karte und Backup-Alter/Letzte Prüfung kompakt in der Kopfzeile.

## v1.10.0
- Echte Live-Fortschrittsbalken, 3-Sekunden-Active-Polling, Button-Spinner und automatisches Ausblenden von Install-Buttons wenn alles aktuell ist.

## v1.9.1
- Automatisches Frontend Cache-Busting (`?v=<version>`).

## v1.9.0
- Unterstützung für kompatible Proxmox-VMs über QEMU Guest Agent (überspringt HAOS).
