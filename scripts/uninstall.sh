#!/bin/sh
# Removes only what this plugin wrote: the menu entry. Settings and backups stay.
set -u
PLUGIN_DIR="$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd)"
# shellcheck source=/dev/null
. "$PLUGIN_DIR/scripts/env.sh"
menu remove
echo "Settings kept in $DATA_DIR, backups in $CONFIG_DIR/oc-cfg-sync-backup"
exit 0
