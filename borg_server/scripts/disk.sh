#!/bin/bash
# Ausgewählte Platte auflösen, optional löschen + formatieren, prüfen, einhängen.
set -euo pipefail
# shellcheck source=common.sh
source "$(dirname "$0")/common.sh"

MARKER="${STATE_DIR}/formatted.json"

list_disks() {
    log "Gefundene Datenträger:"
    lsblk -o NAME,SIZE,TYPE,TRAN,FSTYPE,LABEL,SERIAL,MODEL 2>/dev/null | sed 's/^/    /'
}

# Gewählte Auswahl -> Blockgerät (ganze Platte oder Partition)
selected_device() {
    local value="$1" dev
    [[ -n "$value" ]] || die "Keine Platte ausgewählt (Option 'Platte')."
    dev="$(resolve_device "$value")" || die "Ausgewählte Platte '$value' nicht gefunden. Angesteckt?"
    [[ -e "$dev" && ! -b "$dev" ]] && die "$dev ist kein Blockgerät."
    ensure_node "$dev" || die "Gerätedatei $dev fehlt."
    echo "$dev"
}

# Welches Dateisystem soll eingehängt werden?
# Partition gewählt -> genau diese. Platte gewählt -> Dateisystem direkt
# auf der Platte oder die einzige Partition mit Dateisystem.
mount_source() {
    local dev="$1" parts n
    if [[ "$(dev_type "$dev")" == "part" ]]; then
        echo "$dev"; return 0
    fi
    if [[ -n "$(blkid -o value -s TYPE "$dev" 2>/dev/null || true)" ]]; then
        echo "$dev"; return 0
    fi
    local bad
    bad="$(unreadable_parts "$dev")"
    [[ -z "$bad" ]] || die "Partitionen von $dev nicht lesbar ($(tr "\n" " " <<<"$bad")). $PROTECTION_HINT"
    parts="$(lsblk -lnpo NAME,TYPE "$dev" | awk '$2=="part" {print $1}' | while read -r p; do
        [[ -n "$(blkid -o value -s TYPE "$p" 2>/dev/null)" ]] && echo "$p"; done)"
    n="$(grep -c . <<<"$parts" || true)"
    (( n == 1 )) || die "Auf $dev gibt es $n Partitionen mit Dateisystem. Bitte die gewünschte Partition auswählen oder die Platte formatieren."
    echo "$parts"
}

