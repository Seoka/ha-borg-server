# Borg Server

Macht eine am Home-Assistant-Host angeschlossene Festplatte zum
BorgBackup-Ziel. Andere Rechner (z. B. ein Server) sichern per SSH mit
`borg` dorthin, Home Assistant selbst über die Integration „Borg Server“,
Handys und Windows-Rechner über Syncthing (siehe
[Handys und Geräte mit Syncthing](#handys-und-geräte-mit-syncthing)).
Alle Backups liegen in **einem gemeinsamen Repo** (`/borg` auf der Platte,
unverschlüsselt) und werden über alle Clients hinweg dedupliziert.

Ein Wächter vor `borg serve` sorgt dafür, dass ein Client

- **nur seine eigenen Backups sieht** (fremde Archive sind für ihn unsichtbar
  und nicht lesbar),
- **nur neue Backups schreiben** kann: Löschen, prune, Umbenennen, check,
  `borg init` und Sperren brechen sind gesperrt; ein abgebrochenes Backup
  bleibt als `….checkpoint` und der nächste Lauf setzt darauf auf,
- fremde Daten nicht verfälschen kann (jedes Datenstück wird gegen seine
  SHA-256-ID geprüft, vorhandene Daten werden nie überschrieben),
- keine Shell bekommt.

Clients halten das Repo dabei **nicht gesperrt**: Sie schreiben neue Daten
zuerst in einen **Puffer** auf derselben Platte und das Repo bekommt sie,
sobald es frei ist (siehe [Puffer](#puffer)). So können mehrere Clients und
Home Assistant gleichzeitig sichern.

Jedes Archiv heißt nach einem festen Schema, Standard
`{clientname}-{now:YYYY-MM-DD-HH-mm-ss}` (Startzeit des Backups, Ortszeit),
egal welchen Namen der Client angibt.

Bedient wird die App über **„Borg Backup“ in der Seitenleiste**. In der
App-Konfiguration stehen nur drei Dinge.

## Konfiguration

| Option | Bedeutung |
|---|---|
| `disk` | Die Backup-Platte. Home Assistant gibt der App nur dieses Gerät frei. |
| `hdd_idle_minutes` | Spindown nach x Minuten (0 = aus). Viele USB-Adapter ignorieren das. |
| `maintenance_time` | Uhrzeit der täglichen Wartung (`HH:MM`). |

Einträge älterer Versionen (`clients`, `filesystem`, `label`,
`mount_options`, `format_erase`, `format_confirm`) übernimmt die App beim
Start, soweit sie heute noch etwas bedeuten (alte Clients werden zu
SSH-Clients), und entfernt sie danach aus der Konfiguration.

Der **Schutzmodus** kann an bleiben.

## Oberfläche

Die Oberfläche ist auf Deutsch. Sie ist für weitere Sprachen vorbereitet:
Gibt es eine Übersetzung, richtet sich die Sprache nach dem Browser. Datum,
Uhrzeit und Zahlen zeigt der Browser im gewohnten Format seiner Sprache.

### Übersicht

- Platte: eingehängt, Belegung, Größe des Repos, Belegung des Puffers,
  SMART-Zustand, Temperatur, letzte Wartung.
- Je Client (auch jede Home-Assistant-Instanz, markiert mit „Home
  Assistant“): Zustand, **letztes Backup**, Anzahl Archive (unvollständige und
  noch gepufferte extra), Größe des letzten Backups, **exklusiv belegt** und
  **gemeinsam genutzt** (siehe Belegung), letztes Aufräumen, ob das Backup
  **überfällig** ist.
- Zustände (Client und Home Assistant), in dieser Reihenfolge:
  **sichert** (blinkt blau: der Client bzw. Home Assistant lädt hoch),
  **gepuffert** (fertig hochgeladen, liegt im Puffer und wartet aufs Repo),
  **überträgt** (blinkt: die App schreibt den Puffer ins Repo), danach
  **ok**. Außerdem **wartet** (Puffer voll, oder eine zweite Sitzung desselben
  Clients), überfällig, Fehler.
- **Gruppen**: Am Anfang steht je Art eine Gruppe (Home Assistant,
  Rechner/Server, Handy/Gerät, Shelly, Fritzbox). Ein Klick auf den
  Gruppennamen klappt die Gruppe ein oder aus; eingeklappt zeigt sie in der
  Übersicht nur, ob alle ok sind bzw. welche Zustände es gibt.
- **Gruppe bearbeiten** (Seite „Clients“): Lange auf den Gruppennamen drücken
  (oder die Maustaste gedrückt halten) öffnet die Gruppe zum Bearbeiten: Name,
  ob sie beim Öffnen der Seite eingeklappt ist, Regeln und zuletzt die
  Sortierung (von Hand, nach Name, neuestes Backup zuerst, Probleme zuerst).
  - Eine Regel prüft die Art (ist, ist nicht), den Namen (ist, ist nicht,
    enthält, enthält nicht, beginnt mit, endet auf, Regex; Groß-
    und Kleinschreibung egal) oder den Zustand (ist bzw. ist nicht: ok, hat ein Problem, ist gerade
    aktiv).
  - Regeln werden mit „UND (alle)“ oder „ODER (eine)“ verknüpft.
    „+ Klammer“ fasst Regeln zusammen, z. B. Art ist Shelly UND (Name enthält
    „flur“ ODER Zustand hat ein Problem); bis zu 3 Ebenen, 20 Regeln je Gruppe.
- **Gruppen verwalten** (Seite „Clients“): Der Knopf blendet weitere Werkzeuge
  ein: „Gruppe hinzufügen“, „Bearbeiten“ an jeder Gruppe und:
  - ▲▼ verschieben Gruppen und, bei Sortierung „von Hand“, Clients.
  - „Gruppen“ an jedem Client steckt ihn von Hand zusätzlich in weitere
    Gruppen. Gruppen, in die er schon per Regel gehört, sind dort
    angehakt und grau.
  - Ein Client steht in **jeder** Gruppe, deren Regeln passen, und in jeder,
    in die man ihn von Hand gesteckt hat; er kann also mehrmals auftauchen.
    Passt keine, steht er unter „Ohne Gruppe“. Neue Gruppen stehen oben. So
    kann eine Gruppe nach Zustand (z. B. „Probleme“) ganz oben alles
    sammeln, was gerade nicht stimmt, ohne es aus den anderen Gruppen zu
    nehmen.
  - Alles speichert die App sofort (für alle Browser gleich).
- Übersicht und „Clients“ zeigen dieselben Gruppen in derselben Reihenfolge.
  Ein- und Ausklappen per Klick gilt auf beiden Seiten, bis die Seite neu
  geladen wird; danach gilt wieder „anfangs eingeklappt“ der Gruppe.
- Buttons „Wartung jetzt“ (prune je Client, compact, am Prüftag check) und
  „Prüfung jetzt“; je Client „Aufräumen“.

### Backups

Alle Archive aller Clients, neueste zuerst, wahlweise nach Client
gefiltert. Jedes Archiv lässt sich herunterladen:

| Format | |
|---|---|
| tar.gz | wird beim Herunterladen erzeugt |
| zip, 7z | wird vorher auf der Platte gebaut, optional mit **Passwort** (AES-256; bei 7z sind auch die Dateinamen verschlüsselt) |
| HA-Backup (.tar) | nur für Archive von Home Assistant: wieder zusammengebautes Backup zum Hochladen und Wiederherstellen in HA |
| HA-Backup mit neuem Schlüssel (.tar) | wie HA-Backup, aber mit einem frisch erzeugten Schlüssel verschlüsselt (nur für verschlüsselt angekommene Backups, siehe „Verschlüsselt übertragen“) |
| Shelly-Backup (.zip) | nur für Archive von Shellys: volles Backup zum Einspielen am Shelly (siehe „Shellys“) |
| WhatsApp, Signal bzw. Threema mit deinem Schlüssel, mit neuem Schlüssel oder unverschlüsselt (.zip) | nur für Syncthing-Geräte mit entschlüsselt abgelegten Messenger-Backups (siehe „Messenger-Backups entschlüsseln“) |
| Fritzbox-Sicherung mit neuem Kennwort (.export) | nur für entschlüsselt abgelegte Sicherungen von Fritzboxen (siehe „Fritzboxen“) |

Neuer Schlüssel und neues Kennwort erscheinen **nur einmal** unter dem
Download; die App speichert sie nicht. Gleich in den Passwortmanager.

Vorbereitete Dateien bleiben 24 Stunden bzw. bis zum Neustart der App
liegen. Für zip und 7z braucht die App vorübergehend etwa doppelt so viel
freien Platz wie das Backup groß ist.

#### Belegung und Löschen

Je Archiv steht, wie viel es **exklusiv** belegt (nur dieses Archiv nutzt
diese Daten) und wie viel es mit anderen Archiven **gemeinsam** nutzt.
Größen sind gespeicherte (komprimierte, deduplizierte) Daten.

Archive lassen sich per Haken auswählen (auch „Alle angezeigten wählen“,
zusammen mit dem Client-Filter). Für die Auswahl steht dann, wie viel Platz
das Löschen freigäbe (alles, was nur von den gewählten Archiven genutzt
wird) und wie viel davon bleibt, weil andere Archive es mitnutzen.
„Gewählte löschen“ löscht nach einer Rückfrage; mit „Platz gleich
freigeben“ läuft danach compact, sonst wird der Platz bei der nächsten
Wartung frei (ebenso, wenn gerade Sicherungen laufen). Gelöschte
Home-Assistant-Backups verschwinden auch aus der Liste in Home Assistant.

Die App liest dafür jedes Archiv einmal (nur Metadaten, mit niedriger
Priorität) und schreibt das Ergebnis fort; nach dem Update oder bei vielen
neuen Archiven steht eine Weile „noch nicht ausgewertet“. Umbenennen löst
kein neues Lesen aus.

### Clients

**Client hinzufügen**: Unter der Client-Liste die Art in der Auswahlliste
wählen (mit kurzer Erklärung darunter) und „Hinzufügen“ drücken. Die
**Art** lässt sich später nicht ändern:

- **Rechner/Server (SSH)** (Rechner, Server, NAS): Name, Public-Key und
  Aufbewahrung. Danach zeigt die App einen fertigen Block zum Kopieren für
  den Client: Host-Key für `known_hosts`, `BORG_RSH`, `BORG_REPO`,
  `borg create`. Ein `borg init` ist nicht nötig; der Pfad in `BORG_REPO`
  spielt keine Rolle.
- **Home Assistant** (eine weitere HA-Instanz, z. B. das HA eines zweiten
  Hauses): Name, Aufbewahrung, „Überfällig nach“ und erlaubte Adressen. Die
  App erzeugt ein eigenes **Token** und zeigt es **einmal** zusammen mit
  Host und Port (siehe „Weitere Home-Assistant-Instanzen“). Gespeichert wird
  nur sein Hash; „Neues Token“ erzeugt ein neues, das alte gilt dann nicht
  mehr.
- **Handy/Gerät (Syncthing)** (Android-Handy, Windows-Rechner, Mac ohne
  borg): Name, Aufbewahrung, „Überfällig nach“ und erlaubte Adressen. Danach
  zeigt die App die Geräte-ID dieses Servers als QR-Code, die Adresse und
  eine Anleitung je Gerät (siehe „Handys und Geräte mit Syncthing“).
- **Shelly (Heimnetz)** (Shelly Gen2 und neuer): Name, Adresse (feste IP, ohne
  Port; der Port steht unter „Erweitert“, Standard 80, normalerweise nicht ändern),
  Aufbewahrung, ob das volle Backup mit Neustart laufen darf, sein
  Zeitfenster (von–bis) und die Bedingung für den Neustart. Der Name
  bekommt immer `shelly-` vorne. Mehrere Shellys auf einmal findet die
  Suche unter Einstellungen → Shellys (siehe „Shellys“).

Jeder Client hat eine **technische ID** (Kleinbuchstaben, Ziffern, `-`/`_`;
eindeutig, steckt in jedem Archivnamen, im Repo-Zugang und in den
MQTT-Geräten, lässt sich deshalb später nicht ändern) und einen
**Anzeigenamen** (Freitext mit Großbuchstaben und Leerzeichen, bis 40
Zeichen, jederzeit änderbar; leer = die ID). Die Oberfläche zeigt den
Anzeigenamen. Den Client `homeassistant` (das Home Assistant, in dem
die App läuft) gibt es immer; die Oberfläche zeigt ihn als „Dieses Home
Assistant“. Er lässt sich bearbeiten, aber nicht entfernen.

Die Karte eines Clients zeigt nur, ob und seit wann ein Schlüssel
hinterlegt ist (SSH-Key bzw. Backup-Schlüssel). Fingerabdruck, Schlüssel
und Token stehen unter **Bearbeiten**.

| Einstellung | Bedeutung |
|---|---|
| Aufbewahrung | **Standard** (7 Tage, 4 Wochen, 12 Monate), **Lang** (14 Tage, 8 Wochen, 24 Monate, 5 Jahre), **Alles behalten** oder **Eigene Regeln**. Die App räumt nur Archive dieses Clients auf, auch bei Home Assistants (siehe „Löschen in Home Assistant“). |
| Überfällig nach | Nach so vielen Stunden ohne neues Archiv meldet die App „überfällig“ (0 = nie). Beim Client `homeassistant` steht es anfangs auf 0. |
| Erlaubt von | **Überall**, **Feste Adresse** (eine IP), **Adressbereich** (IPs oder Netze, durch Komma getrennt; bei SSH auch Muster wie in `authorized_keys` `from=`) oder, nur bei Home Assistant, **Erkannt (erster Kontakt)**: Die App merkt sich die Adresse, von der sich das HA zum ersten Mal meldet, und lässt danach nur sie zu. „Neu erkennen“ im Bearbeiten vergisst sie wieder. Bei Syncthing-Geräten gilt es für die Verbindung des Geräts. |

Wiederherstellen auf dem Client: `borg list` und `borg extract ::<archiv>`
(nur eigene Archive), oder über „Backups“ herunterladen.

In ein Borg-Repo schreibt immer nur einer gleichzeitig. Ein Client wartet
deshalb bis zu 12 Stunden, wenn gerade ein anderer sichert.

Jeder Client braucht einen **eigenen** Schlüssel. Schlüssel erzeugen auf dem Client:

```sh
ssh-keygen -t ed25519 -N '' -f ~/.ssh/borg_ha
cat ~/.ssh/borg_ha.pub
```

**Schlüssel ersetzen** (SSH-Clients, z. B. neues Handy oder neuer
Rechner): Auf dem neuen Gerät einen Schlüssel erzeugen (siehe oben), unter
**Bearbeiten** den neuen Public-Key einfügen und speichern. Name, Archive, Aufbewahrung und
Einstellungen bleiben; der alte Schlüssel gilt sofort nicht mehr (eine
gerade laufende Sitzung läuft noch zu Ende). Danach zeigt die App wieder den
Einrichtungsblock, und das neue Gerät kommt mit `borg list` und
`borg extract` an alle bisherigen Archive dieses Clients. Das Log nennt
alten und neuen Fingerabdruck.

**Backup-Schlüssel** (Home-Assistant-Clients): Mit dem Verschlüsselungsschlüssel
dieses Home Assistant darf dort die Verschlüsselung für Borg Server an
bleiben; die App entschlüsselt zum Deduplizieren und verschlüsselt beim
Wiederherstellen wieder (siehe „Verschlüsselt übertragen“). Die Karte zeigt
nur, ob und seit wann ein Schlüssel hinterlegt ist, nie den Schlüssel selbst.

**Zugang entfernen** sperrt den Client aus. Seine Backups bleiben im Repo
(und werden nicht mehr aufgeräumt), bei Home Assistant auch seine
Backup-Schlüssel, damit die Backups wiederherstellbar bleiben. Bei einem
Syncthing-Gerät löscht die App seinen Eingang (die Archive bleiben).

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

**Shellys**: Adressbereich für die Suche (z. B. `192.168.178.70-89` oder
`192.168.178.0/24`). Leer = das ganze Heimnetz des HA-Hosts (höchstens die
256 Adressen um seine eigene). „Shellys suchen“ fragt jede Adresse und zeigt
die gefundenen; übernommen wird nur, was du anklickst. Zeitfenster und
Neustart-Bedingung stellst du je Shelly unter „Bearbeiten“ ein.

**Archivnamen**: Schema aus Text und Variablen. Das ⓘ rechts am Titel
erklärt das Schema und zeigt alle Variablen und Datumsformate mit ihrem
aktuellen Wert; unter dem Feld steht eine Vorschau.

| Variable | Bedeutung |
|---|---|
| `{clientname}` | Name des Clients (Pflicht, genau einmal, mit Trennzeichen zur nächsten Variable) |
| `{now:FORMAT}` | Startzeit des Backups, Ortszeit (bei rückdatierten Backups das Originaldatum) |
| `{utcnow:FORMAT}` | Startzeit in UTC |
| `{end:FORMAT}` | Endzeit, Ortszeit |
| `{counter}`, `{counter:4}` | laufende Nummer der Backups dieses Clients, optional mit Nullen auf N Stellen |

Mindestens ein Zeitpunkt ist Pflicht. Datumsformat: `YYYY` `YY` Jahr,
`Q` Quartal, `MM` `M` Monat, `MMMM` `MMM` Monatsname, `GGGG` `WW` `W`
Jahr und Kalenderwoche (ISO), `DD` `D` Tag, `DDDD` `DDD` Tag im Jahr,
`dddd` `ddd` Wochentag, `E` Wochentag 1–7, `HH` `H` Stunde, `mm` `m`
Minute, `ss` `s` Sekunde, `S` bis `SSSSSS` Bruchteile (`SSS` =
Millisekunden), `X` Unix-Zeit. Text in `[…]` bleibt wörtlich. Beispiele:
`{clientname}-{now:YYYY-[Q]Q}`, `{clientname}-{now:GGGG-[KW]WW}`,
`{clientname}-{counter:5}-{now:YYYYMMDD-HHmmss.SSS}`.

Ist ein Name schon vergeben (z. B. zwei Backups im selben Monat bei
`{now:YYYY-MM}`), hängt der Server `+2`, `+3`, … an. Ändern benennt alle
vorhandenen Archive um (laufende Nummern neu in zeitlicher Reihenfolge).

**Prüfung des Repos**: Wochentag (oder täglich/nie) für `borg check` in
der Wartung, optional vollständig (`--verify-data`, liest alles).

Längere Erklärungen öffnet das ⓘ rechts am Titel des jeweiligen
Abschnitts.

**Puffer**: Unter der Größe steht eine **Empfehlung mit Grund**: der
stärkste Tag der letzten 30 Tage (so viel kam an einem Tag aus Clients und
Home Assistants in den Puffer) plus 25 % Reserve, mindestens 2 GiB.
„Übernehmen“ setzt sie ins Feld. Ohne gemessene Tage (frisch eingerichtet)
erscheint keine Empfehlung.

Einen eigenen Schalter für Home Assistants auf anderen Geräten gibt es seit
0.5.9 nicht mehr: Der Speicherort ist aus dem LAN erreichbar, sobald es
einen solchen HA-Client gibt, und welche Adressen gelten, steht an jedem
Client unter „Erlaubt von“. Ein früher eingetragener Adressfilter wird
beim Update an die HA-Clients ohne eigenen übertragen.

**MQTT-Broker**: eine Tabelle mit einer Zeile je Broker (an/aus, Name,
Adresse, Verbindung, Daten kurz); **Bearbeiten** klappt die volle
Einstellung der Zeile auf. „Home Assistant (dieser Host)“ ist der Broker des Home
Assistant, in dem die App läuft (vom Supervisor, z. B. Mosquitto); er steht
immer in der Liste. Mit „+ Broker“ kommen weitere dazu (Name, Adresse, Port,
Benutzer, Passwort, TLS, bis zu 10). Je Broker wählt man, welche Daten
dorthin gehen:

| Daten | Entitäten |
| --- | --- |
| Platte & Speicher | freier Platz, Belegung, Puffer belegt, Platte eingehängt, Plattenproblem |
| SMART & Temperatur | SMART, Plattentemperatur |
| Wartung | letzte Wartung, Buttons „Wartung starten“ und „Prüfung starten“ |
| Clients | je Client ein Gerät „Borg &lt;client&gt;“; alle Clients (auch künftige) oder nur gewählte |

Abgewählte Daten, abgeschaltete und entfernte Broker räumt die App beim
Speichern auf dem jeweiligen Broker weg, die Entitäten verschwinden dann aus
dem Home Assistant dort. Neben jedem Broker steht, ob er verbunden ist. Die
Geräte und Entitäten behalten ihre IDs, ein Umzug der App ändert in Home
Assistant also nichts. Passwörter werden nicht wieder angezeigt; leer lassen
heißt unverändert.

Bis 0.5.8 gab es genau einen Broker. Beim Update wird er übernommen: War ein
eigener Broker eingetragen, steht er mit allen Daten in der Liste und der
Broker des Home Assistant ist aus (wie bisher); sonst ist der Broker des
Home Assistant mit allen Daten an.

## Home Assistant

Mit einem oder mehreren MQTT-Brokern (z. B. Mosquitto) legt die App per
Discovery Geräte an (je Broker nur die gewählten Daten, siehe
Einstellungen):

- **Borg Server**: freier Platz, Belegung, **Puffer belegt**, Platte eingehängt, SMART,
  Plattentemperatur, Plattenproblem, letzte Wartung, Buttons „Wartung
  starten“ und „Prüfung starten“.
- **Borg &lt;client&gt;** je Client: letztes Backup, Archive, Größe, **exklusiv
  belegt**, **gemeinsam genutzt**, Wartung,
  **Backup überfällig**, Repo-Fehler.

Beispiel-Automation: Benachrichtigen, wenn `binary_sensor.borg_seoka_overdue`
auf „Problem“ springt.

## Home-Assistant-Backups in Borg

Die App ist auch **Backup-Speicherort für Home Assistant**. Dafür braucht
Home Assistant die Integration **Borg Server** aus diesem Repository:

1. HACS → ⋮ → Benutzerdefinierte Repositories →
   `https://github.com/Seoka/ha-borg-server`, Typ **Integration**, dann
   „Borg Server“ herunterladen und Home Assistant neu starten.
2. Die laufende App meldet sich bei Home Assistant: Einstellungen →
   Geräte & Dienste → „Entdeckt: Borg Server“ → Hinzufügen. Zugangsdaten
   muss man nicht eintippen.
3. Einstellungen → System → Backups → Backup-Einstellungen: Speicherort
   **Borg Server** anhaken.
4. Verschlüsselung (empfohlen): für **Borg Server** an lassen und in der App
   unter Clients → Dieses Home Assistant → Bearbeiten → Backup-Schlüssel → **Hinterlegen** den
   Verschlüsselungsschlüssel dieses Home Assistant eintragen (siehe
   „Verschlüsselt übertragen“). Ohne Schlüssel die Verschlüsselung für Borg
   Server ausschalten, sonst kann Borg nicht deduplizieren.

So läuft ein Backup:

- HA lädt das Backup hoch; die App legt es sofort in den **Puffer**, damit
  HA nicht warten muss. Bis es im Repo ist, zeigt die Übersicht „gepuffert“.
- Sobald das Repo frei ist, **entpackt** die App das Backup (äußeres tar und
  alle inneren `.tar.gz`) und speichert den Dateibaum als Archiv
  `homeassistant-…` im gemeinsamen Repo. Erst entpackt kann Borg
  deduplizieren; die Datenbank ändert sich zwar laufend, alles andere
  kostet bei jedem weiteren Backup kaum Platz.
- Zum Herunterladen oder Wiederherstellen baut die App das Backup wieder
  zusammen (gleiche Einträge, gleiche Dateien, innere Archive neu gepackt).
- Verschlüsselte HA-Backups entschlüsselt die App mit dem hinterlegten
  Schlüssel (siehe unten). Ohne passenden Schlüssel werden sie unverändert
  gespeichert und kaum dedupliziert; die Client-Karte zählt solche Backups.

### Verschlüsselt übertragen

Home Assistant kann Backups für jeden Speicherort verschlüsseln (SecureTar,
mit dem Verschlüsselungsschlüssel aus dem Notfall-Kit). Für Borg Server lohnt
sich das: Die Verbindung zur App ist HTTP ohne TLS, mit Verschlüsselung geht
der Inhalt der Backups trotzdem nur verschlüsselt durchs Netz.

- **Schlüssel hinterlegen**: Clients → Home Assistant → **Bearbeiten** →
  Backup-Schlüssel → **Hinterlegen**. Den Schlüssel findet man in Home
  Assistant unter Einstellungen → System → Backups → Backup-Einstellungen →
  Verschlüsselungsschlüssel (auch im Notfall-Kit).
- **Beim Übernehmen** ins Repo entschlüsselt die App die inneren Archive mit
  diesem Schlüssel und speichert sie entpackt, Borg dedupliziert wie bei
  unverschlüsselten Backups. Im Repo liegen die Daten danach so lesbar wie
  alle anderen (das Repo ist unverschlüsselt, siehe „Grenzen“).
- **Beim Herunterladen und Wiederherstellen** verschlüsselt die App das
  Backup wieder mit demselben Schlüssel und derselben SecureTar-Version.
  Home Assistant bekommt also ein gültiges verschlüsseltes Backup und fragt
  beim Wiederherstellen wie gewohnt nach dem Schlüssel.
- **Mit neuem Schlüssel herunterladen**: Format „HA-Backup mit neuem
  Schlüssel“. Die App verschlüsselt das Backup dann mit einem frisch
  erzeugten Schlüssel im Format von Home Assistant (sieben Vierergruppen) und
  zeigt ihn einmal an. Praktisch, wenn der alte Schlüssel nicht mehr
  weitergegeben werden soll. Geht nur für Backups, die verschlüsselt ankamen
  und entschlüsselt abgelegt sind.
- **Schlüssel gewechselt**: Den neuen einfach hinterlegen. Der alte bleibt
  gespeichert, damit ältere Backups weiter zurückgebaut werden können (die
  Karte zeigt „dazu N ältere“). „Backup-Schlüssel entfernen“ löscht alle
  Schlüssel des Clients; verschlüsselt angekommene Backups lassen sich dann
  erst wieder herunterladen, wenn der passende Schlüssel erneut hinterlegt
  ist.
- **Kein oder falscher Schlüssel**: Das Backup wird trotzdem angenommen,
  aber unverändert gespeichert (keine Deduplizierung). Das Log nennt es, und
  die Client-Karte zählt solche Backups.

Die Schlüssel stehen nur im Tresor `keys.kdbx` (siehe „Tresor“), nie im Log,
in der Oberfläche oder in der API.

### Löschen in Home Assistant

Wie viele Backups bleiben, regelt die **App** über die Aufbewahrung am
HA-Client (beim eigenen Home Assistant anfangs „Alles behalten“). Home
Assistant darf nichts löschen: Löscht man dort ein Backup (von Hand oder
über die automatische Aufbewahrung von HA), **blendet** die App es für
dieses HA nur aus. Das Archiv bleibt im Repo, bis die Aufbewahrung der App
es entfernt, und lässt sich unter „Backups“ weiter herunterladen. Lädt HA
dasselbe Backup erneut hoch, ist es wieder sichtbar.

Die Schnittstelle (Port 8775) ist im internen Netz von Home Assistant (aus dem LAN nur für weitere HA-Clients, siehe unten)
erreichbar und verlangt ein Token, das die App selbst erzeugt und über die
Supervisor-Erkennung übergibt; von Hand muss man dafür nichts eintragen.
Falls die Erkennung doch einmal versagt: Clients → `homeassistant` →
„Bearbeiten“ zeigt unter „Verbindung“ Adresse und Port, das Token erst nach
„Anzeigen“ (oder „Kopieren“), und öffnet die Integration „Borg Server“.

### Weitere Home-Assistant-Instanzen

Jedes weitere Home Assistant ist ein **eigener Client** mit eigenem Token.
Es sichert unter seinem eigenen Namen (`<name>-…` nach dem Namensschema),
sieht und löscht in Home Assistant **nur seine eigenen** Backups, hat eine
eigene Überfällig-Grenze und ein eigenes MQTT-Gerät „Borg &lt;name&gt;“.

1. Clients → Client hinzufügen → **Home Assistant**. Ist noch kein Port für
   das LAN festgelegt, fragt die App zuerst danach (Standard 8775; frei
   wählbar von 1024 bis 65535, nicht der SSH-Port) und startet danach neu.
   Ohne Port lässt sich kein solcher Client anlegen; fehlt der Port später
   (z. B. in der App-Konfiguration gelöscht), zeigt die Client-Karte eine
   rote Meldung.
2. ID, Anzeigename, Aufbewahrung und „Erlaubt von“ wählen, speichern. Die
   App zeigt Host, Port und das Token (nur jetzt).
3. Im anderen Home Assistant die Integration **Borg Server** installieren
   (HACS wie oben) und von Hand mit Host, Port und Token einrichten.
4. Dort unter Einstellungen → System → Backups den Speicherort **Borg
   Server** wählen. Verschlüsselung an lassen und den Schlüssel dieses Home
   Assistant in der App an seiner Client-Karte hinterlegen (siehe
   „Verschlüsselt übertragen“); jedes HA hat seinen eigenen Schlüssel.

Der Zugang läuft über HTTP ohne TLS (Backup-Inhalte nur verschlüsselt, wenn
die Verschlüsselung an ist): nur im eigenen Netz oder über VPN. Bis 0.5.7 landeten alle Home Assistants gemeinsam im Client
`homeassistant`; diese Backups bleiben dort.

## Handys und Geräte mit Syncthing

Auf Android-Handys und Windows-Rechnern läuft borg nicht bequem. Solche
Geräte schicken ihre Ordner deshalb mit **Syncthing** in einen **Eingang**
auf der Backup-Platte (`eingang/<client>/<ordner>`), und die App sichert den
Eingang als Archiv ins gemeinsame Repo, dedupliziert mit allem anderen.

So läuft es:

- Syncthing läuft in der App nur, solange die Platte eingehängt ist und es
  mindestens einen Syncthing-Client gibt. Es meldet sich **nicht im
  Internet** an (keine Erkennung, keine Relays, kein NAT): Geräte verbinden
  sich direkt über den Port im LAN oder über ein VPN.
- Jeder Syncthing-Client ist **genau ein Gerät**. Fremde Geräte, die sich
  melden, zeigt die App nur an; verbinden dürfen sie sich erst, wenn sie
  einem Client zugeordnet sind.
- Ordner, die ein gekoppeltes Gerät teilt, nimmt die App selbst an, als
  **Nur empfangen**. Was auf dem Gerät gelöscht wird, verschwindet auch im
  Eingang; in den Archiven bleibt es nach der Aufbewahrung.
- **Archiv**: sobald nach einer Änderung alle Ordner abgeglichen sind und 5
  Minuten Ruhe ist, höchstens einmal pro Stunde. Ohne Änderung einmal am
  Tag, wenn das Gerät da war. „Überfällig“ heißt also: das Gerät war zu
  lange nicht verbunden.
- Der Eingang ist eine **zusätzliche Kopie** der Dateien auf der Platte
  (die Archive selbst sind dedupliziert). Ein Handy mit 50 GB Fotos braucht
  also gut 50 GB für den Eingang plus das, was die Archive neu belegen.

Einrichten:

1. Clients → Client hinzufügen → **Handy/Gerät (Syncthing)**. Ist noch kein
   Port festgelegt, fragt die App zuerst danach (üblich 22000) und startet
   neu.
2. Name, Anzeigename, Aufbewahrung und „Erlaubt von“ wählen, speichern. Die
   App zeigt die Geräte-ID dieses Servers als QR-Code, die Adresse
   (`tcp://<host>:<port>`) und die Schritte je Gerät.
3. Auf dem Gerät Syncthing installieren: **Android** „Syncthing-Fork“ (F-Droid
   oder GitHub), **Windows** z. B. „SyncTrayzor“, **macOS** „Syncthing for
   macOS“, **Linux** das Paket `syncthing`. Dort den Server als Gerät
   hinzufügen (QR-Code scannen oder ID eintragen) und bei der Adresse statt
   `dynamic` die Adresse aus der App eintragen.
4. In der App unter **Einrichtung** das gemeldete Gerät **übernehmen** (Name
   und ID mit dem Gerät vergleichen). Alternativ die Geräte-ID unter
   **Bearbeiten** von Hand eintragen.
5. Auf dem Gerät die Ordner (z. B. `DCIM/Camera`, Dokumente) mit dem Server
   teilen, Ordnertyp **Nur senden**. Die Übersicht zeigt je Ordner Dateien,
   Größe und was noch fehlt.

Wiederherstellen: unter „Backups“ ein Archiv des Geräts herunterladen
(zip, 7z oder tar.gz) und die Dateien zurück aufs Gerät kopieren.

### Messenger-Backups entschlüsseln

WhatsApp, Signal und Threema verschlüsseln ihre Backups auf dem Handy. Ist unter
Clients → Bearbeiten → **Messenger-Backups** der Schlüssel hinterlegt,
entschlüsselt die App sie, bevor sie ins Archiv kommen. Die Schlüssel liegen
im Tresor und werden nicht wieder angezeigt; bewahre sie zusätzlich selbst auf.

- **Vor dem Speichern entschlüsseln** lässt sich je Messenger ausschalten.
  Ohne Schlüssel oder mit ausgeschaltetem Haken kommen die Backups so ins
  Archiv, wie das Handy sie schickt, und lassen sich so als zip oder tar.gz
  herunterladen.
- Der Eingang bleibt unverändert, ältere Archive auch. Passt kein
  hinterlegter Schlüssel oder ist eine Datei beschädigt, kommt sie
  verschlüsselt ins Archiv und die Übersicht meldet es.
- Nach einem Schlüsselwechsel bleibt der alte Schlüssel für ältere Backups
  gespeichert.
- **Das Repo ist nicht verschlüsselt:** Wer an die Platte kommt, kann
  entschlüsselte Chats lesen.

| | WhatsApp | Signal (ab 8.30) | Threema |
|---|---|---|---|
| Schlüssel | Einstellungen → Chats → Chat-Backup → Ende-zu-Ende-verschlüsseltes Backup mit **64-stelligem Schlüssel** (nicht Passwort oder Passkey) | Wiederherstellungsschlüssel, Einstellungen → Backups | Passwort, das du beim **Daten-Backup** vergibst |
| Ordner für Syncthing | `Android/media/com.whatsapp/WhatsApp` | der Ordner, in dem `SignalBackups` liegt | der Ordner mit `threema-backup_….zip` |
| Im Archiv | `msgstore.db` (SQLite) statt `msgstore.db.crypt15`, dazu `….crypt15-kopf.json` | `main.gz` statt `main`, dazu `main.signal-kopf.json`. Die Medien bleiben, wie sie sind; ihre Schlüssel stehen in `main.gz` | `threema-backup_….lesbar.zip` statt `.zip`, dazu `….threema-kopf.json` |

Beim Herunterladen als zip gibt es je Messenger drei Fassungen:

| Format | WhatsApp | Signal | Threema |
|---|---|---|---|
| mit deinem Schlüssel | neu verschlüsselt mit dem zuletzt hinterlegten Schlüssel | genau die ursprünglichen Dateien (bitgleich), mit dem Schlüssel, der damals galt | ebenso bitgleich, mit dem Passwort von damals |
| mit neuem Schlüssel | die App zeigt den Schlüssel einmal an | ebenso | die App zeigt das Passwort einmal an |
| unverschlüsselt | die Datenbank zum Lesen am PC | der neueste Stand als HTML-Seiten je Chat mit Medien | der Inhalt der Backups als Ordner (CSV-Dateien und Medien) |

Bei „mit deinem Schlüssel“ lässt sich auch ein anderer Schlüssel eingeben. Ob
die Messenger ein Backup mit einem **anderen Schlüssel als dem
ursprünglichen** wiederherstellen, ist nicht erprobt. WhatsApp-Downloads
enthalten das ganze Archiv, Signal- und Threema-Downloads nur deren Backups.
Den Download auspacken und die Dateien darin aufs Handy kopieren.

Die Threema-ID mit ihrem geheimen Schlüssel (Datei `identity`) bleibt auch im
entschlüsselten Backup mit deinem Passwort verschlüsselt, denn wer sie lesen
kann, kann sich als du ausgeben. Für ein Threema-Backup mit anderem Passwort
muss deshalb das ursprüngliche noch hinterlegt sein.

Neues Handy: unter **Bearbeiten** „Gerät lösen“ und das neue Gerät
übernehmen. Name, Archive und Aufbewahrung bleiben.

## Shellys

Die App sichert Shellys (Gen2, Gen3, Gen4) im Heimnetz selbst: Sie fragt sie
über HTTP ab (`http://<ip>/rpc`), auf dem Shelly ist nichts einzurichten. Jeder
Shelly ist ein eigener Client `shelly-<name>` mit eigenen Archiven,
Aufbewahrung und „Überfällig“ wie alle anderen. Die Shellys brauchen eine feste
IP (in der FRITZ!Box zuweisen) und dürfen kein Passwort haben.

Es gibt zwei Stufen, die Shellys kommen immer **einer nach dem anderen** dran:

1. **Jeden Tag, ohne Neustart**: Geräteinfo, Einstellungen, Skripte (mit
   Code), Zeitpläne, Webhooks und gespeicherte Werte (KVS) als Dateien unter
   `json/`. Läuft ab dem Beginn seines Zeitfensters, bei einem neuen Shelly
   sofort.
2. **Im Zeitfenster, volles Backup mit Neustart** (`backup.zip`, das der
   Shelly selbst baut). Nur
   - im Zeitfenster des Shellys (Standard 03:30–06:30, je Shelly unter
     „Bearbeiten“ einstellbar, auch über Mitternacht), **nie außerhalb**, auch
     nicht nach einem ausgefallenen Tag;
   - bei Shellys, die das können (nicht z. B. Plus RGBW PM, Plus Uni und
     schlafende Batteriegeräte; die bekommen nur Stufe 1);
   - wenn sich die Einstellungen seit dem letzten vollen Backup geändert haben
     (Revisionsnummer `cfg_rev` des Shellys);
   - wenn die **Bedingung des Shellys** passt (je Shelly unter „Bearbeiten“,
     „Neustart nur, wenn …“): entweder „alles aus ist“ (kein Ausgang
     eingeschaltet, kein Rollladen in Fahrt; Standard) oder „höchstens … Watt
     fließen“ (Standard 5, leer = egal; Ausgänge dürfen dann an sein). Sonst
     versucht es die App alle 30 Minuten im Fenster wieder oder am nächsten Tag;
   - höchstens zwei Versuche je Fenster und Shelly;
   - wenn der Neustart beim Client erlaubt ist (Haken unter „Bearbeiten“).

   Ablauf: verschlüsseltes Backup anfordern (AES, den Schlüssel bekommt nur die
   App), Shelly neu starten, warten bis er wieder da ist (bis 5 Minuten),
   `backup.zip` holen und entpacken, dann den Shelly **noch einmal neu
   starten**: Erst damit bietet er die ZIP nicht mehr unter
   `http://<ip>/backup.zip` an. Ist er dafür gerade nicht frei (Bedingung),
   holt die App diesen Neustart im Fenster nach; bis dahin ist die ZIP auf dem
   Shelly ohne den Schlüssel nutzlos. Bietet ein Shelly noch ein altes Backup
   an (etwa von einem eigenen Versuch), entfernt die App es im Fenster auf
   dieselbe Weise.

Jedes Archiv enthält die Dateien aus Stufe 1 und das zuletzt geholte volle
Backup **entpackt** unter `backup/` (so dedupliziert borg besser), dazu
`backup-info.json` mit Datum und `cfg_rev` des vollen Backups und der
Reihenfolge der Dateien in der ZIP. Jeder Stand ist damit vollständig.

Wo die App steht, liegt auf der Platte (`.borgsrv/shelly.json`). Startet Home
Assistant mitten in einem vollen Backup neu, macht die App danach dort weiter:
Hat der Shelly das Backup schon gebaut, holt die App es nur noch ab.

**Home Assistant Bescheid geben**: Vor dem ersten Neustart eines Shellys löst
die App in Home Assistant das Ereignis `borg_server_shelly_neustart` mit
`phase: beginnt` aus, und wenn der Shelly wieder läuft (auch nach einem
Fehler) eines mit `phase: fertig`. Beide Neustarts einer Vollsicherung liegen
dazwischen. Weitere Daten: `shelly` (Name ohne `shelly-`), `client`,
`adresse`, `grund` und bei `fertig` noch `erfolgreich`. Damit bringt eine
Automation alles wieder in den Zustand von vorher, etwa wenn beim Neustart
eines Schalters smarte Lampen angehen:

```yaml
alias: Wohnzimmer nach Shelly-Neustart wie vorher
mode: queued
triggers:
  - trigger: event
    event_type: borg_server_shelly_neustart
    event_data: {shelly: wohnzimmer, phase: beginnt}
    id: beginnt
  - trigger: event
    event_type: borg_server_shelly_neustart
    event_data: {shelly: wohnzimmer, phase: fertig}
    id: fertig
actions:
  - choose:
      - conditions: [{condition: trigger, id: beginnt}]
        sequence:
          - action: scene.create
            data:
              scene_id: vor_shelly_neustart
              snapshot_entities: [light.wohnzimmer_decke, light.wohnzimmer_stehlampe]
      - conditions: [{condition: trigger, id: fertig}]
        sequence:
          - delay: {seconds: 15}
          - action: scene.turn_on
            target: {entity_id: scene.vor_shelly_neustart}
```

Ohne Neustart (Stufe 1, „Jetzt sichern“) gibt es kein Ereignis.

Ist ein Shelly nicht erreichbar, überspringt die App ihn, zeigt den Client als
**Fehler** (auch per MQTT) und versucht es alle 30 Minuten wieder. Die anderen
Shellys laufen normal weiter. „Jetzt sichern“ in der Übersicht holt Stufe 1
sofort (ohne Neustart).

**Geheimnisse**: Das volle Backup enthält WLAN-Passwörter, Cloud-Zugang und
Matter-Schlüssel des Shellys, Skripte und KVS können ebenfalls Zugangsdaten
enthalten. Das Repo ist nicht verschlüsselt: Wer die Platte hat, kann das
lesen. Auch heruntergeladene Archive entsprechend aufbewahren.

**Wiederherstellen**: unter „Backups“ beim Archiv des Shellys „Herunterladen“
und das Format **Shelly-Backup (.zip)** wählen. Die App baut aus `backup/`
wieder die ZIP, unverschlüsselt (im Manifest `encrypt: false`). Sie lässt sich
mit den Shelly-Aufrufen `Sys.UploadBackup` und `Sys.RestoreBackup`
zurückspielen; der Shelly löscht dabei vorher seine Einstellungen und startet
neu. Einen Knopf dafür hat die App noch nicht. Die
Dateien unter `json/` zeigen die Einstellungen auch zum Nachsehen oder für
einen Shelly ohne volles Backup.

## Fritzboxen

Eine FRITZ!Box kann ihre Einstellungen selbst per Mail verschicken: Der
Push-Service **„Einstellungen sichern“** schickt die Sicherungsdatei vor
jedem FRITZ!OS-Update und vor dem Zurücksetzen auf Werkseinstellungen. Die
App hat dafür einen kleinen **Briefkasten** (Mail-Empfang, SMTP) und legt
jede Sicherung als Archiv im gemeinsamen Repo ab. Jede Fritzbox ist ein
eigener Client `fritzbox-<name>`.

So läuft es:

- Die App nimmt Mails nur aus **privaten Netzen** an (Heimnetz, VPN) und nur
  von den Adressen, die beim Client unter „Erlaubt von“ stehen. Am besten
  dort die feste Adresse der Fritzbox eintragen (z. B. `192.168.178.1`).
- Die Fritzbox meldet sich mit **Benutzername** (Name des Clients) und
  **Kennwort** an. Das Kennwort erzeugt die App beim Anlegen und zeigt es
  **nur einmal**; gespeichert ist nur sein Hash. Vergessen? Unter Clients
  „Neues Kennwort“, dann in der Fritzbox eintragen.
- Die Verbindung ist nicht verschlüsselt (SSL aus). Die Sicherungsdatei
  selbst ist mit dem Kennwort verschlüsselt, das man in der Fritzbox beim
  Push-Service vergibt. **Dieses Kennwort gehört in den Passwortmanager**:
  ohne es lässt sich die Sicherung nicht wieder einspielen.
- Eine Mail mit Anhang schreibt die App zuerst auf die Platte und bestätigt
  sie erst dann; danach wird daraus ein Archiv mit der Sicherungsdatei, dem
  Mailtext (`mail.txt`) und `mail.json` (Betreff, Datum, Anhänge). Mails ohne
  Anhang (z. B. die Testmail) erscheinen nur als „letzte Mail“.
- Ist die Platte gerade nicht bereit, lehnt die App die Mail vorläufig ab
  (die Fritzbox kann es später erneut versuchen). Klappt das Archivieren
  nicht, versucht es die App alle 10 Minuten erneut und zeigt den Fehler.
- „Überfällig“ ist für Fritzboxen standardmäßig aus und die Aufbewahrung
  „Alles behalten“, weil Sicherungen nur selten kommen (bei jedem Update).

Einrichten:

1. Clients → Client hinzufügen → **Fritzbox (Push-Service)**. Ist noch kein
   Port festgelegt, fragt die App zuerst danach (z. B. 2525) und startet neu.
2. Name (z. B. `7520`, wird zu `fritzbox-7520`), Anzeigename und „Erlaubt
   von“ wählen, speichern. Die App zeigt die Werte für die Fritzbox und das
   Kennwort.
3. In der Fritzbox unter **System → Push Service → Absender**: E-Mail-Adresse
   (frei wählbar, die App zeigt einen Vorschlag), Benutzername, Kennwort und
   als SMTP-Server `<Adresse von Home Assistant>:<Port>` eintragen, SSL aus.
   Beim Übernehmen schickt die Box eine Testmail; sie erscheint in der
   Übersicht beim Client.
4. Unter **System → Push Service** den Dienst **„Einstellungen sichern“**
   einschalten, als Empfänger dieselbe Adresse eintragen und ein Kennwort für
   die Sicherungsdatei vergeben.

Wiederherstellen: unter „Backups“ das Archiv herunterladen (zip), die Datei
`….export` entpacken und in der Fritzbox unter **System → Sicherung →
Wiederherstellen** mit dem Kennwort der Sicherungsdatei einspielen.

### Entschlüsselt ablegen (optional)

In der Sicherungsdatei sind Kennwörter und Schlüssel einzeln verschlüsselt.
Wer sie im Archiv lesen oder mit einem neuen Kennwort weitergeben will,
trägt beim Client das **Kennwort der Sicherungsdatei** ein (das aus dem
Push-Service; es liegt im Tresor) und schaltet **„Entschlüsselt ablegen“**
ein. Standard ist aus.

- Beim Ankommen entschlüsselt die App die Werte und prüft vorher, dass das
  Wiederverschlüsseln mit demselben Kennwort und denselben Zufallswerten
  **bitgleich** die angekommene Datei ergibt. Nur dann legt sie ab:
  `….export` lesbar (Prüfsumme angepasst), dazu `….export.vorlage` und
  `….export.werte.json`, aus denen sie die Datei wieder baut.
- Passt das Kennwort nicht oder ist die Datei nicht bitgleich herstellbar,
  bleibt sie unverändert verschlüsselt im Archiv; die Übersicht nennt den
  Grund beim Client.
- Download „Fritzbox-Sicherung mit neuem Kennwort (.export)“: die App
  verschlüsselt die Werte mit einem frisch erzeugten Kennwort, berechnet die
  Prüfsumme neu und zeigt das Kennwort einmal an. Diese Datei in der
  Fritzbox mit dem neuen Kennwort einspielen.
- Das Repo ist nicht verschlüsselt: Mit „Entschlüsselt ablegen“ kann jeder,
  der an die Platte kommt, WLAN- und Zugangskennwörter der Fritzbox lesen.
- Das Format der Sicherungsdatei ist nicht offiziell beschrieben; die App
  folgt dem, was das Projekt fritzdecode herausgefunden hat. Das Einspielen
  einer neu verschlüsselten Datei vorher einmal ausprobieren.

Eine Fritzbox, die keine FRITZ!OS-Updates mehr bekommt, schickt von selbst
keine Sicherung mehr; sie einmal von Hand sichern (System → Sicherung) und
die Datei z. B. über einen Syncthing-Ordner hierher bringen.

## Puffer

Auf der Platte reserviert die App einmalig eine Datei fester Größe am Stück
(`.borgsrv/puffer.bin`). Sie wird nie größer und nie freigegeben, so
entstehen zwischen den Daten des Repos keine Lücken.

- **Größe**: Einstellungen → Puffer, Standard **20 GiB**, aber höchstens
  **20 % des freien Platzes** der Platte (der Puffer selbst zählt als frei).
  Eine neue Größe gilt, sobald der Puffer leer ist und kein Client sichert.

- **Clients**: Der Wächter liest das Repo ohne Sperre und schreibt neue
  Daten in einen eigenen Bereich des Puffers. Was der Client festschreibt
  (Checkpoints, Ende des Backups), ist dort sicher und übersteht auch einen
  Neustart. Für den Client ist das Backup damit fertig; er sieht es sofort in
  `borg list`.
- **Home Assistant**: Hochgeladene Backups liegen bis zur Übernahme ebenfalls
  im Puffer.
- **Übertragung**: Sobald ein Client nicht mehr sichert und das Repo frei
  ist, kopiert die App seine neuen Daten ins Repo und trägt die Archive ein.
  Das ist kurz, weil nur Neues kopiert wird.
- **Puffer voll**: Der Client darf weiter lesen, steht aber auf „wartet“,
  bis er das Repo für sich hat. Dann wird zuerst sein Puffer übertragen,
  den Rest schreibt er direkt ins Repo (wie bis 0.4.x). Andere Clients
  sichern so lange weiter in den Puffer.
- Je Client läuft höchstens eine Sitzung; eine zweite wartet.
- `compact` (gibt Platz frei, löscht dabei Teile des Repos) läuft nur, wenn
  kein Client gerade sichert; sonst wird es auf die nächste Wartung
  verschoben.
- Aufgaben der App (Wartung, Umbenennen), die auf das Repo oder die
  Übertragung warten, zeigen das unter „Aufgaben“ an.

## Umstieg von 0.4.6 und älter

Beim ersten Start übernimmt die App das bisherige Repo mit den meisten
Archiven aus `repos/<client>` als gemeinsames Repo (ohne Kopieren) und
benennt dessen Archive nach dem Schema um. Weitere alte Repos bleiben
unverändert unter `repos/` liegen (Hinweis im Log). Clients müssen nichts
ändern: Ihr bisheriger `BORG_REPO` funktioniert weiter. Clients dürfen
nicht mehr selbst prunen; `borg prune`/`borg delete` in Client-Skripten
schlagen fehl und gehören entfernt. Speicherlimit und Passphrase je
Client gibt es nicht mehr.

## Tresor

Alle Geheimnisse der App liegen verschlüsselt in **`keys.kdbx`**, einer
echten KeePass-Datei (KDBX 4, AES-256, Schlüsselableitung Argon2id): die
privaten SSH-Host-Keys, das Token des HA-Speicherorts, die Backup-Schlüssel
der HA-Clients, die Messenger-Schlüssel, die Passwörter eigener MQTT-Broker, der Schlüssel von
Syncthing (die Geräte-ID) und die Einmalschlüssel laufender
Shelly-Sicherungen. Kennwörter und Tokens, die Clients bei der App
vorzeigen, speichert die App ohnehin nur als Prüfsumme.

- Der **Hauptschlüssel** ist eine KeePass-Schlüsseldatei mit 256
  Zufallsbits. Er liegt nur im Datenordner der App und ist von ihren
  Home-Assistant-Backups ausgenommen. Ein HA-Backup allein öffnet die
  Geheimnisse also nicht, ebenso wenig die Kopie auf der Platte.
- Entschlüsselt sind die Geheimnisse nur im Arbeitsspeicher. sshd und
  Syncthing lesen ihre Schlüssel aus `/dev/shm`, nie aus dem Datenordner.
- Unter **Einstellungen → Tresor → Hauptschlüssel anzeigen** zeigt die App
  den Schlüssel nach einer Rückfrage an (64 Zeichen). **Diese 64 Zeichen
  sicher aufbewahren**, zum Beispiel im Passwort-Manager oder ausgedruckt an
  einem sicheren Ort. Mehr braucht es nicht. Geht er verloren, bleiben alle
  Archive erhalten; verloren sind nur die Zugangsdaten der App (siehe „Ohne
  Schlüssel neu anfangen“ unten). Der Tresor ist eine eigene Datei der App; der eigene
  Passwort-Manager wird nicht verändert.
- **Tresor mit KeePass öffnen** (KeePassXC, KeePassDX und andere Ableger):
  Die `keys.kdbx` hat kein Passwort; KeePass öffnet sie nur mit der
  Schlüsseldatei, die dieselben 64 Zeichen enthält. Sie steht unter
  „Tresor mit KeePass öffnen“ zum Herunterladen. Darin je Bereich eine
  Gruppe, je Geheimnis ein Eintrag mit dem Inhalt als Anhang.
- **Nach einer Wiederherstellung aus einem HA-Backup oder an einem neuen
  Host** fehlt der Hauptschlüssel. Die App startet dann nur die Oberfläche
  und fragt oben nach dem Schlüssel (eintippen oder Schlüsseldatei wählen).
  Bis dahin nimmt sie keine Backups an.
- Ist der Schlüssel verloren, bleibt **„Ohne Schlüssel neu anfangen“**: Die
  App legt einen leeren Tresor an (die alte Datei bleibt als
  `keys.kdbx.alt` liegen) und erzeugt neue Host-Keys (Clients müssen den
  neuen Host-Key bestätigen), ein neues Token für Home Assistant und eine
  neue Syncthing-Geräte-ID (Handys neu koppeln). Backup-Schlüssel der
  HA-Clients, Messenger-Schlüssel und MQTT-Passwörter sind neu einzutragen. Die Archive bleiben
  unberührt.

Beim ersten Start einer Version mit Tresor übernimmt die App die bisherigen
Klartext-Dateien in den Tresor und löscht sie, im Datenordner wie auf der
Platte.

## Umzug an einen anderen Host (z. B. Raspberry Pi)

Die Platte trägt alles, was die App braucht: Repo, Puffer, Belegung und
seit 0.5.7 auch die **Identität** der App unter `.borgsrv/identity`
(öffentliche SSH-Host-Keys, Clients mit ihren Public-Keys und
Einschränkungen, Einstellungen samt Namensschema, Zertifikat von Syncthing
und der verschlüsselte Tresor `keys.kdbx` mit allen Geheimnissen; Ordner
nur für root lesbar). Den **Hauptschlüssel** des Tresors trägt die Platte
nicht: Vorher unter Einstellungen → Tresor anzeigen lassen. Gekoppelte Syncthing-Geräte verbinden sich nach dem
Umzug wieder, sobald bei ihnen die neue Adresse eingetragen ist. Die App gleicht sie bei jedem Start und jeder Änderung ab.

1. Auf dem neuen Host Home Assistant OS installieren, dieses Repository
   unter den App-Repositories eintragen und **Borg Server** installieren
   (amd64 oder aarch64, z. B. Raspberry Pi 4).
2. Alte App stoppen, Platte abziehen, am neuen Host anstecken.
3. In der App-Konfiguration die Platte auswählen (Home Assistant gibt der
   App nur die gewählte Platte frei), Wartungszeit und Spindown nach Bedarf,
   App starten. Im Log steht „Identität von der Platte übernommen“. Die
   Oberfläche fragt nach dem Hauptschlüssel des Tresors; nach der Eingabe
   startet der Rest der App.
4. Bei den Clients nur die **Adresse** im Repo-URL ändern. Host-Key und
   Zugang sind dieselben; `known_hosts` passt, wenn der Eintrag über
   `HostKeyAlias` oder einen festen Namen geht, sonst die neue Adresse mit
   demselben Key eintragen. Borg fragt beim ersten Zugriff einmal, ob das
   Repo umgezogen ist: in Skripten `BORG_RELOCATED_REPO_ACCESS_IS_OK=yes`
   setzen. Mit einem festen Namen (DNS oder `/etc/hosts`) statt einer IP
   bleibt der Repo-URL gleich und auch diese Frage entfällt.
5. Optional: Soll das bisherige Home Assistant weiter seine Backups auf die
   Platte legen, bekommt es am besten einen **eigenen Client** (siehe
   „Weitere Home-Assistant-Instanzen“). Das Home Assistant auf dem neuen
   Host ist dann `homeassistant`. Die bisherigen Backups des alten HA
   bleiben unter `homeassistant` und sind dort weiter wiederherstellbar
   (Backups → als HA-Backup herunterladen). Für die Sensoren im bisherigen
   Home Assistant dessen MQTT-Broker unter Einstellungen hinzufügen.

Zurück an den alten Host geht genauso: Seine App erkennt, dass sich die
Identität auf der Platte inzwischen geändert hat, und übernimmt sie. Wurden
**beide** Seiten geändert (oder stammt die Platte von einer anderen
Installation), überschreibt die App nichts, sondern fragt in der Übersicht,
welche Identität gelten soll.

## Netzwerk

Der SSH-Port (Standard 2222) gehört nicht ins Internet, ebenso wenig der
Port für Syncthing oder für Fritzbox-Mails. Externe Clients verbinden sich über ein VPN (z. B.
WireGuard der FritzBox) und werden über „Erlaubte Adressen“ auf ihre
VPN-Adresse beschränkt.

## Grenzen

- Die Platte muss beim Start der App angeschlossen sein. Nach dem
  Umstecken die App neu starten.
- Clients und Einstellungen liegen im Datenordner der App (in ihren
  Home-Assistant-Backups enthalten) und gespiegelt auf der Platte.
- Ins Repo selbst schreibt immer nur einer (Übertragung aus dem Puffer,
  Wartung, ein Client mit vollem Puffer). Clients und Home Assistant merken
  davon nichts, solange der Puffer reicht.
- Was zwei Clients gleichzeitig sichern, liegt bis zur Übertragung doppelt
  im Puffer; im Repo wird es dedupliziert.
- Gepufferte Archive lassen sich erst nach der Übertragung herunterladen.
- Wer Zugriff auf die Platte selbst hat, kann die Archive lesen
  (unverschlüsselt). Die Geheimnisse der App unter `.borgsrv/identity` sind
  dagegen nur mit dem Hauptschlüssel lesbar (siehe „Tresor“).
- Volle Shelly-Backups enthalten WLAN-Passwörter und Zugangsdaten (siehe
  „Shellys“) und liegen wie alles andere unverschlüsselt im Repo.
- Der Wächter arbeitet mit Borg 1.4 und unverschlüsselten Repos. Die App ist
  auf diese Reihe festgelegt: Liefert Alpine eine andere Borg-Fassung, baut
  das Image nicht, statt mit einem unpassenden Wächter zu starten. Welche
  Fassung läuft, steht beim Start im Log.
- Downloads, HA-Rückbau, Archivliste und Belegung lesen das Repo ohne
  Sperre, aber nur über eine schreibgeschützte Lesesicht: Fällt das Lesen in
  einen laufenden Commit, wartet es kurz und liest neu, statt am Repo etwas
  zu „reparieren“.

## Wer das gebaut hat

Programmiert hat die App **Claude**, die KI von **Anthropic** (zuletzt
Claude Opus 5.5), im Auftrag von Martin Alexander Seuser, der sie getestet
und jede Änderung freigegeben hat.

## Lizenz

Borg Server steht unter der GNU GPL, Version 3 oder später, Copyright (C) 2026
Martin Alexander Seuser. Die App bringt
fremde Software mit eigenen Lizenzen mit (BorgBackup BSD-3-Clause,
paho-mqtt EPL-2.0/EDL-1.0, Alpine-Pakete, darunter GPL-Software wie BusyBox
und coreutils). Die Hinweise stehen in `THIRD_PARTY_NOTICES.md`, die
Paketliste des Images mit Lizenzen unter
`/usr/share/doc/borg-server/PACKAGES.txt` im Container.

