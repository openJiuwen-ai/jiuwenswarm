# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""RC-3 回归：stream 末尾合成 chat.final 必须聚合本轮已可见的 delta 文本。

协议契约依赖"answer chunk 会把整段回复作为 chat.final 重发"；当终态 answer
被解析层丢弃（输出为空/纯空白）或以 chunked 形式降级为 delta 时，该轮没有
真实终态 final，旧实现合成的兜底 final content 恒为空串——客户端从 final
读到"成功但无内容"。修复后合成 final 携带本轮已渲染（未被 output_suppressed）
的 delta 拼接文本。
"""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter

pytestmark = pytest.mark.asyncio


def _adapter_ready(monkeypatch: pytest.MonkeyPatch) -> JiuWenSwarmDeepAdapter:
    adapter = JiuWenSwarmDeepAdapter()
    adapter._instance = SimpleNamespace(  # pylint: disable=protected-access
        get_context_usage=lambda **_kwargs: {},
    )
    adapter._is_session_scoped_adapter = True  # pylint: disable=protected-access
    monkeypatch.setattr(adapter, "_has_valid_model_config", lambda _model_name="": True)
    monkeypatch.setattr(adapter, "_bind_runtime_cron_context", lambda **_kwargs: None)
    monkeypatch.setattr(adapter, "_reset_runtime_cron_context", lambda _tokens: None)
    monkeypatch.setattr(adapter, "_resolve_model_for_request", lambda _request: None)
    monkeypatch.setattr(
        adapter,
        "_apply_model_to_react_agent",
        lambda _model, **_kwargs: None,
    )
    monkeypatch.setattr(adapter, "_mark_session_active", lambda _session_id: None)
    monkeypatch.setattr(adapter, "_register_session_agent_task", lambda _session_id: None)
    monkeypatch.setattr(adapter, "_unregister_session_agent_task", lambda _session_id: None)
    monkeypatch.setattr(adapter, "_unmark_session_active", lambda _session_id, **_kwargs: None)

    async def _noop_update_runtime_config(_runtime_config):
        return None

    monkeypatch.setattr(adapter, "_update_runtime_config", _noop_update_runtime_config)

    from openjiuwen.harness import observability as harness_observability
    from jiuwenswarm.agents.harness import agent_observability as swarm_agent_observability

    monkeypatch.setattr(
        harness_observability,
        "open_agent_run_span",
        lambda **_kwargs: None,
    )
    monkeypatch.setattr(
        harness_observability,
        "close_agent_run_span",
        lambda _handle, **_kwargs: None,
    )
    monkeypatch.setattr(
        swarm_agent_observability,
        "sync_agent_observability",
        lambda **_kwargs: None,
    )
    return adapter


class _FakeInteractionStream:
    """Yields the given chunks, then ends."""

    def __init__(self, chunks: list) -> None:
        self._chunks = chunks

    def __aiter__(self):
        return self._gen()

    async def _gen(self):
        for chunk in self._chunks:
            yield chunk

    async def close(self, *, abort_active_round: bool = False) -> None:
        return None


def _install_stream(adapter: JiuWenSwarmDeepAdapter, chunks: list) -> None:
    adapter._instance.attach_output = AsyncMock(  # pylint: disable=protected-access
        return_value=_FakeInteractionStream(chunks)
    )
    adapter._instance.send_input = AsyncMock()  # pylint: disable=protected-access


def _chat_request() -> AgentRequest:
    return AgentRequest(
        request_id="req-stream-end-final",
        channel_id="web",
        session_id="sess-stream-end-final",
        params={"query": "你好", "mode": "agent"},
        is_stream=True,
    )


def _usage_chunk(output_tokens: int = 2) -> SimpleNamespace:
    return SimpleNamespace(
        type="llm_usage",
        payload={"usage_metadata": {
            "input_tokens": 10,
            "output_tokens": output_tokens,
            "total_tokens": 10 + output_tokens,
        }},
    )


async def test_native_usage_publishes_model_bound_before_later_adapter_changes(monkeypatch):
    from jiuwenswarm.extensions_v2.event_types import context_usage

    adapter = _adapter_ready(monkeypatch)
    model = SimpleNamespace(
        model_config=SimpleNamespace(model_name="bound-model"),
        model_client_config={"client_provider": "OpenAI", "api_key": "discard-secret"},
    )
    monkeypatch.setattr(adapter, "_resolve_model_for_request", lambda request: model)
    monkeypatch.setattr(
        adapter, "_mark_session_active",
        lambda session_id: setattr(model.model_config, "model_name", "later-change"),
    )
    observed = []

    def publish(update, **kwargs):
        observed.append(kwargs["model_info"])

    monkeypatch.setattr(context_usage, "notify_context_usage", publish)
    await _run_stream(adapter, [_usage_chunk()])
    assert observed == [{
        "selection": None, "model_name": "bound-model", "provider": "OpenAI",
        "source": "runtime", "activated": True,
    }]


async def _run_stream(adapter, chunks: list) -> list[dict]:
    _install_stream(adapter, chunks)
    events = [
        chunk.payload
        async for chunk in adapter.process_message_stream_impl(
            _chat_request(), {"query": "你好"},
        )
        if isinstance(chunk.payload, dict)
    ]
    return events


async def test_native_model_binding_supplies_history_context_and_releases_scope(monkeypatch, tmp_path):
    import jiuwenswarm.server.runtime.agent_adapter.interface_deep as deep_module
    from jiuwenswarm.extensions_v2.event_types import context_usage
    from jiuwenswarm.server.runtime.session.history_context import bound_history_context

    adapter = _adapter_ready(monkeypatch)
    adapter._instance._react_agent = SimpleNamespace(_config=None, set_llm=lambda model: None)
    adapter._project_dir = str(tmp_path)
    model = SimpleNamespace(model_config=SimpleNamespace(model_name="applied-native-model"),
                            model_client_config={"client_provider": "OpenAI"})
    monkeypatch.setattr(adapter, "_resolve_model_for_request", lambda request: model)
    monkeypatch.setattr(adapter, "_apply_model_to_react_agent",
                        JiuWenSwarmDeepAdapter._apply_model_to_react_agent.__get__(adapter))
    monkeypatch.setattr(deep_module, "get_cwd", lambda: str(tmp_path / "src"))
    monkeypatch.setattr(deep_module, "get_project_root", lambda: str(tmp_path))
    (tmp_path / "src").mkdir()
    async def bind_workspace(config):
        adapter._seed_runtime_cwd(str(tmp_path / "src"), workspace=str(tmp_path), session_id="sess-stream-end-final")
    monkeypatch.setattr(adapter, "_update_runtime_config", bind_workspace)
    seen = []
    monkeypatch.setattr(context_usage, "notify_context_usage",
                        lambda update, **kwargs: seen.append(bound_history_context(update.session_id)))
    await _run_stream(adapter, [_usage_chunk()])
    context = seen[0]
    assert context.cwd == str(tmp_path / "src") and context.metadata["project_root"] == str(tmp_path)
    assert context.metadata["session_model_info"]["model_name"] == "applied-native-model"
    assert context.metadata["session_model_info"]["source"] == "runtime"
    assert bound_history_context("sess-stream-end-final") is None


@pytest.mark.parametrize("marker", [
    {"session_id": "foreign-session"}, {"depth": 1}, {"parent_invocation_id": "parent"},
    {"member_name": "member"}, {"team_id": "team"},
])
async def test_native_usage_captures_structured_context_before_notification(monkeypatch, marker):
    from jiuwenswarm.extensions_v2.event_types import context_usage

    adapter = _adapter_ready(monkeypatch)
    raw = {
        "event_type": "context.usage", "session_id": "sess-stream-end-final",
        "request_id": "model-call-1", "timestamp": "2026-10-28T01:00:00Z",
        "phase": "post_call", "context_window": {"input_tokens": 120, "limit_tokens": 1000},
        "parts": {"messages": {"category": "messages", "tokens": 90}},
        "measurement": {"estimated": False, "total_source": "provider_usage"},
    }
    observed = []
    monkeypatch.setattr(context_usage, "notify_context_usage", lambda update, **kwargs: observed.append(kwargs))
    other = {**raw, **marker, "request_id": "excluded-window",
             "context_window": {"input_tokens": 987, "limit_tokens": 1000}}
    events = await _run_stream(adapter, [
        SimpleNamespace(type="context.usage", payload=raw),
        SimpleNamespace(type="context.usage", payload=other),
        _usage_chunk(),
    ])
    assert observed[0]["context_usage"]["context_window"]["input_tokens"] == 120
    assert observed[0]["context_usage"]["request_id"] == "model-call-1"
    assert observed[0]["context_usage"]["measurement"]["estimated"] is False
    raw["context_window"]["input_tokens"] = 999
    assert observed[0]["context_usage"]["context_window"]["input_tokens"] == 120
    assert any(item.get("event_type") == "chat.usage_summary" for item in events)


@pytest.mark.parametrize("input_tokens", [0, 10])
async def test_native_summary_cache_field_presence_follows_reported_input(monkeypatch, input_tokens):
    from jiuwenswarm.extensions_v2.event_types import context_usage

    adapter = _adapter_ready(monkeypatch)
    monkeypatch.setattr(context_usage, "notify_context_usage", lambda update, **kwargs: None)
    usage = _usage_chunk(output_tokens=20)
    usage.payload["usage_metadata"].update({"input_tokens": input_tokens, "total_tokens": input_tokens + 20})
    events = await _run_stream(adapter, [usage])
    summary = next(item["usage"] for item in events if item.get("event_type") == "chat.usage_summary")
    assert ("cache_tokens" in summary) is (input_tokens > 0)
    if input_tokens > 0:
        assert summary["cache_tokens"] == 0


@pytest.mark.parametrize("streaming", [False, True])
async def test_native_session_start_waits_for_binding_and_precedes_agent_input(monkeypatch, streaming):
    from jiuwenswarm.extensions_v2 import assembly
    from jiuwenswarm.server.runtime.agent_adapter import interface_deep as deep
    from jiuwenswarm.server.runtime.session.model_selection_store import SESSION_MODEL_INFO_KEY

    adapter = _adapter_ready(monkeypatch)
    adapter._project_dir = "D:/trusted-project"  # pylint: disable=protected-access
    trace, observed = [], []
    bound = {"cwd": "D:/before-binding"}
    model = SimpleNamespace(model_config=SimpleNamespace(model_name="bound-model"),
                            model_client_config={"client_provider": "OpenAI", "api_key": "not-public"})
    monkeypatch.setattr(adapter, "_resolve_model_for_request", lambda request: model)
    monkeypatch.setattr(adapter, "_mark_session_active",
                        lambda session_id: setattr(model.model_config, "model_name", "later-change"))
    monkeypatch.setattr(deep, "get_cwd", lambda: bound["cwd"])
    monkeypatch.setattr(deep, "get_project_root", lambda: "D:/trusted-project")

    async def bind(runtime_config):
        bound["cwd"] = "D:/trusted-project/src"
        trace.append("bound")

    async def started(context, **kwargs):
        observed.append((context, kwargs))
        trace.append("start")
        await asyncio.sleep(0)
        trace.append("start-return")
        return ()

    async def send(inputs):
        trace.append("agent-input")

    monkeypatch.setattr(adapter, "_update_runtime_config", bind)
    monkeypatch.setattr(assembly, "get_extension_manager", lambda: SimpleNamespace(ensure_session_started=started))
    _install_stream(adapter, [SimpleNamespace(type="llm_output", payload={"content": "reply"})])
    adapter._instance.send_input = AsyncMock(side_effect=send)  # pylint: disable=protected-access
    request = _chat_request()
    request.req_method = ReqMethod.CHAT_SEND
    request.is_stream = streaming
    if streaming:
        async for _ in adapter.process_message_stream_impl(request, {"query": "hello"}):
            pass
    else:
        result = await adapter.process_message_impl(request, {"query": "hello"})
        assert result.ok
    assert trace == ["bound", "start", "start-return", "agent-input"]
    context, facts = observed[0]
    assert context.cwd == "D:/trusted-project/src" and context.metadata["project_root"] == "D:/trusted-project"
    assert context.metadata[SESSION_MODEL_INFO_KEY]["model_name"] == "bound-model"
    assert "not-public" not in str(context.metadata)
    assert facts == {"request_id": request.request_id, "channel_id": "web", "is_interactive": True,
                     "surface": "desktop"}


async def test_control_request_does_not_enter_native_start_gate(monkeypatch):
    from jiuwenswarm.extensions_v2 import assembly

    def unexpected():
        pytest.fail("control requests must not initialize input extensions")

    monkeypatch.setattr(assembly, "get_extension_manager", unexpected)
    request = _chat_request()
    request.req_method = ReqMethod.HISTORY_GET
    adapter = _adapter_ready(monkeypatch)
    await adapter._ensure_extension_session_started(request, {}, None)  # pylint: disable=protected-access



async def test_dropped_empty_answer_synthesizes_final_with_delta_text(monkeypatch):
    """answer 输出为空被解析层丢弃：合成 final 携带 delta 拼接文本，而非空串。"""
    adapter = _adapter_ready(monkeypatch)
    events = await _run_stream(adapter, [
        SimpleNamespace(type="llm_output", payload={"content": "好的"}),
        SimpleNamespace(type="llm_output", payload={"content": "，没问题"}),
        _usage_chunk(),
        # answer 自身 output 为空 → parse_stream_chunk 返回 None，整块丢弃
        SimpleNamespace(
            type="answer",
            payload={"output": {"output": "", "chunked": False}, "result_type": "answer"},
        ),
    ])

    deltas = [e["content"] for e in events if e.get("event_type") == "chat.delta"]
    assert deltas == ["好的", "，没问题"]
    finals = [e for e in events if e.get("event_type") == "chat.final"]
    assert len(finals) == 1, "只应有 stream 末尾合成的终态 final"
    assert finals[0]["content"] == "好的，没问题"


async def test_llm_status_without_prompt_keeps_call_timing_and_token_usage(monkeypatch):
    events = await _run_stream(_adapter_ready(monkeypatch), [
        SimpleNamespace(type="llm_call_start", payload={"member_name": "worker", "role": "assistant"}),
        _usage_chunk(output_tokens=4),
        SimpleNamespace(type="llm_call_end", payload={}),
        SimpleNamespace(type="answer", payload={
            "output": {"output": "done"}, "result_type": "answer",
        }),
    ])
    start = next(event for event in events if event.get("event_type") == "chat.llm_call_start")
    usage = next(event for event in events if event.get("event_type") == "chat.usage_metadata")
    summary = next(event for event in events if event.get("event_type") == "chat.usage_summary")
    assert start["llm_start_ts"] > 0
    assert usage["llm_start_ts"] == start["llm_start_ts"]
    assert start["member_name"] == "worker"
    assert usage["metadata"]["usage_metadata"] == {
        "input_tokens": 10, "output_tokens": 4, "total_tokens": 14,
    }
    assert summary["usage"]["input_tokens"] == 10
    assert summary["usage"]["output_tokens"] == 4


@pytest.mark.asyncio
async def test_usage_summary_includes_cumulative_session_snapshot_when_total_is_absent(monkeypatch):
    from jiuwenswarm.server.runtime.session import session_token_usage

    snapshot = {
        "schema_version": 1,
        "revision": 4,
        "session_id": "sess-stream-end-final",
        "main": {
            "input_tokens": 40,
            "output_tokens": 8,
            "input_calls": 2,
            "output_calls": 2,
            "calls_total": 2,
        },
        "others": {
            "input_tokens": 12,
            "output_tokens": 3,
            "input_calls": 1,
            "output_calls": 1,
            "calls_total": 1,
        },
    }
    monkeypatch.setattr(session_token_usage, "get_session_token_usage", lambda _session_id: snapshot)
    adapter = _adapter_ready(monkeypatch)
    events = await _run_stream(adapter, [
        SimpleNamespace(type="llm_usage", payload={"usage_metadata": {
            "input_tokens": 10,
            "output_tokens": 4,
        }}),
        SimpleNamespace(type="answer", payload={
            "output": {"output": "done"},
            "result_type": "answer",
        }),
    ])

    summaries = [event for event in events if event.get("event_type") == "chat.usage_summary"]
    assert len(summaries) == 1
    assert summaries[0]["usage"]["input_tokens"] == 10
    assert summaries[0]["usage"]["output_tokens"] == 4
    assert summaries[0]["session_usage"] == snapshot


@pytest.mark.asyncio
async def test_cumulative_usage_is_delivered_when_provider_did_not_report_turn_usage(monkeypatch, tmp_path):
    from jiuwenswarm.server.runtime.session import session_history
    from jiuwenswarm.server.runtime.session.session_token_usage import SessionTokenUsageLedger

    monkeypatch.setattr(session_history, "get_agent_sessions_dir", lambda: tmp_path)
    ledger = SessionTokenUsageLedger(tmp_path / "sess-stream-end-final", "sess-stream-end-final")
    ledger.record("unreported-call", "main", None, None)
    events = await _run_stream(_adapter_ready(monkeypatch), [
        SimpleNamespace(type="answer", payload={
            "output": {"output": "done"},
            "result_type": "answer",
        }),
    ])

    summaries = [event for event in events if event.get("event_type") == "chat.usage_summary"]
    assert len(summaries) == 1
    assert summaries[0]["session_usage"]["main"]["calls_total"] == 1
    assert summaries[0]["session_usage"]["main"]["input_tokens"] is None
    assert "usage" not in summaries[0]



async def test_chunked_answer_synthesizes_final_with_delta_text(monkeypatch):
    """chunked answer 被降级为 delta：合成 final 聚合全部可见文本。"""
    adapter = _adapter_ready(monkeypatch)
    events = await _run_stream(adapter, [
        SimpleNamespace(type="llm_output", payload={"content": "第一段"}),
        # chunked answer：解析层转成 chat.delta 而非 final
        SimpleNamespace(
            type="answer",
            payload={"output": {"output": "第二段", "chunked": True}, "result_type": "answer"},
        ),
        _usage_chunk(),
    ])

    deltas = [e["content"] for e in events if e.get("event_type") == "chat.delta"]
    assert deltas == ["第一段", "第二段"]
    finals = [e for e in events if e.get("event_type") == "chat.final"]
    assert len(finals) == 1
    assert finals[0]["content"] == "第一段第二段"



async def test_suppressed_deltas_excluded_from_synthetic_final(monkeypatch):
    """被 output_suppressed 的 delta 不进合成 final（前端没渲染过它们）。"""
    adapter = _adapter_ready(monkeypatch)
    events = await _run_stream(adapter, [
        # 相位开启前的 delta：正常可见
        SimpleNamespace(type="llm_output", payload={"content": "可见文本"}),
        # 两个 steering 输入只消费掉一个 → 相位内仍有 pending，后续输出被抑制
        SimpleNamespace(type="session_input_received", payload={"input_request_id": "in-1"}),
        SimpleNamespace(type="session_input_received", payload={"input_request_id": "in-2"}),
        SimpleNamespace(
            type="session_output_phase",
            payload={"output_phase_id": "phase-1", "applied_input_ids": ["in-1"]},
        ),
        SimpleNamespace(type="llm_output", payload={"content": "被抑制文本"}),
        _usage_chunk(),
    ])

    suppressed = [
        e for e in events
        if e.get("event_type") == "chat.delta" and e.get("output_suppressed")
    ]
    assert len(suppressed) == 1 and suppressed[0]["content"] == "被抑制文本"
    finals = [e for e in events if e.get("event_type") == "chat.final"]
    assert len(finals) == 1
    assert finals[0]["content"] == "可见文本"



async def test_no_visible_deltas_keeps_empty_synthetic_final(monkeypatch):
    """无任何可见输出（如 pause→clear 前无 delta）：合成 final 保持空串（原行为）。"""
    adapter = _adapter_ready(monkeypatch)
    events = await _run_stream(adapter, [
        _usage_chunk(output_tokens=1),
    ])

    finals = [e for e in events if e.get("event_type") == "chat.final"]
    assert len(finals) == 1
    assert finals[0]["content"] == ""



async def test_real_terminal_final_not_duplicated(monkeypatch):
    """正常 answer（重发全文）仍是唯一终态 final，不触发合成（行为不变）。"""
    adapter = _adapter_ready(monkeypatch)
    events = await _run_stream(adapter, [
        SimpleNamespace(type="llm_output", payload={"content": "正常回答"}),
        SimpleNamespace(
            type="answer",
            payload={"output": {"output": "正常回答", "chunked": False}, "result_type": "answer"},
        ),
        _usage_chunk(),
    ])

    finals = [e for e in events if e.get("event_type") == "chat.final"]
    assert len(finals) == 1
    assert finals[0]["content"] == "正常回答"


async def test_background_subagent_status_includes_latest_session_usage(monkeypatch, tmp_path):
    from jiuwenswarm.server.runtime.session import session_history
    from jiuwenswarm.server.runtime.session.session_token_usage import SessionTokenUsageLedger

    monkeypatch.setattr(session_history, "get_agent_sessions_dir", lambda: tmp_path)
    ledger = SessionTokenUsageLedger(tmp_path / "background_usage", "background_usage")
    ledger.record("main-call", "main", 100, 20)
    projection = {
        "subagent_id": "child-background",
        "parent_session_id": "background_usage",
        "status": "running",
    }
    initial = JiuWenSwarmDeepAdapter.project_subagent_updated_for_web(projection)
    ledger.record("later-child-call", "others", 70, 30)
    final = JiuWenSwarmDeepAdapter.project_subagent_updated_for_web({**projection, "status": "completed"})
    assert initial["event_type"] == final["event_type"] == "chat.subtask_update"
    assert initial["session_usage"]["revision"] == 1
    assert final["session_usage"]["revision"] == 2
    assert final["session_usage"]["others"]["input_tokens"] == 70


async def test_pause_on_tool_call_records_one_final_per_text_segment(monkeypatch):
    """先说一句再调客户端工具、本轮在中断处结束：历史里这段文字只落一条 final。

    历史层在 chat.tool_call 处把攒下的正文写成 final；合成 final 只补当前分段，
    不能再把工具前那段带出来，否则历史出现两条相同的 final。
    """
    from jiuwenswarm.server.runtime.agent_adapter import interface as interface_module
    from jiuwenswarm.server.runtime.agent_adapter.interface import JiuWenSwarm

    adapter = _adapter_ready(monkeypatch)
    _install_stream(adapter, [
        SimpleNamespace(type="llm_output", payload={"content": "我先读取。"}),
        _usage_chunk(),
        SimpleNamespace(type="tool_call", payload={"tool_call": {
            "name": "read_presentation_context", "arguments": "{}", "tool_call_id": "c1",
        }}),
    ])
    facade = JiuWenSwarm()
    recorded = []
    monkeypatch.setattr(facade, "_adapter", adapter)
    monkeypatch.setattr(facade, "_sdk_name", "harness")
    monkeypatch.setattr(interface_module, "append_history_record", lambda **kwargs: recorded.append(kwargs))
    monkeypatch.setattr(interface_module, "get_config", lambda: {"preferred_language": "zh"})
    monkeypatch.setattr(interface_module, "get_memory_mode", lambda _cfg: "off")
    monkeypatch.setattr(interface_module, "build_user_prompt", lambda q, **_kwargs: q)

    async for _chunk in facade.process_message_stream(_chat_request()):
        pass

    finals = [
        r["content"] for r in recorded
        if r.get("event_type") == "chat.final" and str(r.get("content") or "").strip()
    ]
    assert finals == ["我先读取。"]


@pytest.fixture(params=["sdk", "dict"])
def retry_then_answer(request):
    retry = {"type": "llm_output", "payload": {
        "retrying": True, "attempt": 1, "max_attempts": 10,
        "content": "[Retry 1/10] ReadTimeout: waited 45s\nprivate diagnostic",
    }}
    answer = SimpleNamespace(type="llm_output", payload={"content": "Recovered"})
    return [SimpleNamespace(**retry) if request.param == "sdk" else retry, answer]


async def test_retry_notice_stays_out_of_streamed_answer_and_final(monkeypatch, retry_then_answer):
    events = await _run_stream(_adapter_ready(monkeypatch), retry_then_answer)

    notices = [event for event in events if event.get("notice_type") == "model_retry"]
    assert len(notices) == 1
    assert notices[0]["event_type"] == "chat.notice"
    assert "private diagnostic" not in str(events)
    assert [event["content"] for event in events if event.get("event_type") == "chat.final"] == ["Recovered"]


async def test_retry_stays_out_of_nonstreaming_answer(monkeypatch, retry_then_answer):
    adapter = _adapter_ready(monkeypatch)
    _install_stream(adapter, retry_then_answer)
    request = _chat_request()
    request.is_stream = False

    result = await adapter.process_message_impl(request, {"query": "你好"})

    assert result.ok
    assert result.payload["content"] == "Recovered"


async def test_nonstreaming_failure_does_not_return_raw_dict_diagnostics(monkeypatch):
    adapter = _adapter_ready(monkeypatch)
    payload = {"type": "task_failed", "data": [{"text": "ReadTimeout: Bearer secret"}]}
    _install_stream(adapter, [{"type": "controller_output", "payload": payload}])
    request = _chat_request()
    request.is_stream = False

    result = await adapter.process_message_impl(request, {"query": "你好"})

    assert not result.ok
    assert result.payload["error"] == "ReadTimeout"


async def test_delta_append_logs_at_debug_level_not_warning(monkeypatch, caplog):
    """chat.delta 是正常流式事件：逐 delta 明细只落 DEBUG，不刷 WARNING。

    tests/conftest.py 的 _jiuwenswarm_logs_reach_caplog 已把 jiuwenswarm 日志
    转投 caplog（setup_logger 会关闭 propagate），这里无需再挂 handler。
    """
    import logging

    adapter = _adapter_ready(monkeypatch)
    chunks = [
        SimpleNamespace(type="llm_output", payload={"content": "你"}),
        SimpleNamespace(type="llm_output", payload={"content": "好"}),
        _usage_chunk(),
    ]

    with caplog.at_level(logging.WARNING):
        await _run_stream(adapter, chunks)
    assert not [r for r in caplog.records if "run delta append" in r.getMessage()]

    caplog.clear()
    with caplog.at_level(
        logging.DEBUG, logger="jiuwenswarm.server.runtime.agent_adapter.interface_deep",
    ):
        await _run_stream(adapter, chunks)
    records = [r for r in caplog.records if "run delta append" in r.getMessage()]
    assert len(records) == 2
    assert all(record.levelno == logging.DEBUG for record in records)


async def _run_stream_with_inputs(adapter, inputs: dict) -> None:
    _install_stream(adapter, [
        SimpleNamespace(type="llm_output", payload={"content": "好"}),
        _usage_chunk(),
    ])
    async for _chunk in adapter.process_message_stream_impl(_chat_request(), inputs):
        pass


async def test_dispatch_log_previews_user_query_not_rendered_envelope(monkeypatch, caplog):
    """预览开关关闭时，dispatch 日志的字符数应来自用户原文，而不是渲染后的信封。"""
    import logging

    envelope = (
        '{"preview_response_language": "zh", "user_text": "你好", '
        '"files": {}, "trusted_dirs": [], "skills": [], "metadata": {"source": "web"}, '
        '"interaction_context": {"extra": "' + "x" * 180 + '"}}'
    )
    adapter = _adapter_ready(monkeypatch)
    monkeypatch.setenv("JIUWENSWARM_LOG_PREVIEW_USER_CONTENT", "0")
    with caplog.at_level(
        logging.INFO, logger="jiuwenswarm.server.runtime.agent_adapter.interface_deep",
    ):
        await _run_stream_with_inputs(adapter, {"query": envelope})

    records = [r.getMessage() for r in caplog.records if "message dispatched to runner" in r.getMessage()]
    assert records
    assert all("query=<2 chars omitted>" in message for message in records), records
    assert all("x" * 20 not in message for message in records)


async def test_dispatch_log_keeps_user_query_text_when_preview_enabled(monkeypatch, caplog):
    import logging

    envelope = '{"user_text": "你好", "metadata": {"source": "web"}}'
    adapter = _adapter_ready(monkeypatch)
    monkeypatch.setenv("JIUWENSWARM_LOG_PREVIEW_USER_CONTENT", "1")
    with caplog.at_level(
        logging.INFO, logger="jiuwenswarm.server.runtime.agent_adapter.interface_deep",
    ):
        await _run_stream_with_inputs(adapter, {"query": envelope})

    records = [r.getMessage() for r in caplog.records if "message dispatched to runner" in r.getMessage()]
    assert records
    assert all(message.endswith("query=你好") for message in records), records
    assert all("user_text" not in message for message in records)
