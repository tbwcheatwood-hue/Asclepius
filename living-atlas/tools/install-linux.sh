#!/usr/bin/env bash
# Install Living Atlas for the current user.
#
#   tools/install-linux.sh                      install to ~/.local/share/living-atlas
#   tools/install-linux.sh --prefix /opt/la     install somewhere else
#   tools/install-linux.sh --no-menu            skip the application menu entry
#   tools/install-linux.sh --no-shortcut        skip the desktop shortcut
#
# This never installs system packages and never uses sudo. A user-level install
# writes into your home directory only. Remove it with tools/uninstall-linux.sh.
set -eu
cd "$(dirname "$0")/.."
PROJECT_DIR="$(pwd)"
PREFIX="${XDG_DATA_HOME:-$HOME/.local/share}/living-atlas"
MENU=1
SHORTCUT=1
ENGINE=".tools/Godot_v4.7.2-stable_linux.x86_64"

while [ $# -gt 0 ]; do
  case "$1" in
    --prefix) PREFIX="$2"; shift 2 ;;
    --no-menu) MENU=0; shift ;;
    --no-shortcut) SHORTCUT=0; shift ;;
    --engine) ENGINE="$2"; shift 2 ;;
    *) echo "unknown option: $1" >&2; exit 2 ;;
  esac
done

if [ ! -x "$ENGINE" ]; then
  echo "Engine not found at $ENGINE. Run tools/fetch_engine.sh first." >&2
  exit 2
fi

echo "installing to $PREFIX"
mkdir -p "$PREFIX"
rsync -a --delete \
  --exclude '.tools' --exclude '.godot' --exclude 'build' --exclude 'docs/_unreviewed' \
  ./ "$PREFIX/app/" 2>/dev/null || {
    # rsync may not be installed; fall back to tar.
    rm -rf "$PREFIX/app"
    mkdir -p "$PREFIX/app"
    tar -C "$PROJECT_DIR" \
      --exclude=.tools --exclude=.godot --exclude=build \
      -cf - . | tar -C "$PREFIX/app" -xf -
  }
# Copy beside the target and rename, so an install can replace the engine while
# an older copy of the app is still running (a plain cp fails with "text file
# busy" and leaves a half-written binary).
cp "$ENGINE" "$PREFIX/godot-bin.new"
chmod +x "$PREFIX/godot-bin.new"
mv -f "$PREFIX/godot-bin.new" "$PREFIX/godot-bin"

# The installed copy has no .godot cache, so build the import cache and the
# global class list once. Without this, class_name lookups fail on first run.
echo "building the import cache (about 10 seconds)"
"$PREFIX/godot-bin" --headless --path "$PREFIX/app" --import >/dev/null 2>&1 || {
  echo "import failed; run $PREFIX/godot-bin --headless --path $PREFIX/app --import" >&2
  exit 1
}

cat > "$PREFIX/living-atlas" <<EOF
#!/usr/bin/env bash
# Launcher written by tools/install-linux.sh
cd "\$(dirname "\$0")/app" || exit 1
LOG="\${XDG_STATE_HOME:-\$HOME/.local/state}/living-atlas/launch.log"
mkdir -p "\$(dirname "\$LOG")"
"\$(dirname "\$0")/godot-bin" --path . --rendering-method forward_plus "\$@" >>"\$LOG" 2>&1 &
pid=\$!
sleep 6
if kill -0 "\$pid" 2>/dev/null; then
  wait "\$pid"
  exit \$?
fi
wait "\$pid"
code=\$?
if [ "\$code" -ne 0 ]; then
  echo "Forward+ failed (exit \$code); starting the Compatibility renderer." | tee -a "\$LOG"
  exec "\$(dirname "\$0")/godot-bin" --path . --rendering-method gl_compatibility "\$@"
fi
exit 0
EOF
chmod +x "$PREFIX/living-atlas"

if [ "$MENU" -eq 1 ]; then
  MENU_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
  ICON_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/icons/hicolor/scalable/apps"
  mkdir -p "$MENU_DIR" "$ICON_DIR"
  cp "$PROJECT_DIR/assets/icon.svg" "$ICON_DIR/living-atlas.svg"
  cat > "$MENU_DIR/living-atlas.desktop" <<EOF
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
  chmod +x "$MENU_DIR/living-atlas.desktop"
  echo "menu entry: $MENU_DIR/living-atlas.desktop"
  echo "icon: $ICON_DIR/living-atlas.svg"
fi

if [ "$SHORTCUT" -eq 1 ]; then
  DESKTOP_DIR="$(xdg-user-dir DESKTOP 2>/dev/null || echo "$HOME/Desktop")"
  if [ -d "$DESKTOP_DIR" ]; then
    cp "${XDG_DATA_HOME:-$HOME/.local/share}/applications/living-atlas.desktop" "$DESKTOP_DIR/living-atlas.desktop"
    chmod +x "$DESKTOP_DIR/living-atlas.desktop" 2>/dev/null || true
    gio set "$DESKTOP_DIR/living-atlas.desktop" metadata::trusted true 2>/dev/null || true
    echo "desktop shortcut: $DESKTOP_DIR/living-atlas.desktop"
  else
    echo "no desktop folder found; skipped the shortcut"
  fi
fi

echo "installed. start it with: $PREFIX/living-atlas"
