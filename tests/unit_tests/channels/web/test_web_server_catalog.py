# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Regression tests for the enterprise user-plane read boundary."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import URL, insert, text, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import create_async_engine
from starlette.websockets import WebSocketDisconnect

from jiuwenswarm.channels.web.enterprise_web_server.enterprise_backend import Settings, _target, create_app
from jiuwenswarm.channels.web.enterprise_web_server.enterprise_catalog import Catalog, User, _matches_agent_rule


@pytest.fixture
def gateway_proxy_app(monkeypatch, tmp_path):
    from openjiuwen_runtime.foundation.security import link_profile

    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    # Requests name their instance with the ``cluster_id`` cookie; without it no instance is found.
    monkeypatch.setattr(Catalog, "instance", AsyncMock(
        side_effect=lambda db, jid: SimpleNamespace(
            gateway_http="http://gateway.example:19000", gateway_ws="ws://gateway.example:19000",
        ) if jid else None,
    ))

    def identity(request):
        pytest.fail(f"unexpected identity request: {request.url.path}")

    async_client = httpx.AsyncClient
    identity_transport = httpx.MockTransport(identity)

    def make_client(**kwargs):
        kwargs.setdefault("transport", identity_transport)
        return async_client(**kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", make_client)
    gateway = Mock(return_value=httpx.Response(
        200, headers={"Content-Type": "text/event-stream"}, stream=httpx.ByteStream(b"data: ok\n\n"),
    ))
    link = SimpleNamespace(
        endpoint=Mock(return_value="https://gateway.example:19000"),
        headers=Mock(return_value={
            "X-Jiuwenswarm-Mtls-Binding-Id": "trusted",
            "X-Jiuwenswarm-Mtls-Binding-Epoch": "7",
        }),
        client_kwargs=Mock(return_value={"transport": httpx.MockTransport(gateway)}),
    )
    load = Mock(return_value=link)
    monkeypatch.setattr(link_profile, "load_service_identity", load)
    settings = Settings(
        database=URL.create("sqlite+aiosqlite", database=str(tmp_path / "gateway-proxy.db")),
        schema=None, identity="https://identity.example", manager="", default_http="", default_ws="",
    )
    return SimpleNamespace(
        create=lambda: create_app(settings), load=load, link=link, gateway=gateway, client=async_client,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [None, "link", "upstream"])
async def test_enforced_gateway_proxy_uses_bound_client(monkeypatch, gateway_proxy_app, failure):
    from openjiuwen_runtime.foundation.security.link_profile import LinkProfileError

    monkeypatch.setenv("JIUWENSWARM_LINK_MTLS_MODE", "enforce")
    setup = gateway_proxy_app
    # 上游 !11828 起 gateway_proxy 经 ``Catalog.instance`` 按 cluster cookie 寻址；
    # 旧入口走 ``Catalog.resolve``。这里同时桩掉两者，兼容合并前后两种生产路径。
    monkeypatch.setattr(Catalog, "instance", AsyncMock(return_value=SimpleNamespace(
        gateway_http="http://gateway.example:19000", gateway_ws="ws://gateway.example:19000",
    )), raising=False)
    if failure == "link":
        setup.link.endpoint.side_effect = LinkProfileError("unknown endpoint")
    if failure == "upstream":
        setup.gateway.side_effect = httpx.ConnectError("upstream unavailable")
    app = setup.create()
    setup.load.assert_called_once_with("web-server")
    async with (
        app.router.lifespan_context(app),
        setup.client(transport=httpx.ASGITransport(app=app), base_url="https://web.example") as client,
    ):
        response = await client.get(
            "/gateway-api/v1/events/stream?scope=alice", cookies={"cluster_id": "X"}, headers=[
            ("Authorization", "Bearer fixture"),
            ("X-Jiuwenswarm-Mtls-Binding-Id", "untrusted-1"),
            ("x-jiuwenswarm-mtls-binding-id", "untrusted-2"),
            ("X-Jiuwenswarm-Mtls-Binding-Epoch", "0"),
        ])

    setup.link.endpoint.assert_called_once_with("http://gateway.example:19000", role="gateway")
    setup.link.client_kwargs.assert_called_once_with(role="gateway")
    if failure == "link":
        assert response.status_code == 502
        assert response.json()["detail"] == "gateway link binding unavailable"
        setup.gateway.assert_not_called()
    elif failure == "upstream":
        assert response.status_code == 502
        assert response.json()["detail"] == "upstream unavailable"
    else:
        assert response.status_code == 200
        assert response.headers["content-type"] == "text/event-stream"
        assert response.text == "data: ok\n\n"
        request = setup.gateway.call_args.args[0]
        assert str(request.url) == "https://gateway.example:19000/api/v1/events/stream?scope=alice"
        assert request.headers["authorization"] == "Bearer fixture"
        assert request.headers.get_list("x-jiuwenswarm-mtls-binding-id") == ["trusted"]
        assert request.headers.get_list("x-jiuwenswarm-mtls-binding-epoch") == ["7"]


@pytest.mark.parametrize(
    ("mode", "path", "reason"),
    [
        ("enforce", "/ws", "Enterprise mTLS requires HTTP/SSE"),
        ("enforce", "/ws/git", "Enterprise mTLS requires HTTP/SSE"),
        ("off", "/ws", ""),
    ],
)
def test_gateway_websocket_policy(monkeypatch, gateway_proxy_app, mode, path, reason):
    monkeypatch.setenv("JIUWENSWARM_LINK_MTLS_MODE", mode)
    app = gateway_proxy_app.create()
    with TestClient(app) as client, pytest.raises(WebSocketDisconnect) as closed:
        with client.websocket_connect(path):
            pytest.fail("unauthenticated WebSocket was accepted")

    assert closed.value.code == 1008
    assert closed.value.reason == reason
    assert gateway_proxy_app.load.call_count == (1 if mode == "enforce" else 0)
    gateway_proxy_app.gateway.assert_not_called()


def test_app_web_exports_enterprise_backend(monkeypatch):
    from jiuwenswarm.channels.web.app_web import create_enterprise_app

    for name, value in {
        "JIUWENSWARM_EDITION": "enterprise",
        "WEB_SERVER_DB_USER": "fixture_reader",
        "WEB_SERVER_DB_PASSWORD": "fixture-value",
        "WEB_SERVER_DB_TYPE": "mariadb",
        "WEB_SERVER_DB_HOST": "manager-db.example",
        "WEB_SERVER_DB_PORT": "3306",
        "WEB_SERVER_DB_NAME": "manager",
        "WEB_SERVER_IDENTITY_URL": "http://identity.example",
    }.items():
        monkeypatch.setenv(name, value)

    app = create_enterprise_app()
    # FastAPI >=0.165 keeps include_router results as _IncludedRouter (no .path);
    # walk nested original_router.routes so both old and new layouts work.
    paths: set[str] = set()
    stack = list(app.routes)
    while stack:
        route = stack.pop()
        path = getattr(route, "path", None)
        if isinstance(path, str):
            paths.add(path)
        nested = getattr(route, "original_router", None)
        if nested is not None:
            stack.extend(nested.routes)
    assert {"/ready", "/api/v1/user-console/agent-contexts", "/{path:path}"} <= paths


@pytest.mark.parametrize("edition", [None, "", "personal"])
def test_direct_enterprise_backend_requires_enterprise_edition(monkeypatch, edition):
    if edition is None:
        monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)
    else:
        monkeypatch.setenv("JIUWENSWARM_EDITION", edition)

    with pytest.raises(RuntimeError, match="JIUWENSWARM_EDITION=enterprise"):
        create_app()


