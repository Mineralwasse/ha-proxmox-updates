# Changelog

## v1.8.0
- **Deutlich reichhaltigeres Proxmox Center Frontend:**
  - **PVE-Host:** Zeigt PVE-Version (`PVE 9.3.1`), Kernel-Version, CPU-Temperatur, Load-Average, Uptime sowie exakte Disk- & RAM-Werte (`48G / 94G`, `21.0 / 39.0 GB`).
  - **LXC-Karten:** Zeigen OS-Version (`Debian 13`), lokale IP-Adresse, Uptime sowie exakte Disk- & RAM-Angaben in GB zusätzlich zu den Prozentbalken.
  - **Docker-Compose-Karten:** Zeigen die **aktuell installierte Version** prominent als Pill-Badge, den **Container-Status** (`2/2 running`), den Stack-Pfad (`/opt/...`) sowie einen direkten **Releases-Link** zu GitHub.
  - **Live-Suchleiste:** Sofortiges Filtern nach Name, IP, OS oder Version neben den Filter-Tabs.

## v1.7.0
- **Vollautomatische Erkennung neuer LXCs & Docker-Compose-Stacks** ohne `stacks.json` und ohne Home-Assistant-Neustart.
- Multi-Arch-Fix (`docker buildx imagetools inspect`), Per-Container-Changelogs und Sofort-Refresh nach Einzel-Updates.

## v1.6.0
- Echte Versionsänderungen (`alt → neu`) & GitHub-Changelogs direkt im Home-Assistant-Update-Dialog.

## v1.5.0
- Proxmox Center UI-Redesign mit KPI-Leiste, Filter-Tabs, Sicherheitsabfragen und Toast-Meldungen.

## v1.4.1
- Deutsches Datum-/Uhrzeitformat und Inline-SVG-Power-Icon.

## v1.4.0
- Eigenes Frontend-Panel („Proxmox Center“) automatisch in der Home-Assistant-Seitenleiste.
