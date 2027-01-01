# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Coordinate Worker startup phases without owning their implementations.

This entry stays lightweight; SDK and Runtime imports occur only after IPC is
bound. Constructed Runtime resources have one owner, including failed startup.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import TYPE_CHECKING, Any

from jiuwenswarm.server.worker import capabilities, runtime_backend, runtime_bootstrap, telemetry
from jiuwenswarm.server.worker.runtime_host import WorkerRuntime
from jiuwenswarm.server.worker.signals import RuntimeSignalSink

if TYPE_CHECKING:
    from jiuwenswarm.extensions_v2.management import ExtensionManager
    from jiuwenswarm.server.worker.execution_host import WorkerExecutionHost

logger = logging.getLogger(__name__)
_STARTUP_FAILURE_CLEANUP_TIMEOUT = 5.0

_STAGE_SPAN_NAMES = {
    "runtime_imports_ready": "startup.phase.runtime_imports_ready",
    "extension_manager_created": "startup.phase.extension_manager_created",
    "extensions_loaded": "startup.phase.extensions_loaded",
    "runtime_constructed": "startup.phase.runtime_constructed",
    "runtime_started": "startup.phase.runtime_started",
    "observability_installed": "startup.phase.observability_installed",
    "proactive_engine_initialized": "startup.post.proactive_engine",
    "ready": "startup.post.ready",
}


def _trace_recorder(trace_state: dict[str, Any] | None) -> Any:
    """Return the active recorder without importing lifecycle while disabled."""
    if not trace_state:
        return None
    settings = trace_state.get("settings")
    if settings is None or not getattr(settings, "enabled", False):
        return None
    try:
        from jiuwenswarm.runtime_trace.lifecycle import current_recorder

        return current_recorder()
    except Exception:  # noqa: BLE001 - tracing must not affect startup
        return None


async def _cold_load_logging_levels() -> None:
    """企业版：worker 进程冷加载 Manager 下发的日志级别。

    与 front（``app_agentserver``）对齐——worker 是独立解释器进程，模块级
    ``setup_logger()`` 只给了 config.yaml 默认级别，而运行时日志主力（agent
    适配器 / harness）都由本进程输出；不冷加载则 Manager 下发的 DB 行对
    worker 永不生效。必须在 ``preload_runtime_backend``（含 SDK imports 与
    OpenJiuwen 日志装配）之前应用。失败只告警，保持 yaml 默认，不阻断启动。
    """
    try:
        from jiuwenswarm.enterprise import is_enterprise

        if not is_enterprise():
            return
        from jiuwenswarm.enterprise.capabilities.logging import (
            reload_logging_levels_from_gateway_db,
        )

        await reload_logging_levels_from_gateway_db()
    except Exception:  # noqa: BLE001
        logger.warning("[Worker] logging_config cold load skipped", exc_info=True)


def _start_workspace_usage_reconciler() -> None:
    """企业版：在持有真实工作区盘的 Worker 上启动用量校准。"""
    try:
        from jiuwenswarm.enterprise import is_enterprise

        if not is_enterprise():
            return
        from jiuwenswarm.enterprise.capabilities.workspace.quota import (
            is_workspace_quota_enabled,
        )

        if not is_workspace_quota_enabled():
            return
        from jiuwenswarm.enterprise.capabilities.workspace.usage_reconciler import (
            start_usage_reconciler,
        )

        start_usage_reconciler()
    except Exception:  # noqa: BLE001
        logger.warning("[Worker] workspace usage reconciler start skipped", exc_info=True)


async def _cold_load_audit_log_config() -> None:
    """企业版：worker 进程冷加载 Manager 下发的审计配置。

    worker 是独立解释器。无行、非企业版、读库失败都关闭写出，不阻断启动。
    """
    try:
        from jiuwenswarm.enterprise.capabilities.audit import (
            reload_audit_log_config_from_gateway_db,
        )

        await reload_audit_log_config_from_gateway_db()
    except Exception:  # noqa: BLE001
        logger.warning("[Worker] audit_log_config cold load skipped", exc_info=True)