@pytest.mark.asyncio
@pytest.mark.parametrize("mtls_mode", ["off", "enforce"])
async def test_identity_proxy_keeps_browser_binding_cookies_separate(monkeypatch, mtls_mode):
    from openjiuwen_runtime.foundation.security import link_profile

    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    monkeypatch.setenv("JIUWENSWARM_LINK_MTLS_MODE", mtls_mode)
    gateway_link = Mock()
    gateway_link.client_kwargs.return_value = {}
    monkeypatch.setattr(link_profile, "load_service_identity", Mock(return_value=gateway_link))
    cookie_name = "__Host-identity_federation_browser"
    upstream_cookies = []

    def identity(request):
        cookie = request.headers.get("cookie")
        upstream_cookies.append(cookie)
        binding = cookie or f"{cookie_name}=binding-{len(upstream_cookies)}"
        return httpx.Response(
            303,
            headers={
                "Location": "https://keycloak.example/authorize",
                "Set-Cookie": f"{binding}; Secure; HttpOnly; Path=/",
            },
            stream=httpx.ByteStream(b""),
        )

    async_client = httpx.AsyncClient
    monkeypatch.setattr(
        httpx, "AsyncClient",
        lambda **kwargs: async_client(transport=httpx.MockTransport(identity), **kwargs),
    )
    app = create_app(Settings(
        database=URL.create("postgresql+asyncpg", username="reader", database="manager"),
        schema=None, identity="https://identity.example", manager="",
        default_http="", default_ws="",
    ))
    login = "/idp/v1/auth/federation/keycloak/login"
    client_options = {"transport": httpx.ASGITransport(app=app), "base_url": "https://web.example"}
    async with (
        app.router.lifespan_context(app),
        async_client(**client_options) as browser_a,
        async_client(**client_options) as browser_b,
    ):
        assert (await browser_a.get(login)).status_code == 303
        assert (await browser_b.get(login)).status_code == 303
        assert (await browser_a.get(login)).status_code == 303
        assert browser_a.cookies[cookie_name] == "binding-1"
        assert browser_b.cookies[cookie_name] == "binding-2"
        assert upstream_cookies == [None, None, f"{cookie_name}=binding-1"]
        gateway_link.endpoint.assert_not_called()
        gateway_link.headers.assert_not_called()


