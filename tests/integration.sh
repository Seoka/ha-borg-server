#!/bin/bash
# End-to-End-Test ohne Home Assistant: Loop-Device als Platte, Mosquitto als
# Broker, echter borg-Client. Clients werden über die API angelegt.
set -euo pipefail
work="$(mktemp -d)"
net="borgtest-$$"
srv="srv-$$"; cli="cli-$$"; mq="mq-$$"
loop=""
# shellcheck source=lib.sh
source "$(dirname "$0")/lib.sh"

cleanup() {
    [[ -n "${KEEP:-}" ]] && return 0
    docker rm -f "$srv" "$cli" "$mq" >/dev/null 2>&1 || true
    docker network rm "$net" >/dev/null 2>&1 || true
    [[ -n "$loop" ]] && losetup -d "$loop" 2>/dev/null || true
    rm -rf "$work"
}
trap cleanup EXIT

truncate -s 2G "$work/disk.img"
mkfs.ext4 -q -L borgbackup "$work/disk.img"
loop="$(losetup -f --show "$work/disk.img")"
mkdir -p "$work/client" "$work/data"
for k in good evil; do
    docker run --rm --entrypoint ssh-keygen -v "$work/client:/k" "$TAG" -q -t ed25519 -N '' -f "/k/$k" -C "test-$k"
done
chmod 0600 "$work/client/"*

docker network create "$net" >/dev/null
docker run -d --name "$mq" --network "$net" eclipse-mosquitto:2 \
    sh -c 'printf "listener 1883\nallow_anonymous true\n" > /tmp/m.conf && exec mosquitto -c /tmp/m.conf' >/dev/null

opts="$(jq -n --arg d "$loop" '{disk: $d, hdd_idle_minutes: 0, maintenance_time: "05:00"}')"
start_srv "$opts" --network "$net" --privileged -v /dev:/dev -e MQTT_HOST="$mq" -e STATUS_INTERVAL=5
wait_log "sshd läuft" || fail "sshd startet nicht"
[[ "$(api GET state | jq -r .server.mounted)" == "true" ]] || fail "nicht eingehängt"
pass "Server gestartet, Platte eingehängt, Oberfläche erreichbar"

# --- API: Schutz und Prüfungen ---------------------------------------------
out="$(docker exec "$srv" curl -s -o /dev/null -w '%{http_code}' -X POST --data '{}' http://127.0.0.1:8099/api/clients)"
[[ "$out" == "403" ]] || fail "POST ohne Header nicht abgelehnt ($out)"
api POST clients '{"name":"x","public_key":"ssh-ed25519 kaputt"}' >/dev/null
[[ "$(http_status)" == "400" ]] || fail "ungültiger Key nicht abgelehnt"
api POST clients "$(jq -n --arg k "$(cat "$work/client/good.pub")" '{name:"Gross", public_key:$k}')" >/dev/null
[[ "$(http_status)" == "400" ]] || fail "ungültiger Name nicht abgelehnt"
api POST clients "$(jq -n --arg k "$(cat "$work/client/good.pub")" '{name:"y", public_key:$k, retention:"custom"}')" >/dev/null
[[ "$(http_status)" == "400" ]] || fail "eigene Aufbewahrung ohne Regel nicht abgelehnt"
pass "API lehnt fehlenden Header, ungültige Keys/Namen und leere Aufbewahrung ab"

# --- Clients anlegen --------------------------------------------------------
r="$(api POST clients "$(jq -n --arg k "$(cat "$work/client/good.pub")" \
    '{name:"seoka", public_key:$k, append_only:true, storage_quota:"1G", retention:"custom", keep:{daily:1}, check:"never"}')")"
[[ "$(http_status)" == "200" ]] || fail "Client seoka: $r"
[[ "$(jq -r .setup.script <<<"$r")" == *"ssh://borg@"*"/backup-disk/repos/seoka"* ]] || fail "Einrichtungsblock ohne Repo-URL"
[[ "$(jq -r .setup.known_hosts <<<"$r")" == *"ssh-ed25519 "* ]] || fail "known_hosts fehlt"
[[ "$(jq -r 'has("passphrase")' <<<"$r")" == "false" ]] || fail "Passphrase in der Antwort"
api POST clients "$(jq -n --arg k "$(cat "$work/client/evil.pub")" \
    '{name:"other", public_key:$k, append_only:false, retention:"client", check:"never"}')" >/dev/null
