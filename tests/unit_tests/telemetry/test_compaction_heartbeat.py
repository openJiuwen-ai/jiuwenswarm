# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""压缩心跳回调单测。

只对带 ``context_operation_id`` 的模型流事件经 ``session.write_stream`` 节流发射
``model_heartbeat`` 块；普通调用直通、发射失败吞掉、interval<=0 关闭。
显式 ``@pytest.mark.asyncio``：不依赖 asyncio auto 模式（检视意见）。
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from jiuwenswarm.telemetry.enrichment.compaction_heartbeat import (
    DEFAULT_INTERVAL_SECONDS,
    ENV_INTERVAL_SECONDS,
    NAMESPACE,
    CompactionHeartbeatCallbacks,
    bind_heartbeat_session,
    resolve_heartbeat_interval_seconds,
)
from jiuwenswarm.telemetry.runtime import RuntimeState, TelemetryRuntime


class FakeClock:
    def __init__(self, start: float = 0.0) -> None:
        self.now = float(start)

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class FakeFramework:
    def __init__(self) -> None:
        self.registered: list[tuple[object, object, object, object]] = []
        self.unregistered: list[tuple[object, object]] = []

    async def register(self, event, callback, *, priority=None, namespace=None):
        self.registered.append((event, callback, priority, namespace))

    async def unregister(self, event, callback):
        self.unregistered.append((event, callback))


class FakeSession:
    def __init__(self) -> None:
        self.writes: list[object] = []

    async def write_stream(self, output) -> None:
        self.writes.append(output)


class BrokenSession:
    async def write_stream(self, output) -> None:
        raise RuntimeError("pump is dead")


def _make_callbacks(clock: FakeClock, env: dict[str, str] | None = None) -> CompactionHeartbeatCallbacks:
    return CompactionHeartbeatCallbacks(clock=clock, env=env)


@pytest.mark.asyncio
async def test_register_binds_stream_output_with_namespace():
    framework = FakeFramework()
    callbacks = CompactionHeartbeatCallbacks()
    await callbacks.register(framework)

    assert len(framework.registered) == 1
    _event, callback, priority, namespace = framework.registered[0]
    assert callback == callbacks._on_stream_output
    assert namespace == NAMESPACE
    assert priority is not None


@pytest.mark.asyncio
async def test_unregister_binds_stream_output():
    framework = FakeFramework()
    callbacks = CompactionHeartbeatCallbacks()
    await callbacks.register(framework)
    await callbacks.unregister(framework)

    assert len(framework.unregistered) == 1
    _event, callback = framework.unregistered[0]
    assert callback == callbacks._on_stream_output
    assert framework.unregistered[0][0] is framework.registered[0][0]


async def test_resolve_interval_defaults_and_overrides():
    assert resolve_heartbeat_interval_seconds({}) == DEFAULT_INTERVAL_SECONDS
    assert resolve_heartbeat_interval_seconds({ENV_INTERVAL_SECONDS: "15"}) == 15.0
    assert resolve_heartbeat_interval_seconds({ENV_INTERVAL_SECONDS: "not-a-number"}) == DEFAULT_INTERVAL_SECONDS
    assert resolve_heartbeat_interval_seconds({ENV_INTERVAL_SECONDS: "0"}) == 0.0


@pytest.mark.asyncio
async def test_normal_calls_pass_through_without_writes():
    """无 context_operation_id 的普通模型调用零开销直通。"""
    session = FakeSession()
    callbacks = _make_callbacks(FakeClock())

    result = await callbacks._on_stream_output(result="chunk", session=session)

    assert result == "chunk"
    assert session.writes == []


