# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Config-gated lifecycle for single-agent / coding-agent observability.

The non-team counterpart of ``sync_team_observability`` /
``shutdown_team_observability`` in
``jiuwenswarm.agents.harness.team.team_manager``, and symmetric with it: this
module only reads this platform's config and toggles the runtime, while the
tracing mechanics — run root span, the session-keyed fallback that keeps it
reachable from supervisor tasks, agent-tier rail wiring and the sub-agent
dispatch hook — live in the SDK under ``openjiuwen.harness.observability``.

It is kept in a **separate file with its own state and config section** on
purpose, so the existing team scenario is not affected.

Shared-provider caveat (important):
    OpenTelemetry allows exactly ONE global ``TracerProvider`` per process, and
    initialization is a no-op if one already exists. In a process where BOTH
    team and agent observability are enabled, whichever runs first wins; the
    other silently reuses it (its exporter/endpoint/service_name are ignored).
    Provider demands are coordinated inside the SDK, so agent shutdown never
    tears down a provider the team subsystem depends on.
"""

from __future__ import annotations

import inspect
import logging
from dataclasses import dataclass, field
from pathlib import Path
from threading import Lock
from typing import Any

from openjiuwen.harness.observability import (
    acquire_observability,
    release_observability,
)

from jiuwenswarm.agents.harness.observability_runtime import (
    bind_agentarts_tracer_provider,
    build_observability_config,
)
from jiuwenswarm.common.config import (
    get_config,
    get_skill_evolution_enabled,
)
from jiuwenswarm.common.utils import get_user_workspace_dir
from jiuwenswarm.observability.config import load_trajectory_store_settings
from jiuwenswarm.observability.runtime import (
    shutdown_trajectory_runtime,
    sync_trajectory_runtime,
)

logger = logging.getLogger(__name__)

# Tracks whether observability is currently active so we can detect config
# toggles (enabled -> disabled or vice-versa) and init / shutdown accordingly
# on each single-agent request.
_agent_observability_active: bool = False

# Sticky flag: once any single-agent request has force-enabled observability
# (e.g. a ``/debug`` run with ``debug_trace.<mode>.otel_enabled``), we never
# auto-teardown the provider for the rest of the process. OTel allows only one
# global TracerProvider and re-init after shutdown is fragile, so a /debug
# toggle must not churn init/shutdown across alternating requests. The normal
# config-gated path (agent_observability.enabled hot-reload) is unaffected
# unless force was ever used.
_force_ever_enabled: bool = False

# When the shared provider is owned by the unified telemetry runtime (relay
# injects OTEL env), the SDK init path ignores agent-side exporter settings,
# so local jsonl output stops. Attaching the file exporter as a fan-out span
# processor keeps jsonl flowing alongside the unified OTLP export.
_file_exporter_fanout: Any | None = None
_file_exporter_fanout_config: tuple[Path, int, int] | None = None
_file_exporter_fanout_users: set[str] = set()
_file_exporter_fanout_lock = Lock()


def _attach_file_exporter_fanout(
    traces_dir: str, cfg: Any, *, runtime: str = "agent"
) -> None:
    with _file_exporter_fanout_lock:
        _attach_file_exporter_fanout_locked(traces_dir, cfg, runtime)


def _attach_file_exporter_fanout_locked(traces_dir: str, cfg: Any, runtime: str) -> None:
    global _file_exporter_fanout, _file_exporter_fanout_config
    default_max_bytes = 512 * 1024 * 1024
    if _file_exporter_fanout is not None:
        # File output follows the shared provider's first-writer configuration.
        # Warn once when a new user asks for settings we cannot apply to it.
        if runtime not in _file_exporter_fanout_users and _file_exporter_fanout_config is not None:
            active_dir, active_retention, active_max_bytes = _file_exporter_fanout_config
            requested = (
                Path(traces_dir).resolve(),
                int(cfg.get("file_retention_days", 7)),
                int(cfg.get("file_max_total_bytes", default_max_bytes)),
            )
            if requested != _file_exporter_fanout_config:
                logger.warning(
                    "[AgentObservability] %s requested traces_dir=%s retention_days=%s "
                    "max_total_bytes=%s, but the shared file exporter uses traces_dir=%s "
                    "retention_days=%s max_total_bytes=%s; the first configuration remains active",
                    runtime,
                    traces_dir,
                    requested[1],
                    requested[2],
                    active_dir,
                    active_retention,
                    active_max_bytes,
                )
        _file_exporter_fanout_users.add(runtime)
        return
    try:
        from opentelemetry import trace
        from opentelemetry.sdk.trace.export import BatchSpanProcessor

        from openjiuwen.extensions.observability.file_exporter import TraceFileExporter
        from openjiuwen.extensions.observability.runtime import SafeSpanProcessor
        from openjiuwen.extensions.observability.setup import is_initialized

        if not is_initialized():
            return
        retention_days = int(cfg.get("file_retention_days", 7))
        max_total_bytes = int(cfg.get("file_max_total_bytes", default_max_bytes))
        exporter_config = (Path(traces_dir).resolve(), retention_days, max_total_bytes)
        exporter_kwargs: dict[str, Any] = {
            "root_dir": traces_dir,
            "retention_days": retention_days,
        }
        init_params = inspect.signature(TraceFileExporter.__init__).parameters
        if "max_total_bytes" in init_params or any(
            param.kind == inspect.Parameter.VAR_KEYWORD for param in init_params.values()
        ):
            exporter_kwargs["max_total_bytes"] = max_total_bytes
        exporter = TraceFileExporter(**exporter_kwargs)
        # 注册并持有包装层（SafeSpanProcessor）而非内层 BatchSpanProcessor：
        # provider 上真正挂的是适配器，on_end 只在适配器自身的 _shutdown_called
        # 置位后才短路——持有内层时对其 shutdown 无法让适配器停转（评审 CR-002）。
        # 直接在全局 provider 上注册：unified runtime 初始化时会
        # set_tracer_provider，与 runtime.add_span_processors 内部使用的是同一
        # 个 provider；自持引用的幂等判断（is not None）强于其对象身份去重。
        adapter = SafeSpanProcessor(BatchSpanProcessor(exporter))
        trace.get_tracer_provider().add_span_processor(adapter)
        _file_exporter_fanout = adapter
        _file_exporter_fanout_config = exporter_config
        _file_exporter_fanout_users.add(runtime)
        logger.info(
            "[AgentObservability] file exporter attached as fan-out processor: traces_dir=%s",
            traces_dir,
        )
    except Exception as exc:
        logger.warning("[AgentObservability] file exporter fan-out failed: %s", exc)


def _release_file_exporter_fanout(runtime: str) -> None:
    global _file_exporter_fanout, _file_exporter_fanout_config
    with _file_exporter_fanout_lock:
        _file_exporter_fanout_users.discard(runtime)
        if _file_exporter_fanout_users or _file_exporter_fanout is None:
            return
        try:
            # Keep the SafeSpanProcessor shutdown gate: the provider has no
            # remove API, so its registered adapter must stop accepting spans.
            _file_exporter_fanout.shutdown()
            _file_exporter_fanout = None
            _file_exporter_fanout_config = None
        except Exception as exc:
            # Retain the adapter on failure to avoid stacking another exporter.
            logger.warning("[AgentObservability] file exporter fan-out shutdown failed: %s", exc)


def sync_agent_observability(*, force: bool = False) -> bool:
    """Synchronize single-agent observability state with current config.

    Called before each ``Runner.run_agent_streaming`` / ``Runner.run_agent`` so
    that hot-reloading the ``agent_observability.enabled`` flag takes effect
    immediately:

    * disabled -> enabled : acquire the provider (or reuse if already up)
    * enabled -> disabled : ``shutdown_agent_observability()``
    * unchanged           : no-op

    Evolution also requests the provider when the explicit switch is disabled.

    ``force=True`` (set by a ``/debug`` run when ``debug_trace.<mode>.otel_enabled``
    is true) treats ``want_enabled`` as true regardless of config, so a debug
    request can pull up OTel even when ``agent_observability.enabled`` is false.
    Once force is ever used, the provider stays up for the process (sticky — see
    ``_force_ever_enabled``) to avoid init/shutdown churn across alternating
    requests; the normal config hot-reload teardown is unchanged when evolution
    is disabled.

    Returns:
        Whether observability should be open for *this* request. Callers that
        gate a run root span on the verdict must not consult the process-wide
        tracing flag directly: a remote member run may legitimately hold the
        engine tracing flag (team-only observability) while ordinary sessions
        run with observability disabled, so this per-request config verdict is
        authoritative for whether a root span may be opened.
    """
    global _agent_observability_active, _force_ever_enabled

    config = get_config()
    cfg = config.get("agent_observability", {}) or {}
    trajectory_settings = load_trajectory_store_settings(config)
    evolution_requested = get_skill_evolution_enabled(config)
    want_enabled = (
        bool(cfg.get("enabled", False))
        or trajectory_settings.enabled
        or evolution_requested
        or force
        or _force_ever_enabled
    )
    if force:
        _force_ever_enabled = True

    if not want_enabled:
        try:
            sync_trajectory_runtime(trajectory_settings, demand="agent")
        except Exception as exc:
            logger.warning("[AgentObservability] trajectory runtime stop failed: %s", exc)
        if _agent_observability_active:
            shutdown_agent_observability()
        return False

    try:
        traces_dir = str(cfg.get("traces_dir") or get_user_workspace_dir() / ".trace")
        obs_cfg = build_observability_config(
            cfg,
            service_name="jiuwenswarm-agent",
            default_backend="otlp",
            traces_dir=traces_dir,
        )
        bind_agentarts_tracer_provider(obs_cfg)
        provider_existed = acquire_observability(obs_cfg)
        was_active = _agent_observability_active
        _agent_observability_active = True
        try:
            sync_trajectory_runtime(trajectory_settings, demand="agent")
        except Exception as exc:
            # The trajectory read store is an optional fan-out. Existing file,
            # OTLP and Langfuse exporters must keep the Agent path available.
            logger.warning("[AgentObservability] trajectory runtime init failed: %s", exc)
        if not was_active:
            if provider_existed:
                logger.info(
                    "[AgentObservability] reusing existing observability provider "
                    "(owned by another subsystem)"
                )
                if cfg.get("exporter", "otlp_grpc") == "file":
                    _attach_file_exporter_fanout(traces_dir, cfg)
            elif cfg.get("exporter", "otlp_grpc") == "file":
                logger.info(
                    "[AgentObservability] enabled: exporter=%s traces_dir=%s",
                    cfg.get("exporter", "otlp_grpc"),
                    traces_dir,
                )
            else:
                logger.info(
                    "[AgentObservability] enabled: exporter=%s endpoint=%s",
                    cfg.get("exporter", "otlp_grpc"),
                    cfg.get("endpoint", "http://localhost:4317"),
                )
    except Exception as exc:
        _agent_observability_active = False
        if evolution_requested:
            raise RuntimeError(
                "Agent evolution observability initialization failed"
            ) from exc
        logger.warning("[AgentObservability] init failed: %s", exc)
    return True


def shutdown_agent_observability() -> None:
    """Shutdown single-agent observability (on disable or process exit)."""
    global _agent_observability_active
    try:
        if not shutdown_trajectory_runtime(demand="agent"):
            logger.warning("[AgentObservability] trajectory runtime did not drain cleanly")
    except Exception as exc:
        logger.warning("[AgentObservability] trajectory runtime shutdown failed: %s", exc)
    _release_file_exporter_fanout("agent")
    if not _agent_observability_active:
        return
    try:
        release_observability()
        _agent_observability_active = False
        logger.info("[AgentObservability] disabled")
    except Exception as exc:
        logger.warning("[AgentObservability] shutdown failed: %s", exc)


def acquire_member_run_tracing() -> bool:
    """Hold single-agent tracing for a remote member execution round.

    冷启动的远程成员进程可能只初始化了 team 观测：共享 provider 已就绪，但
    ``open_agent_run_span`` 以单 agent tracing 开关短路，team 初始化不置位该
    开关，成员根 span 因此静默缺失。这里仅在“开关未开且共享 provider 已就绪”
    时补一次 acquire，让成员根 span 真正创建；开关已开（别人持有，不重复
    acquire）或全局观测未启用（不为成员运行强拉 provider）都返回 False。

    Returns:
        True 表示本次调用持有了 demand，调用方必须在成员执行轮结束后调用
        :func:`release_member_run_tracing` 释放；False 表示无事可做或不可桥接。
    """
    try:
        from openjiuwen.extensions.observability.config import ObservabilityConfig
        from openjiuwen.harness.observability import (
            acquire_observability as _engine_acquire,
            is_initialized as _engine_initialized,
            is_tracing_enabled as _engine_tracing_enabled,
        )
    except Exception as exc:
        logger.debug("[AgentObservability] member run tracing bridge unavailable: %s", exc)
        return False
    try:
        if _engine_tracing_enabled():
            return False
        if not _engine_initialized():
            return False
        # Provider 已就绪时引擎忽略 acquire 的 config，这里只需要 demand + 开关。
        _engine_acquire(ObservabilityConfig())
        return True
    except Exception as exc:
        logger.warning("[AgentObservability] member run tracing bridge failed: %s", exc)
        return False


def release_member_run_tracing(acquired: bool) -> None:
    """Release the single-agent tracing demand acquired for a member run.

    只释放 :func:`acquire_member_run_tracing` 返回 True 时持有的 demand；
    provider 是否真的关闭由 SDK 的 demand 计数决定，team 仍持有时不卸载。
    """
    if not acquired:
        return
    try:
        from openjiuwen.harness.observability import release_observability as _engine_release

        _engine_release()
    except Exception as exc:
        logger.warning("[AgentObservability] member run tracing release failed: %s", exc)


# close_agent_run_span 的 exception 参数在 uv.lock 锁定 rev 与配套 PR 中均已
# 存在，但更早的已发布版本（0.1.21 一线）没有。检测结果按进程缓存，避免每轮
# 成员执行反射签名；不支持时丢参降级并按进程告警一次，span 仍正常关闭。
_MEMBER_RUN_CLOSE_EXCEPTION_SUPPORTED: bool | None = None
_MEMBER_RUN_CLOSE_EXCEPTION_WARNED = False


def _close_agent_run_span_supports_exception() -> bool:
    """Whether the installed openjiuwen close_agent_run_span accepts exception."""
    global _MEMBER_RUN_CLOSE_EXCEPTION_SUPPORTED
    if _MEMBER_RUN_CLOSE_EXCEPTION_SUPPORTED is not None:
        return _MEMBER_RUN_CLOSE_EXCEPTION_SUPPORTED
    supported = False
    try:
        from openjiuwen.harness.observability import close_agent_run_span

        supported = "exception" in inspect.signature(close_agent_run_span).parameters
    except Exception:
        supported = False
    _MEMBER_RUN_CLOSE_EXCEPTION_SUPPORTED = supported
    return supported


def _member_run_close_exception_kwargs(exception: BaseException | None) -> dict[str, Any]:
    """Build the exception kwargs for close_agent_run_span with legacy degradation.

    失败轮次必须把异常传给引擎，让根 span 记 ERROR（error.type + exception
    事件）而不是默认 OK；引擎签名不支持该参数时丢参并按进程告警一次，至少
    保证 span 正常关闭，openjiuwen 升级后自动恢复上报。
    """
    global _MEMBER_RUN_CLOSE_EXCEPTION_WARNED
    if exception is None:
        return {}
    if _close_agent_run_span_supports_exception():
        return {"exception": exception}
    if not _MEMBER_RUN_CLOSE_EXCEPTION_WARNED:
        _MEMBER_RUN_CLOSE_EXCEPTION_WARNED = True
        logger.warning(
            "openjiuwen close_agent_run_span has no exception parameter; "
            "failed member run root spans close without error status until openjiuwen is upgraded"
        )
    return {}


# The dev-stable telemetry integration still exposes this legacy run-root API.
# New Trace paths import open/close_agent_run_span from the AgentCore SDK instead.
def _get_unified_runtime() -> Any:
    from jiuwenswarm.telemetry import get_telemetry_runtime

    return get_telemetry_runtime()


@dataclass
class _LegacyRunSpanHandle:
    root_span: Any
    binding: Any
    trace_bindings: Any
    _lock: Lock = field(default_factory=Lock, repr=False)
    _closed: bool = False

    def get_span_context(self) -> Any:
        return self.root_span.get_span_context()

    def claim_close(self) -> bool:
        with self._lock:
            if self._closed:
                return False
            self._closed = True
            return True


def open_agent_run_span(
    *, session_id: str = "", request_id: str = "", channel_id: str = "", mode: str = ""
) -> _LegacyRunSpanHandle | None:
    """Open a run root for the retained dev-stable telemetry integration."""
    try:
        return _open_legacy_agent_run_span(
            session_id=session_id, request_id=request_id, channel_id=channel_id, mode=mode
        )
    except Exception as exc:
        logger.warning("[AgentObservability] open root span failed: %s", exc)
        return None


def _open_legacy_agent_run_span(
    *, session_id: str, request_id: str, channel_id: str, mode: str
) -> _LegacyRunSpanHandle | None:
    """Build the legacy run span; clean up a started span on failure."""
    from opentelemetry.trace import SpanKind

    from openjiuwen.agent_teams.observability.span_context import set_team_span
    from openjiuwen.extensions.observability.setup import get_tracer, is_initialized
    from openjiuwen.extensions.observability.semconv import LANGFUSE_SESSION_ID
    from openjiuwen.extensions.observability.span_context import (
        set_current_session_id,
        set_root_span,
    )

    from jiuwenswarm.extensions.identity_provider import IdentityStore
    from jiuwenswarm.telemetry.attributes import (
        APP_ID,
        DOMAIN_ID,
        GEN_AI_CONVERSATION_ID,
        JIUWENCLAW_APP_ID,
        JIUWENCLAW_CHANNEL_ID,
        JIUWENCLAW_DOMAIN_ID,
        JIUWENCLAW_MODE,
        JIUWENCLAW_REQUEST_ID,
        JIUWENCLAW_SESSION_ID,
        JIUWENCLAW_USER_ID,
        USER_ID,
    )

    runtime = _get_unified_runtime()
    unified = bool(runtime.is_unified_active())
    if unified:
        if runtime.tracer_provider is None:
            return None
        tracer = runtime.tracer_provider.get_tracer("jiuwenswarm.agent")
    else:
        if not is_initialized() or not _agent_observability_active:
            return None
        tracer = get_tracer("jiuwenswarm.agent")
    normalized_mode = (mode or "").strip()
    normalized_session = (session_id or "").strip()
    name = (
        f"agent.{normalized_mode}.{normalized_session}"
        if normalized_mode and normalized_session
        else f"agent.{normalized_mode}.run" if normalized_mode
        else f"agent.run.{normalized_session}" if normalized_session
        else "agent.run"
    )
    span = tracer.start_span(name=name, kind=SpanKind.SERVER)
    binding = None
    try:
        try:
            identity = IdentityStore.get_identity()
        except Exception:
            identity = None
        attributes = {
            LANGFUSE_SESSION_ID: session_id or "",
            GEN_AI_CONVERSATION_ID: session_id or "",
            JIUWENCLAW_SESSION_ID: session_id or "",
            JIUWENCLAW_REQUEST_ID: request_id or "",
            JIUWENCLAW_CHANNEL_ID: channel_id or "",
            JIUWENCLAW_MODE: mode or "",
            # Legacy key kept for compatibility with existing dashboards.
            "jiuwenswarm.mode": mode or "",
        }
        for primary, alias, value in (
            (USER_ID, JIUWENCLAW_USER_ID, getattr(identity, "user_id", None)),
            (DOMAIN_ID, JIUWENCLAW_DOMAIN_ID, getattr(identity, "domain_id", None)),
            (APP_ID, JIUWENCLAW_APP_ID, getattr(identity, "app_id", None)),
        ):
            if value not in (None, ""):
                attributes[primary] = value
                attributes[alias] = value
        for key, value in attributes.items():
            try:
                span.set_attribute(key, value)
            except (TypeError, ValueError) as exc:
                logger.debug("[AgentObservability] root attribute rejected: key=%s error=%s", key, exc)
        set_team_span(span, team_name="single-agent")
        set_root_span(span, session_id=session_id)
        set_current_session_id(session_id)
        try:
            binding = runtime.trace_bindings.bind(session_id, request_id, span)
        except Exception as exc:
            logger.warning("[AgentObservability] root binding failed: %s", exc)
        if unified and runtime.span_registry is not None:
            try:
                runtime.span_registry.bind_trace_attributes(span.get_span_context().trace_id, attributes)
            except Exception as exc:
                logger.debug("[AgentObservability] trace attribute binding failed: %s", exc)
        return _LegacyRunSpanHandle(span, binding, runtime.trace_bindings)
    except Exception as exc:
        if binding is not None:
            try:
                runtime.trace_bindings.remove(binding)
            except Exception as cleanup_error:
                logger.debug("[AgentObservability] root binding cleanup failed: %s", cleanup_error)
        try:
            from openjiuwen.agent_teams.observability.span_context import clear_team_span, get_team_span

            if get_team_span() is span:
                clear_team_span()
        except Exception as cleanup_error:
            logger.debug("[AgentObservability] team span cleanup failed: %s", cleanup_error)
        try:
            from openjiuwen.extensions.observability.span_context import (
                clear_current_request_id,
                clear_current_session_id,
                clear_root_span,
            )

            clear_root_span(session_id=session_id, expected_span=span)
            clear_current_session_id()
            clear_current_request_id()
        except Exception as cleanup_error:
            logger.debug("[AgentObservability] root context cleanup failed: %s", cleanup_error)
        try:
            span.end()
        except Exception as cleanup_error:
            logger.debug("[AgentObservability] failed root span end failed: %s", cleanup_error)
        logger.warning("[AgentObservability] open root span failed: %s", exc)
        return None


def close_agent_run_span(handle: Any, *, session_id: str = "") -> None:
    """End a legacy root handle or a raw span without disrupting the caller."""
    if handle is None:
        return
    if isinstance(handle, _LegacyRunSpanHandle) and not handle.claim_close():
        return
    root_span = handle.root_span if isinstance(handle, _LegacyRunSpanHandle) else handle
    if isinstance(handle, _LegacyRunSpanHandle) and handle.binding is not None:
        try:
            handle.trace_bindings.remove(handle.binding)
        except Exception as exc:
            logger.debug("[AgentObservability] trace binding remove failed: %s", exc)
    try:
        from openjiuwen.agent_teams.observability.span_context import (
            cascade_close_children,
            clear_team_span,
            flush_child_spans,
            get_team_span,
        )
    except Exception as exc:
        logger.warning("[AgentObservability] close helpers unavailable: %s", exc)
        try:
            root_span.end()
        except Exception as end_error:
            logger.debug("[AgentObservability] fallback root span end failed: %s", end_error)
        return

    try:
        owns_context = get_team_span() is root_span
    except Exception as exc:
        logger.debug("[AgentObservability] current root lookup failed: %s", exc)
        owns_context = False
    if owns_context:
        try:
            cascade_close_children()
        except Exception as exc:
            logger.debug("[AgentObservability] cascade_close_children failed: %s", exc)
    try:
        flush_child_spans(trace_id=root_span.get_span_context().trace_id)
    except Exception as exc:
        logger.debug("[AgentObservability] flush_child_spans failed: %s", exc)
    try:
        root_span.end()
    except Exception as exc:
        logger.debug("[AgentObservability] end root span failed: %s", exc)
    if owns_context:
        try:
            clear_team_span()
        except Exception as exc:
            logger.debug("[AgentObservability] clear team span failed: %s", exc)
    try:
        from openjiuwen.extensions.observability.span_context import (
            clear_current_request_id,
            clear_current_session_id,
            clear_root_span,
        )

        clear_root_span(session_id=session_id, expected_span=root_span)
        clear_current_session_id()
        clear_current_request_id()
    except Exception as exc:
        logger.debug("[AgentObservability] clear root context failed: %s", exc)


def bind_agent_run_trace_attributes(
    span: Any,
    *,
    session_id: str = "",
    mode: str = "",
    channel_id: str = "",
) -> None:
    """Bind request-scope trace attributes onto an engine-owned run root.

    The engine's ``openjiuwen.harness.observability.open_agent_run_span`` owns
    the run root lifecycle but does not bind this platform's trace attributes;
    hosts that open the engine root without an incoming wire request — a remote
    teammate execution loop runs process-internally, so no request binding has
    ever populated the trace attributes — call this so the request-scope values
    (mode, session identity) still reach child spans via the registry's on-start
    inheritance and in-flight backfill. Empty values are skipped.
    """
    try:
        if span is None:
            return
        runtime = _get_unified_runtime()
        if not runtime.is_unified_active() or runtime.span_registry is None:
            return
        from jiuwenswarm.extensions.identity_provider import IdentityStore
        from jiuwenswarm.telemetry.attributes import (
            APP_ID,
            DOMAIN_ID,
            JIUWENCLAW_APP_ID,
            JIUWENCLAW_CHANNEL_ID,
            JIUWENCLAW_DOMAIN_ID,
            JIUWENCLAW_MODE,
            JIUWENCLAW_SESSION_ID,
            JIUWENCLAW_USER_ID,
            USER_ID,
        )

        try:
            identity = IdentityStore.get_identity()
        except Exception:
            identity = None
        attributes: dict[str, Any] = {}
        for key, value in (
            (JIUWENCLAW_SESSION_ID, session_id),
            (JIUWENCLAW_CHANNEL_ID, channel_id),
            (JIUWENCLAW_MODE, mode),
            # Legacy key kept for compatibility with existing dashboards.
            ("jiuwenswarm.mode", mode),
            (USER_ID, getattr(identity, "user_id", None)),
            (JIUWENCLAW_USER_ID, getattr(identity, "user_id", None)),
            (DOMAIN_ID, getattr(identity, "domain_id", None)),
            (JIUWENCLAW_DOMAIN_ID, getattr(identity, "domain_id", None)),
            (APP_ID, getattr(identity, "app_id", None)),
            (JIUWENCLAW_APP_ID, getattr(identity, "app_id", None)),
        ):
            if value not in (None, ""):
                attributes[key] = value
        if not attributes:
            return
        runtime.span_registry.bind_trace_attributes(
            span.get_span_context().trace_id, attributes
        )
    except Exception as exc:
        logger.debug("[AgentObservability] run trace attribute binding failed: %s", exc)