async def start_worker_runtime(
    host: str, port: int, signals: RuntimeSignalSink, *, on_constructed: Any = None,
    trace_state: dict[str, Any] | None = None,
) -> WorkerRuntime:
    """Run measured preparation; signals alone determine chat readiness."""
    measurements = telemetry.StartupTelemetry()
    local_owner: WorkerRuntime | None = None
    startup_t0 = time.monotonic()

    async def retain(server: object) -> WorkerRuntime:
        nonlocal local_owner
        local_owner = WorkerRuntime(server=server, stop_event=asyncio.Event())
        return local_owner

    try:
        async with measurements.monitor():
            return await _start_worker_runtime(
                host, port, signals, on_constructed=on_constructed or retain,
                measurements=measurements, startup_t0=startup_t0, trace_state=trace_state,
            )
    except BaseException:
        # The resident service cleans up any server handed to its callback.
        # Standalone callers have no service owner after a failed startup.
        if local_owner is not None:
            try:
                await _cleanup_failed_startup(local_owner)
            except BaseException as exc:
                logger.warning("[Worker] failed startup cleanup failed: %s", exc)
        raise


def _log_late_startup_cleanup(task: asyncio.Task) -> None:
    """Consume a cleanup that outlived the failed startup's grace period."""
    if not task.cancelled():
        error = task.exception()
        if error is not None:
            logger.warning("[Worker] late startup cleanup failed: %s", error)


async def _cleanup_failed_startup(runtime: WorkerRuntime) -> None:
    """Preserve the startup error while giving partial resources bounded cleanup."""
    owner = getattr(runtime.server, "worker_callback_registry_owner", None)
    cleanup = asyncio.create_task(runtime.shutdown())
    loop = asyncio.get_running_loop()
    deadline = loop.time() + _STARTUP_FAILURE_CLEANUP_TIMEOUT
    try:
        while not cleanup.done():
            remaining = deadline - loop.time()
            if remaining <= 0:
                raise TimeoutError("Worker failed startup cleanup exceeded its grace period")
            try:
                await asyncio.wait({cleanup}, timeout=remaining)
            except asyncio.CancelledError:
                # The outer handler re-raises the original startup exception,
                # including its first cancellation, after this bounded join.
                continue
        cleanup.result()
    finally:
        if not cleanup.done():
            cleanup.cancel()
            cleanup.add_done_callback(_log_late_startup_cleanup)
        if owner is not None:
            owner.close()


