#!/bin/bash
# Test für "Löschen und formatieren" aus der Konfiguration.
# Loop-Device statt USB-Platte, daher BORG_SERVER_TEST_ALLOW_NON_USB=1.
set -euo pipefail
TAG="${TAG:-borg-server:test}"
work="$(mktemp -d)"
loop=""
name="fmt-$$"

cleanup() {
    docker rm -f "$name" >/dev/null 2>&1 || true
    [[ -n "$loop" ]] && losetup -d "$loop" 2>/dev/null || true
    rm -rf "$work"
}
trap cleanup EXIT

pass() { echo "OK   $*"; }
fail() { echo "FAIL $*"; docker logs "$name" 2>&1 | tail -30; exit 1; }

# "Alte" Platte mit fremdem Dateisystem und Daten
truncate -s 1G "$work/disk.img"
loop="$(losetup -fP --show "$work/disk.img")"
mkfs.ext4 -q -L altdaten "$loop"

mkdir -p "$work/data"
opts() {
    jq -n --arg d "$1" --arg c "$2" --argjson e "$3" '{
      disk_label: "borgbackup", hdd_idle_minutes: 0,
      format_disk: $d, format_erase: $e, format_confirm: $c,
      clients: [], maintenance: {time: "05:00", check_weekday: "never",
        keep_daily: 7, keep_weekly: 0, keep_monthly: 0, keep_yearly: 0}
    }' >"$work/data/options.json"
}
start() {
    docker rm -f "$name" >/dev/null 2>&1 || true
    docker run -d --name "$name" --privileged -v /dev:/dev -v "$work/data:/data" \
        -e BORG_SERVER_TEST_ALLOW_NON_USB=1 "$TAG" >/dev/null
    for _ in $(seq 1 30); do
        [[ "$(docker inspect -f '{{.State.Running}}' "$name")" == "true" ]] || break
        [[ "$(docker logs "$name" 2>&1)" == *"sshd läuft"* ]] && break
        sleep 1
    done
}
logs() { docker logs "$name" 2>&1 || true; }

# 1. Falsche Bestätigung: nichts passiert
opts "$loop" "ja" true
start
[[ "$(logs)" == *"genau ERASE"* ]] || fail "falsche Bestätigung nicht abgelehnt"
[[ "$(blkid -o value -s LABEL "$loop")" == "altdaten" ]] || fail "Platte trotzdem verändert"
pass "falsche Bestätigung: Abbruch, Platte unverändert"

# 2. Partition statt Platte
opts "/dev/zero" "ERASE" true
start
[[ "$(logs)" == *"kein Blockgerät"* ]] || fail "falsches Gerät akzeptiert"
pass "kein Blockgerät: Abbruch"

# 3. Richtig: löschen, formatieren, einhängen, sshd
opts "$loop" "ERASE" true
start
[[ "$(logs)" == *"Platte formatiert"* ]] || fail "nicht formatiert"
[[ "$(logs)" == *"sshd läuft"* ]] || fail "nach dem Formatieren nicht weitergelaufen"
part="${loop}p1"
[[ "$(blkid -o value -s LABEL "$part")" == "borgbackup" ]] || fail "Label falsch"
[[ "$(blkid -o value -s TYPE "$part")" == "ext4" ]] || fail "kein ext4"
pass "gelöscht, ext4 'borgbackup' angelegt, eingehängt, sshd läuft"

# 4. Neustart mit noch eingeschaltetem Löschen: keine zweite Löschung
docker exec "$name" sh -c 'echo bleibt > /backup-disk/marker'
docker stop -t 20 "$name" >/dev/null
start
[[ "$(logs)" == *"NICHT erneut gelöscht"* ]] || fail "Schutz gegen zweites Löschen fehlt"
docker exec "$name" cat /backup-disk/marker | grep -q bleibt || fail "Daten nach Neustart weg"
pass "Neustart mit erase=true: Platte bleibt erhalten"

# 5. Partition statt ganzer Platte gewählt
opts "${loop}p1" "ERASE" true
rm -f "$work/data/state/formatted.json"
start
[[ "$(logs)" == *"keine ganze Platte"* ]] || fail "Partition akzeptiert"
pass "Partition gewählt: Abbruch"

echo "Alle Format-Tests bestanden."
