# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Shared JiuwenSwarm observability policy and SDK config mapping.

Provider lifecycle itself lives in the SDK: each runtime acquires and releases
its own demand (``openjiuwen.harness.observability`` for single agent,
``openjiuwen.agent_teams.observability`` for Team) and the shared coordinator in
``openjiuwen.extensions.observability.demand`` keeps one runtime's shutdown from
tearing down a provider the other still needs. What remains here is the part the
SDK cannot own: mapping ``config.yaml`` to ``ObservabilityConfig`` and applying
its unified export switch to all demands acquired by this platform.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Mapping
from typing import Any

logger = logging.getLogger(__name__)

# Serialize both platform entry points, including plugin leases and shutdown.
# Never take an entry-point-specific lock while holding this lock.
observability_state_lock = threading.RLock()
# One-shot guard for the file soft-disable warning: the config builder runs on
# every request, so an unfired dedupe would flood the log with one WARNING per
# request for the whole process lifetime.
_file_soft_disable_warned: bool = False
# Only successfully acquired Swarm demands belong here. SDK callers outside
# Swarm retain their own export intent. Values are independent debug overrides.
_export_overrides: dict[str, bool] = {}


def sync_observability_export_policy(enabled: bool, *, file_blocked: bool = False) -> None:
    """Refresh every acquired Swarm demand from the shared config switch.

    Caller holds ``observability_state_lock`` through acquire/release as well,
    so another entry point cannot publish an older config halfway through sync.

    Args:
        enabled: The raw explicit-switch state, exactly as resolved from the
            section (the caller does NOT pre-filter it for the file backend).
        file_blocked: Whether the trace exporter is the soft-disabled file
            backend. Applied here uniformly — after the debug force override
            is OR-ed in — because the soft-disable is not bypassable.
    """
    from openjiuwen.extensions.observability.demand import set_export_demand

    for runtime, force_export in _export_overrides.items():
        set_export_demand(runtime, (enabled or force_export) and not file_blocked)


def remember_observability_demand(runtime: str, *, force_export: bool = False) -> None:
    """Record a successful acquire; caller holds the shared state lock."""
    _export_overrides[runtime] = force_export


def forget_observability_demand(runtime: str) -> None:
    """Forget a successfully released demand under the shared state lock."""
    _export_overrides.pop(runtime, None)


def is_trace_file_export(section: Mapping[str, Any]) -> bool:
    """Return whether the trace ``exporter`` selects the retired file backend.

    The file jsonl trace export is soft-disabled on this host: the value is
    still accepted (existing configs keep loading) but it no longer opens the
    export gate, so no ``traces-*.jsonl`` is written whatever the switch.
    The telemetry-logs file exporter and the SQLite trajectory data plane are
    separate signals and stay unaffected.
    """
    return str(section.get("exporter") or "").strip().lower() == "file"


# Exporter the process's shared provider was FIRST built with. OTel allows no
# processor removal, so hot-reloading the exporter value only refreshes the
# export gate — the installed exporter stays until the process restarts. When
# that installed exporter is the file backend, every export decision must keep
# the gate closed: reopening it on a later config change would silently make
# the still-installed file exporter write jsonl again (and send nothing over
# OTLP). ``None`` until the first provider build is observed.
_provider_exporter: str | None = None


def provider_exporter_is_file() -> bool:
    """Return whether the installed provider was built with the file backend."""
    return _provider_exporter == "file"


def trace_file_export_blocked(section: Mapping[str, Any]) -> bool:
    """Return whether the file soft-disable applies to the export gate now.

    True when either the current config selects the file backend or the
    provider this process already installed was built with it (the exporter
    cannot be swapped without a restart, so the soft-disable sticks to the
    provider, not just to the config).
    """
    return is_trace_file_export(section) or provider_exporter_is_file()


def remember_provider_exporter(exporter: Any) -> None:
    """Record the exporter the shared provider is being built with.

    Called from ``build_observability_config`` only while no provider exists
    yet — the value it returns is what the SDK will install on the first
    acquire. Later calls are no-ops: the installed exporter no longer follows
    the config.
    """
    global _provider_exporter
    from openjiuwen.extensions.observability.setup import is_initialized

    if not is_initialized():
        resolved = str(exporter or "").strip().lower() or None
        if resolved != _provider_exporter:
            _provider_exporter = resolved


