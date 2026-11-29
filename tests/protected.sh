#!/bin/bash
# Simuliert den HA-Schutzmodus: Container NICHT privilegiert, nur das
# ausgewählte Gerät (ganze Platte) ist per cgroup freigegeben, die
# Partitionen nicht. Erwartung: nichts wird gelöscht, die Systemplatte wird
# auch ohne lesbare Partitionen erkannt.
set -euo pipefail
TAG="${TAG:-borg-server:test}"
work="$(mktemp -d)"
loop=""; sysloop=""
name="prot-$$"

cleanup() {
    docker rm -f "$name" >/dev/null 2>&1 || true
    for l in "$loop" "$sysloop"; do [[ -n "$l" ]] && losetup -d "$l" 2>/dev/null || true; done
    rm -rf "$work"
}
trap cleanup EXIT
pass() { echo "OK   $*"; }
fail() { echo "FAIL $*"; docker logs "$name" 2>&1 | tail -30; exit 1; }
logs() { docker logs "$name" 2>&1 || true; }
sg() { docker run --rm --privileged -v /dev:/dev --entrypoint sgdisk "$TAG" "$@" >/dev/null; }

# Backup-Platte mit GPT, Partition mit Daten
truncate -s 600M "$work/disk.img"
loop="$(losetup -fP --show "$work/disk.img")"
sg -n 1:0:0 -c 1:Daten "$loop"; partx -a "$loop" 2>/dev/null || true
mkfs.ext4 -q -L wichtig "${loop}p1"
m="$(mktemp -d)"; mount "${loop}p1" "$m"; echo daten >"$m/datei"; umount "$m"; rmdir "$m"

# "Systemplatte": GPT-Partitionsname hassos-data
truncate -s 300M "$work/sys.img"
sysloop="$(losetup -fP --show "$work/sys.img")"
sg -n 1:0:0 -c 1:hassos-data "$sysloop"; partx -a "$sysloop" 2>/dev/null || true
mkfs.ext4 -q "${sysloop}p1"

hash() { sha256sum "$1" | cut -d' ' -f1; }
h_disk="$(hash "$work/disk.img")"; h_sys="$(hash "$work/sys.img")"

mkdir -p "$work/data"
run() {   # run <gerät> [bestätigung] : nur dieses Gerät freigeben, wie der Supervisor im Schutzmodus
    jq -n --arg d "$1" --arg c "${2:-ERASE}" '{disk: $d, filesystem: "ext4", label: "borgbackup",
        format_erase: true, format_confirm: $c, hdd_idle_minutes: 0,
        maintenance_time: "05:00", clients: []}' >"$work/data/options.json"
    docker rm -f "$name" >/dev/null 2>&1 || true
    docker run -d --name "$name" --cap-add SYS_ADMIN --cap-add SYS_RAWIO \
        --security-opt apparmor=unconfined --device "$1" -v /sys:/sys:ro \
        -v "$work/data:/data" -e BORG_SERVER_TEST_ALLOW_LOOP=1 "$TAG" >/dev/null
    for _ in $(seq 1 20); do
        [[ "$(docker inspect -f '{{.State.Running}}' "$name")" == "true" ]] || break
        sleep 1
    done
}

run "$loop"
[[ "$(logs)" == *"NICHT LESBAR"* ]] || fail "Inspektion meldet unlesbare Partition nicht"
[[ "$(logs)" == *"Es wird NICHT gelöscht"* ]] || fail "Löschen trotz unlesbarer Partition"
[[ "$(hash "$work/disk.img")" == "$h_disk" ]] || fail "Backup-Platte wurde verändert"
pass "Schutzmodus: Partition unlesbar -> Inhalt als unbekannt gemeldet, nichts gelöscht"

run "$sysloop"
[[ "$(logs)" == *"Systemplatte"* ]] || fail "Systemplatte im Schutzmodus nicht erkannt"
[[ "$(hash "$work/sys.img")" == "$h_sys" ]] || fail "Systemplatte wurde verändert"
pass "Schutzmodus: Systemplatte über GPT-Namen erkannt, nichts gelöscht"

run "$loop" "ERASE UNGEPRUEFT"
for _ in $(seq 1 30); do [[ "$(logs)" == *"sshd läuft"* ]] && break; sleep 1; done
[[ "$(logs)" == *"ausdrücklich bestätigt"* ]] || fail "Bestätigung für ungeprüftes Löschen nicht geloggt"
[[ "$(blkid -o value -s TYPE "$loop")" == "ext4" && "$(blkid -o value -s LABEL "$loop")" == "borgbackup" ]] \
    || fail "nicht direkt auf der Platte formatiert"
[[ "$(logs)" == *"sshd läuft"* ]] || fail "im Schutzmodus nach dem Formatieren nicht eingehängt"
pass "Schutzmodus + 'ERASE UNGEPRUEFT': ext4 auf ganzer Platte, eingehängt, sshd läuft"

echo "Alle Schutzmodus-Tests bestanden."
