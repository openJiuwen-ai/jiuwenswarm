# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""企业版 Web /mcp 只读命令：会话可见集合取数、详情工具状态、错误码与个人版回退。"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.server.handlers import mcp as owner_mcp
from jiuwenswarm.server.runtime.session import session_metadata
from jiuwenswarm.enterprise.config.effective import loader as ent_loader
from jiuwenswarm.common import mcp_config as mcp_config_mod


@pytest.fixture(autouse=True)
def _isolate_mcp_history_writes(tmp_path, monkeypatch):
    from jiuwenswarm.server.runtime.session import session_history as session_history_mod

    sessions_root = tmp_path / "sessions"
    sessions_root.mkdir()
    monkeypatch.setattr(session_history_mod, "get_agent_sessions_dir", lambda: sessions_root)
    monkeypatch.setattr(session_metadata, "get_agent_sessions_dir", lambda: sessions_root)
    monkeypatch.setattr(owner_mcp, "append_history_record", lambda **kwargs: None)


def _req(action="list", name=None, channel="web", session="sess-1", mcp=None, request_id="req-mcp"):
    params = {"action": action}
    if name is not None:
        params["name"] = name
    if mcp is not None:
        params["mcp"] = mcp
    return AgentRequest(
        request_id=request_id, channel_id=channel, session_id=session,
        req_method=ReqMethod.COMMAND_MCP, params=params,
    )


def _ctx(request):
    return SimpleNamespace(
        request=request, services=SimpleNamespace(),
        sink=SimpleNamespace(send_response=AsyncMock()),
    )


def _entity(name, transport="sse", url="https://example.com/mcp", enabled=True, description=None):
    entity = {
        "template_id": f"tpl-{name}", "enabled": enabled,
        "mcp_entry": {
            "name": name, "transport": transport, "url": url, "enabled": True,
            "headers": {"Authorization": "Bearer secret"},
        },
    }
    if description is not None:
        entity["description"] = description
    return entity


def _patch_enterprise(monkeypatch, equipment, entities, self_installed=None):
    monkeypatch.setattr(owner_mcp, "is_enterprise", lambda: True)
    monkeypatch.setattr(owner_mcp, "_mcp_description_language", lambda: "zh")
    monkeypatch.setattr(session_metadata, "get_session_equipment", lambda sid, **kw: equipment)
    monkeypatch.setattr(owner_mcp, "_list_visible_self_mcp_names", lambda: list(self_installed or []))
    monkeypatch.setattr(
        ent_loader, "load_effective_enterprise_config",
        AsyncMock(return_value=SimpleNamespace(mcp=entities)),
    )


async def _run(ctx):
    await owner_mcp.handle_command_mcp(ctx)
    return ctx.sink.send_response.await_args.args[0]


def _patch_personal(monkeypatch, *, servers=None, config=None, language="zh"):
    monkeypatch.setattr(owner_mcp, "is_enterprise", lambda: False)
    monkeypatch.setattr(owner_mcp, "_mcp_description_language", lambda: language)
    if servers is not None:
        monkeypatch.setattr(owner_mcp, "get_mcp_servers", lambda: servers)
    if config is not None:
        monkeypatch.setattr(owner_mcp, "get_mcp_server_config", lambda name: config(name))


def _capture_history(monkeypatch):
    persisted = []
    monkeypatch.setattr(owner_mcp, "append_history_record", lambda **kwargs: persisted.append(kwargs))
    return persisted


def _make_management(host_overrides=None):
    from jiuwenswarm.server.management import mcp as management_mcp

    sent = []

    async def _send(_ws, wire):
        sent.append(wire)

    values = {
        "_mask_sensitive_fields": lambda value: value,
        "services": SimpleNamespace(
            encode_response=lambda resp, response_id: resp,
            send=_send,
        ),
    }
    values.update(host_overrides or {})
    return management_mcp.McpManagement(SimpleNamespace(**values)), sent


async def _run_management(management, request):
    await management._handle_command_mcp(object(), request, asyncio.Lock())