[[ "$(http_status)" == "200" ]] || fail "Client other"
api POST clients "$(jq -n --arg k "$(cut -d' ' -f1,2 "$work/client/good.pub") anderer-kommentar" '{name:"dup", public_key:$k}')" >/dev/null
[[ "$(http_status)" == "400" ]] || fail "doppelter Key angenommen"
pass "zwei Clients über die API angelegt, Einrichtungsblock mit Repo-URL und Host-Key, doppelter Key abgelehnt"

# --- borg über SSH ----------------------------------------------------------
docker run -d --name "$cli" --network "$net" --entrypoint sleep -v "$work/client:/keys:ro" "${TAG}-client" infinity >/dev/null
bc() {
    local key="$1"; shift
    docker exec -e BORG_RSH="ssh -i /keys/$key -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR" \
        -e BORG_UNKNOWN_UNENCRYPTED_REPO_ACCESS_IS_OK=yes -e BORG_BASE_DIR=/tmp/borg "$cli" "$@"
}
R="ssh://borg@$srv/backup-disk/repos"
bc good sh -c 'mkdir -p /tmp/src && head -c 5M /dev/urandom >/tmp/src/a && borg init --encryption=none '"$R/seoka"' >/dev/null && borg create '"$R/seoka"'::one /tmp/src && borg create '"$R/seoka"'::two /tmp/src' \
    || fail "borg seoka"
bc evil sh -c 'borg init --encryption=none '"$R/other"' >/dev/null && borg create '"$R/other"'::a /tmp/src && borg create '"$R/other"'::b /tmp/src' \
    || fail "borg other"
pass "borg init/create über SSH für beide Clients"

if bc good borg list "$R/other" >/dev/null 2>&1; then fail "Zugriff auf fremdes Repo"; fi
out="$(docker exec "$cli" ssh -i /keys/good -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR "borg@$srv" id 2>&1 || true)"
[[ "$out" == *uid=* ]] && fail "Shell möglich"
if bc good sh -c 'head -c 1200M /dev/urandom >/tmp/src/big && borg create '"$R/seoka"'::big /tmp/src' >/dev/null 2>&1; then fail "Quota wirkt nicht"; fi
docker exec "$cli" rm -f /tmp/src/big
pass "Isolation, keine Shell, Speicherlimit"

# --- Status -----------------------------------------------------------------
api POST refresh '{}' >/dev/null
st="$(api GET state)"
[[ "$(jq -r '.repos.seoka.archives' <<<"$st")" == "2" ]] || fail "Archive seoka: $(jq -c .repos.seoka <<<"$st")"
[[ "$(jq -r '.repos.seoka.last_backup' <<<"$st")" == 20* ]] || fail "letztes Backup fehlt"
[[ "$(jq -r '.repos.seoka.last_archive' <<<"$st")" == "two" ]] || fail "letztes Archiv falsch"
[[ "$(jq -r '.repos.seoka.overdue' <<<"$st")" == "false" ]] || fail "fälschlich überfällig"
pass "Status: 2 Archive, letztes Backup als echter Zeitstempel, nicht überfällig"

# --- Wartung pro Client -----------------------------------------------------
id="$(api POST run '{"action":"maintenance"}' | jq -r .id)"
[[ "$(wait_job "$id")" == "ok" ]] || fail "Wartung: $(job_message "$id")"
st="$(api GET state)"
[[ "$(jq -r '.repos.seoka.archives' <<<"$st")" == "1" ]] || fail "seoka nicht ausgedünnt"
[[ "$(jq -r '.repos.other.archives' <<<"$st")" == "2" ]] || fail "other wurde ausgedünnt"
[[ "$(jq -c '.repos.seoka.maintenance.steps' <<<"$st")" == '["prune","compact"]' ]] || fail "Schritte seoka $(jq -c .repos.seoka.maintenance <<<"$st")"
[[ "$(jq -c '.repos.other.maintenance.steps' <<<"$st")" == '["compact"]' ]] || fail "Schritte other"
id="$(api POST run '{"action":"check","name":"seoka"}' | jq -r .id)"
[[ "$(wait_job "$id")" == "ok" ]] || fail "Prüfung: $(job_message "$id")"
[[ "$(api GET state | jq -c '.repos.seoka.maintenance.steps')" == '["check"]' ]] || fail "Prüfung nicht gelaufen"
pass "Wartung pro Client (seoka prune+compact, other nur compact), Prüfung einzeln"