@pytest.mark.asyncio
async def test_identity_proxy_overwrites_login_surface_to_user(monkeypatch):
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    monkeypatch.setenv("JIUWENSWARM_LINK_MTLS_MODE", "off")
    seen_surfaces: list[list[str]] = []

    def identity(request):
        seen_surfaces.append(request.headers.get_list("x-jiuwen-web-surface"))
        return httpx.Response(200, stream=httpx.ByteStream(b'{"ok":true}'))

    async_client = httpx.AsyncClient
    monkeypatch.setattr(
        httpx, "AsyncClient",
        lambda **kwargs: async_client(transport=httpx.MockTransport(identity), **kwargs),
    )
    app = create_app(Settings(
        database=URL.create("postgresql+asyncpg", username="reader", database="manager"),
        schema=None, identity="https://identity.example", manager="",
        default_http="", default_ws="",
    ))
    async with (
        app.router.lifespan_context(app),
        async_client(transport=httpx.ASGITransport(app=app), base_url="https://web.example") as client,
    ):
        resp = await client.post(
            "/idp/v1/auth/token",
            data={"username": "alice", "password": "secret"},
            headers={"X-Jiuwen-Web-Surface": "manager"},
        )
        assert resp.status_code == 200
    assert seen_surfaces == [["user"]]


