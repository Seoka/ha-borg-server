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

part_of() { [[ "$1" =~ [0-9]$ ]] && echo "${1}p1" || echo "${1}1"; }

# format_erase + format_confirm == "ERASE" löscht die gewählte USB-Platte
# und legt eine ext4-Partition mit disk_label an.
format_disk() {
    local value="$1" confirm="$2" label="$3" marker="${STATE_DIR}/formatted.json"
    local dev info serial child_info part uuid

    [[ "$confirm" == "ERASE" ]] || die "Zum Löschen muss im Feld 'Bestätigung' genau ERASE stehen."
    [[ -n "$value" ]] || die "Keine Platte im Feld 'Platte' ausgewählt."
    dev="$(resolve_device "$value")" || die "Ausgewählte Platte '$value' nicht gefunden."
    [[ -e "$dev" && ! -b "$dev" ]] && die "$dev ist kein Blockgerät."
    ensure_node "$dev" || die "Gerätedatei $dev fehlt."
    info="$(lsblk -J -d -p -o NAME,TYPE,TRAN,SERIAL,SIZE,MODEL "$dev" | jq -c '.blockdevices[0]')" \
        || die "$dev lässt sich nicht lesen."
    local type
    type="$(jq -r '.type' <<<"$info")"
    [[ "$type" == "loop" && "${BORG_SERVER_TEST_ALLOW_NON_USB:-}" == "1" ]] && type="disk"
    [[ "$type" == "disk" ]] \
        || die "$dev ist keine ganze Platte (Partition gewählt?). Bitte die Platte selbst auswählen."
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
    if [[ -f "$marker" ]]; then
        uuid="$(jq -r '.uuid' "$marker")"
        if jq -e --arg u "$uuid" --arg l "$label" \
            '[.. | objects | select(.uuid? == $u and .label? == $l)] | length > 0' <<<"$child_info" >/dev/null; then
            warn "$dev wurde bereits formatiert (UUID $uuid). Es wird NICHT erneut gelöscht."
            warn "Bitte 'Löschen und formatieren' in der Konfiguration ausschalten."
            return 0
        fi
    fi

    log "LÖSCHE $dev ($(jq -r '"\(.size) \(.model // "") SERIAL \(.serial // "-")"' <<<"$info")) ..."
    while IFS= read -r p; do
        [[ "$p" != "$dev" ]] && wipefs -a -q "$p" 2>/dev/null || true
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

    mkfs.ext4 -q -F -L "$label" -m 0 -T largefile "$part"
    uuid="$(blkid -o value -s UUID "$part")"
    mkdir -p "$STATE_DIR"
    jq -n --arg u "$uuid" --arg s "$serial" --arg t "$(date -Iseconds)" \
        '{uuid: $u, serial: $s, formatted_at: $t}' >"$marker"
    log "Platte formatiert: $part, ext4, Label '$label', UUID $uuid."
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
    format)     format_disk "$2" "$3" "$4" ;;
    mount)      mount_disk "$2" ;;
    spindown)   set_spindown "$2" "$3" ;;
    umount)     umount_disk ;;
    *)          die "Aufruf: disk.sh list|format|mount|spindown|umount" ;;
esac
