import ast
import asyncio
import json
import logging
from copy import deepcopy
from pathlib import Path

import pytest

from jiuwenswarm.common.e2a.constants import E2A_WIRE_SERVER_PUSH_KEY
from jiuwenswarm.common.e2a.wire_codec import (
    encode_agent_chunk_for_wire,
    encode_agent_response_for_wire,
    parse_agent_server_wire_chunk,
)
from jiuwenswarm.common.schema.agent import (
    AgentRequest,
    AgentResponse,
    AgentResponseChunk,
)
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.server import agent_ws_server
from jiuwenswarm.server import ws_send
from jiuwenswarm.server.gateway_push.wire import build_server_push_wire


class FakeWebSocket:
    def __init__(self) -> None:
        self.sent: list[str] = []

    async def send(self, payload: str) -> None:
        self.sent.append(payload)


def _tool_result_wire(tool_name, raw_output, result="网页预览", **fields):
    payload = {
        "event_type": "chat.tool_result", "tool_name": tool_name,
        "tool_call_id": "call-nvd", "result": result,
        "raw_output": raw_output, "success": True, **fields,
    }
    wire = encode_agent_chunk_for_wire(
        AgentResponseChunk(
            request_id="r-nvd", channel_id="officeclaw", payload=payload,
            is_complete=False, agent_ref={"mode": "team", "id": "team-1"},
        ), response_id="r-nvd", sequence=88,
    )
    wire["session_id"] = "session-nvd"
    wire["metadata"] = {E2A_WIRE_SERVER_PUSH_KEY: True}
    return wire


@pytest.mark.asyncio
@pytest.mark.parametrize("tool_name", ["fetch_webpage", "mcp_fetch_webpage"])
async def test_large_fetch_result_continues_without_mutating_source(monkeypatch, tool_name):
    monkeypatch.setattr(ws_send, "AGENT_WS_SEND_BUDGET_BYTES", 2048)
    raw = [{"url": "https://services.nvd.nist.gov/rest/json/cves/2.0", "content": "CVE" * 3000}]
    source = _tool_result_wire(tool_name, raw)
    before = deepcopy(source)
    shared_raw = source["body"]["delta"]["raw_output"]
    ws = FakeWebSocket()

    assert await ws_send.send_wire_payload(ws, source) is True

    sent = json.loads(ws.sent[0])
    chunk = parse_agent_server_wire_chunk(sent)
    assert chunk.payload["event_type"] == "chat.tool_result"
    assert chunk.payload["tool_call_id"] == "call-nvd"
    assert chunk.payload["success"] is True
    assert chunk.payload["result_truncated"] is True
    assert chunk.payload["raw_output_omitted"] is True
    assert "raw_output" not in chunk.payload
    assert "展示已截断" in chunk.payload["result"]
    assert chunk.is_complete is False
    for key in ("request_id", "response_id", "sequence", "agent_ref", "session_id", "metadata"):
        assert sent[key] == source[key]
    assert len(ws.sent[0].encode("utf-8")) <= 2048
    assert source == before
    assert source["body"]["delta"]["raw_output"] is shared_raw


@pytest.mark.asyncio
async def test_large_fetch_display_fits_with_unicode_and_json_escaping(monkeypatch):
    monkeypatch.setattr(ws_send, "AGENT_WS_SEND_BUDGET_BYTES", 2048)
    text = '漏洞"\\\n' * 3000
    source = _tool_result_wire("fetch_webpage", [], result=text, display=text)
    ws = FakeWebSocket()

    assert await ws_send.send_wire_payload(ws, source) is True

    payload = parse_agent_server_wire_chunk(json.loads(ws.sent[0])).payload
    assert payload["result"].endswith("【展示已截断】工具结果过大，客户端未收到完整原始数据。")
    assert "display" not in payload
    assert len(ws.sent[0].encode("utf-8")) <= 2048