@pytest.mark.asyncio
async def test_agent_catalog_checks_live_admission_and_resource_scope():
    engine = create_async_engine("sqlite+aiosqlite://")
    catalog = Catalog(None)
    user = User("Alice", {"A": "Organization A", "B": "Organization B"})
    try:
        async with engine.begin() as db:
            await db.run_sync(catalog.instances.metadata.create_all)
            await db.execute(insert(catalog.instances), [{
                "cluster_id": "X", "cluster_name": "Cluster X",
                "gateway_http": "http://gateway:19000",
            }, {
                "cluster_id": "Y", "cluster_name": "Cluster Y",
                "gateway_http": "http://gateway-y:19000",
            }])
            await db.execute(insert(catalog.grants), [{
                "cluster_id": "X", "subject_type": "org", "subject_id": "A",
                "login_policy": "allow", "enabled": True,
            }, {
                "cluster_id": "Y", "subject_type": "user", "subject_id": "Bob",
                "login_policy": "allow", "enabled": True,
            }])
            await db.execute(insert(catalog.agents), [{
                "cluster_id": "X", "resource_id": "1", "ref_template_id": "cfg",
                "match_expr": "group_id in('A',)", "enabled": True,
            }, {
                "cluster_id": "Y", "resource_id": "1", "ref_template_id": "cfg",
                "match_expr": "group_id == 'B'", "enabled": True,
            }])
            await db.execute(insert(catalog.service_resources), [{
                "cluster_id": "X", "resource_id": "scope-x",
                "ref_template_id": "rt", "priority": 0, "enabled": True,
            }, {
                "cluster_id": "Y", "resource_id": "scope-y",
                "ref_template_id": "rt", "priority": 0, "enabled": True,
            }])

        async with engine.connect() as db:
            contexts, matched = await catalog.contexts(db, user)
            assert [row["bot_id"] for row in contexts] == ["1"]
            assert matched == 1
            assert await catalog.resolve(db, user, "X", "1", "A") is not None
            assert await catalog.resolve(db, user, "X", "1", "B") is None
            assert await catalog.resolve(db, user, "Y", "1", "A") is None
            assert await catalog.resolve(db, User("Alice", {}), "X", "1", "__none__") is None
            bob = User("Bob", {"B": "Organization B"})
            target = await catalog.resolve(db, bob, "Y", "1", "B")
            assert target is not None and target.gateway_http == "http://gateway-y:19000"

        async with engine.begin() as db:
            await db.execute(update(catalog.agents).values(enabled=False))

        async with engine.connect() as db:
            assert await catalog.contexts(db, user) == ([], 0)
            assert await catalog.resolve(db, user, "X", "1", "A") is None
    finally:
        await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize(("stored_flag", "expected_flag"), [(True, True), (False, False), (None, False)])
