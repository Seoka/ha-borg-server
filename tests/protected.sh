#!/bin/bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Simuliert den HA-Schutzmodus: Container NICHT privilegiert, nur das
# ausgewählte Gerät (ganze Platte) ist per cgroup freigegeben, die
# Partitionen nicht. Erwartung: unbekannter Inhalt wird nur mit ausdrücklicher
# Bestätigung gelöscht, die Systemplatte nie.
set -euo pipefail
work="$(mktemp -d)"
srv="prot-$$"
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
hash() { sha256sum "$1" | cut -d' ' -f1; }
run_with_only_this_device_like_protection_mode() {
    start_srv "$(jq -n --arg d "$1" '{disk: $d, hdd_idle_minutes: 0, maintenance_time: "05:00"}')" \
        --cap-add SYS_ADMIN --cap-add SYS_RAWIO --security-opt apparmor=unconfined \
        --device "$1" -v /sys:/sys:ro -e BORG_SERVER_TEST_ALLOW_LOOP=1
    sleep 1
}
fmt() { api POST format "$(jq -n --arg n "$(basename "$1")" --argjson u "$2" '{confirm:$n, filesystem:"ext4", unchecked:$u}')" | jq -r .id; }

mkdir -p "$work/data"
truncate -s 600M "$work/disk.img"
loop="$(losetup -fP --show "$work/disk.img")"
sg -n 1:0:0 -c 1:Daten "$loop"; partx -a "$loop" 2>/dev/null || true
mkfs.ext4 -q -L wichtig "${loop}p1"
truncate -s 300M "$work/sys.img"
sysloop="$(losetup -fP --show "$work/sys.img")"
sg -n 1:0:0 -c 1:hassos-data "$sysloop"; partx -a "$sysloop" 2>/dev/null || true
mkfs.ext4 -q "${sysloop}p1"
h_disk="$(hash "$work/disk.img")"; h_sys="$(hash "$work/sys.img")"

run_with_only_this_device_like_protection_mode "$loop"
p="$(api GET disks | jq --arg n "$(basename "$loop")" '.disks[] | select(.name==$n) | .partitions[0]')"
[[ "$(jq -r .readable <<<"$p")" == "false" && "$(jq -r .gpt_name <<<"$p")" == "Daten" ]] || fail "Partition: $p"
[[ "$(api GET state | jq -r .server.mounted)" == "false" ]] || fail "unlesbare Partition eingehängt"
pass "Schutzmodus: Partition als nicht lesbar gemeldet (Name aus der Tabelle), nicht eingehängt"

id="$(fmt "$loop" false)"
[[ "$(wait_job "$id")" == "fehler" && "$(job_message "$id")" == *"NICHT gelöscht"* ]] || fail "ohne Bestätigung gelöscht: $(job_message "$id")"
[[ "$(hash "$work/disk.img")" == "$h_disk" ]] || fail "Platte verändert"
pass "Schutzmodus: ohne ausdrückliche Bestätigung nichts gelöscht"

id="$(fmt "$loop" true)"
[[ "$(wait_job "$id")" == "ok" ]] || fail "Formatieren: $(job_message "$id")"
[[ "$(blkid -o value -s TYPE "$loop")" == "ext4" && "$(blkid -o value -s LABEL "$loop")" == "borgbackup" ]] || fail "nicht direkt auf der Platte"
st="$(api GET state)"
[[ "$(jq -r .server.mounted <<<"$st")" == "true" && "$(jq -r .server.sshd <<<"$st")" == "true" ]] || fail "nicht eingehängt"
pass "Schutzmodus: mit Bestätigung ext4 auf der ganzen Platte, eingehängt, sshd läuft"

run_with_only_this_device_like_protection_mode "$sysloop"
id="$(fmt "$sysloop" true)"
[[ "$(wait_job "$id")" == "fehler" && "$(job_message "$id")" == *"Systemplatte"* ]] || fail "Systemplatte: $(job_message "$id")"
[[ "$(hash "$work/sys.img")" == "$h_sys" ]] || fail "Systemplatte verändert"
pass "Schutzmodus: Systemplatte über GPT-Namen erkannt, nichts gelöscht"

echo "Alle Schutzmodus-Tests bestanden."
