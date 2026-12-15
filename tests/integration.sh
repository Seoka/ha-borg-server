#!/bin/bash
# SPDX-License-Identifier: GPL-3.0-or-later
# End-to-End-Test ohne Home Assistant: Loop-Device als Platte, Mosquitto als
# Broker, echte borg-Clients über SSH gegen das gemeinsame Repo mit Wächter.
set -euo pipefail
work="$(mktemp -d)"
net="borgtest-$$"
srv="srv-$$"; cli="cli-$$"; mq="mq-$$"; phone="phone-$$"
loop=""
# shellcheck source=lib.sh
source "$(dirname "$0")/lib.sh"

cleanup() {
    [[ -n "${KEEP:-}" ]] && return 0
    docker rm -f "$srv" "$cli" "$mq" "$phone" >/dev/null 2>&1 || true
    docker network rm "$net" >/dev/null 2>&1 || true
    [[ -n "$loop" ]] && losetup -d "$loop" 2>/dev/null || true
    rm -rf "$work"
}
trap cleanup EXIT

truncate -s 3G "$work/disk.img"
mkfs.ext4 -q -L borgbackup "$work/disk.img"
loop="$(losetup -f --show "$work/disk.img")"
mkdir -p "$work/client" "$work/data"
for k in good evil neu; do
    docker run --rm --entrypoint ssh-keygen -v "$work/client:/k" "$TAG" -q -t ed25519 -N '' -f "/k/$k" -C "test-$k"
done
chmod 0600 "$work/client/"*

create_old_single_repo_with_backdated_archive() {
    docker run --rm --privileged -v /dev:/dev --entrypoint sh "$TAG" -c "
        mkdir -p /backup-disk && mount $loop /backup-disk && mkdir -p /backup-disk/repos/seoka /src \
        && chown borg /backup-disk/repos/seoka && echo alt > /src/alt.txt \
        && su-exec borg env BORG_BASE_DIR=/tmp/b borg init --encryption=none /backup-disk/repos/seoka \
        && su-exec borg env BORG_BASE_DIR=/tmp/b borg create --timestamp 2020-12-31T23:45:37 \
            /backup-disk/repos/seoka::regularBackup_20-12-31_23-45 /src \
        && umount /backup-disk" >/dev/null 2>&1 || fail "altes Repo anlegen"

    docker network create "$net" >/dev/null
    docker run -d --name "$mq" --network "$net" eclipse-mosquitto:2.1.4-alpine \
        sh -c 'printf "listener 1883\nallow_anonymous true\n" > /tmp/m.conf && exec mosquitto -c /tmp/m.conf' >/dev/null

    opts="$(jq -n --arg d "$loop" '{disk: $d, hdd_idle_minutes: 0, maintenance_time: "05:00"}')"
    BUF=(-e "BUFFER_SIZE=$((256 * 1024 * 1024))" -e "BUFFER_EXTENT=$((16 * 1024 * 1024))")
    start_srv "$opts" --network "$net" --privileged -v /dev:/dev -e MQTT_HOST="$mq" -e STATUS_INTERVAL=5 "${BUF[@]}"
    wait_log "sshd läuft" || fail "sshd startet nicht"
    [[ "$(api GET state | jq -r .server.mounted)" == "true" ]] || fail "nicht eingehängt"
    [[ "$(api GET state | jq -r .server.repo)" == "/backup-disk/borg" ]] || fail "kein gemeinsames Repo"
    pass "Server gestartet, Platte eingehängt, gemeinsames Repo vorhanden"

    arch() { api GET archives | jq -r '.archives[].name' | sort | tr '\n' ' '; }
    wait_until_buffer_empty_and_no_session() {
        for _ in $(seq 1 90); do
            st="$(api GET state)"
            [[ "$(jq -r '.server.buffer.used' <<<"$st")" == "0" && "$(jq -r '[.repos[] | select(.active != null)] | length' <<<"$st")" == "0" ]] && return 0
            sleep 1
        done
        echo "DEBUG units:"; docker exec "$srv" sh -c 'for f in /backup-disk/.borgsrv/puffer/units/*/meta.json; do cat "$f"; echo; done; ls -la /backup-disk/.borgsrv/puffer/clients /run/borgsrv/sessions; ps aux | grep -v grep | grep -E "borgsrv|borg "'
        echo "DEBUG merge:"; docker exec "$srv" sh -c 'cd / && su-exec borg env PYTHONPATH=/opt/borg-server/app BORG_BASE_DIR=/backup-disk/.borg-home python3 -m borgsrv.merge --client seoka --config /etc/borgsrv/serve.json' 2>&1 | tail -20
        fail "Puffer leert sich nicht: $(api GET state | jq -c '{b: .server.buffer, r: [.repos[] | {active, buffered, transferring}]}')"
    }
    [[ "$(arch)" == "seoka-2021-01-01-00-45-37 " ]] || fail "Übernahme altes Repo: $(arch)"
    docker exec "$srv" test ! -e /backup-disk/repos/seoka || fail "altes Repo liegt noch da"
    pass "altes Repo übernommen, Archiv nach Schema umbenannt (Ortszeit)"
}
create_old_single_repo_with_backdated_archive

api_rejects_unsafe_requests() {
    out="$(docker exec "$srv" curl -s -o /dev/null -w '%{http_code}' -X POST --data '{}' http://127.0.0.1:8099/api/clients)"
    [[ "$out" == "403" ]] || fail "POST ohne Header nicht abgelehnt ($out)"
    api POST clients '{"name":"x","public_key":"ssh-ed25519 kaputt"}' >/dev/null
    [[ "$(http_status)" == "400" ]] || fail "ungültiger Key nicht abgelehnt"
    api POST clients "$(jq -n --arg k "$(cat "$work/client/good.pub")" '{name:"Gross", public_key:$k}')" >/dev/null
    [[ "$(http_status)" == "400" ]] || fail "ungültiger Name nicht abgelehnt"
    api POST clients "$(jq -n --arg k "$(cat "$work/client/good.pub")" '{name:"homeassistant", public_key:$k}')" >/dev/null
    [[ "$(http_status)" == "400" ]] || fail "reservierter Name nicht abgelehnt"
    api POST clients "$(jq -n --arg k "$(cat "$work/client/good.pub")" '{name:"y", public_key:$k, retention:"custom"}')" >/dev/null
    [[ "$(http_status)" == "400" ]] || fail "eigene Aufbewahrung ohne Regel nicht abgelehnt"
    api POST settings '{"archive_template":"{clientname}-{counter}"}' >/dev/null
    [[ "$(http_status)" == "400" ]] || fail "Schema ohne Zeitpunkt angenommen"
    api POST settings '{"buffer_gib":0}' >/dev/null
    [[ "$(http_status)" == "400" ]] || fail "Puffer 0 GiB angenommen"
    [[ "$(api GET settings | jq -r .buffer_gib)" == "20" ]] || fail "Standard-Puffergröße"
    [[ "$(api GET 'template-preview?t=%7Bclientname%7D-%7Bnow%3AYYYY-%5BKW%5DWW%7D' | jq -r .example)" =~ ^seoka-dev-20[0-9]{2}-KW[0-9]{2}$ ]] \
        || fail "Vorschau Namensschema"
    [[ "$(api GET 'template-preview?t=%7Bclientname%7D%7Bcounter%7D-%7Bnow%7D' | jq -r .error)" == *Trennzeichen* ]] || fail "Vorschau-Fehler"
    [[ "$(api GET template-help | jq '.tokens | length')" -gt 20 ]] || fail "Hilfe zum Namensschema"
    pass "API lehnt fehlenden Header, ungültige Keys/Namen, reservierte Namen und unvollständige Schemata ab"
}
api_rejects_unsafe_requests