@pytest.mark.asyncio
async def test_list_uses_session_equipment_and_template_entries(monkeypatch):
    _patch_enterprise(monkeypatch, {"mcp": ["jira", "gitlab"]}, [_entity("jira"), _entity("gitlab")])
    monkeypatch.setattr(owner_mcp, "get_mcp_servers", lambda: (_ for _ in ()).throw(AssertionError("must not use process-level union")))
    resp = await _run(_ctx(_req("list")))
    assert resp.ok is True
    assert resp.payload["type"] == "list"
    names = [i["name"] for i in resp.payload["items"]]
    assert names == ["jira", "gitlab"]
    assert resp.payload["items"][0]["headers"]["Authorization"] == "***"


@pytest.mark.asyncio
async def test_list_includes_session_disabled_template_mcps(monkeypatch):
    _patch_enterprise(monkeypatch, {"mcp": ["jira"]}, [_entity("jira"), _entity("gitlab")])
    resp = await _run(_ctx(_req("list")))
    assert [(i["name"], i["enabled"]) for i in resp.payload["items"]] == [
        ("jira", True),
        ("gitlab", False),
    ]


@pytest.mark.asyncio
async def test_list_and_show_include_template_description(monkeypatch):
    _patch_enterprise(
        monkeypatch,
        {"mcp": ["jira"]},
        [_entity("jira", description="项目协作连接器"), _entity("gitlab")],
    )
    monkeypatch.setattr(
        mcp_config_mod,
        "fetch_mcp_tools_with_status",
        AsyncMock(return_value=(True, [{"name": "t1"}])),
    )
    list_resp = await _run(_ctx(_req("list")))
    assert [i.get("description") for i in list_resp.payload["items"]] == [
        "项目协作连接器",
        None,
    ]
    show_resp = await _run(_ctx(_req("show", "jira")))
    assert show_resp.payload["item"]["description"] == "项目协作连接器"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("equipment", "request_mcp", "expected"),
    [
        ({"mcp": []}, ["gitlab"], [("jira", False), ("gitlab", True)]),
        ({"mcp": ["jira"]}, [], [("jira", False), ("gitlab", False)]),
    ],
)
async def test_list_request_mcp_overrides_equipment_snapshot(
    monkeypatch, equipment, request_mcp, expected
):
    _patch_enterprise(monkeypatch, equipment, [_entity("jira"), _entity("gitlab")])
    resp = await _run(_ctx(_req("list", mcp=request_mcp)))
    assert [(i["name"], i["enabled"]) for i in resp.payload["items"]] == expected


@pytest.mark.asyncio
async def test_list_falls_back_to_template_when_no_equipment_snapshot(monkeypatch):
    _patch_enterprise(monkeypatch, {}, [_entity("jira"), _entity("gitlab", enabled=False)])
    resp = await _run(_ctx(_req("list")))
    assert [i["name"] for i in resp.payload["items"]] == ["jira"]


@pytest.mark.asyncio
async def test_template_entry_overrides_state_lookup(monkeypatch):
    _patch_enterprise(monkeypatch, {"mcp": ["dup"]}, [_entity("dup", url="https://template.example/mcp")])
    monkeypatch.setattr(owner_mcp, "get_mcp_server_config", lambda n: (_ for _ in ()).throw(AssertionError("template must win")))
    resp = await _run(_ctx(_req("list")))
    assert resp.payload["items"][0]["url"] == "https://template.example/mcp"


@pytest.mark.asyncio
async def test_unresolved_name_is_skipped(monkeypatch):
    _patch_enterprise(monkeypatch, {"mcp": ["ghost"]}, [])
    monkeypatch.setattr(owner_mcp, "get_mcp_server_config", lambda n: None)
    resp = await _run(_ctx(_req("list")))
    assert resp.payload["items"] == []


@pytest.mark.asyncio
async def test_state_lookup_used_when_not_in_template(monkeypatch):
    _patch_enterprise(monkeypatch, {"mcp": ["selfinstalled"]}, [])
    monkeypatch.setattr(
        owner_mcp,
        "get_mcp_server_config",
        lambda n: {"name": n, "transport": "stdio", "enabled": True, "description": "本地自装服务"},
    )
    resp = await _run(_ctx(_req("list")))
    assert [(i["name"], i["description"]) for i in resp.payload["items"]] == [
        ("selfinstalled", "本地自装服务"),
    ]


