#!/bin/bash
# SPDX-License-Identifier: GPL-3.0-or-later
# End-to-End mit echtem Home Assistant (Container): Erkennung, Backup in Borg,
# Download, Löschen. Die Supervisor-Erkennung spielt eine Test-Integration nach.
# ENCRYPTED=1: HA verschlüsselt das Backup für Borg, die App bekommt den Schlüssel.
set -euo pipefail
HA_IMAGE="${HA_IMAGE:-ghcr.io/home-assistant/home-assistant:2026.11.3}"
work="$(mktemp -d)"
net="borgha-$$"
srv="srv-$$"; ha="ha-$$"
loop=""
here="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=lib.sh
source "$(dirname "$0")/lib.sh"

cleanup() {
    [[ -n "${KEEP:-}" ]] && return 0
    docker rm -f "$srv" "$ha" >/dev/null 2>&1 || true
    docker network rm "$net" >/dev/null 2>&1 || true
    [[ -n "$loop" ]] && losetup -d "$loop" 2>/dev/null || true
    rm -rf "$work"
}
trap cleanup EXIT

truncate -s 2G "$work/disk.img"
mkfs.ext4 -q -L borgbackup "$work/disk.img"
loop="$(losetup -f --show "$work/disk.img")"
mkdir -p "$work/data" "$work/ha/custom_components"
docker network create "$net" >/dev/null

start_srv "$(jq -n --arg d "$loop" '{disk: $d, hdd_idle_minutes: 0, maintenance_time: "05:00"}')" \
    --network "$net" --privileged -v /dev:/dev
wait_log "eingehängt" || fail "Platte nicht eingehängt"
tok="$(api GET ha-agent | jq -r .token)"
backup_key=""
if [[ -n "${ENCRYPTED:-}" ]]; then
    backup_key="E2E1-TEST-KEY2-ABCD-EFGH-IJKL-MNOP"
    api POST clients/homeassistant/backup-key "$(jq -n --arg k "$backup_key" '{key: $k}')" >/dev/null
    [[ "$(cat "$work/.http_status")" == 200 ]] || fail "Backup-Schlüssel hinterlegen"
fi

cp -r "$here/../custom_components/borg_server" "$here/ha/borg_discovery_test" "$work/ha/custom_components/"
cat >"$work/ha/configuration.yaml" <<YAML
homeassistant:
  name: Test
  time_zone: Europe/Berlin
default_config:
logger:
  default: warning
  logs:
    custom_components.borg_server: debug
    homeassistant.components.backup: info
borg_discovery_test:
  host: $srv
  port: 8775
  token: $tok
YAML
BIG_ENOUGH_TO_UPLOAD_IN_CHUNKS=30M
head -c "$BIG_ENOUGH_TO_UPLOAD_IN_CHUNKS" /dev/urandom >"$work/ha/gross.bin"
docker run -d --name "$ha" --network "$net" -v "$work/ha:/config" -v "$here/ha:/e2e:ro" "$HA_IMAGE" >/dev/null
ha_fail() { docker logs "$ha" 2>&1 | grep -iE "borg|backup|restore|error" | tail -40; fail "$1"; }
docker exec -e E2E_BACKUP_KEY="$backup_key" "$ha" python3 /e2e/e2e.py || ha_fail "Home Assistant E2E"
wait_until_ha_restarted_with_restored_marker() {
    for _ in $(seq 1 120); do
        [[ "$(docker exec "$ha" cat /config/marker.txt 2>/dev/null)" == "eins" ]] && return 0
        sleep 2
    done
}
wait_until_ha_restarted_with_restored_marker
docker exec "$ha" python3 /e2e/e2e.py --nach-restore || ha_fail "nach dem Wiederherstellen"
[[ "$(srvlog)" == *"HA-Backup "*" gesichert"* ]] || fail "App hat kein Backup angenommen"
[[ "$(srvlog)" != *"ohne Deduplizierung"* ]] || fail "App hat das Backup nicht entschlüsselt"
if [[ -n "$backup_key" && "$(srvlog)" == *"$backup_key"* ]]; then fail "Schlüssel steht im Log der App"; fi
[[ "$(srvlog)" == *"HA-Backup "*" gelöscht"* ]] || fail "App hat nichts gelöscht"
if docker logs "$ha" 2>&1 | grep -E "ERROR.*(borg_server|custom_components)"; then fail "Fehler im HA-Log"; fi

docker restart "$ha" >/dev/null
docker exec "$ha" python3 /e2e/e2e.py --nach-neustart || ha_fail "nach HA-Neustart"
pass "Home Assistant $(docker exec "$ha" python3 -c 'from homeassistant.const import __version__; print(__version__)'): Backup in Borg${backup_key:+ (verschlüsselt)}, Download, Wiederherstellen, Löschen"
echo "Alle Tests bestanden."