async def _start_worker_runtime(
    host: str, port: int, signals: RuntimeSignalSink, *, on_constructed: Any = None,
    measurements: telemetry.StartupTelemetry | None = None,
    startup_t0: float | None = None,
    trace_state: dict[str, Any] | None = None,
) -> WorkerRuntime:
    measurements = measurements or telemetry.StartupTelemetry()
    startup_t0 = time.monotonic() if startup_t0 is None else startup_t0
    last_stage_mono = time.monotonic_ns()

    def log_startup_stage(stage: str) -> None:
        nonlocal last_stage_mono
        logger.info(
            "[Worker] startup stage=%s run_elapsed=%.2fs",
            stage,
            time.monotonic() - startup_t0,
        )
        recorder = _trace_recorder(trace_state)
        name = _STAGE_SPAN_NAMES.get(stage)
        if recorder is None or name is None:
            return
        now_mono = time.monotonic_ns()
        parent = recorder.startup_handle
        if parent is not None and parent.ended:
            parent = None
        handle = recorder.start(
            name,
            parent=parent,
            level="normal",
            mono_start=last_stage_mono,
            attributes={"runtime.stage": stage},
        )
        recorder.end(
            handle,
            "success",
            mono_end=now_mono,
            attributes={"runtime.stage": stage},
        )
        recorder.last_stage_mono = now_mono
        last_stage_mono = now_mono

    clock = (trace_state or {}).get("clock")
    if clock is not None:
        clock.mark("preload_begin")
    # The first config read imports openjiuwen.symphony (tens of seconds on a
    # cold cache). Start it before Runtime construction so it overlaps startup
    # instead of blocking the event loop on the first request.
    from jiuwenswarm.common.config import start_config_warm_up

    start_config_warm_up()
    # 沙箱与工具打点发生在本进程。审计 gate 与 OTel 是两套开关：仅开 gate 不够。
    # 输出还依赖本进程 env：OTEL_ENABLED=true，以及
    # OTEL_EXPORTER_OTLP_LOGS_ENDPOINT 或 OTEL_EXPORTER_OTLP_ENDPOINT（后者会补 /v1/logs）。
    # 企业版观测栈部署通常已注入；未配置时 install 返回 False，事件会被静默丢弃。
    # 旧 foundation pin 尚无该函数时跳过，不阻塞启动。
    try:
        from openjiuwen_runtime.foundation.audit import install_log_provider_from_env

        if not install_log_provider_from_env("agentserver"):
            logger.warning(
                "[Worker] audit log provider not installed; "
                "audit events will be dropped until OTEL_ENABLED=true and "
                "OTEL_EXPORTER_OTLP_LOGS_ENDPOINT (or OTEL_EXPORTER_OTLP_ENDPOINT) are set",
            )
    except Exception:
        logger.warning("[Worker] audit log provider skipped", exc_info=True)
    try:
        from jiuwenswarm.telemetry.audit import install_audit_emit_provider

        install_audit_emit_provider()
    except Exception:  # noqa: BLE001
        logger.warning("[Worker] audit emit provider skipped", exc_info=True)
    await _cold_load_logging_levels()
    await _cold_load_audit_log_config()
    try:
        await asyncio.to_thread(runtime_backend.preload_runtime_backend)
    except BaseException:
        # The phase never completed. Record its end mark and the failure so a
        # later failure attach can show where the startup time went instead of
        # leaving one unexplained multi-second gap under the startup root.
        if clock is not None:
            clock.failed_phase = "preload"
        raise
    finally:
        if clock is not None:
            clock.mark("preload")
    if trace_state is not None and clock is not None:
        settings = trace_state.get("settings")
        if settings is not None and getattr(settings, "enabled", False):
            try:
                from jiuwenswarm.runtime_trace.lifecycle import (
                    attach_runtime_trace,
                )

                attach_runtime_trace(
                    role="worker",
                    settings=settings,
                    clock=clock,
                    worker_instance=trace_state.get("instance"),
                    generation=trace_state.get("generation"),
                )
            except Exception:  # noqa: BLE001 - trace must not block startup
                logger.warning(
                    "[Worker] runtime trace attach failed", exc_info=True
                )
    await asyncio.sleep(0)
    log_startup_stage("runtime_imports_ready")
    measurements.stage("runtime_imports_ready")
    runtime: WorkerRuntime | None = None

    async def retain_constructed(server: object) -> None:
        nonlocal runtime
        owner = await on_constructed(server) if on_constructed is not None else None
        # The service publishes the same owner before preparation exceptions.
        # Every later capability task attaches to it rather than a replacement.
        runtime = owner if isinstance(owner, WorkerRuntime) else WorkerRuntime(
            server=server, stop_event=asyncio.Event(),
        )

    server = await runtime_bootstrap.construct_runtime_server(
        host, port, on_constructed=retain_constructed, telemetry=measurements,
    )
    log_startup_stage("runtime_constructed")
    if runtime is None:
        raise RuntimeError("Runtime construction did not publish its cleanup owner")
    from jiuwenswarm.extensions_v2.assembly import install_extensions

    assembly = await install_extensions(server)
    log_startup_stage("extensions_loaded")
    measurements.stage("extensions_v2_installed")
    runtime_bootstrap.bind_runtime_signals(server, signals)
    # Prewarm exec: credential references once per process BEFORE the server
    # accepts traffic: fill the in-memory store so the first get_config() of
    # the running service already finds resolved values instead of a miss
    # (empty api_key). to_thread keeps the subprocess waits off the loop.
    from jiuwenswarm.common.config import get_config_raw
    from jiuwenswarm.common.credentials import prewarm_from_config

    def _prewarm_credentials() -> None:
        prewarm_from_config(get_config_raw())

    await asyncio.to_thread(_prewarm_credentials)
    await server.start(bind_transport=False)
    log_startup_stage("runtime_started")
    measurements.stage("runtime_started")
    telemetry.install_runtime_observability(server)
    from jiuwenswarm.agents.harness.common.rails.custom_subagent_tools_hook import (
        install_custom_subagent_tools_hook,
    )
    from jiuwenswarm.agents.harness.common.rails.session_token_usage_rail import (
        install_session_token_usage_subagent_hook,
    )

    install_session_token_usage_subagent_hook()
    install_custom_subagent_tools_hook()
    log_startup_stage("observability_installed")
    measurements.stage("observability_installed")
    await capabilities.start_optional_preparation(runtime, signals, measurements)
    _start_profile_prewarm(runtime)
    measurements.stage("runtime_host_installed")
    from jiuwenswarm.enterprise.edition import is_enterprise
    if is_enterprise():
        runtime.spawn(_forward_team_pushes(server), name="team-http-push")

    from jiuwenswarm.agents.swarm.group_org_recovery import recovery_loop

    runtime.spawn(recovery_loop(runtime.stop_event), name="group-organization-recovery")
    _start_workspace_usage_reconciler()
    try:
        from jiuwenswarm.common.asset_scan import asset_scan_loop

        runtime.spawn(asset_scan_loop(runtime.stop_event), name="asset-scan-reconciler")
    except Exception:  # noqa: BLE001 - monitor scan must not block worker startup
        logger.warning("[Worker] asset scan reconciler spawn failed", exc_info=True)
    log_startup_stage("ready")
    if assembly is not None:
        # Start only after required Worker startup work is complete. A first
        # memory request reuses BundledMemoryService's preparation lock.
        runtime.spawn(_prepare_bundled_memory_service(assembly.manager), name="memory-service-warmup")
    return runtime