@pytest.mark.asyncio
@pytest.mark.parametrize("tool_name", ["deepresearch_execute", "deepresearch_stream"])
@pytest.mark.parametrize("kind", ["completed", "error", "cancelled", "interaction"])
async def test_large_research_preserves_terminal_envelope(monkeypatch, kind, tool_name):
    monkeypatch.setattr(ws_send, "AGENT_WS_SEND_BUDGET_BYTES", 4096)
    controls = {
        "schema_version": "openjiuwen.deepresearch.execute.v1", "kind": kind,
        "status": "interrupted" if kind == "interaction" else kind,
        "error_code": "upstream_error", "error": "真实错误", "returncode": 1,
        "workflow_llm_token_usage": {"total_tokens": 123},
        "prepared_brief_report": {"report_path": "brief.md"},
    }
    source = _tool_result_wire(tool_name, {**controls, "content": "正文" * 5000}, success=kind != "error")
    before = deepcopy(source)
    ws = FakeWebSocket()

    assert await ws_send.send_wire_payload(ws, source) is True

    payload = parse_agent_server_wire_chunk(json.loads(ws.sent[0])).payload
    assert payload["raw_output"] == controls
    assert payload["raw_output_truncated"] is True
    assert "raw_output_omitted" not in payload
    assert payload["success"] is (kind != "error")
    assert len(ws.sent[0].encode("utf-8")) <= 4096
    assert source == before


@pytest.mark.asyncio
async def test_unknown_tool_and_required_data_still_fail(monkeypatch):
    monkeypatch.setattr(ws_send, "AGENT_WS_SEND_BUDGET_BYTES", 2048)
    for tool, raw in [
        ("custom_tool", {"content": "x" * 5000}),
        ("deepresearch_execute", {"unknown_schema": "x" * 5000}),
        ("deepresearch_execute", {"schema_version": "future.v2", "kind": "completed", "content": "x" * 5000}),
        ("deepresearch_execute", {"kind": "completed", "prepared_brief_report": "x" * 5000}),
    ]:
        ws = FakeWebSocket()
        assert await ws_send.send_wire_payload(ws, _tool_result_wire(tool, raw)) is False
        chunk = parse_agent_server_wire_chunk(json.loads(ws.sent[0]))
        assert chunk.payload["code"] == "response_too_large"
        assert chunk.is_complete is True


@pytest.mark.asyncio
async def test_tool_result_exact_budget_is_unchanged(monkeypatch):
    source = _tool_result_wire("fetch_webpage", [{"content": "完整"}])
    size = len(json.dumps(source, ensure_ascii=False).encode("utf-8"))
    monkeypatch.setattr(ws_send, "AGENT_WS_SEND_BUDGET_BYTES", size)
    ws = FakeWebSocket()
    assert await ws_send.send_wire_payload(ws, source) is True
    assert json.loads(ws.sent[0]) == source


@pytest.mark.asyncio
async def test_send_wire_payload_sends_small_wire_unchanged(monkeypatch):
    monkeypatch.setattr(ws_send, "AGENT_WS_SEND_BUDGET_BYTES", 1024)
    ws = FakeWebSocket()
    wire = {"request_id": "r1", "body": {"result": "ok"}}

    assert await ws_send.send_wire_payload(ws, wire) is True
    assert json.loads(ws.sent[0]) == wire


@pytest.mark.asyncio
async def test_send_wire_payload_counts_utf8_bytes(monkeypatch):
    wire = {"request_id": "r1", "body": {"result": "你" * 400}}
    character_size = len(json.dumps(wire, ensure_ascii=False))
    byte_size = len(json.dumps(wire, ensure_ascii=False).encode("utf-8"))
    monkeypatch.setattr(ws_send, "AGENT_WS_SEND_BUDGET_BYTES", 1200)
    ws = FakeWebSocket()

    assert character_size < 1200 < byte_size
    assert await ws_send.send_wire_payload(ws, wire) is False
    assert len(ws.sent[0].encode("utf-8")) <= 1200


