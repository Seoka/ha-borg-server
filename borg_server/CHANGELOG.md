# Changelog

## Unveröffentlicht

- **WhatsApp-, Signal- und Threema-Backups entschlüsselt sichern**: Bei
  Syncthing-Geräten lassen sich die Schlüssel der Messenger hinterlegen (im
  Tresor). Die App entschlüsselt damit die Backups, bevor sie ins Archiv
  kommen; je Messenger lässt sich das ausschalten. Zum Herunterladen gibt es
  sie mit dem eigenen Schlüssel, mit einem neuen Schlüssel (Wiederherstellen
  nicht erprobt) oder unverschlüsselt.

## 0.6.1

- **Ein Client in mehreren Gruppen**: Ein Client steht jetzt in jeder Gruppe,
  deren Regeln passen, und zusätzlich in den Gruppen, in die man ihn unter
  „Gruppen verwalten“ von Hand steckt. Bisher stand er nur in der ersten
  passenden Gruppe.

- **Gruppenregeln kompakter**: Im Gruppenfenster steht jede Regel in einer
  Zeile, auch auf dem Handy; „UND“/„ODER“ steht neben „Automatisch hierher,
  wenn“. Neu sind „ist nicht“, „enthält nicht“ und
  „Regex“.

- **Gruppen direkt bearbeiten**: Unter „Clients“ öffnet langes Drücken auf
  einen Gruppennamen die Gruppe zum Bearbeiten. Regeln lassen sich mit UND
  bzw. ODER verknüpfen und in Klammern zusammenfassen. Die Sortierung steht
  im Gruppenfenster zuletzt; die Gruppenköpfe unter „Clients“ zeigen nur noch
  den Namen.

- **Übersicht mit eigenen Gruppen**: Die Clients stehen in der Übersicht in
  Gruppen, die sich einklappen lassen und dann eine Kurzfassung der Zustände
  zeigen. Unter „Clients“ → „Gruppen verwalten“ lassen sich Gruppen anlegen, benennen, sortieren
  mit Regeln füllen (Art, Name, Zustand) und anfangs eingeklappt zeigen; Clients lassen sich auch von
  Hand zuordnen und per Pfeil verschieben. Zu Beginn gibt es je Art eine
  Gruppe. Die Seite „Clients“ zeigt dieselben Gruppen.

- **GitHub-Releases als Vorabversion**: Der Release-Ablauf legt jedes
  Release als Vorabversion an.

## 0.6.0

- **Innen aufgeräumt: Herkunftsarten als Plugins.** Home Assistant, Borg über
  SSH, Syncthing, Shelly und Fritzbox stecken jetzt je in einem eigenen
  Plugin (`borgsrv/sources/<art>/`) und sprechen mit dem Rest der App nur
  über eine Kern-Schnittstelle (`borgsrv/core.py`). Für Nutzer ändert sich
  nichts; Clients, Archive, Tresor und Einstellungen bleiben, wie sie sind.
- **Vorbereitet für weitere Sprachen.** Alle Texte der Oberfläche und die
  Meldungen der App sind übersetzbar; Deutsch bleibt die einzige Sprache.
  Datum, Uhrzeit und Zahlen richten sich nach der Sprache des Browsers;
  „vor 5 min“ heißt jetzt „vor 5 Minuten“.

## 0.5.14

- **Tresor verständlicher**: Die Karte „Tresor“ sagt jetzt klar, dass die
  64 Zeichen sicher aufzubewahren sind (Passwort-Manager oder ausgedruckt)
  und was ohne sie verloren geht (nur Zugangsdaten, keine Backups). Die
  Schlüsseldatei steht eingeklappt unter „Tresor mit KeePass öffnen“. Neu ist ein Knopf
  „Kopieren“.

- **GitHub-Releases**: Nach jedem Release legt ein Ablauf das GitHub-Release mit
  den Versionshinweisen an. HACS zeigt beim Update der Integration dann die
  Versionsnummer statt einer Commit-Kennung.

- **Basis-Image** auf Alpine 3.25.0 aktualisiert.

## 0.5.13

- **Mit neuem Schlüssel herunterladen**: Verschlüsselt angekommene
  HA-Backups lassen sich als „HA-Backup mit neuem Schlüssel“ laden; die App
  erzeugt den Schlüssel und zeigt ihn einmal an.
- **Fritzbox-Sicherungen entschlüsselt ablegen** (optional, je Client):
  Mit dem Kennwort der Sicherungsdatei (liegt im Tresor) entschlüsselt die
  App die Werte beim Ankommen, aber nur, wenn das Wiederverschlüsseln
  bitgleich die angekommene Datei ergibt; sonst bleibt sie verschlüsselt und
  die Übersicht nennt den Grund. Download „Fritzbox-Sicherung mit neuem
  Kennwort“ zum Einspielen in die Box.