# --- MQTT -------------------------------------------------------------------
sub() { docker exec "$cli" mosquitto_sub -h "$mq" -t "$1" -v -W "${2:-3}" 2>/dev/null || true; }
cfg="$(sub 'homeassistant/#')"
for t in sensor/borg_server_free_space binary_sensor/borg_server_disk_problem button/borg_server_maintenance \
         sensor/borg_seoka_last_backup binary_sensor/borg_seoka_overdue sensor/borg_other_archives; do
    [[ "$cfg" == *"homeassistant/$t/config "* ]] || fail "Discovery fehlt: $t"
done
[[ "$(sub borg_server/availability)" == *"online"* ]] || fail "nicht online"
sleep 6
rs="$(sub borg_server/repo/seoka | cut -d' ' -f2-)"
[[ "$(jq -r .archives <<<"$rs")" == "1" && "$(jq -r .overdue <<<"$rs")" == "false" ]] || fail "Repo-Zustand per MQTT: $rs"
[[ "$(sub borg_server/state | cut -d' ' -f2- | jq -r .mounted)" == "true" ]] || fail "Server-Zustand per MQTT"
docker exec "$cli" mosquitto_pub -h "$mq" -t borg_server/cmd/check -m PRESS
sleep 3
[[ "$(api GET state | jq -r '.jobs[0].label')" == "Prüfung" ]] || fail "Button per MQTT löst nichts aus"
pass "MQTT: Geräte per Discovery, Zustände, online, Button löst Prüfung aus"

# --- Zugang entfernen -------------------------------------------------------
api DELETE clients/other >/dev/null
[[ "$(http_status)" == "200" ]] || fail "Löschen"
if bc evil borg list "$R/other" >/dev/null 2>&1; then fail "entfernter Client kommt noch rein"; fi
docker exec "$srv" test -f /backup-disk/repos/other/config || fail "Repo-Daten wurden gelöscht"
sleep 7
[[ "$(sub homeassistant/sensor/borg_other_archives/config)" != *"{"* ]] || fail "MQTT-Gerät für other nicht entfernt"
pass "Zugang entfernt: kein Login mehr, Daten bleiben, MQTT-Entitäten entfernt"

# --- Neustart: Clients bleiben ----------------------------------------------
docker restart -t 20 "$srv" >/dev/null
wait_web || fail "nach Neustart"
sleep 3
[[ "$(api GET state | jq -r '.clients[].name')" == "seoka" ]] || fail "Clients nach Neustart"
bc good borg list --short "$R/seoka" >/dev/null || fail "Login nach Neustart"
pass "Neustart: Clients und Zugang bleiben erhalten"