@pytest.mark.asyncio
async def test_oversized_unary_sends_e2a_error(monkeypatch):
    monkeypatch.setattr(ws_send, "AGENT_WS_SEND_BUDGET_BYTES", 2048)
    source = encode_agent_response_for_wire(
        AgentResponse(
            request_id="r-unary",
            channel_id="web",
            ok=True,
            payload={"content": "x" * 4096},
            agent_ref={"mode": "code", "id": "default"},
        ),
        response_id="r-unary",
    )
    source["session_id"] = "session-1"
    ws = FakeWebSocket()

    assert await ws_send.send_wire_payload(ws, source) is False

    fallback = json.loads(ws.sent[0])
    assert fallback["response_kind"] == "e2a.error"
    assert fallback["request_id"] == "r-unary"
    assert fallback["session_id"] == "session-1"
    assert fallback["agent_ref"] == {"mode": "code", "id": "default"}
    assert fallback["body"]["details"]["code"] == "response_too_large"
    assert fallback["body"]["details"]["actual_bytes"] > 2048
    assert fallback["body"]["details"]["max_bytes"] == 2048
    assert len(ws.sent[0].encode("utf-8")) <= 2048


@pytest.mark.asyncio
async def test_oversized_stream_sends_final_error_chunk(monkeypatch):
    monkeypatch.setattr(ws_send, "AGENT_WS_SEND_BUDGET_BYTES", 2048)
    source = encode_agent_chunk_for_wire(
        AgentResponseChunk(
            request_id="r-stream",
            channel_id="web",
            payload={"event_type": "chat.tool_result", "result": "x" * 4096},
            is_complete=False,
            agent_ref={"mode": "team", "id": "team-1"},
        ),
        response_id="r-stream",
        sequence=7,
    )
    ws = FakeWebSocket()

    assert await ws_send.send_wire_payload(ws, source) is False

    raw_fallback = json.loads(ws.sent[0])
    fallback = parse_agent_server_wire_chunk(raw_fallback)
    assert raw_fallback["sequence"] == 7
    assert raw_fallback["agent_ref"] == {"mode": "team", "id": "team-1"}
    assert fallback.is_complete is True
    assert fallback.payload["event_type"] == "chat.error"
    assert fallback.payload["code"] == "response_too_large"
    assert len(ws.sent[0].encode("utf-8")) <= 2048


@pytest.mark.asyncio
async def test_oversized_server_push_preserves_push_marker(monkeypatch):
    monkeypatch.setattr(ws_send, "AGENT_WS_SEND_BUDGET_BYTES", 2048)
    source = build_server_push_wire(
        {
            "request_id": "push-1",
            "channel_id": "web",
            "session_id": "session-push",
            "payload": {"result": "x" * 4096},
        }
    )
    ws = FakeWebSocket()

    assert await ws_send.send_wire_payload(ws, source) is False

    fallback = json.loads(ws.sent[0])
    assert fallback["metadata"][E2A_WIRE_SERVER_PUSH_KEY] is True
    assert fallback["session_id"] == "session-push"
    assert len(ws.sent[0].encode("utf-8")) <= 2048