@pytest.mark.asyncio
async def test_list_includes_disabled_installed_connector_show_only_enabled(monkeypatch):
    _patch_enterprise(
        monkeypatch,
        {"mcp": ["jira"]},
        [_entity("jira")],
        self_installed=["harmonyos-mcp"],
    )
    monkeypatch.setattr(owner_mcp, "get_mcp_server_config", lambda n: None)
    from jiuwenswarm.server.runtime.mcp import registry as mcp_registry

    monkeypatch.setattr(
        mcp_registry,
        "build_config_entry",
        lambda n: {
            "name": n,
            "transport": "stdio",
            "command": "npx",
            "args": ["-y", n],
            "enabled": True,
        }
        if n == "harmonyos-mcp" else None,
    )
    fetch = AsyncMock(return_value=(True, [{"name": "t1"}]))
    monkeypatch.setattr(mcp_config_mod, "fetch_mcp_tools_with_status", fetch)

    list_resp = await _run(_ctx(_req("list")))
    assert [(i["name"], i["enabled"], i["transport"]) for i in list_resp.payload["items"]] == [
        ("jira", True, "sse"),
        ("harmonyos-mcp", False, "stdio"),
    ]

    show_all_resp = await _run(_ctx(_req("show")))
    assert [(i["name"], i["enabled"]) for i in show_all_resp.payload["items"]] == [
        ("jira", True),
    ]

    show_resp = await _run(_ctx(_req("show", "harmonyos-mcp")))
    assert show_resp.ok is False
    assert show_resp.payload["code"] == "MCP_NOT_FOUND"
    fetch.assert_not_awaited()


def test_visible_self_mcp_names_merges_packages_and_state(monkeypatch):
    from types import SimpleNamespace

    from jiuwenswarm.server.runtime.mcp import registry as mcp_registry
    from jiuwenswarm.server.runtime.mcp import state_store

    monkeypatch.setattr(
        mcp_registry,
        "list_local_packages",
        lambda: [SimpleNamespace(package_id="harmonyos-mcp"), SimpleNamespace(package_id="pkg-a")],
    )
    monkeypatch.setattr(
        state_store,
        "list_registered_mcps",
        lambda: [
            {"name": "pkg-a"},
            {"name": "custom-mcp"},
            {"name": "stale-mcp"},
        ],
    )
    monkeypatch.setattr(
        mcp_registry,
        "is_stale_marketplace_record",
        lambda name, record=None: name == "stale-mcp",
    )
    assert owner_mcp._list_visible_self_mcp_names() == [
        "harmonyos-mcp",
        "pkg-a",
        "custom-mcp",
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("connected_tools", "expected_status", "expected_count"),
    [((True, [{"name": "t1"}, {"name": "t2"}]), "ok", 2), ((False, []), "unavailable", 0)],
)
async def test_show_detail_tool_status(monkeypatch, connected_tools, expected_status, expected_count):
    _patch_enterprise(monkeypatch, {"mcp": ["jira"]}, [_entity("jira")])
    monkeypatch.setattr(
        mcp_config_mod,
        "fetch_mcp_tools_with_status",
        AsyncMock(return_value=connected_tools),
    )
    resp = await _run(_ctx(_req("show", "jira")))
    assert resp.payload["type"] == "detail"
    assert resp.payload["item"]["tool_count"] == expected_count
    assert resp.payload["item"]["tool_count_status"] == expected_status
    assert resp.payload["tools"] == connected_tools[1]


@pytest.mark.asyncio
async def test_show_without_name_returns_only_enabled_mcps(monkeypatch):
    _patch_enterprise(monkeypatch, {"mcp": ["jira"]}, [_entity("jira"), _entity("gitlab")])
    resp = await _run(_ctx(_req("show")))
    assert resp.payload["type"] == "list"
    assert [(i["name"], i["enabled"]) for i in resp.payload["items"]] == [
        ("jira", True),
    ]


