"""A task pane's /ws handshake through the Office listener borrows the desktop window's login.

The gateway takes the login from the handshake. Signing in gives it to the desktop window only, which sends it as
the ``auth_session`` query parameter, so a pane connected without it lacked the signed-in account's models.
"""

from __future__ import annotations

import datetime as dt
import socket
import ssl
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from functools import partial
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from jiuwenswarm.channels.desktop.office_addins.certificate import TlsFiles, generate
from jiuwenswarm.channels.desktop.office_addins.listener import TlsListener
from jiuwenswarm.channels.desktop.office_addins import SuiteStatus
from jiuwenswarm.channels.web.app_web import _SpaStaticHandler
from jiuwenswarm.channels.web.pane_logins import PaneLogins

_UPGRADE_RESPONSE = (
    b"HTTP/1.1 101 Switching Protocols\r\n"
    b"Upgrade: websocket\r\n"
    b"Connection: Upgrade\r\n"
    b"Sec-WebSocket-Accept: test\r\n\r\n"
)


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


@contextmanager
def _recording_gateway() -> Iterator[tuple[int, list[str]]]:
    """Answers every Upgrade with 101, records each handshake it receives, and keeps the connection open."""
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(8)
    handshakes: list[str] = []
    held: list[socket.socket] = []

    def serve() -> None:
        while True:
            try:
                conn, _ = listener.accept()
            except OSError:
                return
            held.append(conn)
            request = b""
            while b"\r\n\r\n" not in request:
                chunk = conn.recv(4096)
                if not chunk:
                    break
                request += chunk
            handshakes.append(request.decode("latin-1"))
            conn.sendall(_UPGRADE_RESPONSE)

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    try:
        yield int(listener.getsockname()[1]), handshakes
    finally:
        listener.close()
        thread.join(timeout=5)
        for conn in held:
            conn.close()


@contextmanager
def _desktop(
    tmp_path: Path, gateway_port: int, token: str = "", addins: object | None = None,
) -> Iterator[tuple[int, TlsListener]]:
    """The desktop's HTTP server and its Office HTTPS listener, sharing one handler class as in production."""

    class _Handler(_SpaStaticHandler):
        def log_message(self, format: str, *args) -> None:  # noqa: A002 - base signature
            pass

    _Handler.ws_target = f"ws://127.0.0.1:{gateway_port}"
    _Handler.desktop_token = token
    _Handler.pane_logins = PaneLogins()
    _Handler.office_addins = addins
    handler = partial(_Handler, directory=str(tmp_path))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    files = TlsFiles(tmp_path / "tls")
    files.directory.mkdir()
    generate(files, dt.datetime.now(dt.timezone.utc))
    office = TlsListener(_free_port(), handler)
    assert office.serve(files)
    try:
        yield int(server.server_port), office
    finally:
        office.close()
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _open(
    port: int, origin: str, *, path: str = "/ws", cookie: str = "", tls: bool = False, host: str = "",
) -> tuple[socket.socket, bytes]:
    """A WebSocket handshake through the desktop's server: the connection, left open, and the response head."""
    raw = socket.create_connection(("127.0.0.1", port), timeout=10)
    if tls:
        context = ssl.create_default_context()
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        raw = context.wrap_socket(raw, server_hostname="localhost")
    host = host or (f"localhost:{port}" if tls else f"127.0.0.1:{port}")
    lines = [
        f"GET {path} HTTP/1.1",
        f"Host: {host}",
        f"Origin: {origin}",
        "Upgrade: websocket",
        "Connection: Upgrade",
        "Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==",
        "Sec-WebSocket-Version: 13",
    ]
    if cookie:
        lines.append(f"Cookie: {cookie}")
    raw.sendall(("\r\n".join(lines) + "\r\n\r\n").encode("ascii"))
    head = b""
    while b"\r\n\r\n" not in head:
        chunk = raw.recv(1)
        if not chunk:
            break
        head += chunk
    return raw, head


def _handshake(
    port: int, origin: str, *, path: str = "/ws", cookie: str = "", tls: bool = False, host: str = "",
    upgraded: bool = True,
) -> None:
    raw, head = _open(port, origin, path=path, cookie=cookie, tls=tls, host=host)
    raw.close()
    assert (b" 101 " in head.split(b"\r\n", 1)[0]) is upgraded


def _ended(connection: socket.socket) -> bool:
    """Whether the desktop's server ends ``connection`` within a few seconds."""
    connection.settimeout(5)
    try:
        return connection.recv(1) == b""
    except TimeoutError:
        return False
    except OSError:
        return True
    finally:
        connection.close()


def _login_header(handshake: str) -> str | None:
    for line in handshake.split("\r\n"):
        name, _, value = line.partition(":")
        if name.strip().lower() == "x-auth-session":
            return value.strip()
    return None


@pytest.fixture
def desktop(tmp_path: Path) -> Iterator[tuple[int, TlsListener, list[str]]]:
    with _recording_gateway() as (gateway_port, handshakes), _desktop(tmp_path, gateway_port) as (port, office):
        yield port, office, handshakes


