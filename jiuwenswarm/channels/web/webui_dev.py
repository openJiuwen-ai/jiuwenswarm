# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Serve WebUI resources and system plugin recovery for Vite."""

import logging
import sys
import threading
from contextlib import closing
from http.server import ThreadingHTTPServer
from urllib.parse import urlparse, urlsplit

from jiuwenswarm.channels.web.app_web import SPLASH_HINT_PATH, _SpaStaticHandler


class _WebUIDevHandler(_SpaStaticHandler):
    """Expose only publication reads and the Web recovery handler."""

    def parse_request(self) -> bool:
        if not super().parse_request():
            return False
        # Reject other methods before dispatch to any inherited API handler.
        if self.command not in {"GET", "HEAD", "POST"}:
            self.send_error(405)
            return False
        return True

    def _serve_dev_request(self) -> None:
        path = urlsplit(self.path).path
        if path == self._SYSTEM_PLUGIN_RECOVERY_PATH or path.startswith(self._SYSTEM_PLUGIN_RECOVERY_PATH + "/"):
            if self._dispatch_system_plugin_recovery(urlparse(self.path)):
                return
        if self.command == "POST":
            self.send_error(405)
            return
        if path == SPLASH_HINT_PATH:
            self._write_splash_hint()
            return
        if path == "/webui/current.json":
            stream = self._webui_current_head()
        elif path.startswith("/webui/releases/"):
            stream = self._webui_resource_head(path)
        else:
            self.send_error(404)
            return
        if stream is not None:
            with stream:
                if self.command == "GET":
                    self.copyfile(stream, self.wfile)

    do_GET = do_HEAD = do_POST = _serve_dev_request


def _report_port(port: int) -> None:
    """Send Vite one numeric line, independent of application log levels and formatting."""
    record = logging.LogRecord(__name__, logging.INFO, __file__, 0, "%d", (port,), None)
    with closing(logging.StreamHandler(sys.stdout)) as handler:
        handler.setFormatter(logging.Formatter("%(message)s"))
        handler.emit(record)


def main() -> None:
    """Report the bound port to Vite and stop when the owning pipe closes."""
    with ThreadingHTTPServer(("127.0.0.1", 0), _WebUIDevHandler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            _report_port(server.server_port)
            sys.stdin.buffer.read(1)
        finally:
            server.shutdown()
            thread.join()


if __name__ == "__main__":
    main()