@pytest.mark.asyncio
async def test_heartbeat_emits_then_throttles_until_interval_elapsed():
    clock = FakeClock()
    session = FakeSession()
    callbacks = _make_callbacks(clock)

    first = await callbacks._on_stream_output(
        result="c1", context_operation_id="op-1", session=session
    )
    assert first == "c1"
    assert len(session.writes) == 1
    output = session.writes[0]
    assert output.type == "model_heartbeat"
    assert output.index == 0
    assert output.payload == {"operation_id": "op-1"}

    # 节流窗口内的后续 chunk 不再发射
    clock.advance(10.0)
    await callbacks._on_stream_output(result="c2", context_operation_id="op-1", session=session)
    assert len(session.writes) == 1

    # 跨过 interval 后再次发射
    clock.advance(20.1)
    await callbacks._on_stream_output(result="c3", context_operation_id="op-1", session=session)
    assert len(session.writes) == 2


@pytest.mark.asyncio
async def test_distinct_operations_emit_independently():
    clock = FakeClock()
    session = FakeSession()
    callbacks = _make_callbacks(clock)

    await callbacks._on_stream_output(result="a", context_operation_id="op-a", session=session)
    await callbacks._on_stream_output(result="b", context_operation_id="op-b", session=session)

    assert len(session.writes) == 2


@pytest.mark.asyncio
async def test_disabled_env_stops_emission():
    session = FakeSession()
    callbacks = _make_callbacks(FakeClock(), env={ENV_INTERVAL_SECONDS: "0"})

    result = await callbacks._on_stream_output(result="c", context_operation_id="op-1", session=session)

    assert result == "c"
    assert session.writes == []


@pytest.mark.asyncio
async def test_missing_or_non_writable_session_is_ignored():
    callbacks = _make_callbacks(FakeClock())

    result = await callbacks._on_stream_output(result="c1", context_operation_id="op-1")
    assert result == "c1"

    result = await callbacks._on_stream_output(
        result="c2", context_operation_id="op-1", session=object()
    )
    assert result == "c2"


@pytest.mark.asyncio
async def test_emit_failure_never_breaks_model_stream():
    session = BrokenSession()
    callbacks = _make_callbacks(FakeClock())

    result = await callbacks._on_stream_output(result="chunk", context_operation_id="op-1", session=session)

    assert result == "chunk"


@pytest.mark.asyncio
async def test_contextvar_bound_session_emits_without_kwargs_session():
    """检视「阻断」修复：生产链路 kwargs 无可用 session 对象，ContextVar 绑定后可发射。"""
    session = FakeSession()
    callbacks = _make_callbacks(FakeClock())
    bind_heartbeat_session(session)
    try:
        result = await callbacks._on_stream_output(result="c", context_operation_id="op-cv")
        assert result == "c"
        assert len(session.writes) == 1
        assert session.writes[0].type == "model_heartbeat"
    finally:
        bind_heartbeat_session(None)


@pytest.mark.asyncio
async def test_unbound_session_warns_once_per_operation(caplog):
    """未绑定：同 operation 只告警一次，零发射，不影响 result 透传。"""
    import logging

    callbacks = _make_callbacks(FakeClock())
    bind_heartbeat_session(None)
    try:
        with caplog.at_level(
            logging.WARNING,
            logger="jiuwenswarm.telemetry.enrichment.compaction_heartbeat",
        ):
            result1 = await callbacks._on_stream_output(result="c1", context_operation_id="op-warn")
            result2 = await callbacks._on_stream_output(result="c2", context_operation_id="op-warn")
        assert result1 == "c1"
        assert result2 == "c2"
        warns = [r for r in caplog.records if "no session.write_stream" in r.getMessage()]
        assert len(warns) == 1
    finally:
        bind_heartbeat_session(None)


def test_invalid_interval_env_falls_back_to_default():
    assert resolve_heartbeat_interval_seconds({ENV_INTERVAL_SECONDS: "  "}) == DEFAULT_INTERVAL_SECONDS


