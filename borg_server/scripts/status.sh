#!/bin/bash
# Status-Sensoren über die Supervisor-API in Home Assistant setzen.
# Ohne SUPERVISOR_TOKEN (z. B. im lokalen Test) nur Ausgabe ins Log.
set -uo pipefail
# shellcheck source=common.sh
source "$(dirname "$0")/common.sh"

push_state() {
    local entity="$1" state="$2" attrs="$3" body
    body="$(jq -cn --arg s "$state" --argjson a "$attrs" '{state: $s, attributes: $a}')"
    if [[ -z "${SUPERVISOR_TOKEN:-}" ]]; then
        [[ "${STATUS_DEBUG:-}" == "1" ]] && log "status $entity = $body"
        return 0
    fi
    curl -fsS -o /dev/null -X POST \
        -H "Authorization: Bearer ${SUPERVISOR_TOKEN}" \
        -H "Content-Type: application/json" \
        -d "$body" "http://supervisor/core/api/states/${entity}" \
        || warn "Sensor $entity konnte nicht gesetzt werden."
}

if is_mounted; then
    read -r total used avail < <(df -B1 --output=size,used,avail "$MOUNT_POINT" | tail -n1)
    gib() { awk -v b="$1" 'BEGIN { printf "%.1f", b / 1073741824 }'; }
    push_state sensor.borg_server_disk_free "$(gib "$avail")" "$(jq -cn \
        --arg t "$(gib "$total")" --arg u "$(gib "$used")" \
        '{friendly_name: "Borg Server freier Platz", unit_of_measurement: "GiB",
          device_class: "data_size", state_class: "measurement",
          total_gib: ($t|tonumber), used_gib: ($u|tonumber), icon: "mdi:harddisk"}')"
else
    push_state sensor.borg_server_disk_free unavailable \
        '{"friendly_name":"Borg Server freier Platz","unit_of_measurement":"GiB","device_class":"data_size"}'
fi

if [[ -f "${STATE_DIR}/maintenance.json" ]]; then
    m="$(cat "${STATE_DIR}/maintenance.json")"
    push_state sensor.borg_server_maintenance "$(jq -r '.state' <<<"$m")" "$(jq -c \
        '{friendly_name: "Borg Server Wartung", icon: "mdi:broom",
          last_run: .last_run, checked: .checked, repos: .repos}' <<<"$m")"
fi

# Letzter Schreibzugriff je Repo: index.* wird bei jedem Commit neu geschrieben.
while IFS= read -r client; do
    name="$(jq -r '.name' <<<"$client")"
    repo="${REPO_ROOT}/${name}"
    entity="sensor.borg_server_${name//-/_}_last_write"
    if is_mounted && [[ -f "${repo}/config" ]]; then
        ts="$(find "$repo" -maxdepth 1 -name 'index.*' -printf '%T@\n' | sort -n | tail -n1)"
        size="$(du -sb "$repo" | cut -f1)"
        iso=""
        [[ -n "$ts" ]] && iso="$(date -Iseconds -d "@${ts%.*}")"
        push_state "$entity" "${iso:-unknown}" "$(jq -cn --arg n "$name" --arg s "$size" \
            '{friendly_name: ("Borg " + $n + " letzter Schreibzugriff"), device_class: "timestamp",
              size_gib: (($s|tonumber) / 1073741824 * 10 | round / 10), icon: "mdi:archive-clock"}')"
    else
        push_state "$entity" unknown "$(jq -cn --arg n "$name" \
            '{friendly_name: ("Borg " + $n + " letzter Schreibzugriff"), device_class: "timestamp"}')"
    fi
done < <(clients_json)
