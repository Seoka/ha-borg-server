#!/bin/bash
# Integrationstest ohne Home Assistant: Loop-Device als "Platte",
# Server-Container wie im Supervisor, Client-Container mit echtem borg.
# Braucht Root und Docker. Aufräumen passiert automatisch.
set -euo pipefail
TAG="${TAG:-borg-server:test}"
work="$(mktemp -d)"
net="borgtest-$$"
loop=""

cleanup() {
    [[ -n "${KEEP:-}" ]] && return 0
    docker rm -f "srv-$$" "cli-$$" >/dev/null 2>&1 || true
    docker network rm "$net" >/dev/null 2>&1 || true
    [[ -n "$loop" ]] && losetup -d "$loop" 2>/dev/null || true
    rm -rf "$work"
}
trap cleanup EXIT

srvlog() { docker logs "srv-$$" 2>&1 || true; }
pass() { echo "OK   $*"; }
fail() { echo "FAIL $*"; docker logs "srv-$$" 2>&1 | tail -40; exit 1; }

# Testplatte
truncate -s 2G "$work/disk.img"
mkfs.ext4 -q -L borgbackup "$work/disk.img"
loop="$(losetup -f --show "$work/disk.img")"

# Client-Keys
mkdir -p "$work/client" "$work/data"
for k in good evil; do
    docker run --rm --entrypoint ssh-keygen -v "$work/client:/k" "$TAG" -q -t ed25519 -N '' -f "/k/$k" -C "test-$k"
done
# Der Client-Container läuft als root, Key muss für ihn lesbar sein
chmod 0600 "$work/client/"*

jq -n --arg d "$loop" --arg g "$(cat "$work/client/good.pub")" --arg e "$(cat "$work/client/evil.pub")" '{
  disk: $d, filesystem: "ext4", label: "borgbackup",
  format_erase: false, format_confirm: "", hdd_idle_minutes: 0, maintenance_time: "05:00",
  clients: [
    {name: "seoka", public_key: $g, append_only: true, storage_quota: "1G",
     prune: true, keep_daily: 1, check: "sun"},
    {name: "other", public_key: $e, append_only: false, prune: false, check: "never"}
  ]
}' >"$work/data/options.json"

docker network create "$net" >/dev/null
docker run -d --name "srv-$$" --network "$net" --privileged \
    -v /dev:/dev -v "$work/data:/data" -e STATUS_DEBUG=1 -e TZ=Europe/Berlin "$TAG" >/dev/null

for _ in $(seq 1 30); do
    [[ "$(srvlog)" == *"sshd läuft"* ]] && break
    sleep 1
done
[[ "$(srvlog)" == *"sshd läuft"* ]] || fail "Server startet nicht"
pass "Server gestartet, Platte eingehängt"

docker run -d --name "cli-$$" --network "$net" --entrypoint sleep \
    -v "$work/client:/keys:ro" "${TAG}-client" infinity >/dev/null
cli() {
    local key="$1"; shift
    docker exec -e BORG_RSH="ssh -i /keys/$key -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR" \
        -e BORG_UNKNOWN_UNENCRYPTED_REPO_ACCESS_IS_OK=yes -e BORG_BASE_DIR=/tmp/borg \
        "cli-$$" "$@"
}
R="ssh://borg@srv-$$/backup-disk/repos"

cli good borg init --encryption=none "$R/seoka" >/dev/null || fail "borg init"
pass "borg init über SSH"

cli good sh -c 'mkdir -p /tmp/src && head -c 5M /dev/urandom >/tmp/src/a && borg create '"$R/seoka"'::one /tmp/src && borg create '"$R/seoka"'::two /tmp/src' \
    || fail "borg create"
pass "zwei Archive erstellt"

cli evil sh -c 'borg init --encryption=none '"$R/other"' >/dev/null && borg create '"$R/other"'::a /tmp/src && borg create '"$R/other"'::b /tmp/src' \
    || fail "borg create other"
pass "zweiter Client: zwei Archive"

[[ "$(cli good borg list --short "$R/seoka" | wc -l)" == "2" ]] || fail "borg list"
pass "borg list zeigt 2 Archive"

