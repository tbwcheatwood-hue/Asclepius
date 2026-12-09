#!/usr/bin/env bash
# Start Living Atlas in a native window.
#
# Tries the Forward+ renderer first. If the process dies during its first few
# seconds, it logs the failure and starts again with the Compatibility renderer,
# which the app detects and switches to the reduced profile.
#
#   tools/launch.sh                 normal start
#   tools/launch.sh --compatibility start straight in Compatibility
#   tools/launch.sh -- --shot=/tmp/a.png --shot-view=globe   pass args to the app
#
# A checkout with no .godot cache is imported first: without the cache the
# global class names are undeclared and the app cannot start.
set -u
cd "$(dirname "$0")/.."
GODOT="${GODOT:-.tools/Godot_v4.7.2-stable_linux.x86_64}"
LOG_DIR="${XDG_STATE_HOME:-$HOME/.local/state}/living-atlas"
mkdir -p "$LOG_DIR"
LOG="$LOG_DIR/launch.log"

if [ ! -x "$GODOT" ]; then
  echo "No Godot binary at $GODOT. Run tools/fetch_engine.sh first, or set GODOT." >&2
  exit 2
fi

if [ ! -d .godot ]; then
  echo "no import cache; building it once (about 10 seconds)"
  if ! "$GODOT" --headless --path . --import >> "$LOG" 2>&1; then
    echo "import failed; last lines of $LOG:" >&2
    tail -n 20 "$LOG" >&2
    exit 1
  fi
fi

if [ "${1:-}" = "--compatibility" ]; then
  shift
  echo "starting with the Compatibility renderer" | tee -a "$LOG"
  exec "$GODOT" --path . --rendering-method gl_compatibility "$@"
fi

echo "start: $(date -Is)" >> "$LOG"
"$GODOT" --path . --rendering-method forward_plus "$@" >> "$LOG" 2>&1 &
pid=$!
sleep 6
if kill -0 "$pid" 2>/dev/null; then
  wait "$pid"
  exit $?
fi
wait "$pid"
code=$?
if [ "$code" -eq 0 ]; then
  # The window opened and was closed normally within the first seconds.
  exit 0
fi
echo "Forward+ start failed with exit $code. Retrying with Compatibility." | tee -a "$LOG"
exec "$GODOT" --path . --rendering-method gl_compatibility "$@"
