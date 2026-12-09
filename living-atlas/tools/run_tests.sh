#!/usr/bin/env bash
# Run the headless suite. GODOT may point at any Godot 4.x binary.
#
# A checkout with no .godot cache is imported first: the test runner uses global
# class names, and without the cache it fails to parse.
set -u
cd "$(dirname "$0")/.."
GODOT="${GODOT:-.tools/Godot_v4.7.2-stable_linux.x86_64}"
IMPORT_LOG="${TMPDIR:-/tmp}/living-atlas-import.log"
if [ ! -x "$GODOT" ]; then
  echo "No Godot binary at $GODOT. Set GODOT=/path/to/godot, or see tools/fetch_engine.sh." >&2
  exit 2
fi

if [ ! -d .godot ]; then
  echo "no import cache; building it once (about 10 seconds)"
  if ! "$GODOT" --headless --path . --import > "$IMPORT_LOG" 2>&1; then
    echo "import failed; last 20 lines of $IMPORT_LOG:" >&2
    tail -n 20 "$IMPORT_LOG" >&2
    exit 1
  fi
fi

"$GODOT" --headless --path . --script res://src/tests/test_runner.gd
status=$?
echo "test exit status: $status"
exit $status
