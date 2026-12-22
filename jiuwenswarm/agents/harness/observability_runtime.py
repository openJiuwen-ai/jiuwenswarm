# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Map JiuwenSwarm settings and bind an active AgentArts provider to the SDK.

Provider lifecycle itself lives in the SDK: each runtime acquires and releases
its own demand (``openjiuwen.harness.observability`` for single agent,
``openjiuwen.agent_teams.observability`` for Team) and the shared coordinator in
``openjiuwen.extensions.observability.demand`` keeps one runtime's shutdown from
tearing down a provider the other still needs. What remains here is the part the
SDK cannot own: turning this platform's ``config.yaml`` section into an
``ObservabilityConfig`` and selecting the provider installed by its host probe.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Mapping
from threading import Lock
from typing import Any

logger = logging.getLogger(__name__)

# 记忆插件自建的子 Span 只由 SpanRegistryProcessor 补三个请求字段，而它此前只有
# 统一 telemetry 装自己的 provider 时才挂上：仅本地轨迹、复用宿主/统一 provider、
# 或 agent-core 早于 telemetry 初始化时，插件子 Span 都会缺字段。
_SPAN_REGISTRY_LOCK = Lock()
_SPAN_REGISTRY: Any | None = None
# 只用来读 SDK provider 当前扇出的处理器列表，不产生任何 Span。
_PROBE_TRACER_NAME = "jiuwenswarm.telemetry.span_registry"


def _attached_span_processors() -> tuple[Any, ...]:
    """Return the processors the SDK tracer currently fans out to."""
    from openjiuwen.extensions.observability.setup import get_tracer

    try:
        tracer = get_tracer(_PROBE_TRACER_NAME)
    except Exception:  # noqa: BLE001 - 观测性装配不得影响业务
        return ()
    multi = getattr(tracer, "span_processor", None) or getattr(
        tracer, "_span_processor", None
    )
    processors = getattr(multi, "_span_processors", None)
    if isinstance(processors, (tuple, list)):
        return tuple(processors)
    return ()


def ensure_span_registry_processor(config: Any) -> None:
    """保证 SDK 实际使用的 provider 上恰好挂着一个仍在工作的 SpanRegistryProcessor。

    插件的记忆子 Span 取自 SDK 运行时的 tracer，所以处理器必须挂在那个 provider
    上，而不是全局 provider（它可能属于宿主 wheel 或统一 telemetry）。装配走 SDK
    自己的处理器注册入口：按对象身份去重、并用 SafeSpanProcessor 隔离处理器失败；
    provider 上已有仍在工作的注册表（统一 telemetry 装的，或上一次调用装的）时直接
    跳过，不重复注册，也不必为每个请求重新装配。

    借用宿主 provider 时 shutdown_observability 只关掉本进程装的包装器、宿主仍持有
    它：已关闭的适配器不再转发 Span，必须当作不存在重新装一个，否则重开同一个
    provider 后记忆子 Span 又会缺字段。
    """

    from openjiuwen.extensions.observability.runtime import SafeSpanProcessor
    from openjiuwen.extensions.observability.setup import (
        init_observability,
        is_initialized,
    )

    from jiuwenswarm.telemetry.span_registry import SpanRegistryProcessor

    global _SPAN_REGISTRY
    if not is_initialized():
        return
    with _SPAN_REGISTRY_LOCK:
        for processor in _attached_span_processors():
            # SDK 注册额外处理器时会包一层 SafeSpanProcessor。
            if not isinstance(
                getattr(processor, "_processor", processor), SpanRegistryProcessor
            ):
                continue
            # 关闭标志只由 SDK 的包装器维护，用它的实际类型判定，别猜属性来源。
            if isinstance(processor, SafeSpanProcessor) and processor._shutdown_called:
                continue
            return
        if _SPAN_REGISTRY is None:
            _SPAN_REGISTRY = SpanRegistryProcessor(max_spans=4096, ttl_seconds=900)
        try:
            init_observability(config, additional_span_processors=(_SPAN_REGISTRY,))
        except Exception as exc:  # noqa: BLE001 - 补字段是旁路，装配失败不得影响请求
            logger.warning("[Observability] span registry attach failed: %s", exc)


def bind_agentarts_tracer_provider(config: Any) -> bool:
    """Keep AgentCore parents on the provider installed by the AgentArts wheel.

    AgentCore otherwise creates a private provider even when a global provider
    exists. The wheel's LLM/tool spans then reference parents exported only to
    the private provider's local destination.
    """
    if os.getenv("agentarts_agentops_otel_agent_apm_enable", "false").strip().lower() != "true":
        return False

    from opentelemetry import trace
    from opentelemetry.sdk.trace import TracerProvider
    from openjiuwen.extensions.observability.setup import (
        init_observability,
        is_initialized,
    )

    provider = trace.get_tracer_provider()
    if not isinstance(provider, TracerProvider):
        return False
    # The wheel owns export and shutdown. SDK demand registration below still
    # installs the agent/team callbacks and trajectory processors as usual.
    # Let the SDK check identity/ownership under its initialization lock instead
    # of choosing an error-handling path from a stale is_initialized() snapshot.
    try:
        init_observability(config, tracer_provider_override=provider, owns_provider=False)
    except RuntimeError:
        if not is_initialized():
            # A real initialization failure must reach the caller's error path.
            raise
        # An existing private/other provider, including one initialized while
        # we were binding, keeps its original lifecycle.
        return False
    return True


def build_observability_config(
    config: Mapping[str, Any],
    *,
    service_name: str,
    default_exporter: str = "otlp_grpc",
    default_endpoint: str = "http://localhost:4317",
    default_backend: str = "langfuse",
    traces_dir: str,
) -> Any:
    """Build the SDK config for one runtime without initializing the provider."""
    from openjiuwen.extensions.observability.config import ObservabilityConfig

    optional_fields: dict[str, Any] = {}
    if "file_max_total_bytes" in getattr(ObservabilityConfig, "model_fields", {}):
        optional_fields["file_max_total_bytes"] = config.get(
            "file_max_total_bytes",
            512 * 1024 * 1024,
        )

    return ObservabilityConfig(
        enabled=True,
        service_name=config.get("service_name", service_name),
        exporter=config.get("exporter", default_exporter),
        endpoint=config.get("endpoint", default_endpoint),
        backend=config.get("backend", default_backend),
        sample_rate=config.get("sample_rate", 1.0),
        max_attributes=config.get("max_attributes", 200),
        attribute_value_max_length=config.get("attribute_value_max_length", 10240),
        redact_prompts=config.get("redact_prompts", False),
        redact_completions=config.get("redact_completions", False),
        langfuse_public_key=config.get("langfuse_public_key", ""),
        langfuse_secret_key=config.get("langfuse_secret_key", ""),
        traces_dir=config.get("traces_dir") or traces_dir,
        file_retention_days=config.get("file_retention_days", 7),
        **optional_fields,
    )
