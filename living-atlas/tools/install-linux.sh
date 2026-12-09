#!/usr/bin/env bash
# Install Living Atlas for the current user.
#
#   tools/install-linux.sh                      install to <data>/living-atlas-app
#   tools/install-linux.sh --prefix /opt/la     install somewhere else
#   tools/install-linux.sh --no-menu            skip the application menu entry
#   tools/install-linux.sh --no-shortcut        skip the desktop shortcut
#
# The install prefix and the Godot user-data directory are separate:
#   install: <data>/living-atlas-app
#   data:    <data>/living-atlas   (settings, exports, imported packs)
# so tools/uninstall-linux.sh can keep learner data. <data> is
# $XDG_DATA_HOME, or ~/.local/share when that is unset.
#
# This never installs system packages and never uses sudo. A user-level install
# writes into your home directory only. Remove it with tools/uninstall-linux.sh.
set -eu

CALLER_DIR="$(pwd)"
PROJECT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
DATA_HOME="${XDG_DATA_HOME:-$HOME/.local/share}"
PREFIX="$DATA_HOME/living-atlas-app"
DATA_DIR="$DATA_HOME/living-atlas"
MENU=1
SHORTCUT=1
ENGINE="$PROJECT_DIR/.tools/Godot_v4.7.2-stable_linux.x86_64"
MARKER=".living-atlas-install"

usage() {
  sed -n '2,12p' "$0" | sed 's/^# \{0,1\}//' >&2
  exit 2
}

# A relative --prefix is resolved against the caller's directory, before any
# cd, so it cannot land inside the checkout by accident.
absolute_prefix() {
  case "$1" in
    /*) printf '%s\n' "$1" ;;
    *) printf '%s\n' "$CALLER_DIR/$1" ;;
  esac
}

while [ $# -gt 0 ]; do
  case "$1" in
    --prefix)
      [ $# -ge 2 ] || usage
      PREFIX="$(absolute_prefix "$2")"
      shift 2 ;;
    --no-menu) MENU=0; shift ;;
    --no-shortcut) SHORTCUT=0; shift ;;
    --engine)
      [ $# -ge 2 ] || usage
      ENGINE="$2"
      shift 2 ;;
    -h|--help) usage ;;
    *) echo "unknown option: $1" >&2; usage ;;
  esac
done

PREFIX="$(realpath -m -- "$PREFIX" 2>/dev/null || printf '%s\n' "$PREFIX")"
case "$PREFIX" in
  ""|"/") echo "refusing to install to '$PREFIX'" >&2; exit 2 ;;
esac

if [ ! -x "$ENGINE" ]; then
  echo "Engine not found at $ENGINE. Run tools/fetch_engine.sh first." >&2
  exit 2
fi

cd "$PROJECT_DIR"
VERSION="$(sed -n 's/^config\/version="\(.*\)"/\1/p' project.godot | head -n 1)"
[ -n "$VERSION" ] || VERSION="unknown"

echo "installing to $PREFIX"
echo "learner data stays in $DATA_DIR"
mkdir -p "$PREFIX"
rsync -a --delete \
  --exclude '.tools' --exclude '.godot' --exclude '.git' --exclude 'build' --exclude 'docs/_unreviewed' \
  ./ "$PREFIX/app/" 2>/dev/null || {
    # rsync may not be installed; fall back to tar.
    rm -rf "$PREFIX/app"
    mkdir -p "$PREFIX/app"
    tar -C "$PROJECT_DIR" \
      --exclude=.tools --exclude=.godot --exclude=.git --exclude=build \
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
if ! "$PREFIX/godot-bin" --headless --path "$PREFIX/app" --import >/dev/null 2>&1; then
  echo "import failed; run $PREFIX/godot-bin --headless --path $PREFIX/app --import" >&2
  exit 1
fi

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

# One desktop entry, written independently to the menu and to the desktop, so
# --no-menu and --no-shortcut cannot depend on each other. Exec is a command
# line, so a path with spaces is quoted; Path is a plain string value, so it is
# not quoted (quotes there would become part of the path).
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

ICON_DIR="$DATA_HOME/icons/hicolor/scalable/apps"
MENU_DIR="$DATA_HOME/applications"
if [ "$MENU" -eq 1 ] || [ "$SHORTCUT" -eq 1 ]; then
  mkdir -p "$ICON_DIR"
  cp "$PROJECT_DIR/assets/icon.svg" "$ICON_DIR/living-atlas.svg"
  echo "icon: $ICON_DIR/living-atlas.svg"
fi

if [ "$MENU" -eq 1 ]; then
  mkdir -p "$MENU_DIR"
  desktop_entry > "$MENU_DIR/living-atlas.desktop"
  chmod +x "$MENU_DIR/living-atlas.desktop"
  if command -v desktop-file-validate >/dev/null 2>&1; then
    desktop-file-validate "$MENU_DIR/living-atlas.desktop" || echo "warning: desktop-file-validate reported a problem" >&2
  fi
  echo "menu entry: $MENU_DIR/living-atlas.desktop"
fi

if [ "$SHORTCUT" -eq 1 ]; then
  DESKTOP_DIR="$(xdg-user-dir DESKTOP 2>/dev/null || echo "$HOME/Desktop")"
  if [ -d "$DESKTOP_DIR" ]; then
    desktop_entry > "$DESKTOP_DIR/living-atlas.desktop"
    chmod +x "$DESKTOP_DIR/living-atlas.desktop" 2>/dev/null || true
    gio set "$DESKTOP_DIR/living-atlas.desktop" metadata::trusted true 2>/dev/null || true
    echo "desktop shortcut: $DESKTOP_DIR/living-atlas.desktop"
  else
    echo "no desktop folder at $DESKTOP_DIR; skipped the shortcut"
  fi
fi

if command -v gtk-update-icon-cache >/dev/null 2>&1; then
  gtk-update-icon-cache -f -t "$DATA_HOME/icons/hicolor" >/dev/null 2>&1 || true
fi
if command -v update-desktop-database >/dev/null 2>&1; then
  update-desktop-database "$MENU_DIR" >/dev/null 2>&1 || true
fi

# The marker names this install, so uninstall can refuse any other directory.
cat > "$PREFIX/$MARKER" <<EOF
living-atlas $VERSION
prefix: $PREFIX
installed: $(date -Is)
EOF

echo "installed. start it with: $PREFIX/living-atlas"