add_clients() {
    r="$(api POST clients "$(jq -n --arg k "$(cat "$work/client/good.pub")" \
        '{name:"seoka", public_key:$k, retention:"custom", keep:{daily:1}}')")"
    [[ "$(http_status)" == "200" ]] || fail "Client seoka: $r"
    [[ "$(jq -r .setup.script <<<"$r")" == *"ssh://borg@"*"/borg"* ]] || fail "Einrichtungsblock ohne Repo-URL"
    [[ "$(jq -r .setup.script <<<"$r")" == *"kein borg init"* ]] || fail "Einrichtungsblock ohne Hinweis zu borg init"
    [[ "$(jq -r .setup.known_hosts <<<"$r")" == *"ssh-ed25519 "* ]] || fail "known_hosts fehlt"
    api POST clients "$(jq -n --arg k "$(cat "$work/client/evil.pub")" '{name:"other", public_key:$k, retention:"alle"}')" >/dev/null
    [[ "$(http_status)" == "200" ]] || fail "Client other"
    api POST clients "$(jq -n --arg k "$(cat "$work/client/evil.pub")" '{name:"other", public_key:$k}')" >/dev/null
    [[ "$(http_status)" == "400" ]] || fail "doppelter Name angenommen"
    api POST clients "$(jq -n --arg k "$(cut -d' ' -f1,2 "$work/client/good.pub") anderer-kommentar" '{name:"dup", public_key:$k}')" >/dev/null
    [[ "$(http_status)" == "400" ]] || fail "doppelter Key angenommen"
    pass "zwei Clients angelegt, Einrichtungsblock ohne borg init, doppelte Namen und Keys abgelehnt"
}
add_clients

borg_over_ssh_is_guarded() {
    docker run -d --name "$cli" --network "$net" --entrypoint sleep -v "$work/client:/keys:ro" "${TAG}-client" infinity >/dev/null
    bc() {
        local key="$1"; shift
        docker exec -e BORG_RSH="ssh -i /keys/$key -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR" \
            -e BORG_UNKNOWN_UNENCRYPTED_REPO_ACCESS_IS_OK=yes -e BORG_RELOCATED_REPO_ACCESS_IS_OK=yes \
            -e BORG_BASE_DIR="/tmp/borg-$key" "$cli" "$@"
    }
    R="ssh://borg@$srv/borg"
    bc good sh -c 'mkdir -p /tmp/src && head -c 5M /dev/urandom >/tmp/src/a && borg create '"$R"'::eins /tmp/src && sleep 1 && borg create '"$R"'::zwei /tmp/src' \
        >/tmp/bs.log 2>&1 || fail "borg seoka: $(tail -30 /tmp/bs.log)"
    wait_until_buffer_empty_and_no_session
    used1="$(docker exec "$srv" du -sb /backup-disk/borg | cut -f1)"
    bc evil sh -c 'borg create '"$R"'::a /tmp/src && sleep 1 && borg create '"$R"'::b /tmp/src' 2>/dev/null || fail "borg other"
    wait_until_buffer_empty_and_no_session
    used2="$(docker exec "$srv" du -sb /backup-disk/borg | cut -f1)"
    (( used2 - used1 < 1024 * 1024 )) || fail "keine Deduplizierung zwischen Clients ($used1 → $used2)"
    own_good="$(bc good borg list --short "$R" | tr '\n' ' ')"
    own_evil="$(bc evil borg list --short "$R" | tr '\n' ' ')"
    [[ "$own_good" =~ ^seoka-2021-01-01-00-45-37\ seoka-20[0-9-]{17}\ seoka-20[0-9-]{17}\ $ ]] || fail "seoka sieht: $own_good"
    [[ "$own_evil" =~ ^other-20[0-9-]{17}\ other-20[0-9-]{17}\ $ ]] || fail "other sieht: $own_evil"
    pass "borg create über SSH, Namen nach Schema, jeder Client sieht nur seine Archive, Deduplizierung über Clients"

    before="$(arch)"
    first="${own_good%% *}"
    if bc good borg delete "$R::$first" >/dev/null 2>&1; then fail "Löschen erlaubt"; fi
    if bc good borg prune --keep-last 1 "$R" >/dev/null 2>&1; then fail "prune erlaubt"; fi
    if bc good borg rename "$R::$first" neu >/dev/null 2>&1; then fail "Umbenennen erlaubt"; fi
    if bc good borg check "$R" >/dev/null 2>&1; then fail "check erlaubt"; fi
    if bc good borg break-lock "$R" >/dev/null 2>&1; then fail "break-lock erlaubt"; fi
    if bc good borg init --encryption=none "ssh://borg@$srv/anderes" >/dev/null 2>&1; then fail "init erlaubt"; fi
    if bc evil borg extract "$R::$first" >/dev/null 2>&1; then fail "fremdes Archiv lesbar"; fi
    [[ "$(arch)" == "$before" ]] || fail "Archive verändert: $before → $(arch)"
    out="$(docker exec "$cli" ssh -i /keys/good -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR "borg@$srv" id 2>&1 || true)"
    [[ "$out" == *uid=* ]] && fail "Shell möglich"
    second="$(awk '{print $2}' <<<"$own_good")"
    bc good sh -c 'mkdir -p /tmp/x && cd /tmp/x && borg extract '"$R::$second"' && test -f /tmp/x/tmp/src/a' >/dev/null \
        || fail "eigenes Archiv nicht wiederherstellbar"
    pass "Löschen, prune, Umbenennen, check, break-lock, init und fremde Archive gesperrt; eigenes extract geht; keine Shell"
}
borg_over_ssh_is_guarded

interrupted_backup_leaves_checkpoint_and_resumes() {
    # shellcheck disable=SC2016
    bc good sh -c 'mkdir -p /tmp/big && for i in 1 2 3 4 5 6; do head -c 15M /dev/urandom >/tmp/big/f$i; done'
    docker exec -d -e BORG_RSH="ssh -i /keys/good -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR" \
        -e BORG_UNKNOWN_UNENCRYPTED_REPO_ACCESS_IS_OK=yes -e BORG_BASE_DIR=/tmp/borg-good "$cli" \
        borg create --checkpoint-interval 1 --upload-ratelimit 4000 "$R::gross" /tmp/big
    sleep 6
    [[ "$(api GET state | jq -r .repos.seoka.active.state)" == "sichert" ]] || fail "laufendes Backup nicht als (sichert) gemeldet"
    docker exec "$cli" pkill -INT -f "borg create --checkpoint-interval" || true
    sleep 4
    wait_until_buffer_empty_and_no_session
    [[ "$(arch)" == *"seoka-20"*".checkpoint "* ]] || fail "kein Checkpoint nach Schema: $(arch)"
    out="$(bc good borg create --stats "$R::gross" /tmp/big 2>&1)" || fail "Fortsetzen: $out"
    for _ in $(seq 1 10); do [[ "$(api GET state | jq -r .repos.seoka.active)" == "null" ]] && break; sleep 1; done
    [[ "$(api GET state | jq -r .repos.seoka.active)" == "null" ]] || fail "Status (sichert) bleibt nach dem Ende stehen"
    pass "laufendes Backup als (sichert) gemeldet; abgebrochenes bleibt als Checkpoint, nächster Lauf setzt fort"
    wait_until_buffer_empty_and_no_session
    docker exec "$srv" su-exec borg env BORG_BASE_DIR=/backup-disk/.borg-home BORG_UNKNOWN_UNENCRYPTED_REPO_ACCESS_IS_OK=yes \
        borg check --bypass-lock /backup-disk/borg >/dev/null 2>&1 || fail "Repo nach den Client-Tests nicht konsistent"
}
interrupted_backup_leaves_checkpoint_and_resumes

status_counts_archives_and_checkpoints() {
    wait_until_buffer_empty_and_no_session
    api POST refresh '{}' >/dev/null
    st="$(api GET state)"
    [[ "$(jq -r '.repos.seoka.archives' <<<"$st")" == "4" ]] || fail "Archive seoka: $(jq -c .repos.seoka <<<"$st")"
    [[ "$(jq -r '.repos.seoka.checkpoints' <<<"$st")" == "1" ]] || fail "Checkpoint nicht gezählt"
    [[ "$(jq -r '.repos.seoka.last_backup' <<<"$st")" == 20* ]] || fail "letztes Backup fehlt"
    [[ "$(jq -r '.repos.other.archives' <<<"$st")" == "2" ]] || fail "Archive other"
    [[ "$(jq -r '.repos.seoka.overdue' <<<"$st")" == "false" ]] || fail "fälschlich überfällig"
    pass "Status je Client aus dem gemeinsamen Repo"
}
status_counts_archives_and_checkpoints