async def test_agent_catalog_reports_skill_publish_flag(stored_flag, expected_flag):
    engine = create_async_engine("sqlite+aiosqlite://")
    catalog = Catalog(None)
    user = User("Alice", {"A": "Organization A"})
    try:
        async with engine.begin() as db:
            await db.run_sync(catalog.instances.metadata.create_all)
            await db.execute(insert(catalog.instances), [{
                "cluster_id": "X", "cluster_name": "Cluster X",
            }])
            await db.execute(insert(catalog.grants), [{
                "cluster_id": "X", "subject_type": "org", "subject_id": "A",
                "login_policy": "allow", "enabled": True,
            }])
            await db.execute(insert(catalog.agents), [{
                "cluster_id": "X", "resource_id": "bot", "ref_template_id": "cfg",
                "match_expr": "group_id in('A',)", "enabled": True,
                "upload_local_skill": not expected_flag, "allow_skill_publish": stored_flag,
            }])

        async with engine.connect() as db:
            contexts, matched = await catalog.contexts(db, user)

        assert matched == 1
        assert contexts[0]["allow_local_skill_upload"] is (not expected_flag)
        assert contexts[0]["allow_skill_publish"] is expected_flag
        assert contexts[0]["allow_local_expert_upload"] is False
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_agent_catalog_requires_upgraded_agent_view():
    engine = create_async_engine("sqlite+aiosqlite://")
    catalog = Catalog(None)
    user = User("Alice", {"A": "Organization A"})
    try:
        async with engine.begin() as db:
            await db.execute(text(
                "CREATE TABLE user_access_instance (cluster_id VARCHAR, cluster_name VARCHAR, "
                "gateway_http VARCHAR, gateway_ws VARCHAR)"
            ))
            await db.execute(text(
                "CREATE TABLE user_access_instance_grant (cluster_id VARCHAR, subject_type VARCHAR, "
                "subject_id VARCHAR, login_policy VARCHAR, enabled BOOLEAN, expires_at DATETIME)"
            ))
            await db.execute(text(
                "CREATE TABLE user_access_instance_service_resource (cluster_id VARCHAR, "
                "resource_id VARCHAR, ref_template_id VARCHAR, priority INTEGER, match_expr JSON, "
                "enabled BOOLEAN, expires_at DATETIME)"
            ))
            # Deliberately omit allow_skill_publish: this is the pre-upgrade Manager view.
            await db.execute(text(
                "CREATE TABLE user_access_agent_resource (cluster_id VARCHAR, resource_id VARCHAR, "
                "resource_name VARCHAR, match_expr JSON, enabled BOOLEAN, expires_at DATETIME, "
                "ref_template_id VARCHAR, upload_local_skill BOOLEAN, allow_custom_connector BOOLEAN)"
            ))
            await db.execute(text(
                "INSERT INTO user_access_instance (cluster_id, cluster_name) VALUES ('X', 'Cluster X')"
            ))
            await db.execute(text(
                "INSERT INTO user_access_instance_grant "
                "(cluster_id, subject_type, subject_id, login_policy, enabled) "
                "VALUES ('X', 'org', 'A', 'allow', 1)"
            ))
            await db.execute(insert(catalog.agents).values(
                cluster_id="X", resource_id="bot", ref_template_id="cfg",
                match_expr="group_id in('A',)", enabled=True,
            ))

        async with engine.connect() as db:
            with pytest.raises(OperationalError, match="allow_skill_publish"):
                await catalog.contexts(db, user)
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_ready_probe_requires_upgraded_agent_view(tmp_path, monkeypatch):
    db_path = tmp_path / "ready-legacy.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    async with engine.begin() as db:
        await db.execute(text(
            "CREATE TABLE user_access_instance (cluster_id VARCHAR, cluster_name VARCHAR, "
            "gateway_http VARCHAR, gateway_ws VARCHAR)"
        ))
        await db.execute(text(
            "CREATE TABLE user_access_instance_grant (cluster_id VARCHAR, subject_type VARCHAR, "
            "subject_id VARCHAR, login_policy VARCHAR, enabled BOOLEAN, expires_at DATETIME)"
        ))
        await db.execute(text(
            "CREATE TABLE user_access_instance_service_resource (cluster_id VARCHAR, "
            "resource_id VARCHAR, ref_template_id VARCHAR, priority INTEGER, match_expr JSON, "
            "enabled BOOLEAN, expires_at DATETIME)"
        ))
        # Simulate the pre-upgrade view, then apply the missing column below.
        await db.execute(text(
            "CREATE TABLE user_access_agent_resource (cluster_id VARCHAR, resource_id VARCHAR, "
            "resource_name VARCHAR, match_expr JSON, enabled BOOLEAN, expires_at DATETIME, "
            "ref_template_id VARCHAR, upload_local_skill BOOLEAN, allow_custom_connector BOOLEAN)"
        ))
    await engine.dispose()

    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    async_client = httpx.AsyncClient

    def identity(request):
        assert request.url.path == "/v1/auth/public_key"
        return httpx.Response(200, json={"public_key": "fixture"})

    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kwargs: async_client(
            transport=httpx.MockTransport(identity), **kwargs,
        ),
    )
    app = create_app(Settings(
        database=URL.create("sqlite+aiosqlite", database=str(db_path)),
        schema=None, identity="https://identity.example", manager="",
        default_http="", default_ws="",
    ))
    async with app.router.lifespan_context(app):
        async with async_client(
            transport=httpx.ASGITransport(app=app),
            base_url="https://web.example",
        ) as client:
            response = await client.get("/ready")
            assert response.status_code == 503

            async with engine.begin() as db:
                await db.execute(text("ALTER TABLE user_access_agent_resource ADD COLUMN allow_skill_publish BOOLEAN"))
                await db.execute(text("ALTER TABLE user_access_agent_resource ADD COLUMN upload_local_expert BOOLEAN"))
            response = await client.get("/ready")
    await engine.dispose()

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