def build_observability_config(
    config: Mapping[str, Any],
    *,
    service_name: str,
    default_exporter: str = "otlp_grpc",
    default_endpoint: str = "http://localhost:4317",
    traces_dir: str,
) -> Any:
    """Build the SDK config for one runtime without initializing the provider."""
    from openjiuwen.extensions.observability.config import ObservabilityConfig

    if "backend" in config:
        # ``backend`` once overrode ``exporter`` in the SDK; the SDK no longer
        # has the field. Say so instead of silently ignoring a stale config.
        logger.warning(
            "observability config key 'backend' has been removed and is ignored; "
            "select the transport with 'exporter' (e.g. exporter: langfuse)"
        )

    kwargs: dict[str, Any] = {}
    telemetry_logs = _build_telemetry_logs_config(
        config,
        fallback_endpoint=config.get("endpoint", default_endpoint),
    )
    if telemetry_logs is not None:
        kwargs["telemetry_logs"] = telemetry_logs
    global _file_soft_disable_warned
    if is_trace_file_export(config) and not _file_soft_disable_warned:
        # Soft-disable: the exporter value still reaches the SDK (it keeps the
        # provider construction unchanged), but every export gate stays closed
        # on this host, so the file backend never writes a jsonl line. Logged
        # once per process: the builder is called on every request.
        _file_soft_disable_warned = True
        logger.warning(
            "observability exporter 'file' for traces is disabled on this host "
            "and no trace jsonl is exported; use otlp_grpc / otlp_http / "
            "langfuse / console instead (telemetry logs are unaffected)"
        )
    # Track what the provider will actually be built with while none exists:
    # the SDK installs the exporter of the first acquire and never swaps it.
    remember_provider_exporter(config.get("exporter", default_exporter))
    return ObservabilityConfig(
        enabled=True,
        service_name=config.get("service_name", service_name),
        exporter=config.get("exporter", default_exporter),
        endpoint=config.get("endpoint", default_endpoint),
        sample_rate=config.get("sample_rate", 1.0),
        max_attributes=config.get("max_attributes", 200),
        attribute_value_max_length=config.get("attribute_value_max_length", 10240),
        redact_prompts=config.get("redact_prompts", False),
        redact_completions=config.get("redact_completions", False),
        langfuse_public_key=config.get("langfuse_public_key", ""),
        langfuse_secret_key=config.get("langfuse_secret_key", ""),
        traces_dir=config.get("traces_dir") or traces_dir,
        file_retention_days=config.get("file_retention_days", 7),
        **kwargs,
    )


def _build_telemetry_logs_config(config: Mapping[str, Any], *, fallback_endpoint: str) -> Any:
    """Map the host ``telemetry_logs`` section to the SDK telemetry logs config.

    ``enabled`` defaults to False (the shipped template enables it
    explicitly); every other knob treats an empty string as unset — the
    host convention ``空 = 继承`` — so ``endpoint: ""`` falls back to the
    trace ``endpoint`` and one collector serves both signals unless the
    logs signal overrides it. ``exporter`` accepts ``otlp_grpc``,
    ``otlp_http``, ``file`` or ``console`` (local debug; writes to
    stderr).

    ``logs_dir`` resolves like the host trace dir: the default is
    ``<user workspace>/.telemetry-logs``, a relative path is resolved
    against the user workspace root (``~/.jiuwenswarm`` or
    ``JIUWENSWARM_DATA_DIR``), and an absolute path is used as-is. The
    SDK's own CWD-relative default never applies to this host.

    Soft-gated: an agent-core without the telemetry logs surface (older
    checkouts) keeps the rest of observability alive; the section is then
    ignored with a warning.
    """
    section = config.get("telemetry_logs") or {}
    if not isinstance(section, Mapping):
        logger.warning("observability config key 'telemetry_logs' is not a mapping and is ignored")
        return None
    try:
        from openjiuwen.extensions.observability.config import TelemetryLogsConfig
    except ImportError:
        logger.warning(
            "observability config key 'telemetry_logs' is ignored: "
            "agent-core has no telemetry logs support"
        )
        return None
    return TelemetryLogsConfig(
        enabled=section.get("enabled", False),
        exporter=section.get("exporter") or "otlp_grpc",
        endpoint=section.get("endpoint") or fallback_endpoint,
        logs_dir=_resolve_telemetry_logs_dir(section.get("logs_dir")),
        file_retention_days=_retention_days(section.get("file_retention_days")),
    )


def _retention_days(value: Any) -> int:
    """Resolve ``file_retention_days`` keeping an explicit ``0`` intact.

    The SDK treats ``retention_days <= 0`` as "pruning disabled", so 0 is a
    meaningful configuration; only a missing key, ``None`` or an empty
    string falls back to the 7-day default (the host ``空 = 继承``
    convention - an ``or`` chain would swallow the explicit 0 into 7).
    """
    if value is None or value == "":
        return 7
    return int(value)


def _resolve_telemetry_logs_dir(logs_dir: Any) -> str:
    """Resolve the telemetry logs dir against the host trace directory.

    Telemetry records are observability data next to the trace store, so
    the default nests under ``get_trace_dir()`` — ``.trace/.telemetry-logs``.
    Like ``.trace`` itself, the nested dir lives on the data root and
    stays there on purpose (``.trace`` is deliberately kept out of the
    profile migration; see ``migrate_profile_data_root_layout`` — SQLite
    WAL does not ride the shared profile volume). ``None``/empty
    defaults to that nested location; a relative path joins the user
    workspace root; an absolute path is returned unchanged.
    """
    from pathlib import Path

    from jiuwenswarm.common.paths import get_trace_dir, get_user_workspace_dir

    if not logs_dir:
        return str(get_trace_dir() / ".telemetry-logs")
    candidate = Path(str(logs_dir))
    if candidate.is_absolute():
        return str(candidate)
    return str(get_user_workspace_dir() / candidate)
