"""Unit tests for E14 desktop hybrid execution API & extension skill reader."""

from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from jiuwenswarm.channels.web.enterprise_web_server import desktop_api
from jiuwenswarm.server.runtime import desktop_extension_skill, extension_package_manager as packages


def _make_app():
    app = FastAPI()
    app.state.identity = AsyncMock()
    app.state.upstream = AsyncMock()
    authorize = AsyncMock(side_effect=HTTPException(403, "Not admitted"))
    desktop_api.register(
        app,
        "https://identity.example.net",
        authorize,
        lambda _target: "https://gateway.example.net",
        lambda _target: "https://gateway.example.net",
        websocket_enabled=True,
    )
    return app, authorize


def test_desktop_redeem_forces_user_surface_and_enforces_size_and_error_isolation() -> None:
    app, _ = _make_app()
    client = TestClient(app)
    try:
        # Reject invalid payloads without contacting identity
        for bad_body in ({}, [], {"key": ""}, {"key": "x" * 8193}):
            assert client.post("/desktop/v1/auth/redeem", json=bad_body).status_code == 400
        oversized = b'{"key":"' + b"a" * (16 * 1024 + 1) + b'"}'
        assert (
            client.post(
                "/desktop/v1/auth/redeem",
                content=oversized,
                headers={"content-type": "application/json"},
            ).status_code
            == 413
        )
        app.state.identity.request.assert_not_awaited()

        # Valid redeem forces user surface and strips extra fields
        reply_payload = {
            "user_id": "emp_1",
            "access_token": "tok-a",
            "refresh_token": "tok-r",
        }
        app.state.identity.request.return_value = httpx.Response(200, json=reply_payload)
        res = client.post("/desktop/v1/auth/redeem", json={"key": "k-1", "surface": "manager"})
        assert res.status_code == 200
        assert res.json() == reply_payload
        assert res.headers["cache-control"] == "no-store"
        app.state.identity.request.assert_awaited_once_with(
            "POST",
            "https://identity.example.net/v1/auth/desktop-key",
            headers={"X-Jiuwen-Web-Surface": "user"},
            json={"key": "k-1"},
        )

        # Upstream error details never leak
        app.state.identity.request.return_value = httpx.Response(401, text="internal secret stack")
        denied = client.post("/desktop/v1/auth/redeem", json={"key": "k-bad"})
        assert denied.status_code == 401
        assert "internal secret stack" not in denied.text

        # Unavailable identity returns 503
        app.state.identity.request.side_effect = httpx.ConnectError("offline")
        assert client.get("/desktop/v1/auth/public-key").status_code == 503
    finally:
        client.close()


def test_desktop_generic_plugin_rpc_isolates_session_scope_and_enforces_authz() -> None:
    app, authorize = _make_app()
    client = TestClient(app)
    try:
        # Unadmitted user rejected across all desktop endpoints
        for path in ("chat/completions", "skills", "connectors/demo", "plugins/sample-plugin/rpc"):
            assert client.post(f"/desktop/v1/{path}", json={}).status_code == 403

        routing = {"user_id": "alice", "group_id": "org-a", "bot_id": "bot-1"}
        context = {"cluster_id": "cluster-1"}
        authorize.side_effect = None
        authorize.return_value = (routing, context, object())

        # Invalid plugin id rejected
        assert client.post("/desktop/v1/plugins/..bad/rpc", json={"method": "ping"}).status_code in (400, 404)

        # Invalid desktop session id rejected before touching gateway
        bad_sess = client.post(
            "/desktop/v1/plugins/sample-plugin/rpc",
            json={"method": "get_state", "session_id": "../escape", "params": {}},
        )
        assert bad_sess.status_code == 400
        app.state.upstream.post.assert_not_awaited()

        # Valid call forwards through E5 generic plugin HTTP RPC with isolated desktop: session key
        app.state.upstream.post.return_value = httpx.Response(200, json={"ok": True})
        ok = client.post(
            "/desktop/v1/plugins/sample-plugin/rpc",
            json={"method": "get_state", "session_id": "local-s1", "params": {"k": "v"}},
            headers={"Authorization": "Bearer user-jwt"},
        )
        assert ok.status_code == 200
        assert ok.headers["cache-control"] == "no-store"
        call_args = app.state.upstream.post.call_args
        assert call_args.args[0] == "https://gateway.example.net/api/application-plugins/sample-plugin/rpc"
        forwarded_json = call_args.kwargs["json"]
        assert forwarded_json["method"] == "get_state"
        assert forwarded_json["params"]["k"] == "v"
        s1_key = forwarded_json["params"]["session_id"]
        assert s1_key.startswith("desktop:")

        # Different tenant/user/cluster derives a different key
        s2_key = desktop_api.desktop_session_key(
            {**routing, "user_id": "bob"}, "cluster-1", "local-s1"
        )
        s3_key = desktop_api.desktop_session_key(routing, "cluster-2", "local-s1")
        assert len({s1_key, s2_key, s3_key}) == 3
    finally:
        client.close()