maintenance_prunes_and_compacts() {
    id="$(api POST run '{"action":"maintenance"}' | jq -r .id)"
    [[ "$(wait_job "$id")" == "ok" ]] || fail "Wartung: $(job_message "$id")"
    st="$(api GET state)"
    [[ "$(jq -r '.repos.seoka.archives' <<<"$st")" == "1" && "$(jq -r '.repos.seoka.checkpoints' <<<"$st")" == "0" ]] \
        || fail "seoka nicht ausgedünnt: $(jq -c .repos.seoka <<<"$st")"
    [[ "$(jq -r '.repos.other.archives' <<<"$st")" == "2" ]] || fail "other wurde ausgedünnt"
    [[ "$(jq -r '.server.maintenance_repo.steps | join(",")' <<<"$st")" == compact* ]] || fail "compact fehlt"
    id="$(api POST run '{"action":"check"}' | jq -r .id)"
    [[ "$(wait_job "$id")" == "ok" ]] || fail "Prüfung: $(job_message "$id")"
    pass "Wartung: prune nur im eigenen Namensraum (seoka 1 behalten, other alles), compact, check"
}
maintenance_prunes_and_compacts

archive_list_and_downloads() {
    l="$(api GET archives)"
    [[ "$(jq -r '.archives | length' <<<"$l")" == "3" ]] || fail "Archivliste: $l"
    [[ "$(jq -r '[.archives[].time] == ([.archives[].time] | sort | reverse)' <<<"$l")" == "true" ]] || fail "nicht nach Datum sortiert"
    [[ "$(jq -r '[.archives[].client] | unique | join(",")' <<<"$l")" == "other,seoka" ]] || fail "Clients in der Liste"
    target="$(jq -r '[.archives[] | select(.client=="seoka")][0].name' <<<"$l")"
    download_target_as() {
        local d tok
        d="$(api POST downloads "$(jq -n --arg a "$target" --arg f "$1" --arg p "${2:-}" '{archive:$a, format:$f, password:$p}')")"
        tok="$(jq -r .token <<<"$d")"
        for _ in $(seq 1 60); do
            [[ "$(jq -r .state <<<"$d")" == "bereit" ]] && break
            [[ "$(jq -r .state <<<"$d")" == "fehler" ]] && fail "Download $1: $(jq -r .message <<<"$d")"
            sleep 1; d="$(api GET "downloads/$tok")"
        done
        docker exec "$srv" curl -sf -o "/tmp/dl.$1" "http://127.0.0.1:8099/api/downloads/$tok/file" || fail "Download $1 holen"
        docker cp "$srv:/tmp/dl.$1" "$work/dl.$1"
    }
    download_target_as tar.gz
    [[ "$(tar tzf "$work/dl.tar.gz")" == *tmp/big/f1* ]] || fail "tar.gz ohne Inhalt"
    download_target_as zip geheim
    docker run --rm -v "$work:/w" --entrypoint 7z "$TAG" t -pgeheim /w/dl.zip >/dev/null || fail "zip mit Passwort nicht lesbar"
    if docker run --rm -v "$work:/w" --entrypoint 7z "$TAG" t -pfalsch /w/dl.zip >/dev/null 2>&1; then fail "zip ohne Schutz"; fi
    download_target_as 7z geheim
    if docker run --rm -v "$work:/w" --entrypoint 7z "$TAG" l -p /w/dl.7z >/dev/null 2>&1; then fail "7z-Inhalt ohne Passwort lesbar"; fi
    [[ "$(docker run --rm -v "$work:/w" --entrypoint 7z "$TAG" l -pgeheim /w/dl.7z)" == *f1* ]] || fail "7z mit Passwort nicht lesbar"
    api POST downloads "$(jq -n --arg a "$target" '{archive:$a, format:"ha"}')" >/dev/null
    [[ "$(http_status)" == "400" ]] || fail "HA-Format für Client-Archiv angenommen"
    pass "Backupliste nach Datum; Download als tar.gz, zip und 7z mit Passwort (AES)"
}
archive_list_and_downloads

space_exclusive_shared_and_delete_selection() {
    bc good sh -c 'mkdir -p /tmp/del && head -c 1M /dev/urandom >/tmp/del/shared && head -c 5M /dev/urandom >/tmp/del/a'
    bc good borg create "$R::del1" /tmp/del >/dev/null 2>&1 || fail "del1"
    bc good sh -c 'head -c 5M /dev/urandom >/tmp/del/a'
    bc good borg create "$R::del2" /tmp/del >/dev/null 2>&1 || fail "del2"
    wait_until_buffer_empty_and_no_session
    api POST refresh '{}' >/dev/null
    for _ in $(seq 1 120); do
        l="$(api GET archives)"
        [[ "$(jq -r '.space.missing | length' <<<"$l")" == "0" && "$(jq -r '.space.archives | length' <<<"$l")" -ge 4 ]] && break
        sleep 1
    done
    [[ "$(jq -r '.space.missing | length' <<<"$l")" == "0" ]] || fail "Belegung nicht berechnet: $(jq -c '.space | del(.groups)' <<<"$l")"
    read -r n2 n1 < <(jq -r '[.archives[] | select(.client=="seoka" and (.checkpoint|not))][0:2] | map(.name) | join(" ")' <<<"$l")
    ex2="$(jq -r --arg n "$n2" '.space.per_archive[$n].exclusive' <<<"$l")"
    sh2="$(jq -r --arg n "$n2" '.space.per_archive[$n].shared' <<<"$l")"
    dd2="$(docker exec "$srv" su-exec borg env BORG_BASE_DIR=/backup-disk/.borg-home BORG_UNKNOWN_UNENCRYPTED_REPO_ACCESS_IS_OK=yes \
        borg info --json --bypass-lock "/backup-disk/borg::$n2" | jq -r '.archives[0].stats.deduplicated_size')"
    (( ex2 > 5 * 1048576 && ex2 < 5 * 1048576 + 262144 )) || fail "exklusiv $n2: $ex2"
    (( sh2 >= 1048576 )) || fail "gemeinsam $n2: $sh2"
    (( ex2 - dd2 < 65536 && dd2 - ex2 < 65536 )) || fail "exklusiv $ex2 weicht von borg info ab ($dd2)"
    fr="$(jq -r --arg a "$n1" --arg b "$n2" '.space as $s | [$s.archives[$a], $s.archives[$b]] as $sel
        | [$s.groups[] | select((.[0] - $sel) == []) | .[1]] | add' <<<"$l")"
    (( fr > 11 * 1048576 && fr < 11 * 1048576 + 524288 )) || fail "Auswahl gäbe $fr frei"
    st="$(api GET state)"
    [[ "$(jq -r '.repos.seoka.space.exclusive' <<<"$st")" -ge "$fr" ]] || fail "Client exklusiv: $(jq -c .repos.seoka.space <<<"$st")"
    [[ "$(jq -r '.server.buffer_used_gib == 0' <<<"$st")" == "true" ]] || fail "Puffer belegt: $(jq -c .server.buffer <<<"$st")"
    before="$(docker exec "$srv" du -sb /backup-disk/borg | cut -f1)"
    id="$(api POST archives/delete "$(jq -n --arg a "$n1" --arg b "$n2" '{names:[$a,$b], compact:true}')" | jq -r .id)"
    [[ "$(wait_job "$id")" == "ok" ]] || fail "Löschen: $(job_message "$id")"
    after="$(docker exec "$srv" du -sb /backup-disk/borg | cut -f1)"
    [[ "$(arch)" != *"$n1"* && "$(arch)" != *"$n2"* ]] || fail "nicht gelöscht: $(arch)"
    (( before - after > fr - 262144 && before - after < fr + 2097152 )) || fail "frei geworden $((before - after)), erwartet $fr"
    api POST archives/delete '{"names":["gibtsnicht"]}' >/dev/null
    [[ "$(http_status)" == "400" ]] || fail "unbekanntes Archiv zum Löschen angenommen"
    for _ in $(seq 1 30); do
        l="$(api GET archives)"
        [[ "$(jq -r --arg a "$n1" '.space.archives | has($a)' <<<"$l")" == "false" ]] && break; sleep 1
    done
    [[ "$(jq -r --arg a "$n1" '.space.archives | has($a)' <<<"$l")" == "false" ]] || fail "Belegung nach Löschen nicht ausgetragen"
    pass "Belegung exklusiv/gemeinsam je Archiv und Client (= borg info), Auswahl gelöscht, Platz wie angezeigt frei"
}
space_exclusive_shared_and_delete_selection

