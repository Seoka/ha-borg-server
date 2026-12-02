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

trust_extra_ca_before_first_download() {
    cp "$CA" "$ctx/extra-ca.crt"
    sed -i '/^FROM /a COPY extra-ca.crt /tmp/extra-ca.crt\nRUN cat /tmp/extra-ca.crt >> /etc/ssl/certs/ca-certificates.crt' "$ctx/Dockerfile"
}

build_test_client_image() {
    cli_ctx="$(mktemp -d)"
    trap 'rm -rf "$ctx" "$cli_ctx"' EXIT
    printf 'FROM %s\nRUN apk add --no-cache openssh-client-default mosquitto-clients curl py3-pytest py3-pytest-cov\n' "$TAG" >"$cli_ctx/Dockerfile"
    docker build --network host "${proxy_build_args[@]}" -t "${TAG}-client" "$cli_ctx"
}

[[ -n "$CA" ]] && trust_extra_ca_before_first_download
proxy_build_args=(${HTTPS_PROXY:+--build-arg "HTTPS_PROXY=$HTTPS_PROXY" --build-arg "https_proxy=$HTTPS_PROXY"})
docker build --network host "${proxy_build_args[@]}" -t "$TAG" "$ctx"
build_test_client_image
