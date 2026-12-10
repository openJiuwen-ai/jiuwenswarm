"""JiuwenSwarm integration contracts for agent-core observability.

The SDK tests own root-span lifecycle, fallback, and provider demand behavior.
These tests cover the call sites that remain in JiuwenSwarm.
"""

from __future__ import annotations

import ast
from pathlib import Path


def _adapter_tree() -> ast.AST:
    source_path = (
        Path(__file__).parents[3]
        / "jiuwenswarm/server/runtime/agent_adapter/interface_deep.py"
    )
    return ast.parse(source_path.read_text(encoding="utf-8"))


def test_real_adapter_call_sites_match_core_run_span_signature() -> None:
    calls = [
        node
        for node in ast.walk(_adapter_tree())
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "open_agent_run_span"
    ]

    assert len(calls) == 2
    for node_call in calls:
        keyword_names = {keyword.arg for keyword in node_call.keywords}
        assert keyword_names >= {"session_id", "request_id", "mode"}
        assert "channel_id" not in keyword_names
        mode_keyword = next(
            keyword for keyword in node_call.keywords if keyword.arg == "mode"
        )
        assert isinstance(mode_keyword.value, ast.Call)
        assert isinstance(mode_keyword.value.func, ast.Name)
        assert mode_keyword.value.func.id == "_resolve_observability_mode"
        # parent_session_id 必须经过签名兼容降级，不允许回到无条件直传。
        splat_keywords = [keyword for keyword in node_call.keywords if keyword.arg is None]
        assert len(splat_keywords) == 1
        splat_call = splat_keywords[0].value
        assert isinstance(splat_call, ast.Call)
        assert isinstance(splat_call.func, ast.Name)
        assert splat_call.func.id == "_run_span_parent_session_kwargs"
        assert len(splat_call.args) == 1
        assert isinstance(splat_call.args[0], ast.Call)
        assert isinstance(splat_call.args[0].func, ast.Name)
        assert splat_call.args[0].func.id == "_resolve_parent_session_id"


def test_adapter_imports_run_span_from_sdk() -> None:
    imports = [
        node
        for node in ast.walk(_adapter_tree())
        if isinstance(node, ast.ImportFrom)
        and node.module == "openjiuwen.harness.observability"
    ]
    imported_names = {alias.name for node in imports for alias in node.names}
    assert {"open_agent_run_span", "close_agent_run_span"} <= imported_names


def _bootstrap_tree() -> ast.AST:
    source_path = (
        Path(__file__).parents[3]
        / "jiuwenswarm/agents/harness/team/remote_member_bootstrap.py"
    )
    return ast.parse(source_path.read_text(encoding="utf-8"))


def test_remote_member_invoke_loop_owns_run_root_lifecycle() -> None:
    """The member loop follows the host-owned root span contract.

    The engine requires the host to open the run root before invoke and close
    it afterwards; the remote teammate loop has no wire request, so it must
    call the helpers explicitly. Structural checks: the finally closes the
    span with the round's loop_error, releases the tracing bridge, and a
    cancelled round is re-raised (never recorded as success).
    """
    loop = next(
        node
        for node in ast.walk(_bootstrap_tree())
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name == "_run_invoke_loop"
    )
    calls = [
        node.func.id
        for node in ast.walk(loop)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    ]
    assert "_open_member_run_root_span" in calls

    finally_handlers = [
        handler for handler in loop.body if isinstance(handler, ast.Try)
    ] + [
        handler
        for nested in ast.walk(loop)
        if isinstance(nested, ast.Try)
        for handler in nested.finalbody
    ]
    close_calls = [
        node.func.id
        for handler in finally_handlers
        for node in ast.walk(handler)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    ]
    assert "_close_member_run_root_span" in close_calls
    assert "_release_member_run_tracing" in close_calls

    # 失败轮次必须把异常传给 close：否则引擎默认把根 span 记成 OK。
    close_call_nodes = [
        node
        for handler in finally_handlers
        for node in ast.walk(handler)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "_close_member_run_root_span"
    ]
    assert close_call_nodes
    for close_call in close_call_nodes:
        assert "exception" in {keyword.arg for keyword in close_call.keywords}

    # 取消不是成功完成：显式捕获 asyncio.CancelledError 并重抛。
    cancelled_handlers = [
        handler
        for handler in ast.walk(loop)
        if isinstance(handler, ast.ExceptHandler)
        and (
            (isinstance(handler.type, ast.Attribute) and handler.type.attr == "CancelledError")
            or (isinstance(handler.type, ast.Name) and handler.type.id == "CancelledError")
        )
    ]
    assert cancelled_handlers
    assert any(
        isinstance(stmt, ast.Raise) and stmt.exc is None
        for cancelled_handler in cancelled_handlers
        for stmt in cancelled_handler.body
    )


