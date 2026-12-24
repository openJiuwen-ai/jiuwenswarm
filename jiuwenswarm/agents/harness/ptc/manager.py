# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""ScriptRunHandler FSM and process-wide PTCScriptRunManager.

Implements Sections 5.2, 5.6, 5.7, 5.8, and 5.9 of D-20261202-1105-ptc-mode:
- Process-level singleton ``PTCScriptRunManager`` reusing one lazy
  ``PTCScriptRuntime`` (default ``InProcessV8Runtime``).
- Per-session lock guaranteeing at most 1 active ``ScriptRunHandler`` / Isolate.
- ``IncrementalOutputBuffer`` for exact non-duplicating delta slices across
  ``run_code`` and ``wait_code``.
- ``PausableDeadlineTimer`` with reference-counted pause/resume (INV-04 seam).
- Deterministic cleanup on completion, failure, timeout, ``terminate=true``,
  user stop, or ReAct turn end (``after_invoke``).
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from enum import Enum
import logging
import time
from typing import Any
from uuid import uuid4

from jiuwenswarm.agents.harness.ptc.bridge import PTCSubCallBridge, SubCallExecutor
from jiuwenswarm.agents.harness.ptc.config import PTCConfig, load_ptc_config
from jiuwenswarm.agents.harness.ptc.runtime.base import (
    PTCProgramStore,
    PTCPreparableRuntime,
    PTCExecutionSession,
    PTCScriptRuntime,
    ScriptExecutionOutcome,
    ScriptExecutionRequest,
    SessionMetrics,
    StoreRunTelemetry,
)
from jiuwenswarm.agents.harness.ptc.store.manager import get_ptc_store_manager
from jiuwenswarm.agents.harness.ptc.runtime.inprocess_v8_runtime import (
    InProcessV8Runtime,
    PTCNativeRuntimeUnavailableError,
)
from jiuwenswarm.agents.harness.ptc.transformer import PTCActivityTransformer

logger = logging.getLogger(__name__)

ACTIVE_RUN_EXISTS = "ACTIVE_RUN_EXISTS"
RUN_NOT_FOUND = "RUN_NOT_FOUND"
MAX_CODE_CHARS = 100_000
MAX_DESCRIPTION_CHARS = 120


class ScriptRunStatus(str, Enum):
    INITIALIZING = "initializing"
    RUNNING = "running"
    WAITING_APPROVAL = "waiting_approval"
    YIELDED = "yielded"
    COMPLETED = "completed"
    FAILED = "failed"
    TIMED_OUT = "timed_out"
    CANCELLED = "cancelled"

    @property
    def is_terminal(self) -> bool:
        return self in {
            ScriptRunStatus.COMPLETED,
            ScriptRunStatus.FAILED,
            ScriptRunStatus.TIMED_OUT,
            ScriptRunStatus.CANCELLED,
        }

    def outer_label(self) -> str:
        if self == ScriptRunStatus.COMPLETED:
            return "Completed"
        if self in {ScriptRunStatus.RUNNING, ScriptRunStatus.YIELDED, ScriptRunStatus.WAITING_APPROVAL}:
            return "Running (call wait_code to continue or terminate)"
        if self == ScriptRunStatus.TIMED_OUT:
            return "Timed out"
        if self == ScriptRunStatus.CANCELLED:
            return "Cancelled"
        return "Failed"


class IncrementalOutputBuffer:
    """Append-only console output buffer supporting cursor-based delta reads."""

    def __init__(self) -> None:
        self._chunks: list[str] = []
        self._read_cursor = 0

    def append(self, stream: str, text: str) -> None:
        prefix = f"[{stream}] " if stream in {"warn", "error"} else ""
        self._chunks.append(f"{prefix}{text}")

    def drain_delta(self) -> str:
        if self._read_cursor >= len(self._chunks):
            return ""
        delta = self._chunks[self._read_cursor:]
        self._read_cursor = len(self._chunks)
        return "\n".join(delta)


