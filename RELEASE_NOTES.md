# Release Notes

## 0.6.2 – Messenger-Backups entschlüsselt sichern

### Neu

- **WhatsApp, Signal und Threema.** Bei Handys mit Syncthing lassen sich
  unter „Clients“ → „Bearbeiten“ → „Messenger-Backups“ die Schlüssel der
  Messenger hinterlegen. Die App entschlüsselt damit die Backups, bevor sie
  ins Archiv kommen. Die Schlüssel liegen im Tresor.
- **Je Messenger abschaltbar.** Ohne Schlüssel oder mit ausgeschaltetem
  Haken bleiben die Backups so, wie das Handy sie schickt.
- **Drei Fassungen zum Herunterladen:** mit deinem Schlüssel, mit einem neuen
  Schlüssel (Wiederherstellen nicht erprobt) oder unverschlüsselt.

### Gut zu wissen

- Das Repo ist nicht verschlüsselt: Wer an die Platte kommt, kann
  entschlüsselte Chats lesen. Die Threema-ID mit ihrem geheimen Schlüssel
  bleibt deshalb auch im Archiv mit deinem Passwort verschlüsselt.

## 0.6.1 – Eigene Gruppen für die Clients

### Neu

- **Clients in Gruppen.** Übersicht und „Clients“ zeigen die Clients in
  Gruppen, die sich einklappen lassen. Eingeklappt zeigt eine Gruppe kurz,
  ob alles ok ist. Zu Beginn gibt es je Art eine Gruppe.
- **Gruppen frei einstellen.** Unter „Clients“ → „Gruppen verwalten“ legst
  du Gruppen an, gibst ihnen Namen, Reihenfolge, Sortierung und ob sie
  anfangs eingeklappt sind. Langes Drücken auf einen Gruppennamen öffnet die
  Gruppe direkt zum Bearbeiten.
- **Regeln.** Clients kommen automatisch in eine Gruppe, wenn Art, Name oder
  Zustand passen (ist, ist nicht, enthält, enthält nicht, beginnt mit, endet
  auf, Regex). Regeln lassen sich mit UND/ODER verknüpfen und in Klammern
  zusammenfassen.
- **Ein Client in mehreren Gruppen.** Ein Client steht in jeder passenden
  Gruppe und zusätzlich in Gruppen, in die du ihn von Hand steckst.

### Geändert

- GitHub-Releases werden als Vorabversion angelegt.

## 0.6.0 – Herkunftsarten als Plugins, vorbereitet für weitere Sprachen

### Geändert

- **Innen neu geordnet.** Home Assistant, Rechner über SSH, Syncthing-Geräte,
  Shellys und Fritzboxen sind jetzt je ein eigener Baustein, der nur über
  eine feste Schnittstelle mit dem Rest der App spricht. Neue Arten von
  Sicherungsquellen lassen sich so leichter ergänzen. Für dich ändert sich
  nichts: Clients, Archive, Tresor und Einstellungen bleiben, wie sie sind.
- **Oberfläche holt die Arten vom Server.** Auswahl, Texte und Download-
  Formate der Arten kommen aus diesen Bausteinen.
- **Vorbereitet für weitere Sprachen.** Alle Texte sind übersetzbar; Deutsch
  bleibt vorerst die einzige Sprache. Datum, Uhrzeit und Zahlen richten sich
  nach der Sprache des Browsers; „vor 5 min“ heißt jetzt „vor 5 Minuten“.

## 0.5.14 – Tresor verständlicher, Versionsnummern in HACS

### Neu

- **Tresor-Karte verständlicher.** Sie sagt klar, dass die 64 Zeichen des
  Hauptschlüssels sicher aufzubewahren sind (Passwort-Manager oder
  ausgedruckt) und was ohne sie verloren geht: nur die Zugangsdaten der App,
  nie die Backups. Die Schlüsseldatei steht eingeklappt unter „Tresor mit
  KeePass öffnen“, neu ist ein Knopf „Kopieren“.
- **Versionsnummern statt Commit-Kennungen in HACS.** Zu jedem Release
  entsteht automatisch ein GitHub-Release mit diesen Hinweisen.

### Geändert

- Basis-Image auf Alpine 3.25.0 aktualisiert.

## 0.5.13 – Fritzbox-Sicherungen, Tresor für Geheimnisse, neue Schlüssel beim Herunterladen

### Neu