def test_bind_agent_run_trace_attributes_backfills_and_inherits(monkeypatch):
    """Engine-owned root: binding backfills the root and on-start inherits to children."""
    from types import SimpleNamespace

    from opentelemetry import trace
    from opentelemetry.sdk.trace import TracerProvider

    import jiuwenswarm.agents.harness.agent_observability as agent_observability
    from jiuwenswarm.telemetry.span_registry import SpanRegistryProcessor

    provider = TracerProvider()
    try:
        registry = SpanRegistryProcessor(max_spans=32, ttl_seconds=60)
        provider.add_span_processor(registry)
        monkeypatch.setattr(
            "jiuwenswarm.extensions.identity_provider.IdentityStore.get_identity",
            lambda *args, **kwargs: None,
        )
        monkeypatch.setattr(
            agent_observability,
            "_get_unified_runtime",
            lambda: SimpleNamespace(
                is_unified_active=lambda: True,
                tracer_provider=provider,
                span_registry=registry,
            ),
        )

        tracer = provider.get_tracer("test")
        root = tracer.start_span("agent.agent.code.normal.s-1")

        agent_observability.bind_agent_run_trace_attributes(
            root,
            session_id="s-1",
            mode="agent.code.normal",
            channel_id="default",
        )

        # The root opened before the binding; the backfill stamps it in place.
        assert root.attributes["jiuwenclaw.mode"] == "agent.code.normal"
        assert root.attributes["jiuwenclaw.session.id"] == "s-1"
        assert root.attributes["jiuwenclaw.channel.id"] == "default"

        # Spans started after the binding inherit the request-scope values.
        child = tracer.start_span("llm.call", context=trace.set_span_in_context(root))
        assert child.attributes["jiuwenclaw.mode"] == "agent.code.normal"
        assert child.attributes["jiuwenclaw.session.id"] == "s-1"
        child.end()
        root.end()
    finally:
        provider.shutdown()


def test_bind_agent_run_trace_attributes_skips_when_not_unified(monkeypatch):
    from types import SimpleNamespace

    from opentelemetry.sdk.trace import TracerProvider

    import jiuwenswarm.agents.harness.agent_observability as agent_observability

    monkeypatch.setattr(
        agent_observability,
        "_get_unified_runtime",
        lambda: SimpleNamespace(
            is_unified_active=lambda: False,
            tracer_provider=None,
            span_registry=None,
        ),
    )

    provider = TracerProvider()
    try:
        span = provider.get_tracer("test").start_span("agent.agent.s-1")

        agent_observability.bind_agent_run_trace_attributes(
            span,
            session_id="s-1",
            mode="agent",
            channel_id="default",
        )

        assert "jiuwenclaw.mode" not in span.attributes
        span.end()
    finally:
        provider.shutdown()


def test_bind_agent_run_trace_attributes_noop_without_values(monkeypatch):
    from types import SimpleNamespace

    from opentelemetry.sdk.trace import TracerProvider

    import jiuwenswarm.agents.harness.agent_observability as agent_observability
    from jiuwenswarm.telemetry.span_registry import SpanRegistryProcessor

    provider = TracerProvider()
    try:
        registry = SpanRegistryProcessor(max_spans=32, ttl_seconds=60)
        provider.add_span_processor(registry)
        monkeypatch.setattr(
            "jiuwenswarm.extensions.identity_provider.IdentityStore.get_identity",
            lambda *args, **kwargs: None,
        )
        monkeypatch.setattr(
            agent_observability,
            "_get_unified_runtime",
            lambda: SimpleNamespace(
                is_unified_active=lambda: True,
                tracer_provider=provider,
                span_registry=registry,
            ),
        )

        span = provider.get_tracer("test").start_span("agent.agent.s-1")

        agent_observability.bind_agent_run_trace_attributes(span)

        assert "jiuwenclaw.mode" not in span.attributes
        assert "jiuwenclaw.session.id" not in span.attributes
        span.end()
    finally:
        provider.shutdown()