- **Tresor für Geheimnisse**: Host-Keys, Token, HA-Backup-Schlüssel,
  MQTT-Passwörter, der Syncthing-Schlüssel und Shelly-Einmalschlüssel
  liegen jetzt verschlüsselt in `keys.kdbx`, einer KeePass-Datei (KDBX 4,
  AES-256, Argon2id). Der Hauptschlüssel ist nicht in den
  Home-Assistant-Backups; die Oberfläche zeigt ihn nach einer Rückfrage an
  und fragt nach ihm, wenn er fehlt (Wiederherstellung, neuer Host). Auf der
  Platte liegt nur noch die verschlüsselte Datei. Bestehende Klartext-Dateien
  übernimmt die App beim ersten Start und löscht sie. **Vor einem Umzug den
  Hauptschlüssel notieren.**

- **Fritzboxen sichern**: Neue Client-Art „Fritzbox (Push-Service)“, je
  Fritzbox ein eigener Client `fritzbox-<name>`. Die App hat dafür einen
  kleinen Mail-Empfang (Port im LAN frei wählbar, z. B. 2525): Der
  Push-Service „Einstellungen sichern“ der Fritzbox schickt die
  Sicherungsdatei vor jedem FRITZ!OS-Update dorthin, die App legt sie als
  Archiv ab. Nur aus privaten Netzen, nur von den erlaubten Adressen des
  Clients und nur mit Kennwort; das Kennwort erzeugt die App und speichert
  nur seinen Hash. Die Übersicht zeigt die letzte Mail der Box (auch die
  Testmail beim Einrichten).

## 0.5.12

- **Syncthing-Einrichtung**: Das Fenster „Einrichtung auf dem Client“ holt die
  Geräte-ID und den QR-Code des Servers jetzt selbst nach, sobald Syncthing
  läuft. Bisher blieb beim ersten Syncthing-Client „erscheint, sobald
  Syncthing läuft“ stehen, bis man das Fenster neu öffnete.

## 0.5.11

- **Shellys sichern**: Neue Client-Art „Shelly (Heimnetz)“ für Shellys Gen2
  und neuer, je Shelly ein eigener Client `shelly-<name>` im gemeinsamen
  Repo. Jeden Tag ohne Neustart: Einstellungen, Skripte, Zeitpläne, Webhooks
  und KVS als JSON. Im Zeitfenster des Shellys (von–bis je Shelly, Standard
  03:30–06:30) das volle Backup mit Neustart, aber nur bei geänderter
  Konfiguration, nur bei Shellys, die das können, und nur, wenn seine
  Bedingung passt (je Shelly wählbar: „alles aus“ oder „höchstens …
  Watt“); höchstens zwei Versuche je Fenster, nie außerhalb. Adresse ist
  nur die IP, der Port (Standard 80) steht unter „Erweitert“. Das Backup
  holt die App verschlüsselt, legt es entpackt ins Archiv und startet den
  Shelly danach noch einmal neu, damit er es nicht weiter anbietet. Zum
  Wiederherstellen gibt es beim Herunterladen das Format „Shelly-Backup
  (.zip)“. Immer ein Shelly nach dem anderen. Nicht erreichbare Shellys
  werden übersprungen und als Fehler gezeigt. Ein Neustart der App mitten
  im vollen Backup setzt danach wieder an. Suche im IP-Bereich unter
  Einstellungen (leer = ganzes Heimnetz), übernommen wird nur per Klick. Das
  volle Backup enthält WLAN-Passwörter und Zugangsdaten des Shellys (Repo
  unverschlüsselt, siehe Doku).
  Vor und nach den Neustarts löst die App in Home Assistant das Ereignis
  `borg_server_shelly_neustart` aus (`phase: beginnt` / `fertig`), damit
  eine Automation z. B. Lichter wieder so schaltet wie vorher; dafür hat die
  App jetzt Zugriff auf die Home-Assistant-API (Beispiel in der Doku).
- **Verwaiste Sperre im borg-Cache**: Wurde ein `borg create` der App beim
  Stoppen abgebrochen, konnte seine Sperre im Cache liegen bleiben. Nach dem
  Neustart wartete dann jedes weitere Schreiben der App bis zu 12 Stunden.
  Die App hebt beim Start jetzt auch diese Sperre auf (wie schon die im
  Repo). Beim Stoppen beginnt die Shelly-Sicherung kein Archiv mehr.
- **Formular „Client bearbeiten“**: „Überfällig nach“ und „Erlaubt von“
  standen versehentlich in Schreibmaschinenschrift.
