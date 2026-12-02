#!/bin/bash
# SPDX-License-Identifier: GPL-3.0-or-later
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

# Hinter einem Proxy (z. B. lokale Sandbox) den Proxy an apk/pip weiterreichen
proxy=(${HTTPS_PROXY:+--build-arg "HTTPS_PROXY=$HTTPS_PROXY" --build-arg "https_proxy=$HTTPS_PROXY"})
docker build --network host "${proxy[@]}" -t "$TAG" "$ctx"

# Client-Image für Integrations- und Unit-Tests (borg + ssh-Client + pytest)
cli_ctx="$(mktemp -d)"
trap 'rm -rf "$ctx" "$cli_ctx"' EXIT
printf 'FROM %s\nRUN apk add --no-cache openssh-client-default mosquitto-clients curl py3-pytest py3-pytest-cov\n' "$TAG" >"$cli_ctx/Dockerfile"
docker build --network host "${proxy[@]}" -t "${TAG}-client" "$cli_ctx"
