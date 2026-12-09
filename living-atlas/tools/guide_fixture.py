#!/usr/bin/env python3
"""A tiny loopback provider for the guide regression check.

Serves the two endpoints the app uses (`GET /v1/models` and
`POST /v1/chat/completions`) and logs every request. Nothing leaves loopback;
no key is needed. Run it from tools/run_guide_loopback.sh, not by hand.

    python3 tools/guide_fixture.py --port 18801 --mode normal
    python3 tools/guide_fixture.py --port 18802 --mode empty
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

LOG_PATH = os.environ.get("GUIDE_FIXTURE_LOG", "")
MODE = "normal"


def log(line: str) -> None:
    print(line, flush=True)
    if LOG_PATH:
        with open(LOG_PATH, "a", encoding="utf-8") as handle:
            handle.write(line + "\n")


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_args) -> None:  # keep the check output readable
        return

    def do_GET(self) -> None:
        log("GET " + self.path)
        body = json.dumps({"data": [{"id": "fixture-model"}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        payload = self.rfile.read(length) if length else b""
        log("POST " + self.path + " body=" + payload.decode("utf-8", "replace")[:120])
        self.close_connection = True
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.end_headers()
        if MODE == "empty":
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()
            return
        for piece in (
            'data: {"choices":[{"delta":{"content":"Hello"}}]}\n\n',
            'data: {"choices":[{"delta":{"content":" atlas"}}]}\n\n',
            "data: [DONE]\n\n",
        ):
            self.wfile.write(piece.encode())
            self.wfile.flush()


def main() -> int:
    global MODE
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=18801)
    parser.add_argument("--mode", choices=["normal", "empty"], default="normal")
    args = parser.parse_args()
    MODE = args.mode
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    print(f"guide fixture on 127.0.0.1:{args.port} mode={MODE}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
