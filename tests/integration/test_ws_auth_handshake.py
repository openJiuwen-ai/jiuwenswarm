"""Real-handshake integration tests for S1 admission on both WS entries.

Covers the design D-20261221-1155 section 7 acceptance row "真实 WS 握手":
both entries (Front and the compatibility ``AgentWebSocketServer``) across
the three modes with valid, invalid and missing credentials, proxy headers,
the same-port bootstrap endpoint and credential rotation. A rejected
handshake must never reach the connection handler (no business dispatch).

The admission mode is resolved once at listener startup, so every test sets
``security.ws_auth.mode`` through the config-section provider *before* the
listener binds.
"""

import asyncio
import json
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator

import pytest
import websockets.asyncio.client
from websockets.exceptions import ConnectionClosed, InvalidStatus

from jiuwenswarm.server import agent_ws_server
from jiuwenswarm.server.front import ws_auth
from jiuwenswarm.server.front.server import AgentServerFront

TEST_TOKEN = "I" * 44


@pytest.fixture(autouse=True)
def _isolated_auth(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> None:
    monkeypatch.delenv(ws_auth.WS_AUTH_TOKEN_ENV, raising=False)
    monkeypatch.setattr(
        ws_auth,
        "instance_credential_path",
        lambda: tmp_path / "auth" / "ws_instance_token.json",
    )
    ws_auth.reset_ws_auth_state()


def _set_mode(monkeypatch: pytest.MonkeyPatch, mode: str) -> None:
    monkeypatch.setattr(
        ws_auth,
        "load_security_config_section",
        lambda: {"ws_auth": {"mode": mode}},
    )


def _provide_env_token(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ws_auth.WS_AUTH_TOKEN_ENV, TEST_TOKEN)


async def _open_ws(port: int, headers: dict[str, str] | None = None) -> Any:
    return await websockets.asyncio.client.connect(
        f"ws://127.0.0.1:{port}/ws",
        additional_headers=headers or {},
        open_timeout=5,
        close_timeout=2,
    )


async def _http_get(
    port: int, path: str, headers: dict[str, str] | None = None
) -> tuple[int, dict[str, str], bytes]:
    """Minimal async HTTP/1.1 GET against the same-port bootstrap endpoint.

    Sync clients (http.client) would block the event loop the WS server runs
    on and deadlock, so the probe stays fully asynchronous.
    """
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    lines = [f"GET {path} HTTP/1.1", f"Host: 127.0.0.1:{port}"]
    for name, value in (headers or {}).items():
        lines.append(f"{name}: {value}")
    lines.extend(["Connection: close", "", ""])
    writer.write("\r\n".join(lines).encode("latin-1"))
    await writer.drain()
    status_line = await asyncio.wait_for(reader.readline(), timeout=5)
    status = int(status_line.split()[1])
    response_headers: dict[str, str] = {}
    while True:
        line = await reader.readline()
        if line in (b"\r\n", b"\n", b""):
            break
        name, _, value = line.decode("latin-1").partition(":")
        response_headers[name.strip().lower()] = value.strip()
    body = b""
    length = int(response_headers.get("content-length", "0"))
    if length:
        body = await asyncio.wait_for(reader.readexactly(length), timeout=5)
    writer.close()
    try:
        await writer.wait_closed()
    except Exception:  # noqa: BLE001 - probe cleanup only
        pass
    return status, response_headers, body


def _expect_unauthorized(exc_info: pytest.ExceptionInfo[Any]) -> None:
    assert isinstance(exc_info.value, InvalidStatus)
    response = exc_info.value.response
    assert response.status_code == 401
    assert b"WS_AUTH_FAILED" in (response.body or b"")


@asynccontextmanager
async def running_front(
    monkeypatch: pytest.MonkeyPatch, mode: str
) -> AsyncIterator[AgentServerFront]:
    _set_mode(monkeypatch, mode)
    front = AgentServerFront(host="127.0.0.1", port=0)
    await front.start()
    front.test_port = front._server.sockets[0].getsockname()[1]
    try:
        yield front
    finally:
        await front.stop()


# ---------------------------------------------------------------------------
# Front entry
# ---------------------------------------------------------------------------


async def test_front_strict_accepts_valid_bearer(monkeypatch: pytest.MonkeyPatch) -> None:
    _provide_env_token(monkeypatch)
    async with running_front(monkeypatch, "strict") as front:
        async with await _open_ws(
            front.test_port, {"Authorization": f"Bearer {TEST_TOKEN}"}
        ) as ws:
            ack = json.loads(await ws.recv())
            assert ack["event"] == "connection.ack"


async def test_front_strict_rejects_missing_credential(monkeypatch: pytest.MonkeyPatch) -> None:
    _provide_env_token(monkeypatch)
    async with running_front(monkeypatch, "strict") as front:
        with pytest.raises(InvalidStatus) as exc_info:
            await _open_ws(front.test_port)
        _expect_unauthorized(exc_info)


async def test_front_strict_rejects_invalid_credential(monkeypatch: pytest.MonkeyPatch) -> None:
    _provide_env_token(monkeypatch)
    async with running_front(monkeypatch, "strict") as front:
        with pytest.raises(InvalidStatus) as exc_info:
            await _open_ws(front.test_port, {"Authorization": "Bearer " + "X" * 44})
        _expect_unauthorized(exc_info)


async def test_front_loopback_exempt_allows_direct_loopback_without_credential(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _provide_env_token(monkeypatch)
    async with running_front(monkeypatch, "loopback-exempt") as front:
        async with await _open_ws(front.test_port) as ws:
            ack = json.loads(await ws.recv())
            assert ack["event"] == "connection.ack"


async def test_front_loopback_exempt_proxy_header_requires_credential(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _provide_env_token(monkeypatch)
    async with running_front(monkeypatch, "loopback-exempt") as front:
        with pytest.raises(InvalidStatus) as exc_info:
            await _open_ws(front.test_port, {"X-Forwarded-For": "203.0.113.9"})
        _expect_unauthorized(exc_info)
        async with await _open_ws(
            front.test_port,
            {"X-Forwarded-For": "203.0.113.9", "Authorization": f"Bearer {TEST_TOKEN}"},
        ) as ws:
            ack = json.loads(await ws.recv())
            assert ack["event"] == "connection.ack"


async def test_front_disabled_accepts_without_credential(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with running_front(monkeypatch, "disabled") as front:
        async with await _open_ws(front.test_port) as ws:
            ack = json.loads(await ws.recv())
            assert ack["event"] == "connection.ack"


async def test_front_unknown_peer_requires_credential_in_loopback_exempt_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A handshake whose peer cannot be confirmed is never exempt."""
    _set_mode(monkeypatch, "loopback-exempt")
    _provide_env_token(monkeypatch)
    # Drive the shared admission directly with peer=None (the shape a legacy
    # callback without protocol subclassing would produce).
    response = ws_auth.handshake_admission("/ws", {}, None, ("/ws", {}), entry="Front")
    assert response[0] == 401
    assert response[2] == b"WS_AUTH_FAILED\n"


async def test_front_bootstrap_status_and_cookie_flow(monkeypatch: pytest.MonkeyPatch) -> None:
    _provide_env_token(monkeypatch)
    async with running_front(monkeypatch, "strict") as front:
        port = front.test_port

        status, headers, body = await _http_get(port, "/ws/auth/session")
        status_payload = json.loads(body)
        assert status == 200
        assert status_payload["auth_required"] is True
        assert status_payload["authenticated"] is False
        assert "mode" not in status_payload
        assert "token" not in json.dumps(status_payload)
        assert headers["cache-control"] == "no-store"

        # Same-origin status query includes mode.
        status, _headers, body = await _http_get(
            port,
            "/ws/auth/session",
            {"Origin": f"http://127.0.0.1:{port}"},
        )
        assert status == 200
        assert json.loads(body)["mode"] == "strict"

        # Cross-origin status query is rejected.
        status, _headers, _body = await _http_get(
            port,
            "/ws/auth/session",
            {"Origin": "http://evil.example.com"},
        )
        assert status == 403

        status, headers, body = await _http_get(
            port,
            "/ws/auth/session",
            {
                "Authorization": f"Bearer {TEST_TOKEN}",
                "Origin": f"http://127.0.0.1:{port}",
            },
        )
        set_cookie = headers.get("set-cookie", "")
        exchange_payload = json.loads(body)
        assert status == 200
        assert exchange_payload["ok"] is True
        assert exchange_payload["expires_in"] == ws_auth.SESSION_TTL_SECONDS
        assert set_cookie.startswith(f"{ws_auth.SESSION_COOKIE_NAME}=")
        assert "HttpOnly" in set_cookie and "Secure" in set_cookie
        assert "SameSite=Strict" in set_cookie and "Path=/ws" in set_cookie
        session_id = set_cookie.split("=", 1)[1].split(";", 1)[0]
        assert session_id

        # Wrong credential never mints a session.
        status, _headers, body = await _http_get(
            port,
            "/ws/auth/session",
            {
                "Authorization": "Bearer " + "X" * 44,
                "Origin": f"http://127.0.0.1:{port}",
            },
        )
        assert status == 401
        assert json.loads(body)["error"] == "WS_AUTH_FAILED"

        # A browser handshake riding the session cookie is accepted under strict.
        # Browsers always attach Origin; the server only honors the cookie when
        # it is same-origin (or allowlisted).
        async with await _open_ws(
            front.test_port,
            {
                "Cookie": f"{ws_auth.SESSION_COOKIE_NAME}={session_id}",
                "Origin": f"http://127.0.0.1:{port}",
            },
        ) as ws:
            ack = json.loads(await ws.recv())
            assert ack["event"] == "connection.ack"
        # A cookie without a trusted Origin is rejected.
        with pytest.raises(InvalidStatus) as exc_info:
            await _open_ws(
                front.test_port,
                {
                    "Cookie": f"{ws_auth.SESSION_COOKIE_NAME}={session_id}",
                    "Origin": "http://evil.example.com",
                },
            )
        _expect_unauthorized(exc_info)


async def test_front_rotation_closes_old_connection_and_invalidates_credential(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with running_front(monkeypatch, "strict") as front:
        state = ws_auth.get_ws_auth_state()
        snapshot = state.ensure_credential()
        assert snapshot.source == "file"
        old_token = snapshot.token

        async with await _open_ws(
            front.test_port, {"Authorization": f"Bearer {old_token}"}
        ) as ws:
            assert json.loads(await ws.recv())["event"] == "connection.ack"
            rotated = state.rotate_credential()
            with pytest.raises(ConnectionClosed) as closed:
                await asyncio.wait_for(ws.recv(), timeout=5)
            assert closed.value.rcvd is not None
            assert closed.value.rcvd.code == ws_auth.ROTATED_CLOSE_CODE

        # The old credential no longer opens a connection.
        with pytest.raises(InvalidStatus) as exc_info:
            await _open_ws(front.test_port, {"Authorization": f"Bearer {old_token}"})
        _expect_unauthorized(exc_info)
        # Old sessions are gone and the rotated credential works.
        assert state.session_remaining("any-session") is None
        async with await _open_ws(
            front.test_port, {"Authorization": f"Bearer {rotated.token}"}
        ) as ws:
            assert json.loads(await ws.recv())["event"] == "connection.ack"


async def test_front_invalid_mode_refuses_startup(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_mode(monkeypatch, "bogus")
    front = AgentServerFront(host="127.0.0.1", port=0)
    with pytest.raises(ValueError, match="security.ws_auth.mode"):
        await front.start()
    assert front._server is None


# ---------------------------------------------------------------------------
# Compatibility entry (AgentWebSocketServer)
# ---------------------------------------------------------------------------


class _HandlerProbe:
    """Records whether a connection ever reached the business handler."""

    def __init__(self) -> None:
        self.connections = 0

    async def __call__(self, ws: Any) -> None:
        self.connections += 1
        try:
            # Mirror the real handlers' connection.ack so clients can settle.
            await ws.send(
                json.dumps({"type": "event", "event": "connection.ack", "payload": {}})
            )
            async for _raw in ws:
                pass
        except Exception:  # noqa: BLE001 - test probe only
            pass


@asynccontextmanager
async def running_compat(
    monkeypatch: pytest.MonkeyPatch, mode: str
) -> AsyncIterator[Any]:
    """Bind the real compatibility transport without building a Runtime.

    ``_bind_transport`` is the production wiring (serve options, protocol
    subclass, ``_process_request``); only the post-upgrade handler is a probe
    so tests can assert that rejected handshakes never dispatch business work.
    """
    _set_mode(monkeypatch, mode)
    server = agent_ws_server.AgentWebSocketServer.__new__(
        agent_ws_server.AgentWebSocketServer
    )
    server._host = "127.0.0.1"
    server._port = 0
    server._ping_interval = None
    server._ping_timeout = None
    probe = _HandlerProbe()
    server._connection_handler = probe
    await server._bind_transport()
    server.test_port = server._server.sockets[0].getsockname()[1]
    server.probe = probe
    try:
        yield server
    finally:
        server._server.close()
        await server._server.wait_closed()


async def test_compat_strict_accepts_valid_bearer(monkeypatch: pytest.MonkeyPatch) -> None:
    _provide_env_token(monkeypatch)
    async with running_compat(monkeypatch, "strict") as server:
        async with await _open_ws(
            server.test_port, {"Authorization": f"Bearer {TEST_TOKEN}"}
        ) as ws:
            ack = json.loads(await ws.recv())
            assert ack["event"] == "connection.ack"
        assert server.probe.connections == 1


async def test_compat_strict_rejects_missing_credential(monkeypatch: pytest.MonkeyPatch) -> None:
    _provide_env_token(monkeypatch)
    async with running_compat(monkeypatch, "strict") as server:
        with pytest.raises(InvalidStatus) as exc_info:
            await _open_ws(server.test_port)
        _expect_unauthorized(exc_info)
        # No business dispatch happened for the rejected handshake.
        assert server.probe.connections == 0


async def test_compat_strict_rejects_invalid_credential(monkeypatch: pytest.MonkeyPatch) -> None:
    _provide_env_token(monkeypatch)
    async with running_compat(monkeypatch, "strict") as server:
        with pytest.raises(InvalidStatus) as exc_info:
            await _open_ws(server.test_port, {"Authorization": "Bearer " + "X" * 44})
        _expect_unauthorized(exc_info)
        assert server.probe.connections == 0


async def test_compat_loopback_exempt_allows_direct_loopback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _provide_env_token(monkeypatch)
    async with running_compat(monkeypatch, "loopback-exempt") as server:
        async with await _open_ws(server.test_port) as ws:
            ack = json.loads(await ws.recv())
            assert ack["event"] == "connection.ack"
        assert server.probe.connections == 1


async def test_compat_loopback_exempt_proxy_header_requires_credential(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _provide_env_token(monkeypatch)
    async with running_compat(monkeypatch, "loopback-exempt") as server:
        with pytest.raises(InvalidStatus) as exc_info:
            await _open_ws(server.test_port, {"X-Forwarded-For": "203.0.113.9"})
        _expect_unauthorized(exc_info)
        async with await _open_ws(
            server.test_port,
            {"X-Forwarded-For": "203.0.113.9", "Authorization": f"Bearer {TEST_TOKEN}"},
        ) as ws:
            assert json.loads(await ws.recv())["event"] == "connection.ack"


async def test_compat_disabled_accepts_without_credential(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with running_compat(monkeypatch, "disabled") as server:
        async with await _open_ws(server.test_port) as ws:
            ack = json.loads(await ws.recv())
            assert ack["event"] == "connection.ack"
        assert server.probe.connections == 1


async def test_compat_bootstrap_exchanges_cookie(monkeypatch: pytest.MonkeyPatch) -> None:
    _provide_env_token(monkeypatch)
    async with running_compat(monkeypatch, "strict") as server:
        port = server.test_port
        status, headers, _body = await _http_get(
            port,
            "/ws/auth/session",
            {
                "Authorization": f"Bearer {TEST_TOKEN}",
                "Origin": f"http://127.0.0.1:{port}",
            },
        )
        assert status == 200
        set_cookie = headers.get("set-cookie", "")
        assert set_cookie.startswith(f"{ws_auth.SESSION_COOKIE_NAME}=")
        session_id = set_cookie.split("=", 1)[1].split(";", 1)[0]
        async with await _open_ws(
            server.test_port,
            {
                "Cookie": f"{ws_auth.SESSION_COOKIE_NAME}={session_id}",
                "Origin": f"http://127.0.0.1:{port}",
            },
        ) as ws:
            assert json.loads(await ws.recv())["event"] == "connection.ack"