class PausableDeadlineTimer:
    """Execution-budget countdown that pauses while waiting on interactive approval (INV-04)."""

    def __init__(self, budget_seconds: float) -> None:
        self._budget_seconds = max(0.0, float(budget_seconds))
        self._elapsed_seconds = 0.0
        self._last_started: float | None = time.monotonic()
        self._pause_count = 0

    @property
    def pause_count(self) -> int:
        return self._pause_count

    def pause(self) -> None:
        if self._pause_count == 0 and self._last_started is not None:
            self._elapsed_seconds += max(0.0, time.monotonic() - self._last_started)
            self._last_started = None
        self._pause_count += 1

    def resume(self) -> None:
        if self._pause_count <= 0:
            return
        self._pause_count -= 1
        if self._pause_count == 0 and self._last_started is None:
            self._last_started = time.monotonic()

    def elapsed(self) -> float:
        total = self._elapsed_seconds
        if self._pause_count == 0 and self._last_started is not None:
            total += max(0.0, time.monotonic() - self._last_started)
        return total

    def remaining(self) -> float:
        return max(0.0, self._budget_seconds - self.elapsed())

    def expired(self) -> bool:
        return self.remaining() <= 0.0


@dataclass(slots=True)
class PTCExecutionContext:
    """Execution inputs supplied by ``run_code`` for a single Script Run."""

    session_id: str
    tool_names: tuple[str, ...]
    all_tools: tuple[dict[str, str], ...]
    executor: SubCallExecutor
    session: Any = None
    config: PTCConfig | None = None
    permission_future_holder: Any = None  # P2 seam
    store_manager: Any = None
    store_enabled: bool = True


@dataclass(frozen=True, slots=True)
class PTCOuterResult:
    """Structured return envelope for ``run_code`` and ``wait_code``."""

    ok: bool
    run_id: str
    status: ScriptRunStatus
    rendered_text: str
    error_code: str | None = None
    truncated: bool = False
    spilled_output_path: str | None = None
    metrics: SessionMetrics = field(default_factory=SessionMetrics)
    # Reserved extension slot for future multimodal content blocks (Non-Goal in P0).
    multimodal_blocks: tuple[Any, ...] = ()


def _cleanup_session_shell_processes(session_id: str) -> int:
    """Best-effort cascade cleanup of shell child process trees spawned by bash."""
    if not session_id:
        return 0
    try:
        from jiuwenswarm.agents.harness.common.tools.bash_tool_safety import (
            install_shell_tool_safety_hooks,
        )

        install_shell_tool_safety_hooks()
    except Exception:  # noqa: BLE001 - optional safety hook installation
        pass
    try:
        from openjiuwen.core.sys_operation.shell_process_registry import (
            kill_shell_processes_for_session_tree,
        )

        killed = int(kill_shell_processes_for_session_tree(session_id) or 0)
        if killed:
            logger.info(
                "[PTC] cascade-killed %d shell process(es) for session=%s",
                killed,
                session_id,
            )
        return killed
    except Exception:  # noqa: BLE001 - helper is optional depending on environment
        logger.debug("[PTC] shell process tree cleanup skipped for session=%s", session_id)
        return 0