async def _prepare_bundled_memory_service(manager: ExtensionManager) -> None:
    """Warm an enabled bundled memory transport without delaying Worker readiness."""
    from jiuwenswarm.common.config import get_config
    from jiuwenswarm.common.memory_config import bundled_memory_enabled, session_memory_default_enabled
    from jiuwenswarm.server.runtime.memory_service import bundled_memory_service

    try:
        if not any(record.package_id == "agent-memory" for record in manager.active_packages()):
            return
        if not await asyncio.to_thread(bundled_memory_enabled):
            return
        config = await asyncio.to_thread(get_config)
        if not session_memory_default_enabled(config):
            return
        await bundled_memory_service.prepare(config)
    except Exception as exc:  # noqa: BLE001 - optional memory must not fail Worker startup
        if await asyncio.to_thread(bundled_memory_enabled):
            logger.warning("[Worker] memory service warmup failed (%s)", type(exc).__name__)


async def _forward_team_pushes(server: WorkerExecutionHost) -> None:
    """Relay Worker-local team broadcasts to Front's HTTP subscribers over IPC."""
    from jiuwenswarm.enterprise.team.push_fanout import attach, detach

    queue = attach()
    try:
        while True:
            frame = await queue.get()
            try:
                await server.send_push_wire(frame)
            except Exception:
                logger.exception("[Worker] team push delivery failed")
    finally:
        detach(queue)


def _start_profile_prewarm(runtime: WorkerRuntime) -> None:
    from jiuwenswarm.common.config import get_config
    from jiuwenswarm.server.worker.profile_prewarm import ProfilePrewarmer

    preparation = getattr(runtime.server, "_preparation_registry", None)
    if preparation is None:
        return
    manager = runtime.server.get_agent_manager()

    async def prepare(mode: str, channel_id: str, config: dict) -> Any:
        import sys
        from jiuwenswarm.server.worker.profile_prewarm import prewarm_checkpoint

        await prewarm_checkpoint()
        if getattr(sys, "frozen", False):
            # Frozen uses idle preparation, never Source's parallel SDK strategy.
            # The accepted import can finish; the next checkpoint yields to input.
            from jiuwenswarm.server.worker.import_preparation import ModuleImportTask

            if runtime.idle_import is None or runtime.idle_import.failed:
                runtime.idle_import = ModuleImportTask(("trafilatura.settings",), name="idle-trafilatura")
                runtime.idle_import.start()
            await runtime.idle_import.wait()
            await prewarm_checkpoint()
        manager = runtime.server.get_agent_manager()
        agent = await manager.get_agent(channel_id=channel_id, mode=mode,
                                        sub_mode="normal" if mode == "code" else None)
        if agent is None:
            raise RuntimeError("profile does not support model preparation")
        await prewarm_checkpoint()
        return await agent.prepare_kernel(mode=mode, config_base=config)

    runtime.profile_prewarmer = ProfilePrewarmer(
        get_config=get_config, prepare=prepare, admission=preparation,
        stop_event=runtime.stop_event,
    )
    # Runtime owns the full foreground turn. Pause this optional profile with
    # a token distinct from startup priority released at the actual SDK entry.
    manager.set_preparation_admission(runtime.profile_prewarmer)
    # pylint: disable-next=protected-access
    runtime.server._profile_prewarmer = runtime.profile_prewarmer
    try:
        runtime.profile_prewarmer.start()
    except Exception as exc:  # noqa: BLE001 - optional preparation cannot fail required startup
        logger.warning("[Worker] profile prewarm not started: %s", type(exc).__name__)
