#!/bin/sh
# OC Tunneled Config Sync - loader of the service (Python, standard library)
set -eu
PLUGIN_DIR="$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd)"
# shellcheck source=/dev/null
. "$PLUGIN_DIR/scripts/env.sh"
export PYTHONDONTWRITEBYTECODE=1
exec "$PYTHON" "$PLUGIN_DIR/app/cfg_sync.py" --data-dir "$DATA_DIR" --port 8791
