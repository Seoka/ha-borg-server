#!/bin/bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Gemeinsame Helfer für die Tests. Wird per "source" geladen.
# Erwartet: $TAG, $srv (Containername des Servers), $work (Arbeitsordner).

# shellcheck disable=SC2154  # srv und work setzt das aufrufende Skript
TAG="${TAG:-borg-server:test}"

pass() { echo "OK   $*"; }
fail() { echo "FAIL $*"; docker logs "$srv" 2>&1 | tail -40; exit 1; }
srvlog() { docker logs "$srv" 2>&1 || true; }

# api METHOD PFAD [JSON] -> Antwort; HTTP-Status danach mit http_status
# (in einer Datei, weil api oft in $(…) läuft)
api() {
    local method="$1" path="$2" body="${3:-}" out
    out="$(docker exec "$srv" curl -s -w '\n%{http_code}' -X "$method" \
        -H 'X-Requested-With: borg-ui' -H 'Content-Type: application/json' \
        ${body:+--data "$body"} "http://127.0.0.1:8099/api/$path")"
    printf '%s' "${out##*$'\n'}" >"$work/.http_status"
    printf '%s' "${out%$'\n'*}"
}

http_status() { cat "$work/.http_status"; }

wait_log() {   # wait_log TEXT [SEKUNDEN]
    local text="$1" n="${2:-30}"
    for _ in $(seq 1 "$n"); do
        [[ "$(srvlog)" == *"$text"* ]] && return 0
        [[ "$(docker inspect -f '{{.State.Running}}' "$srv" 2>/dev/null)" == "true" ]] || return 1
        sleep 1
    done
    return 1
}

wait_web() {
    for _ in $(seq 1 30); do
        docker exec "$srv" curl -sf -o /dev/null http://127.0.0.1:8099/api/state 2>/dev/null && return 0
        sleep 1
    done
    return 1
}

wait_job() {   # wait_job ID -> Endzustand des Jobs auf stdout
    local id="$1" st
    for _ in $(seq 1 120); do
        st="$(api GET state | jq -r --arg i "$id" '.jobs[] | select(.id==$i) | .state')"
        if [[ -n "$st" && "$st" != "läuft" ]]; then
            echo "$st"
            return 0
        fi
        sleep 1
    done
    echo timeout
}

job_message() { api GET state | jq -r --arg i "$1" '.jobs[] | select(.id==$i) | .message'; }

# start_srv OPTIONS_JSON [docker-run-Argumente…]  (privilegiert, wie ohne Schutzmodus)
start_srv() {
    local opts="$1"; shift
    docker rm -f "$srv" >/dev/null 2>&1 || true
    printf '%s' "$opts" >"$work/data/options.json"
    docker run -d --name "$srv" -v "$work/data:/data" -e BORG_SERVER_TEST=1 -e TZ=Europe/Berlin "$@" "$TAG" >/dev/null
    wait_web || fail "Oberfläche startet nicht"
}
