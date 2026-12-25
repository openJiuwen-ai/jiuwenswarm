# -*- coding: utf-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from jiuwenswarm.common import mcp_config as mcp
from jiuwenswarm.server.runtime.skill_turbo import environment, tools_loader


@pytest.mark.asyncio
async def test_request_tools_follow_lazy_registration_only_for_own_request(monkeypatch):
    opener = SimpleNamespace(name="open_pptx", id="office-claw-request-a.office-claw.open_pptx")
    editor = SimpleNamespace(name="read_slide", id="office-claw-request-a.office-claw.read_slide")
    tool = SimpleNamespace(card=editor, invoke=AsyncMock(return_value="slide"))
    before = mcp.OfficeClawMcpRegistration("a", (opener.id,), (opener.name,), session_id="deck-session")
    after = mcp.OfficeClawMcpRegistration(
        "a", (opener.id, editor.id), (opener.name, editor.name), (tool,), session_id=before.session_id,
    )
    monkeypatch.setattr(mcp, "_live_request_scoped_mcp_registrations_by_session", {})
    monkeypatch.setattr(tools_loader, "load_all", AsyncMock(return_value=[]))
    monkeypatch.setattr(tools_loader, "load_send_file_tools", lambda ctx: [])
    instances = {}
    monkeypatch.setattr(environment.Runner.resource_mgr, "get_tool", instances.get)
    visible = {opener.name: opener}
    config = {"tool_cards": [opener], "lookup_tool_card": visible.get}
    env = environment.SkillTurboEnvironment(config)
    monkeypatch.setattr(environment.SkillTurboEnvironment, "_export_tool_info", lambda self: None)
    mcp.publish_request_scoped_mcp_registration(before)
    await env.register_tools(env.build_tool_loader_context(session_id=before.session_id, request_id="a"))
    assert not env.has_tool(editor.name)
    assert mcp.replace_request_scoped_mcp_registration(before, after)
    assert not env.has_tool(editor.name)
    visible[editor.name] = editor
    assert env.get_tool_function(editor.name) is None
    assert not env.has_tool(editor.name)
    instances[editor.id] = SimpleNamespace(card=editor)
    assert not env.has_tool(editor.name)
    instances[editor.id] = tool
    assert env.has_tool(editor.name)
    assert editor.name not in env.tool_names
    assert editor.name not in {item["name"] for item in env.get_tool_info_list()}
    assert await env.get_tool_function(editor.name)(slideIndex=0) == "slide"
    tool.invoke.assert_awaited_once_with({"slideIndex": 0})
    export = environment.SkillTurboEnvironment(config)
    await export.register_tools(export.build_tool_loader_context(session_id=before.session_id, request_id="a"))
    assert export.has_tool(editor.name)
    assert await export.get_tool_function(editor.name)(slideIndex=1) == "slide"
    other = mcp.OfficeClawMcpRegistration("b", after.tool_ids, after.tool_names, (tool,), session_id=before.session_id)
    assert mcp.replace_request_scoped_mcp_registration(after, other)
    assert not env.has_tool(editor.name)
    assert env.get_tool_function(editor.name) is None