# Löschen + formatieren der Platte, zu der die Auswahl gehört.
format_disk() {
    local value="$1" confirm="$2" fs="$3" label="$4"
    local dev info child_info part uuid serial

    [[ "$confirm" == "ERASE" || "$confirm" == "ERASE UNGEPRUEFT" ]] \
        || die "Zum Löschen muss im Feld 'Bestätigung' genau ERASE stehen."
    local bad size
    dev="$(selected_device "$value")"
    [[ "$(dev_type "$dev")" == "part" ]] \
        && die "$dev ist eine Partition. Zum Löschen und Formatieren die ganze Platte auswählen."

    info="$(lsblk -J -d -p -o NAME,TYPE,TRAN,SERIAL,SIZE,MODEL "$dev" | jq -c '.blockdevices[0]')" \
        || die "$dev lässt sich nicht lesen."
    [[ "$(dev_type "$dev")" == "disk" ]] || die "$dev ist keine Platte."
    can_read "$dev" || die "$dev ist nicht lesbar. $PROTECTION_HINT"
    is_system_disk "$dev" && die "$dev ist die Home-Assistant-Systemplatte. Abbruch."
    in_use "$dev" && die "$dev wird noch verwendet (z. B. in Home Assistant als Speicherort für Backups eingebunden). Dort zuerst entfernen."
    # Nicht lesbare Partitionen (Schutzmodus): Inhalt unbekannt. Nur mit
    # ausdrücklicher Bestätigung "ERASE UNGEPRUEFT" löschen.
    bad="$(unreadable_parts "$dev")"
    if [[ -n "$bad" && "$confirm" != "ERASE UNGEPRUEFT" ]]; then
        die "Partitionen nicht lesbar ($(tr "\n" " " <<<"$bad")), Inhalt unbekannt. Es wird NICHT gelöscht. Löschen ohne Inhaltsprüfung muss ausdrücklich bestätigt werden."
    fi
    [[ -n "$bad" ]] && warn "Partitionen nicht lesbar ($(tr "\n" " " <<<"$bad")), Löschen ohne Inhaltsprüfung ausdrücklich bestätigt."
    serial="$(jq -r '.serial // ""' <<<"$info")"

    child_info="$(lsblk -J -p -o NAME,LABEL,UUID,MOUNTPOINTS "$dev")"
    if jq -e '[.. | objects | .mountpoints? // [] | .[] | select(. != null)] | length > 0' <<<"$child_info" >/dev/null; then
        die "Partitionen von $dev sind eingehängt. Abbruch."
    fi

    # Schutz gegen erneutes Löschen, falls das Zurücksetzen der Optionen
    # fehlgeschlagen ist: dieselbe Platte wurde schon von uns formatiert.
    if [[ -f "$MARKER" ]]; then
        uuid="$(jq -r '.uuid' "$MARKER")"
        if [[ "$(blkid -o value -s UUID "$dev" 2>/dev/null)" == "$uuid" ]] \
            || jq -e --arg u "$uuid" '[.. | objects | select(.uuid? == $u)] | length > 0' <<<"$child_info" >/dev/null; then
            warn "$dev wurde bereits formatiert (UUID $uuid). Es wird NICHT erneut gelöscht."
            warn "Bitte 'Löschen und formatieren' in der Konfiguration ausschalten."
            return 0
        fi
    fi

    log "LÖSCHE $dev ($(jq -r '"\(.size) \(.model // "") SERIAL \(.serial // "-")"' <<<"$info")) ..."
    # Lesbare Partitionen zuerst von Signaturen befreien
    while IFS= read -r p; do
        [[ "$p" == "$dev" ]] && continue
        can_read "$p" || continue
        wipefs -a -q "$p" || die "wipefs auf $p fehlgeschlagen."
    done < <(lsblk -lnpo NAME "$dev")
    wipefs -a -q "$dev" || die "wipefs auf $dev fehlgeschlagen."
    sgdisk --zap-all "$dev" >/dev/null 2>&1 || true
    # Anfang und Ende der Platte nullen: entfernt alte Partitionstabellen und
    # Boot-Sektoren (auch Sicherungskopien am Ende), die blkid sonst irritieren
    size="$(blockdev --getsize64 "$dev")"
    dd if=/dev/zero of="$dev" bs=1M count=32 conv=fsync status=none || die "Nullen des Plattenanfangs fehlgeschlagen."
    dd if=/dev/zero of="$dev" bs=1M seek=$(( size / 1048576 - 32 )) count=32 conv=fsync status=none \
        || die "Nullen des Plattenendes fehlgeschlagen."
    blockdev --rereadpt "$dev" 2>/dev/null || true

    # Dateisystem direkt auf die ganze Platte, ohne Partitionstabelle. So
    # reicht der Zugriff auf das ausgewählte Gerät (auch im Schutzmodus).
    part="$dev"
    log "Lege $fs mit Label '$label' direkt auf $dev an (ohne Partitionstabelle) ..."
    case "$fs" in
        ext4)  mkfs.ext4 -q -F -L "$label" -m 0 -T largefile "$part" ;;
        xfs)   mkfs.xfs -q -f -L "$label" "$part" ;;
        btrfs) mkfs.btrfs -q -f -L "$label" "$part" >/dev/null ;;
        *)     die "Unbekanntes Dateisystem '$fs'." ;;
    esac

    uuid="$(blkid -o value -s UUID "$part")"
    mkdir -p "$STATE_DIR"
    jq -n --arg u "$uuid" --arg s "$serial" --arg f "$fs" --arg t "$(date -Iseconds)" \
        '{uuid: $u, serial: $s, filesystem: $f, formatted_at: $t}' >"$MARKER"
    log "Platte formatiert: $part, $fs, Label '$label', UUID $uuid."
}

# Gerät exklusiv geöffnet? Ein eingehängtes Dateisystem hält das Gerät exklusiv,
# auch wenn es in einem anderen Mount-Namensraum (dem Host) eingehängt ist.
in_use() {
    python3 -c 'import os,sys
try:
    os.close(os.open(sys.argv[1], os.O_RDONLY | os.O_EXCL))
except OSError:
    sys.exit(0)
sys.exit(1)' "$1"
}