# --- Backup-Speicherort für Home Assistant ----------------------------------
tok="$(api GET ha-agent | jq -r .token)"
[[ ${#tok} -ge 32 ]] || fail "kein Token für den HA-Speicherort"
H="http://$srv:8775/api/ha"
hc() { docker exec "$cli" curl -s -H "Authorization: Bearer $tok" "$@"; }
code() { docker exec "$cli" curl -s -o /dev/null -w '%{http_code}' "$@"; }
[[ "$(hc "$H/info" | jq -r .ok)" == "true" ]] || fail "HA-Agent info"
[[ "$(code "$H/backups")" == "401" ]] || fail "HA-Agent ohne Token"
[[ "$(code -H 'Authorization: Bearer falsch' "$H/backups")" == "401" ]] || fail "HA-Agent mit falschem Token"
# Tar wie ein HA-Backup: zufällige Daten, zweites Backup fast gleich (Deduplizierung)
docker exec "$cli" sh -c 'mkdir -p /tmp/ha/a /tmp/ha/b && head -c 40M /dev/urandom >/tmp/ha/a/data && cp /tmp/ha/a/data /tmp/ha/b/data \
    && echo neu >/tmp/ha/b/extra && tar cf /tmp/ha/one.tar -C /tmp/ha/a . && tar cf /tmp/ha/two.tar -C /tmp/ha/b .'
meta() {  # meta ID DATEI
    local n; n="$(docker exec "$cli" stat -c %s "$2")"
    jq -nc --arg id "$1" --argjson n "$n" '{backup_id:$id, name:("Test " + $id), date:"2026-11-30T12:00:00.000000+01:00",
        size:$n, protected:false, addons:[], folders:["ssl"], database_included:true, homeassistant_included:true,
        homeassistant_version:"2026.11.3", extra_metadata:{"instance_id":"test"}}' | base64 -w0
}
up() {  # up ID DATEI [curl-Argumente]
    local id="$1" f="$2"; shift 2
    hc -o /dev/null -w '%{http_code}' -X PUT -H "X-Backup-Metadata: $(meta "$id" "$f")" "$@" -T "$f" "$H/backups/$id"
}
[[ "$(up abc123 /tmp/ha/one.tar)" == "200" ]] || fail "HA-Backup hochladen"
used1="$(docker exec "$srv" du -sb /backup-disk/repos/homeassistant | cut -f1)"
[[ "$(up def456 /tmp/ha/two.tar -H 'Transfer-Encoding: chunked')" == "200" ]] || fail "HA-Backup hochladen (chunked)"
used2="$(docker exec "$srv" du -sb /backup-disk/repos/homeassistant | cut -f1)"
(( used2 - used1 < 5 * 1024 * 1024 )) || fail "keine Deduplizierung ($used1 → $used2)"
[[ "$(up abc123 /tmp/ha/one.tar)" == "200" ]] || fail "HA-Backup erneut hochladen"
l="$(hc "$H/backups")"
[[ "$(jq -r '[.backups[].backup_id] | sort | join(",")' <<<"$l")" == "abc123,def456" ]] || fail "Liste: $l"
[[ "$(jq -r '.backups[] | select(.backup_id=="abc123") | .homeassistant_version' <<<"$l")" == "2026.11.3" ]] || fail "Metadaten"
want="$(docker exec "$cli" sha256sum /tmp/ha/two.tar | cut -d' ' -f1)"
got="$(docker exec "$cli" sh -c "curl -s -H 'Authorization: Bearer $tok' $H/backups/def456/download | sha256sum" | cut -d' ' -f1)"
[[ "$want" == "$got" ]] || fail "heruntergeladenes Backup weicht ab"
[[ "$(code -H "Authorization: Bearer $tok" "$H/backups/gibtsnicht")" == "404" ]] || fail "unbekanntes Backup"
[[ "$(code -H "Authorization: Bearer $tok" "$H/backups/a.b/download")" == "400" ]] || fail "ungültige ID"
pass "HA-Speicherort: Token nötig, Hoch-/Herunterladen bitgenau, Liste mit Metadaten, Deduplizierung"

[[ "$(hc -o /dev/null -w '%{http_code}' -X DELETE "$H/backups/abc123")" == "200" ]] || fail "HA-Backup löschen"
[[ "$(hc "$H/backups" | jq -r '[.backups[].backup_id] | join(",")')" == "def456" ]] || fail "nach dem Löschen"
api POST refresh '{}' >/dev/null
[[ "$(api GET state | jq -r .ha_backups.backups)" == "1" ]] || fail "Übersicht zählt HA-Backups falsch"
api POST clients "$(jq -n --arg k "$(cat "$work/client/evil.pub")" '{name:"homeassistant", public_key:$k}')" >/dev/null
[[ "$(http_status)" == "400" ]] || fail "Client-Name homeassistant nicht reserviert"
pass "HA-Speicherort: Löschen, Übersicht, reservierter Name"

# --- Ohne Platte: Oberfläche ja, sshd nein ----------------------------------
start_srv "$(jq -n '{disk: "/dev/disk/by-id/gibt-es-nicht", maintenance_time: "05:00"}')" --network "$net" --privileged -v /dev:/dev
sleep 2
st="$(api GET state)"
[[ "$(jq -r .server.mounted <<<"$st")" == "false" && -n "$(jq -r .server.disk_error <<<"$st")" ]] || fail "Fehler ohne Platte nicht gemeldet"
[[ "$(srvlog)" != *"sshd läuft"* ]] || fail "sshd ohne Platte gestartet"
[[ "$(docker exec "$srv" cat /etc/ssh/authorized_keys/borg)" == "" ]] || fail "authorized_keys ohne Platte nicht leer"
pass "ohne Platte: Oberfläche läuft und meldet den Fehler, kein sshd, keine Keys"

# --- Zugriffsschutz der Oberfläche ------------------------------------------
docker rm -f "$srv" >/dev/null
docker run -d --name "$srv" --network "$net" -v "$work/data:/data" "$TAG" >/dev/null
sleep 3
out="$(docker exec "$cli" curl -s -o /dev/null -w '%{http_code}' "http://$srv:8099/api/state")"
[[ "$out" == "403" ]] || fail "Oberfläche ohne Ingress erreichbar ($out)"
out="$(docker exec "$cli" curl -s -o /dev/null -w '%{http_code}' -H "Authorization: Bearer $tok" "http://$srv:8775/api/ha/info")"
[[ "$out" == "403" ]] || fail "HA-Speicherort außerhalb des HA-Netzes erreichbar ($out)"
pass "Oberfläche nur über den Ingress-Proxy, HA-Speicherort nur aus dem HA-Netz erreichbar"

echo "Alle Tests bestanden."
