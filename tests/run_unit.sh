#!/usr/bin/env bash
# Unit-/Integrationstests (pytest) in Docker unter Python 3.10 und 3.13.
# Das Test-Image enthält Mosquitto (Drucker-Simulator für die MQTT-Integrationstests).
#
#   tests/run_unit.sh                 # beide Versionen
#   tests/run_unit.sh 3.13 -k planner # nur 3.13, pytest-Argumente durchreichen
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VERSIONS=(3.10 3.13)
if [[ "${1:-}" =~ ^3\.[0-9]+$ ]]; then VERSIONS=("$1"); shift; fi
rc=0
for v in "${VERSIONS[@]}"; do
    echo "==> Python $v"
    docker build -q -f "$ROOT/tests/Dockerfile.test" --build-arg PYTHON_VERSION="$v" -t "pcc-test:$v" "$ROOT" >/dev/null
    # /tmp als tmpfs: SQLite-fsync auf langsamen Platten bremst sonst stark
    docker run --rm --tmpfs /tmp:exec -u "$(id -u):$(id -g)" -e HOME=/tmp -v "$ROOT":/src -w /src \
        "pcc-test:$v" python -m pytest -q -p no:cacheprovider "$@" || rc=1
done
exit $rc
