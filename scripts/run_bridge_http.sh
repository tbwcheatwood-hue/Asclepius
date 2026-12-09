#!/usr/bin/env bash
# Read-only Streamable HTTP surface for Google Gemini Connected Apps.
#
#   BRIDGE_HTTP_OWNER_SECRET=... scripts/run_bridge_http.sh
#   scripts/run_bridge_http.sh --selftest     # print the exposure summary
#
# This is a SEPARATE process from scripts/run_bridge.sh (stdio, Gemini CLI).
# It never registers write/execute tools and always requires a bearer token.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BRIDGE="$ROOT/tim-mcp-bridge"
PY="$BRIDGE/.venv/bin/python"

if [ ! -x "$PY" ]; then
  echo "tim-bridge-http: missing $PY (see tim-mcp-bridge/README.md)" >&2
  exit 1
fi

export PYTHONPATH="$BRIDGE/src${PYTHONPATH:+:$PYTHONPATH}"
export BRIDGE_WORKSPACE="${BRIDGE_WORKSPACE:-$ROOT}"
export BRIDGE_READ_ONLY="true"          # not negotiable on this surface
export BRIDGE_IDE_URL="${BRIDGE_IDE_URL:-http://127.0.0.1:8787}"
export PYTHONUNBUFFERED=1

exec "$PY" -m bridge.http_readonly "$@"
