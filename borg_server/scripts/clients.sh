#!/bin/bash
# Repos anlegen und authorized_keys mit erzwungenem "borg serve" schreiben.
set -euo pipefail
# shellcheck source=common.sh
source "$(dirname "$0")/common.sh"

AUTH_FILE="/etc/ssh/authorized_keys/${BORG_USER}"
tmp_auth="$(mktemp)"
tmp_key="$(mktemp)"
trap 'rm -f "$tmp_auth" "$tmp_key"' EXIT

count=0
declare -A seen=()

while IFS= read -r client; do
    name="$(jq -r '.name' <<<"$client")"
    key="$(jq -r '.public_key' <<<"$client")"
    append_only="$(jq -r '.append_only' <<<"$client")"
    quota="$(jq -r '.storage_quota // empty' <<<"$client")"
    from="$(jq -r '.allowed_from // empty' <<<"$client")"

    [[ -z "${seen[$name]:-}" ]] || die "Client-Name '$name' ist doppelt."
    seen[$name]=1

    # Nur ein nackter Key "typ base64 [kommentar]", keine eigenen Optionen
    [[ "$key" =~ ^(ssh-ed25519|ssh-rsa|ecdsa-sha2-nistp(256|384|521)|sk-ssh-ed25519@openssh.com)\ [A-Za-z0-9+/=]+(\ [^\"]*)?$ ]] \
        || die "Client '$name': public_key ist kein gültiger einzeiliger SSH-Public-Key."
    printf '%s\n' "$key" >"$tmp_key"
    ssh-keygen -l -f "$tmp_key" >/dev/null 2>&1 || die "Client '$name': public_key lässt sich nicht lesen."

    if [[ -n "$from" ]]; then
        [[ "$from" =~ ^[0-9A-Fa-f.:/,*]+$ ]] || die "Client '$name': allowed_from enthält ungültige Zeichen."
    fi

    repo="${REPO_ROOT}/${name}"
    if [[ ! -d "$repo" ]]; then
        mkdir -p "$repo"
        log "Repo-Verzeichnis für '$name' angelegt: $repo"
    fi
    chown "$BORG_USER:$BORG_USER" "$repo"
    chmod 0700 "$repo"

    cmd="borg serve --restrict-to-repository ${repo}"
    [[ "$append_only" == "true" ]] && cmd+=" --append-only"
    [[ -n "$quota" ]] && cmd+=" --storage-quota ${quota}"

    opts="restrict,command=\"${cmd}\""
    [[ -n "$from" ]] && opts+=",from=\"${from}\""

    printf '%s %s\n' "$opts" "$key" >>"$tmp_auth"
    log "Client '$name': $(ssh-keygen -l -f "$tmp_key" | awk '{print $2}'), append_only=${append_only}${quota:+, quota=$quota}${from:+, from=$from}"
    count=$((count + 1))
done < <(clients_json)

install -o root -g root -m 0644 "$tmp_auth" "$AUTH_FILE"
(( count > 0 )) || warn "Keine Clients konfiguriert. Niemand kann sich verbinden."
log "$count Client(s) aktiv."