- **Fritzboxen sichern.** Neue Client-Art „Fritzbox (Push-Service)“. Die
  App hat einen kleinen Mail-Empfang im LAN (Port frei wählbar, z. B. 2525);
  der Push-Service „Einstellungen sichern“ der Fritzbox schickt die
  Sicherungsdatei vor jedem FRITZ!OS-Update dorthin, die App legt sie als
  Archiv ab. Nur aus privaten Netzen, nur von erlaubten Adressen, nur mit
  Kennwort.
- **Tresor für alle Geheimnisse.** Host-Keys, Token, HA-Backup-Schlüssel,
  MQTT-Passwörter, der Syncthing-Schlüssel und die Shelly-Einmalschlüssel
  liegen verschlüsselt in `keys.kdbx` (KeePass-Format KDBX 4, AES-256,
  Argon2id). Der Hauptschlüssel ist nicht in den Home-Assistant-Backups; die
  Oberfläche zeigt ihn nach Rückfrage an (Einstellungen → Tresor).
  **Nach dem Update den Hauptschlüssel in den Passwortmanager übernehmen.**
- **Fritzbox-Sicherungen optional entschlüsselt ablegen** und mit neuem
  Kennwort herunterladen. Abgelegt wird nur, wenn das Wiederverschlüsseln
  bitgleich die angekommene Datei ergibt.
- **HA-Backup mit neuem Schlüssel herunterladen** (für verschlüsselt
  angekommene Backups).

## 0.5.12 – Syncthing-Einrichtung zeigt die Geräte-ID von selbst

### Behoben

- **Geräte-ID und QR-Code erscheinen von selbst.** Beim ersten
  Syncthing-Client blieb im Fenster „Einrichtung auf dem Client“ der Hinweis
  „erscheint, sobald Syncthing läuft“ stehen, weil Syncthing erst kurz nach
  dem Anlegen startet. Das Fenster fragt jetzt alle paar Sekunden nach und
  zeigt ID und QR-Code, sobald Syncthing bereit ist.

## 0.5.11 – Shellys sichern

### Neu

- **Shellys im Heimnetz sichern (Gen2 und neuer).** Neue Client-Art
  „Shelly (Heimnetz)“, je Shelly ein eigener Client `shelly-<name>`. Die
  App fragt die Shellys selbst ab, auf dem Shelly ist nichts einzurichten.
- **Jeden Tag ohne Neustart:** Einstellungen, Skripte, Zeitpläne, Webhooks
  und gespeicherte Werte (KVS) als JSON.
- **Volles Backup mit Neustart, nur wenn es passt:** nur im Zeitfenster des
  Shellys (von–bis je Shelly, Standard 03:30–06:30), nur wenn sich etwas
  geändert hat, nur wenn die Bedingung passt („alles aus“ oder „höchstens
  … Watt“, je Shelly), höchstens zwei Versuche je Fenster. Der Neustart
  lässt sich je Shelly ganz abschalten.
- **Backup bleibt nicht auf dem Shelly liegen:** Die App holt es
  verschlüsselt (Schlüssel nur in der App) und startet den Shelly danach
  noch einmal neu, damit er die ZIP nicht mehr anbietet.
- **Entpackt im Archiv, als ZIP zum Herunterladen:** Im Repo liegt das
  Backup entpackt (borg dedupliziert besser); beim Herunterladen gibt es
  das Format „Shelly-Backup (.zip)“ zum Zurückspielen.
- **Home Assistant bekommt Bescheid:** Vor dem ersten und nach dem letzten
  Neustart löst die App das Ereignis `borg_server_shelly_neustart` aus
  (`phase: beginnt` / `fertig`). Eine Automation kann so z. B. Lichter,
  die beim Neustart angehen, wieder so schalten wie vorher (Beispiel in
  der Doku).
- **Shellys suchen** unter Einstellungen: frei wählbarer Adressbereich,
  leer = ganzes Heimnetz; übernommen wird nur per Klick.

### Behoben

- **Verwaiste Sperre im borg-Cache:** Nach einem abgebrochenen
  `borg create` konnte jedes weitere Schreiben der App bis zu 12 Stunden
  warten. Die App hebt die Sperre beim Start jetzt auf.
- **Alte App-Optionen aus Versionen vor 0.4.4** werden beim Start
  übernommen und entfernt; Home Assistant meldet sie nicht mehr alle
  15 Minuten als unbekannt.
- „Überfällig nach“ und „Erlaubt von“ im Client-Formular nicht mehr in
  Schreibmaschinenschrift.

### Update von 0.5.10