def test_a_pane_connection_carries_the_desktop_windows_login(desktop) -> None:
    port, office, handshakes = desktop
    _handshake(port, f"http://127.0.0.1:{port}", path="/ws?user_id=u&auth_session=session-1")
    _handshake(office.port, office.origin, path="/ws?u=office-1", tls=True)

    assert _login_header(handshakes[-1]) == "session-1"


def test_a_pane_connection_carries_the_login_of_a_desktop_window_holding_the_cookie(desktop) -> None:
    port, office, handshakes = desktop
    _handshake(port, f"http://127.0.0.1:{port}", cookie="jiuwenswarm_auth=session-1")
    _handshake(office.port, office.origin, tls=True)

    assert _login_header(handshakes[-1]) == "session-1"


def test_a_pane_connection_carries_no_login_after_the_desktop_window_signs_out(desktop) -> None:
    port, office, handshakes = desktop
    _handshake(port, f"http://127.0.0.1:{port}", path="/ws?auth_session=session-1")
    _handshake(port, f"http://127.0.0.1:{port}")
    _handshake(office.port, office.origin, tls=True)

    assert _login_header(handshakes[-1]) is None


def test_a_page_of_another_origin_on_the_office_port_borrows_no_login(desktop) -> None:
    port, office, handshakes = desktop
    _handshake(port, f"http://127.0.0.1:{port}", cookie="jiuwenswarm_auth=session-1")
    _handshake(office.port, "http://localhost:3000", tls=True)

    assert _login_header(handshakes[-1]) is None


def test_a_pane_connection_with_its_own_login_keeps_it(desktop) -> None:
    port, office, handshakes = desktop
    _handshake(port, f"http://127.0.0.1:{port}", cookie="jiuwenswarm_auth=session-1")
    _handshake(office.port, office.origin, cookie="jiuwenswarm_auth=session-2", tls=True)

    assert _login_header(handshakes[-1]) is None
    assert "jiuwenswarm_auth=session-2" in handshakes[-1]


def test_the_desktop_windows_own_connection_is_left_as_it_came(desktop) -> None:
    port, office, handshakes = desktop
    _handshake(port, f"http://127.0.0.1:{port}", cookie="jiuwenswarm_auth=session-1")

    assert _login_header(handshakes[-1]) is None


_DESKTOP_TOKEN = "desktop-token"
_DESKTOP_COOKIE = f"{_SpaStaticHandler.desktop_cookie_name}={_DESKTOP_TOKEN}"


@pytest.fixture
def locked_desktop(tmp_path: Path) -> Iterator[tuple[int, list[str]]]:
    """The packaged desktop: its window holds the desktop cookie, a WPS pane loads from the same server without it."""
    with _recording_gateway() as (gateway_port, handshakes), _desktop(tmp_path, gateway_port, _DESKTOP_TOKEN) as (
        port, _office,
    ):
        _handshake(port, f"http://127.0.0.1:{port}", path="/ws?auth_session=session-1", cookie=_DESKTOP_COOKIE)
        yield port, handshakes


def test_a_wps_pane_connection_carries_the_desktop_windows_login(locked_desktop) -> None:
    port, handshakes = locked_desktop
    _handshake(port, f"http://127.0.0.1:{port}", path="/ws?u=wps-1")

    assert _login_header(handshakes[-1]) == "session-1"


def test_a_wps_pane_leaves_the_desktop_windows_login_in_place(locked_desktop) -> None:
    port, handshakes = locked_desktop
    _handshake(port, f"http://127.0.0.1:{port}")
    _handshake(port, f"http://127.0.0.1:{port}")

    assert _login_header(handshakes[-1]) == "session-1"


def test_a_sandboxed_document_does_not_reach_the_gateway(locked_desktop) -> None:
    port, handshakes = locked_desktop
    _handshake(port, "null", upgraded=False)

    assert len(handshakes) == 1


def test_another_origins_page_borrows_no_login(locked_desktop) -> None:
    port, handshakes = locked_desktop
    _handshake(port, "http://localhost:3000")

    assert _login_header(handshakes[-1]) is None


def test_a_site_pointing_its_own_name_at_this_machine_borrows_no_login(locked_desktop) -> None:
    port, handshakes = locked_desktop
    _handshake(port, f"http://attacker.example:{port}", host=f"attacker.example:{port}")

    assert _login_header(handshakes[-1]) is None


def test_the_desktop_windows_code_mode_socket_leaves_its_login_in_place(locked_desktop) -> None:
    port, handshakes = locked_desktop
    _handshake(port, f"http://127.0.0.1:{port}", path="/ws/git", cookie=_DESKTOP_COOKIE)
    _handshake(port, f"http://127.0.0.1:{port}")

    assert _login_header(handshakes[-1]) == "session-1"


