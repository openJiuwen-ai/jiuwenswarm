"""B_23：chat.send 接管 output lease 后，被接管的轮次不得以空 chat.final 静默收尾。

不变量：
- 新 chat.send 以 steal=True 接管 output lease 时，旧轮次被取消，并以流末合成的 chat.final
  收尾。旧轮尚无可见正文时必须下发"被新消息打断"的提示，并在 final 上带 cancelled /
  cancel_reason；否则前端只能看到一个空气泡，形似连接中断。
- 旧轮已有可见正文时保留正文，final 只附加取消标记。
- 未被接管的轮次（正常结束 / reasoning-only 补白）行为不变，final 不带取消标记；
  接管方自己的回合同样不带标记。
- 接管的判定与 lease 同为实例级作用域，且只在运行时真正支持 steal、attach 真正拿到
  租约时成立：共享同一 DeepAgent 的另一个会话发来的 chat.send 也是真实接管；dest-stable
  SDK 不支持 steal 时不会误标现持有者。
"""

import asyncio
import logging
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from jiuwenswarm.common.schema.agent import AgentRequest, AgentResponseChunk
from jiuwenswarm.server.runtime.agent_adapter import interface as interface_module
from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter

# 复用 error 终态出站守卫测试的流式装配 harness（adapter 假实例 / 假输出流）
from tests.unit_tests.agentserver.test_error_terminal_outbound_guard import (
    _FakeInteractionStream,
    _adapter_ready_for_stream,
    _build_facade_swarm,
    _capture_interface_deep_logs,
    _chat_request,
    _collect_facade_chunks,
    _collect_stream_events,
    _events_of,
    _facade_request,
    _fake_finalize,
    _payloads_of,
)

_STOLEN_NOTICE_ZH = "本轮已被新消息打断，请以新任务的回复为准。"
_REASONING_ONLY_NOTICE_ZH_PREFIX = "本轮未生成可见回复"
_SESSION_ID = "sess-output-steal"


class _CutStream:
    """Yields ``leading``, then waits for ``release`` and ends without a final.

    Mirrors a round cut by an output-lease takeover: its stream ends without a
    model ``chat.final``.
    """

    def __init__(self, leading: list[Any], release: asyncio.Event) -> None:
        self._leading = list(leading)
        self._release = release
        self.close_calls: list[dict[str, bool]] = []

    def __aiter__(self):
        return self._gen()

    async def _gen(self):
        for chunk in self._leading:
            yield chunk
        await self._release.wait()

    async def close(self, *, abort_active_round: bool = False) -> None:
        self.close_calls.append({"abort_active_round": abort_active_round})


async def _run_takeover(
    adapter: JiuWenSwarmDeepAdapter,
    monkeypatch: pytest.MonkeyPatch,
    victim_leading: list[Any],
    *,
    thief_session_id: str = _SESSION_ID,
) -> tuple[list[AgentResponseChunk], list[AgentResponseChunk]]:
    """Drive one request until it holds the lease, then a chat.send that takes it over."""
    release = asyncio.Event()
    victim_stream = _CutStream(victim_leading, release)
    thief_stream = _FakeInteractionStream(
        [SimpleNamespace(type="answer", payload={"output": "newer reply"})]
    )
    attach_calls: list[dict[str, Any]] = []

    async def _attach(**kwargs):
        attach_calls.append(dict(kwargs))
        if len(attach_calls) == 1:
            return victim_stream
        release.set()
        return thief_stream

    adapter._instance.attach_output = _attach  # pylint: disable=protected-access
    adapter._instance.send_input = AsyncMock(return_value=None)  # pylint: disable=protected-access
    monkeypatch.setattr(adapter, "_resolve_runtime_language", lambda: "zh")

    victim_task = asyncio.create_task(
        _collect_stream_events(
            adapter, _chat_request("req-victim", _SESSION_ID), {"query": "测试任务"}
        )
    )
    for _ in range(200):
        if attach_calls:
            break
        await asyncio.sleep(0)
    assert len(attach_calls) == 1, "victim must hold the output lease before the takeover"

    thief_chunks = await _collect_stream_events(
        adapter, _chat_request("req-thief", thief_session_id), {"query": "新消息"}
    )
    victim_chunks = await victim_task
    return victim_chunks, thief_chunks


