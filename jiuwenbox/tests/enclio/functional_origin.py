# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Dedicated controlled HTTP origin for redirect and real idle-window tests.

Start on test-owned public endpoints only. Log queries are independent of the
sandbox proxy and keyed by a per-test random token. No production data is used.
"""

import argparse
import json
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


class Origin(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, redirect_target=None, events_log=None):
        super().__init__(address, Handler)
        self.redirect_target = redirect_target
        self.events = {}
        self.lock = threading.Lock()
        self.events_log = Path(events_log) if events_log else None

    def record(self, token, event, **fields):
        with self.lock:
            row = {"event": event, "at": time.monotonic(), **fields}
            self.events.setdefault(token, []).append(row)
            if self.events_log is not None:
                with self.events_log.open("a") as output:
                    output.write(json.dumps({"run": token, **row}) + "\n")


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def token(self):
        values = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
        token, = values.get("run", [])
        if len(token) != 32 or any(c not in "0123456789abcdef" for c in token):
            raise ValueError("invalid run token")
        return token

    def reply(self, status, body=b"", **headers):
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        for name, value in headers.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)
        self.close_connection = True

    def do_GET(self):
        path = urllib.parse.urlsplit(self.path).path
        if path == "/health":
            self.reply(200, b"controlled-origin")
            return
        try:
            token = self.token()
        except ValueError:
            self.reply(400)
            return
        if path == "/events":
            with self.server.lock:
                data = json.dumps(self.server.events.get(token, [])).encode()
            self.reply(200, data)
        elif path == "/target":
            self.server.record(token, "target")
            self.reply(200, f"target:{token}".encode())
        elif path == "/redirect" and self.server.redirect_target:
            target = urllib.parse.urlsplit(self.server.redirect_target)
            query = urllib.parse.parse_qsl(target.query)
            location = urllib.parse.urlunsplit(target._replace(query=urllib.parse.urlencode([*query, ("run", token)])))
            self.server.record(token, "redirect")
            self.reply(302, Location=location)
        else:
            self.reply(404)

    def do_POST(self):
        if urllib.parse.urlsplit(self.path).path != "/upload":
            self.reply(404)
            return
        try:
            token = self.token()
            remaining = int(self.headers["Content-Length"])
            if not 0 < remaining <= 8 * 1024 * 1024:
                raise ValueError("invalid upload length")
        except (ValueError, KeyError, TypeError):
            self.reply(400)
            return
        self.connection.settimeout(90)
        self.server.record(token, "upload-start", length=remaining)
        try:
            while remaining:
                data = self.rfile.read(min(1024, remaining))
                if not data:
                    self.server.record(token, "upload-incomplete", missing=remaining)
                    return
                if set(data) != {ord("x")}:
                    raise ValueError("unexpected controlled upload body")
                remaining -= len(data)
                self.server.record(token, "upload-chunk", size=len(data), missing=remaining)
            self.server.record(token, "response")
            self.reply(200, b"uploaded")
        except OSError:
            self.server.record(token, "upload-incomplete", missing=remaining)
        finally:
            self.close_connection = True


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bind", default="127.0.0.1")
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--redirect-target")
    parser.add_argument("--events-log", help="append independent per-token origin events as JSONL")
    args = parser.parse_args()
    with Origin((args.bind, args.port), args.redirect_target, args.events_log) as server:
        server.serve_forever()