Die App bekommt eine neue Berechtigung: Zugriff auf die
Home-Assistant-API (nur für das Ereignis beim Shelly-Neustart). Sonst
nichts zu tun, die App startet neu. Shellys trägt man unter „Client
hinzufügen“ → „Shelly (Heimnetz)“ ein oder über „Shellys suchen“.

### Gut zu wissen

- Das volle Shelly-Backup enthält WLAN-Passwort und Zugangsdaten des
  Shellys. Das Repo ist (bewusst) nicht verschlüsselt.
- Shellys ohne Backup-Funktion (z. B. Plus RGBW PM) werden nur täglich
  als JSON gesichert.

## 0.5.10 – Handys und Windows-Rechner über Syncthing

### Neu

- **Handys und Windows-Rechner sichern, ohne borg auf dem Gerät.** Neue
  Client-Art „Handy/Gerät (Syncthing)“. Das Gerät schickt seine Ordner mit
  Syncthing in einen Eingang auf der Platte (Android: Syncthing-Fork aus
  F-Droid, Windows: z. B. SyncTrayzor). Nach jedem vollständigen Abgleich
  und 5 Minuten Ruhe (höchstens stündlich) sichert die App den Eingang als
  Archiv ins gemeinsame Repo. Hat sich nichts geändert, war das Gerät aber
  da, entsteht ein täglicher Stand. Name, Aufbewahrung und „Überfällig“
  wie bei allen Clients.
- **Koppeln per QR-Code.** Die Einrichtung zeigt QR-Code, Geräte-ID und
  Adresse des Servers. Meldet sich das Gerät, übernimmt man es mit einem
  Klick; geteilte Ordner nimmt die App selbst an (nur empfangen).
- **Nur im eigenen Netz.** Syncthing läuft nur, solange es einen solchen
  Client gibt, ohne Anmeldung im Internet (keine Erkennung, keine Relays,
  kein NAT). Der Port (Standard 22000) ist anfangs aus und wird in der App
  festgelegt.
- Die Geräte-ID des Servers gehört zur Identität und wandert mit der Platte.

### Behoben

- **Erster Start verliert keine Schlüssel mehr.** Wurde beim allerersten
  Start in der ersten Sekunde etwas geändert, etwa ein HA-Backup-Schlüssel
  hinterlegt, übernahm die App den älteren Stand von der Platte; der
  Schlüssel und der neue RSA-Host-Key gingen verloren.
- E2E-Test „Wiederherstellen“ wartet, bis Home Assistant den Eintrag
  gespeichert hat (betraf nur den Test).

### Update von 0.5.9

Nichts zu tun. Die App startet neu. Wer ein Handy über Syncthing anbinden
will: Client hinzufügen → „Handy/Gerät (Syncthing)“, Port festlegen (die
App startet dafür einmal neu), dann der Einrichtung folgen.

### Gut zu wissen

- Der Eingang ist eine zusätzliche Kopie der Dateien auf der Platte
  (`eingang/<client>/`); ohne ihn könnte Syncthing nicht abgleichen.
- Löscht man auf dem Handy etwas, verschwindet es auch im Eingang, bleibt
  aber in den Archiven, bis die Aufbewahrung sie entfernt.

## 0.5.9 – Übersichtlichere Oberfläche, HA-Backups verschlüsselt

### Neu

- **HA-Backups verschlüsselt übertragen.** In Home Assistant darf die
  Verschlüsselung für „Borg Server“ an bleiben. Den Backup-Schlüssel des HA
  beim Client unter „Bearbeiten“ hinterlegen: Die App entschlüsselt beim
  Übernehmen (Borg dedupliziert wie bisher) und verschlüsselt beim
  Herunterladen und Wiederherstellen wieder.
- **Mehrere MQTT-Broker** mit eigener Datenauswahl je Broker (Platte,
  SMART, Wartung, Clients).
- **Anzeigename je Client** (Freitext, jederzeit änderbar) neben der festen
  technischen ID.
- **„Erlaubt von“ als Auswahl:** überall, feste Adresse, Adressbereich oder
  (bei Home Assistant) die beim ersten Kontakt erkannte Adresse.
- **Port für weitere Home Assistants direkt in der Oberfläche.** Die App
  trägt ihn selbst in die App-Konfiguration ein und startet neu. Ohne Port
  lässt sich kein solcher Client anlegen; fehlt er, zeigt die Karte eine
  rote Meldung.
- **Puffergröße mit Empfehlung:** stärkster Tag der letzten 30 Tage plus
  25 % Reserve, mit Begründung und „Übernehmen“.
- **Schlüssel ersetzen** für SSH-Clients (z. B. neues Handy): Archive und
  Einstellungen bleiben.