def test_desktop_extension_skill_reads_docs_and_blocks_traversal_and_code(tmp_path: Path) -> None:
    ext_dir = tmp_path / "ext-demo"
    skill_dir = ext_dir / "skills" / "guide"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text("# Usage Guide\nSafe content", encoding="utf-8")
    (skill_dir / "script.py").write_text("print('secret')", encoding="utf-8")
    (skill_dir / ".hidden.md").write_text("hidden", encoding="utf-8")
    outside = tmp_path / "outside.md"
    outside.write_text("outside secret", encoding="utf-8")
    os.symlink(outside, skill_dir / "link.md")

    card = {"installed": True, "skills": [{"id": "guide"}]}
    with (
        patch.object(packages, "show_plugin_package", return_value=card),
        patch.object(packages, "resolve_plugin_runtime_dir", return_value=ext_dir),
    ):
        doc = desktop_extension_skill.read_extension_skill("ext-demo", "guide", "SKILL.md")
        assert doc["encoding"] == "utf-8"
        assert "Safe content" in doc["content"]

        # Block code files, hidden files, traversal, backslashes, symlinks
        for bad_path in ("script.py", ".hidden.md", "../outside.md", "sub\\SKILL.md", "link.md"):
            with pytest.raises(ValueError):
                desktop_extension_skill.read_extension_skill("ext-demo", "guide", bad_path)

        # Block unregistered skill
        with pytest.raises(ValueError):
            desktop_extension_skill.read_extension_skill("ext-demo", "other-skill", "SKILL.md")


def test_enterprise_backend_desktop_route_precedence_and_surface_isolation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify /desktop/v1/* routes precede gateway_proxy catch-all and desktop-key stays off user surface."""
    from jiuwenswarm.channels.web.enterprise_web_server import enterprise_backend

    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    monkeypatch.setenv("USER_BACKEND_DB_TYPE", "sqlite")
    monkeypatch.setenv("USER_BACKEND_SQLITE_PATH", str(tmp_path / "mgr.db"))
    monkeypatch.setenv("USER_BACKEND_IDENTITY_URL", "http://identity.local")
    monkeypatch.setenv("USER_BACKEND_MANAGER_URL", "http://manager.local")
    monkeypatch.setenv("USER_BACKEND_DEFAULT_GATEWAY_HTTP", "http://gateway.local:19000")
    monkeypatch.setenv("USER_BACKEND_DEFAULT_GATEWAY_WS", "ws://gateway.local:19001")

    assert enterprise_backend._allowed_identity_path("/trust/v1/token") is False
    assert enterprise_backend._allowed_identity_path("/v1/auth/desktop-key") is False

    app = enterprise_backend.create_app()
    paths = [getattr(route, "path", "") for route in app.routes]
    catch_all_idx = paths.index("/{path:path}")
    assert paths.index("/desktop/v1/auth/redeem") < catch_all_idx
    assert paths.index("/desktop/v1/plugins/{plugin_id}/rpc") < catch_all_idx

    with TestClient(app) as client:
        # Desktop redeem reaches desktop_api (400 on bad JSON) rather than 404 from catch-all
        assert client.post("/desktop/v1/auth/redeem", json={}).status_code == 400
