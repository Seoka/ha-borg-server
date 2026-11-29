#!/bin/bash
# Test für Platten-Auswahl, Löschen + Formatieren und Dateisystemwahl.
# Loop-Device statt USB-Platte, daher BORG_SERVER_TEST_ALLOW_LOOP=1.
# FILESYSTEMS="ext4 xfs btrfs" (Standard) legt fest, welche getestet werden.
set -euo pipefail
TAG="${TAG:-borg-server:test}"
FILESYSTEMS="${FILESYSTEMS:-ext4 xfs btrfs}"
work="$(mktemp -d)"
loop=""
sysloop=""
name="fmt-$$"

cleanup() {
    docker rm -f "$name" >/dev/null 2>&1 || true
    [[ -n "$loop" ]] && losetup -d "$loop" 2>/dev/null || true
    [[ -n "$sysloop" ]] && losetup -d "$sysloop" 2>/dev/null || true
    rm -rf "$work"
}
trap cleanup EXIT

pass() { echo "OK   $*"; }
fail() { echo "FAIL $*"; docker logs "$name" 2>&1 | tail -30; exit 1; }

truncate -s 1G "$work/disk.img"
loop="$(losetup -fP --show "$work/disk.img")"
mkdir -p "$work/data"

# opts <disk> <fs> <erase> <confirm>
opts() {
    jq -n --arg d "$1" --arg f "$2" --argjson e "$3" --arg c "$4" '{
      disk: $d, filesystem: $f, label: "borgbackup",
      format_erase: $e, format_confirm: $c, hdd_idle_minutes: 0,
      maintenance_time: "05:00", clients: []
    }' >"$work/data/options.json"
}
start() {
    docker rm -f "$name" >/dev/null 2>&1 || true
    docker run -d --name "$name" --privileged -v /dev:/dev -v "$work/data:/data" \
        -e BORG_SERVER_TEST_ALLOW_LOOP=1 "$TAG" >/dev/null
    for _ in $(seq 1 30); do
        [[ "$(docker inspect -f '{{.State.Running}}' "$name")" == "true" ]] || break
        [[ "$(docker logs "$name" 2>&1)" == *"sshd läuft"* ]] && break
        sleep 1
    done
}
logs() { docker logs "$name" 2>&1 || true; }
running() { [[ "$(logs)" == *"sshd läuft"* ]]; }

# 0. Inhalt wird immer angezeigt (nur lesend), Systemplatte übersprungen; ohne Platte Abbruch
mkfs.ext4 -q -L altdaten "$loop"
mnt="$(mktemp -d)"; mount "$loop" "$mnt"
mkdir -p "$mnt/Fotos" "$mnt/Filme"; head -c 20M /dev/urandom >"$mnt/Fotos/bild.raw"; umount "$mnt"; rmdir "$mnt"
truncate -s 300M "$work/sys.img"
sysloop="$(losetup -fP --show "$work/sys.img")"
docker run --rm --privileged -v /dev:/dev --entrypoint sgdisk "$TAG" -n 1:0:0 "$sysloop" >/dev/null
partx -a "$sysloop" 2>/dev/null || true
mkfs.ext4 -q -L hassos-data "${sysloop}p1"
before="$(sha256sum "$work/disk.img" | cut -d' ' -f1)"
jq -n '{filesystem: "ext4", label: "borgbackup", format_erase: false, format_confirm: "",
        hdd_idle_minutes: 0, maintenance_time: "05:00", clients: []}' >"$work/data/options.json"
start
sleep 2
l="$(logs)"
[[ "$l" == *"Keine Platte gewählt"* ]] || fail "Inspektion ohne Platte fehlt"
[[ "$l" == *"Fotos/"* && "$l" == *"Filme/"* ]] || fail "Inhalt nicht angezeigt"
[[ "$l" == *"Belegt:"* ]] || fail "Belegung nicht angezeigt"
[[ "$l" == *"$sysloop ist die Home-Assistant-Systemplatte"* ]] || fail "Systemplatte nicht übersprungen"
[[ "$(sha256sum "$work/disk.img" | cut -d' ' -f1)" == "$before" ]] || fail "Inspektion hat die Platte verändert"
pass "Inhalt + Belegung angezeigt, nichts verändert, Systemplatte übersprungen, ohne Platte Abbruch"

