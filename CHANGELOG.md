# Changelog

## v2.1.0

- PBS-Backupprüfung mit bestätigter Gast- und Datastore-Zuordnung und optionaler Verifikationspflicht.
- Bestätigte, zeitlich begrenzte Wartungspläne mit Zielauswahl und Cluster-Prüfungen vor Host-Updates.
- Bestätigte Compose-Image-Rollbacks mit gespeichertem Digest, Replikat- und Healthcheck.

## v2.0.0

- Versionierte Agent-API und gemeinsames Release für Agent und Home-Assistant-Integration.
- Lesemodus als Standard, separater Wartungsschlüssel, HTTPS für entfernte Verbindungen und Administratorprüfung für Wartungsaktionen.
- Konfliktgeschützte Aufträge mit Vorschau, Zielergebnissen und nachvollziehbarem Fortschritt. Fehlerhafte und veraltete Prüfungen werden im Panel angezeigt.
- VM-Unterstützung für kompatible APT-Gäste, Docker-Compose-Erkennung mit expliziter Wartungsfreigabe und Backup-Alter pro Gast.
- Mehrknotenansicht mit stabilen Geräte- und Entity-IDs, sicheren DOM-Texten und sicher geprüften Releases-Links.
- Installer mit lokalen, zur Integration passenden Dateien, Upgrade-Sicherung und Healthcheck mit Rückabwicklung.

## v1.10.1
- **Host-Neustart-Button entfernt** (sowohl aus dem Proxmox Center als auch aus `button.py`).
- **Redundanzen bereinigt:** Doppelte KPI-Kacheln im Hero-Banner entfernt – alle Zähler stehen übersichtlich in den Filter-Tabs, PVE-Metriken einmalig auf der Host-Karte und Backup-Alter/Letzte Prüfung kompakt in der Kopfzeile.

## v1.10.0
- Echte Live-Fortschrittsbalken, 3-Sekunden-Active-Polling, Button-Spinner und automatisches Ausblenden von Install-Buttons wenn alles aktuell ist.

## v1.9.1
- Automatisches Frontend Cache-Busting (`?v=<version>`).

## v1.9.0
- Unterstützung für kompatible Proxmox-VMs über QEMU Guest Agent (überspringt HAOS).
