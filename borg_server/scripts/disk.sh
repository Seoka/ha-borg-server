#!/bin/bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Ausgewählte Platte auflösen, optional löschen + formatieren, prüfen, einhängen.
set -euo pipefail
# shellcheck source=common.sh
source "$(dirname "$0")/common.sh"

MARKER="${STATE_DIR}/formatted.json"
E2FSCK_UNCORRECTED_ERRORS=4

list_disks() {
    log "Gefundene Datenträger:"
    lsblk -o NAME,SIZE,TYPE,TRAN,FSTYPE,LABEL,SERIAL,MODEL 2>/dev/null | sed 's/^/    /'
}

selected_device() {
    local value="$1" dev
    [[ -n "$value" ]] || die "Keine Platte ausgewählt (Option 'Platte')."
    dev="$(resolve_device "$value")" || die "Ausgewählte Platte '$value' nicht gefunden. Angesteckt?"
    [[ -e "$dev" && ! -b "$dev" ]] && die "$dev ist kein Blockgerät."
    ensure_node "$dev" || die "Gerätedatei $dev fehlt."
    echo "$dev"
}

has_filesystem() {
    [[ -n "$(blkid -o value -s TYPE "$1" 2>/dev/null || true)" ]]
}

partitions_with_filesystem() {
    lsblk -lnpo NAME,TYPE "$1" | awk '$2=="part" {print $1}' | while read -r p; do
        has_filesystem "$p" && echo "$p"; done
}

die_if_partitions_unreadable() {
    local dev="$1" unreadable
    unreadable="$(unreadable_parts "$dev")"
    [[ -z "$unreadable" ]] || die "Partitionen von $dev nicht lesbar ($(tr "\n" " " <<<"$unreadable")). $PROTECTION_HINT"
}

filesystem_to_mount() {
    local dev="$1" parts count
    if [[ "$(dev_type "$dev")" == "part" ]] || has_filesystem "$dev"; then
        echo "$dev"; return 0
    fi
    die_if_partitions_unreadable "$dev"
    parts="$(partitions_with_filesystem "$dev")"
    count="$(grep -c . <<<"$parts" || true)"
    (( count == 1 )) || die "Auf $dev gibt es $count Partitionen mit Dateisystem. Bitte die gewünschte Partition auswählen oder die Platte formatieren."
    echo "$parts"
}

die_unless_erase_confirmed() {
    [[ "$1" == "ERASE" || "$1" == "ERASE UNGEPRUEFT" ]] \
        || die "Zum Löschen muss im Feld 'Bestätigung' genau ERASE stehen."
}

die_unless_whole_disk_safe_to_erase() {
    local dev="$1"
    [[ "$(dev_type "$dev")" == "disk" ]] || die "$dev ist keine Platte."
    can_read "$dev" || die "$dev ist nicht lesbar. $PROTECTION_HINT"
    is_system_disk "$dev" && die "$dev ist die Home-Assistant-Systemplatte. Abbruch."
    held_open_exclusively "$dev" && die "$dev wird noch verwendet (z. B. in Home Assistant als Speicherort für Backups eingebunden). Dort zuerst entfernen."
    return 0
}

die_unless_unchecked_erase_confirmed() {
    local dev="$1" confirm="$2" unreadable listed
    unreadable="$(unreadable_parts "$dev")"
    [[ -n "$unreadable" ]] || return 0
    listed="$(tr "\n" " " <<<"$unreadable")"
    [[ "$confirm" == "ERASE UNGEPRUEFT" ]] \
        || die "Partitionen nicht lesbar ($listed), Inhalt unbekannt. Es wird NICHT gelöscht. Löschen ohne Inhaltsprüfung muss ausdrücklich bestätigt werden."
    warn "Partitionen nicht lesbar ($listed), Löschen ohne Inhaltsprüfung ausdrücklich bestätigt."
}

die_if_partitions_mounted() {
    if jq -e '[.. | objects | .mountpoints? // [] | .[] | select(. != null)] | length > 0' <<<"$2" >/dev/null; then
        die "Partitionen von $1 sind eingehängt. Abbruch."
    fi
}