@pytest.mark.asyncio
async def test_show_without_name_uses_request_mcp_before_snapshot(monkeypatch):
    _patch_enterprise(monkeypatch, {"mcp": []}, [_entity("jira"), _entity("gitlab")])
    resp = await _run(_ctx(_req("show", mcp=["gitlab"])))
    assert resp.ok is True
    assert [(i["name"], i["enabled"]) for i in resp.payload["items"]] == [
        ("gitlab", True),
    ]


@pytest.mark.asyncio
async def test_show_without_name_explicit_empty_returns_empty(monkeypatch):
    _patch_enterprise(monkeypatch, {"mcp": ["jira"]}, [_entity("jira"), _entity("gitlab")])
    resp = await _run(_ctx(_req("show", mcp=[])))
    assert resp.payload == {"type": "list", "items": []}


@pytest.mark.asyncio
async def test_show_detail_uses_request_enabled_mcp_before_snapshot(monkeypatch):
    _patch_enterprise(monkeypatch, {"mcp": []}, [_entity("jira"), _entity("gitlab")])
    monkeypatch.setattr(
        mcp_config_mod,
        "fetch_mcp_tools_with_status",
        AsyncMock(return_value=(True, [{"name": "t1"}])),
    )
    resp = await _run(_ctx(_req("show", "gitlab", mcp=["gitlab"])))
    assert resp.ok is True
    assert resp.payload["type"] == "detail"
    assert resp.payload["item"]["name"] == "gitlab"
    assert resp.payload["item"]["enabled"] is True
    assert resp.payload["item"]["tool_count"] == 1
    assert resp.payload["tools"] == [{"name": "t1"}]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("action", "name"),
    [("show", "gitlab"), ("show", "ghost"), ("list_tools", "gitlab"), ("list_tools", "ghost")],
)
async def test_rejects_unavailable_mcp(monkeypatch, action, name):
    _patch_enterprise(monkeypatch, {"mcp": ["jira"]}, [_entity("jira"), _entity("gitlab")])
    fetch = AsyncMock(return_value=(True, [{"name": "t1"}]))
    monkeypatch.setattr(mcp_config_mod, "fetch_mcp_tools_with_status", fetch)
    resp = await _run(_ctx(_req(action, name)))
    assert resp.ok is False
    assert resp.payload["code"] == "MCP_NOT_FOUND"
    fetch.assert_not_awaited()


@pytest.mark.asyncio
async def test_list_tools_ok(monkeypatch):
    _patch_enterprise(monkeypatch, {"mcp": ["jira"]}, [_entity("jira")])
    tools = [{"name": "search", "description": "d", "parameters": {}}]
    monkeypatch.setattr(mcp_config_mod, "fetch_mcp_tools_with_status", AsyncMock(return_value=(True, tools)))
    resp = await _run(_ctx(_req("list_tools", "jira")))
    assert resp.payload == {"type": "tools", "server_name": "jira", "tools": tools}


@pytest.mark.asyncio
async def test_list_tools_empty_is_ok(monkeypatch):
    _patch_enterprise(monkeypatch, {"mcp": ["jira"]}, [_entity("jira")])
    monkeypatch.setattr(mcp_config_mod, "fetch_mcp_tools_with_status", AsyncMock(return_value=(True, [])))
    resp = await _run(_ctx(_req("list_tools", "jira")))
    assert resp.ok is True
    assert resp.payload["tools"] == []


@pytest.mark.asyncio
async def test_list_tools_connect_failure_is_internal(monkeypatch):
    _patch_enterprise(monkeypatch, {"mcp": ["jira"]}, [_entity("jira")])
    monkeypatch.setattr(mcp_config_mod, "fetch_mcp_tools_with_status", AsyncMock(return_value=(False, [])))
    resp = await _run(_ctx(_req("list_tools", "jira")))
    assert resp.ok is False
    assert resp.payload["code"] == "MCP_INTERNAL"


@pytest.mark.asyncio
async def test_list_tools_missing_name_is_bad_request(monkeypatch):
    _patch_enterprise(monkeypatch, {"mcp": ["jira"]}, [_entity("jira")])
    resp = await _run(_ctx(_req("list_tools")))
    assert resp.ok is False
    assert resp.payload["code"] == "MCP_BAD_REQUEST"


