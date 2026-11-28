# Borg Server

BorgBackup-Server (`borg serve` über SSH) auf einer am Home-Assistant-Host
angeschlossenen Festplatte. Ein Repo pro Client, append-only, Quota,
Platte und Dateisystem (ext4, xfs, btrfs) wählbar, Wartung (prune, compact, check) pro Client, Status-Sensoren.

Details siehe [DOCS.md](DOCS.md).
