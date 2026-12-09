#!/usr/bin/env bash
# Put a clickable Living Atlas launcher on the desktop and in the app menu.
#
#   tools/make-launcher.sh              install (if needed) and write the launcher
#   tools/make-launcher.sh --no-install only write the launcher files
#   tools/make-launcher.sh --remove     remove the launcher files
#
# A user-level install only: nothing here uses sudo or writes outside $HOME.
set -eu
cd "$(dirname "$0")/.."
PROJECT_DIR="$(pwd)"
PREFIX="${XDG_DATA_HOME:-$HOME/.local/share}/living-atlas"
DATA_DIR="${XDG_DATA_HOME:-$HOME/.local/share}"
ICON_DIR="$DATA_DIR/icons/hicolor/scalable/apps"
MENU_DIR="$DATA_DIR/applications"
DESKTOP_DIR="$(xdg-user-dir DESKTOP 2>/dev/null || echo "$HOME/Desktop")"
INSTALL=1
REMOVE=0

while [ $# -gt 0 ]; do
  case "$1" in
    --no-install) INSTALL=0; shift ;;
    --remove) REMOVE=1; shift ;;
    --prefix) PREFIX="$2"; shift 2 ;;
    *) echo "unknown option: $1" >&2; exit 2 ;;
  esac
done

if [ "$REMOVE" -eq 1 ]; then
  rm -f "$MENU_DIR/living-atlas.desktop" "$DESKTOP_DIR/living-atlas.desktop" \
        "$ICON_DIR/living-atlas.svg"
  echo "removed the menu entry, the desktop shortcut and the icon"
  echo "the app itself is still installed; remove it with tools/uninstall-linux.sh"
  exit 0
fi

if [ ! -x "$PREFIX/living-atlas" ]; then
  if [ "$INSTALL" -eq 0 ]; then
    echo "no install at $PREFIX. Run tools/install-linux.sh first." >&2
    exit 2
  fi
  echo "no install found; running tools/install-linux.sh first"
  ./tools/install-linux.sh --prefix "$PREFIX" --no-menu --no-shortcut
fi

mkdir -p "$ICON_DIR" "$MENU_DIR"
cp "$PROJECT_DIR/assets/icon.svg" "$ICON_DIR/living-atlas.svg"

write_entry() {
  cat > "$1" <<EOF
[Desktop Entry]
Type=Application
Version=1.0
Name=Living Atlas
GenericName=World atlas
Comment=World atlas, museum gallery and cultural-evolution lab
Exec=$PREFIX/living-atlas
Path=$PREFIX/app
Icon=living-atlas
Terminal=false
StartupNotify=true
Categories=Education;Science;Geography;
Keywords=atlas;globe;museum;history;language;
EOF
  chmod +x "$1"
}

write_entry "$MENU_DIR/living-atlas.desktop"
echo "menu entry: $MENU_DIR/living-atlas.desktop"

if [ -d "$DESKTOP_DIR" ]; then
  write_entry "$DESKTOP_DIR/living-atlas.desktop"
  # GNOME and KDE ask before running a desktop file they did not create.
  gio set "$DESKTOP_DIR/living-atlas.desktop" metadata::trusted true 2>/dev/null || true
  echo "desktop shortcut: $DESKTOP_DIR/living-atlas.desktop"
else
  echo "no desktop folder at $DESKTOP_DIR; skipped the shortcut"
fi

echo "icon: $ICON_DIR/living-atlas.svg"
echo "start it from the menu, from the desktop icon, or with: $PREFIX/living-atlas"