class ScriptRunHandler:
    """Drives the full lifecycle of one isolated PTC Script Run."""

    def __init__(
        self,
        *,
        run_id: str,
        session_id: str,
        description: str,
        parent_tool_call_id: str,
        code: str,
        ctx: PTCExecutionContext,
        session: PTCExecutionSession,
        config: PTCConfig,
    ) -> None:
        self.run_id = run_id
        self.session_id = session_id
        self.description = description
        self.parent_tool_call_id = parent_tool_call_id
        self.status = ScriptRunStatus.INITIALIZING
        self.output_buffer = IncrementalOutputBuffer()
        self.timer = PausableDeadlineTimer(config.script_timeout_seconds)
        self.yield_event = asyncio.Event()
        self._code = code
        self._ctx = ctx
        self._config = config
        self._session = session
        self._transformer = PTCActivityTransformer(
            session=ctx.session,
            max_output_bytes=config.max_output_bytes,
        )
        self._bridge = PTCSubCallBridge(
            run_id=run_id,
            description=description,
            parent_tool_call_id=parent_tool_call_id,
            allowed_tool_names=ctx.tool_names,
            executor=ctx.executor,
            session_id=session_id,
            transformer=self._transformer,
            max_concurrency=config.max_subcall_concurrency,
            permission_future_holder=ctx.permission_future_holder,
        )
        self._driver_task: asyncio.Task[None] | None = None
        self._watchdog_task: asyncio.Task[None] | None = None
        self._terminal_event = asyncio.Event()
        self._outcome: ScriptExecutionOutcome | None = None
        self._error_text: str | None = None
        self._cleaned_up = False
        self._console_emit_tasks: set[asyncio.Task[Any]] = set()
        self._program_store: PTCProgramStore | None = None
        self._tx_lock = asyncio.Lock()
        self._tx_resolved = False
        self._store_telemetry: StoreRunTelemetry | None = None
        if config.store_enabled and ctx.store_enabled:
            store_manager = ctx.store_manager or get_ptc_store_manager()
            self._program_store = store_manager.create_program_store(
                session_id=session_id,
                run_id=run_id,
                max_key_length=config.store_max_key_length,
                max_value_bytes=config.store_max_value_bytes,
                max_desc_chars=config.store_max_desc_chars,
                max_session_bytes=config.store_max_session_bytes,
            )

    @property
    def bridge(self) -> PTCSubCallBridge:
        return self._bridge

    async def start(self) -> None:
        """Start the main-process asyncio driver coroutine and total-timeout watchdog."""
        self.status = ScriptRunStatus.RUNNING
        await self._transformer.emit_activity(
            run_id=self.run_id,
            parent_tool_call_id=self.parent_tool_call_id,
            kind="run_status",
            description=self.description,
            status=self.status.value,
        )
        self._driver_task = asyncio.create_task(
            self._drive_session(),
            name=f"ptc-driver-{self.run_id}",
        )
        self._watchdog_task = asyncio.create_task(
            self._total_timeout_watchdog(),
            name=f"ptc-watchdog-{self.run_id}",
        )

    async def _drive_session(self) -> None:
        request = ScriptExecutionRequest(
            run_id=self.run_id,
            code=self._code,
            tool_names=self._ctx.tool_names,
            all_tools=self._ctx.all_tools,
            memory_limit_mb=self._config.v8_hard_memory_limit_mb,
            oom_headroom_mb=self._config.v8_oom_headroom_mb,
            max_tool_result_bytes=self._config.max_tool_result_bytes,
            store_enabled=self._program_store is not None,
            store_max_key_length=self._config.store_max_key_length,
            store_max_value_bytes=self._config.store_max_value_bytes,
        )
        shell_sid_token = None
        reset_shell_sid = None
        if self._program_store is not None:
            try:
                await self._program_store.prepare()
            except Exception as exc:  # noqa: BLE001 - fail the run before JS starts
                self.status = ScriptRunStatus.FAILED
                self._error_text = f"Store prepare failed: {type(exc).__name__}: {exc}"
                self._store_telemetry = self._program_store.discard()
                await self._finalize_resources()
                self._terminal_event.set()
                return
        try:
            from openjiuwen.core.sys_operation.shell_process_registry import (
                reset_shell_session_id,
                set_shell_session_id,
            )

            if self.session_id:
                shell_sid_token = set_shell_session_id(self.session_id)
                reset_shell_sid = reset_shell_session_id
        except Exception:  # noqa: BLE001 - optional registry
            pass
        try:
            outcome = await self._session.start(
                request,
                self._bridge,
                console_sink=self._on_console,
                yield_cb=self._on_yield,
                store=self._program_store,
            )
            self._outcome = outcome
            if not self.status.is_terminal:
                if outcome.ok:
                    self.status = ScriptRunStatus.COMPLETED
                else:
                    self.status = ScriptRunStatus.FAILED
                    if outcome.error is not None:
                        self._error_text = f"{outcome.error.name}: {outcome.error.message}"
        except asyncio.CancelledError:
            if not self.status.is_terminal:
                self.status = ScriptRunStatus.CANCELLED
                self._error_text = "Script run cancelled."
        except Exception as exc:  # noqa: BLE001
            if not self.status.is_terminal:
                self.status = ScriptRunStatus.FAILED
                self._error_text = f"{type(exc).__name__}: {exc}"
        finally:
            if shell_sid_token is not None and reset_shell_sid is not None:
                reset_shell_sid(shell_sid_token)
            should_commit = (
                self.status == ScriptRunStatus.COMPLETED
                or (
                    self.status == ScriptRunStatus.FAILED
                    and self._outcome is not None
                    and not self._outcome.oom_terminated
                    and not self._outcome.unawaited_store_ops
                )
            )
            await self._resolve_store_transaction(should_commit=should_commit)
            await self._finalize_resources()
            self._terminal_event.set()

    async def _resolve_store_transaction(self, *, should_commit: bool) -> None:
        if self._program_store is None:
            return
        async with self._tx_lock:
            if self._tx_resolved:
                return
            self._tx_resolved = True
            if should_commit:
                commit_task = asyncio.create_task(self._program_store.commit())
                try:
                    self._store_telemetry = await asyncio.shield(commit_task)
                except asyncio.CancelledError:
                    try:
                        self._store_telemetry = await asyncio.shield(commit_task)
                    except Exception as exc:  # noqa: BLE001
                        self.status = ScriptRunStatus.FAILED
                        self._error_text = f"Store commit failed: {type(exc).__name__}: {exc}"
                except Exception as exc:  # noqa: BLE001
                    self.status = ScriptRunStatus.FAILED
                    self._error_text = f"Store commit failed: {type(exc).__name__}: {exc}"
            else:
                self._store_telemetry = self._program_store.discard()

    async def _total_timeout_watchdog(self) -> None:
        try:
            while not self._terminal_event.is_set():
                if self.timer.pause_count > 0:
                    await asyncio.sleep(0.1)
                    continue
                remaining = self.timer.remaining()
                if remaining <= 0.0:
                    await self.terminate("timeout", target_status=ScriptRunStatus.TIMED_OUT)
                    return
                await asyncio.sleep(min(0.25, remaining))
        except asyncio.CancelledError:
            return

    def _on_console(self, stream: str, text: str) -> None:
        self.output_buffer.append(stream, text)
        try:
            loop = asyncio.get_running_loop()
            task = loop.create_task(
                self._transformer.emit_activity(
                    run_id=self.run_id,
                    parent_tool_call_id=self.parent_tool_call_id,
                    kind="console_chunk",
                    chunk_text=text,
                )
            )
            self._console_emit_tasks.add(task)
            task.add_done_callback(self._console_emit_tasks.discard)
        except RuntimeError:
            pass

    def _on_yield(self, _seq: int) -> None:
        self.yield_event.set()

    async def wait_slice(
        self,
        yield_time_ms: int | None = None,
        *,
        parent_tool_call_id: str | None = None,
    ) -> PTCOuterResult:
        """Wait up to ``yield_time_ms`` (or until yield_control / terminal) and return delta."""
        if parent_tool_call_id:
            self.parent_tool_call_id = parent_tool_call_id
        if self.status == ScriptRunStatus.YIELDED and not self._terminal_event.is_set():
            self.status = ScriptRunStatus.RUNNING

        requested_yield_ms = (
            self._config.default_yield_time_ms if yield_time_ms is None else int(yield_time_ms)
        )
        clamped_ms = max(1_000, min(self._config.max_yield_time_ms, requested_yield_ms))
        slice_timer = PausableDeadlineTimer(clamped_ms / 1000.0)

        while not self._terminal_event.is_set():
            if self.yield_event.is_set():
                self.yield_event.clear()
                if not self.status.is_terminal:
                    self.status = ScriptRunStatus.YIELDED
                break
            if self.timer.pause_count > 0:
                slice_timer.pause()
                await asyncio.sleep(0.05)
                continue
            elif slice_timer.pause_count > 0:
                slice_timer.resume()

            rem = slice_timer.remaining()
            if rem <= 0.0:
                if not self.status.is_terminal:
                    self.status = ScriptRunStatus.YIELDED
                break

            wait_term = asyncio.create_task(self._terminal_event.wait())
            wait_yield = asyncio.create_task(self.yield_event.wait())
            done, pending = await asyncio.wait(
                {wait_term, wait_yield},
                timeout=min(0.2, rem),
                return_when=asyncio.FIRST_COMPLETED,
            )
            for p in pending:
                p.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)

            if self._terminal_event.is_set():
                break
            if self.yield_event.is_set():
                self.yield_event.clear()
                if not self.status.is_terminal:
                    self.status = ScriptRunStatus.YIELDED
                break

        return self._build_outer_result()

    async def terminate(
        self,
        reason: str,
        *,
        target_status: ScriptRunStatus = ScriptRunStatus.CANCELLED,
    ) -> PTCOuterResult:
        """Immediately stop the V8 Isolate, cancel sub-calls and shell trees, and reclaim."""
        if not self.status.is_terminal:
            self.status = target_status
            if target_status == ScriptRunStatus.TIMED_OUT:
                self._error_text = (
                    f"Script exceeded {self._config.script_timeout_seconds}s execution timeout."
                )
            else:
                self._error_text = f"Script terminated ({reason})."

        await self._session.terminate(reason, grace_ms=self._config.cancel_grace_period_ms)
        _cleanup_session_shell_processes(self.session_id)
        if self._ctx.permission_future_holder is not None:
            cancel_fn = getattr(self._ctx.permission_future_holder, "cancel_session", None)
            if callable(cancel_fn):
                cancel_fn(self.session_id, reason)

        if self._driver_task is not None and not self._driver_task.done():
            try:
                await asyncio.wait_for(
                    asyncio.shield(self._driver_task),
                    timeout=max(0.2, self._config.cancel_grace_period_ms / 1000.0 + 0.5),
                )
            except asyncio.TimeoutError:
                self._driver_task.cancel()
                await asyncio.gather(self._driver_task, return_exceptions=True)

        await self._resolve_store_transaction(should_commit=False)

        await self._finalize_resources()
        self._terminal_event.set()
        return self._build_outer_result()

    async def _finalize_resources(self) -> None:
        if self._cleaned_up:
            return
        self._cleaned_up = True
        if self._watchdog_task is not None and not self._watchdog_task.done():
            current = asyncio.current_task()
            if self._watchdog_task is not current:
                self._watchdog_task.cancel()
                await asyncio.gather(self._watchdog_task, return_exceptions=True)
        if self._console_emit_tasks:
            await asyncio.gather(*list(self._console_emit_tasks), return_exceptions=True)
        await self._session.close()
        store_stats = None
        telemetry = self._store_telemetry
        has_store_activity = telemetry is not None and any(
            (telemetry.writes, telemetry.loads, telemetry.rejected, telemetry.staged_hits)
        )
        if has_store_activity:
            store_stats = {
                "writes": telemetry.writes,
                "write_keys": list(telemetry.write_keys),
                "write_bytes": telemetry.write_bytes,
                "loads": telemetry.loads,
                "staged_hits": telemetry.staged_hits,
                "rejected": telemetry.rejected,
                "session_store_bytes": telemetry.session_store_bytes,
            }
            logger.info(
                "[PTC] store stats session=%s run=%s stats=%s",
                self.session_id,
                self.run_id,
                store_stats,
            )
            try:
                from opentelemetry.trace import get_current_span

                span = get_current_span()
                for key, value in {
                    "ptc.store.writes": telemetry.writes,
                    "ptc.store.write_bytes": telemetry.write_bytes,
                    "ptc.store.loads": telemetry.loads,
                    "ptc.store.staged_hits": telemetry.staged_hits,
                    "ptc.store.rejected": telemetry.rejected,
                    "ptc.store.session_bytes": telemetry.session_store_bytes,
                }.items():
                    span.set_attribute(key, value)
            except Exception:  # noqa: BLE001 - tracing is optional
                pass
        await self._transformer.emit_activity(
            run_id=self.run_id,
            parent_tool_call_id=self.parent_tool_call_id,
            kind="run_status",
            description=self.description,
            status=self.status.value,
            duration_ms=int(self.timer.elapsed() * 1000),
            store_stats=store_stats,
        )

    def _build_outer_result(self) -> PTCOuterResult:
        delta = self.output_buffer.drain_delta()
        has_ret = bool(self._outcome and self._outcome.ok and self._outcome.has_return_value)
        ret_val = self._outcome.return_value if has_ret and self._outcome else None
        metrics = self._outcome.metrics if self._outcome is not None else self._session.metrics()
        rendered, truncated, spilled = self._transformer.format_outer_result(
            status_label=self.status.outer_label(),
            run_id=self.run_id,
            session_id=self.session_id,
            duration_seconds=self.timer.elapsed(),
            subcall_count=self._bridge.subcall_count,
            console_delta=delta,
            has_return_value=has_ret,
            return_value=ret_val,
            error_text=self._error_text,
        )
        ok = self.status in {
            ScriptRunStatus.COMPLETED,
            ScriptRunStatus.RUNNING,
            ScriptRunStatus.YIELDED,
            ScriptRunStatus.WAITING_APPROVAL,
        }
        return PTCOuterResult(
            ok=ok,
            run_id=self.run_id,
            status=self.status,
            rendered_text=rendered,
            truncated=truncated,
            spilled_output_path=str(spilled) if spilled is not None else None,
            metrics=metrics,
        )