# 0b. Systemplatte: weder einhängen noch formatieren
opts "$sysloop" ext4 true "ERASE"
start
[[ "$(logs)" == *"Systemplatte. Abbruch"* ]] || fail "Systemplatte formatierbar"
opts "${sysloop}p1" ext4 false ""
start
[[ "$(logs)" == *"liegt auf der Home-Assistant-Systemplatte"* ]] || fail "Systemplatte einhängbar"
[[ "$(blkid -o value -s LABEL "${sysloop}p1")" == "hassos-data" ]] || fail "Systemplatte verändert"
pass "Systemplatte: Formatieren und Einhängen abgelehnt"

# 1. Platte mit Dateisystem direkt auf der Platte: einhängen ohne Formatieren
opts "$loop" ext4 false ""
start
running || fail "Platte ohne Partitionstabelle nicht eingehängt"
docker exec "$name" sh -c 'echo alt > /backup-disk/altdatei'
pass "Platte gewählt, Dateisystem direkt auf der Platte eingehängt"

# 2. Falsche Bestätigung: nichts passiert
opts "$loop" ext4 true "ja"
start
[[ "$(logs)" == *"genau ERASE"* ]] || fail "falsche Bestätigung nicht abgelehnt"
[[ "$(logs)" == *"nur lesend geprüft"* && "$(logs)" == *"Fotos/"* ]] || fail "Inhalt vor dem Löschen nicht angezeigt"
[[ "$(blkid -o value -s LABEL "$loop")" == "altdaten" ]] || fail "Platte trotzdem verändert"
pass "falsche Bestätigung: Abbruch, Platte unverändert"

# 3. Kein Blockgerät
opts "/dev/zero" ext4 false ""
start
[[ "$(logs)" == *"kein Blockgerät"* ]] || fail "falsches Gerät akzeptiert"
pass "kein Blockgerät: Abbruch"

# 4. Jedes Dateisystem: löschen, formatieren, einhängen, Neustart ohne zweites Löschen
for fs in $FILESYSTEMS; do
    rm -f "$work/data/state/formatted.json"
    opts "$loop" "$fs" true "ERASE"
    start
    [[ "$(logs)" == *"Platte formatiert"* ]] || fail "$fs: nicht formatiert"
    running || fail "$fs: nach dem Formatieren nicht weitergelaufen"
    part="$loop"
    [[ "$(lsblk -lnpo NAME,TYPE "$loop" | awk '$2=="part"' | wc -l)" == "0" ]] || fail "$fs: Partitionstabelle übrig"
    [[ "$(blkid -o value -s TYPE "$part")" == "$fs" ]] || fail "$fs: falsches Dateisystem"
    [[ "$(blkid -o value -s LABEL "$part")" == "borgbackup" ]] || fail "$fs: Label falsch"
    docker exec "$name" sh -c "mountpoint -q /backup-disk && echo $fs > /backup-disk/marker"

    docker stop -t 20 "$name" >/dev/null
    start
    [[ "$(logs)" == *"NICHT erneut gelöscht"* ]] || fail "$fs: Schutz gegen zweites Löschen fehlt"
    [[ "$(docker exec "$name" cat /backup-disk/marker)" == "$fs" ]] || fail "$fs: Daten nach Neustart weg"
    pass "$fs: gelöscht, direkt auf der Platte formatiert, eingehängt; Neustart löscht nicht erneut"
done

# 5. Partition direkt gewählt: einhängen ja, formatieren nein
docker rm -f "$name" >/dev/null 2>&1 || true
docker run --rm --privileged -v /dev:/dev --entrypoint sh "$TAG" -c "wipefs -aq $loop; sgdisk -n 1:0:0 $loop >/dev/null"
partx -a "$loop" 2>/dev/null || partx -u "$loop" 2>/dev/null || true
mkfs.ext4 -q -L teil "${loop}p1"
opts "${loop}p1" ext4 false ""
start
running || fail "Partition nicht eingehängt"
pass "Partition gewählt: wird eingehängt"

opts "${loop}p1" ext4 true "ERASE"
rm -f "$work/data/state/formatted.json"
start
[[ "$(logs)" == *"ist eine Partition"* ]] || fail "Formatieren über Partition akzeptiert"
pass "Partition gewählt + Löschen: Abbruch, ganze Platte nötig"

echo "Alle Format-Tests bestanden."
