#!/bin/sh
# Refresh the embedded training game from a checkout of repo ird-app (yuezheng21-code/ird-app).
# Usage: scripts/sync_training_game.sh /path/to/ird-app
set -e
SRC="${1:?usage: scripts/sync_training_game.sh /path/to/ird-app}/www"
DST="$(cd "$(dirname "$0")/.." && pwd)/frontend/public/lrd"
[ -f "$SRC/index.html" ] || { echo "no index.html in $SRC" >&2; exit 1; }
rm -rf "$DST" && mkdir -p "$DST" && cp -R "$SRC/." "$DST/"
echo "copied $(find "$DST" -type f | wc -l) files to $DST"
