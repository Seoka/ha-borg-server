# Borg Server

Macht eine am Home-Assistant-Host angeschlossene Festplatte zum
BorgBackup-Ziel. Andere Rechner (z. B. ein Server) sichern per SSH mit
`borg` dorthin. Jeder Client bekommt sein eigenes Repo und kann nur
`borg serve` ausführen: keine Shell, kein Zugriff auf andere Repos.

Bedient wird die App über **„Borg Backup“ in der Seitenleiste**. In der
App-Konfiguration stehen nur drei Dinge.

## Konfiguration

| Option | Bedeutung |
|---|---|
| `disk` | Die Backup-Platte. Home Assistant gibt der App nur dieses Gerät frei. |
| `hdd_idle_minutes` | Spindown nach x Minuten (0 = aus). Viele USB-Adapter ignorieren das. |
| `maintenance_time` | Uhrzeit der täglichen Wartung (`HH:MM`). |

Der **Schutzmodus** kann an bleiben.

## Oberfläche

### Übersicht

- Platte: eingehängt, Belegung, SMART-Zustand, Temperatur, letzte Wartung.
- Je Client: **letztes Backup** (Zeitpunkt des neuesten Archivs), Anzahl
  Archive, belegter Platz, Ergebnis der letzten Wartung, ob das Backup
  **überfällig** ist.
- Buttons „Wartung jetzt“ und „Prüfung jetzt“, auch je Client.

### Clients

**Client hinzufügen**: Name, Public-Key und Aufbewahrung wählen. Danach
zeigt die App einen fertigen Block zum Kopieren für den Client: Host-Key
für `known_hosts`, `BORG_RSH`, `BORG_REPO`, `borg init`, `borg create`.

| Einstellung | Bedeutung |
|---|---|
| Nur hinzufügen | append-only: Der Client kann nichts endgültig löschen, auch nicht bei einem Angriff. Empfohlen. |
| Aufbewahrung | **Standard** (7 Tage, 4 Wochen, 12 Monate), **Lang** (14 Tage, 8 Wochen, 24 Monate, 5 Jahre), **Client räumt selbst auf** (die App löscht nie) oder **Eigene Regeln**. |
| Prüfung | Wochentag oder täglich für `borg check`. |
| Überfällig nach | Nach so vielen Stunden ohne neues Archiv meldet die App „überfällig“ (0 = nie). |
| Erweitert | Speicherlimit, erlaubte Quelladressen, Archiv-Filter fürs Aufräumen, compact, vollständige Prüfung (`--verify-data`), Passphrase für verschlüsselte Repos. |

Jeder Client braucht einen **eigenen** Schlüssel. Schlüssel erzeugen auf dem Client:

```sh
ssh-keygen -t ed25519 -N '' -f ~/.ssh/borg_ha
cat ~/.ssh/borg_ha.pub
```

**Zugang entfernen** sperrt den Client aus. Seine Backups bleiben auf der Platte.

„Nur hinzufügen“ zusammen mit „Client räumt selbst auf“ ergibt ein
unbegrenzt wachsendes Repo, weil der Client dann nichts löschen kann. Die
Oberfläche weist darauf hin.

Ist ein Repo verschlüsselt, braucht die App die Passphrase, um Archive zu
lesen (letztes Backup) und aufzuräumen. Ohne Passphrase zeigt sie den
letzten Schreibzeitpunkt und räumt nicht auf.

### Platte

- Alle Platten mit Größe, Anschluss, Dateisystem, Belegung und obersten
  Ordnern. Inhalte werden **nur lesend** geprüft (ohne Journal-Replay).
- Die **Systemplatte** von Home Assistant wird erkannt und nie verändert.
- Andere Platten als die gewählte sind nicht zugänglich und erscheinen
  nur kurz unter „Weitere Platten“.

**Löschen und formatieren** (nur die gewählte, ganze Platte):
Dateisystem (ext4, xfs, btrfs) und Label wählen, zur Bestätigung den
Gerätenamen (z. B. `sdb`) eintippen. Die App löscht alle Partitionen und
Signaturen, nullt Anfang und Ende der Platte, legt das Dateisystem direkt
auf die ganze Platte (ohne Partitionstabelle) und hängt sie ein. Dafür
reicht der Zugriff auf das ausgewählte Gerät, auch im Schutzmodus.

Ist der Inhalt einer Partition nicht lesbar (Schutzmodus), muss das
Löschen ohne Inhaltsprüfung zusätzlich angehakt werden.

### Einstellungen

**Adresse für Clients**: Hostname oder IP, unter der Clients den Server
erreichen (z. B. die VPN-Adresse). Leer = erste erkannte Adresse des HA-Hosts.

## Home Assistant

Mit einem MQTT-Broker (z. B. Mosquitto) legt die App per Discovery Geräte an:

- **Borg Server**: freier Platz, Belegung, Platte eingehängt, SMART,
  Plattentemperatur, Plattenproblem, letzte Wartung, Buttons „Wartung
  starten“ und „Prüfung starten“.
- **Borg &lt;client&gt;** je Client: letztes Backup, Archive, Größe, Wartung,
  **Backup überfällig**, Repo-Fehler.

Beispiel-Automation: Benachrichtigen, wenn `binary_sensor.borg_seoka_overdue`
auf „Problem“ springt.

## Home-Assistant-Backups auf derselben Platte

Home Assistant kann die Platte zusätzlich selbst als Speicherort für seine
Backups nutzen: Einstellungen → System → Speicher → Speicher hinzufügen →
die Platte wählen, Verwendung „Backup“. Danach unter Einstellungen →
System → Backups als Speicherort auswählen.

Die Backup-Dateien von Home Assistant liegen dann im Hauptordner der
Platte, die Borg-Repos in `repos/`. Beide teilen sich den Platz. Die App
überspringt in diesem Fall die Dateisystemprüfung beim Start und lässt
sich nicht formatieren, solange Home Assistant die Platte eingebunden hat.

## Wichtig zu append-only

Mit „Nur hinzufügen“ kann ein kompromittierter Client Archive zwar
scheinbar löschen, die Daten bleiben aber erhalten. **Die Wartung der App
(prune/compact) macht solche Löschungen jedoch endgültig.** Wer einen
Angriff vermutet: App stoppen und das Repo nach der Borg-Doku
(„append-only mode“) auf eine frühere Transaktion zurücksetzen.

## Netzwerk

Der SSH-Port (Standard 2222) gehört nicht ins Internet. Externe Clients
verbinden sich über ein VPN (z. B. WireGuard der FritzBox) und werden über
„Erlaubte Adressen“ auf ihre VPN-Adresse beschränkt.

## Grenzen

- Die Platte muss beim Start der App angeschlossen sein. Nach dem
  Umstecken die App neu starten.
- Clients und Einstellungen liegen im Datenordner der App und sind in
  ihren Home-Assistant-Backups enthalten.
