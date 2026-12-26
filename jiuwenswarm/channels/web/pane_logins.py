# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""The desktop window's login, lent to the task panes' connections."""

from __future__ import annotations

import contextlib
import socket
import threading
from typing import Literal

PaneSuite = Literal["office", "wps"]


class PaneLogins:
    """The login the desktop window's gateway connection carries, and the open task-pane connections.

    A pane runs in the Office or WPS app's own browser and never holds the login, so its connection borrows the
    desktop window's. The gateway reads the login once, at the handshake: when the desktop window's login changes,
    the connections that borrowed the old one are ended, and each pane reconnects with the new one.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._login = ""
        # Each open pane connection: its suite, and whether it borrowed the login.
        self._panes: dict[socket.socket, tuple[PaneSuite, bool]] = {}

    def desktop_login(self, login: str) -> None:
        with self._lock:
            if login == self._login:
                return
            self._login = login
            borrowers = [connection for connection, (_, borrowed) in self._panes.items() if borrowed]
        _end(borrowers)

    def open_pane(self, connection: socket.socket, suite: PaneSuite, *, borrow: bool) -> str:
        """Track a pane's connection until ``close_pane``; the login it borrows, empty when ``borrow`` is False."""
        with self._lock:
            self._panes[connection] = (suite, borrow)
            return self._login if borrow else ""

    def close_pane(self, connection: socket.socket) -> None:
        with self._lock:
            self._panes.pop(connection, None)

    def end_panes(self, suite: PaneSuite) -> None:
        """End the connections of ``suite``'s panes, as when its add-in is removed."""
        with self._lock:
            connections = [connection for connection, (pane_suite, _) in self._panes.items() if pane_suite == suite]
        _end(connections)


def _end(connections: list[socket.socket]) -> None:
    for connection in connections:
        # Shutdown, not close: it wakes the tunnel thread blocked on this socket, which then closes it.
        with contextlib.suppress(OSError):
            connection.shutdown(socket.SHUT_RDWR)