- **Alte App-Optionen werden übernommen und entfernt**: Aus Versionen vor
  0.4.4 standen in der gespeicherten Konfiguration noch `clients`,
  `filesystem`, `label`, `format_erase`, `format_confirm` (und ggf.
  `mount_options`). Home Assistant meldete sie alle 15 Minuten als
  unbekannt. Beim Start übernimmt die App alte Clients als SSH-Clients
  (Name, Schlüssel, „Erlaubt von“, Aufbewahrung), sofern Name und Schlüssel
  noch frei sind, und entfernt danach die alten Einträge. Die
  Formatier-Optionen haben kein Gegenstück mehr: Dateisystem und Label
  trägt die Platte selbst, der Dialog „Formatieren“ fragt sie jedes Mal ab.
  Lässt sich ein alter Client nicht übernehmen, bleibt `clients` stehen und
  das Log nennt den Grund.

## 0.5.10

- **Handys und Windows-Rechner über Syncthing**: Neue Client-Art
  „Handy/Gerät (Syncthing)“. Das Gerät schickt seine Ordner mit Syncthing
  (Android: Syncthing-Fork, Windows: z. B. SyncTrayzor) in einen Eingang
  auf der Platte; die App sichert den Eingang nach jedem Abgleich als
  Archiv ins gemeinsame Repo, mit Aufbewahrung wie bei allen Clients.
  Koppeln per QR-Code, gemeldete Geräte übernehmen, geteilte Ordner nimmt
  die App selbst an (nur empfangen). Syncthing läuft nur bei Bedarf, ohne
  Anmeldung im Internet (keine Erkennung, keine Relays), mit eigenem Port
  im LAN (in der App festlegen). Die Geräte-ID wandert mit der Identität
  auf die Platte. Der Eingang ist eine zusätzliche Kopie der Dateien.

- **Erster Start verliert keine Schlüssel mehr**: Wurde beim allerersten
  Start (noch keine Clients) in der ersten Sekunde etwas geändert, etwa ein
  HA-Backup-Schlüssel hinterlegt, hielt die App das noch für eine frische
  Installation und übernahm den älteren Stand von der Platte. Dabei gingen
  der Schlüssel und der gerade erzeugte RSA-Host-Key verloren. Frisch ist
  /data jetzt nur, solange es noch nie mit der Platte abgeglichen wurde.

- **E2E-Test „Wiederherstellen“ stabil**: Der Test legte das HA-Backup an,
  bevor Home Assistant den neuen Eintrag „Borg Server“ gespeichert hatte (HA
  speichert eine Sekunde verzögert). Nach dem Wiederherstellen fehlte dann
  der Eintrag und damit der Speicherort (etwa jeder siebte Lauf). Der Test
  wartet jetzt, bis der Eintrag gespeichert ist, und gibt bei einem Fehler
  Liste, Speicherorte und Zustand des Eintrags aus. Die App ist nicht
  betroffen.

## 0.5.9

- **Anzeigename je Client**: Neben der festen technischen ID (Archivnamen,
  Repo-Zugang, MQTT) hat jeder Client einen frei wählbaren Anzeigenamen mit
  Großbuchstaben und Leerzeichen, jederzeit änderbar.
- **Home Assistant darf nicht mehr löschen**: Die Aufbewahrung der
  HA-Clients regelt die App (wie bei SSH-Clients). Löschen in Home
  Assistant blendet ein Backup dort nur aus; das Archiv bleibt im Repo, bis
  die Aufbewahrung der App es entfernt.
- **Port für Home Assistants im LAN in der Oberfläche**: Beim ersten
  HA-Client auf einem anderen Gerät fragt die App nach dem Port (Standard
  8775) und trägt ihn selbst in die App-Konfiguration ein (Neustart). Ohne
  Port lässt sich kein solcher Client anlegen; fehlt er später, zeigt die
  Client-Karte eine rote Meldung.
- **„Erlaubt von“ als Auswahl**: Überall, feste Adresse, Adressbereich
  oder (bei Home Assistant) beim ersten Kontakt erkannt.
- **Block „Andere Home Assistants“ entfällt**: Das LAN ist offen, sobald
  es einen HA-Client auf einem anderen Gerät gibt; der frühere Adressfilter
  wandert beim Update an diese Clients.
- **Puffergröße mit Empfehlung**: stärkster Tag der letzten 30 Tage plus
  25 % Reserve, mit Begründung und „Übernehmen“.
- **Knopf „Aktualisieren“ entfernt**: Die Übersicht lädt ohnehin alle 15
  Sekunden neu.

- **Oberfläche übersichtlicher** (Martins Durchsicht vom 04.12.): MQTT-Broker
  als Tabelle, volle Einstellung erst unter „Bearbeiten“. Client-Karten
  zeigen nur noch, ob und seit wann ein Schlüssel hinterlegt ist;
  Fingerabdruck, „Schlüssel ersetzen“ und Backup-Schlüssel stehen unter
  „Bearbeiten“. Kürzere Texte („intern + LAN“, Zugang „automatisch“), das
  eigene Home Assistant heißt in der Anzeige „Dieses Home Assistant“, die
  Art „Borg über SSH“ heißt „Rechner/Server (SSH)“. „Client hinzufügen“
  ist eine Auswahlliste. Die Infoboxen der Einstellungen öffnen über ein ⓘ
  rechts am Titel; beim Archivnamen sind Erklärung und Variablen-Hilfe eins.
  Die HACS-Knöpfe heißen „1. Installieren (HACS)“ und „2. Einrichten“.
