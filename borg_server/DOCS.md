# Borg Server

Macht eine am Home-Assistant-Host angeschlossene USB-Festplatte zum
BorgBackup-Ziel. Andere Rechner (z. B. ein Server) sichern per SSH mit
`borg` dorthin. Jeder Client bekommt sein eigenes Repo und kann nur
`borg serve` ausführen, keine Shell, kein Zugriff auf andere Repos.

## Funktionsweise

1. Beim Start wird die unter **Platte** gewählte Platte oder Partition
   eingehängt (`/backup-disk`), ext4 vorher mit `e2fsck -p` geprüft.
   **Ohne Platte startet kein SSH-Dienst**, die App beendet sich.
2. Für jeden Client wird `/backup-disk/repos/<name>` angelegt und sein
   Public-Key mit erzwungenem Kommando eingetragen:
   `borg serve --restrict-to-repository … [--append-only] [--storage-quota …]`.
3. Täglich zur **Wartungszeit** läuft für jeden Client seine eigene Wartung
   (prune, compact, check), so wie beim Client eingestellt.
4. Alle 10 Minuten werden Sensoren in Home Assistant gesetzt.

## Schutzmodus

Im Schutzmodus gibt Home Assistant nur das ausgewählte Gerät frei, nicht
dessen Partitionen. Die App formatiert deshalb **direkt die ganze Platte**
(ohne Partitionstabelle); dafür reicht das ausgewählte Gerät, der
Schutzmodus kann an bleiben.

Vorhandene Partitionen kann die App im Schutzmodus nicht lesen. Ihr Inhalt
gilt dann als unbekannt und die App löscht nur mit der Bestätigung
`ERASE UNGEPRUEFT`. Wer den Inhalt vorher sehen oder eine bestehende
Partition einhängen will, schaltet den Schutzmodus für diese App aus.

## Platte

**Platte** ist eine Auswahlliste aller Blockgeräte. Der Supervisor kann
die Liste nicht auf ganze Platten beschränken, daher stehen dort auch
Partitionen (`…-part1`) und die Systemplatte.

**Was ist auf den Platten?** Bei jedem Start zeigt das Log zuerst für jede
Platte Modell, Größe, Anschluss, Partitionen, Dateisystem, Belegung und die
obersten Ordner. Jedes Dateisystem wird dafür nur kurz **lesend**
eingehängt (ohne Journal-Replay), es wird nichts verändert. Die
Systemplatte wird übersprungen. Erst danach wird formatiert (falls
eingeschaltet) und die gewählte Platte eingehängt.

Tipp vor dem ersten Formatieren: Platte wählen, **Löschen und formatieren**
aus lassen und starten. Das Log zeigt den Inhalt; enthält die Platte kein
unterstütztes Dateisystem, bricht die App danach einfach ab.

- **Ganze Platte gewählt:** Liegt das Dateisystem direkt auf der Platte,
  wird es eingehängt. Sonst die einzige Partition mit Dateisystem. Gibt es
  mehrere, bricht die App ab und du wählst die Partition direkt.
- **Partition gewählt:** genau diese wird eingehängt.

Unterstützt: **ext4**, **xfs**, **btrfs**. `mount_options` ergänzt die
festen Optionen `noatime,nodev,nosuid,noexec`, z. B. `compress=zstd` für btrfs.

## Löschen und formatieren

1. Unter **Platte** die **ganze** USB-Platte wählen (keine Partition).
2. **Dateisystem** wählen (ext4, xfs oder btrfs) und bei Bedarf **Label**.
3. **Löschen und formatieren** einschalten.
4. In **Bestätigung** genau `ERASE` eintragen.
5. Speichern und die App starten.

Die App löscht alle Partitionen und Signaturen, nullt Anfang und Ende der
Platte, legt das gewählte Dateisystem direkt auf die ganze Platte (ohne
Partitionstabelle), hängt sie ein und läuft normal weiter. Danach schaltet sie **Löschen und formatieren** in ihrer
Konfiguration selbst aus und leert die Bestätigung.

Sicherungen:

- Ohne `ERASE` in der Bestätigung passiert nichts. Ist der Inhalt nicht
  lesbar (Schutzmodus), braucht es `ERASE UNGEPRUEFT`.
- Nur ganze Platten. Ist eine Partition gewählt, bricht die App ab.
- Die **Systemplatte** von Home Assistant (Partitionen `hassos-*`) wird
  weder formatiert noch eingehängt.
- Abbruch, wenn Partitionen der Platte eingehängt sind.
- Vor dem Löschen steht der bisherige Inhalt aller Platten im Log.
- Klappt das automatische Ausschalten nicht, erkennt die App beim nächsten
  Start an der Dateisystem-UUID, dass sie die Platte schon formatiert hat,
  und löscht sie **nicht** noch einmal.

**Achtung:** So lässt sich auch eine schon genutzte Backup-Platte neu
formatieren. Alle Backups darauf sind dann weg.