def _delta_texts(chunks: list[AgentResponseChunk]) -> list[str]:
    return [str(payload.get("content") or "") for payload in _payloads_of(chunks, "chat.delta")]


def test_output_stolen_fallback_follows_runtime_language() -> None:
    adapter = JiuWenSwarmDeepAdapter.__new__(JiuWenSwarmDeepAdapter)
    adapter._resolve_runtime_language = MagicMock(return_value="en")  # pylint: disable=protected-access
    assert adapter._output_stolen_fallback().startswith(  # pylint: disable=protected-access
        "This turn was interrupted by a newer message"
    )
    adapter._resolve_runtime_language.return_value = "zh"
    assert adapter._output_stolen_fallback() == _STOLEN_NOTICE_ZH  # pylint: disable=protected-access


def test_steal_generation_has_safe_default_without_init() -> None:
    """每个请求的流末都会读取代际；绕过 __init__ 的实例不得因此抛 AttributeError。"""
    bare = object.__new__(JiuWenSwarmDeepAdapter)
    assert bare._output_steal_generation == 0  # pylint: disable=protected-access


async def test_blank_turn_interrupted_by_newer_message_gets_notice(monkeypatch):
    """被接管时尚无任何输出：下发打断提示，final 标记被取消。"""
    adapter = _adapter_ready_for_stream(monkeypatch)
    with _capture_interface_deep_logs() as capture:
        victim_chunks, thief_chunks = await _run_takeover(adapter, monkeypatch, [])

    victim_finals = _payloads_of(victim_chunks, "chat.final")
    assert len(victim_finals) == 1
    assert victim_finals[0].get("cancelled") is True
    assert victim_finals[0].get("cancel_reason") == "output_stolen"
    assert _STOLEN_NOTICE_ZH in _delta_texts(victim_chunks)

    # 接管方自己的回合正常收尾，不带取消标记。
    thief_finals = _payloads_of(thief_chunks, "chat.final")
    assert len(thief_finals) == 1
    assert "cancelled" not in thief_finals[0]

    assert any(
        record.levelno == logging.WARNING and "[output-stolen]" in record.getMessage()
        for record in capture.records
    )


async def test_interrupted_turn_keeps_visible_text_and_marks_final(monkeypatch):
    """被接管前已有可见正文：正文保留，不追加打断提示，final 仍带取消标记。"""
    adapter = _adapter_ready_for_stream(monkeypatch)
    victim_chunks, _ = await _run_takeover(
        adapter,
        monkeypatch,
        [SimpleNamespace(type="llm_output", payload={"content": "partial body"})],
    )

    victim_finals = _payloads_of(victim_chunks, "chat.final")
    assert len(victim_finals) == 1
    assert victim_finals[0].get("cancelled") is True
    assert victim_finals[0].get("cancel_reason") == "output_stolen"
    assert "partial body" in _delta_texts(victim_chunks)
    assert _STOLEN_NOTICE_ZH not in _delta_texts(victim_chunks)


async def test_interrupted_reasoning_only_turn_reports_interruption(monkeypatch):
    """只输出过思考就被接管：提示被打断，而不是把空白归因于模型未回复。"""
    adapter = _adapter_ready_for_stream(monkeypatch)
    victim_chunks, _ = await _run_takeover(
        adapter,
        monkeypatch,
        [SimpleNamespace(type="llm_reasoning", payload={"content": "thinking"})],
    )

    assert _STOLEN_NOTICE_ZH in _delta_texts(victim_chunks)
    assert not any(
        text.startswith(_REASONING_ONLY_NOTICE_ZH_PREFIX) for text in _delta_texts(victim_chunks)
    )
    assert _events_of(victim_chunks).count("chat.reasoning") == 1


async def test_completed_turn_followed_by_new_message_is_not_marked(monkeypatch):
    """旧轮已正常收尾后新消息才到达：不属于被打断，final 不带取消标记。"""
    adapter = _adapter_ready_for_stream(monkeypatch)
    victim_chunks, _ = await _run_takeover(
        adapter,
        monkeypatch,
        [SimpleNamespace(type="answer", payload={"output": "first reply"})],
    )

    victim_finals = _payloads_of(victim_chunks, "chat.final")
    assert len(victim_finals) == 1
    assert "cancelled" not in victim_finals[0]
    assert "first reply" in _delta_texts(victim_chunks)
    assert _STOLEN_NOTICE_ZH not in _delta_texts(victim_chunks)