def _observability_helpers():
    from jiuwenswarm.server.runtime.agent_adapter.deep import observability_helpers

    return observability_helpers


def test_run_span_parent_session_kwargs_passes_when_engine_supports(monkeypatch):
    helpers = _observability_helpers()
    monkeypatch.setattr(helpers, "_RUN_SPAN_PARENT_SESSION_SUPPORTED", True)
    assert helpers._run_span_parent_session_kwargs("parent-1") == {
        "parent_session_id": "parent-1"
    }


def test_run_span_parent_session_kwargs_degrades_on_legacy_engine(monkeypatch, caplog):
    helpers = _observability_helpers()
    monkeypatch.setattr(helpers, "_RUN_SPAN_PARENT_SESSION_SUPPORTED", False)
    monkeypatch.setattr(helpers, "_PARENT_SESSION_UNSUPPORTED_WARNED", False)
    # jiuwenswarm 根 logger propagate=False（common/utils.py setup_logger）时，
    # 告警止步于父 logger，caplog 挂在 root 的捕获 handler 收不到；而 setup_logger
    # 未运行的进程里默认 propagate=True，同一条记录会经两条路径进 caplog（2 条）。
    # 把捕获 handler 直接挂到目标 logger 并关掉其传播：两种环境下都恰好捕获 1 条。
    monkeypatch.setattr(helpers.logger, "handlers", [caplog.handler])
    monkeypatch.setattr(helpers.logger, "propagate", False)
    with caplog.at_level("WARNING", logger=helpers.__name__):
        assert helpers._run_span_parent_session_kwargs("parent-1") == {}
        assert helpers._run_span_parent_session_kwargs("parent-2") == {}
    warned = [record for record in caplog.records if "parent_session_id" in record.getMessage()]
    assert len(warned) == 1  # 告警一次，不随请求量放大


def test_run_span_parent_session_kwargs_empty_when_not_reported(monkeypatch):
    helpers = _observability_helpers()
    monkeypatch.setattr(helpers, "_RUN_SPAN_PARENT_SESSION_SUPPORTED", True)
    assert helpers._run_span_parent_session_kwargs("") == {}
    assert helpers._run_span_parent_session_kwargs("   ") == {}


def test_run_span_call_degrades_against_legacy_engine_signature(monkeypatch):
    """Legacy-engine repro: 签名无 parent_session_id 时，helper 必须降级且调用不抛 TypeError。

    直接给旧签名传 parent_session_id 会抛 TypeError（评审指出的合入即炸场景），
    经 helper 降级后同一调用成功。
    """
    import pytest

    import openjiuwen.harness.observability as engine_module

    def legacy_open_agent_run_span(*, session_id="", mode="", request_id=""):
        return None

    monkeypatch.setattr(engine_module, "open_agent_run_span", legacy_open_agent_run_span)
    helpers = _observability_helpers()
    monkeypatch.setattr(helpers, "_RUN_SPAN_PARENT_SESSION_SUPPORTED", None)
    monkeypatch.setattr(helpers, "_PARENT_SESSION_UNSUPPORTED_WARNED", False)

    # 旧引擎真实拒绝该参数（复现评审的最小复现）。
    with pytest.raises(TypeError):
        engine_module.open_agent_run_span(session_id="legacy-s-1", parent_session_id="p")

    # helper 走真实检测（inspect.signature）后降级，同一调用成功。
    kwargs = helpers._run_span_parent_session_kwargs("parent-legacy-1")
    assert kwargs == {}
    engine_module.open_agent_run_span(
        session_id="legacy-s-1", request_id="legacy-r-1", mode="agent", **kwargs
    )


