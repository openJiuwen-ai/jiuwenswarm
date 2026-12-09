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
    call the helpers explicitly.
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