- **Übersicht ohne Einrichtungshilfe**: Die Karte „Home Assistant als
  Speicherort“ mit „Von Hand einrichten“ (Host, Port und Token des eigenen
  Home Assistant im Klartext) ist weg. Das eigene Home Assistant richtet
  sich über die Erkennung ein; sein Client `homeassistant` hat deshalb auch
  keinen Knopf „Einrichtung“ mehr. Ein Fehler beim Lesen der HA-Backups
  erscheint in der Karte des jeweiligen HA-Clients.
- **Verbindung im „Bearbeiten“ eines HA-Clients**: Adresse, Port und Token
  stehen jetzt dort. Beim eigenen Home Assistant (Notlösung, falls die
  Erkennung versagt) erscheint das Token erst nach „Anzeigen“ oder geht mit
  „Kopieren“ direkt in die Zwischenablage; dazu ein Knopf, der die
  Integration „Borg Server“ in diesem Home Assistant öffnet. Bei weiteren
  Home Assistants: Links zur Integration in HACS und zum Hinzufügen der
  Integration (my.home-assistant.io) und „Neues Token“.
- **Einstellungen aufgeräumt**: weniger Text, Erklärungen in eingeklappten
  Infoboxen. „Prüfung des Repos“ hat zwei gleich große Auswahlfelder, „Wann“ und „Umfang“
  (Normal oder Vollständig). Felder in einer Zeile stehen bündig, auch
  wenn eine Beschriftung umbricht.
- **HA-Backups verschlüsselt übertragen**: In Home Assistant darf die
  Verschlüsselung für den Speicherort „Borg Server“ jetzt an bleiben. An der
  Client-Karte jedes Home Assistant lässt sich dessen Backup-Schlüssel
  hinterlegen; die App entschlüsselt die Backups damit beim Übernehmen ins
  Repo (Borg dedupliziert wie bisher) und verschlüsselt sie beim
  Herunterladen und Wiederherstellen wieder (SecureTar v2 und v3, gleiche
  Version wie angeliefert). Ein neuer Schlüssel ersetzt den alten nicht,
  ältere Backups bleiben wiederherstellbar. Ohne passenden Schlüssel wird das
  Backup unverändert gespeichert und auf der Karte gezählt. Neu im Image:
  securetar (Apache-2.0) mit cryptography und PyNaCl.
- **Mehrere MQTT-Broker mit Datenauswahl**: In den Einstellungen stehen
  beliebig viele Broker (bis zu 10 eigene plus den des Home Assistant), jeder
  einzeln an- und abschaltbar und mit Verbindungsanzeige. Je Broker wählt
  man die Daten: Platte & Speicher, SMART & Temperatur, Wartung (mit den
  Buttons) und Clients (alle oder nur gewählte). Abgewähltes und entfernte
  Broker werden dort wieder aufgeräumt. Die bisherige Einstellung wird beim
  Update ohne Zutun übernommen.
- **Schlüssel ersetzen**: unter „Bearbeiten“ jedes SSH-Clients. Für ein neues
  Gerät (z. B. Handy-Wechsel) den neuen Public-Key einfügen; Name, Archive
  und Einstellungen bleiben, der alte Schlüssel gilt nicht mehr, und das
  neue Gerät kommt per `borg extract` an alle bisherigen Archive. Das Log
  nennt alten und neuen Fingerabdruck, auch wenn der Schlüssel über
  „Bearbeiten“ geändert wird.

## 0.5.8

- **Ein Client je Home Assistant**: Beim Anlegen eines Clients wählt man
  die Art, „Borg über SSH“ oder „Home Assistant“. Jedes weitere Home
  Assistant bekommt ein eigenes Token (nur der Hash wird gespeichert, „Neues
  Token“ ersetzt es) und optional erlaubte Adressen. Es sichert unter seinem
  eigenen Namen, sieht und löscht nur seine eigenen Backups und hat eine
  eigene Überfällig-Grenze und ein eigenes MQTT-Gerät. Bisher landeten alle
  HAs gemeinsam im Client `homeassistant` und sahen gegenseitig ihre Backups.
- Client-Karte: Die Aufbewahrung steht lesbar da, z. B. „7 Tage, 52 Wochen,
  4 Jahre“ statt nur „Eigene Regeln“ (leere Regeln fehlen, Voreinstellungen
  mit ihren Regeln, z. B. „Standard: 7 Tage, 4 Wochen, 12 Monate“).