def test_run_span_call_compatible_with_installed_engine():
    """Real-engine contract: helper kwargs must bind to and call the installed openjiuwen.

    旧版引擎（CI 按 uv.lock 安装）下若无降级，这里会复现评审指出的
    TypeError: open_agent_run_span() got an unexpected keyword argument
    'parent_session_id'——正是"合入即让 chat 主链路 100% 失败"的场景。
    """
    import inspect

    from openjiuwen.harness.observability import (
        close_agent_run_span,
        open_agent_run_span,
    )

    helpers = _observability_helpers()
    kwargs = helpers._run_span_parent_session_kwargs("parent-compat-1")
    signature = inspect.signature(open_agent_run_span)
    signature.bind(session_id="compat-s-1", request_id="compat-r-1", mode="agent", **kwargs)

    handle = open_agent_run_span(
        session_id="compat-s-1",
        request_id="compat-r-1",
        mode="agent",
        **kwargs,
    )
    close_agent_run_span(handle, session_id="compat-s-1")


def _agent_observability_module():
    import jiuwenswarm.agents.harness.agent_observability as agent_observability

    return agent_observability


def test_acquire_member_run_tracing_bridges_when_team_holds_provider(monkeypatch):
    """评审意见 1 修复：仅 team 持有 provider 时，桥接 acquire 单 agent tracing。"""
    import openjiuwen.harness.observability as engine_module

    module = _agent_observability_module()
    calls: list[str] = []

    monkeypatch.setattr(engine_module, "is_tracing_enabled", lambda: False)
    monkeypatch.setattr(engine_module, "is_initialized", lambda: True)
    monkeypatch.setattr(
        engine_module,
        "acquire_observability",
        lambda config: calls.append("acquire") or True,
    )
    monkeypatch.setattr(
        engine_module,
        "release_observability",
        lambda: calls.append("release"),
    )

    assert module.acquire_member_run_tracing() is True
    assert calls == ["acquire"]
    module.release_member_run_tracing(True)
    assert calls == ["acquire", "release"]


def test_acquire_member_run_tracing_skips_when_tracing_already_enabled(monkeypatch):
    """开关已开 = 别人持有单 agent tracing：不重复 acquire，也不参与 release。"""
    import openjiuwen.harness.observability as engine_module

    module = _agent_observability_module()
    calls: list[str] = []

    monkeypatch.setattr(engine_module, "is_tracing_enabled", lambda: True)
    monkeypatch.setattr(
        engine_module,
        "acquire_observability",
        lambda config: calls.append("acquire"),
    )
    monkeypatch.setattr(
        engine_module,
        "release_observability",
        lambda: calls.append("release"),
    )

    assert module.acquire_member_run_tracing() is False
    assert calls == []
    module.release_member_run_tracing(False)  # 未持有：不得动引擎状态
    assert calls == []


def test_acquire_member_run_tracing_skips_when_provider_down(monkeypatch):
    """全局观测未启用（provider 未起）时，成员运行不得强拉 provider。"""
    import openjiuwen.harness.observability as engine_module

    module = _agent_observability_module()
    calls: list[str] = []

    monkeypatch.setattr(engine_module, "is_tracing_enabled", lambda: False)
    monkeypatch.setattr(engine_module, "is_initialized", lambda: False)
    monkeypatch.setattr(
        engine_module,
        "acquire_observability",
        lambda config: calls.append("acquire"),
    )

    assert module.acquire_member_run_tracing() is False
    assert calls == []


def test_acquire_member_run_tracing_degrades_when_acquire_fails(monkeypatch):
    """acquire 抛异常时桥接降级为 False，成员执行不因此失败。"""
    import openjiuwen.harness.observability as engine_module

    module = _agent_observability_module()

    def raising_acquire(config):
        raise RuntimeError("provider init refused")

    monkeypatch.setattr(engine_module, "is_tracing_enabled", lambda: False)
    monkeypatch.setattr(engine_module, "is_initialized", lambda: True)
    monkeypatch.setattr(engine_module, "acquire_observability", raising_acquire)

    assert module.acquire_member_run_tracing() is False


