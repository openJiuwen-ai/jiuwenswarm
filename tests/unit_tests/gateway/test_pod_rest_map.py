# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""runtime 客户端按专用网址发请求。没有网址的方法直接报还没有 HTTP 处理。"""

from __future__ import annotations

import sys
import types
from pathlib import Path

import pytest

_KV_CACHE_MOD = "openjiuwen.core.kv_cache"
if _KV_CACHE_MOD not in sys.modules:
    try:
        __import__(_KV_CACHE_MOD)
    except ModuleNotFoundError:
        _stub = types.ModuleType(_KV_CACHE_MOD)
        _stub.KVCacheAffinityConfig = type("KVCacheAffinityConfig", (), {})
        sys.modules[_KV_CACHE_MOD] = _stub

from e2a.models import E2AEnvelope
from jiuwenswarm.extensions.runtime_management_extension.pod_rest_map import (
    HttpMethodNotHandled,
    REST_ROUTES,
    RestAssemblyError,
    assemble_rest_request,
)

def _envelope(method: str, **kwargs) -> E2AEnvelope:
    return E2AEnvelope(
        request_id="req-1",
        channel="web",
        method=method,
        session_id="sess-1",
        params={"session_id": "sess-1", "title": "你好"},
        **kwargs,
    )


def test_chat_uses_the_dedicated_urls() -> None:
    sent = assemble_rest_request(
        _envelope("chat.send", is_stream=True),
        base_url="http://10.0.0.8:8766",
    )
    resumed = assemble_rest_request(
        _envelope("chat.resume"),
        base_url="http://10.0.0.8:8766",
    )
    assert sent.verb == "POST"
    assert sent.url == "http://10.0.0.8:8766/api/v1/chat/completions"
    assert sent.used_rpc_fallback is False
    assert sent.headers["Accept"] == "text/event-stream"
    assert resumed.url == "http://10.0.0.8:8766/api/v1/chat/resume"
    assert resumed.used_rpc_fallback is False


def test_session_and_agent_methods_use_dedicated_urls() -> None:
    created = assemble_rest_request(
        _envelope("session.create"),
        base_url="http://10.0.0.8:8766",
    )
    listed = assemble_rest_request(
        _envelope("agents.list"),
        base_url="http://10.0.0.8:8766/api/v1",
    )
    history = assemble_rest_request(
        _envelope("history.get", is_stream=True),
        base_url="http://10.0.0.8:8766",
    )
    removed = assemble_rest_request(
        _envelope("session.delete"),
        base_url="http://10.0.0.8:8766",
    )
    assert created.verb == "POST"
    assert created.url == "http://10.0.0.8:8766/api/v1/sessions"
    assert created.used_rpc_fallback is False
    assert "session_id" not in (created.json_body or {})
    assert created.json_body == {"title": "你好"}
    assert listed.verb == "GET"
    assert listed.url == "http://10.0.0.8:8766/api/v1/agents"
    assert listed.used_rpc_fallback is False
    assert history.url == "http://10.0.0.8:8766/api/v1/sessions/sess-1/history/stream"
    assert history.headers["Accept"] == "text/event-stream"
    assert removed.verb == "DELETE"
    assert removed.url == "http://10.0.0.8:8766/api/v1/sessions/sess-1"


def test_session_upload_reader_has_dedicated_route_and_identity_headers() -> None:
    envelope = _envelope("file.read_upload_chunk", user_id="u", channel_context={
        "routing": {"group_id": "g", "bot_id": "b"},
    })
    envelope.params = {"path": "/tenant/agent/sessions/sess-1/uploads/photo.png", "offset": 2, "limit": 512}
    request = assemble_rest_request(envelope, base_url="http://10.0.0.8:8766")
    assert request.verb == "GET"
    assert request.url == "http://10.0.0.8:8766/api/v1/sessions/sess-1/files/upload-content"
    assert request.headers["X-User-Id"] == "u"
    assert request.headers["X-Group-Id"] == "g" and request.headers["X-Bot-Id"] == "b"
    assert request.query["path"] == envelope.params["path"]