### Geändert

- **Home Assistant darf nicht mehr löschen.** Die Aufbewahrung regelt die
  App wie bei SSH-Clients. Löschen in HA blendet ein Backup dort nur aus;
  das Archiv bleibt, bis die Aufbewahrung der App es entfernt.
- **Block „Andere Home Assistants“ entfällt.** Das LAN ist offen, sobald
  es einen HA-Client auf einem anderen Gerät gibt; Adressen stehen am
  Client.
- **Oberfläche aufgeräumt:** Client-Karten zeigen nur, ob und seit wann
  ein Schlüssel hinterlegt ist; Details unter „Bearbeiten“. „Client
  hinzufügen“ ist eine Auswahlliste, Infoboxen öffnen über ⓘ, MQTT-Broker
  als Tabelle. Die Einrichtungshilfe in der Übersicht und der Knopf
  „Aktualisieren“ sind weg.

### Update von 0.5.8

Nichts zu tun. Die App startet neu. Ein früher unter „Andere Home
Assistants“ eingetragener Adressfilter wandert an die HA-Clients ohne
eigenen. Wer andere Home Assistants angebunden hat und HA dort eine
Aufbewahrung eingestellt hat: Diese löscht ab jetzt nicht mehr im Repo,
also die gewünschte Aufbewahrung am Client in der App einstellen.

## 0.5.8 – Ein Client je Home Assistant

### Neu

- **Art des Clients wählbar.** Beim Anlegen wählt man „Borg über SSH“
  (Rechner, Server, NAS) oder „Home Assistant“. Das Formular zeigt nur die
  passenden Felder.
- **Jedes Home Assistant ist ein eigener Client.** Ein weiteres HA bekommt
  ein eigenes Token, das die App einmal anzeigt und nur als Hash speichert
  („Neues Token“ ersetzt es), und optional erlaubte Adressen. Es sichert
  unter seinem eigenen Namen, sieht und löscht in Home Assistant nur seine
  eigenen Backups und hat eine eigene Überfällig-Grenze und ein eigenes
  MQTT-Gerät. Bis 0.5.7 landeten alle HAs gemeinsam im Client
  `homeassistant` und sahen gegenseitig ihre Backups.
- **Aufbewahrung lesbar.** Die Client-Karte zeigt die Regeln, z. B.
  „7 Tage, 52 Wochen, 4 Jahre“, statt nur „Eigene Regeln“.

### Geändert

- Der Client `homeassistant` (das HA, in dem die App läuft) steht jetzt in
  der Client-Liste und bekommt ein MQTT-Gerät „Borg homeassistant“. Token,
  Erkennung und Archive bleiben, wie sie sind. „Überfällig nach“ steht
  anfangs auf 0 (aus). Er lässt sich nicht entfernen.
- Die Übersichtskarte „Home Assistant“ erklärt nur noch den Speicherort; die
  Zahlen stehen je HA-Client in dessen Karte.
- Code und Tests aufgeräumt (sprechende Namen, kleinere Module), ohne
  geänderten Ablauf.

### Update von 0.5.7

Nichts zu tun. Die App startet neu; die Daten bleiben, wie sie sind.

## 0.5.7 – Platte umsteckbar

Die Backup-Platte lässt sich jetzt vom HA-Host abziehen und an einem anderen
Host mit Home Assistant OS und dieser App wieder anstecken, zum Beispiel an
einem Raspberry Pi 4. Danach läuft alles weiter. Ändern muss man nur noch die
Adressen.

### Neu

- **Identität auf der Platte.** Die App spiegelt ihre SSH-Host-Keys, die
  Clients (Public-Keys, erlaubte Adressen, Aufbewahrung, Überfällig-Grenze),
  die Einstellungen (Namensschema samt früheren Schemata, Puffer, Prüftag)
  und das Token des HA-Speicherorts nach `/backup-disk/.borgsrv/identity`.
  Der Ordner ist nur für root lesbar, die Schlüssel haben die Rechte 0600.
  - Eine neue Installation übernimmt das beim ersten Start. Die Clients
    behalten Host-Key und Zugang, ihr `known_hosts` passt also weiter.
  - Kommt die Platte an den alten Host zurück, übernimmt der den neueren
    Stand von der Platte.
  - Wurden beide Seiten geändert oder stammt die Platte von einer anderen
    Installation, überschreibt die App nichts. Die Übersicht fragt dann:
    „Von der Platte übernehmen“ oder „Platte mit dieser App überschreiben“.