@pytest.mark.asyncio
async def test_config_error_is_unavailable(monkeypatch):
    monkeypatch.setattr(owner_mcp, "is_enterprise", lambda: True)
    monkeypatch.setattr(session_metadata, "get_session_equipment", lambda sid, **kw: {"mcp": ["jira"]})
    monkeypatch.setattr(ent_loader, "load_effective_enterprise_config", AsyncMock(side_effect=RuntimeError("db down")))
    resp = await _run(_ctx(_req("list")))
    assert resp.ok is False
    assert resp.payload["code"] == "MCP_CONFIG_UNAVAILABLE"


@pytest.mark.asyncio
async def test_management_dispatch_uses_enterprise_web_session_entries(monkeypatch):
    """Real Web dispatch enters McpManagement, not handlers directly."""
    from jiuwenswarm.server.management import mcp as management_mcp

    _patch_enterprise(monkeypatch, {"mcp": ["jira", "gitlab"]}, [_entity("jira"), _entity("gitlab")])
    monkeypatch.setattr(management_mcp, "is_enterprise", lambda: True)
    monkeypatch.setattr(
        management_mcp,
        "get_mcp_servers",
        lambda: (_ for _ in ()).throw(AssertionError("must not use process-level union")),
    )
    management, sent = _make_management()
    await _run_management(management, _req("list"))

    resp = sent[0]
    assert resp.ok is True
    assert resp.payload["type"] == "list"
    assert [i["name"] for i in resp.payload["items"]] == ["jira", "gitlab"]

    # Self-installed connector omitted from the session snapshot stays visible.
    from jiuwenswarm.server.runtime.mcp import registry as mcp_registry

    monkeypatch.setattr(owner_mcp, "_list_visible_self_mcp_names", lambda: ["harmonyos-mcp"])
    monkeypatch.setattr(owner_mcp, "get_mcp_server_config", lambda n: None)
    monkeypatch.setattr(
        mcp_registry,
        "build_config_entry",
        lambda n: {
            "name": n,
            "transport": "stdio",
            "command": "npx",
            "args": ["-y", n],
            "enabled": True,
        }
        if n == "harmonyos-mcp" else None,
    )
    sent.clear()
    await _run_management(management, _req("list"))
    items = sent[0].payload["items"]
    assert [(i["name"], i["enabled"]) for i in items] == [
        ("jira", True),
        ("gitlab", True),
        ("harmonyos-mcp", False),
    ]


@pytest.mark.asyncio
async def test_management_personal_show_returns_tools(monkeypatch):
    """Personal McpManagement show carries tools for the detail card."""
    from jiuwenswarm.server.management import mcp as management_mcp

    tools = [{"name": "search", "description": "d", "parameters": {}}]
    monkeypatch.setattr(management_mcp, "is_enterprise", lambda: False)
    monkeypatch.setattr(
        management_mcp,
        "get_mcp_server_config",
        lambda name: {
            "name": name,
            "transport": "sse",
            "enabled": True,
            "url": "https://example.com/mcp",
        },
    )
    management, sent = _make_management({
        "_fetch_mcp_tools_from_config": AsyncMock(return_value=tools),
    })
    await _run_management(management, _req("show", "demo"))

    resp = sent[0]
    assert resp.ok is True
    assert resp.payload["type"] == "detail"
    assert resp.payload["item"]["tool_count"] == 1
    assert resp.payload["tools"] == tools


