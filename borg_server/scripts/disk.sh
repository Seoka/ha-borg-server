#!/bin/bash
# Ausgewählte Platte auflösen, optional löschen + formatieren, prüfen, einhängen.
set -euo pipefail
# shellcheck source=common.sh
source "$(dirname "$0")/common.sh"

MARKER="${STATE_DIR}/formatted.json"

# Im privilegierten Container wird /dev nur beim Start befüllt. Neu
# angelegte Partitionen fehlen dort, daher Gerätedatei aus /sys erzeugen.
ensure_node() {
    local dev="$1" name majmin
    [[ -b "$dev" ]] && return 0
    name="$(basename "$dev")"
    [[ -r "/sys/class/block/${name}/dev" ]] || return 1
    majmin="$(cat "/sys/class/block/${name}/dev")"
    mknod "$dev" b "${majmin%%:*}" "${majmin##*:}"
}

list_disks() {
    log "Gefundene Datenträger:"
    lsblk -o NAME,SIZE,TYPE,TRAN,FSTYPE,LABEL,SERIAL,MODEL 2>/dev/null | sed 's/^/    /'
}

# Wert aus dem Geräte-Auswahlfeld in /dev/<name> auflösen. Der Supervisor
# liefert z. B. /dev/sdb oder /dev/disk/by-id/usb-...; Symlinks gibt es im
# Container nicht immer, dann hilft die udev-Datenbank.
resolve_device() {
    local value="$1" link f majmin
    if [[ -e "$value" ]]; then
        readlink -f "$value"
        return 0
    fi
    link="${value#/dev/}"
    f="$(grep -lxF "S:${link}" /run/udev/data/b* 2>/dev/null | head -n1 || true)"
    [[ -n "$f" ]] || return 1
    majmin="${f##*/b}"
    echo "/dev/$(basename "$(readlink -f "/sys/dev/block/${majmin}")")"
}

dev_type() {
    local t
    t="$(lsblk -dno TYPE "$1" 2>/dev/null | head -n1)"
    [[ "$t" == "loop" && "${BORG_SERVER_TEST_ALLOW_NON_USB:-}" == "1" ]] && t="disk"
    echo "$t"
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

# Ganze Platte zur Auswahl (bei Partition: die Platte dazu)
parent_disk() {
    local dev="$1" pk
    if [[ "$(dev_type "$dev")" == "part" ]]; then
        pk="$(lsblk -dno PKNAME "$dev" | head -n1)"
        echo "/dev/${pk}"
    else
        echo "$dev"
    fi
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
    parts="$(lsblk -lnpo NAME,TYPE,FSTYPE "$dev" | awk '$2=="part" && $3!="" {print $1}')"
    n="$(grep -c . <<<"$parts" || true)"
    (( n == 1 )) || die "Auf $dev gibt es $n Partitionen mit Dateisystem. Bitte die gewünschte Partition auswählen oder die Platte formatieren."
    echo "$parts"
}

part_of() { [[ "$1" =~ [0-9]$ ]] && echo "${1}p1" || echo "${1}1"; }

# Löschen + formatieren der Platte, zu der die Auswahl gehört.
format_disk() {
    local value="$1" confirm="$2" fs="$3" label="$4"
    local dev info child_info part uuid serial

    [[ "$confirm" == "ERASE" ]] || die "Zum Löschen muss im Feld 'Bestätigung' genau ERASE stehen."
    dev="$(selected_device "$value")"
    [[ "$(dev_type "$dev")" == "part" ]] \
        && die "$dev ist eine Partition. Zum Löschen und Formatieren die ganze Platte auswählen."

    info="$(lsblk -J -d -p -o NAME,TYPE,TRAN,SERIAL,SIZE,MODEL "$dev" | jq -c '.blockdevices[0]')" \
        || die "$dev lässt sich nicht lesen."
    [[ "$(dev_type "$dev")" == "disk" ]] || die "$dev ist keine Platte."
    if [[ "$(jq -r '.tran // ""' <<<"$info")" != "usb" && "${BORG_SERVER_TEST_ALLOW_NON_USB:-}" != "1" ]]; then
        die "$dev hängt nicht per USB. Abbruch aus Sicherheitsgründen."
    fi
    serial="$(jq -r '.serial // ""' <<<"$info")"

    child_info="$(lsblk -J -p -o NAME,LABEL,UUID,MOUNTPOINTS "$dev")"
    if jq -e '[.. | objects | select((.label? // "") | test("^hassos"))] | length > 0' <<<"$child_info" >/dev/null; then
        die "$dev enthält Home-Assistant-OS-Partitionen. Abbruch."
    fi
    if jq -e '[.. | objects | .mountpoints? // [] | .[] | select(. != null)] | length > 0' <<<"$child_info" >/dev/null; then
        die "Partitionen von $dev sind eingehängt. Abbruch."
    fi

    # Schutz gegen erneutes Löschen, falls das Zurücksetzen der Optionen
    # fehlgeschlagen ist: dieselbe Platte wurde schon von uns formatiert.
    if [[ -f "$MARKER" ]]; then
        uuid="$(jq -r '.uuid' "$MARKER")"
        if jq -e --arg u "$uuid" '[.. | objects | select(.uuid? == $u)] | length > 0' <<<"$child_info" >/dev/null; then
            warn "$dev wurde bereits formatiert (UUID $uuid). Es wird NICHT erneut gelöscht."
            warn "Bitte 'Löschen und formatieren' in der Konfiguration ausschalten."
            return 0
        fi
    fi

    log "LÖSCHE $dev ($(jq -r '"\(.size) \(.model // "") SERIAL \(.serial // "-")"' <<<"$info")) ..."
    while IFS= read -r p; do
        if [[ "$p" != "$dev" ]]; then wipefs -a -q "$p" 2>/dev/null || true; fi
    done < <(lsblk -lnpo NAME "$dev")
    wipefs -a -q "$dev"
    sgdisk --zap-all "$dev" >/dev/null
    sgdisk -n 1:0:0 -t 1:8300 -c "1:${label}" "$dev" >/dev/null
    blockdev --rereadpt "$dev" 2>/dev/null || true
    # Falls der Kernel die neue Tabelle nicht selbst übernimmt
    partx -a "$dev" 2>/dev/null || partx -u "$dev" 2>/dev/null || true

    part="$(part_of "$dev")"
    for _ in $(seq 1 20); do
        ensure_node "$part" && break
        sleep 1
    done
    [[ -b "$part" ]] || die "Partition $part erscheint nicht."

    log "Lege $fs mit Label '$label' auf $part an ..."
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

mount_disk() {
    local value="$1" extra_opts="$2" sel src fstype rc opts

    sel="$(selected_device "$value")"
    src="$(mount_source "$sel")"
    ensure_node "$src" || die "Gerätedatei $src fehlt."
    fstype="$(blkid -o value -s TYPE "$src" 2>/dev/null || true)"
    [[ -n "$fstype" ]] || die "Auf $src ist kein Dateisystem. Platte formatieren (siehe Doku)."

    case "$fstype" in
        ext4)
            log "Prüfe ext4 auf $src ..."
            rc=0
            e2fsck -p "$src" || rc=$?
            # 0 = sauber, 1 = repariert; ab 4 kritisch
            (( rc < 4 )) || die "e2fsck meldet Fehler (Code $rc). Bitte Platte manuell prüfen."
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
