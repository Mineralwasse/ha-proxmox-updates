# Changelog

## v1.4.0
- **Eigenes Frontend-Panel („Proxmox Center“):** Wird bei der Installation vollautomatisch in der Home-Assistant-Seitenleiste registriert (kein Lovelace-Dashboard oder YAML nötig).
- Modernes Dark/Light-Design mit Hero-Status-Banner, Proxmox-Akzentfarben, animierten Disk-/RAM-Balken und Direkt-Buttons für Updates & Neustarts.

## v1.3.1
- Versionsbump auf `1.3.1` für HACS-Release-Erkennung.

## v1.3.0
- **PVE Host & LXC Ressourcen:** Neue Sensoren für `Disk %` und `RAM %` pro Host und laufendem LXC.
- **Backup-Alter-Sensor:** `sensor.proxmox_backup_alter` zeigt das Alter des letzten `vzdump`-Backups in Tagen.
- **Paketliste / Changelog im Update-Dialog:** `release_summary` listet alle ausstehenden `apt`-Pakete bzw. Docker-Images direkt im Home-Assistant-Update-Dialog.
- **Auto-Cleanup:** `docker image prune -f` läuft automatisch nach jedem Docker-Update.
- **Neustart-Buttons:** `button.proxmox_host_neustart` sowie ein Neustart-Button für jeden LXC.

## v1.2.0
- **PVE Host Update:** Eigene `update.proxmox_host_pve`-Entity inkl. `binary_sensor.proxmox_neustart_erforderlich`.
- **Echte Docker-Image-Update-Erkennung:** Digest-Vergleich zwischen lokalem Image und Registry.
- **„Alle aktualisieren“-Button:** Aktualisiert PVE-Host, LXCs und Docker-Stacks nacheinander.
- **Status-Sensoren:** `total_updates`, `last_result`, `last_check`, `last_error` und `updating`.

## v1.1.0
- **UI Config Flow:** Einrichtung komplett per Dialog (kein YAML mehr nötig), inkl. DE/EN-Übersetzungen.

## v1.0.0
- Erstes Release: Native `update.*`-Entities für Proxmox LXCs und Docker-Compose-Stacks sowie `Proxmox Updates jetzt prüfen`-Button.
