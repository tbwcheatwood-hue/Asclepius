#!/usr/bin/env bash
# Regression check for the guide transport, against local fixtures only.
#
# Starts two loopback providers (a normal SSE answer and an empty answer), runs
# src/tests/guide_loopback.gd headless, and fails unless the fixture saw a chat
# POST and the script passed. Nothing leaves the machine.
#
#   tools/run_guide_loopback.sh
set -u
cd "$(dirname "$0")/.."
GODOT="${GODOT:-.tools/Godot_v4.7.2-stable_linux.x86_64}"
LOG="${GUIDE_FIXTURE_LOG:-/tmp/living-atlas-guide-fixture.log}"
NORMAL_PORT=18801
EMPTY_PORT=18802

if [ ! -x "$GODOT" ]; then
  echo "No Godot binary at $GODOT. Set GODOT=/path/to/godot, or see tools/fetch_engine.sh." >&2
  exit 2
fi

rm -f "$LOG"
GUIDE_FIXTURE_LOG="$LOG" python3 tools/guide_fixture.py --port "$NORMAL_PORT" --mode normal >/tmp/guide-fixture-normal.out 2>&1 &
normal_pid=$!
GUIDE_FIXTURE_LOG="$LOG" python3 tools/guide_fixture.py --port "$EMPTY_PORT" --mode empty >/tmp/guide-fixture-empty.out 2>&1 &
empty_pid=$!
cleanup() {
  kill "$normal_pid" "$empty_pid" 2>/dev/null || true
  wait "$normal_pid" "$empty_pid" 2>/dev/null || true
}
trap cleanup EXIT

ready=0
for _ in $(seq 1 50); do
  if (echo >"/dev/tcp/127.0.0.1/$NORMAL_PORT") 2>/dev/null; then
    ready=1
    break
  fi
  sleep 0.1
done
if [ "$ready" -ne 1 ]; then
  echo "the guide fixture did not start" >&2
  cat /tmp/guide-fixture-normal.out >&2 2>/dev/null
  exit 2
fi

"$GODOT" --headless --path . --script res://src/tests/guide_loopback.gd | tee /tmp/guide-loopback.out
status=${PIPESTATUS[0]}

if ! grep -q "RESULT: PASS" /tmp/guide-loopback.out 2>/dev/null; then
  echo "the loopback script did not report PASS" >&2
  status=1
fi
if grep -q "POST /v1/chat/completions" "$LOG" 2>/dev/null; then
  echo "fixture saw the chat POST"
else
  echo "the fixture saw no chat POST" >&2
  status=1
fi
echo "guide loopback exit status: $status"
exit "$status"