class PTCScriptRunManager:
    """Process-level manager owning one lazy singleton runtime and <= 1 active run per session."""

    def __init__(self, *, runtime: PTCScriptRuntime | None = None) -> None:
        self._runtime: PTCScriptRuntime = runtime or InProcessV8Runtime()
        self._active_handlers: dict[str, ScriptRunHandler] = {}
        self._session_locks: dict[str, asyncio.Lock] = {}

    def _lock_for(self, session_id: str) -> asyncio.Lock:
        lock = self._session_locks.get(session_id)
        if lock is None:
            lock = asyncio.Lock()
            self._session_locks[session_id] = lock
        return lock

    def get_active_handler(self, session_id: str) -> ScriptRunHandler | None:
        return self._active_handlers.get(session_id)

    async def start_run(
        self,
        session_id: str,
        *,
        code: str,
        description: str,
        yield_time_ms: int | None = None,
        parent_tool_call_id: str = "",
        ctx: PTCExecutionContext,
    ) -> PTCOuterResult:
        """``run_code`` entry point: enforce <= 1 active run and drive initial wait slice."""
        if not isinstance(code, str) or not code.strip():
            return PTCOuterResult(
                ok=False,
                run_id="",
                status=ScriptRunStatus.FAILED,
                rendered_text="[PTC Error: INVALID_ARGUMENTS] 'code' must be a non-empty string.",
                error_code="INVALID_ARGUMENTS",
            )
        if len(code) > MAX_CODE_CHARS:
            return PTCOuterResult(
                ok=False,
                run_id="",
                status=ScriptRunStatus.FAILED,
                rendered_text=f"[PTC Error: INVALID_ARGUMENTS] 'code' exceeds {MAX_CODE_CHARS} characters.",
                error_code="INVALID_ARGUMENTS",
            )

        cfg = ctx.config or load_ptc_config()
        clean_desc = str(description or "PTC script").strip()[:MAX_DESCRIPTION_CHARS] or "PTC script"
        effective_yield = (
            cfg.default_yield_time_ms
            if yield_time_ms is None
            else max(1_000, min(cfg.max_yield_time_ms, int(yield_time_ms)))
        )

        async with self._lock_for(session_id):
            existing = self._active_handlers.get(session_id)
            if existing is not None and not existing.status.is_terminal:
                return PTCOuterResult(
                    ok=False,
                    run_id=existing.run_id,
                    status=existing.status,
                    rendered_text=(
                        f"[PTC Error: {ACTIVE_RUN_EXISTS}] Session already has an active script "
                        f"(run_id={existing.run_id}). Emit only ONE run_code call per turn "
                        "(combine independent work inside one script with Promise.all), or call "
                        "wait_code(run_id) to continue or terminate the active script."
                    ),
                    error_code=ACTIVE_RUN_EXISTS,
                )

            try:
                if isinstance(self._runtime, PTCPreparableRuntime):
                    await self._runtime.prepare()
                exec_session = self._runtime.create_session(
                    memory_limit_mb=cfg.v8_hard_memory_limit_mb,
                    oom_headroom_mb=cfg.v8_oom_headroom_mb,
                    max_tool_result_bytes=cfg.max_tool_result_bytes,
                )
            except PTCNativeRuntimeUnavailableError as exc:
                from jiuwenswarm.common.i18n import resolved_runtime_language, t

                error_message = t("tools.ptc.native_unavailable", language=resolved_runtime_language())
                return PTCOuterResult(
                    ok=False,
                    run_id="",
                    status=ScriptRunStatus.FAILED,
                    rendered_text=f"[PTC Error: {exc.code}] {error_message}",
                    error_code=exc.code,
                )

            run_id = f"ptc_{uuid4().hex[:12]}"
            handler = ScriptRunHandler(
                run_id=run_id,
                session_id=session_id,
                description=clean_desc,
                parent_tool_call_id=parent_tool_call_id,
                code=code,
                ctx=ctx,
                session=exec_session,
                config=cfg,
            )
            self._active_handlers[session_id] = handler
            await handler.start()

        result = await handler.wait_slice(effective_yield, parent_tool_call_id=parent_tool_call_id)
        if handler.status.is_terminal:
            async with self._lock_for(session_id):
                if self._active_handlers.get(session_id) is handler:
                    self._active_handlers.pop(session_id, None)
        return result

    async def wait_run(
        self,
        session_id: str,
        *,
        run_id: str,
        yield_time_ms: int | None = None,
        terminate: bool = False,
        parent_tool_call_id: str = "",
    ) -> PTCOuterResult:
        """``wait_code`` entry point: continue observing or terminate an active Script Run."""
        async with self._lock_for(session_id):
            handler = self._active_handlers.get(session_id)
            if handler is None or handler.run_id != run_id:
                return PTCOuterResult(
                    ok=False,
                    run_id=run_id,
                    status=ScriptRunStatus.FAILED,
                    rendered_text=(
                        f"[PTC Error: {RUN_NOT_FOUND}] No active script run '{run_id}' "
                        "found in this session."
                    ),
                    error_code=RUN_NOT_FOUND,
                )

        if terminate:
            result = await handler.terminate("terminate_requested")
        else:
            result = await handler.wait_slice(yield_time_ms, parent_tool_call_id=parent_tool_call_id)

        if handler.status.is_terminal:
            async with self._lock_for(session_id):
                if self._active_handlers.get(session_id) is handler:
                    self._active_handlers.pop(session_id, None)
        return result

    async def cleanup_session(self, session_id: str, *, reason: str = "turn_ended") -> None:
        """Force-terminate any lingering Script Run for *session_id* (INV-02, INV-06)."""
        async with self._lock_for(session_id):
            handler = self._active_handlers.pop(session_id, None)
        if handler is not None:
            await handler.terminate(reason)