def test_non_finite_interval_env_falls_back_to_default():
    """CR-2：nan 会让节流比较恒为 False（逐 chunk 发帧）、inf 让窗口无限大，
    两者都必须回退默认值，保证节流始终有效。"""
    assert resolve_heartbeat_interval_seconds({ENV_INTERVAL_SECONDS: "nan"}) == DEFAULT_INTERVAL_SECONDS
    assert resolve_heartbeat_interval_seconds({ENV_INTERVAL_SECONDS: "inf"}) == DEFAULT_INTERVAL_SECONDS
    assert resolve_heartbeat_interval_seconds({ENV_INTERVAL_SECONDS: "-inf"}) == DEFAULT_INTERVAL_SECONDS


@pytest.mark.asyncio
async def test_stop_before_start_does_not_raise():
    """runtime.__init__ 必须初始化心跳属性：未 start 直接 stop 不得抛 AttributeError。"""
    runtime = TelemetryRuntime()

    await runtime.stop()

    assert runtime._compaction_heartbeat_callbacks is None
    assert runtime._compaction_heartbeat_framework is None


@pytest.mark.asyncio
async def test_register_heartbeat_independent_of_telemetry_enabled_and_idempotent():
    """心跳注册不经过 telemetry.enabled 分支（默认 enabled=false 的部署也要生效）；
    已注册时不得重复注册（CR-3）。"""
    runtime = TelemetryRuntime()
    framework = FakeFramework()
    registry = SimpleNamespace(callback_framework=framework)

    await runtime._register_compaction_heartbeat(registry)
    assert runtime._compaction_heartbeat_callbacks is not None
    assert runtime._compaction_heartbeat_framework is framework
    assert len(framework.registered) == 1

    await runtime._register_compaction_heartbeat(registry)
    assert len(framework.registered) == 1


@pytest.mark.asyncio
async def test_register_heartbeat_skipped_without_callback_framework():
    runtime = TelemetryRuntime()

    await runtime._register_compaction_heartbeat(SimpleNamespace())

    assert runtime._compaction_heartbeat_callbacks is None


@pytest.mark.asyncio
async def test_stop_with_failing_heartbeat_unregister_keeps_pending_and_degrades():
    """CR-3：注销失败保留引用并计入 pending（runtime 进入 DEGRADED），
    防止后续 start 在旧回调仍挂在 framework 上时重复注册。"""
    runtime = TelemetryRuntime()

    class FailingFramework:
        async def unregister(self, event, callback):
            raise RuntimeError("framework gone")

    callbacks = CompactionHeartbeatCallbacks()
    runtime._compaction_heartbeat_callbacks = callbacks
    runtime._compaction_heartbeat_framework = FailingFramework()

    await runtime.stop()

    assert runtime._state is RuntimeState.DEGRADED
    assert runtime._compaction_heartbeat_callbacks is callbacks

    class OkFramework:
        async def unregister(self, event, callback):
            return None

    runtime._compaction_heartbeat_framework = OkFramework()
    await runtime.stop()

    assert runtime._state is RuntimeState.STOPPED
    assert runtime._compaction_heartbeat_callbacks is None
    assert runtime._compaction_heartbeat_framework is None

async def test_main_stream_sink_registry_resolves_by_session_id():
    """session_id 注册表：ContextVar 主会话解析到已注册闭包则直投，
    forked 会话（未注册）不命中、回退 session.write_stream。"""
    from types import SimpleNamespace as NS

    from jiuwenswarm.telemetry.enrichment.compaction_heartbeat import (
        register_main_stream_sink,
        unregister_main_stream_sink,
    )

    delivered: list[str] = []

    async def sink() -> None:
        delivered.append("frame")

    register_main_stream_sink("sess-main", sink)
    try:
        main_session = NS(_session_id="sess-main")
        forked_session = NS(_session_id="sess-forked", write_stream=None)
        callbacks = CompactionHeartbeatCallbacks(clock=FakeClock())

        # ContextVar 未绑定、kwargs 带主会话：按 session_id 命中直投。
        result = await callbacks._on_stream_output(
            result="c1", context_operation_id="op-1", session=main_session
        )
        assert result == "c1"
        assert delivered == ["frame"]

        # 节流：同操作第二 chunk 不再发射。
        await callbacks._on_stream_output(
            result="c2", context_operation_id="op-1", session=main_session
        )
        assert delivered == ["frame"]

        # forked 会话未注册 → 回退 session.write_stream（此处 write_stream 缺失 → 静默跳过）。
        result = await callbacks._on_stream_output(
            result="c3", context_operation_id="op-2", session=forked_session
        )
        assert result == "c3"
        assert delivered == ["frame"]
    finally:
        unregister_main_stream_sink("sess-main")


