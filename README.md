# ha-borg-server

Home-Assistant-App-Repository mit einer App und der passenden Integration:

- **[Borg Server](borg_server/)** (App): macht eine am HA-Host
  angeschlossene Festplatte zum BorgBackup-Ziel: ein gemeinsames Repo für
  alle Clients mit Deduplizierung, ein Wächter vor `borg serve` (jeder
  Client sieht nur seine Backups und kann nur neue schreiben), festes
  Namensschema, Downloads als tar.gz/zip/7z, Wartung, Oberfläche in der
  Seitenleiste, MQTT-Geräte und Backup-Speicherort von Home Assistant.
- **[Borg Server](custom_components/borg_server/)** (Integration, HACS):
  meldet die Platte in Home Assistant als Speicherort für Backups an.

## Installation

Einstellungen → Apps → App-Store → ⋮ → Repositories →
`https://github.com/Seoka/ha-borg-server` hinzufügen, dann **Borg Server**
installieren. Die App wird auf dem HA-Host gebaut.

Für HA-Backups in Borg zusätzlich die Integration: HACS → ⋮ →
Benutzerdefinierte Repositories → dieses Repository, Typ **Integration** →
„Borg Server“ herunterladen → HA neu starten. Details in der
[Doku der App](borg_server/DOCS.md#home-assistant-backups-in-borg).

## Entwicklung

```sh
tests/build.sh              # Image bauen (optional: Pfad zu zusätzlichem CA-Bundle)
tests/unit.sh               # Unit-Tests (pytest im Testimage, echtes borg), Abdeckung mindestens 85 %
sudo tests/integration.sh   # End-to-End: API, borg über SSH, Wartung, MQTT (Mosquitto)
sudo tests/format.sh        # Löschen/Formatieren aus der Konfiguration
sudo tests/protected.sh     # Schutzmodus: nichts löschen, wenn Partitionen nicht lesbar
sudo tests/ha_e2e.sh        # echtes Home Assistant: Erkennung, Backup in Borg, Download, Löschen
```

Die Unit-Tests (`tests/unit/`) laufen im Testimage mit derselben Python-
und Borg-Fassung wie die App und messen die Abdeckung von
`borg_server/app/borgsrv` einschließlich der Unterprozesse (Wächter,
Übertragung, Archivliste, Belegung). Die CI bricht unter 85 % ab.

Der Integrationstest prüft unter anderem: Übernahme alter Repos,
`borg create` über SSH mit echten Clients, Sichtbarkeit nur eigener
Archive, gesperrtes Löschen/prune/Umbenennen/check, Checkpoint und
Fortsetzen, Deduplizierung über Clients, Namensschema, Wartung je Client,
Downloads (zip/7z mit Passwort), HA-Backups entpackt und zurückgebaut,
MQTT und den Betrieb ohne Platte. Der HA-Test sichert ein echtes
Home Assistant in Borg und stellt es daraus wieder her.

In dieses Repo gehören keine Geheimnisse. Public-Keys, Passphrasen und
Adressen stehen nur in der App-Konfiguration in Home Assistant.