@pytest.mark.asyncio
async def test_stream_stops_after_oversized_chunk_is_replaced(monkeypatch):
    class FakeAgent:
        async def process_message_stream(self, request):
            for index in range(2):
                yield AgentResponseChunk(
                    request_id=request.request_id,
                    channel_id=request.channel_id,
                    payload={"content": str(index)},
                    is_complete=False,
                )

    server = agent_ws_server.AgentWebSocketServer.__new__(
        agent_ws_server.AgentWebSocketServer
    )
    server._session_stream_tasks = {}
    from jiuwenswarm.server.handlers import _default as default_path

    monkeypatch.setattr(default_path, "_is_stateless_method_request", lambda request: True)

    class ForegroundManager:
        def __init__(self):
            self.events = []

        async def begin_foreground_chat(self):
            self.events.append("begin")

        async def end_foreground_chat(self):
            self.events.append("end")

    foreground_manager = ForegroundManager()
    server._agent_manager = foreground_manager

    async def get_agent(channel_id):
        return FakeAgent()

    async def no_plan_exit_check(request, agent):
        return None

    send_count = 0

    async def replace_with_oversized_error(ws, wire):
        nonlocal send_count
        send_count += 1
        return False

    monkeypatch.setattr(default_path, "_get_stateless_agent",
                        lambda _ctx, channel_id: get_agent(channel_id))
    monkeypatch.setattr(default_path, "_check_post_process_plan_exit",
                        lambda _ctx, request, agent: no_plan_exit_check(request, agent))
    monkeypatch.setattr(
        "jiuwenswarm.server.transports.sink.send_wire_payload",
        replace_with_oversized_error,
    )
    request = AgentRequest(
        request_id="stream-too-large",
        channel_id="web",
        session_id="session-1",
        req_method=ReqMethod.CHAT_SEND,
        params={},
        is_stream=True,
    )

    from jiuwenswarm.server.context import AgentServerServices, RequestContext
    from jiuwenswarm.server.transports.sink import WSSink

    _ws = FakeWebSocket()
    ctx = RequestContext(
        request=request,
        sink=WSSink(_ws, asyncio.Lock()),
        connection_id=str(id(_ws)),
        services=AgentServerServices(server),
    )
    await default_path._handle_stream(ctx, request)

    assert send_count == 1
    assert foreground_manager.events == ["begin", "end"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("event_type", "is_complete"),
    [("chat.error", False), ("chat.error", True), ("execution.error", False)],
)
async def test_outbound_error_frame_logs_complete_error(
    caplog, monkeypatch, event_type, is_complete
):
    monkeypatch.setattr(ws_send, "AGENT_WS_SEND_BUDGET_BYTES", 64 * 1024)
    long_error = "模型调用失败：" + "详细原因" * 800
    wire = encode_agent_chunk_for_wire(
        AgentResponseChunk(
            request_id="r-error",
            channel_id="officeclaw",
            payload={
                "event_type": event_type,
                "error": long_error,
                "code": "model_rate_limited",
            },
            is_complete=is_complete,
        ),
        response_id="r-error",
        sequence=3,
    )
    wire["session_id"] = "session-error"
    ws = FakeWebSocket()

    with caplog.at_level(logging.ERROR, logger=ws_send.logger.name):
        assert await ws_send.send_wire_payload(ws, wire) is True

    records = [
        record for record in caplog.records
        if "outbound error frame" in record.getMessage()
    ]
    assert len(records) == 1
    message = records[0].getMessage()
    assert long_error in message
    assert "model_rate_limited" in message
    assert "r-error" in message
    assert "session-error" in message


@pytest.mark.asyncio
async def test_outbound_unary_error_logs_complete_payload(caplog, monkeypatch):
    monkeypatch.setattr(ws_send, "AGENT_WS_SEND_BUDGET_BYTES", 64 * 1024)
    long_error = "上游错误：" + "x" * 1500
    wire = encode_agent_response_for_wire(
        AgentResponse(
            request_id="r-unary-error",
            channel_id="officeclaw",
            ok=False,
            payload={"error": long_error, "code": "model_auth_failed"},
        ),
        response_id="r-unary-error",
    )
    ws = FakeWebSocket()

    with caplog.at_level(logging.ERROR, logger=ws_send.logger.name):
        assert await ws_send.send_wire_payload(ws, wire) is True

    records = [
        record for record in caplog.records
        if "outbound error frame" in record.getMessage()
    ]
    assert len(records) == 1
    message = records[0].getMessage()
    assert long_error in message
    assert "model_auth_failed" in message


@pytest.mark.asyncio
async def test_outbound_normal_frame_does_not_log_error(caplog, monkeypatch):
    monkeypatch.setattr(ws_send, "AGENT_WS_SEND_BUDGET_BYTES", 4096)
    wire = encode_agent_chunk_for_wire(
        AgentResponseChunk(
            request_id="r-normal",
            channel_id="officeclaw",
            payload={"event_type": "chat.delta", "content": "hi"},
            is_complete=False,
        ),
        response_id="r-normal",
        sequence=1,
    )
    ws = FakeWebSocket()

    with caplog.at_level(logging.ERROR, logger=ws_send.logger.name):
        assert await ws_send.send_wire_payload(ws, wire) is True

    assert not [
        record for record in caplog.records
        if "outbound error frame" in record.getMessage()
    ]


def test_agent_ws_server_has_no_direct_websocket_send_calls():
    path = Path(agent_ws_server.__file__)
    tree = ast.parse(path.read_text(encoding="utf-8"))
    direct_sends = [
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "send"
    ]

    assert direct_sends == []
