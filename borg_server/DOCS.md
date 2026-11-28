# Borg Server

Macht eine am Home-Assistant-Host angeschlossene USB-Festplatte zum
BorgBackup-Ziel. Andere Rechner (z. B. ein Server) sichern per SSH mit
`borg` dorthin. Jeder Client bekommt sein eigenes Repo und kann nur
`borg serve` ausführen, keine Shell, kein Zugriff auf andere Repos.

## Funktionsweise

1. Beim Start sucht die App ein Dateisystem mit dem Label `disk_label`,
   prüft es (`e2fsck -p`) und hängt es unter `/backup-disk` ein.
   **Ohne Platte startet kein SSH-Dienst**, die App beendet sich.
2. Für jeden Eintrag unter `clients` wird `/backup-disk/repos/<name>`
   angelegt und der Public-Key mit erzwungenem Kommando eingetragen:
   `borg serve --restrict-to-repository … [--append-only] [--storage-quota …]`.
3. Täglich zur eingestellten Uhrzeit laufen lokal `borg prune` und
   `borg compact`, am Prüftag zusätzlich `borg check --repository-only`.
4. Alle 10 Minuten werden Sensoren in Home Assistant gesetzt.

## Platte vorbereiten

Die Platte braucht ein **ext4**-Dateisystem mit dem Label aus `disk_label`
(Standard `borgbackup`). Neue Platten sind meist mit NTFS oder exFAT
formatiert. Das Löschen und Formatieren geht komplett in der Konfiguration:

1. Unter **Platte zum Formatieren** die USB-Platte aus der Liste wählen
   (die ganze Platte, nicht eine Partition).
2. **Löschen und formatieren** einschalten.
3. Ins Feld **Bestätigung** genau `ERASE` schreiben.
4. Speichern und die App (neu) starten.

Die App löscht alle vorhandenen Partitionen und Signaturen, legt eine
GPT-Tabelle mit einer ext4-Partition an, hängt sie ein und läuft danach
normal weiter. Anschließend schaltet sie **Löschen und formatieren** in
ihrer eigenen Konfiguration wieder aus und leert die Bestätigung.

Sicherungen:

- Ohne `ERASE` in der Bestätigung passiert nichts.
- Nur ganze Platten, die per **USB** angeschlossen sind.
- Abbruch, wenn die Platte Home-Assistant-OS-Partitionen enthält oder
  eingehängt ist.
- Klappt das Zurücksetzen der Optionen nicht, erkennt die App beim nächsten
  Start an der Dateisystem-UUID, dass sie diese Platte schon formatiert hat,
  und löscht sie **nicht** noch einmal.

**Achtung:** Eine schon genutzte Backup-Platte kann so gezielt neu
formatiert werden. Alle Backups darauf sind dann weg.

## Konfiguration

| Option | Bedeutung |
|---|---|
| `disk_label` | Label des Dateisystems auf der Backup-Platte |
| `format_disk` | Platte zum Löschen und Formatieren (Auswahlliste) |
| `format_erase` | Löschen und formatieren beim nächsten Start |
| `format_confirm` | Muss `ERASE` sein, sonst wird nicht gelöscht |
| `hdd_idle_minutes` | Spindown nach x Minuten (0 = aus). Viele USB-Adapter ignorieren das. |
| `clients[].name` | Name des Clients = Name des Repo-Verzeichnisses (`a-z`, `0-9`, `-`, `_`) |
| `clients[].public_key` | SSH-Public-Key des Clients, einzeilig, ohne eigene Optionen |
| `clients[].append_only` | `true` empfohlen: Der Client kann nichts endgültig löschen. |
| `clients[].storage_quota` | Optional, z. B. `2T` |
| `clients[].allowed_from` | Optional, erlaubte Quell-IPs/Netze, z. B. `10.8.0.2` oder `192.168.178.0/24` |
| `clients[].prune` | `false`, wenn die App dieses Repo nicht ausdünnen soll |
| `clients[].passphrase` | Nur nötig, wenn das Repo verschlüsselt ist und die App prunen soll |
| `maintenance.time` | Uhrzeit der täglichen Wartung (`HH:MM`) |
| `maintenance.check_weekday` | Tag für `borg check` oder `never` |
| `maintenance.keep_*` | Aufbewahrung für `borg prune` (0 = Regel aus) |

Beispiel:

```yaml
disk_label: borgbackup
format_erase: false
format_confirm: ""
hdd_idle_minutes: 30
clients:
  - name: seoka
    public_key: ssh-ed25519 AAAA… root@server
    append_only: true
    storage_quota: 3T
    allowed_from: 10.8.0.2
maintenance:
  time: "05:00"
  check_weekday: sun
  keep_daily: 7
  keep_weekly: 8
  keep_monthly: 24
  keep_yearly: 0
```

## Client einrichten

Auf dem Rechner, der sichern soll:

```sh
ssh-keygen -t ed25519 -N '' -f ~/.ssh/borg_ha
cat ~/.ssh/borg_ha.pub            # in public_key eintragen, App neu starten

export BORG_RSH='ssh -i ~/.ssh/borg_ha -p 2222'
export BORG_REPO='ssh://borg@<ha-adresse>:2222/backup-disk/repos/seoka'

borg init --encryption=none        # einmalig
borg create --stats --compression zstd ::'{hostname}-{now}' /pfad/zu/daten
```

Den Host-Key-Fingerprint zeigt das App-Log beim Start. Beim ersten
Verbinden damit vergleichen.

Wird das Repo verschlüsselt angelegt (`repokey`), muss für die Wartung
`passphrase` gesetzt werden, sonst schlägt `prune` fehl. Ohne
`passphrase` und mit `prune: false` braucht die App den Schlüssel nie.

## Sensoren

- `sensor.borg_server_disk_free`: freier Platz in GiB, Attribute mit Gesamt und belegt
- `sensor.borg_server_maintenance`: `ok` oder `fehler`, Attribute je Repo
- `sensor.borg_server_<name>_last_write`: Zeitpunkt des letzten Schreibvorgangs im Repo, Größe als Attribut

Die Sensoren werden über die API gesetzt. Nach einem Neustart von Home
Assistant fehlen sie bis zur nächsten Meldung (max. 10 Minuten).
`last_write` zeigt den letzten Commit im Repo, nicht zwingend ein
erfolgreiches Archiv. Für eine Warnung „kein Backup seit 2 Tagen“ reicht das.

## Wichtig zu append-only

Mit `append_only: true` kann ein kompromittierter Client Archive zwar
scheinbar löschen, die Daten bleiben aber erhalten. **Die lokale Wartung
(`prune`/`compact`) macht solche Löschungen jedoch endgültig.** Wer einen
Angriff vermutet: App stoppen, Wartung nicht laufen lassen und das Repo nach
der Borg-Doku („append-only mode“) auf eine frühere Transaktion
zurücksetzen.

## Netzwerk

Der Port (Standard 2222) gehört nicht ins Internet. Externe Clients
verbinden sich über ein VPN (z. B. WireGuard der FritzBox) und werden per
`allowed_from` auf ihre VPN-Adresse beschränkt.

## Grenzen

- Platte muss beim Start der App angeschlossen sein. Nach dem Umstecken App neu starten.
- Sicherung der Home-Assistant-Backups selbst ist (noch) nicht Teil der App.
