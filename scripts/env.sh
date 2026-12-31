#!/bin/sh
# Sourced by the other scripts: where things are on the SBC.
# shellcheck disable=SC2034
PLUGIN_DIR="${OC_PLUGIN_DIR:-$PLUGIN_DIR}"
PYTHON="$(command -v python3 || echo /usr/bin/python3)"
DATA_DIR="$HOME/printer_data/oc_cfg_sync_data"
CONFIG_DIR="${OC_CONFIG_DIR:-$HOME/printer_data/config}"
MY_NAME="$(ip -4 route get 192.0.2.1 2>/dev/null | sed -n 's/.* src \([0-9.]*\).*/\1/p' | head -n 1)"
ICON="M19,8L15,12H18A6,6 0 0,1 12,18C11,18 10.03,17.75 9.2,17.3L7.74,18.76C8.97,19.54 10.43,20 12,20A8,8 0 0,0 20,12H23M6,12A6,6 0 0,1 12,6C13,6 13.97,6.25 14.8,6.7L16.26,5.24C15.03,4.46 13.57,4 12,4A8,8 0 0,0 4,12H1L5,16L9,12"
if ( : < /dev/tty > /dev/tty ) 2>/dev/null; then TTY=1; else TTY=0; fi
# oc-plugin shows the output of the scripts only at the end: what must be seen now goes to the terminal
say() { if [ "$TTY" = 1 ]; then printf '%s\n' "$*" > /dev/tty; [ ! -t 1 ] || return 0; fi; printf '%s\n' "$*"; }
menu() { NAVI="$CONFIG_DIR/.theme/navi.json" NAVI_HOST="$MY_NAME" "$PYTHON" -I "$PLUGIN_DIR/scripts/oc_navi.py" "$1" "Config Sync" 8791 "/" "$ICON" 92 || true; }
