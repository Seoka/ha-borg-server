#!/bin/bash
# Gemeinsame Funktionen. Wird von den anderen Skripten per "source" geladen.

OPTIONS_FILE="${OPTIONS_FILE:-/data/options.json}"
MOUNT_POINT="${MOUNT_POINT:-/backup-disk}"
export REPO_ROOT="${MOUNT_POINT}/repos"
STATE_DIR="${STATE_DIR:-/data/state}"
export BORG_USER="borg"

# Borg-Umgebung für lokale Wartung (Cache auf der Platte, nicht in /data)
export BORG_BASE_DIR="${MOUNT_POINT}/.borg-home"
export BORG_CACHE_DIR="${MOUNT_POINT}/.borg-cache"
export BORG_UNKNOWN_UNENCRYPTED_REPO_ACCESS_IS_OK=yes
export BORG_RELOCATED_REPO_ACCESS_IS_OK=yes

log()  { echo "[$(date '+%Y-%m-%d %H:%M:%S')] $*"; }
warn() { log "WARNUNG: $*" >&2; }
die()  { log "FEHLER: $*" >&2; exit 1; }

# Option lesen; leere Ausgabe, wenn nicht gesetzt.
opt() { jq -r "${1} // empty" "${OPTIONS_FILE}"; }

# Alle Clients als kompakte JSON-Zeilen
clients_json() { jq -c '.clients // [] | .[]' "${OPTIONS_FILE}"; }

is_mounted() { mountpoint -q "${MOUNT_POINT}"; }

# Nach dem Formatieren "Löschen" in der eigenen Konfiguration ausschalten,
# damit ein Neustart die Platte nicht noch einmal löscht. Liest die
# gespeicherten Optionen (mit !secret-Verweisen) und schreibt sie zurück.
reset_format_options() {
    local api="${SUPERVISOR_URL:-http://supervisor}/addons/self" current
    if [[ -z "${SUPERVISOR_TOKEN:-}" ]]; then
        warn "Kein Supervisor-Zugriff: 'Löschen und formatieren' bitte selbst ausschalten."
        return 0
    fi
    current="$(curl -fsS -H "Authorization: Bearer ${SUPERVISOR_TOKEN}" "${api}/info" | jq -c '.data.options')" \
        && [[ -n "$current" && "$current" != "null" && "$current" != "{}" ]] \
        || { warn "Optionen konnten nicht gelesen werden. Bitte 'Löschen und formatieren' selbst ausschalten."; return 0; }
    if jq -c '{options: (del(.format_disk) | .format_erase = false | .format_confirm = "")}' <<<"$current" \
        | curl -fsS -o /dev/null -X POST -H "Authorization: Bearer ${SUPERVISOR_TOKEN}" \
            -H "Content-Type: application/json" -d @- "${api}/options"; then
        log "Formatieren in der Konfiguration ausgeschaltet."
    else
        warn "Optionen konnten nicht zurückgesetzt werden. Bitte 'Löschen und formatieren' selbst ausschalten."
    fi
}