async def test_unregister_only_removes_own_sink_on_replacement():
    """CR-13522-R5-001：replacement 时序下 A 的 finally 只删自己的 sink，
    不误删 B 的 sink；sink=None 保持旧的无条件删除语义（兼容）。"""
    from jiuwenswarm.telemetry.enrichment.compaction_heartbeat import (
        _MAIN_STREAM_SINKS,
        register_main_stream_sink,
        unregister_main_stream_sink,
    )

    async def sink_a() -> None:
        return None

    async def sink_b() -> None:
        return None

    sid = "replacement-sess"
    try:
        register_main_stream_sink(sid, sink_a)  # 请求 A register
        register_main_stream_sink(sid, sink_b)  # 请求 B register（append，不覆盖）
        unregister_main_stream_sink(sid, sink_a)  # A 收尾：只删自己的 sink_a

        assert _MAIN_STREAM_SINKS.get(sid) == [sink_b], "A 的 finally 不得误删 B 的 sink"

        unregister_main_stream_sink(sid, sink_b)  # B 收尾：删自己的
        assert sid not in _MAIN_STREAM_SINKS
    finally:
        unregister_main_stream_sink(sid)  # sink=None 无条件清理兜底


async def test_same_session_concurrent_sinks_broadcast_and_isolated_unregister():
    """CR-4：同 session 多请求并存时，压缩回调广播到全部活跃 sink；
    A 收尾只删自己的 sink，不误删 B 的；旧压缩不投递到新请求专属之外的队列。"""
    from types import SimpleNamespace as NS

    from jiuwenswarm.telemetry.enrichment.compaction_heartbeat import (
        _MAIN_STREAM_SINKS,
        register_main_stream_sink,
        unregister_main_stream_sink,
    )

    delivered_a: list[str] = []
    delivered_b: list[str] = []

    async def sink_a() -> None:
        delivered_a.append("a")

    async def sink_b() -> None:
        delivered_b.append("b")

    sid = "concurrent-sess"
    try:
        register_main_stream_sink(sid, sink_a)  # 请求 A register
        register_main_stream_sink(sid, sink_b)  # 请求 B register（同 session 并发）

        # 压缩回调广播到 A、B 两个活跃队列（各自 reset 看门狗）。
        callbacks = CompactionHeartbeatCallbacks(clock=FakeClock())
        result = await callbacks._on_stream_output(
            result="c1", context_operation_id="op-1", session=NS(_session_id=sid)
        )
        assert result == "c1"
        assert delivered_a == ["a"], "A 的队列应收到心跳"
        assert delivered_b == ["b"], "B 的队列也应收到心跳（广播）"

        # A 收尾：只删自己的 sink，B 的 sink 保留。
        unregister_main_stream_sink(sid, sink_a)
        assert _MAIN_STREAM_SINKS.get(sid) == [sink_b], "A 收尾不得误删 B 的 sink"

        # A 收尾后的再次压缩回调只广播到 B（A 已注销）。
        await callbacks._on_stream_output(
            result="c2", context_operation_id="op-2", session=NS(_session_id=sid)
        )
        assert delivered_b == ["b", "b"], "A 注销后只广播到 B"
        assert delivered_a == ["a"], "A 注销后不再收到心跳"

        # B 收尾：删自己的，session 清空。
        unregister_main_stream_sink(sid, sink_b)
        assert sid not in _MAIN_STREAM_SINKS
    finally:
        unregister_main_stream_sink(sid)
