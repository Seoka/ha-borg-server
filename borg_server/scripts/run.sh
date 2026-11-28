#!/bin/bash
# Einstiegspunkt: Platte einhängen, Clients einrichten, sshd + Zeitplan starten.
set -euo pipefail
DIR="$(dirname "$0")"
# shellcheck source=common.sh
source "${DIR}/common.sh"

STATUS_INTERVAL="${STATUS_INTERVAL:-600}"
pids=()

shutdown() {
    log "Stoppe ..."
    trap - TERM INT
    [[ ${#pids[@]} -gt 0 ]] && kill "${pids[@]}" 2>/dev/null || true
    # laufende borg-Prozesse sauber beenden lassen
    pkill -TERM -x borg 2>/dev/null || true
    for _ in $(seq 1 60); do pgrep -x borg >/dev/null || break; sleep 1; done
    wait 2>/dev/null || true
    "${DIR}/disk.sh" umount || true
    exit 0
}
trap shutdown TERM INT

[[ -f "$OPTIONS_FILE" ]] || die "$OPTIONS_FILE fehlt."
disk="$(opt '.disk')"
label="$(opt '.label')"
label="${label:-borgbackup}"
fs="$(opt '.filesystem')"
fs="${fs:-ext4}"

"${DIR}/disk.sh" list

# Ohne gewählte Platte: nur anzeigen, was auf den Platten liegt, und beenden.
if [[ -z "$disk" ]]; then
    log "Keine Platte gewählt. Inhalt der vorhandenen Platten (nur lesend geprüft):"
    "${DIR}/inspect.sh" all || true
    log "Platte in der Konfiguration auswählen und die App neu starten."
    exit 0
fi

if [[ "$(opt '.format_erase')" == "true" ]]; then
    log "Inhalt der Platte VOR dem Löschen:"
    "${DIR}/inspect.sh" "$disk" || true
    "${DIR}/disk.sh" format "$disk" "$(opt '.format_confirm')" "$fs" "$label"
    reset_format_options
fi

# Ohne eingehängte Platte startet kein sshd, damit nie in den Container geschrieben wird.
"${DIR}/disk.sh" mount "$disk" "$(opt '.mount_options')"
"${DIR}/disk.sh" spindown "$(opt '.hdd_idle_minutes')" "$disk" || true

# Host-Keys einmalig erzeugen und in /data behalten
mkdir -p /data/ssh "$STATE_DIR"
[[ -f /data/ssh/ssh_host_ed25519_key ]] || ssh-keygen -q -t ed25519 -N '' -f /data/ssh/ssh_host_ed25519_key
[[ -f /data/ssh/ssh_host_rsa_key ]]     || ssh-keygen -q -t rsa -b 4096 -N '' -f /data/ssh/ssh_host_rsa_key
chmod 0600 /data/ssh/ssh_host_*_key
log "Host-Key: $(ssh-keygen -l -f /data/ssh/ssh_host_ed25519_key.pub)"

"${DIR}/clients.sh"

/usr/sbin/sshd -t || die "sshd-Konfiguration ungültig."
/usr/sbin/sshd -D -e &
pids+=($!)
log "sshd läuft (Container-Port 22)."

# Status regelmäßig melden
(
    while true; do
        "${DIR}/status.sh" || true
        sleep "$STATUS_INTERVAL"
    done
) &
pids+=($!)

# Wartung täglich zur eingestellten Uhrzeit
(
    while true; do
        target="$(opt '.maintenance_time')"
        now="$(date +%s)"
        next="$(date -d "today ${target}" +%s)"
        (( next <= now )) && next="$(date -d "tomorrow ${target}" +%s)"
        log "Nächste Wartung: $(date -d "@${next}" '+%Y-%m-%d %H:%M')"
        sleep $(( next - now ))
        "${DIR}/maintenance.sh" || true
        "${DIR}/status.sh" || true
    done
) &
pids+=($!)

# Endet ein Teilprozess (z. B. sshd), endet die App und der Supervisor meldet es.
wait -n "${pids[@]}" || true
warn "Ein Dienst ist beendet worden."
shutdown
