# ha-borg-server

Home-Assistant-App-Repository mit einer App und der passenden Integration:

- **[Borg Server](borg_server/)** (App): macht eine am HA-Host
  angeschlossene Festplatte zum BorgBackup-Ziel (`borg serve` über SSH, ein
  Repo je Client, append-only, Wartung, Oberfläche in der Seitenleiste,
  MQTT-Geräte) und zum Backup-Speicherort von Home Assistant.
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
sudo tests/integration.sh   # End-to-End: API, borg über SSH, Wartung, MQTT (Mosquitto)
sudo tests/format.sh        # Löschen/Formatieren aus der Konfiguration
sudo tests/protected.sh     # Schutzmodus: nichts löschen, wenn Partitionen nicht lesbar
sudo tests/ha_e2e.sh        # echtes Home Assistant: Erkennung, Backup in Borg, Download, Löschen
```

Der Integrationstest prüft: Einhängen, `borg init`/`create` über SSH,
Isolation der Repos, keine Shell, append-only, Quota, Wartung, Sensoren
und den Abbruch ohne Platte.

In dieses Repo gehören keine Geheimnisse. Public-Keys, Passphrasen und
Adressen stehen nur in der App-Konfiguration in Home Assistant.