def test_member_run_close_exception_kwargs_passes_when_engine_supports(monkeypatch):
    module = _agent_observability_module()
    monkeypatch.setattr(module, "_MEMBER_RUN_CLOSE_EXCEPTION_SUPPORTED", True)
    exc = RuntimeError("boom")
    assert module._member_run_close_exception_kwargs(exc) == {"exception": exc}


def test_member_run_close_exception_kwargs_empty_without_exception(monkeypatch):
    module = _agent_observability_module()
    monkeypatch.setattr(module, "_MEMBER_RUN_CLOSE_EXCEPTION_SUPPORTED", True)
    assert module._member_run_close_exception_kwargs(None) == {}


def test_member_run_close_exception_kwargs_degrades_on_legacy_engine(monkeypatch, caplog):
    """评审意见 2 降级路径：旧引擎丢参告警一次，span 仍正常关闭。"""
    module = _agent_observability_module()
    monkeypatch.setattr(module, "_MEMBER_RUN_CLOSE_EXCEPTION_SUPPORTED", False)
    monkeypatch.setattr(module, "_MEMBER_RUN_CLOSE_EXCEPTION_WARNED", False)
    # 同 parent_session 降级测试：捕获 handler 挂到目标 logger 并关传播，
    # 与根 logger 是否 setup_logger 无关，恰好捕获 1 条。
    monkeypatch.setattr(module.logger, "handlers", [caplog.handler])
    monkeypatch.setattr(module.logger, "propagate", False)
    with caplog.at_level("WARNING", logger=module.__name__):
        assert module._member_run_close_exception_kwargs(RuntimeError("boom")) == {}
        assert module._member_run_close_exception_kwargs(ValueError("boom")) == {}
    warned = [record for record in caplog.records if "close_agent_run_span" in record.getMessage()]
    assert len(warned) == 1  # 告警一次，不随成员轮次放大


def test_member_run_close_call_compatible_with_installed_engine():
    """Real-engine contract: close kwargs must bind to the installed close signature.

    降级参数若与安装引擎签名不匹配（合入即 TypeError），这里直接复现。
    """
    import inspect

    from openjiuwen.harness.observability import close_agent_run_span

    module = _agent_observability_module()
    kwargs = module._member_run_close_exception_kwargs(RuntimeError("compat-boom"))
    signature = inspect.signature(close_agent_run_span)
    signature.bind(None, session_id="compat-s-1", **kwargs)
    close_agent_run_span(None, session_id="compat-s-1", **kwargs)


def test_member_run_root_span_covers_team_only_observability():
    """评审意见 1+2 复现：仅 team 观测开启、无先前单 agent 请求的冷启动成员。

    team 初始化只起共享 provider、不打开单 agent tracing 开关；不桥接时
    ``open_agent_run_span`` 直接短路（agent_tracing=false、member_root_created=
    false）。桥接 acquire 后：失败轮次带异常关闭 → 根 span ERROR + error.type，
    正常轮次 → OK。
    """
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
    from opentelemetry.trace import StatusCode

    import openjiuwen.harness.observability as agent_engine
    from openjiuwen.agent_teams.observability import (
        ObservabilityConfig,
        init_observability,
        shutdown_observability,
    )
    from openjiuwen.harness.observability import (
        close_agent_run_span,
        open_agent_run_span,
    )

    module = _agent_observability_module()

    # 归一化全局状态：其他用例可能已动过 team/agent 观测生命周期。
    shutdown_observability()
    if agent_engine.is_tracing_enabled():
        try:
            agent_engine.release_observability()
        except Exception:  # noqa: BLE001 - 归一化兜底，失败不阻断用例
            pass

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    init_observability(
        ObservabilityConfig(enabled=True, backend="otlp"),
        tracer_provider_override=provider,
        owns_provider=False,
    )
    tracing_bridged = False
    try:
        # 复现前提：team 初始化不打开单 agent tracing 开关。
        assert not agent_engine.is_tracing_enabled()
        # 复现短路：不桥接时成员根 span 静默缺失。
        assert open_agent_run_span(session_id="member-s-1", mode="agent") is None

        tracing_bridged = module.acquire_member_run_tracing()
        assert tracing_bridged is True

        failed_span = open_agent_run_span(session_id="member-s-err", mode="agent")
        assert failed_span is not None
        close_agent_run_span(
            failed_span,
            session_id="member-s-err",
            **module._member_run_close_exception_kwargs(RuntimeError("member run failed")),
        )

        ok_span = open_agent_run_span(session_id="member-s-ok", mode="agent")
        assert ok_span is not None
        close_agent_run_span(ok_span, session_id="member-s-ok")

        roots = {
            span.name: span
            for span in exporter.get_finished_spans()
            if span.name.startswith("agent.")
        }
        failed_root = roots["agent.agent.member-s-err"]
        assert failed_root.status.status_code == StatusCode.ERROR
        assert failed_root.attributes.get("error.type") == "RuntimeError"
        assert failed_root.attributes.get("openjiuwen.trace.complete") is True
        ok_root = roots["agent.agent.member-s-ok"]
        assert ok_root.status.status_code == StatusCode.OK
    finally:
        if tracing_bridged:
            module.release_member_run_tracing(True)
        shutdown_observability()
        provider.shutdown()


