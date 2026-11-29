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
    if jq -c '{options: (.format_erase = false | .format_confirm = "")}' <<<"$current" \
        | curl -fsS -o /dev/null -X POST -H "Authorization: Bearer ${SUPERVISOR_TOKEN}" \
            -H "Content-Type: application/json" -d @- "${api}/options"; then
        log "Formatieren in der Konfiguration ausgeschaltet."
    else
        warn "Optionen konnten nicht zurückgesetzt werden. Bitte 'Löschen und formatieren' selbst ausschalten."
    fi
}

# Im privilegierten Container wird /dev nur beim Start befüllt. Neu
# angelegte Partitionen fehlen dort, daher Gerätedatei aus /sys erzeugen.
ensure_node() {
    local dev="$1" name majmin
    [[ -b "$dev" ]] && return 0
    name="$(basename "$dev")"
    [[ -r "/sys/class/block/${name}/dev" ]] || return 1
    majmin="$(cat "/sys/class/block/${name}/dev")"
    mknod "$dev" b "${majmin%%:*}" "${majmin##*:}"
}

# Systemplatte von Home Assistant OS erkennen (Partitionen hassos-*)
# Kann der Container das Gerät wirklich lesen? Im Schutzmodus gibt der
# Supervisor nur das ausgewählte Gerät frei, Partitionen nicht (EPERM).
can_read() { dd if="$1" of=/dev/null bs=4096 count=1 status=none 2>/dev/null; }

# Systemplatte erkennen: Dateisystem-Labels hassos-* ODER GPT-Partitionsnamen
# hassos-* (aus der Partitionstabelle der Platte gelesen, funktioniert auch
# ohne Zugriff auf die Partitionen). Nicht lesbare Platte gilt als Systemplatte.
is_system_disk() {
    local disk="$1" labels names
    can_read "$disk" || return 0
    labels="$(lsblk -lnpo LABEL,PARTLABEL "$disk" 2>/dev/null || true)"
    names="$(sgdisk -p "$disk" 2>/dev/null || true)"
    [[ "$labels" == *hassos* || "$names" == *hassos* ]]
}

# Alle Partitionen einer Platte lesbar? Sonst ist ihr Inhalt unbekannt.
unreadable_parts() {
    local disk="$1" p
    while IFS= read -r p; do
        [[ "$p" == "$disk" ]] && continue
        ensure_node "$p" || true
        can_read "$p" || echo "$p"
    done < <(lsblk -lnpo NAME "$disk" 2>/dev/null)
}

export PROTECTION_HINT="Im Schutzmodus gibt Home Assistant nur das ausgewählte Gerät frei, nicht seine Partitionen. Bitte für diese App den Schutzmodus ausschalten (App-Seite, Info) und neu starten."

# Wert aus dem Geräte-Auswahlfeld in /dev/<name> auflösen. Der Supervisor
# liefert z. B. /dev/sdb oder /dev/disk/by-id/usb-...; Symlinks gibt es im
# Container nicht immer, dann hilft die udev-Datenbank.
resolve_device() {
    local value="$1" link f majmin
    if [[ -e "$value" ]]; then
        readlink -f "$value"
        return 0
    fi
    link="${value#/dev/}"
    f="$(grep -lxF "S:${link}" /run/udev/data/b* 2>/dev/null | head -n1 || true)"
    [[ -n "$f" ]] || return 1
    majmin="${f##*/b}"
    echo "/dev/$(basename "$(readlink -f "/sys/dev/block/${majmin}")")"
}

dev_type() {
    local t
    t="$(lsblk -dno TYPE "$1" 2>/dev/null | head -n1)"
    [[ "$t" == "loop" && "${BORG_SERVER_TEST_ALLOW_LOOP:-}" == "1" ]] && t="disk"
    echo "$t"
}

# Ganze Platte zur Auswahl (bei Partition: die Platte dazu)
parent_disk() {
    local dev="$1" pk
    if [[ "$(dev_type "$dev")" == "part" ]]; then
        pk="$(lsblk -dno PKNAME "$dev" | head -n1)"
        echo "/dev/${pk}"
    else
        echo "$dev"
    fi
}

