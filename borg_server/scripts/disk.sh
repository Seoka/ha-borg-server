#!/bin/bash
# Platte finden, optional einmalig initialisieren, prüfen, einhängen.
set -euo pipefail
# shellcheck source=common.sh
source "$(dirname "$0")/common.sh"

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
    log "Gefundene Datenträger (für initialize_disk wird SERIAL gebraucht):"
    lsblk -o NAME,SIZE,TYPE,TRAN,FSTYPE,LABEL,SERIAL,MODEL 2>/dev/null | sed 's/^/    /'
}

# initialize_disk = "ERASE <SERIAL>" löscht die USB-Platte mit dieser
# Seriennummer und legt eine ext4-Partition mit disk_label an.
initialize_disk() {
    local request="$1" label="$2" serial dev matches child_info part

    [[ "$request" =~ ^ERASE\ ([A-Za-z0-9._:-]+)$ ]] \
        || die "initialize_disk muss genau 'ERASE <SERIAL>' lauten."
    serial="${BASH_REMATCH[1]}"

    matches="$(lsblk -J -d -p -o NAME,TYPE,TRAN,SERIAL \
        | jq -r --arg s "$serial" '.blockdevices[] | select(.type=="disk" and .serial==$s) | "\(.name) \(.tran // "")"')"
    [[ -n "$matches" ]] || die "Keine Platte mit SERIAL '$serial' gefunden."
    [[ "$(wc -l <<<"$matches")" -eq 1 ]] || die "SERIAL '$serial' ist nicht eindeutig."

    dev="${matches%% *}"
    [[ "${matches##* }" == "usb" ]] || die "$dev hängt nicht per USB. Abbruch aus Sicherheitsgründen."

    child_info="$(lsblk -J -p -o NAME,LABEL,MOUNTPOINTS "$dev")"
    if jq -e --arg l "$label" '[.. | objects | select(.label? == $l)] | length > 0' <<<"$child_info" >/dev/null; then
        warn "$dev hat bereits ein Dateisystem mit Label '$label'. Es wird NICHT gelöscht."
        warn "Bitte initialize_disk wieder leeren."
        return 0
    fi
    if jq -e '[.. | objects | select((.label? // "") | test("^hassos"))] | length > 0' <<<"$child_info" >/dev/null; then
        die "$dev enthält Home-Assistant-OS-Partitionen. Abbruch."
    fi
    if jq -e '[.. | objects | .mountpoints? // [] | .[] | select(. != null)] | length > 0' <<<"$child_info" >/dev/null; then
        die "Partitionen von $dev sind eingehängt. Abbruch."
    fi

    log "Lösche $dev (SERIAL $serial) und lege ext4 mit Label '$label' an ..."
    wipefs -a "$dev"
    sgdisk --zap-all "$dev" >/dev/null
    sgdisk -n 1:0:0 -t 1:8300 -c "1:${label}" "$dev" >/dev/null
    blockdev --rereadpt "$dev" 2>/dev/null || true

    part="${dev}1"
    for _ in $(seq 1 20); do
        ensure_node "$part" && break
        sleep 1
    done
    [[ -b "$part" ]] || die "Partition $part erscheint nicht."

    mkfs.ext4 -q -F -L "$label" -m 0 -T largefile "$part"
    log "Platte initialisiert. initialize_disk jetzt leeren und die App neu starten."
}

mount_disk() {
    local label="$1" dev fstype rc

    dev="$(blkid -L "$label" 2>/dev/null || true)"
    [[ -n "$dev" ]] || die "Kein Dateisystem mit Label '$label' gefunden. Platte angesteckt? Siehe Liste oben."
    ensure_node "$dev" || die "Gerätedatei $dev fehlt."
    fstype="$(blkid -o value -s TYPE "$dev")"

    case "$fstype" in
        ext4)
            log "Prüfe Dateisystem auf $dev ..."
            rc=0
            e2fsck -p "$dev" || rc=$?
            # 0 = sauber, 1 = repariert; alles ab 4 ist kritisch
            (( rc < 4 )) || die "e2fsck meldet Fehler (Code $rc). Bitte Platte manuell prüfen."
            ;;
        xfs|btrfs) ;;
        *) die "Dateisystem '$fstype' wird nicht unterstützt (ext4 empfohlen)." ;;
    esac

    mkdir -p "$MOUNT_POINT"
    mount -t "$fstype" -o noatime,nodev,nosuid "$dev" "$MOUNT_POINT"
    log "$dev ($fstype) eingehängt unter $MOUNT_POINT."

    mkdir -p "$REPO_ROOT" "$BORG_BASE_DIR" "$BORG_CACHE_DIR"
    chown root:root "$REPO_ROOT" && chmod 0755 "$REPO_ROOT"
    chown "$BORG_USER:$BORG_USER" "$BORG_BASE_DIR" "$BORG_CACHE_DIR"
    chmod 0700 "$BORG_BASE_DIR" "$BORG_CACHE_DIR"
}

# Minuten in hdparm -S umrechnen (1..240 = x*5 s, 241..251 = (x-240)*30 min)
set_spindown() {
    local minutes="${1:-0}" label="$2" dev disk value
    (( minutes > 0 )) || return 0
    dev="$(blkid -L "$label")"
    disk="/dev/$(lsblk -no PKNAME "$dev" | head -n1)"
    if (( minutes <= 20 )); then
        value=$(( (minutes * 60 + 4) / 5 ))
    else
        value=$(( 240 + (minutes + 29) / 30 ))
        (( value > 251 )) && value=251
    fi
    if hdparm -S "$value" "$disk" >/dev/null 2>&1; then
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
    list)       list_disks ;;
    initialize) initialize_disk "$2" "$3" ;;
    mount)      mount_disk "$2" ;;
    spindown)   set_spindown "$2" "$3" ;;
    umount)     umount_disk ;;
    *)          die "Aufruf: disk.sh list|initialize|mount|spindown|umount" ;;
esac