- Der Client `homeassistant` (das HA, in dem die App läuft) steht jetzt
  ebenfalls in der Client-Liste und hat ein MQTT-Gerät „Borg
  homeassistant“. Token, Erkennung und Archive bleiben unverändert;
  „Überfällig nach“ steht anfangs auf 0 (aus). Er lässt sich nicht
  entfernen.
- Code aufgeräumt, ohne geänderten Ablauf: sprechende Namen statt
  Kommentaren, lange Funktionen zerlegt (Wächter, HA-Speicherort, Wartung,
  Einstellungen, Namensschema), doppelte Logik zusammengeführt (Löschen in
  Paketen, „schreibt ein Client direkt?“, freier Platz, flock-Warten,
  Checkpoint-Erkennung). Docstrings nur noch an öffentlichen Funktionen.
- Module neu geschnitten: `readview.py` (Lesen ohne Sperre), `manifest.py`
  (Archivliste im Repo lesen/schreiben) und `sessionstatus.py` (Statusdatei
  einer Sitzung) aus dem Wächter `serve.py` bzw. `merge.py` herausgelöst.
- **develop-Kanal**: Auf `develop` trägt die Version die Kennung `-develop`
  (z. B. `0.5.8-develop`), die Oberfläche zeigt dann oben ein Banner
  „DEVELOP“ mit der Version. Ein Release setzt die echte Nummer
  (`tools/version.py set X.Y.Z`), der Rückweg main → develop setzt die
  Kennung automatisch wieder. Test-Kanal in HA: Repository-URL
  `https://github.com/Seoka/ha-borg-server#develop`.
- README und Doku: Claude (Anthropic) als Entwickler genannt. Alle Commits
  laufen als „Seoka (Claude)“ (Historie umgeschrieben, Inhalte unverändert);
  PRs werden als Merge-Commit zusammengeführt, damit das in `git blame` bleibt.
- HA-Speicherort in drei Module geteilt: `hatar.py` (Format der HA-Backups:
  entpacken und zusammenbauen), `haapi.py` (HTTP-API, Token, Erkennung) und
  `haagent.py` (Warteschlange und Übernahme ins Repo).
- `borgops.py` aufgeteilt in `archivestatus.py` (Archivliste und Zustand je
  Client) und `maintenance.py` (prune, compact, check); Jobs der Oberfläche
  in `jobs.py`; die API der Oberfläche (`web.py`) arbeitet mit einer
  Routing-Tabelle statt einer langen if-Kette.
- Tests und Shell-Skripte nach derselben Regel aufgeräumt: `disk.sh` in kleine
  benannte Schritte zerlegt (Ablauf unverändert), Test-Szenarien als benannte
  Funktionen, Erwartungen als Assert-Meldungen statt Kommentaren.

## 0.5.7

Platte umsteckbar, z. B. an einen Raspberry Pi (Details: `RELEASE_NOTES.md`).

- **Identität der App auf der Platte**: SSH-Host-Keys, Clients,
  Einstellungen und das Token des HA-Speicherorts liegen zusätzlich unter
  `/backup-disk/.borgsrv/identity` (nur root). Eine neue Installation
  übernimmt sie beim Start; zurück am alten Host gewinnt der neuere Stand.
  Wurden beide Seiten geändert, fragt die Übersicht, welche gilt.
- Beim Start wird die Platte zuerst eingehängt, dann werden Host-Keys
  geprüft (vorher entstanden an einem neuen Host immer neue Keys).
- **HA-Speicherort im LAN**: Einstellung „Backups aus dem LAN annehmen“
  (optional nur aus bestimmten Netzen) und Port 8775 in der
  App-Konfiguration (Standard aus). So kann ein Home Assistant auf einem
  anderen Host seine Backups hier ablegen.
- **Eigener MQTT-Broker** einstellbar (Host, Port, Benutzer, Passwort, TLS),
  damit die Sensoren im Haupt-Home-Assistant bleiben, wenn die App auf einem
  anderen Gerät läuft. Das Passwort verlässt die App nicht.
- Fehlt die gewählte Platte, sagt die Meldung, dass sie an einem neuen
  Host in der App-Konfiguration gewählt werden muss.
- CI baut das Image zusätzlich für arm64 (aarch64) und lässt dort die
  Unit-Tests laufen.
- Doku: Abschnitt „Umzug an einen anderen Host“.
- Git-Flow fürs Repo: importierbare GitHub-Rulesets in `.github/rulesets/`
  (erlaubte Branchnamen; main und develop nur per PR mit grüner CI) und die
  Prüfung `.github/workflows/gitflow.yaml` (Quell-/Zielbranch, Abzweig von
  develop, release/hotfix zurück nach develop). Dependabot zielt auf develop.
- **Lizenz: GPL-3.0-or-later** (`LICENSE`), Lizenzkennung in jeder
  Quelldatei.