@pytest.mark.asyncio
async def test_management_personal_show_rejects_disabled(monkeypatch):
    """Personal McpManagement show rejects disabled items, matching the handler path."""
    from jiuwenswarm.server.management import mcp as management_mcp

    monkeypatch.setattr(management_mcp, "is_enterprise", lambda: False)
    monkeypatch.setattr(
        management_mcp,
        "get_mcp_server_config",
        lambda name: {"name": name, "transport": "stdio", "enabled": False},
    )
    management, sent = _make_management()
    await _run_management(management, _req("show", "demo"))

    resp = sent[0]
    assert resp.ok is False
    assert resp.payload["code"] == "MCP_NOT_FOUND"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("enterprise", "channel"),
    [(False, "web"), (True, "tui")],
)
async def test_non_enterprise_web_and_enterprise_non_web_use_process_level(
    monkeypatch, enterprise, channel
):
    _patch_personal(monkeypatch, servers=[{"name": "demo", "transport": "stdio", "enabled": True}])
    monkeypatch.setattr(owner_mcp, "is_enterprise", lambda: enterprise)
    resp = await _run(_ctx(_req("list", channel=channel)))
    assert resp.payload["type"] == "list"
    assert [i["name"] for i in resp.payload["items"]] == ["demo"]
    assert "description" not in resp.payload["items"][0]


@pytest.mark.asyncio
async def test_personal_web_enriches_descriptions_from_entry_and_marketplace(monkeypatch):
    from jiuwenswarm.server.runtime.mcp import marketplace

    _patch_personal(
        monkeypatch,
        servers=[
            {"name": "custom", "transport": "stdio", "enabled": True, "description": "自定义说明"},
            {"name": "amap", "transport": "sse", "enabled": True},
            {"name": "plain", "transport": "sse", "enabled": True},
        ],
    )
    monkeypatch.setattr(
        marketplace,
        "installed_mcp_descriptions",
        lambda: {"amap": {"zh": "高德位置服务", "en": "AMap services"}},
    )
    resp = await _run(_ctx(_req("list", channel="web")))
    assert [(i["name"], i.get("description")) for i in resp.payload["items"]] == [
        ("custom", "自定义说明"),
        ("amap", "高德位置服务"),
        ("plain", None),
    ]


@pytest.mark.asyncio
async def test_personal_web_show_enriches_description(monkeypatch):
    from jiuwenswarm.server.runtime.mcp import marketplace

    tools = [{"name": "search", "description": "d", "parameters": {}}]
    _patch_personal(
        monkeypatch,
        config=lambda name: {
            "name": name,
            "transport": "sse",
            "enabled": True,
            "url": "https://example.com/mcp",
        },
        language="en",
    )
    monkeypatch.setattr(owner_mcp, "_fetch_mcp_tools_from_config", AsyncMock(return_value=tools))
    monkeypatch.setattr(
        marketplace,
        "installed_mcp_descriptions",
        lambda: {"demo": {"zh": "演示服务", "en": "Demo service"}},
    )
    resp = await _run(_ctx(_req("show", "demo", channel="web")))
    assert resp.payload["type"] == "detail"
    assert resp.payload["item"]["description"] == "Demo service"
    assert resp.payload["item"]["tool_count"] == 1
    assert resp.payload["tools"] == tools


@pytest.mark.asyncio
async def test_personal_web_show_rejects_disabled(monkeypatch):
    _patch_personal(
        monkeypatch,
        config=lambda name: {"name": name, "transport": "stdio", "enabled": False},
    )
    resp = await _run(_ctx(_req("show", "demo", channel="web")))
    assert resp.ok is False
    assert resp.payload["code"] == "MCP_NOT_FOUND"


@pytest.mark.asyncio
async def test_enterprise_web_persists_compact_mcp_list_history(monkeypatch):
    _patch_enterprise(
        monkeypatch,
        {"mcp": ["jira"]},
        [_entity("jira", description="项目协作连接器"), _entity("gitlab")],
    )
    persisted = []
    monkeypatch.setattr(owner_mcp, "append_history_record", lambda **kwargs: persisted.append(kwargs))

    resp = await _run(_ctx(_req("list")))

    assert resp.ok is True
    assert len(persisted) == 1
    record = persisted[0]
    assert record["session_id"] == "sess-1"
    assert record["request_id"] == "req-mcp"
    assert record["channel_id"] == "web"
    assert record["role"] == "assistant"
    assert record["event_type"] == "chat.command.mcp"
    assert record["content"] == "/mcp list"
    assert record["wait_for_write"] is True
    assert record["extra"]["command_name"] == "mcp"
    assert record["extra"]["command_input"] == "/mcp list"
    payload = record["extra"]["mcp_payload"]
    assert payload["type"] == "list"
    assert [item["name"] for item in payload["items"]] == ["jira", "gitlab"]
    assert payload["items"][0]["description"] == "项目协作连接器"
    assert payload["items"][0]["enabled"] is True
    assert payload["items"][1]["enabled"] is False
    assert "headers" not in payload["items"][0]
    assert "mcp_error_code" not in record["extra"]