mount_disk() {
    local value="$1" extra_opts="$2" sel src fstype rc opts

    sel="$(selected_device "$value")"
    can_read "$sel" || die "$sel ist nicht lesbar. $PROTECTION_HINT"
    is_system_disk "$(parent_disk "$sel")" && die "$sel liegt auf der Home-Assistant-Systemplatte. Bitte die Backup-Platte wählen."
    src="$(mount_source "$sel")"
    ensure_node "$src" || die "Gerätedatei $src fehlt."
    can_read "$src" || die "$src ist nicht lesbar. $PROTECTION_HINT"
    fstype="$(blkid -o value -s TYPE "$src" 2>/dev/null || true)"
    [[ -n "$fstype" ]] || die "Auf $src ist kein Dateisystem. Platte formatieren (siehe Doku)."

    case "$fstype" in
        ext4)
            # Ist das Dateisystem schon anderswo eingehängt (z. B. von Home Assistant als
            # Speicherort für Backups), ist es in Benutzung: dann nicht prüfen, nur mit einhängen.
            if in_use "$src"; then
                log "$src wird schon verwendet (z. B. als Backup-Speicher von Home Assistant), Prüfung übersprungen."
            else
                log "Prüfe ext4 auf $src ..."
                rc=0
                e2fsck -p "$src" || rc=$?
                # 0 = sauber, 1 = repariert; ab 4 kritisch
                (( rc < 4 )) || die "e2fsck meldet Fehler (Code $rc). Bitte Platte manuell prüfen."
            fi
            ;;
        xfs)
            # XFS repariert beim Einhängen über das Journal; kein automatisches xfs_repair
            ;;
        btrfs)
            btrfs device scan "$src" >/dev/null 2>&1 || true
            ;;
        *)
            die "Dateisystem '$fstype' auf $src wird nicht unterstützt (ext4, xfs, btrfs)."
            ;;
    esac

    opts="noatime,nodev,nosuid,noexec"
    [[ -n "$extra_opts" ]] && opts+=",${extra_opts}"

    mkdir -p "$MOUNT_POINT"
    mount -t "$fstype" -o "$opts" "$src" "$MOUNT_POINT"
    log "$src ($fstype, $(blkid -o value -s LABEL "$src" 2>/dev/null || echo ohne Label)) eingehängt unter $MOUNT_POINT [$opts]."

    mkdir -p "$REPO_ROOT" "$BORG_BASE_DIR" "$BORG_CACHE_DIR"
    chown root:root "$REPO_ROOT" && chmod 0755 "$REPO_ROOT"
    chown "$BORG_USER:$BORG_USER" "$BORG_BASE_DIR" "$BORG_CACHE_DIR"
    chmod 0700 "$BORG_BASE_DIR" "$BORG_CACHE_DIR"
}

# Minuten in hdparm -S umrechnen (1..240 = x*5 s, 241..251 = (x-240)*30 min)
set_spindown() {
    local minutes="${1:-0}" value="$2" disk v
    (( minutes > 0 )) || return 0
    disk="$(parent_disk "$(selected_device "$value")")"
    if (( minutes <= 20 )); then
        v=$(( (minutes * 60 + 4) / 5 ))
    else
        v=$(( 240 + (minutes + 29) / 30 ))
        (( v > 251 )) && v=251
    fi
    if hdparm -S "$v" "$disk" >/dev/null 2>&1; then
        log "Spindown für $disk auf ca. $minutes min gesetzt."
    else
        warn "hdparm -S auf $disk fehlgeschlagen (USB-Adapter unterstützt das oft nicht)."
    fi
}

umount_disk() {
    if is_mounted; then
        sync
        umount "$MOUNT_POINT" && log "Platte ausgehängt."
    fi
}

case "${1:-}" in
    list)     list_disks ;;
    format)   format_disk "$2" "$3" "$4" "$5" ;;
    mount)    mount_disk "$2" "${3:-}" ;;
    spindown) set_spindown "$2" "$3" ;;
    umount)   umount_disk ;;
    *)        die "Aufruf: disk.sh list|format|mount|spindown|umount" ;;
esac