@pytest.mark.asyncio
async def test_agent_catalog_names_context_from_resource():
    engine = create_async_engine("sqlite+aiosqlite://")
    catalog = Catalog(None)
    user = User("Alice", {"A": "Organization A"})
    config_id = "00000000-0000-0000-0000-000000000002"
    runtime_id = "00000000-0000-0000-0000-000000000001"
    try:
        async with engine.begin() as db:
            await db.run_sync(catalog.instances.metadata.create_all)
            await db.execute(insert(catalog.instances), [{
                "cluster_id": "X", "cluster_name": "Cluster X",
            }])
            await db.execute(insert(catalog.grants), [{
                "cluster_id": "X", "subject_type": "org", "subject_id": "A",
                "login_policy": "allow", "enabled": True,
            }])
            await db.execute(insert(catalog.agents), [{
                "cluster_id": "X", "resource_id": "bot",
                "resource_name": "Resource bot", "ref_template_id": config_id,
                "enabled": True,
            }])
            await db.execute(insert(catalog.service_resources), [{
                "cluster_id": "X", "resource_id": "scope-a",
                "ref_template_id": runtime_id, "priority": 0, "enabled": True,
            }, {
                "cluster_id": "X", "resource_id": "scope-b",
                "ref_template_id": "rt-b", "priority": 1, "enabled": True,
            }])

        async with engine.connect() as db:
            # First-fit resolves the highest-priority scope (rt-a), not rt-b.
            contexts, matched = await catalog.contexts(db, user)
            assert matched == 1
            assert contexts == [{
                "bot_id": "bot", "group_id": "A", "user_id": "Alice",
                "cluster_id": "X", "runtime_template_id": runtime_id,
                "agent_template_id": config_id, "agent_name": "Resource bot",
                "allow_local_skill_upload": False,
                "allow_skill_publish": False,
                "allow_custom_connector": False,
                "allow_local_expert_upload": False,
                "group_name": "Organization A", "cluster_name": "Cluster X",
            }]

        async with engine.begin() as db:
            await db.execute(update(catalog.agents).values(resource_name=None))

        async with engine.connect() as db:
            # Without a resource name the resource id is the display name.
            contexts, _ = await catalog.contexts(db, user)
            assert contexts[0]["agent_name"] == "bot"
    finally:
        await engine.dispose()


@pytest.mark.parametrize("rule", [None, "", [], "[]"])
def test_agent_rule_preserves_unrestricted_values(rule):
    assert _matches_agent_rule(rule, "Alice", "A")


@pytest.mark.parametrize("rule", ["False", "group_id = 'A'", {"group_id": "A"}])
def test_agent_rule_rejects_invalid_or_nonmatching_values(rule):
    assert not _matches_agent_rule(rule, "Alice", "A")


@pytest.mark.parametrize("path", ["api/v1/search", "ws"])
def test_proxy_preserves_query_parameters_and_escapes_raw_utf8(path):
    parameters = b"&blank=&multiple=a+b&multiple=%2F&array[]=1"
    encoded = b"q=%e4%b8%ad" + parameters
    raw = "q=中".encode("utf-8") + parameters
    assert _target("https://gateway.example", path, encoded).query == encoded
    assert _target("https://gateway.example", path, raw).query == b"q=%E4%B8%AD" + parameters


@pytest.mark.parametrize("username", ["root", "postgres", ""])
def test_web_server_rejects_builtin_or_missing_database_user(monkeypatch, username):
    monkeypatch.setenv("WEB_SERVER_DB_TYPE", "mariadb")
    monkeypatch.setenv("WEB_SERVER_DB_USER", username)
    monkeypatch.setenv("WEB_SERVER_DB_PASSWORD", "fixture-value")
    with pytest.raises(ValueError, match="dedicated user-plane database account"):
        Settings.from_env()
