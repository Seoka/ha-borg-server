#!/bin/bash
# Zeigt im Log, was auf den Platten liegt: Modell, Größe, Partitionen,
# Dateisystem, Belegung und die obersten Ordner. Hängt dafür jedes
# Dateisystem kurz NUR LESEND ein (ohne Journal-Replay) und wieder aus.
# Die Systemplatte von Home Assistant wird übersprungen.
#   inspect.sh all          alle Platten außer der Systemplatte
#   inspect.sh <gerät>      nur die Platte zu diesem Gerät
set -uo pipefail
# shellcheck source=common.sh
source "$(dirname "$0")/common.sh"

MNT="/mnt/inspect"

human() { numfmt --to=iec --suffix=B --format='%.1f' "$1" 2>/dev/null || echo "${1}B"; }

ro_opts() {
    case "$1" in
        ext2|ext3|ext4) echo "ro,noload" ;;
        xfs)            echo "ro,norecovery" ;;
        btrfs)          echo "ro,rescue=nologreplay" ;;
        *)              echo "ro" ;;
    esac
}

inspect_fs() {
    local part="$1" fs="$2" opts total used avail entries n
    mkdir -p "$MNT"
    opts="$(ro_opts "$fs")"
    case "$fs" in ntfs) fs="ntfs3" ;; esac
    if ! mount -t "$fs" -o "$opts" "$part" "$MNT" 2>/dev/null; then
        log "        Inhalt: nicht lesbar (Dateisystem $fs lässt sich hier nicht einhängen)"
        return 0
    fi
    read -r total used avail < <(df -B1 --output=size,used,avail "$MNT" | tail -n1)
    log "        Belegt: $(human "$used") von $(human "$total"), frei $(human "$avail") ($(( total > 0 ? used * 100 / total : 0 ))%)"
    n="$(find "$MNT" -mindepth 1 -maxdepth 1 | wc -l)"
    if (( n == 0 )); then
        log "        Inhalt: leer"
    else
        entries="$(find "$MNT" -mindepth 1 -maxdepth 1 -printf '%f%y\n' 2>/dev/null \
            | sed 's/d$/\//; s/[fl]$//' | sort | head -n 20 | paste -sd ' ')"
        log "        Oberste Ebene ($n Einträge): $entries$( (( n > 20 )) && echo ' …')"
        if [[ -d "$MNT/repos" ]]; then
            log "        Borg-Repos: $(find "$MNT/repos" -mindepth 1 -maxdepth 1 -type d -printf '%f ' 2>/dev/null)"
        fi
    fi
    umount "$MNT" || warn "Konnte $part nicht wieder aushängen."
}

inspect_disk() {
    local disk="$1" info parts
    info="$(lsblk -J -d -b -p -o NAME,SIZE,TRAN,MODEL,SERIAL "$disk" | jq -c '.blockdevices[0]')"
    log "Platte $disk: $(jq -r '"\(.model // "?") \(.serial // "")"' <<<"$info"), $(human "$(jq -r '.size' <<<"$info")"), Anschluss $(jq -r '.tran // "?"' <<<"$info")"
    if ! can_read "$disk"; then
        log "    NICHT LESBAR (kein Zugriff, nicht ausgewählt oder Schutzmodus), Inhalt unbekannt"
        return 0
    fi
    if sgdisk -p "$disk" 2>/dev/null | awk '/^Number/{f=1;next} f' | grep -q .; then
        sgdisk -p "$disk" 2>/dev/null | awk '/^Number/{f=1;next} f {printf "    Partitionstabelle: Nr %s, Start %s, Ende %s, Typ %s, Name %s\n", $1, $2, $3, $6, $7}' \
            | while IFS= read -r l; do log "$l"; done
    fi

    # Dateisystem direkt auf der Platte?
    local fs
    fs="$(blkid -o value -s TYPE "$disk" 2>/dev/null || true)"
    if [[ -n "$fs" ]]; then
        log "    ohne Partitionstabelle: $fs, Label '$(blkid -o value -s LABEL "$disk" 2>/dev/null)'"
        inspect_fs "$disk" "$fs"
        return 0
    fi

    parts="$(lsblk -lnbpo NAME,TYPE,SIZE "$disk" | awk '$2=="part" {print $1, $3}')"
    if [[ -z "$parts" ]]; then
        log "    keine Partitionen, kein Dateisystem (leer)"
        return 0
    fi
    while read -r part size; do
        ensure_node "$part" || true
        if ! can_read "$part"; then
            log "    $part: $(human "$size"), NICHT LESBAR (kein Zugriff), Inhalt unbekannt"
            continue
        fi
        fs="$(blkid -o value -s TYPE "$part" 2>/dev/null || true)"
        log "    $part: $(human "$size"), ${fs:-kein Dateisystem}, Label '$(blkid -o value -s LABEL "$part" 2>/dev/null)'"
        [[ -n "$fs" ]] && inspect_fs "$part" "$fs"
    done <<<"$parts"
}

case "${1:-all}" in
    all)
        found=0
        while read -r disk; do
            if ! can_read "$disk"; then
                log "Platte $disk: nicht lesbar (nicht ausgewählt oder Schutzmodus), übersprungen."
                continue
            fi
            if is_system_disk "$disk"; then
                log "Platte $disk ist die Home-Assistant-Systemplatte, übersprungen."
                continue
            fi
            inspect_disk "$disk"
            found=1
        done < <(lsblk -dnbpo NAME,TYPE,SIZE | awk -v loop="${BORG_SERVER_TEST_ALLOW_LOOP:-}" \
            '($2=="disk" || (loop=="1" && $2=="loop")) && $3 > 0 && $1 !~ /zram/ {print $1}')
        (( found )) || log "Keine weiteren Platten gefunden."
        ;;
    *)
        dev="$(resolve_device "$1")" || die "Gerät '$1' nicht gefunden."
        ensure_node "$dev" || true
        inspect_disk "$(parent_disk "$dev")"
        ;;
esac
