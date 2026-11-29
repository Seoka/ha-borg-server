#!/bin/bash
# Baut das Image lokal. Optional: Pfad zu einem zusätzlichen CA-Bundle
# (z. B. hinter einem TLS-Proxy). Das Bundle landet nicht im Repo.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
TAG="${TAG:-borg-server:test}"
CA="${1:-}"

ctx="$(mktemp -d)"
trap 'rm -rf "$ctx"' EXIT
cp -r "$ROOT/borg_server/." "$ctx/"

if [[ -n "$CA" ]]; then
    cp "$CA" "$ctx/extra-ca.crt"
    # CA vor dem apk-Schritt einbinden, nur für diesen lokalen Build
    sed -i '/^FROM /a COPY extra-ca.crt /tmp/extra-ca.crt\nRUN cat /tmp/extra-ca.crt >> /etc/ssl/certs/ca-certificates.crt' "$ctx/Dockerfile"
fi

docker build --network host -t "$TAG" "$ctx"

# Client-Image für den Integrationstest (borg + ssh-Client)
cli_ctx="$(mktemp -d)"
trap 'rm -rf "$ctx" "$cli_ctx"' EXIT
printf 'FROM %s\nRUN apk add --no-cache openssh-client-default mosquitto-clients curl\n' "$TAG" >"$cli_ctx/Dockerfile"
docker build --network host -t "${TAG}-client" "$cli_ctx"