_GLOBAL_PTC_MANAGER: PTCScriptRunManager | None = None


def get_ptc_run_manager() -> PTCScriptRunManager:
    """Return the process-wide singleton ``PTCScriptRunManager`` (strictly lazy V8)."""
    global _GLOBAL_PTC_MANAGER
    if _GLOBAL_PTC_MANAGER is None:
        _GLOBAL_PTC_MANAGER = PTCScriptRunManager()
    return _GLOBAL_PTC_MANAGER


async def cleanup_ptc_session_if_active(
    session_id: str | None,
    *,
    reason: str = "user_stop",
) -> bool:
    """Force-terminate any active PTC Script Run for *session_id* with zero lazy-load cost.

    Returns ``True`` if an active run existed and was cleaned up, ``False`` otherwise.
    Never creates the global manager or imports ``jiuwenswarm_ptc_v8`` on non-PTC sessions.
    """
    sid = str(session_id or "").strip()
    if not sid or _GLOBAL_PTC_MANAGER is None:
        return False
    if _GLOBAL_PTC_MANAGER.get_active_handler(sid) is None:
        return False
    await _GLOBAL_PTC_MANAGER.cleanup_session(sid, reason=reason)
    return True


__all__ = [
    "ACTIVE_RUN_EXISTS",
    "IncrementalOutputBuffer",
    "MAX_CODE_CHARS",
    "MAX_DESCRIPTION_CHARS",
    "PTCExecutionContext",
    "PTCOuterResult",
    "PTCScriptRunManager",
    "PausableDeadlineTimer",
    "RUN_NOT_FOUND",
    "ScriptRunHandler",
    "ScriptRunStatus",
    "cleanup_ptc_session_if_active",
    "get_ptc_run_manager",
]
