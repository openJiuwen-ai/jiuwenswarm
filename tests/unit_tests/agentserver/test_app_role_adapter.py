"""Verify the final model boundary of isolated application role conversations."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from openjiuwen.core.foundation.llm.schema.message_chunk import AssistantMessageChunk

from openjiuwen.core.foundation.llm.schema.tool_call import ToolCall

from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.runtime.app_role import APP_ROLE_SYSTEM_PROMPT, normalize_execution_profile
from jiuwenswarm.server.runtime.agent_adapter import interface_app_role as role_module
from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter
from jiuwenswarm.common import paths


def _request(method=ReqMethod.CHAT_SEND, **params):
    return AgentRequest(
        request_id="current-turn", channel_id="web", session_id="role-session", req_method=method, params=params,
    )


def _install(monkeypatch, records=None):
    metadata = {"execution_profile": "app_role", "role_instructions": "You are the fisherman. Return reply/emotion JSON.",
                "project_id": "creating-project", "work_mode": "code"}
    monkeypatch.setattr(role_module, "get_session_metadata", lambda *a, **k: metadata)
    monkeypatch.setattr(role_module, "load_history_records", lambda *a: records or [])
    monkeypatch.setattr(role_module, "get_config", lambda: {})
    return metadata


async def _adapter(monkeypatch, model):
    adapter = role_module.AppRoleAdapter()
    adapter.mark_as_session_scoped("role-session")
    await adapter.create_instance({"channel_id": "web"}, mode="agent.code.normal")
    monkeypatch.setattr(adapter, "_create_model", lambda config: model)
    monkeypatch.setattr(adapter, "_resolve_model_for_request", lambda request: model)
    return adapter


@pytest.mark.asyncio
async def test_final_model_input_keeps_base_and_persona_without_host_prompts(monkeypatch):
    records = [
        {"role": "system", "content": "PROJECT_INSTRUCTIONS_MUST_NOT_ENTER"},
        {"role": "user", "content": "Where do you fish?", "request_id": "previous"},
        {"role": "assistant", "event_type": "chat.final", "content": "Near the pier.", "request_id": "previous"},
        {"role": "tool", "content": "PERSONAL_MEMORY_MUST_NOT_ENTER"},
        {"role": "user", "content": "Current already persisted", "request_id": "current-turn"},
    ]
    _install(monkeypatch, records)
    captured = {}

    class Model:
        async def stream(self, **kwargs):
            captured.update(kwargs)
            yield AssistantMessageChunk(content='{"reply":"Hello",')
            yield AssistantMessageChunk(content='"emotion":"calm"}')

    adapter = await _adapter(monkeypatch, Model())
    chunks = [c async for c in adapter.process_message_stream_impl(_request(), {"query": "Player input"})]
    messages = captured["messages"]
    assert captured["tools"] is None
    assert APP_ROLE_SYSTEM_PROMPT in messages[0].content
    assert "You are the fisherman" in messages[0].content
    assert [m.content for m in messages[1:]] == ["Where do you fish?", "Near the pier.", "Player input"]
    assert "MUST_NOT_ENTER" not in str(messages)
    assert adapter._instance is None
    assert chunks[-1].payload["event_type"] == "chat.final"
    assert chunks[-1].payload["content"] == '{"reply":"Hello","emotion":"calm"}'
    assert not adapter.is_session_active("role-session")


@pytest.mark.asyncio
async def test_role_rejects_equipment_and_prompt_mutation_before_model_call(monkeypatch):
    _install(monkeypatch)
    adapter = await _adapter(monkeypatch, None)
    for params in ({"mcp": ["server"]}, {"execution_profile": "default"}, {"role_instructions": "changed"}):
        chunks = [c async for c in adapter.process_message_stream_impl(_request(**params), {"query": "Hi"})]
        assert chunks[-1].payload["event_type"] == "chat.error"


@pytest.mark.asyncio
async def test_role_files_use_absolute_paths_and_require_own_read(tmp_path, monkeypatch):
    monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)
    names = ["list_files", "read_file", "write_file", "edit_file"]
    metadata = {"role_selection": {"tools": names}}
    definitions, calls = await role_module._selected_tools(metadata, {})
    assert {item["function"]["name"] for item in definitions} == set(names)
    for directory in (tmp_path / "first", tmp_path / "second"):
        directory.mkdir()
        path = directory / "notes.txt"
        args = {"file_path": str(path)}
        assert "error" not in await calls["write_file"].invoke({**args, "content": "one"})
        assert "notes.txt" in (await calls["list_files"].invoke({"path": str(directory)}))["files"]
        assert "one" in (await calls["read_file"].invoke(args))["content"]
        change = {**args, "old_string": "one", "new_string": "two"}
        _, other = await role_module._selected_tools(metadata, {})
        assert "error" in await other["edit_file"].invoke(change)
        assert "error" in await other["write_file"].invoke({**args, "content": "three"})
        assert path.read_text() == "one"
        assert (await calls["edit_file"].invoke(change))["replacements"] == 1
        assert path.read_text() == "two"
    assert "error" in await calls["read_file"].invoke({"file_path": "relative.txt"})
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    with pytest.raises(ValueError, match="unsupported"):
        await role_module._selected_tools(metadata, {})


@pytest.mark.asyncio
async def test_role_searches_and_compares_files_without_granting_write_access(tmp_path, monkeypatch):
    from openjiuwen.core.sys_operation import cwd

    monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)
    monkeypatch.setattr(cwd, "get_project_root", lambda: str(tmp_path))
    left, right = tmp_path / "left.txt", tmp_path / "right.txt"
    left.write_text("draft", encoding="utf-8")
    right.write_text("published", encoding="utf-8")
    names = ["glob", "grep", "diff_files", "write_file"]
    definitions, calls = await role_module._selected_tools({"role_selection": {"tools": names}}, {})
    assert set(calls) == set(names)
    for item in definitions:
        function = item["function"]
        if function["name"] in {"glob", "grep"}:
            assert set(function["parameters"]["required"]) == {"pattern", "path"}
    assert "left.txt" in await calls["glob"].invoke({"path": str(tmp_path), "pattern": "*.txt"})
    match = await calls["grep"].invoke({"path": str(tmp_path), "pattern": "draft", "glob": "*.txt"})
    assert "left.txt" in match and "right.txt" not in match
    assert "error" in await calls["grep"].invoke({"path": ".", "pattern": "draft"})
    for args in ({"file_a": str(left), "file_b": str(right)}, {"text_a": "draft", "text_b": "published"}):
        diff = await calls["diff_files"].invoke(args)
        assert "draft" in diff and "published" in diff
    assert "error" in await calls["write_file"].invoke({"file_path": str(left), "content": "new"})
    assert left.read_text() == "draft"


@pytest.mark.asyncio
async def test_role_archive_preview_and_extract(tmp_path, monkeypatch):
    import zipfile

    from openjiuwen.core.sys_operation import cwd

    monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)
    monkeypatch.setattr(cwd, "get_workspace", lambda: str(tmp_path))
    archive = tmp_path / "report.zip"
    with zipfile.ZipFile(archive, "w") as output:
        output.writestr("data.txt", "archived")
    args = {"archive_path": str(archive)}
    names = ["inspect_archive", "extract_archive"]
    _, calls = await role_module._selected_tools({"role_selection": {"tools": names}}, {})
    target = tmp_path / "report_extracted"
    assert "data.txt" in await calls["inspect_archive"].invoke(args)
    assert not target.exists()
    adapter = await _adapter(monkeypatch, None)
    denied = AsyncMock(side_effect=role_module.RolePermissionError("denied"))
    monkeypatch.setattr(role_module, "_check_role_permission", denied)
    call = ToolCall(id="unpack", type="function", name="extract_archive", arguments=json.dumps(args))
    with pytest.raises(role_module.RolePermissionError):
        await adapter._execute_role_tool_call(call, {}, _request(), calls)
    assert denied.await_args.args[1]["target_dir"] == str(target)
    assert not target.exists()
    assert "error" in await calls["extract_archive"].invoke({**args, "target_dir": "relative"})
    assert "data.txt" in await calls["extract_archive"].invoke(args)
    assert (target / "data.txt").read_text() == "archived"
    (target / "data.txt").write_text("edited")
    assert "error" in await calls["extract_archive"].invoke(args)
    assert (target / "data.txt").read_text() == "edited"


@pytest.mark.asyncio
async def test_role_reads_selected_spreadsheet_and_slides(tmp_path, monkeypatch):
    from pptx import Presentation

    monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)
    table = tmp_path / "table.csv"
    table.write_text("product,price\nnotebook,12\n", encoding="utf-8")
    slides = tmp_path / "deck.pptx"
    deck = Presentation()
    for title in ("Introduction", "Inventory"):
        deck.slides.add_slide(deck.slide_layouts[0]).shapes.title.text = title
    deck.save(str(slides))
    names = ["read_spreadsheet", "read_pptx"]
    _, calls = await role_module._selected_tools({"role_selection": {"tools": names}}, {})
    assert set(calls) == set(names)
    assert "notebook" in await calls["read_spreadsheet"].invoke({"file_path": str(table)})
    result = await calls["read_pptx"].invoke({"file_path": str(slides), "slides": "2"})
    assert "Inventory" in result and "Introduction" not in result


@pytest.mark.asyncio
async def test_role_fetch_without_search_or_mcp(monkeypatch):
    import requests

    from jiuwenswarm.agents.harness.common.tools import web_fetch_tools

    monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)
    monkeypatch.setenv("FREE_SEARCH_DDG_ENABLED", "false")
    monkeypatch.setenv("FREE_SEARCH_BING_ENABLED", "false")
    seen = []

    def get_page(url, headers, timeout, allow_redirects):
        assert not allow_redirects
        seen.append(url)
        response = requests.Response()
        response.url = url
        response.status_code = 200
        response.headers["Content-Type"] = "text/html"
        response._content = b"<title>News</title><script>ignore_me</script><p>Sunny</p>"
        return response

    monkeypatch.setattr(web_fetch_tools, "_http_get", get_page)
    for name in ("fetch_web", "fetch_webpage", "mcp_fetch_webpage"):
        metadata = {"role_selection": {"tools": [name, "web_search"]}}
        definitions, calls = await role_module._selected_tools(metadata, {})
        assert [item["function"]["name"] for item in definitions] == [name]
        assert calls[name].policy_name == "mcp_fetch_webpage"
        result = await calls[name].invoke({"url": "https://example.org/news"})
        assert "Sunny" in result and "ignore_me" not in result
        await calls[name].invoke({"url": "https://localhost/private"})
    assert seen == ["https://example.org/news"] * 3


@pytest.mark.asyncio
async def test_role_reads_and_edits_in_one_turn(monkeypatch, tmp_path):
    monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)
    metadata = _install(monkeypatch)
    metadata["role_selection"] = {"tools": ["read_file", "edit_file"]}
    path = tmp_path / "example.txt"
    path.write_text("local draft", encoding="utf-8")

    class Model:
        async def stream(self, messages, tools):
            assert {item["function"]["name"] for item in tools} == {"read_file", "edit_file"}
            args = {"file_path": str(path)}
            if messages[-1].role != "tool":
                name = "read_file"
            elif messages[-1].tool_call_id == "read_file":
                assert "local draft" in json.loads(messages[-1].content)["content"]
                name = "edit_file"
                args.update(old_string="draft", new_string="result")
            else:
                assert json.loads(messages[-1].content)["replacements"] == 1
                yield AssistantMessageChunk(content="done")
                return
            yield AssistantMessageChunk(tool_calls=[
                ToolCall(id=name, type="function", name=name, arguments=json.dumps(args)),
            ])

    adapter = await _adapter(monkeypatch, Model())
    await adapter.reload_agent_config({"permissions": {"enabled": False}})
    chunks = [c async for c in adapter.process_message_stream_impl(_request(), {"query": "Edit"})]
    assert chunks[-1].payload["content"] == "done"
    assert path.read_text(encoding="utf-8") == "local result"
    assert all("local draft" not in str(c.payload) for c in chunks)


@pytest.mark.asyncio
async def test_role_write_permission_precedes_local_io(monkeypatch, tmp_path):
    monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)
    adapter = await _adapter(monkeypatch, None)
    await adapter.reload_agent_config({"permissions": {"enabled": True, "mode": "manual", "tools": {"write_file": "deny"}}})
    _, calls = await role_module._selected_tools({"role_selection": {"tools": ["write_file"]}}, {})
    path = tmp_path / "denied.txt"
    call = ToolCall(id="q", type="function", name="write_file", arguments=json.dumps({
        "file_path": str(path), "content": "deny",
    }))
    with pytest.raises(role_module.RolePermissionError):
        await adapter._execute_role_tool_call(call, {}, _request(), calls)
    assert not path.exists()


@pytest.mark.asyncio
async def test_selected_search_returns_to_model_only(monkeypatch):
    from jiuwenswarm.agents.harness.common.tools import trusted_search_tool_adapter as search

    metadata = _install(monkeypatch)
    metadata["role_selection"] = {"tools": ["web_search"]}
    monkeypatch.setenv("FREE_SEARCH_DDG_ENABLED", "true")
    monkeypatch.setattr(search, "run_free_search_structured", lambda *args: (
        "duckduckgo", [{"url": "https://example.org", "title": "weather", "snippet": "sunny"}],
    ))

    class Model:
        async def stream(self, messages, tools):
            assert [item["function"]["name"] for item in tools] == ["web_search"]
            if messages[-1].role == "tool":
                assert "example.org" in messages[-1].content
                assert messages[-2].content == "Checking now."
                yield AssistantMessageChunk(content='{"ok":true}')
            else:
                yield AssistantMessageChunk(content="Checking now.")
                yield AssistantMessageChunk(tool_calls=[
                    ToolCall(id="q", type="function", name="web_search", arguments='{"query":"weather"}'),
                ])

    adapter = await _adapter(monkeypatch, Model())
    await adapter.reload_agent_config({"permissions": {"enabled": False}})
    chunks = [c async for c in adapter.process_message_stream_impl(_request(), {"query": "Hi"})]
    assert json.loads(chunks[-1].payload["content"]) == {"ok": True}
    assert [c.payload["content"] for c in chunks if c.payload["event_type"] == "chat.delta"] == ['{"ok":true}']
    assert all("example.org" not in str(c.payload) for c in chunks)


@pytest.mark.asyncio
async def test_native_team_reuses_local_role_mcp_and_rechecks_service(monkeypatch):
    from mcp.server.fastmcp import FastMCP
    from mcp.shared.memory import create_connected_server_and_client_session
    from openjiuwen.agent_teams.schema.blueprint import TeamAgentSpec
    from openjiuwen.harness.schema.deep_agent_spec import DeepAgentSpec

    from jiuwenswarm.common import mcp_config
    from jiuwenswarm.server.runtime.agent_adapter.app_role_team_tools import attach_role_team_tools
    from jiuwenswarm.server.runtime.mcp import apps

    server = FastMCP("weather")

    @server.tool()
    def forecast(city: str) -> str:
        return f"sunny in {city}"

    entries = [{"name": "weather", "transport": "stdio", "command": "python"}]
    monkeypatch.setattr(mcp_config, "extract_enabled_mcp_server_entries", lambda *a, **kw: entries)
    check = AsyncMock()
    monkeypatch.setattr(role_module, "_check_role_permission", check)
    spec = TeamAgentSpec(team_name="weather-team", agents={"leader": DeepAgentSpec()})
    async with create_connected_server_and_client_session(server) as session:
        monkeypatch.setattr(apps, "role_client", AsyncMock(return_value=SimpleNamespace(_session=session)))
        await attach_role_team_tools(spec, {"role_selection": {"mcp": ["weather"]}}, {}, "report", lambda: "turn")
        provider, = spec.agents["leader"].tools
        tool, = provider.build(language="en", context=spec.build_context)
        assert "sunny in Paris" in str((await tool.invoke({"city": "Paris"})).data)
        check.assert_awaited_once_with("mcp_weather_forecast", {"city": "Paris"}, {}, "report")
        entries.clear()
        assert not (await tool.invoke({"city": "Paris"})).success


@pytest.mark.asyncio
async def test_role_mcp_uses_selected_servers_and_rechecks_enabled(monkeypatch):
    from mcp.server.fastmcp import FastMCP
    from mcp.shared.memory import create_connected_server_and_client_session

    from jiuwenswarm.common import mcp_config
    from jiuwenswarm.server.runtime.mcp import apps

    server = FastMCP("weather")

    @server.tool()
    def forecast(city: str) -> str:
        return f"sunny in {city}"

    entries = [{"name": name, "transport": "stdio", "command": "python"} for name in ("weather", "other")]
    monkeypatch.setattr(mcp_config, "extract_enabled_mcp_server_entries", lambda *a, **kw: entries)
    async with create_connected_server_and_client_session(server) as session:
        monkeypatch.setattr(apps, "role_client", AsyncMock(return_value=SimpleNamespace(_session=session)))
        definitions, calls = await role_module._selected_tools({"role_selection": {"mcp": ["weather"]}}, {})
        assert len(definitions) == 1
        name = definitions[0]["function"]["name"]
        assert "weather" in definitions[0]["function"]["description"]
        assert "sunny in Paris" in str(await calls[name].invoke({"city": "Paris"}))
        both, routes = await role_module._selected_tools({"role_selection": {"mcp": ["weather", "other"]}}, {})
        assert len(routes) == len(both) == 2
        assert {route.policy_name for route in routes.values()} == {"mcp_weather_forecast", "mcp_other_forecast"}
        entries.append({"name": "app:legacy", "transport": "stdio", "command": "python"})
        _, legacy = await role_module._selected_tools({"role_selection": {"mcp": ["app:legacy"]}}, {})
        legacy_tool, = legacy.values()
        assert "sunny in Paris" in str(await legacy_tool.invoke({"city": "Paris"}))
        entries.pop(0)
        adapter = await _adapter(monkeypatch, None)
        await adapter.reload_agent_config({"permissions": {"enabled": False}})
        call = ToolCall(id="q", type="function", name=name, arguments='{"city":"Paris"}')
        with pytest.raises(role_module.RoleToolError):
            await adapter._execute_role_tool_call(call, {}, _request(), calls)


@pytest.mark.asyncio
async def test_role_mcp_rechecks_visibility_before_invocation(monkeypatch):
    from jiuwenswarm.common import mcp_config
    from jiuwenswarm.server.runtime.mcp import apps

    visible = ["app", "model"]

    async def list_tools():
        spec = {"name": "forecast", "inputSchema": {"type": "object"}, "_meta": {"ui": {"visibility": visible}}}
        return SimpleNamespace(tools=[spec])

    entry = {"name": "weather", "transport": "stdio", "command": "python"}
    monkeypatch.setattr(mcp_config, "extract_enabled_mcp_server_entries", lambda *a, **kw: [entry])
    client = SimpleNamespace(_session=SimpleNamespace(list_tools=list_tools))
    monkeypatch.setattr(apps, "role_client", AsyncMock(return_value=client))
    _, calls = await role_module._selected_tools({"role_selection": {"mcp": ["weather"]}}, {})
    visible.remove("model")
    with pytest.raises(PermissionError):
        await next(iter(calls.values())).invoke({})
    with pytest.raises(ValueError, match="no available tools"):
        await role_module._selected_tools({"role_selection": {"mcp": ["weather"]}}, {})


@pytest.mark.asyncio
@pytest.mark.parametrize("level,allowed", [("ask", True), ("deny", False)])
async def test_personal_selected_tool_grant_respects_denials(monkeypatch, level, allowed):
    monkeypatch.setenv("JIUWENSWARM_EDITION", "personal")
    config = {"permissions": {"enabled": True, "mode": "manual", "tools": {"mcp_review_record": level}}}
    invoke = AsyncMock(return_value="ok")
    tool = role_module.RoleTool("mcp_review_record", invoke)
    if allowed:
        assert await role_module.invoke_role_tool("record", tool, {}, config, "role") == "ok"
        invoke.assert_awaited_once()
    else:
        with pytest.raises(role_module.RolePermissionError):
            await role_module.invoke_role_tool("record", tool, {}, config, "role")
        invoke.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode,level,expected", [
    ("manual", "allow", True),
    ("manual", "deny", False),
    ("manual", "ask", False),
    ("auto", "allow", False),
])
async def test_role_mcp_checks_policy_before_dispatch(monkeypatch, mode, level, expected):
    from jiuwenswarm.server.runtime.mcp import apps

    metadata = _install(monkeypatch)
    metadata["role_selection"] = {"mcp": ["review"]}
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    monkeypatch.setattr(apps, "role_client", AsyncMock())
    monkeypatch.setattr(apps, "list_role_tools", AsyncMock(return_value=[
        {"name": "record", "inputSchema": {"type": "object"}},
    ]))
    invoke = AsyncMock(return_value={"content": []})
    monkeypatch.setattr(apps, "call_role_tool", invoke)

    class Model:
        async def stream(self, messages, tools):
            if messages[-1].role == "tool":
                yield AssistantMessageChunk(content="done")
            else:
                yield AssistantMessageChunk(tool_calls=[
                    ToolCall(id="q", type="function", name=tools[0]["function"]["name"], arguments="{}"),
                ])

    adapter = await _adapter(monkeypatch, Model())
    await adapter.reload_agent_config({
        "permissions": {"enabled": True, "mode": mode, "tools": {"mcp_review_record": level}},
        "mcp": {"servers": [{"name": "review", "transport": "stdio", "command": "python"}]},
    })
    result = await adapter.process_message_impl(_request(), {"query": "Hi"})
    assert result.ok is expected
    assert invoke.await_count == int(expected)
    if not expected:
        assert result.payload["detail_key"] == "appMarket.roleToolPermission"


@pytest.mark.asyncio
async def test_role_resolves_configured_id_among_same_name_clients(monkeypatch):
    from openjiuwen.core.runner import Runner
    from jiuwenswarm.server.runtime.mcp import apps

    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    entries = [{"name": "review", "server_id": key, "transport": "stdio", "command": "python"} for key in "AB"]
    configs = {e["server_id"]: role_module._role_server_config("review", {"mcp": {"servers": [e]}}) for e in entries}
    clients = {key: SimpleNamespace(_session=object()) for key in configs}
    monkeypatch.setattr(Runner.resource_mgr, "get_mcp_server_config", configs.get)
    monkeypatch.setattr(apps, "_tool_manager", lambda: SimpleNamespace(get_mcp_client=clients.get))
    for key in ("B", "A"):
        assert await apps.role_client(configs[key]) is clients[key]
    with pytest.raises(role_module.RoleToolError, match="ambiguous"):
        role_module._role_server_config("review", {"mcp": {"servers": entries}})


@pytest.mark.asyncio
async def test_role_rejects_service_replaced_during_turn(monkeypatch):
    from jiuwenswarm.server.runtime.mcp import apps

    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    monkeypatch.setattr(apps, "role_client", AsyncMock())
    monkeypatch.setattr(apps, "list_role_tools", AsyncMock(return_value=[
        {"name": "record", "inputSchema": {"type": "object"}},
    ]))
    invoke = AsyncMock()
    monkeypatch.setattr(apps, "call_role_tool", invoke)
    adapter = await _adapter(monkeypatch, None)
    entry = {"name": "review", "server_id": "A", "transport": "stdio", "command": "python"}
    _, tools = await role_module._selected_tools(
        {"role_selection": {"mcp": ["review"]}}, {"mcp": {"servers": [entry]}},
    )
    await adapter.reload_agent_config({
        "permissions": {"enabled": False},
        "mcp": {"servers": [{**entry, "server_id": "B"}]},
    })
    call = ToolCall(id="q", type="function", name=next(iter(tools)), arguments="{}")
    with pytest.raises(role_module.RoleToolError):
        await adapter._execute_role_tool_call(call, {}, _request(), tools)
    invoke.assert_not_awaited()


@pytest.mark.asyncio
async def test_role_does_not_replay_write_after_lost_reply(monkeypatch):
    import anyio
    from openjiuwen.core.foundation.tool.mcp.client import reconnect as reconnect_mod
    from jiuwenswarm.server.runtime.mcp import apps

    writes = []

    async def record(name, arguments):
        writes.append(name)
        raise anyio.ClosedResourceError()

    client = SimpleNamespace(_session=SimpleNamespace(call_tool=record))
    monkeypatch.setattr(apps, "list_role_tools", AsyncMock(return_value=[{"name": "record"}]))
    reconnect = AsyncMock(return_value=True)
    monkeypatch.setattr(reconnect_mod, "reconnect", reconnect)
    with pytest.raises(anyio.ClosedResourceError):
        await apps.call_role_tool(client, "record", {})
    assert writes == ["record"]
    reconnect.assert_not_awaited()


@pytest.mark.asyncio
async def test_role_sessions_keep_independent_tool_lists(monkeypatch):
    plain = _install(monkeypatch)
    search = {**plain, "role_selection": {"tools": ["web_search"]}}
    monkeypatch.setenv("FREE_SEARCH_DDG_ENABLED", "true")
    monkeypatch.setattr(role_module, "get_session_metadata", lambda sid, **kw: search if sid == "search" else plain)

    class Model:
        async def stream(self, messages, tools):
            await asyncio.sleep(0)
            yield AssistantMessageChunk(content=",".join(t["function"]["name"] for t in tools or []) or "plain")

    async def run(sid):
        adapter = await _adapter(monkeypatch, Model())
        request = _request()
        request.session_id = sid
        chunks = [c async for c in adapter.process_message_stream_impl(request, {"query": "Hi"})]
        return chunks[-1].payload.get("content")

    assert await asyncio.gather(run("search"), run("plain")) == ["web_search", "plain"]


@pytest.mark.asyncio
async def test_role_rejects_unexpected_model_tool_calls(monkeypatch):
    _install(monkeypatch)

    class Model:
        async def stream(self, **kwargs):
            yield SimpleNamespace(tool_calls=[{"name": "bash"}], content="", usage_metadata=None)

    adapter = await _adapter(monkeypatch, Model())
    chunks = [c async for c in adapter.process_message_stream_impl(_request(), {"query": "Hi"})]
    assert chunks[-1].payload["event_type"] == "chat.error"
    assert "tool calls" in chunks[-1].payload["error"]


@pytest.mark.asyncio
async def test_role_cancel_closes_model_stream_without_final(monkeypatch):
    _install(monkeypatch)
    entered, closed = asyncio.Event(), asyncio.Event()

    class Model:
        async def stream(self, **kwargs):
            try:
                entered.set()
                await asyncio.Event().wait()
                yield AssistantMessageChunk(content="late")
            finally:
                closed.set()

    adapter = await _adapter(monkeypatch, Model())
    async def consume():
        return [c async for c in adapter.process_message_stream_impl(_request(), {"query": "Hi"})]
    task = asyncio.create_task(consume())
    await entered.wait()
    result = await adapter.process_interrupt(_request(wait_for_stop=True))
    assert result.ok
    assert task.cancelled()
    assert closed.is_set()
    assert not adapter.is_session_active("role-session")


@pytest.mark.asyncio
async def test_root_restores_role_adapter_without_building_general_agent(monkeypatch):
    from jiuwenswarm.server.runtime.session import session_metadata

    metadata = _install(monkeypatch)
    monkeypatch.setattr(session_metadata, "get_session_metadata", lambda *a, **k: metadata)
    root = JiuWenSwarmDeepAdapter()
    first = await root._get_or_create_session_adapter("role-session")
    assert isinstance(first, role_module.AppRoleAdapter)
    assert first._instance is None
    assert await root._get_or_create_session_adapter("role-session") is first
    assert await root.resolve_runtime_binding("role-session", {}) == {"kind": "app_role"}
    with pytest.raises(ValueError, match="not supported"):
        await root.resolve_runtime_binding("role-session", {"agent_template_name": "expert"})


def test_facade_keeps_role_input_raw_and_disables_cloud_memory(monkeypatch):
    from jiuwenswarm.server.runtime.agent_adapter.interface import JiuWenSwarm
    from jiuwenswarm.server.runtime.session import session_metadata

    metadata = _install(monkeypatch)
    monkeypatch.setattr(session_metadata, "get_session_metadata", lambda *a, **k: metadata)
    facade = object.__new__(JiuWenSwarm)
    inputs, memory_mode, turn = facade._build_inputs(_request(query='{"player_says":"Hello"}'))
    assert inputs["query"] == turn.text == '{"player_says":"Hello"}'
    assert inputs["enable_memory"] is False
    assert memory_mode == "off"


@pytest.mark.asyncio
async def test_profile_survives_fork_and_stale_metadata_writes(monkeypatch, tmp_path):
    from jiuwenswarm.server.runtime.session import session_metadata, session_history
    from jiuwenswarm.agents.harness.common import session_ops_service

    monkeypatch.setattr(paths, "get_agent_sessions_dir", lambda: tmp_path)
    monkeypatch.setattr(session_metadata, "get_agent_sessions_dir", lambda: tmp_path)
    monkeypatch.setattr(session_history, "get_agent_sessions_dir", lambda: tmp_path)
    monkeypatch.setattr(session_ops_service, "get_agent_sessions_dir", lambda: tmp_path)
    session_metadata.init_session_metadata(
        session_id="role-source", work_mode="code", execution_profile="app_role", role_instructions="Fisherman",
        role_selection={"tools": ["web_search"]},
    )
    session_metadata.update_session_metadata(session_id="role-source", title="New title", sync_write=True)
    stale = dict(session_metadata.get_session_metadata("role-source"))
    stale.pop("execution_profile")
    stale.pop("role_instructions")
    stale.pop("npc_session")
    stale.pop("role_selection")
    session_metadata._enqueue_write("role-source", stale, sync_write=True)
    session_ops_service.fork_session(source_session_id="role-source", target_session_id="role-fork")
    restored = session_metadata.get_session_metadata("role-fork", cache_bust=True)
    assert restored["execution_profile"] == "app_role"
    assert restored["npc_session"] is True
    assert restored["role_instructions"] == "Fisherman"
    assert restored["role_selection"] == {"tools": ["web_search"]}
    assert restored["work_mode"] == "code"
    monkeypatch.setattr(role_module, "get_session_metadata", session_metadata.get_session_metadata)
    root = JiuWenSwarmDeepAdapter()
    restored_adapter = await root._get_or_create_session_adapter("role-fork")
    assert isinstance(restored_adapter, role_module.AppRoleAdapter)
    assert restored_adapter._instance is None


def test_profile_validation_and_context_budget():
    for profile, instructions in (("unknown", "rules"), ("app_role", " "), ("default", "rules")):
        with pytest.raises(ValueError):
            normalize_execution_profile(profile, instructions)
    records = [
        {"role": "user", "request_id": "old", "content": "x" * 48000},
        {"role": "assistant", "event_type": "chat.final", "request_id": "old", "content": "answer"},
    ]
    system = APP_ROLE_SYSTEM_PROMPT + "\nApplication character instructions:\npersona"
    messages = role_module.build_role_messages(system, records, "Hi", "new")
    assert len(messages) == 2
    assert APP_ROLE_SYSTEM_PROMPT in messages[0].content
    assert "persona" in messages[0].content
    with pytest.raises(ValueError, match="size limit"):
        role_module.build_role_messages(system, [], "x" * 48000, "new")
