"""Unit tests for the shared WebSocket admission policy (S1, design §5.1)."""

import json
import sys
from http import HTTPStatus
from pathlib import Path

import pytest

from jiuwenswarm.server.front import ws_auth

VALID_TOKEN = "A" * 44


@pytest.fixture(autouse=True)
def _fresh_ws_auth_state(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Isolate every test from process state, env and the real data root."""
    monkeypatch.delenv(ws_auth.WS_AUTH_TOKEN_ENV, raising=False)
    credential_path = tmp_path / "auth" / "ws_instance_token.json"
    monkeypatch.setattr(ws_auth, "instance_credential_path", lambda: credential_path)
    ws_auth.reset_ws_auth_state()
    yield credential_path
    ws_auth.reset_ws_auth_state()
    return credential_path  # pragma: no cover - fixture teardown


# ---------------------------------------------------------------------------
# Mode resolution
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("bind_host", "expected"),
    [("127.0.0.1", "loopback-exempt"), ("::1", "loopback-exempt"), ("localhost", "loopback-exempt"),
     ("0.0.0.0", "strict"), ("", "strict"), ("192.168.1.8", "strict")],
)
def test_default_mode_follows_bind_host(bind_host: str, expected: str) -> None:
    assert ws_auth.default_mode_for_bind_host(bind_host) == expected


def test_mode_resolution_accepts_valid_values_case_insensitive() -> None:
    for value, expected in (("strict", "strict"), (" Loopback-Exempt ", "loopback-exempt"), ("DISABLED", "disabled")):
        assert ws_auth.resolve_ws_auth_mode({"ws_auth": {"mode": value}}, "0.0.0.0") == expected


def test_mode_resolution_rejects_invalid_value() -> None:
    with pytest.raises(ValueError, match="security.ws_auth.mode"):
        ws_auth.resolve_ws_auth_mode({"ws_auth": {"mode": "permissive"}}, "127.0.0.1")


def test_mode_resolution_defaults_when_unset() -> None:
    assert ws_auth.resolve_ws_auth_mode({}, "127.0.0.1") == "loopback-exempt"
    assert ws_auth.resolve_ws_auth_mode({"ws_auth": {}}, "0.0.0.0") == "strict"
    assert ws_auth.resolve_ws_auth_mode(None, "127.0.0.1") == "loopback-exempt"


# ---------------------------------------------------------------------------
# Instance credential
# ---------------------------------------------------------------------------


def test_credential_generated_on_first_start(_fresh_ws_auth_state: Path) -> None:
    path = _fresh_ws_auth_state
    snapshot = ws_auth.load_instance_credential(env={}, path=path)
    assert snapshot.status == "ok"
    assert snapshot.source == "file"
    assert snapshot.token is not None
    assert len(snapshot.token) >= ws_auth.MIN_GENERATED_TOKEN_CHARS
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["token"] == snapshot.token


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX file mode")
def test_credential_file_created_with_posix_0600(_fresh_ws_auth_state: Path) -> None:
    import os

    path = _fresh_ws_auth_state
    ws_auth.load_instance_credential(env={}, path=path)
    assert (os.stat(path).st_mode & 0o777) == 0o600


def _icacls_text(path: Path) -> str:
    import subprocess

    return subprocess.run(
        ["icacls", str(path)], capture_output=True, text=True, encoding="utf-8", errors="replace", check=True
    ).stdout.lower()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows ACL check")
def test_credential_file_acl_restricted_on_windows(_fresh_ws_auth_state: Path) -> None:
    path = _fresh_ws_auth_state
    ws_auth.load_instance_credential(env={}, path=path)
    out = _icacls_text(path)
    assert "builtin\\users" not in out and "everyone" not in out
    ws_auth.write_rotated_credential(path, "R" * 44)
    out_rotated = _icacls_text(path)
    assert "builtin\\users" not in out_rotated and "everyone" not in out_rotated


def test_restrict_credential_file_permissions_windows_args_and_failure_warning(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, tmp_path: Path
) -> None:
    import subprocess

    target = tmp_path / "ws_instance_token.json"
    target.write_text("{}", encoding="utf-8")
    calls: list[list[str]] = []
    rc = {"icacls": 0}

    def _fake_run(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(cmd)
        if cmd[0] == "whoami":
            return subprocess.CompletedProcess(cmd, 0, stdout='"HOST\\alice","S-1-5-21-1-2-3-1001"\n', stderr="")
        return subprocess.CompletedProcess(cmd, rc["icacls"], stdout="", stderr="")

    monkeypatch.setattr(ws_auth.os, "name", "nt")
    monkeypatch.setattr(ws_auth.subprocess, "run", _fake_run)
    assert ws_auth._restrict_credential_file_permissions(target) is True
    assert calls[1][:5] == ["icacls", str(target), "/inheritance:r", "/grant:r", "*S-1-5-21-1-2-3-1001:F"]

    rc["icacls"] = 5
    with caplog.at_level("WARNING"):
        assert ws_auth._restrict_credential_file_permissions(target) is False
    assert any("ACL" in record.message for record in caplog.records)


def test_concurrent_start_reuses_same_value(_fresh_ws_auth_state: Path) -> None:
    path = _fresh_ws_auth_state
    first = ws_auth.load_instance_credential(env={}, path=path)
    second = ws_auth.load_instance_credential(env={}, path=path)
    assert first.token == second.token


def test_env_token_wins_and_skips_file(_fresh_ws_auth_state: Path) -> None:
    path = _fresh_ws_auth_state
    snapshot = ws_auth.load_instance_credential(
        env={ws_auth.WS_AUTH_TOKEN_ENV: "E" * 44}, path=path
    )
    assert snapshot.source == "env"
    assert snapshot.token == "E" * 44
    assert not path.exists()


def test_blank_env_token_falls_back_to_file(_fresh_ws_auth_state: Path) -> None:
    snapshot = ws_auth.load_instance_credential(
        env={ws_auth.WS_AUTH_TOKEN_ENV: "   "}, path=_fresh_ws_auth_state
    )
    assert snapshot.source == "file"


@pytest.mark.parametrize(
    "content",
    ["", "not json at all", json.dumps({"created_at": "2026-01-01T00:00:00Z"}), json.dumps({"token": ""}), json.dumps({"token": 12345})],
)
def test_corrupt_credential_file_fails_closed_without_regeneration(_fresh_ws_auth_state: Path, content: str) -> None:
    path = _fresh_ws_auth_state
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    snapshot = ws_auth.load_instance_credential(env={}, path=path)
    assert snapshot.status == "unavailable" and snapshot.token is None and "delete" in (snapshot.error or "")
    assert path.read_text(encoding="utf-8") == content


def test_credential_error_does_not_echo_token_value(_fresh_ws_auth_state: Path) -> None:
    path = _fresh_ws_auth_state
    path.parent.mkdir(parents=True, exist_ok=True)
    secret = "supersecretvalue123"
    # Truncated JSON: unparsable, so the loader must fail closed and its
    # error must not carry the file content (including the token fragment).
    path.write_text(f'{{"token": "{secret}"', encoding="utf-8")
    snapshot = ws_auth.load_instance_credential(env={}, path=path)
    assert snapshot.status == "unavailable"
    assert snapshot.error is not None
    assert secret not in snapshot.error


# ---------------------------------------------------------------------------
# Peer and header helpers
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("peer", "expected"),
    [(("127.0.0.1", 51234), True), (("::1", 51234), True), (("::ffff:127.0.0.1", 51234), True),
     (("192.168.1.9", 51234), False), (("10.0.0.3", 51234), False), (None, None),
     (("example.invalid", 51234), None), ((), None)],
)
def test_is_loopback_peer(peer: object, expected: bool | None) -> None:
    assert ws_auth.is_loopback_peer(peer) == expected


def test_proxy_headers_detected() -> None:
    assert not ws_auth.peer_has_proxy_headers({})
    # Production header containers are case-insensitive; plain-dict fakes use
    # the lowercase spellings the helper probes.
    for name in ("x-forwarded-for", "forwarded", "x-real-ip", "x-forwarded-proto"):
        assert ws_auth.peer_has_proxy_headers({name: "1.2.3.4"})


def test_extract_bearer_token() -> None:
    assert ws_auth.extract_bearer_token({"Authorization": f"Bearer {VALID_TOKEN}"}) == VALID_TOKEN
    assert ws_auth.extract_bearer_token({"authorization": f"bearer {VALID_TOKEN}"}) == VALID_TOKEN
    assert ws_auth.extract_bearer_token({"Authorization": "Bearer"}) is None
    assert ws_auth.extract_bearer_token({"Authorization": "Basic abc"}) is None
    assert ws_auth.extract_bearer_token({}) is None


def test_extract_session_cookie() -> None:
    headers = {"Cookie": f"other=1; {ws_auth.SESSION_COOKIE_NAME}=sess-value"}
    assert ws_auth.extract_session_cookie(headers) == "sess-value"
    assert ws_auth.extract_session_cookie({"Cookie": "other=1"}) is None
    assert ws_auth.extract_session_cookie({}) is None


def test_origin_matches_host() -> None:
    assert ws_auth.origin_matches_host("http://127.0.0.1:5173", "127.0.0.1:5173")
    assert ws_auth.origin_matches_host("https://app.example.com", "app.example.com")
    assert not ws_auth.origin_matches_host("http://evil.example.com", "127.0.0.1:5173")
    assert not ws_auth.origin_matches_host("http://127.0.0.1:9999", "127.0.0.1:5173")


# ---------------------------------------------------------------------------
# Admission matrix
# ---------------------------------------------------------------------------


def _credential_ok() -> ws_auth.CredentialSnapshot:
    return ws_auth.CredentialSnapshot(status="ok", token=VALID_TOKEN, source="env")


def _credential_unavailable() -> ws_auth.CredentialSnapshot:
    return ws_auth.CredentialSnapshot(status="unavailable", error="broken file")


def _evaluate(**overrides: object) -> ws_auth.AdmissionDecision:
    kwargs: dict[str, object] = {
        "mode": "strict",
        "credential": _credential_ok(),
        "peer_loopback": False,
        "proxy_present": False,
        "bearer_token": None,
        "session_cookie": None,
        "session_valid": False,
    }
    kwargs.update(overrides)
    return ws_auth.evaluate_admission(**kwargs)  # type: ignore[arg-type]


def test_strict_requires_credential_for_every_peer() -> None:
    for peer_loopback in (True, False, None):
        decision = _evaluate(mode="strict", peer_loopback=peer_loopback)
        assert not decision.allowed
        assert decision.reason == "missing_credential"


def test_strict_accepts_valid_bearer_and_rejects_invalid() -> None:
    ok = _evaluate(mode="strict", bearer_token=VALID_TOKEN)
    assert ok.allowed and ok.reason == "bearer" and ok.credential_authenticated
    bad = _evaluate(mode="strict", bearer_token="B" * 44)
    assert not bad.allowed and bad.reason == "invalid_credential"


def test_strict_accepts_valid_session_cookie_only() -> None:
    ok = _evaluate(mode="strict", session_cookie="sess", session_valid=True)
    assert ok.allowed and ok.reason == "session_cookie"
    expired = _evaluate(mode="strict", session_cookie="sess", session_valid=False)
    assert not expired.allowed and expired.reason == "session_invalid"


def test_loopback_exempt_grants_only_direct_loopback_without_proxy() -> None:
    assert _evaluate(mode="loopback-exempt", peer_loopback=True).allowed
    # Unknown peer: never exempt.
    assert not _evaluate(mode="loopback-exempt", peer_loopback=None).allowed
    # Remote peer: requires credential.
    assert not _evaluate(mode="loopback-exempt", peer_loopback=False).allowed
    # Proxy headers cancel the exemption even for a loopback peer.
    proxied = _evaluate(mode="loopback-exempt", peer_loopback=True, proxy_present=True)
    assert not proxied.allowed


def test_loopback_exempt_accepts_remote_with_valid_credential() -> None:
    decision = _evaluate(
        mode="loopback-exempt", peer_loopback=False, bearer_token=VALID_TOKEN
    )
    assert decision.allowed and decision.credential_authenticated


def test_disabled_accepts_everything_but_is_explicit_only() -> None:
    decision = _evaluate(mode="disabled", credential=_credential_unavailable())
    assert decision.allowed and decision.reason == "disabled"


def test_unavailable_credential_blocks_credential_required_handshakes() -> None:
    strict = _evaluate(mode="strict", credential=_credential_unavailable())
    assert not strict.allowed and strict.reason == "credential_unavailable"
    remote = _evaluate(
        mode="loopback-exempt", peer_loopback=False, credential=_credential_unavailable()
    )
    assert not remote.allowed and remote.reason == "credential_unavailable"
    # The loopback exemption itself survives a broken credential file.
    exempt = _evaluate(
        mode="loopback-exempt", peer_loopback=True, credential=_credential_unavailable()
    )
    assert exempt.allowed


# ---------------------------------------------------------------------------
# Response builders
# ---------------------------------------------------------------------------


def test_unauthorized_response_legacy_shape() -> None:
    status, headers, body = ws_auth.unauthorized_auth_response(("/ws", {}))
    assert status == HTTPStatus.UNAUTHORIZED
    assert body == b"WS_AUTH_FAILED\n"
    assert ("Cache-Control", "no-store") in headers


def test_unauthorized_response_modern_shape() -> None:
    class _Request:
        path = "/ws"
        headers = {}

    class _Connection:
        remote_address = ("127.0.0.1", 1)

    response = ws_auth.unauthorized_auth_response((_Connection(), _Request()))
    assert response.status_code == HTTPStatus.UNAUTHORIZED
    assert response.body == b"WS_AUTH_FAILED\n"


# ---------------------------------------------------------------------------
# Bootstrap sessions, rate limiting, rotation
# ---------------------------------------------------------------------------


_BASE_HOST = {"Host": "127.0.0.1:18092"}
_SAME_ORIGIN = {**_BASE_HOST, "Origin": "http://127.0.0.1:18092"}


def _bootstrap(state: ws_auth.WsAuthState, headers: dict[str, str], peer: tuple[str, int] = ("127.0.0.1", 5), entry: str | None = None) -> tuple[int, list[tuple[str, str]], bytes]:
    return ws_auth.handle_auth_bootstrap("/ws/auth/session", headers, peer, ("/ws/auth/session", headers), state=state, entry=entry)


def test_bootstrap_status_reports_without_credential() -> None:
    state = ws_auth.get_ws_auth_state()
    state.mode, state.credential = "strict", _credential_ok()
    status, headers, body = _bootstrap(state, _SAME_ORIGIN)
    assert status == HTTPStatus.OK
    assert json.loads(body) == {"authenticated": False, "auth_required": True, "expires_in": None, "mode": "strict"}
    assert ("Cache-Control", "no-store") in headers


def test_bootstrap_status_origin_guards_and_mode_omission() -> None:
    state = ws_auth.get_ws_auth_state()
    state.mode, state.credential = "strict", _credential_ok()
    assert _bootstrap(state, {}, ("127.0.0.1", 10))[0] == HTTPStatus.FORBIDDEN
    for bad in (
        {**_BASE_HOST, "Origin": "http://evil.example.com"},
        {**_BASE_HOST, "Referer": "http://evil.example.com/page"},
        {**_BASE_HOST, "Sec-Fetch-Site": "cross-site"},
    ):
        assert _bootstrap(state, bad, ("127.0.0.1", 11))[0] == HTTPStatus.FORBIDDEN
    resp = _bootstrap(state, _BASE_HOST, ("127.0.0.1", 12))
    assert resp[0] == HTTPStatus.OK and "mode" not in json.loads(resp[2]) and json.loads(resp[2])["auth_required"] is True
    fetch_same = _bootstrap(state, {**_BASE_HOST, "Sec-Fetch-Site": "same-origin"}, ("127.0.0.1", 13))
    assert fetch_same[0] == HTTPStatus.OK and json.loads(fetch_same[2])["mode"] == "strict"


def test_bootstrap_status_is_rate_limited_per_peer() -> None:
    state = ws_auth.get_ws_auth_state()
    state.mode, state.credential = "strict", _credential_ok()
    for _ in range(ws_auth.BOOTSTRAP_STATUS_MAX_ATTEMPTS_PER_WINDOW):
        assert _bootstrap(state, _BASE_HOST, ("192.168.1.9", 5))[0] == HTTPStatus.OK
    assert _bootstrap(state, _BASE_HOST, ("192.168.1.9", 5))[0] == HTTPStatus.TOO_MANY_REQUESTS


def test_bootstrap_status_reports_loopback_exempt_as_not_required() -> None:
    state = ws_auth.get_ws_auth_state()
    state.mode, state.credential = "loopback-exempt", _credential_ok()
    assert json.loads(_bootstrap(state, _BASE_HOST)[2])["auth_required"] is False


def test_bootstrap_exchange_issues_scoped_cookie() -> None:
    state = ws_auth.get_ws_auth_state()
    state.mode, state.credential = "strict", _credential_ok()
    status, headers, body = _bootstrap(state, {**_SAME_ORIGIN, "Authorization": f"Bearer {VALID_TOKEN}"})
    assert status == HTTPStatus.OK
    payload = json.loads(body)
    assert payload["ok"] is True and isinstance(payload["expires_in"], int)
    cookie = next(v for k, v in headers if k == "Set-Cookie")
    assert cookie.startswith(f"{ws_auth.SESSION_COOKIE_NAME}=") and "Path=/ws" in cookie
    assert "HttpOnly" in cookie and "Secure" in cookie and "SameSite=Strict" in cookie
    assert state.session_remaining(cookie.split("=", 1)[1].split(";", 1)[0]) is not None


def test_bootstrap_exchange_rejects_cross_site_and_wrong_token() -> None:
    state = ws_auth.get_ws_auth_state()
    state.mode = "strict"
    assert _bootstrap(state, {**_BASE_HOST, "Origin": "http://evil.example.com", "Authorization": f"Bearer {VALID_TOKEN}"})[0] == HTTPStatus.FORBIDDEN
    wrong = _bootstrap(state, {**_SAME_ORIGIN, "Authorization": "Bearer " + "X" * 44})
    assert wrong[0] == HTTPStatus.UNAUTHORIZED and json.loads(wrong[2])["error"] == "WS_AUTH_FAILED"


def test_bootstrap_exchange_is_rate_limited_per_source() -> None:
    state = ws_auth.get_ws_auth_state()
    state.mode, state.credential = "strict", _credential_ok()
    bad = {**_SAME_ORIGIN, "Authorization": "Bearer " + "X" * 44}
    for _ in range(ws_auth.BOOTSTRAP_MAX_ATTEMPTS_PER_WINDOW):
        assert _bootstrap(state, bad, ("127.0.0.1", 5))[0] == HTTPStatus.UNAUTHORIZED
    assert _bootstrap(state, bad, ("127.0.0.1", 5))[0] == HTTPStatus.TOO_MANY_REQUESTS
    assert _bootstrap(state, bad, ("127.0.0.1", 6))[0] == HTTPStatus.UNAUTHORIZED
    assert _bootstrap(state, bad, ("192.168.1.9", 5))[0] == HTTPStatus.UNAUTHORIZED
    good = {**_SAME_ORIGIN, "Authorization": f"Bearer {VALID_TOKEN}"}
    for _ in range(ws_auth.BOOTSTRAP_MAX_ATTEMPTS_PER_WINDOW + 2):
        assert _bootstrap(state, good, ("127.0.0.1", 7))[0] == HTTPStatus.OK


def test_bootstrap_exchange_unavailable_credential_reports_actionable_error() -> None:
    state = ws_auth.get_ws_auth_state()
    state.mode, state.credential = "strict", ws_auth.CredentialSnapshot(status="unavailable", error="broken file")
    resp = _bootstrap(state, {**_SAME_ORIGIN, "Authorization": f"Bearer {VALID_TOKEN}"})
    assert resp[0] == HTTPStatus.SERVICE_UNAVAILABLE and json.loads(resp[2])["error"] == "WS_AUTH_UNAVAILABLE"


def test_non_bootstrap_paths_are_ignored() -> None:
    assert ws_auth.handle_auth_bootstrap("/ws", {}, None, ("/ws", {})) is None
    assert ws_auth.handle_auth_bootstrap("/ws/auth/other", {}, None, ("/ws/auth/other", {})) is None


def test_session_expiry_and_rotation_invalidation() -> None:
    state = ws_auth.get_ws_auth_state()
    session_id, ttl = state.create_session(now=1000.0)
    assert ttl == ws_auth.SESSION_TTL_SECONDS
    assert state.session_remaining(session_id, now=1500.0) == ws_auth.SESSION_TTL_SECONDS - 500
    assert state.session_remaining(session_id, now=1000.0 + ttl + 1) is None
    state.clear_sessions()
    assert state.session_remaining(session_id, now=1500.0) is None


def test_rotation_rewrites_file_and_closes_authenticated_connections(
    monkeypatch: pytest.MonkeyPatch, _fresh_ws_auth_state: Path
) -> None:
    path, state = _fresh_ws_auth_state, ws_auth.get_ws_auth_state()
    old = state.ensure_credential()
    assert old.source == "file"
    closed: list[tuple[int, str]] = []

    class _FakeConn:
        request_headers = {"Authorization": f"Bearer {VALID_TOKEN}"}

        def close(self, code: int, reason: str) -> None:
            closed.append((code, reason))

    fake_conn = _FakeConn()
    state.register_credential_connection(fake_conn)
    rotated = state.rotate_credential()
    assert rotated.status == "ok" and rotated.source == "file" and rotated.token != old.token
    assert state.generation == 1 and json.loads(path.read_text(encoding="utf-8"))["token"] == rotated.token
    assert closed == [(ws_auth.ROTATED_CLOSE_CODE, ws_auth.ROTATED_CLOSE_REASON)]
    assert not ws_auth.evaluate_admission(
        mode="strict", credential=rotated, peer_loopback=False, proxy_present=False,
        bearer_token=old.token, session_cookie=None, session_valid=False,
    ).allowed


def test_rotation_rejects_env_sourced_credential(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ws_auth.WS_AUTH_TOKEN_ENV, "E" * 44)
    state = ws_auth.get_ws_auth_state()
    snapshot = state.ensure_credential()
    assert snapshot.source == "env"
    with pytest.raises(RuntimeError, match="WS_AUTH_TOKEN"):
        state.rotate_credential()


def test_register_credential_connection_reads_both_api_header_surfaces() -> None:
    state = ws_auth.get_ws_auth_state()

    class _LegacyWs:
        request_headers = {"Authorization": f"Bearer {VALID_TOKEN}"}

    class _ModernWs:
        class _Request:
            headers = {"Cookie": f"{ws_auth.SESSION_COOKIE_NAME}=sess"}

        request = _Request()

    class _ExemptWs:
        request_headers = {}

    legacy_ws = _LegacyWs()
    modern_ws = _ModernWs()
    exempt_ws = _ExemptWs()
    state.register_credential_connection(legacy_ws)
    state.register_credential_connection(modern_ws)
    state.register_credential_connection(exempt_ws)
    assert len(state._authenticated_conns) == 2

def test_handshake_admission_rejects_and_logs_actionable_error(caplog: pytest.LogCaptureFixture) -> None:
    state = ws_auth.get_ws_auth_state()
    state.mode = "strict"
    state.credential = ws_auth.CredentialSnapshot(status="unavailable", error="credential file is invalid: fix it")
    with caplog.at_level("ERROR"):
        response = ws_auth.handshake_admission("/ws", {}, ("127.0.0.1", 5), ("/ws", {}), entry="Front")
    assert response[0] == HTTPStatus.UNAUTHORIZED and any("fix it" in r.message for r in caplog.records)


def test_handshake_admission_warns_on_each_disabled_acceptance(caplog: pytest.LogCaptureFixture) -> None:
    ws_auth.get_ws_auth_state().mode = "disabled"
    with caplog.at_level("WARNING"):
        assert ws_auth.handshake_admission("/ws", {}, ("127.0.0.1", 5), ("/ws", {}), entry="Front") is None
    assert any("mode=disabled" in r.message for r in caplog.records)


def test_startup_auth_logs_guidance_without_credential_value(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, _fresh_ws_auth_state: Path
) -> None:
    monkeypatch.setattr(ws_auth, "load_security_config_section", lambda: {"ws_auth": {"mode": "strict"}})
    state = ws_auth.get_ws_auth_state()
    with caplog.at_level("INFO"):
        assert state.ensure_startup_auth("127.0.0.1", "Front") == "strict"
    joined = "\n".join(str(r.getMessage()) for r in caplog.records)
    assert _fresh_ws_auth_state.name in joined and ws_auth.WS_AUTH_TOKEN_ENV in joined
    assert state.credential and state.credential.token and state.credential.token not in joined


def test_startup_auth_refuses_invalid_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ws_auth, "load_security_config_section", lambda: {"ws_auth": {"mode": "bogus"}})
    with pytest.raises(ValueError, match="security.ws_auth.mode"):
        ws_auth.get_ws_auth_state().ensure_startup_auth("127.0.0.1", "Front")


@pytest.mark.parametrize(
    ("first_entry", "first_host", "first_expected", "second_entry", "second_host", "second_expected"),
    [
        ("Front", "127.0.0.1", "loopback-exempt", "AgentWebSocketServer", "0.0.0.0", "strict"),
        ("AgentWebSocketServer", "0.0.0.0", "strict", "Front", "127.0.0.1", "loopback-exempt"),
    ],
)
def test_startup_auth_resolves_default_mode_per_listener_bind_class(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
    first_entry: str, first_host: str, first_expected: str,
    second_entry: str, second_host: str, second_expected: str,
) -> None:
    monkeypatch.setattr(ws_auth, "load_security_config_section", lambda: {})
    state = ws_auth.get_ws_auth_state()
    with caplog.at_level("WARNING"):
        assert state.ensure_startup_auth(first_host, first_entry) == first_expected
        assert state.ensure_startup_auth(second_host, second_entry) == second_expected
    assert state.mode_for_entry(first_entry) == first_expected
    assert state.mode_for_entry(second_entry) == second_expected
    assert any("不同默认准入模式" in record.message for record in caplog.records)
    assert ws_auth.handshake_admission("/ws", {}, ("127.0.0.1", 5000), ("/ws", {}), entry="Front") is None
    assert ws_auth.handshake_admission("/ws", {}, ("127.0.0.1", 5000), ("/ws", {}), entry="AgentWebSocketServer")[0] == HTTPStatus.UNAUTHORIZED
    front_status = json.loads(_bootstrap(state, _SAME_ORIGIN, ("127.0.0.1", 5001), entry="Front")[2])
    compat_status = json.loads(_bootstrap(state, _SAME_ORIGIN, ("127.0.0.1", 5002), entry="AgentWebSocketServer")[2])
    assert (front_status["mode"], front_status["auth_required"]) == ("loopback-exempt", False)
    assert (compat_status["mode"], compat_status["auth_required"]) == ("strict", True)