def test_identity_headers_carry_cron_meta_like_websocket_channel_context() -> None:
    """HTTP must ferry channel_context.cron so Agent rebuilds metadata['cron']."""
    envelope = _envelope(
        "chat.send",
        user_id="u",
        channel_context={
            "routing": {"group_id": "g", "bot_id": "b"},
            "targets": "web",
            "cron": {"job_id": "job-1", "run_id": "job-1:99", "timezone": "Asia/Shanghai"},
        },
    )
    headers = assemble_rest_request(envelope, base_url="http://10.0.0.8:8766").headers
    assert headers["X-Cron-Targets"] == "web"
    assert headers["X-Cron-Meta"] == (
        '{"job_id":"job-1","run_id":"job-1:99","timezone":"Asia/Shanghai"}'
    )


def test_identity_headers_carry_template_references(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    envelope = _envelope(
        "chat.send",
        user_id="u",
        channel_context={
            "routing": {"group_id": "g", "bot_id": "b"},
            "agent_identity": {
                "runtime_template_id": "rt-1",
                "agent_template_id": "tpl-1",
            },
        },
    )
    headers = assemble_rest_request(envelope, base_url="http://10.0.0.8:8766").headers
    assert headers["X-Runtime-Template-Id"] == "rt-1"
    assert headers["X-Agent-Template-Id"] == "tpl-1"
    assert "X-Agent-Identity-Id" not in headers
    assert "X-Agent-Name" not in headers


def test_identity_headers_absent_without_template_references(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    envelope = _envelope("chat.send", user_id="u", channel_context={
        "routing": {"group_id": "g", "bot_id": "b"},
    })
    headers = assemble_rest_request(envelope, base_url="http://10.0.0.8:8766").headers
    for name in (
        "X-Agent-Name",
        "X-Agent-Identity-Id",
        "X-Runtime-Template-Id",
        "X-Agent-Template-Id",
    ):
        assert name not in headers


def test_identity_headers_personal_skips_template_references(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Personal edition drops template references even when the envelope carries them."""
    monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)
    envelope = _envelope(
        "chat.send",
        user_id="u",
        channel_context={
            "routing": {"group_id": "g", "bot_id": "b"},
            "agent_identity": {
                "runtime_template_id": "rt-1",
                "agent_template_id": "tpl-1",
            },
        },
    )
    headers = assemble_rest_request(envelope, base_url="http://10.0.0.8:8766").headers
    for name in (
        "X-Agent-Name",
        "X-Agent-Identity-Id",
        "X-Runtime-Template-Id",
        "X-Agent-Template-Id",
    ):
        assert name not in headers


def test_forwarded_methods_with_handlers_get_dedicated_urls() -> None:
    expected = {
        "mcp.list": "/api/v1/mcp/actions/list",
        "mcp.show": "/api/v1/mcp/actions/show",
        "mcp.install": "/api/v1/mcp/actions/install",
        "mcp.uninstall": "/api/v1/mcp/actions/uninstall",
        "mcp.connect": "/api/v1/mcp/actions/connect",
        "mcp.wait_auth": "/api/v1/mcp/actions/wait-auth",
        "mcp.cancel_connect": "/api/v1/mcp/actions/cancel-connect",
        "mcp.disconnect": "/api/v1/mcp/actions/disconnect",
        "mcp.register_custom": "/api/v1/mcp/actions/register-custom",
        "mcp.delete_custom": "/api/v1/mcp/actions/delete-custom",
        "mcp.save_credentials": "/api/v1/mcp/actions/save-credentials",
        "mcp.sources.providers": "/api/v1/mcp/actions/sources-providers",
        "swarmflow.pause": "/api/v1/sessions/sess-1/swarmflow/actions/pause",
        "swarmflow.resume": "/api/v1/sessions/sess-1/swarmflow/actions/resume",
        "swarmflow.stop": "/api/v1/sessions/sess-1/swarmflow/actions/stop",
        "chat.swarmflow_reply": "/api/v1/chat/sess-1/actions/swarmflow-reply",
        "proactive.feedback": "/api/v1/proactive/actions/feedback",
    }
    for method, suffix in expected.items():
        sent = assemble_rest_request(
            _envelope(method),
            base_url="http://10.0.0.8:8766",
        )
        assert sent.verb == "POST"
        assert sent.url == "http://10.0.0.8:8766" + suffix
        assert sent.used_rpc_fallback is False


def test_swarmflow_reply_route_and_http_chat_handler_are_wired() -> None:
    """chat.swarmflow_reply 走聊天适配（同 user_answer）：路由行与处理门禁两端放行。

    企业版人工轮回复经 Gateway 南向 POST /chat/{session_id}/actions/swarmflow-reply
    到达 Pod；缺路由行或缺 http_chat 登记都会让回复停在网关（空壳应答 +
    HttpMethodNotHandled），工作流节点的人工轮 future 等不到投递。
    """
    from jiuwenswarm.common.schema.message import ReqMethod
    from jiuwenswarm.server.http_chat import is_http_chat_method
    from jiuwenswarm.extensions.runtime_management_extension.pod_rest_map import (
        method_has_http_handler,
    )

    assert is_http_chat_method(ReqMethod.CHAT_SWARMFLOW_REPLY) is True
    assert method_has_http_handler("chat.swarmflow_reply") is True
    sent = assemble_rest_request(
        _envelope("chat.swarmflow_reply"),
        base_url="http://10.0.0.8:8766",
    )
    assert sent.verb == "POST"
    assert sent.url == "http://10.0.0.8:8766/api/v1/chat/sess-1/actions/swarmflow-reply"


def test_personal_agent_templates_list_has_no_dedicated_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)
    with pytest.raises(HttpMethodNotHandled, match="还没有 HTTP 处理"):
        assemble_rest_request(
            _envelope("agent_templates.list"),
            base_url="http://10.0.0.8:8766",
        )


def test_personal_agent_templates_create_and_delete_have_no_dedicated_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)
    with pytest.raises(HttpMethodNotHandled, match="还没有 HTTP 处理"):
        assemble_rest_request(
            _envelope("agent_templates.create"),
            base_url="http://10.0.0.8:8766",
        )
    with pytest.raises(HttpMethodNotHandled, match="还没有 HTTP 处理"):
        assemble_rest_request(
            _envelope("agent_templates.delete"),
            base_url="http://10.0.0.8:8766",
        )


def test_agent_templates_list_uses_the_dedicated_url(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    sent = assemble_rest_request(
        _envelope("agent_templates.list"),
        base_url="http://10.0.0.8:8766",
    )
    assert sent.verb == "GET"
    assert sent.url == "http://10.0.0.8:8766/api/v1/agent-templates"
    assert sent.used_rpc_fallback is False
    assert sent.query is not None
    assert sent.query["session_id"] == "sess-1"


def test_agent_templates_create_and_delete_use_action_urls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    created = assemble_rest_request(
        _envelope("agent_templates.create"),
        base_url="http://10.0.0.8:8766",
    )
    deleted = assemble_rest_request(
        E2AEnvelope(
            request_id="req-1",
            channel="web",
            method="agent_templates.delete",
            session_id="sess-1",
            params={"id": "expert-1"},
        ),
        base_url="http://10.0.0.8:8766",
    )
    assert created.verb == "POST"
    assert created.url == "http://10.0.0.8:8766/api/v1/agent-templates/actions/create"
    assert created.used_rpc_fallback is False
    assert deleted.verb == "POST"
    assert deleted.url == "http://10.0.0.8:8766/api/v1/agent-templates/expert-1/actions/delete"
    assert deleted.used_rpc_fallback is False


def test_personal_agent_groups_list_has_no_dedicated_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)
    with pytest.raises(HttpMethodNotHandled, match="还没有 HTTP 处理"):
        assemble_rest_request(
            _envelope("agent_groups.list"),
            base_url="http://10.0.0.8:8766",
        )


def test_agent_groups_list_uses_the_dedicated_url(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    sent = assemble_rest_request(
        _envelope("agent_groups.list"),
        base_url="http://10.0.0.8:8766",
    )
    assert sent.verb == "GET"
    assert sent.url == "http://10.0.0.8:8766/api/v1/agent-groups"
    assert sent.used_rpc_fallback is False
    assert sent.query is not None
    assert sent.query["session_id"] == "sess-1"


def test_skills_list_uses_the_dedicated_url() -> None:
    sent = assemble_rest_request(
        _envelope("skills.list"),
        base_url="http://10.0.0.8:8766",
    )
    assert sent.verb == "GET"
    assert sent.url == "http://10.0.0.8:8766/api/v1/skills"
    assert sent.used_rpc_fallback is False
    assert sent.query is not None
    assert sent.query["session_id"] == "sess-1"


def test_skills_list_query_serialises_flags_as_lowercase_literals() -> None:
    """The Gateway hands bool params over as query text; ``str(False)`` is not a literal."""
    for flag, expected in ((False, "false"), (True, "true")):
        sent = assemble_rest_request(
            E2AEnvelope(
                request_id="req-1",
                channel="web",
                method="skills.list",
                session_id="sess-1",
                params={"session_id": "sess-1", "with_installed": flag},
            ),
            base_url="http://10.0.0.8:8766",
        )
        assert sent.query is not None
        assert sent.query["with_installed"] == expected
        assert sent.query["session_id"] == "sess-1"


def test_skills_list_page_uses_the_query_url() -> None:
    sent = assemble_rest_request(
        E2AEnvelope(
            request_id="req-1",
            channel="web",
            method="skills.list_page",
            session_id="sess-1",
            params={"session_id": "sess-1", "page": "2", "query": "weather"},
        ),
        base_url="http://10.0.0.8:8766",
    )
    assert sent.verb == "GET"
    assert sent.url == "http://10.0.0.8:8766/api/v1/skills/query"
    assert sent.used_rpc_fallback is False
    assert sent.query is not None
    assert sent.query["page"] == "2"
    assert sent.query["query"] == "weather"


def test_methods_without_handlers_are_not_sent_anywhere() -> None:
    for method in (
        "plugins.list",
        "channel.feishu.get_conf",
        "updater.check",
        "heartbeat.get_conf",
    ):
        with pytest.raises(HttpMethodNotHandled, match="还没有 HTTP 处理"):
            assemble_rest_request(
                _envelope(method),
                base_url="http://10.0.0.8:8766",
            )


def test_project_cron_binding_and_lifecycle_use_dedicated_urls() -> None:
    binding = assemble_rest_request(
        E2AEnvelope(
            request_id="req-1",
            channel="web",
            method="project.cron.resolve_binding",
            params={"project_id": "proj_1", "project_dir": "/work/zxy"},
        ),
        base_url="http://10.0.0.8:8766",
    )
    lifecycle = assemble_rest_request(
        E2AEnvelope(
            request_id="req-1",
            channel="web",
            method="project.lifecycle",
            params={"project_id": "proj_1"},
        ),
        base_url="http://10.0.0.8:8766",
    )
    assert binding.verb == "POST"
    assert binding.url == "http://10.0.0.8:8766/api/v1/projects/actions/resolve-cron-binding"
    assert binding.used_rpc_fallback is False
    assert lifecycle.verb == "POST"
    assert lifecycle.url == "http://10.0.0.8:8766/api/v1/projects/proj_1/lifecycle"
    dispatch = Path(__file__).resolve().parents[3] / "jiuwenswarm" / "server" / "dispatch.py"
    text = dispatch.read_text(encoding="utf-8")
    assert "ReqMethod.PROJECT_CRON_RESOLVE_BINDING: handle_gateway_adapter" in text
    assert "ReqMethod.PROJECT_LIFECYCLE: handle_gateway_adapter" in text


def test_project_lifecycle_events_feed_uses_fixed_path_without_project_id() -> None:
    """Gateway ensure_lifecycle_watch 轮询只带 events=True，不能走 {project_id} 路径。"""
    from jiuwenswarm.extensions.runtime_management_extension.pod_rest_map import (
        RestAssemblyError,
        declared_http_routes,
    )

    feed = assemble_rest_request(
        E2AEnvelope(
            request_id="req-1",
            channel="web",
            method="project.lifecycle",
            params={"events": True},
        ),
        base_url="http://10.0.0.8:8766",
    )
    inventory = assemble_rest_request(
        E2AEnvelope(
            request_id="req-1",
            channel="web",
            method="project.lifecycle",
            params={"inventory": True},
        ),
        base_url="http://10.0.0.8:8766",
    )
    assert feed.url == "http://10.0.0.8:8766/api/v1/projects/actions/lifecycle"
    assert feed.json_body == {"events": True}
    assert inventory.url == "http://10.0.0.8:8766/api/v1/projects/actions/lifecycle"
    assert inventory.json_body == {"inventory": True}

    with pytest.raises(RestAssemblyError, match="project_id"):
        assemble_rest_request(
            E2AEnvelope(
                request_id="req-1",
                channel="web",
                method="project.lifecycle",
                params={},
            ),
            base_url="http://10.0.0.8:8766",
        )

    routes = declared_http_routes()
    feed_idx = routes.index(("project.lifecycle", "POST", "/projects/actions/lifecycle"))
    project_idx = routes.index(
        ("project.lifecycle", "POST", "/projects/{project_id}/lifecycle")
    )
    assert feed_idx < project_idx


def test_session_pin_uses_the_dedicated_url() -> None:
    sent = assemble_rest_request(
        E2AEnvelope(
            request_id="req-1",
            channel="web",
            method="session.pin",
            session_id="sess-1",
            params={"session_id": "sess-1", "pinned": True},
        ),
        base_url="http://10.0.0.8:8766",
    )
    assert sent.verb == "POST"
    assert sent.url == "http://10.0.0.8:8766/api/v1/sessions/sess-1/actions/pin"
    assert sent.used_rpc_fallback is False
    assert sent.json_body == {"pinned": True}
    dispatch = Path(__file__).resolve().parents[3] / "jiuwenswarm" / "server" / "dispatch.py"
    text = dispatch.read_text(encoding="utf-8")
    assert "ReqMethod.SESSION_PIN: handle_gateway_adapter" in text


def test_team_list_catalog_ignores_envelope_affinity_session() -> None:
    """TeamPanel 目录态：params 无 session_id → GET /teams，不把信封亲和号写进 URL/query。"""
    from jiuwenswarm.extensions.runtime_management_extension.pod_rest_map import (
        declared_http_routes,
    )

    for affinity in ("shared_user_user1", "webhttp_abcdef123456"):
        sent = assemble_rest_request(
            E2AEnvelope(
                request_id="req-1",
                channel="web",
                method="team.list",
                session_id=affinity,
                params={"user_id": "user1", "group_id": "g", "bot_id": "b"},
            ),
            base_url="http://10.0.0.8:8766",
        )
        assert sent.verb == "GET"
        assert sent.url == "http://10.0.0.8:8766/api/v1/teams"
        assert sent.query is not None
        assert "session_id" not in sent.query
        assert sent.headers.get("X-Session-Id") == affinity

    routes = declared_http_routes()
    assert ("team.list", "GET", "/teams") in routes
    assert ("team.list", "GET", "/sessions/{session_id}/teams") in routes


def test_team_list_session_selector_uses_params_session_id() -> None:
    sent = assemble_rest_request(
        E2AEnvelope(
            request_id="req-1",
            channel="web",
            method="team.list",
            session_id="shared_user_user1",
            params={"session_id": "web_1a1c4644802_a019e33b798d"},
        ),
        base_url="http://10.0.0.8:8766",
    )
    assert sent.verb == "GET"
    assert sent.url == (
        "http://10.0.0.8:8766/api/v1/sessions/web_1a1c4644802_a019e33b798d/teams"
    )


def test_workspace_quota_policy_refresh_uses_the_dedicated_url() -> None:
    sent = assemble_rest_request(
        E2AEnvelope(
            request_id="req-1",
            channel="gateway",
            method="workspace.quota_policy.refresh",
            params={},
        ),
        base_url="http://10.0.0.8:8766",
    )
    assert sent.verb == "POST"
    assert sent.url == "http://10.0.0.8:8766/api/v1/workspace/quota-policies/refresh"
    assert REST_ROUTES["workspace.quota_policy.refresh"] == (
        "POST",
        "/workspace/quota-policies/refresh",
    )


def test_session_asset_routes_are_declared_rows() -> None:
    assert REST_ROUTES["session.assets.list"] == ("GET", "/sessions/{session_id}/assets")
    assert REST_ROUTES["session.assets.register"] == ("POST", "/sessions/{session_id}/assets")
    assert REST_ROUTES["session.assets.rename"] == (
        "PATCH",
        "/sessions/{session_id}/assets/{asset_id}",
    )

    listed = assemble_rest_request(
        E2AEnvelope(
            request_id="req-1",
            channel="web",
            method="session.assets.list",
            session_id="sess-1",
            params={"session_id": "sess-1"},
        ),
        base_url="http://10.0.0.8:8766",
    )
    registered = assemble_rest_request(
        E2AEnvelope(
            request_id="req-1",
            channel="web",
            method="session.assets.register",
            session_id="sess-1",
            params={"session_id": "sess-1", "items": [{"path": "/tmp/a.pdf"}]},
        ),
        base_url="http://10.0.0.8:8766",
    )
    renamed = assemble_rest_request(
        E2AEnvelope(
            request_id="req-1",
            channel="web",
            method="session.assets.rename",
            session_id="sess-1",
            params={"session_id": "sess-1", "asset_id": "asset_ab", "name": "brief"},
        ),
        base_url="http://10.0.0.8:8766",
    )
    assert listed.verb == "GET"
    assert listed.url == "http://10.0.0.8:8766/api/v1/sessions/sess-1/assets"
    assert listed.json_body is None
    assert registered.verb == "POST"
    assert registered.url == listed.url
    assert registered.json_body == {"items": [{"path": "/tmp/a.pdf"}]}
    assert renamed.verb == "PATCH"
    assert renamed.url == "http://10.0.0.8:8766/api/v1/sessions/sess-1/assets/asset_ab"
    assert renamed.json_body == {"name": "brief"}
    dispatch = Path(__file__).resolve().parents[3] / "jiuwenswarm" / "server" / "dispatch.py"
    text = dispatch.read_text(encoding="utf-8")
    for member in (
        "SESSION_ASSETS_LIST",
        "SESSION_ASSETS_REGISTER",
        "SESSION_ASSETS_RENAME",
    ):
        assert f"ReqMethod.{member}: handle_session_assets_request" in text


def test_session_delete_is_registered_for_rpc() -> None:
    dispatch = Path(__file__).resolve().parents[3] / "jiuwenswarm" / "server" / "dispatch.py"
    text = dispatch.read_text(encoding="utf-8")
    assert "ReqMethod.SESSION_DELETE: handle_session_delete" in text


def test_asset_export_aliases_have_dedicated_routes() -> None:
    """发布说明的 export_local 别名必须有独立 REST 行，且路由保留别名方法名。

    只登记 dispatch.HANDLERS 而不登记 REST_ROUTES 时，WEB_TRANSPORT=http 的 REST
    客户端按别名调用会在路由装配层直接失败（HttpMethodNotHandled），HTTP handler
    永远到不了；也不得折回 ``assets.export`` 的路径，否则别名在路由层被改名。
    """
    from jiuwenswarm.extensions.runtime_management_extension.pod_rest_map import (
        declared_http_routes,
        method_has_http_handler,
    )

    expected = {
        "agent_templates.export_local": ("POST", "/agent-templates/export-local"),
        "agent_groups.export_local": ("POST", "/agent-groups/export-local"),
    }
    declared = {method: (verb, path) for method, verb, path in declared_http_routes()}
    for method, (verb, path) in expected.items():
        assert REST_ROUTES[method] == (verb, path)
        # 有 HTTP 处理函数才会出现在 declared_http_routes()，即路由真的注册得出来。
        assert method_has_http_handler(method) is True
        assert declared[method] == (verb, path)

        request = assemble_rest_request(
            E2AEnvelope(
                request_id="req-1",
                channel="web",
                method=method,
                session_id="sess-1",
                params={"local_id": "my-expert"},
            ),
            base_url="http://10.0.0.8:8766",
        )
        assert request.verb == verb
        assert request.url == f"http://10.0.0.8:8766/api/v1{path}"
        assert request.json_body == {"local_id": "my-expert"}

    # 别名不能借用 assets.export 的网址：同一路径只能留一条方法名。
    assert REST_ROUTES["assets.export"] == ("POST", "/assets/export")
    assert {path for method, (_, path) in expected.items()} != {REST_ROUTES["assets.export"][1]}

    dispatch = Path(__file__).resolve().parents[3] / "jiuwenswarm" / "server" / "dispatch.py"
    text = dispatch.read_text(encoding="utf-8")
    for member in ("AGENT_TEMPLATES_EXPORT_LOCAL", "AGENT_GROUPS_EXPORT_LOCAL"):
        assert f"ReqMethod.{member}: handle_" in text


def test_cron_sessions_delete_uses_dedicated_url() -> None:
    envelope = _envelope("cron.sessions.delete")
    envelope.params = {"cron_id": "job-1"}
    request = assemble_rest_request(envelope, base_url="http://10.0.0.8:8766")
    assert request.verb == "DELETE"
    assert request.url == "http://10.0.0.8:8766/api/v1/cron/job-1/sessions"
    assert request.json_body == {}
    dispatch = Path(__file__).resolve().parents[3] / "jiuwenswarm" / "server" / "dispatch.py"
    text = dispatch.read_text(encoding="utf-8")
    assert "ReqMethod.CRON_SESSIONS_DELETE: handle_cron_sessions_delete" in text


@pytest.mark.parametrize(
    "params",
    [
        {},
        {"name": None, "origin": "sds-fixture:sds-contract-skill"},
        {"name": "", "origin": "sds-fixture:sds-contract-skill"},
    ],
)
def test_skills_uninstall_missing_name_raises_rest_assembly_error(
    params: dict, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """北向 body.name 缺失/null 时，南向 DELETE /skills/{name} 不得静默拼出坏 URL。"""
    # 避开本测环境 ReqMethod/dispatch 漂移导致的 handler 探测失败。
    monkeypatch.setattr(
        "jiuwenswarm.extensions.runtime_management_extension.pod_rest_map.method_has_http_handler",
        lambda _method: True,
    )
    with pytest.raises(RestAssemblyError, match=r"\['name'\].*/skills/\{name\}"):
        assemble_rest_request(
            E2AEnvelope(
                request_id="req-1",
                channel="web",
                method="skills.uninstall",
                params=params,
            ),
            base_url="http://10.0.0.8:8766",
        )


@pytest.mark.parametrize(
    "name",
    [
        "../sds-contract-skill",
        "a/b",
        r"a\b",
        "..",
        ".",
    ],
)
def test_skills_uninstall_path_separator_name_raises_rest_assembly_error(
    name: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """含路径分隔符/相对段的 name 不得编进 DELETE /skills/{name}（#168）。"""
    monkeypatch.setattr(
        "jiuwenswarm.extensions.runtime_management_extension.pod_rest_map.method_has_http_handler",
        lambda _method: True,
    )
    with pytest.raises(RestAssemblyError, match=r"非法路径片段"):
        assemble_rest_request(
            E2AEnvelope(
                request_id="req-1",
                channel="web",
                method="skills.uninstall",
                params={"name": name, "origin": "sds-fixture:sds-contract-skill"},
            ),
            base_url="http://10.0.0.8:8766",
        )


@pytest.mark.parametrize(
    "name",
    [
        [],
        ["sds-contract-skill"],
        {},
        True,
    ],
)
def test_skills_uninstall_non_string_name_raises_rest_assembly_error(
    name, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """name=[] 等非标量不得编成 DELETE /skills/%5B%5D（#169）。"""
    monkeypatch.setattr(
        "jiuwenswarm.extensions.runtime_management_extension.pod_rest_map.method_has_http_handler",
        lambda _method: True,
    )
    with pytest.raises(RestAssemblyError, match=r"类型非法"):
        assemble_rest_request(
            E2AEnvelope(
                request_id="req-1",
                channel="web",
                method="skills.uninstall",
                params={"name": name, "origin": "sds-fixture:sds-contract-skill"},
            ),
            base_url="http://10.0.0.8:8766",
        )


@pytest.mark.asyncio
async def test_skills_uninstall_missing_name_returns_bad_request(monkeypatch) -> None:
    """组装失败应落成 BAD_REQUEST，而不是冒泡成 Web HTTP 500。"""
    from jiuwenswarm.extensions.runtime_management_extension import pod_http_client as mod

    client = object.__new__(mod.HttpSseAgentServerClient)
    monkeypatch.setattr(client, "_resolve_api_root", lambda _base=None: "http://agent/api/v1")

    async def _boom(envelope, api_root):
        raise RestAssemblyError("REST 路径缺占位符 ['name']: /skills/{name}")

    monkeypatch.setattr(mod, "_assemble_with_expert_packages", _boom)
    envelope = E2AEnvelope(
        request_id="req-uninstall",
        channel="web",
        method="skills.uninstall",
        params={},
    )
    response = await client.send_request(envelope, base_url="http://agent")
    assert response.ok is False
    assert response.payload["code"] == "BAD_REQUEST"
    assert "name" in str(response.payload.get("error") or "")
