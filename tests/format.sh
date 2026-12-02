#!/bin/bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Plattenübersicht (nur lesend) und Formatieren über die API, für jedes
# Dateisystem. Loop-Devices statt USB-Platten (BORG_SERVER_TEST_ALLOW_LOOP=1).
set -euo pipefail
FILESYSTEMS="${FILESYSTEMS:-ext4 xfs btrfs}"
work="$(mktemp -d)"
srv="fmt-$$"
loop=""; sysloop=""
# shellcheck source=lib.sh
source "$(dirname "$0")/lib.sh"

cleanup() {
    docker rm -f "$srv" >/dev/null 2>&1 || true
    for l in "$loop" "$sysloop"; do [[ -n "$l" ]] && losetup -d "$l" 2>/dev/null || true; done
    rm -rf "$work"
}
trap cleanup EXIT
sg() { docker run --rm --privileged -v /dev:/dev --entrypoint sgdisk "$TAG" "$@" >/dev/null; }
run() {
    start_srv "$(jq -n --arg d "$1" '{disk: $d, hdd_idle_minutes: 0, maintenance_time: "05:00"}')" \
        --privileged -v /dev:/dev -e BORG_SERVER_TEST_ALLOW_LOOP=1
    sleep 1
}
disk_json() { api GET disks | jq --arg n "$(basename "$1")" '.disks[] | select(.name==$n)'; }
hash() { sha256sum "$1" | cut -d' ' -f1; }

mkdir -p "$work/data"
truncate -s 1G "$work/disk.img"
loop="$(losetup -fP --show "$work/disk.img")"
mkfs.ext4 -q -L altdaten "$loop"
m="$(mktemp -d)"; mount "$loop" "$m"; mkdir -p "$m/Fotos" "$m/Filme"; head -c 20M /dev/urandom >"$m/Fotos/bild.raw"; umount "$m"; rmdir "$m"

truncate -s 300M "$work/sys.img"
sysloop="$(losetup -fP --show "$work/sys.img")"
sg -n 1:0:0 -c 1:hassos-data "$sysloop"; partx -a "$sysloop" 2>/dev/null || true
mkfs.ext4 -q -L hassos-data "${sysloop}p1"
h_sys="$(hash "$work/sys.img")"

overview_shows_selected_disk_content_and_hides_system_disk() {
    run "$loop"
    d="$(disk_json "$loop")"
    [[ "$(jq -r .selected <<<"$d")" == "true" && "$(jq -r .fs.type <<<"$d")" == "ext4" ]] || fail "Übersicht gewählte Platte: $d"
    [[ "$(jq -r '.fs.content.top | join(" ")' <<<"$d")" == *"Fotos/"* ]] || fail "Inhalt fehlt"
    s="$(disk_json "$sysloop")"
    [[ "$(jq -r .system <<<"$s")" == "true" && "$(jq -r '.partitions | length' <<<"$s")" == "0" ]] || fail "Systemplatte: $s"
    [[ "$(hash "$work/sys.img")" == "$h_sys" ]] || fail "Systemplatte verändert"
    pass "Übersicht: Inhalt und Belegung der gewählten Platte, Systemplatte erkannt"
}

wrong_confirmation_or_filesystem_is_rejected() {
    api POST format '{"confirm":"falsch","filesystem":"ext4"}' >/dev/null
    [[ "$(http_status)" == "400" ]] || fail "falsche Bestätigung angenommen"
    api POST format "$(jq -n --arg n "$(basename "$loop")" '{confirm:$n, filesystem:"ntfs"}')" >/dev/null
    [[ "$(http_status)" == "400" ]] || fail "ntfs angenommen"
    [[ "$(docker exec "$srv" cat /backup-disk/Fotos/bild.raw | wc -c)" == "20971520" ]] || fail "Daten verändert"
    pass "falsche Bestätigung und Dateisystem abgelehnt, nichts verändert"
}

each_filesystem_formats_and_mounts_with_sshd() {
    for fs in $FILESYSTEMS; do
        id="$(api POST format "$(jq -n --arg n "$(basename "$loop")" --arg f "$fs" '{confirm:$n, filesystem:$f, label:"borgbackup"}')" | jq -r .id)"
        [[ "$(wait_job "$id")" == "ok" ]] || fail "$fs: $(job_message "$id")"
        [[ "$(blkid -o value -s TYPE "$loop")" == "$fs" && "$(blkid -o value -s LABEL "$loop")" == "borgbackup" ]] || fail "$fs: nicht formatiert"
        st="$(api GET state)"
        [[ "$(jq -r .server.mounted <<<"$st")" == "true" && "$(jq -r .server.sshd <<<"$st")" == "true" ]] || fail "$fs: nicht eingehängt/sshd"
        [[ "$(docker exec "$srv" ls /backup-disk)" != *Fotos* ]] || fail "$fs: alte Daten noch da"
        [[ "$(hash "$work/sys.img")" == "$h_sys" ]] || fail "Systemplatte verändert"
        pass "$fs: über die API formatiert, eingehängt, sshd läuft"
    done
}

