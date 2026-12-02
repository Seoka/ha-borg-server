# Release Notes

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