already_formatted_by_us() {
    local dev="$1" child_info="$2" uuid
    [[ -f "$MARKER" ]] || return 1
    uuid="$(jq -r '.uuid' "$MARKER")"
    [[ "$(blkid -o value -s UUID "$dev" 2>/dev/null)" == "$uuid" ]] \
        || jq -e --arg u "$uuid" '[.. | objects | select(.uuid? == $u)] | length > 0' <<<"$child_info" >/dev/null \
        || return 1
    warn "$dev wurde bereits formatiert (UUID $uuid). Es wird NICHT erneut gelöscht."
    warn "Bitte 'Löschen und formatieren' in der Konfiguration ausschalten."
}

wipe_readable_signatures() {
    local dev="$1" p
    while IFS= read -r p; do
        [[ "$p" == "$dev" ]] && continue
        can_read "$p" || continue
        wipefs -a -q "$p" || die "wipefs auf $p fehlgeschlagen."
    done < <(lsblk -lnpo NAME "$dev")
    wipefs -a -q "$dev" || die "wipefs auf $dev fehlgeschlagen."
    sgdisk --zap-all "$dev" >/dev/null 2>&1 || true
}

zero_old_partition_tables_and_boot_sectors() {
    local dev="$1" size
    size="$(blockdev --getsize64 "$dev")"
    dd if=/dev/zero of="$dev" bs=1M count=32 conv=fsync status=none || die "Nullen des Plattenanfangs fehlgeschlagen."
    dd if=/dev/zero of="$dev" bs=1M seek=$(( size / 1048576 - 32 )) count=32 conv=fsync status=none \
        || die "Nullen des Plattenendes fehlgeschlagen."
    blockdev --rereadpt "$dev" 2>/dev/null || true
}

make_filesystem_on_whole_disk() {
    local dev="$1" fs="$2" label="$3"
    log "Lege $fs mit Label '$label' direkt auf $dev an (ohne Partitionstabelle) ..."
    case "$fs" in
        ext4)  mkfs.ext4 -q -F -L "$label" -m 0 -T largefile "$dev" ;;
        xfs)   mkfs.xfs -q -f -L "$label" "$dev" ;;
        btrfs) mkfs.btrfs -q -f -L "$label" "$dev" >/dev/null ;;
        *)     die "Unbekanntes Dateisystem '$fs'." ;;
    esac
}

remember_formatted_disk() {
    local dev="$1" serial="$2" fs="$3" uuid
    uuid="$(blkid -o value -s UUID "$dev")"
    mkdir -p "$STATE_DIR"
    jq -n --arg u "$uuid" --arg s "$serial" --arg f "$fs" --arg t "$(date -Iseconds)" \
        '{uuid: $u, serial: $s, filesystem: $f, formatted_at: $t}' >"$MARKER"
    echo "$uuid"
}