# Fremdes Repo darf nicht erreichbar sein
if cli good borg list "$R/other" >/dev/null 2>&1; then fail "Zugriff auf fremdes Repo möglich"; fi
pass "restrict-to-repository greift"

# Shell darf nicht gehen
out="$(docker exec "cli-$$" ssh -i /keys/good -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR "borg@srv-$$" id 2>&1 || true)"
grep -q 'uid=' <<<"$out" && fail "Shell-Zugriff möglich"
pass "keine Shell, nur borg serve"

# Append-only: Löschen wird nicht wirksam
cli good borg delete "$R/seoka::one" >/dev/null 2>&1 || true
docker exec "srv-$$" sh -c 'grep -q "append_only = 0" /backup-disk/repos/seoka/config' || fail "Repo-Config unerwartet"
# Nach dem "Löschen" sieht der Client es zwar nicht mehr, die Transaktion bleibt aber im Log
# und kann lokal zurückgerollt werden. Wichtig ist hier: es gibt kein Löschen von Segmenten.
segs="$(docker exec "srv-$$" sh -c 'ls /backup-disk/repos/seoka/data/0 | wc -l')"
(( segs >= 3 )) || fail "Segmente fehlen ($segs)"
pass "append-only: Segmente bleiben erhalten ($segs)"

# Quota
if cli good sh -c 'head -c 1200M /dev/urandom >/tmp/src/big && borg create '"$R/seoka"'::big /tmp/src' >/dev/null 2>&1; then
    fail "Quota nicht wirksam"
fi
pass "storage_quota greift"

# Wartung lokal
docker exec -e FORCE_CHECK=1 "srv-$$" /opt/borg-server/maintenance.sh >/dev/null 2>&1 || {
    docker exec "srv-$$" cat /data/state/maintenance.json; fail "Wartung"; }
state="$(jq -r '.repos[] | select(.name=="seoka") | .state' "$work/data/state/maintenance.json")"
[[ "$state" == "ok" ]] || fail "Wartungsstatus $state"
n="$(cli good borg list --short "$R/seoka" | wc -l)"
(( n == 1 )) || fail "prune hat nicht ausgedünnt ($n Archive)"
steps="$(jq -c '.repos[] | select(.name=="seoka") | .steps' "$work/data/state/maintenance.json")"
[[ "$steps" == '["prune","compact","check"]' ]] || fail "Schritte seoka: $steps"
n2="$(cli evil borg list --short "$R/other" | wc -l)"
(( n2 == 2 )) || fail "Client ohne prune wurde ausgedünnt ($n2)"
steps2="$(jq -c '.repos[] | select(.name=="other") | .steps' "$work/data/state/maintenance.json")"
[[ "$steps2" == '["compact"]' ]] || fail "Schritte other: $steps2"
pass "Wartung pro Client: seoka prune/compact/check ($n Archiv), other nur compact ($n2 Archive)"

# Status-Ausgabe
st="$(docker exec -e STATUS_DEBUG=1 "srv-$$" /opt/borg-server/status.sh)"
[[ "$st" == *'sensor.borg_server_seoka_last_write = {"state":"20'* ]] || fail "Status"
pass "Status-Sensoren erzeugt"

# Ohne Platte darf kein sshd starten
docker rm -f "srv-$$" >/dev/null
jq '.disk = "/dev/disk/by-id/gibt-es-nicht"' "$work/data/options.json" >"$work/data/o2" && mv "$work/data/o2" "$work/data/options.json"
docker run -d --name "srv-$$" --network "$net" --privileged -v /dev:/dev -v "$work/data:/data" "$TAG" >/dev/null
sleep 4
[[ "$(srvlog)" == *"sshd läuft"* ]] && fail "sshd ohne Platte gestartet"
[[ "$(docker inspect -f '{{.State.Running}}' "srv-$$")" == "false" ]] || fail "Container läuft ohne Platte weiter"
pass "ohne Platte: Abbruch, kein sshd"

echo "Alle Tests bestanden."