def _patch_ordinary_session_config(monkeypatch, module, *, enabled: bool) -> None:
    """桩掉 ``sync_agent_observability`` 的配置来源与运行时副作用。

    模拟普通 agent/code 会话的观测配置：trajectory UI、技能演进与 debug
    force 全部关闭，仅 ``agent_observability.enabled`` 由参数决定。
    """
    from types import SimpleNamespace

    from openjiuwen.extensions.observability.config import ObservabilityConfig

    monkeypatch.setattr(
        module, "get_config", lambda: {"agent_observability": {"enabled": enabled}}
    )
    monkeypatch.setattr(
        module,
        "load_trajectory_store_settings",
        lambda config: SimpleNamespace(enabled=False),
    )
    monkeypatch.setattr(module, "get_skill_evolution_enabled", lambda config: False)
    monkeypatch.setattr(module, "sync_trajectory_runtime", lambda settings, demand=None: None)
    monkeypatch.setattr(module, "shutdown_trajectory_runtime", lambda demand="agent": True)
    # 引擎 acquire 在 provider 已存在时仍会读取 config.enabled，必须返回真实
    # ObservabilityConfig，不能用裸 object()。
    monkeypatch.setattr(
        module, "build_observability_config", lambda *args, **kwargs: ObservabilityConfig()
    )
    monkeypatch.setattr(module, "bind_agentarts_tracer_provider", lambda obs_cfg: None)
    monkeypatch.setattr(module, "_force_ever_enabled", False)
    monkeypatch.setattr(module, "_agent_observability_active", False)


def test_sync_agent_observability_returns_false_when_disabled(monkeypatch):
    """关闭观测的普通会话：sync 判定为 False（评审复查意见 4 的门控依据）。"""
    module = _agent_observability_module()
    _patch_ordinary_session_config(monkeypatch, module, enabled=False)
    shutdown_calls = []
    monkeypatch.setattr(
        module, "shutdown_agent_observability", lambda: shutdown_calls.append("shutdown")
    )

    assert module.sync_agent_observability() is False
    # active 为 False 时不会触发热卸载。
    assert shutdown_calls == []


def test_sync_agent_observability_returns_true_when_enabled(monkeypatch):
    """开启观测的普通会话：sync 判定为 True 并 acquire provider。"""
    module = _agent_observability_module()
    _patch_ordinary_session_config(monkeypatch, module, enabled=True)
    acquired = []
    monkeypatch.setattr(
        module, "acquire_observability", lambda obs_cfg: acquired.append(obs_cfg) or True
    )

    try:
        assert module.sync_agent_observability() is True
        assert acquired
    finally:
        module._agent_observability_active = False


def test_sync_agent_observability_force_overrides_disabled_config(monkeypatch):
    """/debug force 可以越过 disabled 配置拉起观测（sticky 开关置位）。"""
    module = _agent_observability_module()
    _patch_ordinary_session_config(monkeypatch, module, enabled=False)
    acquired = []
    monkeypatch.setattr(
        module, "acquire_observability", lambda obs_cfg: acquired.append(obs_cfg) or True
    )

    try:
        assert module.sync_agent_observability(force=True) is True
        assert acquired
        # force 置位 sticky 开关；monkeypatch teardown 会恢复原值。
        assert module._force_ever_enabled is True
    finally:
        module._agent_observability_active = False


