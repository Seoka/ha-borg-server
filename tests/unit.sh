#!/bin/bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Unit-Tests (pytest) im Client-Image: echtes borg, echtes Python der App, ohne Platte und ohne Docker-im-Docker.
# Abdeckung: borg_server/app/borgsrv, Mindestwert in tests/unit/.coveragerc (fail_under).
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
TAG="${TAG:-borg-server:test}"
docker run --rm -v "$ROOT:/src:ro" -w /tmp --entrypoint sh "${TAG}-client" -c '
    set -e
    cp -r /src /work && chmod -R a+rX /work && mkdir -m 1777 /tmp/cov && cd /work
    python3 -m pytest -q -p no:cacheprovider tests/unit \
        --cov --cov-config=tests/unit/.coveragerc --cov-report=term-missing:skip-covered "$@"
' sh "$@"
