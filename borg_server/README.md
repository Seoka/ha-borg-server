# Borg Server

BorgBackup-Server (`borg serve` über SSH) auf einer am Home-Assistant-Host
angeschlossenen Festplatte. Bedienung über die Seitenleiste: Clients mit
fertigem Einrichtungsblock, Aufbewahrung und Prüfung je Client, Platte
prüfen und formatieren. Handys und Windows-Rechner sichern über
Syncthing in einen Eingang, den die App als Archiv sichert; Shellys im
Heimnetz sichert die App selbst, Fritzboxen schicken ihre Einstellungen
per Push-Service-Mail. Status als
MQTT-Geräte in Home Assistant, inklusive „Backup überfällig“ und SMART.

Details siehe [DOCS.md](DOCS.md).