- Hinweise zum Fremdcode in `THIRD_PARTY_NOTICES.md`; das Image enthält
  Lizenz, Hinweise und eine Paketliste mit Version, Herkunft und Lizenz
  (`/usr/share/doc/borg-server/`).
- Image: `apk upgrade` beim Bauen, damit auch die Basispakete auf dem
  aktuellen Stand (Sicherheitsupdates) von Alpine 3.24 sind.
- Vorbereitung fertiger Images: `tools/source-bundle.py` sammelt zu einem
  Image den Quellcode aller GPL/LGPL-Pakete (Rezepte und Quellarchive).

## 0.5.6

- **Downloads und HA-Rückbau lesen ohne Sperre nur noch über die
  schreibgeschützte Lesesicht** (wie Archivliste und Belegung seit 0.5.4).
  Fiel ein Download genau in den Commit eines Clients, konnte borg mit
  `--bypass-lock` den Index neu schreiben und der Client brach ab.
- HA-Backups: zurückgebaute innere Archive enthalten wieder den Eintrag
  „.“ wie das Original.
- Fremdcode aktualisiert: Alpine 3.24.4 (fest), BorgBackup auf die geprüfte
  Reihe 1.4 festgelegt (das Image baut nicht, wenn Alpine eine andere
  Fassung liefert; die Version steht beim Start im Log), paho-mqtt 2.2.0
  mit der neuen Callback-API.
- Schneller: Belegung je Archiv in einem Durchlauf statt je Archiv über alle
  Gruppen; Fingerabdrücke der Schlüssel werden nicht mehr bei jedem
  Statusabruf neu berechnet.
- Entwicklung: Unit-Tests (pytest, echtes borg im Testimage) mit mindestens
  85 % Abdeckung als Schritt der CI; Dependabot meldet neue Fassungen von
  Actions, Alpine und Python-Paketen.

## 0.5.5

- Backupliste: Auswahl-Haken stehen links vor jedem Archiv (statt mittig
  über der Zeile).

## 0.5.4

- **Belegung**: je Archiv und je Client (auch Home Assistant), wie viel
  exklusiv belegt ist und wie viel gemeinsam mit anderen genutzt wird.
- **Auswahl in der Backupliste**: mehrere Archive markieren, die App zeigt,
  wie viel Platz ihr Löschen freigäbe; „Gewählte löschen“ löscht sie (auf
  Wunsch gleich mit compact).
- MQTT: neue Sensoren „Puffer belegt“ sowie je Client „Exklusiv belegt“ und
  „Gemeinsam genutzt“.
- Lesen ohne Sperre (Archivliste) „repariert“ nie mehr selbst: Fiel es genau
  in den Commit eines anderen Schreibers, konnte borg den Index neu schreiben
  und der Schreiber brach ab.

## 0.5.3

- Zustände klarer getrennt: „sichert“ nur, solange Client oder Home Assistant
  hochladen; „gepuffert“, solange es im Puffer aufs Repo wartet; neu
  „überträgt“, während die App den Puffer ins Repo schreibt; erst danach „ok“.

## 0.5.2

- Lädt Home Assistant gerade ein Backup hoch, zeigt die Übersicht das als
  „sichert“ mit der bisher übertragenen Menge.

## 0.5.1

- Umbenennen nach einem neuen Namensschema, das abgebrochen wurde (z. B. durch
  ein Update der App), setzt die App beim nächsten Start selbst fort. Dafür
  merkt sie sich die früheren Schemata.

## 0.5.0

- **Puffer**: eine fest reservierte Datei (20 GiB, am Stück, wächst nie)
  auf der Backup-Platte. Clients halten das Repo nicht mehr gesperrt: Der
  Wächter liest ohne Sperre und schreibt neue Daten in den Puffer; die App
  überträgt sie ins Repo, sobald der Client fertig und das Repo frei ist.
  **Mehrere Clients und Home Assistant sichern gleichzeitig.**
- Festgeschriebenes im Puffer (Checkpoints, fertige Backups) übersteht
  Abbrüche und Neustarts und wird danach übertragen.
- **Puffer voll**: Der Client wartet, bis das Repo frei ist; zuerst wird
  sein Puffer übertragen, den Rest schreibt er direkt.
- HA-Backups liegen bis zur Übernahme im Puffer statt in einem Ordner.
- Zustände in der Übersicht: „sichert“, „gepuffert“, „wartet“ (mit Grund);
  Belegung des Puffers bei der Platte.
- Puffergröße unter Einstellungen (Standard 20 GiB, höchstens 20 % des
  freien Platzes); eine neue Größe gilt, sobald der Puffer leer ist.
- Aufgaben zeigen „wartet auf Repo“ bzw. „wartet auf Übertragung“, statt
  nur „läuft“.
- `compact` läuft nur, wenn kein Client sichert, sonst bei der nächsten
  Wartung.

## 0.4.9