def test_a_pane_connected_before_the_sign_in_is_ended_so_it_reconnects_with_the_login(desktop) -> None:
    port, office, handshakes = desktop
    pane, _ = _open(office.port, office.origin, tls=True)
    _handshake(port, f"http://127.0.0.1:{port}", path="/ws?auth_session=session-1")

    assert _ended(pane)
    _handshake(office.port, office.origin, tls=True)
    assert _login_header(handshakes[-1]) == "session-1"


def test_a_pane_is_ended_when_the_desktop_window_signs_out(locked_desktop) -> None:
    port, handshakes = locked_desktop
    pane, _ = _open(port, f"http://127.0.0.1:{port}")
    _handshake(port, f"http://127.0.0.1:{port}", cookie=_DESKTOP_COOKIE)

    assert _ended(pane)
    _handshake(port, f"http://127.0.0.1:{port}")
    assert _login_header(handshakes[-1]) is None


def test_a_pane_stays_connected_while_the_desktop_window_reconnects_with_the_same_login(locked_desktop) -> None:
    port, _handshakes = locked_desktop
    pane, _ = _open(port, f"http://127.0.0.1:{port}")
    _handshake(port, f"http://127.0.0.1:{port}", path="/ws?auth_session=session-1", cookie=_DESKTOP_COOKIE)

    assert not _ended(pane)


class _WpsAddin:
    """The WPS add-in's registration, which Remove deletes."""

    suites = {"wps": None}

    def __init__(self) -> None:
        self.installed = True

    def registered(self, suite: str) -> bool:
        return self.installed

    def remove(self, suite: str) -> SuiteStatus:
        self.installed = False
        return SuiteStatus(installed=False, problems=(), apps={}, required={})


def _remove_wps(port: int, *, cookie: str = _DESKTOP_COOKIE) -> int:
    with socket.create_connection(("127.0.0.1", port), timeout=10) as raw:
        headers = [
            "POST /desktop-api/office-addins/wps/remove HTTP/1.1",
            f"Host: 127.0.0.1:{port}",
            "Sec-Fetch-Site: same-origin",
            "Content-Length: 0",
            "Connection: close",
        ]
        if cookie:
            headers.append(f"Cookie: {cookie}")
        raw.sendall(("\r\n".join(headers) + "\r\n\r\n").encode("ascii"))
        status_line = b""
        while b"\r\n" not in status_line:
            chunk = raw.recv(64)
            if not chunk:
                break
            status_line += chunk
        return int(status_line.split(b"\r\n", 1)[0].split(b" ", 2)[1])


def test_removing_the_wps_add_in_ends_its_open_panes_and_refuses_them_again(tmp_path: Path) -> None:
    with _recording_gateway() as (gateway_port, _), _desktop(
        tmp_path, gateway_port, _DESKTOP_TOKEN, _WpsAddin(),
    ) as (port, _office):
        pane, _ = _open(port, f"http://127.0.0.1:{port}")
        desktop_window, _ = _open(port, f"http://127.0.0.1:{port}", cookie=_DESKTOP_COOKIE)

        assert _remove_wps(port) == 200
        assert _ended(pane)
        _handshake(port, f"http://127.0.0.1:{port}", upgraded=False)
        assert not _ended(desktop_window)


def test_removing_the_wps_add_in_without_desktop_token_ends_its_open_panes_and_refuses_them_again(
    tmp_path: Path,
) -> None:
    with _recording_gateway() as (gateway_port, _), _desktop(
        tmp_path, gateway_port, "", _WpsAddin(),
    ) as (port, _office):
        pane, _ = _open(port, f"http://127.0.0.1:{port}", path="/ws?app_id=office_word&user_id=office-1")
        browser_window, _ = _open(port, f"http://localhost:{port}", host=f"localhost:{port}")

        assert _remove_wps(port, cookie="") == 200
        assert _ended(pane)
        _handshake(port, f"http://127.0.0.1:{port}", path="/ws?app_id=office_word&user_id=office-1", upgraded=False)
        assert not _ended(browser_window)


def test_a_wps_pane_without_desktop_token_borrows_and_preserves_the_pages_login(desktop) -> None:
    port, _office, handshakes = desktop
    _handshake(port, f"http://127.0.0.1:{port}", path="/ws?auth_session=session-1")
    _handshake(port, f"http://127.0.0.1:{port}", path="/ws?app_id=office_word&user_id=office-1")
    assert _login_header(handshakes[-1]) == "session-1"

    _handshake(port, f"http://127.0.0.1:{port}", path="/ws?app_id=office_word&user_id=office-2")
    assert _login_header(handshakes[-1]) == "session-1"


def test_another_origin_or_non_loopback_host_with_office_app_id_borrows_no_login(desktop) -> None:
    port, _office, handshakes = desktop
    _handshake(port, f"http://127.0.0.1:{port}", path="/ws?auth_session=session-1")
    _handshake(port, "http://localhost:3000", path="/ws?app_id=office_word&user_id=office-1")
    assert _login_header(handshakes[-1]) is None

    _handshake(
        port,
        f"http://attacker.example:{port}",
        path="/ws?app_id=office_word&user_id=office-1",
        host=f"attacker.example:{port}",
    )
    assert _login_header(handshakes[-1]) is None