disk_mounted_by_host_too_is_mounted_without_fsck_and_not_formatted() {
    docker rm -f "$srv" >/dev/null
    mkfs.ext4 -q -F -L borgbackup "$loop"
    hostmnt="$(mktemp -d)"; mount "$loop" "$hostmnt"; echo ha > "$hostmnt/ha-backup.tar"
    run "$loop"
    [[ "$(api GET state | jq -r .server.mounted)" == "true" ]] || { umount "$hostmnt"; fail "bei Host-Mount nicht eingehängt"; }
    [[ "$(srvlog)" == *"Prüfung übersprungen"* ]] || { umount "$hostmnt"; fail "fsck nicht übersprungen"; }
    [[ "$(docker exec "$srv" cat /backup-disk/ha-backup.tar)" == "ha" ]] || { umount "$hostmnt"; fail "Host-Daten nicht sichtbar"; }
    id="$(api POST format "$(jq -n --arg n "$(basename "$loop")" '{confirm:$n, filesystem:"ext4"}')" | jq -r .id)"
    st="$(wait_job "$id")"; msg="$(job_message "$id")"
    [[ -f "$hostmnt/ha-backup.tar" ]] || { umount "$hostmnt"; fail "Formatieren trotz Host-Mount"; }
    docker rm -f "$srv" >/dev/null; umount "$hostmnt"; rmdir "$hostmnt"
    [[ "$st" == "fehler" && "$msg" == *"verwendet"* ]] || fail "Formatieren nicht verweigert: $st $msg"
    pass "vom Host mit eingehängt (HA-Backup-Speicher): App hängt ein ohne fsck, Formatieren verweigert"
}

system_disk_is_neither_mounted_nor_formatted() {
    run "$sysloop"
    [[ "$(api GET state | jq -r .server.disk_error)" == *"Systemplatte"* ]] || fail "Systemplatte eingehängt"
    id="$(api POST format "$(jq -n --arg n "$(basename "$sysloop")" '{confirm:$n, filesystem:"ext4", unchecked:true}')" | jq -r .id)"
    [[ "$(wait_job "$id")" == "fehler" && "$(job_message "$id")" == *"Systemplatte"* ]] || fail "Systemplatte formatierbar"
    [[ "$(hash "$work/sys.img")" == "$h_sys" ]] || fail "Systemplatte verändert"
    pass "Systemplatte: Einhängen und Formatieren abgelehnt, unverändert"
}

partition_is_mounted_but_not_formatted() {
    docker rm -f "$srv" >/dev/null
    sg -Z "$loop"; sg -n 1:0:0 "$loop"; partx -a "$loop" 2>/dev/null || partx -u "$loop" 2>/dev/null || true
    mkfs.ext4 -q -L teil "${loop}p1"
    run "${loop}p1"
    [[ "$(api GET state | jq -r .server.mounted)" == "true" ]] || fail "Partition nicht eingehängt"
    id="$(api POST format "$(jq -n --arg n "$(basename "${loop}p1")" '{confirm:$n, filesystem:"ext4"}')" | jq -r .id)"
    [[ "$(wait_job "$id")" == "fehler" && "$(job_message "$id")" == *"Partition"* ]] || fail "Partition formatierbar"
    [[ "$(blkid -o value -s LABEL "${loop}p1")" == "teil" ]] || fail "Partition verändert"
    [[ "$(api GET state | jq -r .server.mounted)" == "true" ]] || fail "nach abgelehntem Formatieren nicht wieder eingehängt"
    pass "Partition: wird eingehängt, Formatieren abgelehnt, danach wieder eingehängt"
}

overview_shows_selected_disk_content_and_hides_system_disk
wrong_confirmation_or_filesystem_is_rejected
each_filesystem_formats_and_mounts_with_sshd
disk_mounted_by_host_too_is_mounted_without_fsck_and_not_formatted
system_disk_is_neither_mounted_nor_formatted
partition_is_mounted_but_not_formatted

echo "Alle Format-Tests bestanden."
