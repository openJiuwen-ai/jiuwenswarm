# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""跨层契约：真实 decorator 合并层下 LLM_STREAM_OUTPUT 回调的 kwargs 契约。

检视「阻断」意见的证据固化（pinned agent-core，uv.lock 锁定 6f4d1030）：

- ``Model`` 的事件包装（model.py:101-109 逐字复刻到假 client 上）：
  ``emit_before(LLM_STREAM_INPUT)`` → ``transform_io`` →
  ``emit_after(LLM_STREAM_OUTPUT, item_key="result")``；
- ``Model.stream`` 的压缩相关行为（:212-216 复刻）：进入前
  ``stamp_context_compression_model_kwargs(kwargs)`` 注入
  ``request_purpose="compaction"`` + ``context_operation_id``；
- ``decorator._do_trigger`` 合并 = 调用 kwargs + result + ``_extra``。

被固化的契约（agent-core 升级时若本测试失败，属契约变更，需显式评审）：

1. 回调 kwargs **不含可用的 session 对象**（键可存在但值恒为 None，
   合并层从不注入 session——这就是心跳 session 走 ContextVar 通道的原因）；
2. stamped 键（request_purpose/context_operation_id）到达回调；
3. ``bind_heartbeat_session`` 绑定后，心跳经真实包装层可达（端到端发射）；
4. 未绑定时告警一次且零发射。
"""

from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest
from openjiuwen.core.context_engine.context.compression_scope import (
    context_compression_operation,
    stamp_context_compression_model_kwargs,
)
from openjiuwen.core.runner.callback.events import LLMCallEvents
from openjiuwen.core.runner.callback.framework import AsyncCallbackFramework

from jiuwenswarm.telemetry.enrichment.compaction_heartbeat import (
    MODEL_HEARTBEAT_STREAM_TYPE,
    CompactionHeartbeatCallbacks,
    bind_heartbeat_session,
)

# model.py:87-90 的 _extra 形状复刻。
_EXTRA = {
    "model_config": SimpleNamespace(model_name="openpangu-2.1-pro"),
    "model_client_config": SimpleNamespace(timeout=180),
}


class FakeSession:
    def __init__(self) -> None:
        self.writes: list[object] = []

    async def write_stream(self, output) -> None:
        self.writes.append(output)


class FakeClient:
    def __init__(self) -> None:
        self.chunks = [SimpleNamespace(content="a"), SimpleNamespace(content="b")]
        self.last_kwargs: dict | None = None

    async def stream(self, messages=None, **kwargs):
        self.last_kwargs = dict(kwargs)
        for chunk in self.chunks:
            yield chunk


def _wire_like_model_stream(client: FakeClient, framework: AsyncCallbackFramework) -> None:
    """model.py:101-109 逐字复刻的事件装饰链（含 _extra 形状）。"""
    fn = client.stream
    fn = framework.emit_before(LLMCallEvents.LLM_STREAM_INPUT, extra_kwargs=_EXTRA)(fn)
    fn = framework.transform_io(
        input_event=LLMCallEvents.LLM_STREAM_INPUT,
        output_event=LLMCallEvents.LLM_STREAM_OUTPUT,
    )(fn)
    fn = framework.emit_after(
        LLMCallEvents.LLM_STREAM_OUTPUT,
        item_key="result",
        extra_kwargs=_EXTRA,
    )(fn)
    client.stream = fn


def _model_like_stream(client: FakeClient):
    """Model.stream 压缩相关行为复刻：stamp → 委托事件包装后的 client.stream。"""

    async def stream(messages=None, **kwargs):
        stamp_context_compression_model_kwargs(kwargs)
        async for chunk in client.stream(messages=messages, **kwargs):
            yield chunk

    return stream


async def _consume(client: FakeClient) -> list:
    stream = _model_like_stream(client)
    return [chunk async for chunk in stream(messages=[SimpleNamespace(content="m")], tools=None)]


class _RecordingCallbacks:
    """记录 LLM_STREAM_OUTPUT 回调收到的 kwargs 键集合。"""

    def __init__(self) -> None:
        self.seen: list[dict] = []

    async def register(self, framework: AsyncCallbackFramework) -> None:
        await framework.register(
            LLMCallEvents.LLM_STREAM_OUTPUT,
            self._on_stream_output,
            priority=100,
            namespace="test_contract_recorder",
        )

    async def _on_stream_output(self, *args, **kwargs):
        self.seen.append(dict(kwargs))
        return kwargs.get("result")


@pytest.mark.asyncio
async def test_stream_output_callback_kwargs_pinned_without_session():
    """固化 kwargs 契约：stamped 键到达；**session 不在 kwargs 中**（检视「阻断」）。

    若未来 agent-core 注入 session 使本测试失败——说明可回退 kwargs 通道，
    届时更新断言属契约变更，需显式评审。
    """
    framework = AsyncCallbackFramework(enable_metrics=False, enable_logging=False)
    client = FakeClient()
    _wire_like_model_stream(client, framework)
    recorder = _RecordingCallbacks()
    await recorder.register(framework)

    with context_compression_operation("op-contract-1"):
        chunks = await _consume(client)

    assert len(chunks) == 2
    assert len(recorder.seen) == 2
    kwargs = recorder.seen[0]
    # stamped 键到达回调（压缩作用域标记链路可达）。
    assert kwargs.get("request_purpose") == "compaction"
    assert kwargs.get("context_operation_id") == "op-contract-1"
    assert kwargs.get("result") is client.chunks[0]
    assert "model_config" in kwargs
    assert "model_client_config" in kwargs
    # 固化缺失（检视「阻断」的精确表述）：合并层从不注入 session **对象**——
    # 键可存在（透传/合并产物）但值恒为 None，getattr 取不到 write_stream。
    # 心跳因此走 ContextVar 通道。若未来注入真实 session 使本测试失败，
    # 说明可回退 kwargs 通道，届时更新断言属契约变更，需显式评审。
    assert kwargs.get("session") is None


@pytest.mark.asyncio
async def test_heartbeat_reaches_bound_session_through_real_wrapper():
    """ContextVar 绑定后，心跳经真实 decorator 链可达 session.write_stream。"""
    framework = AsyncCallbackFramework(enable_metrics=False, enable_logging=False)
    client = FakeClient()
    _wire_like_model_stream(client, framework)
    session = FakeSession()
    callbacks = CompactionHeartbeatCallbacks()
    await callbacks.register(framework)
    bind_heartbeat_session(session)

    with context_compression_operation("op-e2e-1"):
        await _consume(client)

    assert len(session.writes) == 1
    assert session.writes[0].type == MODEL_HEARTBEAT_STREAM_TYPE
    assert session.writes[0].payload == {"operation_id": "op-e2e-1"}


@pytest.mark.asyncio
async def test_unbound_session_warns_once_and_never_emits(caplog):
    """未绑定 session：每 operation 告警一次（不再静默），零发射。"""
    framework = AsyncCallbackFramework(enable_metrics=False, enable_logging=False)
    client = FakeClient()
    _wire_like_model_stream(client, framework)
    callbacks = CompactionHeartbeatCallbacks()
    await callbacks.register(framework)

    async def consume_unbound(op: str) -> None:
        with context_compression_operation(op):
            await _consume(client)

    with caplog.at_level(
        logging.WARNING,
        logger="jiuwenswarm.telemetry.enrichment.compaction_heartbeat",
    ):
        await consume_unbound("op-unbound-1")
        # 第二个 operation：各自的告警互不合并。
        await consume_unbound("op-unbound-2")

    warns = [
        record
        for record in caplog.records
        if "no session.write_stream" in record.getMessage()
    ]
    assert len(warns) == 2  # 每个 operation 各一次
    assert all(record.levelno == logging.WARNING for record in warns)
