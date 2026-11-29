# Changelog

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
