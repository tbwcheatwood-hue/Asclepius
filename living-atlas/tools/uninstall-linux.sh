#!/usr/bin/env bash
# Remove a user-level install made by tools/install-linux.sh.
#
#   tools/uninstall-linux.sh                 remove the default install
#   tools/uninstall-linux.sh --prefix /opt/la
#   tools/uninstall-linux.sh --force         remove a prefix without an install marker
#   tools/uninstall-linux.sh --purge         also delete learner data
#
# Learner data (settings.json, exports/, imported packs) lives in
# <data>/living-atlas, outside the install prefix, and is kept by default.
set -eu

DATA_HOME="${XDG_DATA_HOME:-$HOME/.local/share}"
PREFIX="$DATA_HOME/living-atlas-app"
DATA_DIR="$DATA_HOME/living-atlas"
FORCE=0
PURGE=0
MARKER=".living-atlas-install"

usage() {
  sed -n '2,10p' "$0" | sed 's/^# \{0,1\}//' >&2
  exit 2
}

while [ $# -gt 0 ]; do
  case "$1" in
    --prefix)
      [ $# -ge 2 ] || usage
      PREFIX="$2"
      shift 2 ;;
    --force) FORCE=1; shift ;;
    --purge) PURGE=1; shift ;;
    -h|--help) usage ;;
    *) echo "unknown option: $1" >&2; usage ;;
  esac
done

PREFIX="$(realpath -m -- "$PREFIX" 2>/dev/null || printf '%s\n' "$PREFIX")"
case "$PREFIX" in
  ""|"/") echo "refusing to remove '$PREFIX'" >&2; exit 2 ;;
esac

# A prefix that is already gone is not an error: --purge after an uninstall
# must still be able to remove the learner data.
if [ -d "$PREFIX" ] && [ ! -f "$PREFIX/$MARKER" ] && [ "$FORCE" -eq 0 ]; then
  echo "refusing to remove $PREFIX: no $MARKER file." >&2
  echo "That path was not made by tools/install-linux.sh. Use --force if you are sure." >&2
  exit 2
fi

# Remove only the entries this installer writes, never an arbitrary tree.
rm -rf "$PREFIX/app"
rm -f "$PREFIX/godot-bin" "$PREFIX/godot-bin.new" "$PREFIX/living-atlas" "$PREFIX/$MARKER"
rmdir "$PREFIX" 2>/dev/null || true

# Launchers are removed only when they point at this prefix, so uninstalling a
# second copy does not take the first copy's entries with it.
remove_launcher() {
  local file="$1"
  [ -f "$file" ] || return 0
  if grep -qF "$PREFIX/living-atlas" "$file"; then
    rm -f "$file"
    echo "removed $file"
  fi
}
remove_launcher "$DATA_HOME/applications/living-atlas.desktop"
DESKTOP_DIR="$(xdg-user-dir DESKTOP 2>/dev/null || echo "$HOME/Desktop")"
remove_launcher "$DESKTOP_DIR/living-atlas.desktop"

rm -f "$DATA_HOME/icons/hicolor/scalable/apps/living-atlas.svg"
if command -v gtk-update-icon-cache >/dev/null 2>&1; then
  gtk-update-icon-cache -f -t "$DATA_HOME/icons/hicolor" >/dev/null 2>&1 || true
fi
if command -v update-desktop-database >/dev/null 2>&1; then
  update-desktop-database "$DATA_HOME/applications" >/dev/null 2>&1 || true
fi

if [ "$PURGE" -eq 1 ]; then
  case "$DATA_DIR" in
    ""|"/") echo "refusing to remove '$DATA_DIR'" >&2; exit 2 ;;
  esac
  rm -rf "$DATA_DIR"
  echo "removed the install and the learner data in $DATA_DIR"
else
  echo "removed $PREFIX and its menu entry"
  if [ -d "$DATA_DIR" ]; then
    echo "kept learner data in $DATA_DIR (use --purge to delete it)"
  fi
fi
