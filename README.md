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

### Kanäle: stabil und develop

| Kanal | Repository-URL | Stand | Version |
| --- | --- | --- | --- |
| stabil | `https://github.com/Seoka/ha-borg-server` | Branch `main` = Stand auf dem Produktiv-HA | `0.5.7` |
| develop | `https://github.com/Seoka/ha-borg-server#develop` | Branch `develop`, jeder gemergte PR | `0.5.8-develop` |

Home Assistant behandelt beide URLs als eigene Repositories. Nicht beide auf
demselben Host mit derselben Platte betreiben. Im develop-Kanal zeigt die
Oberfläche oben ein Band „DEVELOP“ mit der Version. Weil sich die Nummer
dort erst mit dem nächsten Release ändert, holt man neuere develop-Stände mit
**Nach Updates suchen** und **Neu bauen**.

**Versionen** (`tools/version.py`): Auf develop steht immer
`<nächste Patch>-develop`. Ein Release (`release/*` von develop, `hotfix/*`
von main) setzt die echte Nummer mit `tools/version.py set X.Y.Z` und
benennt im CHANGELOG „Unveröffentlicht“ in die Nummer um; ein PR nach main
mit develop-Version wird abgelehnt (`Git-Flow prüfen`). Nach dem grünen
Build auf main merged `sync-develop.yaml` main nach develop und setzt die
Kennung wieder (eigener Commit; der develop-Wächter lässt neben PR-Merges
und reinen Merges von main nur solche reinen Versions-Commits zu). Der
CHANGELOG wird dabei per `merge=union` zusammengeführt (`.gitattributes`).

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

## Lizenz

Borg Server (App und Integration) steht unter der
[GNU GPL, Version 3 oder später](LICENSE) (`GPL-3.0-or-later`),
Copyright (C) 2026 Martin Alexander Seuser. Fremdcode und
seine Lizenzen: [THIRD_PARTY_NOTICES.md](borg_server/THIRD_PARTY_NOTICES.md).

### Fertige Images weitergeben

Die App wird derzeit auf dem HA-Host gebaut; dabei gibt dieses Repo nur den
eigenen Quellcode weiter. Werden fertige Images veröffentlicht (z. B. über
GHCR mit `image:` in `config.yaml`), enthält jedes Image GPL-Software aus
Alpine. Dann gehört zu jedem veröffentlichten Image das passende
Quellcode-Paket an dasselbe Release:

```sh
tests/build.sh                                        # bzw. das Release-Image
tools/source-bundle.py borg-server:test /tmp/quellen  # -> borg-server-sources-<version>.tar
```

Das Skript nimmt die Paketliste aus dem Image, holt für jedes Paket mit
Copyleft-Lizenz Rezept (aports, Commit notiert) und Quellarchive und bricht
ab, wenn eine Version nicht zum Image passt. Image und Quellcode-Paket also
im selben Lauf bauen und gemeinsam veröffentlichen, und beides mindestens
drei Jahre verfügbar halten.