async def test_normal_stream_end_is_not_marked_as_interrupted(monkeypatch):
    """未被接管的空收尾轮次（如 goal pause→clear）：保持空 final，不带取消标记。"""
    adapter = _adapter_ready_for_stream(monkeypatch)
    monkeypatch.setattr(adapter, "_resolve_runtime_language", lambda: "zh")
    adapter._instance.attach_output = AsyncMock(  # pylint: disable=protected-access
        return_value=_FakeInteractionStream([])
    )
    adapter._instance.send_input = AsyncMock(return_value=None)  # pylint: disable=protected-access

    with _capture_interface_deep_logs() as capture:
        chunks = await _collect_stream_events(
            adapter, _chat_request("req-alone", _SESSION_ID), {"query": "测试任务"}
        )

    victim_finals = _payloads_of(chunks, "chat.final")
    assert len(victim_finals) == 1
    assert victim_finals[0].get("content", "") == ""
    assert "cancelled" not in victim_finals[0]
    assert _delta_texts(chunks) == []
    assert "[output-stolen]" not in capture.text
    assert "[empty-final-observability]" in capture.text


async def test_takeover_from_another_session_on_shared_instance_is_reported(monkeypatch):
    """代际计数与 output lease 同为实例级：共享同一 DeepAgent 的另一个会话发来 chat.send 时，
    旧流是被真实接管的，必须得到打断提示与取消标记（按 session 分键会漏报）。"""
    adapter = _adapter_ready_for_stream(monkeypatch)
    victim_chunks, _ = await _run_takeover(
        adapter, monkeypatch, [], thief_session_id="sess-output-steal-other"
    )

    victim_finals = _payloads_of(victim_chunks, "chat.final")
    assert len(victim_finals) == 1
    assert victim_finals[0].get("cancelled") is True
    assert victim_finals[0].get("cancel_reason") == "output_stolen"
    assert _STOLEN_NOTICE_ZH in _delta_texts(victim_chunks)


async def test_runtime_without_steal_support_never_marks_the_holder(monkeypatch):
    """dest-stable 的 attach_output 没有 steal 形参：租约被占时 attach 返回 None，新请求只拿到
    runtime.accepted，没有发生接管。现持有者正常收尾，final 不带取消标记，代际计数不变。"""
    adapter = _adapter_ready_for_stream(monkeypatch)
    release = asyncio.Event()
    victim_stream = _CutStream(
        [SimpleNamespace(type="answer", payload={"output": "first reply"})], release
    )
    attach_calls: list[bool] = []

    async def _attach():  # dest-stable 形态：不接受 steal 关键字
        attach_calls.append(True)
        return victim_stream if len(attach_calls) == 1 else None

    adapter._instance.attach_output = _attach  # pylint: disable=protected-access
    adapter._instance.send_input = AsyncMock(return_value=None)  # pylint: disable=protected-access
    monkeypatch.setattr(adapter, "_resolve_runtime_language", lambda: "zh")

    victim_task = asyncio.create_task(
        _collect_stream_events(
            adapter, _chat_request("req-victim", _SESSION_ID), {"query": "测试任务"}
        )
    )
    for _ in range(200):
        if attach_calls:
            break
        await asyncio.sleep(0)
    assert len(attach_calls) == 1

    thief_chunks = await _collect_stream_events(
        adapter, _chat_request("req-thief", _SESSION_ID), {"query": "新消息"}
    )
    release.set()
    victim_chunks = await victim_task

    assert len(attach_calls) == 2, "second attach must have been attempted and refused"
    assert adapter._output_steal_generation == 0  # pylint: disable=protected-access
    assert "runtime.accepted" in _events_of(thief_chunks)
    victim_finals = _payloads_of(victim_chunks, "chat.final")
    assert len(victim_finals) == 1
    assert "cancelled" not in victim_finals[0]
    assert "first reply" in _delta_texts(victim_chunks)
    assert _STOLEN_NOTICE_ZH not in _delta_texts(victim_chunks)


