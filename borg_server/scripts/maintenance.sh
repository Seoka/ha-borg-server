#!/bin/bash
# Lokale Wartung, für jeden Client mit eigenen Einstellungen:
# prune (keep_*), compact, check am eingestellten Tag.
# Läuft lokal (nicht über borg serve), daher wirkt append-only hier nicht.
# FORCE_CHECK=1 erzwingt den Check unabhängig vom Wochentag (Tests).
set -uo pipefail
# shellcheck source=common.sh
source "$(dirname "$0")/common.sh"

STATUS_FILE="${STATE_DIR}/maintenance.json"
mkdir -p "$STATE_DIR"

is_mounted || die "Platte nicht eingehängt, Wartung übersprungen."

today="$(LC_ALL=C date +%a | tr '[:upper:]' '[:lower:]')"
as_borg() { su-exec "$BORG_USER" env BORG_PASSPHRASE="${BORG_PASSPHRASE:-}" "$@"; }
last_line() { tail -n1 <<<"$1"; }

results="[]"
overall="ok"
log "Wartung startet."

while IFS= read -r client; do
    c() { jq -r "$1 // empty" <<<"$client"; }
    name="$(c .name)"
    repo="${REPO_ROOT}/${name}"
    state="ok"
    msg=""
    done_steps=()

    # Standardwerte, wenn im Client nichts gesetzt ist
    prune="$(jq -r 'if .prune == true then "true" else "false" end' <<<"$client")"
    compact="$(jq -r 'if .compact == false then "false" else "true" end' <<<"$client")"
    check="$(c .check)"; check="${check:-never}"
    check_data="$(jq -r 'if .check_data == true then "true" else "false" end' <<<"$client")"

    run_check=false
    [[ "$check" == "daily" || "$check" == "$today" ]] && run_check=true
    [[ "$check" != "never" && "${FORCE_CHECK:-}" == "1" ]] && run_check=true

    if [[ ! -f "${repo}/config" ]]; then
        state="leer"
        msg="Noch kein Borg-Repo (borg init vom Client fehlt)."
    else
        export BORG_PASSPHRASE
        BORG_PASSPHRASE="$(c .passphrase)"

        if [[ "$prune" == "true" ]]; then
            keep=()
            [[ -n "$(c .keep_within)" ]] && keep+=("--keep-within=$(c .keep_within)")
            for k in hourly daily weekly monthly yearly; do
                v="$(c ".keep_${k}")"
                [[ -n "$v" && "$v" != "0" ]] && keep+=("--keep-${k}=${v}")
            done
            if (( ${#keep[@]} == 0 )); then
                state="fehler"
                msg="prune ist an, aber keine keep_*-Regel gesetzt. Übersprungen (würde alles löschen)."
            else
                glob=()
                [[ -n "$(c .prune_glob)" ]] && glob=(--glob-archives "$(c .prune_glob)")
                log "[$name] prune ${keep[*]} ${glob[*]}"
                if out="$(as_borg borg prune --lock-wait 1800 "${keep[@]}" "${glob[@]}" "$repo" 2>&1)"; then
                    done_steps+=(prune)
                else
                    state="fehler"; msg="prune: $(last_line "$out")"
                fi
            fi
        fi

        if [[ "$state" == "ok" && "$compact" == "true" ]]; then
            log "[$name] compact"
            if out="$(as_borg borg compact --lock-wait 1800 "$repo" 2>&1)"; then
                done_steps+=(compact)
            else
                state="fehler"; msg="compact: $(last_line "$out")"
            fi
        fi

        if [[ "$state" == "ok" && "$run_check" == "true" ]]; then
            if [[ "$check_data" == "true" ]]; then
                log "[$name] check --verify-data"
                args=(--verify-data)
            else
                log "[$name] check --repository-only"
                args=(--repository-only)
            fi
            if out="$(as_borg borg check --lock-wait 1800 "${args[@]}" "$repo" 2>&1)"; then
                done_steps+=(check)
            else
                state="fehler"; msg="check: $(last_line "$out")"
            fi
        fi
        unset BORG_PASSPHRASE
    fi

    if [[ "$state" == "fehler" ]]; then
        overall="fehler"; warn "[$name] $msg"
    elif [[ -n "$msg" ]]; then
        log "[$name] $msg"
    fi
    steps="$(IFS=,; echo "${done_steps[*]}")"
    results="$(jq -c --arg n "$name" --arg s "$state" --arg m "$msg" --arg d "$steps" \
        '. + [{name: $n, state: $s, message: $m, steps: ($d | split(",") | map(select(. != "")))}]' <<<"$results")"
done < <(clients_json)

jq -n --arg t "$(date -Iseconds)" --arg s "$overall" --argjson r "$results" \
    '{last_run: $t, state: $s, repos: $r}' >"$STATUS_FILE"
log "Wartung beendet: $overall"
[[ "$overall" == "ok" ]]