@pytest.mark.asyncio
async def test_enterprise_web_persists_detail_tools_without_parameters(monkeypatch):
    _patch_enterprise(monkeypatch, {"mcp": ["jira"]}, [_entity("jira", description="项目协作连接器")])
    monkeypatch.setattr(
        mcp_config_mod,
        "fetch_mcp_tools_with_status",
        AsyncMock(return_value=(True, [
            {"name": "search", "description": "search issues", "parameters": {"type": "object"}},
            {"name": " ", "description": "invalid"},
        ])),
    )
    persisted = []
    monkeypatch.setattr(owner_mcp, "append_history_record", lambda **kwargs: persisted.append(kwargs))

    resp = await _run(_ctx(_req("show", "jira")))

    assert resp.ok is True
    assert len(persisted) == 1
    record = persisted[0]
    assert record["content"] == "/mcp show jira"
    assert record["extra"]["command_input"] == "/mcp show jira"
    payload = record["extra"]["mcp_payload"]
    assert payload["type"] == "detail"
    assert payload["item"]["name"] == "jira"
    assert payload["item"]["description"] == "项目协作连接器"
    assert payload["tools"] == [{"name": "search", "description": "search issues"}]
    assert "parameters" not in payload["tools"][0]


@pytest.mark.asyncio
async def test_enterprise_web_persists_error_code_only(monkeypatch):
    _patch_enterprise(monkeypatch, {"mcp": ["jira"]}, [_entity("jira")])
    persisted = []
    monkeypatch.setattr(owner_mcp, "append_history_record", lambda **kwargs: persisted.append(kwargs))

    resp = await _run(_ctx(_req("show", "ghost")))

    assert resp.ok is False
    assert len(persisted) == 1
    record = persisted[0]
    assert record["content"] == "/mcp show ghost"
    assert record["extra"]["command_input"] == "/mcp show ghost"
    assert record["extra"]["mcp_error_code"] == "MCP_NOT_FOUND"
    assert "mcp_payload" not in record["extra"]


@pytest.mark.asyncio
async def test_enterprise_web_list_tools_is_not_persisted(monkeypatch):
    _patch_enterprise(monkeypatch, {"mcp": ["jira"]}, [_entity("jira")])
    monkeypatch.setattr(
        mcp_config_mod,
        "fetch_mcp_tools_with_status",
        AsyncMock(return_value=(True, [{"name": "t1"}])),
    )
    persisted = []
    monkeypatch.setattr(owner_mcp, "append_history_record", lambda **kwargs: persisted.append(kwargs))

    resp = await _run(_ctx(_req("list_tools", "jira")))

    assert resp.ok is True
    assert persisted == []


@pytest.mark.asyncio
async def test_personal_web_persists_canonical_list_history(monkeypatch):
    monkeypatch.setattr(owner_mcp, "is_enterprise", lambda: False)
    monkeypatch.setattr(owner_mcp, "_mcp_description_language", lambda: "zh")
    monkeypatch.setattr(owner_mcp, "get_mcp_servers", lambda: [
        {"name": "demo", "transport": "stdio", "enabled": True, "description": "本地服务", "env": {"K": "V"}},
    ])
    persisted = []
    monkeypatch.setattr(owner_mcp, "append_history_record", lambda **kwargs: persisted.append(kwargs))

    await _run(_ctx(_req("list", channel="web")))

    assert len(persisted) == 1
    record = persisted[0]
    assert record["content"] == "/mcp list"
    assert record["extra"]["mcp_payload"] == {
        "type": "list",
        "items": [{
            "name": "demo",
            "transport": "stdio",
            "enabled": True,
            "description": "本地服务",
        }],
    }


