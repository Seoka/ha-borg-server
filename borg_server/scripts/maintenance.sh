#!/bin/bash
# Lokale Wartung aller Repos: prune + compact, am Prüftag zusätzlich check.
# Läuft lokal (nicht über borg serve), daher wirkt append-only hier nicht.
set -uo pipefail
# shellcheck source=common.sh
source "$(dirname "$0")/common.sh"

STATUS_FILE="${STATE_DIR}/maintenance.json"
mkdir -p "$STATE_DIR"

is_mounted || die "Platte nicht eingehängt, Wartung übersprungen."

keep_args=()
for k in daily weekly monthly yearly; do
    v="$(opt ".maintenance.keep_${k}")"
    [[ -n "$v" && "$v" != "0" ]] && keep_args+=("--keep-${k}=${v}")
done

check_day="$(opt '.maintenance.check_weekday')"
today="$(LC_ALL=C date +%a | tr '[:upper:]' '[:lower:]')"
run_check=false
[[ "$check_day" == "$today" || "${FORCE_CHECK:-}" == "1" ]] && run_check=true

as_borg() { su-exec "$BORG_USER" env BORG_PASSPHRASE="${BORG_PASSPHRASE:-}" "$@"; }

results="[]"
overall="ok"
log "Wartung startet (check: $run_check)."

while IFS= read -r client; do
    name="$(jq -r '.name' <<<"$client")"
    prune="$(jq -r 'if .prune == false then "false" else "true" end' <<<"$client")"
    repo="${REPO_ROOT}/${name}"
    msg=""
    state="ok"

    if [[ ! -f "${repo}/config" ]]; then
        state="leer"
        msg="Noch kein Borg-Repo (borg init vom Client fehlt)."
    else
        export BORG_PASSPHRASE
        BORG_PASSPHRASE="$(jq -r '.passphrase // empty' <<<"$client")"

        if [[ "$prune" == "true" && ${#keep_args[@]} -gt 0 ]]; then
            log "[$name] prune ${keep_args[*]}"
            if ! out="$(as_borg borg prune --lock-wait 1800 "${keep_args[@]}" "$repo" 2>&1)"; then
                state="fehler"; msg="prune: ${out##*$'\n'}"
            else
                log "[$name] compact"
                if ! out="$(as_borg borg compact --lock-wait 1800 "$repo" 2>&1)"; then
                    state="fehler"; msg="compact: ${out##*$'\n'}"
                fi
            fi
        fi

        if [[ "$run_check" == "true" && "$state" == "ok" ]]; then
            log "[$name] check --repository-only"
            if ! out="$(as_borg borg check --repository-only --lock-wait 1800 "$repo" 2>&1)"; then
                state="fehler"; msg="check: ${out##*$'\n'}"
            fi
        fi
        unset BORG_PASSPHRASE
    fi

    [[ "$state" == "fehler" ]] && { overall="fehler"; warn "[$name] $msg"; }
    [[ -n "$msg" && "$state" != "fehler" ]] && log "[$name] $msg"
    results="$(jq -c --arg n "$name" --arg s "$state" --arg m "$msg" \
        '. + [{name: $n, state: $s, message: $m}]' <<<"$results")"
done < <(clients_json)

jq -n --arg t "$(date -Iseconds)" --arg s "$overall" --argjson r "$results" --argjson c "$run_check" \
    '{last_run: $t, state: $s, checked: $c, repos: $r}' >"$STATUS_FILE"
log "Wartung beendet: $overall"
[[ "$overall" == "ok" ]]
