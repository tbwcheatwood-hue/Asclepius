#!/usr/bin/env bash
# Run the headless suite. GODOT may point at any Godot 4.x binary.
set -u
cd "$(dirname "$0")/.."
GODOT="${GODOT:-.tools/Godot_v4.7.2-stable_linux.x86_64}"
if [ ! -x "$GODOT" ]; then
  echo "No Godot binary at $GODOT. Set GODOT=/path/to/godot, or see tools/fetch_engine.sh." >&2
  exit 2
fi
"$GODOT" --headless --path . --script res://src/tests/test_runner.gd
status=$?
echo "test exit status: $status"
exit $status
