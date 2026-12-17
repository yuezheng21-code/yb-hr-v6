#!/bin/sh
# Usage: scripts/sync_training_game.sh /path/to/ird-app FULL_COMMIT_SHA
set -eu
src="${1:?pass the ird-app checkout path}"
rev="${2:?pass a reviewed full ird-app commit SHA}"
case "$rev" in *[!0-9a-f]*|'') echo "Expected a full lowercase commit SHA" >&2; exit 1;; esac
[ "${#rev}" -eq 40 ] || { echo "Expected a 40-character commit SHA" >&2; exit 1; }
[ "$(git -C "$src" rev-parse --verify "$rev^{commit}")" = "$rev" ]
root="$(CDPATH='' cd -- "$(dirname "$0")/.." && pwd)"
dst="$root/frontend/public/lrd"
stage="$(mktemp -d)"
trap 'rm -rf "$stage"' EXIT
git -C "$src" archive --format=tar --output="$stage/game.tar" "$rev" www/
tar -xf "$stage/game.tar" -C "$stage"
test -f "$stage/www/index.html"
test -f "$stage/www/handbook-exercises.js"
rm -rf "$dst"
mv "$stage/www" "$dst"
printf '%s\n' "$rev" > "$root/scripts/training-game-source.txt"
printf 'Synced ird-app %s\n' "$rev"