@pytest.mark.asyncio
async def test_personal_web_show_without_name_persists_canonical_show(monkeypatch):
    monkeypatch.setattr(owner_mcp, "is_enterprise", lambda: False)
    monkeypatch.setattr(owner_mcp, "_mcp_description_language", lambda: "zh")
    monkeypatch.setattr(owner_mcp, "get_mcp_servers", lambda: [
        {"name": "on", "transport": "stdio", "enabled": True},
        {"name": "off", "transport": "sse", "enabled": False},
    ])
    persisted = []
    monkeypatch.setattr(owner_mcp, "append_history_record", lambda **kwargs: persisted.append(kwargs))

    await _run(_ctx(_req("show", channel="web")))

    assert len(persisted) == 1
    assert persisted[0]["content"] == "/mcp show"
    assert persisted[0]["extra"]["command_input"] == "/mcp show"
    assert [i["name"] for i in persisted[0]["extra"]["mcp_payload"]["items"]] == ["on"]


@pytest.mark.asyncio
async def test_management_personal_web_persists_history(monkeypatch):
    from jiuwenswarm.server.management import mcp as management_mcp

    monkeypatch.setattr(management_mcp, "is_enterprise", lambda: False)
    sent = []
    persisted = []
    monkeypatch.setattr(owner_mcp, "append_history_record", lambda **kwargs: persisted.append(kwargs))

    async def _send(ws, wire):
        sent.append(wire)

    host = SimpleNamespace(
        services=SimpleNamespace(
            encode_response=lambda resp, response_id: resp,
            send=_send,
        ),
    )
    management = management_mcp.McpManagement(host)
    await management._handle_command_mcp(
        object(),
        _req("show", "ghost", channel="web", request_id="req-mgmt"),
        asyncio.Lock(),
    )

    assert sent[0].ok is False
    assert len(persisted) == 1
    record = persisted[0]
    assert record["session_id"] == "sess-1"
    assert record["request_id"] == "req-mgmt"
    assert record["event_type"] == "chat.command.mcp"
    assert record["content"] == "/mcp show ghost"
    assert record["extra"]["mcp_error_code"] == "MCP_NOT_FOUND"


@pytest.mark.asyncio
async def test_non_web_mcp_command_does_not_persist(monkeypatch):
    monkeypatch.setattr(owner_mcp, "is_enterprise", lambda: False)
    monkeypatch.setattr(owner_mcp, "_mcp_description_language", lambda: "zh")
    monkeypatch.setattr(owner_mcp, "get_mcp_servers", lambda: [
        {"name": "demo", "transport": "stdio", "enabled": True},
    ])
    persisted = []
    monkeypatch.setattr(owner_mcp, "append_history_record", lambda **kwargs: persisted.append(kwargs))

    await _run(_ctx(_req("list", channel="tui")))

    assert persisted == []


@pytest.mark.asyncio
async def test_persisted_mcp_command_record_is_restorable_and_compact(monkeypatch):
    from jiuwenswarm.server.runtime.session import session_history as session_history_mod
    from jiuwenswarm.server.wire_truncate import history_assistant_event_is_restorable

    monkeypatch.setattr(owner_mcp, "append_history_record", session_history_mod.append_history_record)
    monkeypatch.setattr(owner_mcp, "is_enterprise", lambda: False)
    monkeypatch.setattr(owner_mcp, "_mcp_description_language", lambda: "zh")
    monkeypatch.setattr(owner_mcp, "get_mcp_servers", lambda: [
        {"name": "demo", "transport": "stdio", "enabled": True, "description": "本地服务", "env": {"K": "V"}},
    ])

    await _run(_ctx(_req("list", channel="web", request_id="req-persist")))

    records = session_history_mod.load_history_records("sess-1")
    mcp_records = [r for r in records if r.get("event_type") == "chat.command.mcp"]
    assert len(mcp_records) == 1
    record = mcp_records[0]
    assert record["content"] == "/mcp list"
    assert record["command_name"] == "mcp"
    assert record["command_input"] == "/mcp list"
    assert record["mcp_payload"]["type"] == "list"
    assert record["mcp_payload"]["items"][0]["name"] == "demo"
    assert history_assistant_event_is_restorable(record) is True