- **HA-Speicherort im LAN.** Ein Home Assistant auf einem anderen Host kann
  seine Backups hier ablegen. Dafür gibt es in den Einstellungen „Backups aus
  dem LAN annehmen“, optional nur für bestimmte IPs oder Netze. Zusätzlich
  braucht es in der App-Konfiguration unter „Netzwerk“ einen Port für 8775
  (Standard: aus). Die Integration „Borg Server“ richtet man dort von Hand mit
  Adresse, Port und Token ein (Übersicht → Home Assistant → Von Hand
  einrichten).
- **Eigener MQTT-Broker.** Host, Port, Benutzer, Passwort und TLS sind
  einstellbar. So bleiben die Sensoren im Haupt-Home-Assistant, auch wenn die
  App auf einem anderen Gerät läuft. Geräte und Entitäten behalten ihre IDs.
  Das Passwort wird nie wieder angezeigt, ein leeres Feld lässt es
  unverändert.
- **aarch64 geprüft.** Die CI baut das Image jetzt auch für arm64 und lässt
  dort die Unit-Tests laufen.
- **Doku:** neuer Abschnitt „Umzug an einen anderen Host“ mit Schritt-für-
  Schritt-Anleitung.

### Geändert

- Beim Start hängt die App zuerst die Platte ein und prüft erst danach die
  Host-Keys. Bisher erzeugte ein neuer Host sofort eigene Keys.
- Fehlt die gewählte Platte, sagt die Meldung jetzt, dass man sie an einem
  neuen Host oder Anschluss in der App-Konfiguration wählen und die App neu
  starten muss.
- Unter Einstellungen → Server steht, ob die Identität auch auf der Platte
  liegt.
- Das Image führt beim Bauen `apk upgrade` aus, damit die Basispakete von
  Alpine 3.24 auf dem aktuellen Stand sind (Sicherheitsupdates).

### Lizenz und Repository (seit 0.5.6, ohne Einfluss auf den Betrieb)

- Die Lizenz ist GPL-3.0-or-later. Jede Quelldatei trägt eine Lizenzkennung,
  die Hinweise zum Fremdcode stehen in `THIRD_PARTY_NOTICES.md`. Im Image
  liegen Lizenz, Hinweise und eine Paketliste unter
  `/usr/share/doc/borg-server/`.
- `tools/source-bundle.py` sammelt den Quellcode aller GPL- und LGPL-Pakete
  eines Images. Das braucht man für später geplante fertige Images.
- Git-Flow mit importierbaren GitHub-Rulesets und dem Prüf-Workflow
  `gitflow.yaml`. Dependabot zielt auf `develop`.

### Update von 0.5.6

- Es ist nichts zu tun. Beim ersten Start schreibt die App ihre Identität
  auf die Platte. Im Log steht „Identität“ nur, wenn etwas übernommen wurde
  oder ein Konflikt besteht.
- Port 8775 bleibt aus. Der HA-Speicherort ist wie bisher nur im internen
  Netz von Home Assistant erreichbar, bis man „Backups aus dem LAN annehmen“
  einschaltet.
- Das Update startet die App neu. Deshalb nur zwischen zwei Import-Ständen
  installieren.

### Gut zu wissen

- Wer die Platte hat, kann damit jetzt auch den privaten Host-Key und das
  Token lesen. Die Backups selbst liegen ohnehin unverschlüsselt darauf.
- Der HA-Speicherort im LAN läuft über HTTP ohne Verschlüsselung und ist nur
  durch das Token geschützt. Er gehört nur ins eigene Netz oder hinter ein
  VPN.
- Nach dem Umzug fragt Borg bei den Clients einmal, ob das Repo umgezogen
  ist. In Skripten deshalb `BORG_RELOCATED_REPO_ACCESS_IS_OK=yes` setzen oder
  einen festen Namen statt der IP verwenden.
- Am neuen Host muss die Platte einmal in der App-Konfiguration gewählt
  werden. Home Assistant gibt der App im Schutzmodus nur die gewählte Platte
  frei.

### Tests

- Unit-Tests: 168, Abdeckung 95 % (`identity.py` 100 %), auf amd64 und arm64.
- Integrationstest, zwei neue Abschnitte:
  - Umstecken: Ein neuer Container mit leerem `/data` und derselben Platte
    übernimmt Host-Key, Clients, Einstellungen und Token. Der Login mit dem
    alten `known_hosts` klappt.
  - HA im LAN: Ein falsches Token gibt 401, die Freigabe 200, der
    Adressfilter 403.
- Format-, Schutzmodus- und HA-End-to-End-Test grün.
