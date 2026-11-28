# Changelog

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
