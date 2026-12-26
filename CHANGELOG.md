# Changelog

## v1.10.0
- **Echte Live-Fortschrittsbalken & Button-Feedback:**
  - Während Prüfungen oder Updates schaltet der Coordinator automatisch auf **3-Sekunden-Live-Polling** um und zeigt im Hero-Banner einen animierten **Fortschrittsbalken mit Prozentangabe & aktuellem Schritt** (z. B. *„Prüfe LXC 107 (docker-paperless)… 64 %“*).
  - Jeder Button zeigt beim Klick sofort einen **Lade-Spinner**, sperrt Doppelklicks (`disabled`) und blendet auf der jeweiligen Karte einen Fortschrittsbalken ein.
- **Aufgeräumte Karten:** *Alle aktualisieren* sowie alle *Installieren / Aktualisieren*-Buttons werden **ausgeblendet**, wenn es aktuell nichts zu installieren gibt.
- Neue Entities: `binary_sensor.proxmox_prufung_lauft`, `sensor.proxmox_fortschritt`, `sensor.proxmox_fortschritt_text`.

## v1.9.1
- Automatisches Frontend Cache-Busting (`?v=<version>`).

## v1.9.0
- Unterstützung für kompatible Proxmox-VMs über QEMU Guest Agent (überspringt HAOS).

## v1.8.0
- Reichhaltiges Proxmox Center Frontend (Versionen, Kernel, CPU-Temp, GB-Angaben, IP-Adressen, Live-Suche).