def _nonstream_thief_adapter(monkeypatch):
    """非流式入口（process_message_impl）的最小装配，复用 deepresearch 快路径测试的 harness。"""
    from tests.unit_tests.agentserver.test_deepresearch_rewrite_fast_path_adapter import (
        _entry_adapter,
    )

    adapter, instance = _entry_adapter(monkeypatch)
    monkeypatch.setattr(adapter, "_try_deepresearch_rewrite_fast_path", AsyncMock())
    monkeypatch.setattr(
        adapter, "_try_deepresearch_rewrite_html_followup", AsyncMock(return_value=None)
    )
    return adapter, instance


async def test_nonstream_takeover_advances_generation_for_streaming_holder(monkeypatch):
    """非流式 chat.send（一元 E2A / IM / cron）同样会真实接管正在输出的流：它必须推进代际，
    否则流式受害轮在流末读不到变化，仍会以空白 chat.final 收尾。"""
    adapter, instance = _nonstream_thief_adapter(monkeypatch)
    attach_calls: list[dict[str, Any]] = []

    async def _attach(**kwargs):
        attach_calls.append(dict(kwargs))
        return _FakeInteractionStream(
            [SimpleNamespace(type="answer", payload={"output": "newer reply"})]
        )

    instance.attach_output = _attach
    request = AgentRequest(
        request_id="req-thief-nostream",
        channel_id="web",
        session_id=_SESSION_ID,
        params={"query": "新消息", "mode": "agent"},
        is_stream=False,
    )

    response = await adapter.process_message_impl(request, {"query": "新消息"})

    assert attach_calls == [{"steal": True}]
    assert adapter._output_steal_generation == 1  # pylint: disable=protected-access
    assert response.ok is True


async def test_nonstream_attach_without_lease_restores_generation(monkeypatch):
    """非流式请求没有拿到租约（只得到 runtime.accepted）时没有发生接管，撤销自增。"""
    adapter, instance = _nonstream_thief_adapter(monkeypatch)
    instance.attach_output = AsyncMock(return_value=None)  # 接受 steal 形参，但租约不可用
    request = AgentRequest(
        request_id="req-busy-nostream",
        channel_id="web",
        session_id=_SESSION_ID,
        params={"query": "新消息", "mode": "agent"},
        is_stream=False,
    )

    response = await adapter.process_message_impl(request, {"query": "新消息"})

    instance.attach_output.assert_awaited_once_with(steal=True)
    assert response.payload["event_type"] == "runtime.accepted"
    assert adapter._output_steal_generation == 0  # pylint: disable=protected-access


async def test_facade_forwards_cancel_mark_and_persists_notice(monkeypatch):
    """外层门面透传取消标记，并把打断提示记为本轮回复正文（历史恢复 / 代回依赖它）。"""
    swarm = _build_facade_swarm(
        monkeypatch,
        [
            {"event_type": "chat.delta", "content": _STOLEN_NOTICE_ZH},
            {
                "event_type": "chat.final",
                "content": "",
                "cancelled": True,
                "cancel_reason": "output_stolen",
            },
        ],
    )
    history: list[dict[str, Any]] = []
    monkeypatch.setattr(swarm, "_append_history_record", lambda **kwargs: history.append(kwargs))
    monkeypatch.setattr(interface_module, "finalize_assistant_response_if_a2ui", _fake_finalize)
    try:
        chunks = await _collect_facade_chunks(swarm, _facade_request("req-stolen", "s-stolen"))
    finally:
        await swarm._session_manager.close_all_sessions()  # pylint: disable=protected-access

    finals = [chunk.payload for chunk in chunks if (chunk.payload or {}).get("event_type") == "chat.final"]
    assert len(finals) == 1
    assert finals[0]["cancelled"] is True
    assert finals[0]["cancel_reason"] == "output_stolen"

    final_records = [record for record in history if record.get("event_type") == "chat.final"]
    assert [record["content"] for record in final_records] == [_STOLEN_NOTICE_ZH]
    assert final_records[0]["extra"]["cancel_reason"] == "output_stolen"
