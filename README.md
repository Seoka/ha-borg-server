# ha-borg-server

Home-Assistant-App-Repository mit einer App:

- **[Borg Server](borg_server/)**: macht eine am HA-Host angeschlossene
  Festplatte zum BorgBackup-Ziel (`borg serve` über SSH, ein Repo je
  Client, append-only, Wartung, Oberfläche in der Seitenleiste,
  MQTT-Geräte).

## Installation

Einstellungen → Apps → App-Store → ⋮ → Repositories →
`https://github.com/Seoka/ha-borg-server` hinzufügen, dann **Borg Server**
installieren. Die App wird auf dem HA-Host gebaut.

## Entwicklung

```sh
tests/build.sh              # Image bauen (optional: Pfad zu zusätzlichem CA-Bundle)
sudo tests/integration.sh   # End-to-End: API, borg über SSH, Wartung, MQTT (Mosquitto)
sudo tests/format.sh        # Löschen/Formatieren aus der Konfiguration
sudo tests/protected.sh     # Schutzmodus: nichts löschen, wenn Partitionen nicht lesbar
```

Der Integrationstest prüft: Einhängen, `borg init`/`create` über SSH,
Isolation der Repos, keine Shell, append-only, Quota, Wartung, Sensoren
und den Abbruch ohne Platte.

In dieses Repo gehören keine Geheimnisse. Public-Keys, Passphrasen und
Adressen stehen nur in der App-Konfiguration in Home Assistant.