- **Verwaiste Sperre nach hartem Stopp**: Wurde die App mitten in einer
  Sitzung gestoppt (z. B. Neustart des Supervisors), blieb die Repo-Sperre
  liegen und jeder Client wartete bis zu 12 Stunden. Beim Start hebt die App
  solche Sperren jetzt auf (nur, solange noch keine Sitzung laufen kann) und
  meldet das im Log.

## 0.4.8

- **Laufende Backups** zeigt die Übersicht als „sichert“ (blau, langsam
  blinkend) mit übertragener Menge, statt als Fehler; „wartet auf Repo“,
  solange ein anderer schreibt. Neu per MQTT: „Backup läuft“ je Client.
- **Namensschema mit Variablen**: `{clientname}-{now:YYYY-MM-DD-HH-mm-ss}`,
  beliebige Datumsformate (Millisekunden bis Quartal/Kalenderwoche,
  Monats- und Wochentagsnamen), `{utcnow:…}`, `{end:…}`, `{counter:N}`.
  Das „i“ am Feld zeigt alle Variablen und Formate, darunter eine Vorschau.
- Doppelte Namen (gleicher Zeitraum) bekommen `+2`, `+3`, ….
- Aufräumen je Client wählt die Archive selbst aus (wie borg prune), damit
  auch frei gewählte Schemata sicher nur den eigenen Client treffen.

## 0.4.7

Neu aufgebaut: **ein gemeinsames Repo** für alle Clients, abgesichert durch
einen Wächter vor `borg serve`.

- **Ein Repo, Deduplizierung über alle Clients** (`/borg` auf der Platte).
  Das bisherige Repo wird beim Start übernommen, nicht kopiert.
- **Clients sehen nur ihre eigenen Backups** und können **nur neue schreiben**:
  Löschen, prune, Umbenennen, check, init und Sperre brechen sind gesperrt.
  Abgebrochene Backups bleiben als Checkpoint, der nächste Lauf setzt fort.
  Hochgeladene Daten werden gegen ihre ID geprüft und vorhandene nie
  überschrieben.
- **Festes Namensschema** für alle Archive, einstellbar, Standard
  `{clientname}-YYYY-MM-DD-HH-mm-ss`; Ändern benennt vorhandene Archive um.
- **Clientnamen sind eindeutig** und nicht änderbar.
- **Tab „Backups“**: alle Archive nach Datum, Filter nach Client, Download
  als tar.gz, zip oder 7z (optional mit Passwort, AES-256) und für
  HA-Archive als wiederherstellbares HA-Backup.
- **HA-Backups werden entpackt gespeichert** (äußeres tar und alle inneren
  tar.gz), dadurch dedupliziert; Upload über eine Warteschlange auf der
  Platte, Wiederherstellen aus Borg getestet.
- Wartung: prune je Client nur in dessen Archiven, danach einmal compact,
  Prüfung des Repos am eingestellten Tag.
- Entfallen: append-only-Schalter (immer geschützt), Speicherlimit und
  Passphrase je Client, „Client räumt selbst auf“ (jetzt „Alles behalten“).

## 0.4.6

- **Home-Assistant-Backups in Borg:** Die App stellt die Platte als
  Backup-Speicherort für Home Assistant bereit. Jedes Backup wird ein
  Borg-Archiv im Repo `homeassistant` (dedupliziert). Dazu gehört die
  Integration „Borg Server“ (HACS, dieses Repository); die App meldet sich
  per Supervisor-Erkennung, ohne dass man Zugangsdaten eintippt.
- Übersicht zeigt die HA-Backups (Anzahl, letztes Backup, Belegung).
- Der Client-Name „homeassistant“ ist reserviert.

## 0.4.5

- Die Platte kann gleichzeitig in Home Assistant als **Speicherort für
  Backups** eingebunden sein (Einstellungen → System → Speicher). Ist das
  Dateisystem dort schon eingehängt, überspringt die App die
  Dateisystemprüfung und hängt es trotzdem ein.
- Formatieren wird verweigert, solange die Platte anderswo eingehängt ist.

## 0.4.4

Neu aufgebaut: Bedienung über eine eigene Oberfläche, Status als echte Geräte in Home Assistant.

- **Oberfläche „Borg Backup“ in der Seitenleiste** (Ingress) mit Übersicht,
  Clients, Platte und Einstellungen.
- **Clients** werden in der Oberfläche angelegt, mit Voreinstellungen für die
  Aufbewahrung und einem fertigen Einrichtungsblock zum Kopieren. Gespeichert
  im Datenordner der App, nicht mehr in der Konfiguration.
- **Formatieren** als Dialog mit Bestätigung durch den Gerätenamen; nicht
  mehr in der Konfiguration.
- **MQTT-Geräte** per Discovery: Borg Server und je Client ein Gerät mit
  letztem Backup (echter Archiv-Zeitpunkt), Archiven, Größe, Wartung,
  „Backup überfällig“, Fehlern, SMART und Buttons.