change_archive_template_renames_archives() {
    api POST settings '{"archive_template":"bk_{clientname}_{now:YYYYMMDD-HHmmss}"}' >/dev/null
    [[ "$(http_status)" == "200" ]] || fail "Schema speichern"
    for _ in $(seq 1 60); do [[ "$(arch)" =~ ^bk_other_[0-9]{8}-[0-9]{6}\ bk_other_[0-9]{8}-[0-9]{6}\ bk_seoka_[0-9]{8}-[0-9]{6}\ $ ]] && break; sleep 1; done
    [[ "$(arch)" =~ ^bk_other_[0-9]{8}-[0-9]{6}\ bk_other_[0-9]{8}-[0-9]{6}\ bk_seoka_[0-9]{8}-[0-9]{6}\ $ ]] || fail "nicht umbenannt: $(arch)"
    [[ "$(bc good borg list --short "$R" | wc -l)" == "1" ]] || fail "Client sieht nach Umbenennen nicht sein Archiv"
    bc good borg create "$R::neu" /tmp/src >/dev/null || fail "Backup nach Schemawechsel"
    [[ "$(bc good borg list --short "$R" | tail -1)" =~ ^bk_seoka_[0-9]{8}-[0-9]{6}$ ]] || fail "neues Schema nicht angewendet"
}
change_archive_template_renames_archives

counter_and_quarter_template() {
    api POST settings '{"archive_template":"{clientname}-{counter:3}-{now:YYYY-[Q]Q}"}' >/dev/null
    for _ in $(seq 1 60); do [[ "$(arch)" =~ ^other-001-20[0-9]{2}-Q[1-4]\ other-002-20[0-9]{2}-Q[1-4]\ seoka-001-20[0-9]{2}-Q[1-4]\ seoka-002-20[0-9]{2}-Q[1-4]\ $ ]] && break; sleep 1; done
    [[ "$(arch)" =~ ^other-001-20[0-9]{2}-Q[1-4]\ other-002-20[0-9]{2}-Q[1-4]\ seoka-001-20[0-9]{2}-Q[1-4]\ seoka-002-20[0-9]{2}-Q[1-4]\ $ ]] \
        || fail "Zähler/Quartal: $(arch)"
    bc good borg create "$R::noch" /tmp/src >/dev/null || fail "Backup mit Zähler"
    [[ "$(bc good borg list --short "$R" | tail -1)" =~ ^seoka-003-20[0-9]{2}-Q[1-4]$ ]] || fail "Zähler nicht weitergezählt"
    api POST settings '{"archive_template":"{clientname}-{now:YYYY-MM-DD-HH-mm-ss}"}' >/dev/null
    for _ in $(seq 1 30); do [[ "$(arch)" != *-00[0-9]-* ]] && break; sleep 1; done
    [[ "$(arch)" != *-00[0-9]-* ]] || fail "zurück umbenennen: $(arch)"
    pass "Namensschema änderbar (Datumsformate, Zähler, Quartal): vorhandene Archive umbenannt, neue nach neuem Schema"
}
counter_and_quarter_template

interrupted_rename_resumes_on_start() {
    docker exec "$srv" sh -c 'jq ".archive_template = \"{clientname}_{now:YYYYMMDD-HHmmss}\" | .template_history = [\"{clientname}-{now:YYYY-MM-DD-HH-mm-ss}\"]" /data/settings.json >/tmp/s && cat /tmp/s >/data/settings.json'
    docker restart -t 20 "$srv" >/dev/null
    wait_web || fail "nach Neustart (Schema)"
    for _ in $(seq 1 60); do [[ "$(arch)" =~ ^other_[0-9]{8}-[0-9]{6}\ other_[0-9]{8}-[0-9]{6}\ seoka_ ]] && break; sleep 1; done
    [[ "$(arch)" =~ ^other_[0-9]{8}-[0-9]{6}\ other_[0-9]{8}-[0-9]{6}\ seoka_[0-9]{8}-[0-9]{6} ]] || fail "abgebrochenes Umbenennen nicht fortgesetzt: $(arch)"
    api POST settings '{"archive_template":"{clientname}-{now:YYYY-MM-DD-HH-mm-ss}"}' >/dev/null
    for _ in $(seq 1 60); do [[ "$(arch)" != *_20* ]] && break; sleep 1; done
    [[ "$(arch)" != *_20* ]] || fail "zurück umbenennen nach Fortsetzen: $(arch)"
    pass "abgebrochenes Umbenennen wird beim Start nach dem früheren Schema fortgesetzt"
}
interrupted_rename_resumes_on_start

mqtt_status() {
    sub() { docker exec "$cli" mosquitto_sub -h "$mq" -t "$1" -v -W "${2:-3}" 2>/dev/null || true; }
    cfg="$(sub 'homeassistant/#')"
    for t in sensor/borg_server_free_space binary_sensor/borg_server_disk_problem button/borg_server_maintenance \
             sensor/borg_seoka_last_backup binary_sensor/borg_seoka_overdue binary_sensor/borg_seoka_running \
             sensor/borg_other_archives; do
        [[ "$cfg" == *"homeassistant/$t/config "* ]] || fail "Discovery fehlt: $t"
    done
    [[ "$(sub borg_server/availability)" == *"online"* ]] || fail "nicht online"
    sleep 6
    rs="$(sub borg_server/repo/seoka | tail -1 | cut -d' ' -f2-)"
    [[ "$(jq -r .archives <<<"$rs")" == "3" && "$(jq -r .overdue <<<"$rs")" == "false" && "$(jq -r .running <<<"$rs")" == "false" ]] \
        || fail "Repo-Zustand per MQTT: $rs"
    [[ "$(sub borg_server/state | tail -1 | cut -d' ' -f2- | jq -r .mounted)" == "true" ]] || fail "Server-Zustand per MQTT"
    docker exec "$cli" mosquitto_pub -h "$mq" -t borg_server/cmd/check -m PRESS
    sleep 3
    [[ "$(api GET state | jq -r '.jobs[0].label')" == "Prüfung" ]] || fail "Button per MQTT löst nichts aus"
    pass "MQTT: Geräte per Discovery, Zustände, online, Button löst Prüfung aus"
}
mqtt_status

mqtt_data_selection() {
    sub() { docker exec "$cli" mosquitto_sub -h "$mq" -t "$1" -v -W "${2:-3}" 2>/dev/null || true; }
    api POST settings '{"mqtt_brokers":[{"id":"homeassistant","enabled":true,"data":["clients"],"clients":["seoka"]}]}' >/dev/null
    for _ in $(seq 1 20); do [[ "$(api GET settings | jq -r .mqtt_connected.homeassistant)" == "true" ]] && break; sleep 1; done
    sleep 2
    cfg="$(sub 'homeassistant/#')"
    [[ "$cfg" == *"homeassistant/sensor/borg_seoka_last_backup/config "* ]] || fail "gewählter Client fehlt"
    for t in button/borg_server_maintenance sensor/borg_server_free_space sensor/borg_other_archives; do
        [[ "$cfg" != *"homeassistant/$t/config "* ]] || fail "abgewählt, aber noch angemeldet: $t"
    done
    [[ -z "$(sub borg_server/state 2)" ]] || fail "Server-Zustand trotz Abwahl"
    [[ "$(sub borg_server/repo/seoka | tail -1 | cut -d' ' -f2- | jq -r .archives)" == "3" ]] \
        || fail "Zustand des gewählten Clients fehlt"
    api POST settings '{"mqtt_brokers":[{"id":"homeassistant","enabled":true,"data":["disk","smart","maintenance","clients"],"clients":null}]}' >/dev/null
    for _ in $(seq 1 20); do [[ "$(sub 'homeassistant/button/borg_server_maintenance/config' 2)" == *"{"* ]] && break; sleep 1; done
    [[ "$(sub 'homeassistant/sensor/borg_other_archives/config' 2)" == *"{"* ]] || fail "alle Daten wieder angemeldet"
    pass "MQTT: je Broker nur die gewählten Daten, Abgewähltes wird entfernt"
}
mqtt_data_selection

