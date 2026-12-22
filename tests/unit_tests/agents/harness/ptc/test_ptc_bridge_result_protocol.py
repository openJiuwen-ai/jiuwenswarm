# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""PTC Bridge result protocol tests (no native V8 extension required)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from mcp.types import CallToolResult, TextContent
from openjiuwen.core.foundation.tool import McpToolResult

from jiuwenswarm.agents.harness.ptc.bridge import PTCSubCallBridge, _unwrap_tool_result
from jiuwenswarm.agents.harness.ptc.runtime.base import PTCSubCallError


MCP_TOOL = "mcp_ptc_bench_sim_grocery_api__get_store_inventory"


def test_mcp_result_envelope_projects_json_business_value() -> None:
    raw = {"result": '{"store_id":"store_1","inventory":[{"item_name":"milk"}]}' }

    assert _unwrap_tool_result(raw, tool_name=MCP_TOOL) == {
        "store_id": "store_1",
        "inventory": [{"item_name": "milk"}],
    }


def test_mcp_structured_content_wins_over_transport_content() -> None:
    raw = {
        "isError": False,
        "content": [{"type": "text", "text": "display fallback"}],
        "structuredContent": {"items": ["milk", "bread"]},
        "_meta": {"request_id": "transport-only"},
    }

    assert _unwrap_tool_result(raw, tool_name=MCP_TOOL) == {"items": ["milk", "bread"]}


def test_mcp_content_blocks_project_text_and_json() -> None:
    raw = {
        "content": [{"type": "text", "text": '{"ok":true,"count":2}'}],
        "isError": False,
    }

    assert _unwrap_tool_result(raw, tool_name=MCP_TOOL) == {"ok": True, "count": 2}


def test_mcp_tooloutput_data_is_normalized_but_regular_tool_shape_is_preserved() -> None:
    mcp_output = SimpleNamespace(
        success=True,
        data={"result": '{"value": 7}'},
        error=None,
    )
    ordinary_output = SimpleNamespace(success=True, data={"result": "business-field"}, error=None)

    assert _unwrap_tool_result(mcp_output, tool_name=MCP_TOOL) == {"value": 7}
    assert _unwrap_tool_result(ordinary_output, tool_name="read_file") == {"result": "business-field"}


def test_agentcore_mcp_tool_result_is_projected_at_bridge_boundary() -> None:
    raw = McpToolResult(data={"result": '{"value": 9}'})

    assert _unwrap_tool_result(raw, tool_name=MCP_TOOL) == {"value": 9}


def test_mcp_nested_business_result_field_is_not_unwrapped_twice() -> None:
    raw = {"result": {"result": "business-field"}}

    assert _unwrap_tool_result(raw, tool_name=MCP_TOOL) == {"result": "business-field"}


def test_local_mcp_named_tools_keep_business_json_shapes() -> None:
    raw_text = '{"exit_code":0,"stdout":"ok","stderr":""}'
    raw_mapping = {"result": "business-field", "url": "https://example.test"}

    assert _unwrap_tool_result(raw_text, tool_name="mcp_exec_command") == raw_text
    assert _unwrap_tool_result(raw_mapping, tool_name="mcp_fetch_webpage") == raw_mapping


def test_mcp_call_tool_result_object_projects_structured_content() -> None:
    raw = SimpleNamespace(
        isError=False,
        structuredContent={"items": ["milk"]},
        content=[{"type": "text", "text": "display fallback"}],
    )

    assert _unwrap_tool_result(raw, tool_name=MCP_TOOL) == {"items": ["milk"]}


def test_mcp_sdk_call_tool_result_text_is_decoded() -> None:
    raw = CallToolResult(content=[TextContent(type="text", text='{"ok":true}')])

    assert _unwrap_tool_result(raw, tool_name=MCP_TOOL) == {"ok": True}


def test_mcp_error_envelope_becomes_ptc_subcall_error() -> None:
    with pytest.raises(PTCSubCallError, match="upstream failed"):
        _unwrap_tool_result(
            {"isError": True, "content": [{"type": "text", "text": "upstream failed"}]},
            tool_name=MCP_TOOL,
        )


@pytest.mark.asyncio
async def test_bridge_returns_business_value_to_executor() -> None:
    async def executor(_tool_name: str, _args: dict[str, object]) -> object:
        return SimpleNamespace(
            success=True,
            data={"result": '{"store_id":"store_2"}'},
            error=None,
        )

    bridge = PTCSubCallBridge(
        run_id="run-1",
        description="normalize MCP result",
        parent_tool_call_id="call-1",
        allowed_tool_names=(MCP_TOOL,),
        executor=executor,
    )

    assert await bridge.invoke_tool(MCP_TOOL, {"store_id": "store_2"}) == {"store_id": "store_2"}
