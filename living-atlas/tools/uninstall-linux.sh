#!/usr/bin/env bash
# Remove a user-level install made by tools/install-linux.sh.
set -eu
PREFIX="${XDG_DATA_HOME:-$HOME/.local/share}/living-atlas"
if [ "${1:-}" = "--prefix" ]; then PREFIX="$2"; fi
rm -rf "$PREFIX"
rm -f "${XDG_DATA_HOME:-$HOME/.local/share}/applications/living-atlas.desktop"
DESKTOP_DIR="$(xdg-user-dir DESKTOP 2>/dev/null || echo "$HOME/Desktop")"
rm -f "$DESKTOP_DIR/living-atlas.desktop"
echo "removed $PREFIX and its menu entry"