ha_backup_location() {
    tok="$(api GET ha-agent | jq -r .token)"
    [[ ${#tok} -ge 32 ]] || fail "kein Token für den HA-Speicherort"
    H="http://$srv:8775/api/ha"
    hc() { docker exec "$cli" curl -s -H "Authorization: Bearer $tok" "$@"; }
    code() { docker exec "$cli" curl -s -o /dev/null -w '%{http_code}' "$@"; }
    [[ "$(hc "$H/info" | jq -r .ok)" == "true" ]] || fail "HA-Agent info"
    [[ "$(code "$H/backups")" == "401" ]] || fail "HA-Agent ohne Token"
    [[ "$(code -H 'Authorization: Bearer falsch' "$H/backups")" == "401" ]] || fail "HA-Agent mit falschem Token"
}
ha_backup_location

build_two_nearly_equal_ha_like_backups() {
    docker exec -i "$cli" python3 - <<'PY'
import io, json, os, tarfile
def inner(path, files):
    with tarfile.open(path, "w:gz") as t:
        ti = tarfile.TarInfo("."); ti.type = tarfile.DIRTYPE; ti.mode = 0o755; t.addfile(ti)
        for name, data in files.items():
            ti = tarfile.TarInfo("./" + name); ti.size = len(data); ti.mode = 0o644; ti.mtime = 1700000000
            t.addfile(ti, io.BytesIO(data))
def outer(path, extra):
    os.makedirs("/tmp/hab", exist_ok=True)
    big = open("/tmp/hab/big", "rb").read() if os.path.exists("/tmp/hab/big") else None
    if big is None:
        big = os.urandom(30 * 2**20); open("/tmp/hab/big", "wb").write(big)
    inner("/tmp/hab/homeassistant.tar.gz", {"data/home-assistant_v2.db": big + extra, "data/configuration.yaml": b"default_config:\n"})
    inner("/tmp/hab/share.tar.gz", {"notes.txt": b"hallo\n" + extra})
    with tarfile.open(path, "w") as t:
        meta = json.dumps({"slug": "x", "compressed": True, "homeassistant": {"version": "2026.11.3"}}).encode()
        ti = tarfile.TarInfo("./backup.json"); ti.size = len(meta); t.addfile(ti, io.BytesIO(meta))
        t.add("/tmp/hab/homeassistant.tar.gz", arcname="./homeassistant.tar.gz")
        t.add("/tmp/hab/share.tar.gz", arcname="./share.tar.gz")
outer("/tmp/ha1.tar", b"eins")
outer("/tmp/ha2.tar", b"zwei")
PY
    ha_backup_metadata_header() {
        local n; n="$(docker exec "$cli" stat -c %s "$2")"
        jq -nc --arg id "$1" --argjson n "$n" --arg d "$3" '{backup_id:$id, name:("Test " + $id), date:$d,
            size:$n, protected:false, addons:[], folders:["share"], database_included:true, homeassistant_included:true,
            homeassistant_version:"2026.11.3", extra_metadata:{"instance_id":"test"}}' | base64 -w0
    }
    upload_ha_backup() {
        local id="$1" f="$2" d="$3"; shift 3
        hc -o /dev/null -w '%{http_code}' -X PUT -H "X-Backup-Metadata: $(ha_backup_metadata_header "$id" "$f" "$d")" "$@" -T "$f" "$H/backups/$id"
    }
    [[ "$(upload_ha_backup abc123 /tmp/ha1.tar 2026-11-29T03:00:00.000000+01:00)" == "200" ]] || fail "HA-Backup hochladen"
    [[ "$(hc "$H/backups" | jq -r '.backups[].backup_id')" == "abc123" ]] || fail "hochgeladenes Backup fehlt in der Liste"
    wait_until_ha_archive_in_repo() {
        for _ in $(seq 1 60); do
            api POST refresh '{}' >/dev/null
            [[ "$(api GET state | jq -r .ha_backups.pending)" == "0" && "$(arch)" == *"$1 "* ]] && return 0
            sleep 1
        done
        return 1
    }
    wait_until_ha_archive_in_repo homeassistant-2026-11-29-03-00-00 || fail "HA-Backup nicht ins Repo übernommen: $(srvlog | tail -3)"
    wait_until_buffer_empty_and_no_session
    used1="$(docker exec "$srv" du -sb /backup-disk/borg | cut -f1)"
    [[ "$(upload_ha_backup def456 /tmp/ha2.tar 2026-11-30T03:00:00.000000+01:00 -H 'Transfer-Encoding: chunked')" == "200" ]] || fail "zweites HA-Backup (chunked)"
    wait_until_ha_archive_in_repo homeassistant-2026-11-30-03-00-00 || fail "zweites HA-Backup nicht übernommen"
    used2="$(docker exec "$srv" du -sb /backup-disk/borg | cut -f1)"
    (( used2 - used1 < 12 * 1024 * 1024 )) || fail "HA-Backups nicht dedupliziert ($used1 → $used2): $(srvlog | grep -E 'Puffer|HA-' | tail -5)"
    [[ "$(arch)" == *"homeassistant-2026-11-29-03-00-00 homeassistant-2026-11-30-03-00-00 "* ]] || fail "HA-Archivnamen: $(arch)"
    files="$(docker exec "$srv" su-exec borg env BORG_BASE_DIR=/backup-disk/.borg-home BORG_UNKNOWN_UNENCRYPTED_REPO_ACCESS_IS_OK=yes \
        borg list --bypass-lock --short /backup-disk/borg::homeassistant-2026-11-30-03-00-00)"
    [[ $'\n'"$files"$'\n' == *$'\n'homeassistant/data/home-assistant_v2.db$'\n'* ]] || fail "HA-Backup nicht entpackt gespeichert: $files"
    l="$(hc "$H/backups")"
    [[ "$(jq -r '[.backups[].backup_id] | join(",")' <<<"$l")" == "abc123,def456" ]] || fail "Liste: $l"
    [[ "$(jq -r '.backups[] | select(.backup_id=="def456") | .homeassistant_version' <<<"$l")" == "2026.11.3" ]] || fail "Metadaten"
}
build_two_nearly_equal_ha_like_backups

rebuilt_ha_backup_matches_upload() {
    hc -o /tmp/back.tar "$H/backups/def456/download"
    docker exec -i "$cli" python3 - <<'PY' || fail "zusammengebautes Backup weicht ab"
import hashlib, tarfile
def content(path):
    out = {}
    with tarfile.open(path) as t:
        names = [m.name for m in t]
        for m in t:
            data = t.extractfile(m).read() if m.isfile() else b""
            if m.name.endswith(".tar.gz"):
                import io
                with tarfile.open(fileobj=io.BytesIO(data)) as i:
                    for im in i:
                        if im.isfile():
                            out[m.name + ":" + im.name] = hashlib.sha256(i.extractfile(im).read()).hexdigest()
            else:
                out[m.name] = hashlib.sha256(data).hexdigest()
    return names, out
a, b = content("/tmp/ha2.tar"), content("/tmp/back.tar")
assert a[0] == b[0], (a[0], b[0])
assert a[1] == b[1], set(a[1].items()) ^ set(b[1].items())
PY
    [[ "$(code -H "Authorization: Bearer $tok" "$H/backups/gibtsnicht")" == "404" ]] || fail "unbekanntes Backup"
    [[ "$(code -H "Authorization: Bearer $tok" "$H/backups/a.b/download")" == "400" ]] || fail "ungültige ID"
    pass "HA-Speicherort: Warteschlange, entpackt gespeichert und dedupliziert, Name nach Schema, Rückbau gleichwertig"

    [[ "$(hc -o /dev/null -w '%{http_code}' -X DELETE "$H/backups/abc123")" == "200" ]] || fail "HA-Backup löschen"
    [[ "$(hc "$H/backups" | jq -r '[.backups[].backup_id] | join(",")')" == "def456" ]] || fail "nach dem Löschen"
    [[ "$(arch)" == *homeassistant-2026-11-29* ]] || fail "Löschen in HA hat das Archiv entfernt (darf nur ausblenden)"
    target="homeassistant-2026-11-30-03-00-00"
    download_target_as ha
    [[ "$(tar tf "$work/dl.ha")" == *homeassistant.tar.gz* ]] || fail "Download als HA-Backup"
    api POST refresh '{}' >/dev/null
    [[ "$(api GET state | jq -r .ha_backups.backups)" == "2" ]] || fail "Übersicht zählt HA-Backups im Repo falsch"
    pass "HA-Speicherort: Löschen blendet nur aus, Download als HA-Backup über die Oberfläche, Übersicht"
    upload_ha_backup jkl012 /tmp/ha2.tar 2026-12-01T05:00:00.000000+01:00 --limit-rate 2M >/dev/null &
    upid=$!
    rx=""
    for _ in $(seq 1 20); do rx="$(api GET state | jq -r '.ha_backups.receiving[0].backup_id // empty')"; [[ -n "$rx" ]] && break; sleep 1; done
    [[ "$rx" == "jkl012" ]] || fail "laufender Upload von HA nicht angezeigt"
    wait "$upid"
    [[ "$(api GET state | jq -r '.ha_backups.receiving | length')" == "0" ]] || fail "Upload bleibt nach dem Ende als laufend stehen"
    wait_until_ha_archive_in_repo homeassistant-2026-12-01-05-00-00 || fail "langsam hochgeladenes HA-Backup nicht übernommen"
    pass "HA-Upload wird während der Übertragung angezeigt"
}
rebuilt_ha_backup_matches_upload

two_clients_and_home_assistant_at_once() {
    wait_until_buffer_empty_and_no_session
    # shellcheck disable=SC2016
    bc good sh -c "nohup borg create --content-from-command $R::lang -- sh -c 'head -c 3M /dev/urandom; sleep 600' >/dev/null 2>&1 &"
    for _ in $(seq 1 30); do [[ "$(api GET state | jq -r '.repos.seoka.active.state // empty')" =~ verbunden|sichert ]] && break; sleep 1; done
    [[ "$(api GET state | jq -r '.repos.seoka.active.mode // empty')" == "puffer" ]] || fail "Sitzung nicht im Puffermodus"
    [[ "$(upload_ha_backup ghi789 /tmp/ha1.tar 2026-12-01T03:00:00.000000+01:00)" == "200" ]] || fail "HA-Backup während Client-Sitzung"
    wait_until_ha_archive_in_repo homeassistant-2026-12-01-03-00-00 || fail "HA-Backup während laufender Client-Sitzung nicht übernommen"
    bc evil timeout 120 borg create "$R::parallel" /tmp/src >/dev/null 2>&1 || fail "zweiter Client blockiert"
    for _ in $(seq 1 30); do [[ "$(arch)" == *"other-"*"other-"*"other-"* ]] && break; sleep 1; done
    [[ "$(arch | tr ' ' '\n' | grep -c '^other-')" == "3" ]] || fail "Archiv des zweiten Clients nicht übertragen: $(arch)"
    [[ "$(api GET state | jq -r '.repos.seoka.active.state // empty')" =~ verbunden|sichert ]] || fail "erste Sitzung sollte noch laufen"
    docker exec "$cli" pkill -x borg || true
    wait_until_buffer_empty_and_no_session
    pass "zwei Clients und HA sichern gleichzeitig: Puffer statt Warten, Übertragung ins Repo danach"
}
two_clients_and_home_assistant_at_once

replaced_key_moves_access_to_new_device() {
    api POST clients/seoka/key "$(jq -n --arg k "$(cat "$work/client/neu.pub")" '{public_key:$k}')" >/dev/null
    [[ "$(http_status)" == "200" ]] || fail "Schlüssel ersetzen"
    if bc good borg list "$R" >/dev/null 2>&1; then fail "alter Schlüssel kommt nach dem Ersetzen noch rein"; fi
    [[ "$(bc neu borg list --short "$R")" == *seoka-* ]] || fail "neuer Schlüssel sieht die Archive von seoka nicht"
    api POST clients/seoka/key "$(jq -n --arg k "$(cat "$work/client/good.pub")" '{public_key:$k}')" >/dev/null
    [[ "$(http_status)" == "200" ]] || fail "Schlüssel zurücksetzen"
    pass "Schlüssel ersetzt: alter Schlüssel abgewiesen, neuer sieht die bisherigen Archive"
}
replaced_key_moves_access_to_new_device

removed_client_loses_access() {
    api DELETE clients/other >/dev/null
    [[ "$(http_status)" == "200" ]] || fail "Löschen"
    if bc evil borg list "$R" >/dev/null 2>&1; then fail "entfernter Client kommt noch rein"; fi
    [[ "$(arch)" == *other-* ]] || fail "Archive von other wurden gelöscht"
    sleep 7
    [[ "$(sub homeassistant/sensor/borg_other_archives/config)" != *"{"* ]] || fail "MQTT-Gerät für other nicht entfernt"
    pass "Zugang entfernt: kein Login mehr, Archive bleiben, MQTT-Entitäten entfernt"
}
removed_client_loses_access

buffered_state_survives_restart_mid_session() {
    cps() { arch | tr ' ' '\n' | grep -c '\.checkpoint$' || true; }
    before_cp="$(cps)"
    # shellcheck disable=SC2016
    bc good sh -c "nohup borg create --checkpoint-interval 2 --content-from-command $R::haengt -- sh -c 'for i in \$(seq 1 300); do head -c 512K /dev/urandom; sleep 1; done' >/dev/null 2>&1 &"
    n=0
    for _ in $(seq 1 60); do
        n="$(docker exec "$srv" sh -c 'cat /backup-disk/.borgsrv/puffer/units/seoka-*/meta.json 2>/dev/null || true' | jq -s 'map(.commits) | add // 0')"
        [[ "$n" -ge 1 ]] && break; sleep 1
    done
    [[ "$n" -ge 1 ]] || fail "kein Checkpoint im Puffer"
    docker kill "$srv" >/dev/null
    docker exec "$cli" pkill -x borg || true
    sleep 2
    start_srv "$opts" --network "$net" --privileged -v /dev:/dev -e MQTT_HOST="$mq" -e STATUS_INTERVAL=5 "${BUF[@]}"
    wait_log "sshd läuft" || fail "sshd startet nach Abbruch nicht"
    wait_until_buffer_empty_and_no_session
    (( $(cps) > before_cp )) || fail "Checkpoint aus dem Puffer nicht im Repo: $(arch)"
    out="$(bc good timeout 60 borg list --short "$R" 2>&1)" || fail "Repo nach Neustart blockiert: $out"
    pass "Abbruch mitten in einer Sitzung: Gepuffertes übersteht den Neustart und landet im Repo"
}
buffered_state_survives_restart_mid_session

full_buffer_transfers_first_then_writes_directly() {
    start_srv "$opts" --network "$net" --privileged -v /dev:/dev -e MQTT_HOST="$mq" -e STATUS_INTERVAL=5 \
        -e BUFFER_SIZE=$((64 * 1024 * 1024)) -e BUFFER_EXTENT=$((16 * 1024 * 1024))
    wait_log "sshd läuft" || fail "sshd startet mit kleinem Puffer nicht"
    [[ "$(api GET state | jq -r .server.buffer.size)" == "$((64 * 1024 * 1024))" ]] || fail "Puffergröße nicht übernommen"
    # shellcheck disable=SC2016
    bc good sh -c 'mkdir -p /tmp/ov && for i in 1 2 3 4 5 6; do head -c 15M /dev/urandom >/tmp/ov/f$i; done'
    out="$(bc good borg create --info "$R::voll" /tmp/ov 2>&1)" || fail "Überlauf: $out"
    [[ "$out" == *"Puffer voll"* ]] || fail "Überlauf nicht gemeldet: $out"
    wait_until_buffer_empty_and_no_session
    last="$(bc good borg list --short "$R" | grep -v checkpoint | tail -1)"
    bc good sh -c "rm -rf /tmp/y && mkdir -p /tmp/y && cd /tmp/y && borg extract $R::$last && cmp /tmp/y/tmp/ov/f6 /tmp/ov/f6" \
        || fail "Archiv nach Überlauf unvollständig"
    docker exec "$srv" su-exec borg env BORG_BASE_DIR=/backup-disk/.borg-home BORG_UNKNOWN_UNENCRYPTED_REPO_ACCESS_IS_OK=yes \
        borg check --bypass-lock /backup-disk/borg >/tmp/chk.log 2>&1 || fail "Repo nach Überlauf nicht konsistent: $(tail -8 /tmp/chk.log)"
    start_srv "$opts" --network "$net" --privileged -v /dev:/dev -e MQTT_HOST="$mq" -e STATUS_INTERVAL=5 "${BUF[@]}"
    wait_log "sshd läuft" || fail "sshd startet nicht"
    pass "Puffer voll: Client wartet, Puffer zuerst ins Repo, Rest direkt; Archiv vollständig und Repo konsistent"
}
full_buffer_transfers_first_then_writes_directly

clients_survive_restart() {
    docker restart -t 20 "$srv" >/dev/null
    wait_web || fail "nach Neustart"
    sleep 3
    [[ "$(api GET state | jq -r '[.clients[].name] | join(",")')" == "homeassistant,seoka" ]] || fail "Clients nach Neustart"
    bc good borg list --short "$R" >/dev/null || fail "Login nach Neustart"
    pass "Neustart: Clients und Zugang bleiben erhalten"
}
clients_survive_restart

phone_api() {   # phone_api METHOD PFAD [JSON]
    docker exec "$phone" curl -sf -X "$1" -H "X-API-Key: phone-key" -H 'Content-Type: application/json' \
        ${3:+--data "$3"} "http://127.0.0.1:8384/$2"
}

wait_for() {   # wait_for SEKUNDEN BEFEHL… (bis der Befehl Text ausgibt)
    local n="$1" out; shift
    for _ in $(seq 1 "$n"); do
        out="$("$@" 2>/dev/null || true)"
        [[ -n "$out" ]] && { printf '%s' "$out"; return 0; }
        sleep 1
    done
    return 1
}

sync_server_id() { api GET state | jq -r '.sync.device_id // empty'; }
sync_pending() { api GET state | jq -r '.sync.pending[].device_id'; }
handy_archives() { api GET archives | jq -r '.archives[].name | select(startswith("handy-"))'; }

phone_backs_up_via_syncthing() {
    chmod 700 "$work/data"
    start_srv "$(jq -n --arg d "$loop" '{disk: $d, hdd_idle_minutes: 0, maintenance_time: "05:00"}')" \
        --network "$net" --privileged -v /dev:/dev -e LAN_PORT_22000=22000 \
        -e INBOX_QUIET_SECONDS=0 -e INBOX_MIN_INTERVAL_SECONDS=0 -e INBOX_TICK_SECONDS=2
    api POST clients '{"name":"handy","kind":"sync","title":"Handy"}' >/dev/null
    [[ "$(http_status)" == "200" ]] || fail "Syncthing-Client anlegen"
    local server_id phone_id
    server_id="$(wait_for 60 sync_server_id)" || fail "Syncthing startet nicht in der App"
    docker exec "$srv" pgrep -u borg -x syncthing >/dev/null || fail "Syncthing läuft nicht als borg"

    docker run -d --name "$phone" --network "$net" -e STGUIAPIKEY=phone-key -e STNODEFAULTFOLDER=1 \
        --entrypoint sh "$TAG" -c 'mkdir -p /fotos && echo eins > /fotos/a.jpg && head -c 300000 /dev/urandom > /fotos/b.jpg \
            && exec syncthing serve --config /p/c --data /p/d --no-browser --no-upgrade --gui-address=http://127.0.0.1:8384' >/dev/null
    phone_id="$(wait_for 60 phone_api GET rest/system/status | jq -r .myID)" || fail "Handy-Syncthing startet nicht"
    phone_api PATCH rest/config/options '{"globalAnnounceEnabled":false,"localAnnounceEnabled":false,"relaysEnabled":false}' >/dev/null
    phone_api PUT "rest/config/devices/$server_id" "$(jq -n --arg id "$server_id" --arg a "tcp://$srv:22000" \
        '{deviceID:$id, name:"Borg Server", addresses:[$a]}')" >/dev/null || fail "Handy: Server eintragen"
    phone_api PUT rest/config/folders/kamera "$(jq -n --arg id "$server_id" \
        '{id:"kamera", label:"Kamera", path:"/fotos", type:"sendonly", devices:[{deviceID:$id}]}')" >/dev/null \
        || fail "Handy: Ordner teilen"
    [[ "$(wait_for 60 sync_pending)" == "$phone_id" ]] || fail "Handy meldet sich nicht beim Server"
    api POST clients/handy/device "$(jq -n --arg id "$phone_id" '{device_id:$id}')" >/dev/null
    [[ "$(http_status)" == "200" ]] || fail "Gerät übernehmen"
    wait_for 120 handy_archives >/dev/null || fail "Eingang des Handys nicht gesichert"
    [[ "$(docker exec "$srv" ls /backup-disk/eingang/handy/Kamera | tr '\n' ' ')" == "a.jpg b.jpg " ]] || fail "Eingang: falscher Inhalt"
    docker exec "$srv" test -f /backup-disk/.borgsrv/identity/syncthing/cert.pem || fail "Syncthing-Zertifikat nicht auf der Platte"
    docker exec "$srv" test ! -e /backup-disk/.borgsrv/identity/syncthing/key.pem || fail "Syncthing-Schlüssel im Klartext auf der Platte"
    [[ "$(api GET state | jq -r '.vault.entries | index("Geräteschlüssel")')" != null ]] || fail "Syncthing-Schlüssel nicht im Tresor"
    [[ "$(srvlog)" == *"Syncthing-Eingang gesichert"* ]] || fail "Archiv nicht im Log"
    pass "Handy per Syncthing: koppeln, Ordner angenommen, Eingang als Archiv gesichert"

    api DELETE clients/handy >/dev/null
    docker exec "$srv" test ! -e /backup-disk/eingang/handy || fail "Eingang nach dem Entfernen noch da"
    wait_for 30 sh -c "docker exec $srv pgrep -x syncthing >/dev/null || echo aus" >/dev/null || fail "Syncthing läuft ohne Client weiter"
    [[ -n "$(handy_archives)" ]] || fail "Archive des entfernten Clients weg"
    docker rm -f "$phone" >/dev/null
    pass "Syncthing-Client entfernt: Eingang gelöscht, Archive bleiben, Syncthing aus"
}
phone_backs_up_via_syncthing

fritzbox_archives() { api GET archives | jq -r '.archives[].name | select(startswith("fritzbox-flur-"))'; }

send_fritzbox_mail() {   # send_fritzbox_mail PASSWORT [ANHANG]
    docker run --rm --network "$net" --entrypoint python3 "${TAG}-client" -c '
import smtplib, sys
from email.message import EmailMessage
m = EmailMessage()
m["From"] = m["To"] = "fritzbox-flur@borg-server.lan"
m["Subject"] = "FRITZ!Box Flur: Sicherung"
m.set_content("Sicherung der Einstellungen")
if len(sys.argv) > 3:
    m.add_attachment(sys.argv[3].encode(), maintype="application", subtype="octet-stream", filename="FRITZ.Box 7520.export")
with smtplib.SMTP(sys.argv[1], 2525, timeout=20) as s:
    s.login("fritzbox-flur", sys.argv[2])
    s.send_message(m)
' "$srv" "$@"
}

fritzbox_mails_its_settings() {
    start_srv "$(jq -n --arg d "$loop" '{disk: $d, hdd_idle_minutes: 0, maintenance_time: "05:00"}')" \
        --network "$net" --privileged -v /dev:/dev -e LAN_PORT_2525=2525 -e FRITZ_MAIL_TICK_SECONDS=2
    local password
    password="$(api POST clients '{"name":"flur","kind":"fritzbox","title":"Fritzbox Flur"}' | jq -r .setup.password)"
    [[ "$(http_status)" == "200" && ${#password} -eq 24 ]] || fail "Fritzbox-Client anlegen"
    send_fritzbox_mail "$password" >/dev/null || fail "Testmail ohne Anhang abgelehnt"
    if send_fritzbox_mail falsch "x" >/dev/null 2>&1; then fail "falsches Kennwort angenommen"; fi
    send_fritzbox_mail "$password" "**** FRITZ!Box CONFIGURATION EXPORT" >/dev/null || fail "Sicherung abgelehnt"
    wait_for 60 fritzbox_archives >/dev/null || fail "Fritzbox-Sicherung nicht archiviert"
    [[ "$(fritzbox_archives | wc -l)" == "1" ]] || fail "Testmail ohne Anhang wurde archiviert"
    [[ "$(api GET state | jq -r '.fritzbox.clients["fritzbox-flur"].last_mail.attachments[0]')" == "FRITZ.Box 7520.export" ]] \
        || fail "letzte Mail nicht in der Übersicht"
    [[ "$(srvlog)" != *"$password"* ]] || fail "Kennwort im Log"
    pass "Fritzbox per Push-Service-Mail: Anmeldung, Testmail, Sicherung als Archiv"
    api DELETE clients/fritzbox-flur >/dev/null
}
fritzbox_mails_its_settings

identity_moves_with_disk_to_new_host() {
    hk_before="$(api GET state | jq -r .host_key)"
    docker exec "$srv" test -f /backup-disk/.borgsrv/identity/keys.kdbx || fail "Tresor nicht auf der Platte"
    docker exec "$srv" test ! -e /backup-disk/.borgsrv/identity/ssh/ssh_host_ed25519_key || fail "privater Host-Key im Klartext auf der Platte"
    [[ ! -e "$work/data/ssh/ssh_host_ed25519_key" && ! -e "$work/data/ha_agent_token" ]] || fail "Geheimnisse im Klartext in /data"
    docker exec "$srv" test -f /dev/shm/borgsrv/ssh/ssh_host_ed25519_key || fail "Host-Key nicht im Arbeitsspeicher"
    [[ "$(docker exec "$srv" stat -c %a /backup-disk/.borgsrv/identity)" == "700" ]] || fail "Identität auf der Platte nicht 0700"
    api POST vault/master-key '{}' | grep -q Bestätigung || fail "Hauptschlüssel ohne Bestätigung gezeigt"
    master="$(api POST vault/master-key '{"confirm": true}' | jq -r .key)"
    [[ "${#master}" == 71 ]] || fail "Hauptschlüssel nicht angezeigt"
    echo "borg-alt $(cut -d' ' -f1,2 "$work/data/ssh/ssh_host_ed25519_key.pub")" >"$work/client/known_hosts"
    docker rm -f "$srv" >/dev/null
    mv "$work/data" "$work/data-before-move" && mkdir "$work/data"
    start_srv "$opts" --network "$net" --privileged -v /dev:/dev -e MQTT_HOST="$mq" -e STATUS_INTERVAL=5 "${BUF[@]}"
    wait_log "Identität von der Platte übernommen" || fail "Identität nicht übernommen"
    wait_log "wartet, bis in der Oberfläche der Hauptschlüssel" || fail "Start wartet nicht auf den Hauptschlüssel"
    [[ "$(api GET state | jq -r .vault.status)" == "locked" ]] || fail "Tresor nicht als zu gemeldet"
    [[ "$(srvlog)" != *"sshd läuft"* ]] || fail "sshd ohne Hauptschlüssel gestartet"
    api POST vault/unlock '{"key": "0000000000000000000000000000000000000000000000000000000000000000"}' | grep -q "passt nicht" \
        || fail "falscher Hauptschlüssel angenommen"
    api POST vault/unlock "$(jq -n --arg k "$master" '{key: $k}')" | jq -e '.status == "open"' >/dev/null || fail "Tresor nicht geöffnet"
    wait_log "sshd läuft" || fail "sshd nach Umstecken"
    [[ "$(api GET state | jq -r .host_key)" == "$hk_before" ]] || fail "Host-Key nach Umstecken anders"
    [[ "$(api GET state | jq -r '[.clients[].name] | join(",")')" == "homeassistant,seoka" ]] || fail "Clients nach Umstecken"
    docker exec -e BORG_RSH="ssh -i /keys/good -o StrictHostKeyChecking=yes -o UserKnownHostsFile=/keys/known_hosts -o HostKeyAlias=borg-alt -o LogLevel=ERROR" \
        -e BORG_UNKNOWN_UNENCRYPTED_REPO_ACCESS_IS_OK=yes -e BORG_BASE_DIR=/tmp/borg-good "$cli" borg list --short "$R" >/dev/null \
        || fail "Login mit altem known_hosts nach Umstecken"
    [[ "$(api GET settings | jq -r .archive_template)" == "$(jq -r .archive_template "$work/data-before-move/settings.json")" ]] || fail "Einstellungen nach Umstecken"
    [[ "$(api GET state | jq -r '.vault.entries | index("Token des Backup-Speicherorts")')" != null ]] || fail "Token nach Umstecken"
    pass "Umstecken: neue Installation übernimmt Host-Key, Clients, Einstellungen und Tresor (nach Eingabe des Hauptschlüssels)"
}
identity_moves_with_disk_to_new_host

without_disk_ui_runs_but_no_sshd() {
    start_srv "$(jq -n '{disk: "/dev/disk/by-id/gibt-es-nicht", maintenance_time: "05:00"}')" --network "$net" --privileged -v /dev:/dev
    sleep 2
    st="$(api GET state)"
    [[ "$(jq -r .server.mounted <<<"$st")" == "false" && -n "$(jq -r .server.disk_error <<<"$st")" ]] || fail "Fehler ohne Platte nicht gemeldet"
    [[ "$(srvlog)" != *"sshd läuft"* ]] || fail "sshd ohne Platte gestartet"
    [[ "$(docker exec "$srv" cat /etc/ssh/authorized_keys/borg)" == "" ]] || fail "authorized_keys ohne Platte nicht leer"
    pass "ohne Platte: Oberfläche läuft und meldet den Fehler, kein sshd, keine Keys"
}
without_disk_ui_runs_but_no_sshd

ui_access_protection() {
    docker rm -f "$srv" >/dev/null
    docker run -d --name "$srv" --network "$net" -v "$work/data:/data" "$TAG" >/dev/null
    sleep 3
    out="$(docker exec "$cli" curl -s -o /dev/null -w '%{http_code}' "http://$srv:8099/api/state")"
    [[ "$out" == "403" ]] || fail "Oberfläche ohne Ingress erreichbar ($out)"
    out="$(docker exec "$cli" curl -s -o /dev/null -w '%{http_code}' -H "Authorization: Bearer $tok" "http://$srv:8775/api/ha/info")"
    [[ "$out" == "403" ]] || fail "HA-Speicherort außerhalb des HA-Netzes erreichbar ($out)"
    pass "Oberfläche nur über den Ingress-Proxy, HA-Speicherort nur aus dem HA-Netz erreichbar"
}
ui_access_protection

restart_srv() {
    docker rm -f "$srv" >/dev/null
    docker run -d --name "$srv" --network "$net" -v "$work/data:/data" "$TAG" >/dev/null
    sleep 3
}

pi_tok="zweites-home-assistant-token-fuer-den-test"
pi_code() {
    docker exec "$cli" curl -s -o /dev/null -w '%{http_code}' -H "Authorization: Bearer ${1:-$pi_tok}" "http://$srv:8775/api/ha/info"
}

set_pi() {
    jq "(.[] | select(.name == \"pi\")) |= (. + $1)" "$work/data/clients.json" >"$work/c.json" && mv "$work/c.json" "$work/data/clients.json"
}

second_home_assistant_opens_lan_with_its_own_token() {
    local pi_hash info
    pi_hash="$(printf '%s' "$pi_tok" | sha256sum | cut -d' ' -f1)"
    jq --arg h "$pi_hash" '. + [{name:"pi", title:"Pi im Garten", kind:"ha", retention:"standard", keep:{daily:7},
        keep_within:"", overdue_hours:26, allowed_mode:"any", allowed_from:"", token_hash:$h}]' \
        "$work/data/clients.json" >"$work/c.json" && mv "$work/c.json" "$work/data/clients.json"
    restart_srv
    [[ "$(pi_code falsch)" == "401" ]] || fail "HA im LAN: falsches Token nicht abgelehnt"
    info="$(docker exec "$cli" curl -s -H "Authorization: Bearer $pi_tok" "http://$srv:8775/api/ha/info")"
    [[ "$(jq -r .client <<<"$info")" == "pi" ]] || fail "zweites HA nicht als eigener Client erkannt: $info"
    grep -q "$pi_tok" "$work/data/clients.json" && fail "Token im Klartext gespeichert"
    pass "Weiteres Home Assistant öffnet das LAN: eigener Client mit eigenem Token"
}
second_home_assistant_opens_lan_with_its_own_token

ha_client_address_modes() {
    set_pi '{allowed_mode:"range", allowed_from:"10.255.255.0/24"}'
    restart_srv
    [[ "$(pi_code)" == "403" ]] || fail "Adressbereich des HA-Clients greift nicht"
    set_pi '{allowed_mode:"detected", allowed_from:""}'
    restart_srv
    [[ "$(pi_code)" == "200" ]] || fail "erkannt: erster Kontakt abgelehnt"
    local seen
    seen="$(jq -r '.[] | select(.name == "pi") | .allowed_from' "$work/data/clients.json")"
    [[ "$seen" =~ ^[0-9.]+$ ]] || fail "erkannte Adresse nicht festgehalten ($seen)"
    [[ "$(pi_code)" == "200" ]] || fail "erkannt: zweiter Kontakt abgelehnt"
    set_pi '{allowed_from:"10.255.255.1"}'
    restart_srv
    [[ "$(pi_code)" == "403" ]] || fail "erkannt: andere Adresse nicht abgelehnt"
    pass "HA-Client: Adressbereich und erkannte Adresse greifen"
}
ha_client_address_modes

echo "Alle Tests bestanden."