# Löscht die ausgewählte ganze Platte und legt das Dateisystem direkt darauf an
# (ohne Partitionstabelle, damit auch im Schutzmodus der Zugriff auf das Gerät reicht).
# Eine schon von der App formatierte Platte wird nicht noch einmal gelöscht.
format_disk() {
    local value="$1" confirm="$2" fs="$3" label="$4"
    local dev info child_info serial uuid

    die_unless_erase_confirmed "$confirm"
    dev="$(selected_device "$value")"
    [[ "$(dev_type "$dev")" == "part" ]] \
        && die "$dev ist eine Partition. Zum Löschen und Formatieren die ganze Platte auswählen."
    info="$(lsblk -J -d -p -o NAME,TYPE,TRAN,SERIAL,SIZE,MODEL "$dev" | jq -c '.blockdevices[0]')" \
        || die "$dev lässt sich nicht lesen."
    die_unless_whole_disk_safe_to_erase "$dev"
    die_unless_unchecked_erase_confirmed "$dev" "$confirm"
    serial="$(jq -r '.serial // ""' <<<"$info")"
    child_info="$(lsblk -J -p -o NAME,LABEL,UUID,MOUNTPOINTS "$dev")"
    die_if_partitions_mounted "$dev" "$child_info"
    already_formatted_by_us "$dev" "$child_info" && return 0

    log "LÖSCHE $dev ($(jq -r '"\(.size) \(.model // "") SERIAL \(.serial // "-")"' <<<"$info")) ..."
    wipe_readable_signatures "$dev"
    zero_old_partition_tables_and_boot_sectors "$dev"
    make_filesystem_on_whole_disk "$dev" "$fs" "$label"
    uuid="$(remember_formatted_disk "$dev" "$serial" "$fs")"
    log "Platte formatiert: $dev, $fs, Label '$label', UUID $uuid."
}

held_open_exclusively() {
    python3 -c 'import os,sys
try:
    os.close(os.open(sys.argv[1], os.O_RDONLY | os.O_EXCL))
except OSError:
    sys.exit(0)
sys.exit(1)' "$1"
}

check_ext4_unless_mounted_elsewhere() {
    local src="$1" rc=0
    if held_open_exclusively "$src"; then
        log "$src wird schon verwendet (z. B. als Backup-Speicher von Home Assistant), Prüfung übersprungen."
        return 0
    fi
    log "Prüfe ext4 auf $src ..."
    e2fsck -p "$src" || rc=$?
    (( rc < E2FSCK_UNCORRECTED_ERRORS )) || die "e2fsck meldet Fehler (Code $rc). Bitte Platte manuell prüfen."
}

check_filesystem() {
    local src="$1" fstype="$2"
    case "$fstype" in
        ext4)  check_ext4_unless_mounted_elsewhere "$src" ;;
        xfs)   ;;
        btrfs) btrfs device scan "$src" >/dev/null 2>&1 || true ;;
        *)     die "Dateisystem '$fstype' auf $src wird nicht unterstützt (ext4, xfs, btrfs)." ;;
    esac
}

prepare_borg_dirs() {
    mkdir -p "$BORG_BASE_DIR" "$BORG_CACHE_DIR"
    chown "$BORG_USER:$BORG_USER" "$BORG_BASE_DIR" "$BORG_CACHE_DIR"
    chmod 0700 "$BORG_BASE_DIR" "$BORG_CACHE_DIR"
}

# Hängt das Dateisystem der ausgewählten Platte unter MOUNT_POINT ein. ext4 wird vorher
# geprüft, außer es ist schon anderswo eingehängt (etwa als HA-Backup-Speicher); xfs
# repariert sich beim Einhängen selbst.
mount_disk() {
    local value="$1" extra_opts="$2" sel src fstype opts

    sel="$(selected_device "$value")"
    can_read "$sel" || die "$sel ist nicht lesbar. $PROTECTION_HINT"
    is_system_disk "$(parent_disk "$sel")" && die "$sel liegt auf der Home-Assistant-Systemplatte. Bitte die Backup-Platte wählen."
    src="$(filesystem_to_mount "$sel")"
    ensure_node "$src" || die "Gerätedatei $src fehlt."
    can_read "$src" || die "$src ist nicht lesbar. $PROTECTION_HINT"
    fstype="$(blkid -o value -s TYPE "$src" 2>/dev/null || true)"
    [[ -n "$fstype" ]] || die "Auf $src ist kein Dateisystem. Platte formatieren (siehe Doku)."
    check_filesystem "$src" "$fstype"

    opts="noatime,nodev,nosuid,noexec"
    [[ -n "$extra_opts" ]] && opts+=",${extra_opts}"
    mkdir -p "$MOUNT_POINT"
    mount -t "$fstype" -o "$opts" "$src" "$MOUNT_POINT"
    log "$src ($fstype, $(blkid -o value -s LABEL "$src" 2>/dev/null || echo ohne Label)) eingehängt unter $MOUNT_POINT [$opts]."
    prepare_borg_dirs
}

hdparm_standby_value() {
    local minutes="$1" value
    if (( minutes <= 20 )); then
        value=$(( (minutes * 60 + 4) / 5 ))
    else
        value=$(( 240 + (minutes + 29) / 30 ))
        (( value > 251 )) && value=251
    fi
    echo "$value"
}

# Setzt die Spindown-Zeit der Platte in Minuten (0 = nicht ändern) über hdparm -S.
set_spindown() {
    local minutes="${1:-0}" value="$2" disk
    (( minutes > 0 )) || return 0
    disk="$(parent_disk "$(selected_device "$value")")"
    if hdparm -S "$(hdparm_standby_value "$minutes")" "$disk" >/dev/null 2>&1; then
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