- **SMART** der Backup-Platte (weckt eine schlafende Platte nicht).
- Ohne Platte läuft die Oberfläche weiter und zeigt den Grund.
- Ein Public-Key kann nur noch einem Client gehören (sonst landete der
  zweite Client im Repo des ersten).
- Konfiguration nur noch: Platte, Spindown, Wartungszeit.
- Dienst in Python statt Shell; Platten-Schritte bleiben in `disk.sh`.

Achtung: Clients aus der alten Konfiguration werden nicht übernommen, bitte
in der Oberfläche neu anlegen.

## 0.4.3

- Formatieren legt das Dateisystem **direkt auf die ganze Platte**, ohne
  Partitionstabelle. Anfang und Ende der Platte werden genullt (alte
  Tabellen und Boot-Sektoren). So reicht der Zugriff auf das ausgewählte
  Gerät, und Formatieren und Einhängen funktionieren auch im Schutzmodus.
- Sind Partitionen nicht lesbar (Inhalt unbekannt), wird nur mit der
  Bestätigung `ERASE UNGEPRUEFT` gelöscht.

## 0.4.2

Sicherheitsfix. Bitte sofort aktualisieren.

- Im **Schutzmodus** gibt Home Assistant nur das ausgewählte Gerät frei,
  nicht seine Partitionen. 0.4.1 konnte die Partitionen dann nicht lesen,
  meldete sie als „kein Dateisystem“ und hätte trotzdem gelöscht. Jetzt:
  - Nicht lesbare Partitionen werden als „NICHT LESBAR, Inhalt unbekannt“ angezeigt.
  - Gelöscht wird nur, wenn alle Partitionen lesbar sind und ihr Inhalt
    angezeigt werden konnte. Sonst Abbruch mit Hinweis auf den Schutzmodus.
  - Die Systemplatte wird zusätzlich über die GPT-Partitionsnamen
    (`hassos-*`) erkannt; eine nicht lesbare Platte gilt als Systemplatte.
  - Fehler von `wipefs` brechen ab, statt ignoriert zu werden.
- Die Inhaltsanzeige zeigt die Partitionstabelle (Start, Ende, Typ, Name).

## 0.4.1

- `disk` ist wieder Pflicht, damit die Auswahl in der Oberfläche sofort
  sichtbar ist (optionale Felder blendet HA ohne Wert aus).
- Die Inhaltsanzeige aller Platten läuft jetzt bei jedem Start, vor dem
  Formatieren und Einhängen.

## 0.4.0

- **Inhalt anzeigen:** Ohne gewählte Platte zeigt die App im Log alle
  Platten mit Modell, Größe, Partitionen, Dateisystem, Belegung und den
  obersten Ordnern und beendet sich. Dafür wird jedes Dateisystem kurz
  nur lesend eingehängt (ohne Journal-Replay).
- Vor dem Löschen steht der bisherige Inhalt der Platte im Log.
- Statt „nur USB“ schützt die App jetzt die **Systemplatte**
  (Partitionen `hassos-*`): Sie wird weder formatiert noch eingehängt.
  Damit funktionieren auch per SATA angeschlossene Platten.
- `disk` ist optional.

## 0.3.0

Breaking: Konfiguration neu aufgebaut, bitte neu eintragen.

- **Platte** wird aus der Geräteliste gewählt (Platte oder Partition),
  nicht mehr über das Label gesucht.
- **Dateisystem** wählbar: ext4, xfs, btrfs (Formatieren und Einhängen),
  dazu `label` und optionale `mount_options`.
- **Wartung pro Client:** `prune`, `keep_within`, `keep_hourly` …
  `keep_yearly`, `prune_glob`, `compact`, `check` (Tag oder `daily`),
  `check_data`. Global bleibt nur `maintenance_time`.
- `prune: true` ohne `keep_*`-Regel wird abgelehnt statt alles zu löschen.
- Formatieren nur bei ganzer Platte, nicht über eine gewählte Partition.

## 0.2.0

- Löschen und Formatieren komplett in der Konfiguration: Platte aus der
  Geräteliste wählen (`format_disk`), `format_erase` einschalten,
  `ERASE` in `format_confirm` eintragen.
- Die App schaltet das Formatieren danach in ihrer Konfiguration selbst
  wieder aus (Supervisor-API, `!secret`-Verweise bleiben erhalten).
- Schutz gegen zweites Löschen über die Dateisystem-UUID.
- Ersetzt die Option `initialize_disk` aus 0.1.0.

## 0.1.0

- Erste Version: Platte per Label einhängen (mit `e2fsck`), optionales
  Formatieren mit Schutzprüfungen, `borg serve` je Client mit
  `--restrict-to-repository`, `--append-only`, `--storage-quota`, `from=`,
  tägliche Wartung (prune, compact, check), Sensoren in Home Assistant.
