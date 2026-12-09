#!/usr/bin/env bash
# Put a clickable Living Atlas launcher on the desktop and in the app menu.
#
#   tools/make-launcher.sh              install (if needed) and write the launcher
#   tools/make-launcher.sh --no-install only write the launcher files
#   tools/make-launcher.sh --remove     remove the launcher files, keep the app and data
#
# A user-level install only: nothing here uses sudo or writes outside $HOME.
# The install prefix and the Godot user-data directory are separate, so removing
# the launcher never touches settings or exports.
set -eu

CALLER_DIR="$(pwd)"
PROJECT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
DATA_HOME="${XDG_DATA_HOME:-$HOME/.local/share}"
PREFIX="$DATA_HOME/living-atlas-app"
ICON_DIR="$DATA_HOME/icons/hicolor/scalable/apps"
MENU_DIR="$DATA_HOME/applications"
DESKTOP_DIR="$(xdg-user-dir DESKTOP 2>/dev/null || echo "$HOME/Desktop")"
INSTALL=1
REMOVE=0

usage() {
  sed -n '2,10p' "$0" | sed 's/^# \{0,1\}//' >&2
  exit 2
}

while [ $# -gt 0 ]; do
  case "$1" in
    --no-install) INSTALL=0; shift ;;
    --remove) REMOVE=1; shift ;;
    --prefix)
      [ $# -ge 2 ] || usage
      case "$2" in
        /*) PREFIX="$2" ;;
        *) PREFIX="$CALLER_DIR/$2" ;;
      esac
      shift 2 ;;
    -h|--help) usage ;;
    *) echo "unknown option: $1" >&2; usage ;;
  esac
done

PREFIX="$(realpath -m -- "$PREFIX" 2>/dev/null || printf '%s\n' "$PREFIX")"

if [ "$REMOVE" -eq 1 ]; then
  rm -f "$MENU_DIR/living-atlas.desktop" "$DESKTOP_DIR/living-atlas.desktop" \
        "$ICON_DIR/living-atlas.svg"
  if command -v gtk-update-icon-cache >/dev/null 2>&1; then
    gtk-update-icon-cache -f -t "$DATA_HOME/icons/hicolor" >/dev/null 2>&1 || true
  fi
  echo "removed the menu entry, the desktop shortcut and the icon"
  echo "the app and the learner data are still installed; remove them with tools/uninstall-linux.sh"
  exit 0
fi

if [ ! -x "$PREFIX/living-atlas" ]; then
  if [ "$INSTALL" -eq 0 ]; then
    echo "no install at $PREFIX. Run tools/install-linux.sh first." >&2
    exit 2
  fi
  echo "no install found; running tools/install-linux.sh first"
  "$PROJECT_DIR/tools/install-linux.sh" --prefix "$PREFIX" --no-menu --no-shortcut
fi

mkdir -p "$ICON_DIR" "$MENU_DIR"
cp "$PROJECT_DIR/assets/icon.svg" "$ICON_DIR/living-atlas.svg"

# Exec is a command line, so a path with spaces is quoted. Path is a plain
# string value; quotes there would become part of the path.
desktop_entry() {
  cat <<EOF
[Desktop Entry]
Type=Application
Version=1.0
Name=Living Atlas
GenericName=World atlas
Comment=World atlas, museum gallery and cultural-evolution lab
Exec="$PREFIX/living-atlas"
Path=$PREFIX/app
Icon=living-atlas
Terminal=false
StartupNotify=true
Categories=Education;
Keywords=atlas;globe;museum;history;language;
EOF
}

desktop_entry > "$MENU_DIR/living-atlas.desktop"
chmod +x "$MENU_DIR/living-atlas.desktop"
if command -v desktop-file-validate >/dev/null 2>&1; then
  desktop-file-validate "$MENU_DIR/living-atlas.desktop" || echo "warning: desktop-file-validate reported a problem" >&2
fi
echo "menu entry: $MENU_DIR/living-atlas.desktop"

if [ -d "$DESKTOP_DIR" ]; then
  desktop_entry > "$DESKTOP_DIR/living-atlas.desktop"
  chmod +x "$DESKTOP_DIR/living-atlas.desktop"
  # GNOME and KDE ask before running a desktop file they did not create.
  gio set "$DESKTOP_DIR/living-atlas.desktop" metadata::trusted true 2>/dev/null || true
  echo "desktop shortcut: $DESKTOP_DIR/living-atlas.desktop"
else
  echo "no desktop folder at $DESKTOP_DIR; skipped the shortcut"
fi

if command -v update-desktop-database >/dev/null 2>&1; then
  update-desktop-database "$MENU_DIR" >/dev/null 2>&1 || true
fi

echo "icon: $ICON_DIR/living-atlas.svg"
echo "start it from the menu, from the desktop icon, or with: $PREFIX/living-atlas"