## Allgemeine Optionen

| Option | Bedeutung |
|---|---|
| `disk` | Platte oder Partition (Auswahlliste) |
| `filesystem` | Dateisystem beim Formatieren: `ext4`, `xfs`, `btrfs` |
| `label` | Label beim Formatieren (max. 12 Zeichen) |
| `mount_options` | Zusätzliche Mount-Optionen, optional |
| `format_erase` | Beim nächsten Start löschen und formatieren |
| `format_confirm` | Muss `ERASE` sein |
| `hdd_idle_minutes` | Spindown nach x Minuten (0 = aus). Viele USB-Adapter ignorieren das. |
| `maintenance_time` | Uhrzeit der täglichen Wartung (`HH:MM`) |

## Clients

Jeder Eintrag unter `clients` hat eigene Zugangs- und Wartungseinstellungen.

**Zugang**

| Feld | Bedeutung |
|---|---|
| `name` | Name = Repo-Verzeichnis (`a-z`, `0-9`, `-`, `_`) |
| `public_key` | SSH-Public-Key, einzeilig, ohne eigene Optionen |
| `append_only` | `true` empfohlen: Der Client kann nichts endgültig löschen |
| `storage_quota` | Optional, z. B. `2T` |
| `allowed_from` | Optional, erlaubte Quell-IPs/Netze, z. B. `10.8.0.2` |
| `passphrase` | Nur bei verschlüsseltem Repo, wenn die App prunen oder `check_data` machen soll |

**Wartung**

| Feld | Standard | Bedeutung |
|---|---|---|
| `prune` | – (Pflicht) | `true`: alte Archive nach den `keep_*`-Regeln löschen |
| `keep_within` | – | Alles behalten, was jünger ist, z. B. `7d`, `48H`, `3m` |
| `keep_hourly` … `keep_yearly` | – | Anzahl zu behaltender Archive je Zeitraum |
| `prune_glob` | – | Nur Archive mit passendem Namen prunen, z. B. `nextcloud-*` |
| `compact` | `true` | Freigewordenen Platz zurückgeben (nach prune nötig) |
| `check` | `never` | `daily` oder Wochentag (`mon` … `sun`) für `borg check` |
| `check_data` | `false` | `true`: `--verify-data` (liest alle Daten, langsam, braucht Schlüssel) statt `--repository-only` |

Ist `prune: true`, aber keine `keep_*`-Regel gesetzt, wird **nicht**
gepruned (das würde alle Archive löschen). Die Wartung meldet dann einen Fehler.

Beispiel:

```yaml
disk: /dev/disk/by-id/usb-WD_Elements_25A3_XXXXXXXX-0:0
filesystem: ext4
label: borgbackup
format_erase: false
format_confirm: ""
hdd_idle_minutes: 30
maintenance_time: "05:00"
clients:
  - name: seoka
    public_key: ssh-ed25519 AAAA… root@server
    append_only: true
    storage_quota: 3T
    allowed_from: 10.8.0.2
    prune: true
    keep_daily: 7
    keep_weekly: 8
    keep_monthly: 24
    check: sun
  - name: laptop
    public_key: ssh-ed25519 AAAA… martin@laptop
    append_only: false
    prune: false
    check: never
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

## Sensoren

- `sensor.borg_server_disk_free`: freier Platz in GiB, Attribute mit Gesamt und belegt
- `sensor.borg_server_maintenance`: `ok` oder `fehler`, Attribute je Repo inkl. ausgeführter Schritte
- `sensor.borg_server_<name>_last_write`: letzter Schreibvorgang im Repo, Größe als Attribut

Nach einem Neustart von Home Assistant fehlen die Sensoren bis zur
nächsten Meldung (max. 10 Minuten). `last_write` zeigt den letzten Commit
im Repo, nicht zwingend ein erfolgreiches Archiv.

## Wichtig zu append-only

Mit `append_only: true` kann ein kompromittierter Client Archive zwar
scheinbar löschen, die Daten bleiben aber erhalten. **Die lokale Wartung
(`prune`/`compact`) macht solche Löschungen jedoch endgültig.** Wer einen
Angriff vermutet: App stoppen und das Repo nach der Borg-Doku
(„append-only mode“) auf eine frühere Transaktion zurücksetzen.

## Netzwerk

Der Port (Standard 2222) gehört nicht ins Internet. Externe Clients
verbinden sich über ein VPN (z. B. WireGuard der FritzBox) und werden per
`allowed_from` auf ihre VPN-Adresse beschränkt.

## Grenzen

- Die Platte muss beim Start der App angeschlossen sein. Nach dem Umstecken App neu starten.
- Wählst du `/dev/sdX` statt eines `by-id`-Eintrags, kann sich der Name nach
  einem Neustart ändern. `by-id` ist stabil.
- Sicherung der Home-Assistant-Backups selbst ist (noch) nicht Teil der App.