def test_ordinary_session_stays_dark_while_member_run_holds_tracing(monkeypatch):
    """评审复查意见 4 回归：team 成员运行期间，普通会话仍关闭观测。

    仅 team 观测开启（agent_observability.enabled=false）时，成员桥接会
    持有引擎 tracing 开关直到成员轮结束。普通 agent/code 请求（interface_deep
    / commands 的调用模式）必须以自己的 sync 判定门控根 span，不能读到被
    成员打开的全局开关而意外建 span；enabled 配置的正常采集不受门控影响。
    """
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    import openjiuwen.harness.observability as agent_engine
    from openjiuwen.agent_teams.observability import (
        ObservabilityConfig,
        init_observability,
        shutdown_observability,
    )
    from openjiuwen.harness.observability import (
        close_agent_run_span,
        open_agent_run_span,
    )

    module = _agent_observability_module()

    # 归一化全局状态：其他用例可能已动过 team/agent 观测生命周期。
    shutdown_observability()
    if agent_engine.is_tracing_enabled():
        try:
            agent_engine.release_observability()
        except Exception:  # noqa: BLE001 - 归一化兜底，失败不阻断用例
            pass

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    init_observability(
        ObservabilityConfig(enabled=True, backend="otlp"),
        tracer_provider_override=provider,
        owns_provider=False,
    )
    tracing_bridged = False
    ordinary_acquired = False
    try:
        # 普通会话的关闭配置（agent 观测/轨迹/技能演进全关）。
        _patch_ordinary_session_config(monkeypatch, module, enabled=False)

        # interface_deep / commands 修复后的门控模式：sync 判定 + 条件 open。
        enabled = module.sync_agent_observability()
        assert enabled is False
        ordinary_span = (
            open_agent_run_span(session_id="normal-s-1", mode="agent") if enabled else None
        )
        assert ordinary_span is None

        # 成员桥接持有引擎开关（team-only 冷启动成员轮的等价状态）。
        tracing_bridged = module.acquire_member_run_tracing()
        assert tracing_bridged is True
        # 引擎全局开关确实是开的：若普通入口不门控就会误建 span。
        assert agent_engine.is_tracing_enabled()

        # 成员运行期间普通会话仍关闭：配置判定 False → 不 open。
        enabled = module.sync_agent_observability()
        assert enabled is False
        ordinary_span = (
            open_agent_run_span(session_id="normal-s-2", mode="agent") if enabled else None
        )
        assert ordinary_span is None
        assert not any("normal-s" in span.name for span in exporter.get_finished_spans())

        # 成员自己的根 span 不受门控影响（桥接仍有效）。
        member_span = open_agent_run_span(session_id="member-s-1", mode="agent")
        assert member_span is not None
        close_agent_run_span(member_span, session_id="member-s-1")
        assert any("member-s-1" in span.name for span in exporter.get_finished_spans())

        # 成员结束后释放桥接，开关归位，普通会话依旧关闭。
        module.release_member_run_tracing(True)
        tracing_bridged = False
        assert not agent_engine.is_tracing_enabled()
        assert module.sync_agent_observability() is False

        # 对照：同一环境切 enabled 配置后门控放行，正常采集不回归。
        _patch_ordinary_session_config(monkeypatch, module, enabled=True)
        enabled = module.sync_agent_observability()
        assert enabled is True
        ordinary_acquired = agent_engine.is_tracing_enabled()
        ordinary_span = (
            open_agent_run_span(session_id="normal-s-3", mode="agent") if enabled else None
        )
        assert ordinary_span is not None
        close_agent_run_span(ordinary_span, session_id="normal-s-3")
        assert any("normal-s-3" in span.name for span in exporter.get_finished_spans())
    finally:
        module._agent_observability_active = False
        if tracing_bridged:
            module.release_member_run_tracing(True)
        if ordinary_acquired:
            try:
                agent_engine.release_observability()
            except Exception:  # noqa: BLE001 - 归一化兜底，失败不阻断用例
                pass
        shutdown_observability()
        provider.shutdown()
