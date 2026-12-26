# Changelog

## v1.7.0
- **Vollautomatische Erkennung neuer LXCs & Docker-Compose-Stacks:**
  - Der Proxmox-Agent erkennt jetzt automatisch alle `docker-compose.yml` / `compose.yml` in `/opt`, `/srv`, `/root` und `/home` aller laufenden LXCs – keine manuelle `stacks.json` mehr nötig.
  - Home Assistant legt neue `update.*`-, `sensor.*`- und `button.*`-Entities im laufenden Betrieb automatisch an, sobald ein neuer LXC oder Docker-Stack hinzukommt (ohne HA-Neustart).
- **Multi-Arch-Fix & Per-Container-Changelogs:** Nutzt `docker buildx imagetools inspect` gegen Fehlalarme und zeigt bei Multi-Container-Stacks die GitHub-Release-Notes für jeden aktualisierbaren Container einzeln an.
- **Sofort-Refresh nach Einzel-Updates:** Aktualisierte Container springen nach ~2 Sekunden direkt auf *Aktuell*.

## v1.6.0
- **Echte Versionsänderungen & Changelogs im Home-Assistant-Update-Dialog:**
  - **Host & LXCs:** Zeigt für jedes ausstehende `apt`-Paket die exakte Versionsänderung (`alt → neu`) als natives Release-Notes-Changelog.
  - **Docker-Compose-Stacks:** Liest installierte OCI-Image-Versionen aus, vergleicht gegen GitHub-Releases und zeigt **Versionssprung**, **GitHub-Release-Notes** sowie direkten **`release_url`-Link** im Update-Dialog (wie bei nativen Home-Assistant-Updates).

## v1.5.0
- **Proxmox Center UI-Redesign:** KPI-Übersichtsleiste, Filter-Tabs, Toast-Rückmeldungen, Sicherheitsabfrage vor Neustarts und Paket-/Image-Vorschau.
- **Bugfix LXC-Metriken & Neustart-Buttons:** Korrekte Entity-ID-Auflösung für alle LXC-Sensoren und Neustart-Buttons.

## v1.4.1
- Deutsches Datum-/Uhrzeitformat (`TT.MM.JJJJ, HH:MM Uhr`) und Inline-SVG-Power-Icon.

## v1.4.0
- Eigenes Frontend-Panel („Proxmox Center“) automatisch in der Home-Assistant-Seitenleiste.

## v1.3.1
- Versionsbump auf `1.3.1`.

## v1.3.0
- Disk/RAM-Sensoren, Backup-Alter-Sensor, Paketliste, Auto-Cleanup und Neustart-Buttons.

## v1.2.0
- PVE-Host-Update, Reboot-Sensor, echte Docker-Image-Digest-Prüfung, Alle-aktualisieren-Button und Status-Sensoren.

## v1.1.0
- UI Config Flow (kein YAML nötig), DE/EN-Übersetzungen.

## v1.0.0
- Erstes Release.
