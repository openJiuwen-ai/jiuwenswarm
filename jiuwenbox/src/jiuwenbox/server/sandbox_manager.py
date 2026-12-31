# Copyright (c) Huawei Technologies Co., Ltd. 2025. All rights reserved.
"""Sandbox lifecycle manager.

Coordinates runtime adapters, policy engine, and audit logger to manage
the full lifecycle of sandboxes: create -> start -> stop -> delete.
Persists sandbox state to disk for crash recovery.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import json
import logging
import os
import textwrap
import threading
import time
from collections import OrderedDict
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

# Cap stdout/stderr at this many chars per audit event. Large model
# completions can dump megabytes, which is fine to keep in the runtime
# log file but explodes the audit JSONL (one line per event, designed to
# be cheap to ``tail -f``). 4 KiB is enough to keep error messages /
# tracebacks intact while keeping the audit file bounded.
_AUDIT_OUTPUT_LIMIT = 4096
_CREATE_CONCURRENCY_ENV = "JIUWENBOX_CREATE_CONCURRENCY"
_DEFAULT_CREATE_CONCURRENCY = 16
_RESOLVED_POLICY_CACHE_LIMIT = 64


def create_concurrency() -> int:
    """How many sandbox creates may run the blocking checkout at once.

    Unset means 16. The limit is an ``asyncio.Semaphore`` around the worker
    thread, so extra requests wait on the event loop instead of starting more
    threads that keep the GIL. ``JIUWENBOX_IO_THREADS`` stays the pool size
    for every other blocking call.
    """
    raw = os.environ.get(_CREATE_CONCURRENCY_ENV)
    if raw is None or not raw.strip():
        return _DEFAULT_CREATE_CONCURRENCY
    try:
        return max(1, int(raw.strip()))
    except ValueError:
        logger.warning("Ignoring invalid %s=%r", _CREATE_CONCURRENCY_ENV, raw)
        return _DEFAULT_CREATE_CONCURRENCY


def _policy_material_key(
    policy_data: SecurityPolicy | Mapping[str, object] | None,
) -> str:
    """Stable text for one request body. ``None`` is the server default."""
    if policy_data is None:
        return ""
    if isinstance(policy_data, SecurityPolicy):
        return policy_data.model_dump_json()
    try:
        return json.dumps(policy_data, sort_keys=True, separators=(",", ":"), default=str)
    except TypeError:
        return repr(policy_data)


def _local_now() -> datetime:
    """Current local time. UTC is converted so the zone argument stays explicit."""
    return datetime.now(timezone.utc).astimezone()


def _truncate_for_audit(text: str | None, *, limit: int = _AUDIT_OUTPUT_LIMIT) -> str:
    """Return ``text`` clipped to ``limit`` chars with a visible marker.

    The tail is preferred over the head because errors typically surface
    at the end of stderr; truncation is annotated inline so the operator
    is not misled into thinking they have the full output.
    """
    if not text:
        return ""
    if len(text) <= limit:
        return text
    return text[-limit:] + f"\n[truncated, total {len(text)} chars]"


def _is_daemon_ipc_exec_failure(result: ExecResult) -> bool:
    stderr = result.stderr or ""
    if result.exit_code == 124 and "daemon IPC timeout" in stderr:
        return True
    # Only retry pre-execution daemon unavailability; mid-exec transport
    # failures may already have run non-idempotent commands or hit OOM.
    return (
        "daemon IPC channel unavailable" in stderr
        or "daemon IPC unavailable" in stderr
    )


def _is_daemon_ipc_file_op_failure(result: RuntimeFileOpResult) -> bool:
    if result.ok:
        return False
    return result.error in ("daemon_unavailable", "transport_failure")

from jiuwenbox import perf_trace
from jiuwenbox.logging_config import configure_logging
from jiuwenbox.models.common import AuditEventType
from jiuwenbox.models.policy import (
    ConchDirectionPolicy,
    ConchNetworkPolicy,
    NetworkMode,
    NetworkRulePolicy,
    SecurityPolicy,
    TimeoutPolicy,
)
from jiuwenbox.models.sandbox import (
    BackgroundExecResult,
    BackgroundJobStatus,
    BackgroundJobSummary,
    ExecResult,
    KillBackgroundJobResult,
    PolicyMode,
    SandboxPhase,
    SandboxRef,
    SandboxSpec,
    generate_job_id,
    generate_sandbox_id,
    validate_custom_job_id,
    validate_custom_sandbox_id,
)
from jiuwenbox.server.audit_logger import AuditLogger
from jiuwenbox.server.policy_engine import PolicyEngine, PolicyValidationError
from jiuwenbox.server.policy_reader import PolicyReader
from jiuwenbox.server.runtime.base import (
    RuntimeAdapter,
    RuntimeBackgroundExecRequest,
    RuntimeExecRequest,
    RuntimeFileOpResult,
)
from jiuwenbox.server.runtime.process import BackgroundJobNotFoundError, ProcessRuntime
from jiuwenbox.supervisor.network import NetworkSetupError
from jiuwenbox.server.workspace import JIUWENBOX_HOME
from jiuwenbox.server.policy_update_store import PolicyUpdateStore
from jiuwenbox.server.runtime.errors import (
    SandboxConflictError,
    SandboxCreateError,
    SandboxNotFoundError,
    SandboxStateError,
)

RUNTIME_PROCESS = "process"
RUNTIME_CONCH = "conch"
RUNTIME_LITE = "lite"


def _public_start_error(error: Exception, fallback: str) -> str:
    if isinstance(error, SandboxCreateError):
        return error.public_message
    if isinstance(error, NetworkSetupError):
        if "xtables lock" in str(error).lower():
            return "Sandbox network setup failed: xtables lock is busy"
        return "Sandbox network setup failed"
    return fallback


def normalize_sandbox_runtime(sandbox_runtime: str | None) -> str:
    """Map API ``sandbox_runtime`` create values to stored SandboxRef values."""
    if sandbox_runtime is None:
        return RUNTIME_PROCESS
    value = sandbox_runtime.strip().lower()
    if value == "" or value == "bwrap":
        return RUNTIME_PROCESS
    if value == "conch":
        return RUNTIME_CONCH
    if value == RUNTIME_LITE:
        return RUNTIME_LITE
    raise PolicyValidationError(
        f"Unsupported sandbox_runtime {sandbox_runtime!r}; "
        "expected 'bwrap', 'conch' or 'lite'"
    )


configure_logging()
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class SandboxExecRequest:
    command: list[str]
    workdir: str | None = None
    env: dict[str, str] | None = None
    stdin_data: bytes | None = None
    timeout: float | None = None
    execution_mode: str = "serial"


@dataclass(frozen=True)
class SandboxBackgroundExecRequest:
    command: list[str]
    job_id: str | None = None
    workdir: str | None = None
    env: dict[str, str] | None = None
    stdin_data: bytes | None = None


@dataclass(frozen=True)
class _RegistrationRolledBack(Exception):
    """Prepare failed and the in-memory sandbox registration was removed."""


@dataclass(frozen=True)
class SandboxListRequest:
    sandbox_path: str
    recursive: bool = False
    max_depth: int | None = None
    include_files: bool = True
    include_dirs: bool = True


class SandboxManager:
    """Manages sandbox lifecycle and state."""

    def __init__(
        self,
        runtime: RuntimeAdapter | None = None,
        policy_engine: PolicyEngine | None = None,
        audit_logger: AuditLogger | None = None,
        state_dir: Path | None = None,
        policy_reader: PolicyReader | None = None,
        policy_path: Path | None = None,
        update_policy_path: Path | None = None,
    ) -> None:
        self.runtime = runtime or ProcessRuntime()
        self._conch_runtime = None
        self._lite = None
        self._policy_updates_enabled = (
            os.getenv("JIUWENBOX_RUNTIME_PROFILE", "").lower() == "agentos"
            or update_policy_path is not None
        )
        self.update_store = PolicyUpdateStore(path=update_policy_path)
        self.policy_engine = policy_engine or PolicyEngine()
        self.audit = audit_logger or AuditLogger()
        self.state_dir = state_dir or JIUWENBOX_HOME / "sandboxes"
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.policy_reader = policy_reader or PolicyReader(
            policy_engine=self.policy_engine,
            policy_path=policy_path,
        )
        base_policy = self.policy_reader.load_policy()
        self._policy_epoch = 0
        self._policy_cache_lock = threading.Lock()
        self._resolved_policy_cache: OrderedDict[tuple[int, str, str], SecurityPolicy] = OrderedDict()
        # 启动参数（JIUWENBOX_POLICY_PATH / 内置 YAML）是默认策略。
        # update_policy.yaml 只记录本次进程内的运行时合并，下次启动不读它。
        if self._policy_updates_enabled and self.update_store.path.is_file():
            logger.info(
                "Ignoring persisted default policy at %s; startup policy is %s",
                self.update_store.path,
                getattr(self.policy_reader, "policy_path", self.policy_reader),
            )
        self._replace_default_policy(base_policy)

        self._lock = asyncio.Lock()
        self._create_concurrency = create_concurrency()
        self._create_semaphore: asyncio.Semaphore | None = None
        self._state_write_lock = threading.Lock()
        self._persist_tasks: set[asyncio.Task[None]] = set()
        self._sandboxes: dict[str, SandboxRef] = {}
        self._policies: dict[str, SecurityPolicy] = {}
        self._inflight_ops: dict[str, int] = {}
        # Per-sandbox serialization for exec/background-launch operations.
        # Sandboxes remain independent of each other; only operations targeting
        # the same sandbox_id share a lock.
        self._exec_locks: dict[str, asyncio.Lock] = {}
        # 空闲沙箱淘汰: 后台 reaper task 句柄 + stop event。``None`` 表示当前没有
        # reaper 在跑 (idle_timeout 未配置 / 已被禁用 / 服务尚未 startup)。
        self._idle_reaper_task: asyncio.Task | None = None
        self._idle_reaper_stop: asyncio.Event | None = None
        # Sandbox state is treated as ephemeral: jiuwenbox starts up with an empty
        # registry, regardless of any leftover files under ``state_dir`` /
        # ``policies_dir``. The dirs themselves are recreated above so subsequent
        # ``create_sandbox`` calls can still persist YAML / JSON during a single
        # process lifetime, but nothing is read back on boot.
        #
        # On graceful shutdown ``clear_persistent_state`` wipes both dirs so a
        # subsequent jiuwenbox launch never sees stale sandbox descriptors. This
        # avoids accidentally "reviving" dead sandboxes whose backing bubblewrap
        # processes / netns / cgroup state no longer exist.

    def _ensure_create_semaphore(self) -> asyncio.Semaphore:
        """Build the create gate on the loop that will await it."""
        sem = self._create_semaphore
        if sem is None:
            sem = asyncio.Semaphore(self._create_concurrency)
            self._create_semaphore = sem
        return sem

    def _replace_default_policy(self, policy: SecurityPolicy) -> None:
        """Install ``policy`` as the default and drop resolved copies of the previous one."""
        with self._policy_cache_lock:
            self.policy = policy
            self._policy_epoch += 1
            self._resolved_policy_cache.clear()

    def _resolve_effective_policy(
        self,
        policy_data: SecurityPolicy | Mapping[str, object] | None,
        policy_mode: PolicyMode,
    ) -> SecurityPolicy:
        """Return a private copy of the merged, validated policy.

        Identical request bodies reuse one validated object. The key is the
        default-policy epoch, the mode, and the canonical request JSON. Each
        sandbox still gets its own copy, because later updates must not leak
        across ids. stdout and stderr are not part of the key. Replacing the
        default policy bumps the epoch and clears the cache.
        """
        key = (self._policy_epoch, policy_mode.value, _policy_material_key(policy_data))
        with self._policy_cache_lock:
            cached = self._resolved_policy_cache.get(key)
            if cached is not None:
                self._resolved_policy_cache.move_to_end(key)
        if cached is not None:
            return cached.model_copy(deep=True)

        base_policy = self.policy.model_copy(deep=True)
        if policy_data is None:
            policy = base_policy
        else:
            if isinstance(policy_data, SecurityPolicy):
                policy_payload: SecurityPolicy | Mapping[str, object] = policy_data
            else:
                policy_payload = dict(policy_data)
            if policy_mode == PolicyMode.APPEND:
                policy = self.policy_engine.merge_policy(base_policy, policy_payload)
            elif isinstance(policy_payload, SecurityPolicy):
                policy = policy_payload.model_copy(deep=True)
            else:
                policy = SecurityPolicy.model_validate(policy_payload)
        self.policy_engine.validate_policy(policy)
        with self._policy_cache_lock:
            if key[0] != self._policy_epoch:
                return policy.model_copy(deep=True)
            current = self._resolved_policy_cache.get(key)
            if current is None:
                self._resolved_policy_cache[key] = policy
                self._resolved_policy_cache.move_to_end(key)
                while len(self._resolved_policy_cache) > _RESOLVED_POLICY_CACHE_LIMIT:
                    self._resolved_policy_cache.popitem(last=False)
            else:
                policy = current
                self._resolved_policy_cache.move_to_end(key)
        return policy.model_copy(deep=True)

    def _load_state(self) -> None:
        """Load persisted sandbox state from ``state_dir``.

        No longer invoked from ``__init__``: jiuwenbox treats sandbox registry
        as ephemeral across restarts (see ``__init__`` for rationale). Kept as
        an opt-in helper for tooling that explicitly wants to inspect leftover
        state files.
        """
        for state_file in self.state_dir.glob("*.json"):
            try:
                data = json.loads(state_file.read_text())
                ref = SandboxRef.model_validate(data)
                self._sandboxes[ref.id] = ref
                logger.info("Loaded sandbox state: %s (%s)", ref.id, ref.phase.value)
            except Exception:
                logger.warning("Failed to load state from %s", state_file, exc_info=True)

    def clear_persistent_state(self) -> None:
        """Remove all sandbox / policy descriptors from disk.

        Called from the FastAPI lifespan shutdown hook so the next boot starts
        from a clean slate. The directories themselves are preserved (recreated
        if missing) so other code that grabs ``state_dir`` / ``policies_dir``
        paths during shutdown won't ``FileNotFoundError``.

        This method is *best-effort*: any single-file removal failure is logged
        but does not abort the rest of the cleanup. Note that this method only
        wipes on-disk descriptors; live ``sandbox-daemon.py`` / bubblewrap
        children are spawned with ``start_new_session=True`` (their own session
        + pgrp) so they **do not** die automatically when uvicorn exits. To
        actually tear down running sandboxes during shutdown, call
        :meth:`shutdown_all_sandboxes` first.
        """
        for label, directory, pattern in (
            ("sandbox state", self.state_dir, "*.json"),
            ("sandbox policy", self.policy_engine.policies_dir, "*.yaml"),
        ):
            if not directory.exists():
                continue
            removed = 0
            for entry in directory.glob(pattern):
                try:
                    entry.unlink()
                    removed += 1
                except FileNotFoundError:
                    continue
                except OSError as exc:
                    logger.warning(
                        "clear_persistent_state: failed to remove %s %s: %s",
                        label,
                        entry,
                        exc,
                    )
            logger.info(
                "clear_persistent_state: removed %d %s file(s) under %s",
                removed,
                label,
                directory,
            )

        # Match the docstring: preserve (recreate if missing) so late writers
        # during shutdown cannot FileNotFoundError on state_dir / policies_dir.
        for label, directory in (
            ("sandbox state", self.state_dir),
            ("sandbox policy", self.policy_engine.policies_dir),
        ):
            try:
                directory.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                logger.warning(
                    "clear_persistent_state: failed to recreate %s dir %s: %s",
                    label,
                    directory,
                    exc,
                )

    async def shutdown_all_sandboxes(self) -> None:
        """Best-effort teardown of every registered sandbox.

        Called from the FastAPI lifespan shutdown hook *before*
        :meth:`clear_persistent_state` so that the per-sandbox bubblewrap
        process group (and the ``sandbox-daemon.py`` running inside it) are
        actually terminated instead of being reparented to PID 1 when the
        jiuwenbox-server process exits. Each sandbox is torn down via
        :meth:`delete_sandbox`, which routes through
        ``runtime.cleanup`` -> ``runtime.stop`` -> ``os.killpg(SIGTERM/SIGKILL)``
        on the daemon's own session group.

        Individual failures are logged but do not abort the remaining
        teardowns; the goal is to avoid leaking orphan processes even if one
        sandbox's daemon refuses to cooperate.
        """
        async with self._lock:
            sandbox_ids = list(self._sandboxes.keys())
        if not sandbox_ids:
            logger.info("shutdown_all_sandboxes: no live sandboxes to tear down")
            return
        logger.info(
            "shutdown_all_sandboxes: tearing down %d sandbox(es): %s",
            len(sandbox_ids),
            sandbox_ids,
        )
        for sandbox_id in sandbox_ids:
            try:
                await self.delete_sandbox(sandbox_id)
            except SandboxNotFoundError:
                # Already deleted between the snapshot above and now; treat
                # as a clean teardown.
                continue
            except Exception:  # noqa: BLE001
                logger.exception(
                    "shutdown_all_sandboxes: delete_sandbox(%s) failed",
                    sandbox_id,
                )

    def drop_all_host_uplinks(self) -> None:
        """Best-effort: drop isolated-mode host veths without waiting on daemons."""
        drop = getattr(self.runtime, "drop_all_host_uplinks", None)
        if callable(drop):
            drop()

    def start_idle_reaper(self) -> None:
        """Spin up the background idle-sandbox reaper task if configured.

        Reads ``self.policy.timeout``; if ``idle_timeout`` is ``None`` or
        ``<= 0`` (the default), the feature is disabled and this method is
        a no-op. Otherwise a single asyncio task runs forever in the
        background polling every ``idle_check_interval`` seconds and
        deletes any idle sandbox (no in-flight operations, no running
        background jobs, and latest activity older than ``idle_timeout``).

        Must be called from inside the running event loop (e.g. the
        FastAPI lifespan startup hook). Safe to call multiple times --
        subsequent calls become no-ops when a reaper is already running.
        """
        timeout_cfg = self.policy.timeout
        if timeout_cfg.idle_timeout is None:
            return
        if self._idle_reaper_task is not None and not self._idle_reaper_task.done():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            logger.warning(
                "start_idle_reaper called outside a running event loop; "
                "idle sandbox reaping will not be active",
            )
            return
        self._idle_reaper_stop = asyncio.Event()
        self._idle_reaper_task = loop.create_task(
            self._idle_reaper_loop(
                idle_timeout=timeout_cfg.idle_timeout,
                check_interval=timeout_cfg.idle_check_interval,
                stop_event=self._idle_reaper_stop,
            ),
            name="jiuwenbox-idle-reaper",
        )
        logger.info(
            "idle reaper started: idle_timeout=%.1fs check_interval=%.1fs",
            timeout_cfg.idle_timeout,
            timeout_cfg.idle_check_interval,
        )

    async def update_timeout_policy(
        self,
        new_timeout: TimeoutPolicy,
    ) -> TimeoutPolicy:
        """Replace the server-level ``timeout`` policy and restart the reaper.
        """
        if new_timeout == self.policy.timeout:
            reaper_alive = (
                self._idle_reaper_task is not None
                and not self._idle_reaper_task.done()
            )
            # ``idle_timeout is None`` 时 ``start_idle_reaper`` 永远是 no-op,
            # 所以 "无 reaper" 与 "禁用" 等价, 同样可以短路掉。
            if reaper_alive or new_timeout.idle_timeout is None:
                return self.policy.timeout
        # Stop first so the old reaper -- which captured the previous
        # idle_timeout / idle_check_interval by value when it was launched --
        # does not race the new one.
        await self.stop_idle_reaper()
        self._replace_default_policy(self.policy.model_copy(update={"timeout": new_timeout}))
        self.start_idle_reaper()
        return self.policy.timeout

    async def stop_idle_reaper(self) -> None:
        """Signal the reaper to exit and await its termination.

        Called from the lifespan shutdown hook *before*
        :meth:`shutdown_all_sandboxes` so the reaper cannot race with
        explicit teardown (the reaper holds ``self._lock`` briefly when
        sampling, and ``delete_sandbox`` also grabs it -- letting the
        reaper run during shutdown would interleave their work and waste
        time deleting things that are about to be deleted anyway).
        """
        task = self._idle_reaper_task
        stop_event = self._idle_reaper_stop
        if task is None or stop_event is None:
            return
        stop_event.set()
        try:
            await asyncio.wait_for(task, timeout=5.0)
        except asyncio.TimeoutError:
            logger.warning("idle reaper did not stop within 5s; cancelling")
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
        except Exception:  # noqa: BLE001
            logger.exception("idle reaper raised on shutdown")
        finally:
            self._idle_reaper_task = None
            self._idle_reaper_stop = None

    @staticmethod
    def _reference_active_ts_utc(ref: SandboxRef) -> datetime:
        """Return the sandbox's latest activity timestamp normalized to UTC."""
        reference_ts = ref.last_active_at or ref.started_at or ref.created_at
        # Naive values are local wall time (same as created_at).
        # astimezone() converts those, and older UTC values, to UTC.
        return reference_ts.astimezone(timezone.utc)

    async def _check_sandbox_background_activity(
        self,
        sandbox_id: str,
        runtime: RuntimeAdapter,
    ) -> tuple[int, datetime | None, bool]:
        """Inspect background job state for idle-reaping decisions.

        Returns:
            Tuple ``(running_jobs, latest_finished_at_utc, probe_failed)``.
            When ``runtime.is_running(sandbox_id)`` reports the sandbox is no
            longer alive, returns ``(0, None, False)`` so stale job records
            cannot pin a dead sandbox forever on any runtime.
        """
        try:
            jobs = await runtime.list_background_jobs(sandbox_id, running_only=False)
        except (SandboxNotFoundError, NotImplementedError):
            return 0, None, False
        except Exception:  # noqa: BLE001
            logger.warning(
                "idle reaper: failed to inspect background jobs for sandbox %s; skipping this cycle",
                sandbox_id,
                exc_info=True,
            )
            return 0, None, True

        running_count = 0
        latest_finished_at: datetime | None = None
        for job in jobs:
            if job.running:
                running_count += 1
                continue
            if job.finished_at is not None:
                finished_utc = job.finished_at.astimezone(timezone.utc)
                if latest_finished_at is None or finished_utc > latest_finished_at:
                    latest_finished_at = finished_utc

        if running_count > 0:
            try:
                alive = await runtime.is_running(sandbox_id)
            except SandboxNotFoundError:
                return 0, None, False
            except Exception:  # noqa: BLE001
                logger.warning(
                    "idle reaper: failed to check liveness for sandbox %s; skipping this cycle",
                    sandbox_id,
                    exc_info=True,
                )
                return 0, None, True
            if not alive:
                return 0, None, False

        return running_count, latest_finished_at, False

    async def _try_claim_idle_sandbox_for_delete(
        self,
        sandbox_id: str,
        *,
        cutoff: float,
    ) -> RuntimeAdapter | None:
        """Atomically re-verify idleness under ``self._lock`` and enter ``DELETING``."""
        async with self._lock:
            ref = self._sandboxes.get(sandbox_id)
            if ref is None or ref.phase != SandboxPhase.READY:
                return None
            inflight = self._inflight_ops.get(sandbox_id, 0)
            if inflight > 0:
                logger.info(
                    "idle reaper: skipping sandbox %s before delete "
                    "(reason=in_flight_ops, in_flight_ops=%d)",
                    sandbox_id,
                    inflight,
                )
                return None
            if self._reference_active_ts_utc(ref).timestamp() >= cutoff:
                logger.info(
                    "idle reaper: skipping sandbox %s before delete (reason=became_active)",
                    sandbox_id,
                )
                return None
            runtime = self._runtime_for(ref)
            ref.phase = SandboxPhase.DELETING
            self._save_state(ref)
            return runtime

    async def _teardown_deleting_sandbox(
        self,
        sandbox_id: str,
        runtime: RuntimeAdapter,
        *,
        idle_timeout: float | None = None,
    ) -> None:
        """Run runtime cleanup, audit logging, and registry removal for a ``DELETING`` sandbox."""
        # Cleanup can wait on processes and namespace teardown. Keep it outside
        # the global state lock so deleting one sandbox does not block unrelated
        # sandbox operations.
        await runtime.cleanup(sandbox_id)
        self.policy_engine.delete_sandbox_policy(sandbox_id)
        if idle_timeout is not None:
            self.audit.log(
                AuditEventType.SANDBOX_DELETED,
                sandbox_id,
                reason="idle_timeout",
                idle_timeout_seconds=idle_timeout,
            )
        else:
            self.audit.log(AuditEventType.SANDBOX_DELETED, sandbox_id)

        async with self._lock:
            self._sandboxes.pop(sandbox_id, None)
            self._policies.pop(sandbox_id, None)
            # Retain the per-ID exec lock entry: a concurrent exec may still
            # hold or wait on it, and recreating the same sandbox_id must
            # reuse that lock so old and new executions stay serialized.
            self._delete_state(sandbox_id)

    def _collect_idle_candidates_unlocked(
        self,
        *,
        cutoff: float,
    ) -> list[tuple[str, RuntimeAdapter]]:
        """Collect READY idle candidates while holding ``self._lock``."""
        candidates: list[tuple[str, RuntimeAdapter]] = []
        for sid, ref in self._sandboxes.items():
            # Only consider READY sandboxes: PROVISIONING is still spinning up
            # its bwrap / daemon; DELETING/STOPPED/ERROR have no live daemon.
            if ref.phase != SandboxPhase.READY:
                continue
            try:
                if self._reference_active_ts_utc(ref).timestamp() >= cutoff:
                    continue
                inflight = self._inflight_ops.get(sid, 0)
                if inflight > 0:
                    logger.info(
                        "idle reaper: skipping sandbox %s "
                        "(reason=in_flight_ops, in_flight_ops=%d)",
                        sid,
                        inflight,
                    )
                    continue
                candidates.append((sid, self._runtime_for(ref)))
            except Exception:  # noqa: BLE001
                logger.exception(
                    "idle reaper: failed to inspect sandbox %s",
                    sid,
                )
        return candidates

    async def _reap_idle_sandboxes_once(self, *, idle_timeout: float) -> list[str]:
        """Run one idle-reaper sweep and return the list of reaped sandbox IDs.

        A sandbox is only considered idle when all three hold:
        1. No in-flight sandbox manager operations (exec / background / file ops).
        2. No running background jobs inside the sandbox.
        3. Last activity (including completion of recent operations or background
           jobs) is older than ``idle_timeout``.
        """
        now = datetime.now(timezone.utc)
        cutoff = now.timestamp() - idle_timeout
        async with self._lock:
            candidates = self._collect_idle_candidates_unlocked(cutoff=cutoff)

        if not candidates:
            return []

        reaped: list[str] = []
        for sid, runtime in candidates:
            running_jobs, latest_finished_at, probe_failed = (
                await self._check_sandbox_background_activity(sid, runtime)
            )
            if probe_failed:
                continue
            if running_jobs > 0:
                logger.info(
                    "idle reaper: skipping sandbox %s "
                    "(reason=running_background_jobs, running_jobs=%d)",
                    sid,
                    running_jobs,
                )
                continue
            try:
                if latest_finished_at is not None:
                    async with self._lock:
                        ref = self._sandboxes.get(sid)
                        if (
                            ref is not None
                            and ref.phase == SandboxPhase.READY
                            and latest_finished_at.timestamp()
                            > self._reference_active_ts_utc(ref).timestamp()
                        ):
                            ref.last_active_at = latest_finished_at.astimezone()
                    if latest_finished_at.timestamp() >= cutoff:
                        logger.info(
                            "idle reaper: skipping sandbox %s "
                            "(reason=recent_background_job_finished, finished_at=%s)",
                            sid,
                            latest_finished_at.isoformat(),
                        )
                        continue

                claimed_runtime = await self._try_claim_idle_sandbox_for_delete(
                    sid,
                    cutoff=cutoff,
                )
                if claimed_runtime is None:
                    continue

                logger.info(
                    "idle reaper: deleting sandbox %s idle > %.1fs",
                    sid,
                    idle_timeout,
                )
                await self._teardown_deleting_sandbox(
                    sid,
                    claimed_runtime,
                    idle_timeout=idle_timeout,
                )
                reaped.append(sid)
            except SandboxNotFoundError:
                # Raced with an external delete; treat as a clean teardown.
                continue
            except Exception:  # noqa: BLE001
                logger.exception(
                    "idle reaper: delete_sandbox(%s) failed", sid,
                )
        return reaped

    async def _idle_reaper_loop(
        self,
        *,
        idle_timeout: float,
        check_interval: float,
        stop_event: asyncio.Event,
    ) -> None:
        """Per-``check_interval`` poll: delete sandboxes idle longer than
        ``idle_timeout``.

        Idleness requires no in-flight operations, no running background jobs,
        and ``last_active_at`` (falling back to ``started_at`` / ``created_at``)
        older than ``idle_timeout``. ``DELETING`` / ``STOPPED`` sandboxes are
        skipped because they are either already on the way out or carry no live
        daemon to reap. Per-sandbox failures are swallowed (logged with stack
        trace) so a single broken sandbox cannot stall the entire reaper.
        """
        while True:
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=check_interval)
                # Stop event fired -> exit cleanly.
                return
            except asyncio.TimeoutError:
                pass

            try:
                await self._reap_idle_sandboxes_once(idle_timeout=idle_timeout)
            except Exception:  # noqa: BLE001
                logger.exception("idle reaper: sweep cycle failed")

    def register_zombie_reaper(
        self,
        loop: asyncio.AbstractEventLoop | None = None,
    ) -> bool:
        """Forward SIGCHLD reaper registration to the underlying runtime.

        Defined as a thin pass-through so the FastAPI lifespan hook can talk
        to the manager (the only object it already holds) instead of having
        to reach into ``self.runtime`` -- runtimes other than
        :class:`ProcessRuntime` may not need a reaper at all, in which case
        they can return ``True`` and the lifespan code stays uniform.
        """
        register = getattr(self.runtime, "register_zombie_reaper", None)
        if register is None:
            return True
        return register(loop)

    def unregister_zombie_reaper(
        self,
        loop: asyncio.AbstractEventLoop | None = None,
    ) -> None:
        unregister = getattr(self.runtime, "unregister_zombie_reaper", None)
        if unregister is None:
            return
        unregister(loop)

    async def _resolve_sandbox_ip_address(
        self,
        sandbox_id: str,
        runtime: RuntimeAdapter | None = None,
    ) -> str | None:
        """Best-effort IPv4 snapshot after create/start. Failures yield None."""
        adapter = runtime
        if adapter is None:
            ref = self._sandboxes.get(sandbox_id)
            if ref is None:
                return None
            adapter = self._runtime_for(ref)
        try:
            return await adapter.get_sandbox_ip_address(sandbox_id)
        except Exception:
            logger.debug(
                "Failed to resolve IP address for sandbox %s",
                sandbox_id,
                exc_info=True,
            )
            return None

    def _save_state(self, sandbox: SandboxRef) -> None:
        """Persist a single sandbox's state to disk."""
        with self._state_write_lock:
            self._write_state_file(sandbox)

    def _write_state_file(self, sandbox: SandboxRef) -> None:
        # Defend against a missing state_dir (e.g. wiped after process start):
        # mkdir only happens in ``__init__`` otherwise, so a vanished parent
        # would turn every create into an unhandled FileNotFoundError / HTTP 500.
        self.state_dir.mkdir(parents=True, exist_ok=True)
        path = self.state_dir / f"{sandbox.id}.json"
        path.write_text(sandbox.model_dump_json(indent=2))

    def _delete_state(self, sandbox_id: str) -> None:
        with self._state_write_lock:
            path = self.state_dir / f"{sandbox_id}.json"
            path.unlink(missing_ok=True)

    def _get_sandbox(self, sandbox_id: str) -> SandboxRef:
        ref = self._sandboxes.get(sandbox_id)
        if ref is None:
            raise SandboxNotFoundError(f"Sandbox '{sandbox_id}' not found")
        return ref

    @staticmethod
    def _mark_active(ref: SandboxRef) -> None:
        """Stamp ``ref.last_active_at`` with the current local time.

        Caller must already hold ``self._lock`` (typical pattern: call this
        right after the phase==READY check inside the same ``async with``
        block, so the timestamp is established before the IO call leaves the
        lock and races with the idle reaper).
        """
        ref.last_active_at = _local_now()

    @asynccontextmanager
    async def _track_active_op(
        self,
        sandbox_id: str,
        *,
        require_ready: bool = True,
        action_desc: str = "operate on",
    ) -> AsyncIterator[tuple[SandboxRef, RuntimeAdapter, str]]:
        """Track an active sandbox operation across its entire execution window.

        Stamps ``last_active_at`` on entry and completion (while READY) and
        maintains an in-flight counter so the idle reaper never kills a sandbox
        mid-operation or immediately after a long operation finishes.
        """
        async with self._lock:
            ref = self._get_sandbox(sandbox_id)
            if require_ready and ref.phase != SandboxPhase.READY:
                raise SandboxStateError(
                    f"Cannot {action_desc} sandbox '{sandbox_id}': state is {ref.phase.value}"
                )
            if ref.phase == SandboxPhase.READY:
                self._mark_active(ref)
            self._inflight_ops[sandbox_id] = self._inflight_ops.get(sandbox_id, 0) + 1
            runtime = self._runtime_for(ref)
            runtime_name = ref.runtime

        try:
            yield ref, runtime, runtime_name
        finally:
            remaining = self._inflight_ops.get(sandbox_id, 0) - 1
            if remaining <= 0:
                self._inflight_ops.pop(sandbox_id, None)
            else:
                self._inflight_ops[sandbox_id] = remaining
            current = self._sandboxes.get(sandbox_id)
            if current is ref and current.phase == SandboxPhase.READY:
                self._mark_active(current)

    def _exec_lock_for(self, sandbox_id: str) -> asyncio.Lock:
        """Return the per-sandbox execution lock, creating it lazily on the loop.

        Entries are retained across delete/recreate so old and new executions
        for the same sandbox_id continue to share the same lock.
        """
        lock = self._exec_locks.get(sandbox_id)
        if lock is None:
            lock = asyncio.Lock()
            self._exec_locks[sandbox_id] = lock
        return lock

    @asynccontextmanager
    async def _execution_guard(
        self,
        sandbox_id: str,
        execution_mode: str = "serial",
    ) -> AsyncIterator[None]:
        """Serialize mutating exec work per sandbox unless parallel is requested."""
        if execution_mode not in ("serial", "parallel"):
            raise ValueError(f"Invalid execution_mode: {execution_mode!r}")
        if execution_mode == "parallel":
            yield
            return
        async with self._exec_lock_for(sandbox_id):
            yield

    def _is_sandbox_ready_for_restart(self, sandbox_id: str) -> bool:
        """Return whether a sandbox is still active and eligible for IPC-failure restart."""
        ref = self._sandboxes.get(sandbox_id)
        return ref is not None and ref.phase == SandboxPhase.READY

    async def create_sandbox(
        self,
        spec: SandboxSpec,
        policy_data: SecurityPolicy | Mapping[str, object] | None = None,
        policy_mode: PolicyMode = PolicyMode.OVERRIDE,
    ) -> SandboxRef:
        """Create a new sandbox."""
        lock_wait = perf_trace.begin("api.lock_wait", spec.sandbox_id or "-")
        async with self._lock:
            lock_wait.close()
            if spec.sandbox_id is None:
                sandbox_id = generate_sandbox_id()
                while sandbox_id in self._sandboxes:
                    sandbox_id = generate_sandbox_id()
            else:
                validate_custom_sandbox_id(spec.sandbox_id)
                if spec.sandbox_id in self._sandboxes:
                    raise SandboxConflictError(
                        f"Sandbox '{spec.sandbox_id}' already exists"
                    )
                sandbox_id = spec.sandbox_id
            logger.info("Creating sandbox %s", sandbox_id)
            # Policy parsing and the policy file stay off this lock. The
            # string runtime is enough for a concurrent delete to pick an
            # adapter; prepare may replace it before the process starts.
            ref = SandboxRef(
                id=sandbox_id,
                phase=SandboxPhase.PROVISIONING,
                runtime=normalize_sandbox_runtime(spec.sandbox_runtime),
                env=dict(spec.env),
                stdout=spec.stdout,
                stderr=spec.stderr,
            )
            self._sandboxes[sandbox_id] = ref

        # The gate covers policy preparation and runtime start. Blocking
        # ProcessRuntime checkouts and ConchRuntime creates stay on the worker
        # thread, while LiteRuntime awaits create() on the long-lived event loop
        # so persistent child processes and PDEATHSIG bind to the service thread.
        try:
            async with self._ensure_create_semaphore():
                deleted, pid, async_create = await asyncio.to_thread(
                    self._prepare_and_start,
                    ref,
                    spec,
                    policy_data,
                    policy_mode,
                )
                if not deleted and async_create is not None:
                    async_runtime, async_policy_path = async_create
                    with perf_trace.span("api.runtime_create", sandbox_id):
                        pid = await async_runtime.create(
                            sandbox_id=sandbox_id,
                            policy_path=async_policy_path,
                            env=ref.env,
                            stdout=ref.stdout,
                            stderr=ref.stderr,
                        )
        except _RegistrationRolledBack as rolled_back:
            cause = rolled_back.__cause__
            if cause is None:
                raise
            raise cause from None
        except Exception as e:
            async with self._lock:
                current_ref = self._sandboxes.get(sandbox_id)
                if current_ref is not ref or ref.phase == SandboxPhase.DELETING:
                    return ref
                ref.phase = SandboxPhase.ERROR
                ref.error_message = _public_start_error(
                    e, "Sandbox backend failed to create the sandbox",
                )
                ref.ip_address = None
                logger.error("Failed to create sandbox %s: %s", sandbox_id, e)
            await asyncio.to_thread(self._save_state, ref)
            return ref
        if deleted:
            return ref
        runtime = self._runtime_for(ref)
        ready_snapshot: SandboxRef | None = None
        try:
            with perf_trace.span("api.finalize", sandbox_id):
                ip_address = await self._resolve_sandbox_ip_address(
                    sandbox_id, runtime=runtime,
                )
                cleanup_after_create = False
                async with self._lock:
                    current_ref = self._sandboxes.get(sandbox_id)
                    if current_ref is not ref or ref.phase == SandboxPhase.DELETING:
                        cleanup_after_create = True
                    else:
                        ref.phase = SandboxPhase.READY
                        ref.pid = pid
                        ref.ip_address = ip_address
                        now = _local_now()
                        ref.started_at = now
                        # 沙箱刚创建即视为最近一次活跃, 避免在第一次 exec 到来之前就被
                        # reaper 当成 idle 误杀 (理论上不会, 但显式初始化更直白)。
                        ref.last_active_at = now
                        ready_snapshot = ref.model_copy(deep=True)
                if cleanup_after_create:
                    await runtime.cleanup(sandbox_id)
                else:
                    logger.info("Created sandbox %s", sandbox_id)
        except Exception as e:
            async with self._lock:
                current_ref = self._sandboxes.get(sandbox_id)
                if current_ref is not ref or ref.phase == SandboxPhase.DELETING:
                    return ref
                ref.phase = SandboxPhase.ERROR
                ref.error_message = _public_start_error(e, "Sandbox backend failed to create the sandbox")
                ref.ip_address = None
                logger.error("Failed to create sandbox %s: %s", sandbox_id, e)
                ready_snapshot = ref.model_copy(deep=True)
            await asyncio.to_thread(self._save_state, ready_snapshot)
            return ref

        policy = self._policies.get(sandbox_id)
        if ready_snapshot is not None and policy is not None:
            task = asyncio.create_task(
                asyncio.to_thread(self._persist_created_sandbox, sandbox_id, policy)
            )
            self._persist_tasks.add(task)
            task.add_done_callback(self._persist_tasks.discard)
        return ref

    def _persist_created_sandbox(self, sandbox_id: str, policy: SecurityPolicy) -> None:
        """Write state, the policy file, and audit events off the response path.

        The state file is written only while the live sandbox is still ready,
        so a stop or delete that landed first is not overwritten. A disk
        failure leaves the running sandbox in place.
        """
        try:
            with self._state_write_lock:
                current = self._sandboxes.get(sandbox_id)
                if current is not None and current.phase == SandboxPhase.READY:
                    self._write_state_file(current)
        except OSError:
            logger.warning(
                "Failed to persist state for sandbox %s", sandbox_id, exc_info=True,
            )
        try:
            self.policy_engine.write_sandbox_policy(sandbox_id, policy)
        except Exception:
            logger.warning(
                "Failed to persist policy for sandbox %s", sandbox_id, exc_info=True,
            )
        self.audit.log(AuditEventType.SANDBOX_CREATED, sandbox_id)
        self.audit.log(
            AuditEventType.POLICY_APPLIED,
            sandbox_id,
            policy_name=policy.name,
        )

    def _discard_registration(self, ref: SandboxRef) -> None:
        """Drop a sandbox that never finished prepare. Safe against a concurrent delete."""
        current = self._sandboxes.get(ref.id)
        if current is not ref:
            return
        self._sandboxes.pop(ref.id, None)
        self._policies.pop(ref.id, None)
        self._delete_state(ref.id)
        try:
            self.policy_engine.delete_sandbox_policy(ref.id)
        except OSError:
            logger.warning(
                "Failed to remove policy file while rolling back sandbox %s",
                ref.id,
                exc_info=True,
            )

    def _prepare_and_start(
        self,
        ref: SandboxRef,
        spec: SandboxSpec,
        policy_data: SecurityPolicy | Mapping[str, object] | None,
        policy_mode: PolicyMode,
    ) -> tuple[bool, int | None, tuple[RuntimeAdapter, Path] | None]:
        """Resolve the policy and either start a blocking runtime or defer async create.

        The first value is true when a concurrent delete won and nothing
        should be marked ready. Prepare failures remove the registration
        and surface as :class:`_RegistrationRolledBack`.
        """
        sandbox_id = ref.id
        try:
            with perf_trace.span("api.prepare", sandbox_id):
                runtime_name = normalize_sandbox_runtime(spec.sandbox_runtime)
                policy = self._resolve_effective_policy(policy_data, policy_mode)
                if runtime_name == RUNTIME_PROCESS and not (spec.sandbox_runtime or "").strip():
                    if getattr(policy, "runtime", "") == RUNTIME_LITE:
                        runtime_name = RUNTIME_LITE
                logger.debug(
                    "Creating sandbox %s with policy %s", sandbox_id, str(policy),
                )
                if runtime_name == RUNTIME_CONCH:
                    if spec.stdout or spec.stderr:
                        raise PolicyValidationError(
                            "Conch does not support host stdout/stderr redirects",
                        )
                    self.policy_engine.validate_conch_policy(policy)
                ref.runtime = runtime_name
                self._policies[sandbox_id] = policy
                policy_path = self.policy_engine.policies_dir / f"{sandbox_id}_sandbox_policy.yaml"
        except Exception as exc:
            self._discard_registration(ref)
            raise _RegistrationRolledBack() from exc

        if ref.phase == SandboxPhase.DELETING or self._sandboxes.get(sandbox_id) is not ref:
            return True, None, None
        runtime = self._runtime_for(ref)
        blocking = getattr(runtime, "create_blocking", None)
        # Process checkout receives the policy object. Conch and Lite read the
        # YAML inside ``create`` and fail if it is still missing.
        if blocking is None:
            try:
                policy_path = self.policy_engine.write_sandbox_policy(sandbox_id, policy)
            except Exception as exc:
                self._discard_registration(ref)
                raise _RegistrationRolledBack() from exc
            if ref.runtime == RUNTIME_LITE:
                return False, None, (runtime, policy_path)
        with perf_trace.span("api.runtime_create", sandbox_id):
            if blocking is not None:
                pid = blocking(
                    sandbox_id,
                    policy_path,
                    ref.env,
                    ref.stdout,
                    ref.stderr,
                    policy,
                    policy_mode=policy_mode.value,
                )
            else:
                pid = asyncio.run(runtime.create(
                    sandbox_id=sandbox_id,
                    policy_path=policy_path,
                    env=ref.env,
                    stdout=ref.stdout,
                    stderr=ref.stderr,
                ))
        return False, pid, None

    async def get_sandbox(self, sandbox_id: str) -> SandboxRef:
        async with self._lock:
            ref = self._get_sandbox(sandbox_id)
            runtime = self._runtime_for(ref)
            # Refresh running status
            if ref.phase == SandboxPhase.READY:
                if not await runtime.is_running(sandbox_id):
                    ref.phase = SandboxPhase.STOPPED
                    diagnostics = getattr(runtime, "get_exit_diagnostics", None)
                    if diagnostics is not None:
                        ref.error_message = diagnostics(sandbox_id)
                    self._save_state(ref)
            return ref

    async def list_sandboxes(self) -> list[SandboxRef]:
        async with self._lock:
            return list(self._sandboxes.values())

    async def start_sandbox(self, sandbox_id: str) -> SandboxRef:
        async with self._lock:
            ref = self._get_sandbox(sandbox_id)
            runtime = self._runtime_for(ref)
            if ref.phase == SandboxPhase.READY and await runtime.is_running(sandbox_id):
                return ref
            policy = self._policies.get(sandbox_id)
            if policy is None:
                policy_path = self.policy_engine.get_sandbox_policy_path(sandbox_id)
                if policy_path:
                    policy = self.policy_engine.load_policy_from_file(policy_path)
                    self._policies[sandbox_id] = policy
                else:
                    raise SandboxStateError(f"No policy found for sandbox {sandbox_id}")
            policy_path = self.policy_engine.get_sandbox_policy_path(sandbox_id)
            env = dict(ref.env)
            stdout = ref.stdout
            stderr = ref.stderr

        if policy_path is None:
            policy_path = await asyncio.to_thread(
                self.policy_engine.write_sandbox_policy, sandbox_id, policy,
            )

        # Creating the process waits on the daemon. Keep that off the manager
        # lock so status and file calls are not stuck behind it.
        try:
            create_kwargs: dict[str, object] = {
                "sandbox_id": sandbox_id,
                "policy_path": policy_path,
                "env": env,
                "stdout": stdout,
                "stderr": stderr,
            }
            if getattr(runtime, "create_blocking", None) is not None:
                create_kwargs["policy"] = policy
            pid = await runtime.create(**create_kwargs)
            ip_address = await self._resolve_sandbox_ip_address(
                sandbox_id, runtime=runtime,
            )
        except Exception as e:
            logger.error("Failed to start sandbox %s: %s", sandbox_id, e, exc_info=True)
            async with self._lock:
                current = self._get_sandbox(sandbox_id)
                current.phase = SandboxPhase.ERROR
                current.error_message = _public_start_error(
                    e, "Sandbox backend failed to start the sandbox",
                )
                current.ip_address = None
                self._save_state(current)
                self.audit.log(AuditEventType.SANDBOX_STARTED, sandbox_id)
                return current

        async with self._lock:
            current = self._get_sandbox(sandbox_id)
            current.phase = SandboxPhase.READY
            current.pid = pid
            current.ip_address = ip_address
            now = _local_now()
            current.started_at = now
            current.last_active_at = now
            current.error_message = None
            self._save_state(current)
            self.audit.log(AuditEventType.SANDBOX_STARTED, sandbox_id)
            return current

    async def stop_sandbox(self, sandbox_id: str) -> SandboxRef:
        async with self._lock:
            return await self._stop_sandbox_unlocked(sandbox_id)

    async def _stop_sandbox_unlocked(self, sandbox_id: str) -> SandboxRef:
        ref = self._get_sandbox(sandbox_id)
        if ref.runtime == RUNTIME_CONCH:
            raise SandboxStateError(
                f"Cannot stop sandbox '{sandbox_id}': Conch runtime does not "
                "support stop; use DELETE to destroy the sandbox or "
                "POST .../restart for cold recreate"
            )
        await self._runtime_for(ref).stop(sandbox_id)
        ref.phase = SandboxPhase.STOPPED
        ref.pid = None
        self._save_state(ref)
        self.audit.log(AuditEventType.SANDBOX_STOPPED, sandbox_id)
        return ref

    async def restart_sandbox(self, sandbox_id: str) -> SandboxRef:
        async with self._lock:
            ref = self._get_sandbox(sandbox_id)
            if ref.phase == SandboxPhase.DELETING:
                raise SandboxStateError(
                    f"Cannot restart sandbox '{sandbox_id}': state is {ref.phase.value}"
                )
            if ref.runtime != RUNTIME_CONCH:
                conch = False
            else:
                conch = True
                runtime = self._runtime_for(ref)
        if not conch:
            await self.stop_sandbox(sandbox_id)
            return await self.start_sandbox(sandbox_id)
        async with self._lock:
            policy = self._policies.get(sandbox_id)
            if policy is None:
                policy_path = self.policy_engine.get_sandbox_policy_path(sandbox_id)
                if policy_path:
                    policy = self.policy_engine.load_policy_from_file(policy_path)
                    self._policies[sandbox_id] = policy
                else:
                    raise SandboxStateError(f"No policy found for sandbox {sandbox_id}")
            policy_path = self.policy_engine.get_sandbox_policy_path(sandbox_id)
            if policy_path is None:
                policy_path = self.policy_engine.write_sandbox_policy(sandbox_id, policy)
            env = dict(ref.env)

        # Conch has no stop: cold recreate via delete + create with retries.
        recreate = getattr(runtime, "recreate", None)
        try:
            if recreate is not None:
                pid = await recreate(
                    sandbox_id=sandbox_id,
                    policy_path=policy_path,
                    env=env,
                )
            else:
                await runtime.cleanup(sandbox_id)
                pid = await runtime.create(
                    sandbox_id=sandbox_id,
                    policy_path=policy_path,
                    env=env,
                )
            ip_address = await self._resolve_sandbox_ip_address(
                sandbox_id, runtime=runtime,
            )
            async with self._lock:
                current = self._get_sandbox(sandbox_id)
                current.phase = SandboxPhase.READY
                current.pid = pid
                current.ip_address = ip_address
                now = _local_now()
                current.started_at = now
                current.last_active_at = now
                current.error_message = None
                self._save_state(current)
                self.audit.log(AuditEventType.SANDBOX_STARTED, sandbox_id)
                return current
        except Exception as e:
            logger.error(
                "Failed to restart Conch sandbox %s: %s",
                sandbox_id,
                e,
                exc_info=True,
            )
            async with self._lock:
                current = self._get_sandbox(sandbox_id)
                current.phase = SandboxPhase.ERROR
                current.error_message = str(e)
                current.pid = None
                current.ip_address = None
                self._save_state(current)
                return current

    async def delete_sandbox(self, sandbox_id: str) -> None:
        async with self._lock:
            ref = self._get_sandbox(sandbox_id)
            runtime = self._runtime_for(ref)
            ref.phase = SandboxPhase.DELETING
            self._save_state(ref)

        await self._teardown_deleting_sandbox(sandbox_id, runtime)

    async def exec_in_sandbox(
        self,
        sandbox_id: str,
        request: SandboxExecRequest,
    ) -> ExecResult:
        async with self._track_active_op(
            sandbox_id,
            require_ready=True,
            action_desc="exec in",
        ) as (_, runtime, runtime_name):
            async with self._execution_guard(sandbox_id, request.execution_mode):
                return await self._exec_in_sandbox_tracked(
                    sandbox_id,
                    request,
                    runtime,
                    runtime_name,
                )

    async def _exec_in_sandbox_tracked(
        self,
        sandbox_id: str,
        request: SandboxExecRequest,
        runtime: RuntimeAdapter,
        runtime_name: str,
    ) -> ExecResult:
        # One audit row per exec, emitted **after** the runtime returns so
        # the payload covers both intent (command/workdir) and outcome
        # (exit_code, stdout/stderr tail, duration, error). The earlier
        # pre-call ``EXEC_COMMAND`` was dropped: it doubled the JSONL
        # volume without adding any information not already present here.
        start = time.monotonic()
        runtime_request = RuntimeExecRequest(
            command=request.command,
            workdir=request.workdir,
            env=request.env,
            stdin_data=request.stdin_data,
            timeout=request.timeout,
        )
        try:
            result = await runtime.exec(sandbox_id, runtime_request)
            if (
                runtime_name == RUNTIME_PROCESS
                and _is_daemon_ipc_exec_failure(result)
                and self._is_sandbox_ready_for_restart(sandbox_id)
            ):
                logger.warning(
                    "Daemon IPC exec failed for sandbox %s (exit=%s), "
                    "restarting sandbox once",
                    sandbox_id,
                    result.exit_code,
                )
                await self.restart_sandbox(sandbox_id)
                result = await runtime.exec(sandbox_id, runtime_request)
        except Exception as exc:
            self.audit.log(
                AuditEventType.EXEC_COMMAND,
                sandbox_id,
                command=request.command,
                workdir=request.workdir,
                ok=False,
                error=repr(exc),
                duration_ms=int((time.monotonic() - start) * 1000),
            )
            raise
        self.audit.log(
            AuditEventType.EXEC_COMMAND,
            sandbox_id,
            command=request.command,
            workdir=request.workdir,
            ok=result.exit_code == 0,
            exit_code=result.exit_code,
            stdout=_truncate_for_audit(result.stdout),
            stderr=_truncate_for_audit(result.stderr),
            duration_ms=int((time.monotonic() - start) * 1000),
        )
        return result

    async def exec_background_in_sandbox(
        self,
        sandbox_id: str,
        request: SandboxBackgroundExecRequest,
    ) -> BackgroundExecResult:
        async with self._track_active_op(
            sandbox_id,
            require_ready=True,
            action_desc="exec in",
        ) as (_, runtime, _):
            async with self._execution_guard(sandbox_id):
                return await self._exec_background_in_sandbox_tracked(
                    sandbox_id,
                    request,
                    runtime,
                )

    async def _exec_background_in_sandbox_tracked(
        self,
        sandbox_id: str,
        request: SandboxBackgroundExecRequest,
        runtime: RuntimeAdapter,
    ) -> BackgroundExecResult:

        job_id = (
            generate_job_id()
            if request.job_id is None or request.job_id.strip() == ""
            else validate_custom_job_id(request.job_id.strip())
        )
        existing = await runtime.list_background_jobs(sandbox_id)
        if any(item.job_id == job_id for item in existing):
            raise SandboxConflictError(
                f"Background job '{job_id}' already exists in sandbox '{sandbox_id}'",
            )

        start = time.monotonic()
        try:
            result = await runtime.exec_background(
                sandbox_id,
                RuntimeBackgroundExecRequest(
                    command=request.command,
                    job_id=job_id,
                    workdir=request.workdir,
                    env=request.env,
                    stdin_data=request.stdin_data,
                ),
            )
        except Exception as exc:
            self.audit.log(
                AuditEventType.EXEC_COMMAND,
                sandbox_id,
                command=request.command,
                workdir=request.workdir,
                background=True,
                ok=False,
                error=repr(exc),
                duration_ms=int((time.monotonic() - start) * 1000),
            )
            raise
        self.audit.log(
            AuditEventType.EXEC_COMMAND,
            sandbox_id,
            command=request.command,
            workdir=request.workdir,
            background=True,
            ok=result.started,
            started=result.started,
            job_id=result.job_id,
            pid=result.pid,
            running=result.running,
            exit_code=result.exit_code,
            error=result.error_message,
            duration_ms=int((time.monotonic() - start) * 1000),
        )
        return result

    async def get_background_job_in_sandbox(
        self,
        sandbox_id: str,
        job_id: str,
    ) -> BackgroundJobStatus:
        async with self._track_active_op(
            sandbox_id,
            require_ready=False,
        ) as (_, runtime, _):
            return await runtime.get_background_job(sandbox_id, job_id)

    async def list_background_jobs_in_sandbox(
        self,
        sandbox_id: str,
        *,
        running_only: bool = False,
    ) -> list[BackgroundJobSummary]:
        async with self._track_active_op(
            sandbox_id,
            require_ready=False,
        ) as (_, runtime, _):
            return await runtime.list_background_jobs(
                sandbox_id,
                running_only=running_only,
            )

    async def kill_background_job_in_sandbox(
        self,
        sandbox_id: str,
        job_id: str,
        signal: int = 15,
    ) -> KillBackgroundJobResult:
        async with self._track_active_op(
            sandbox_id,
            require_ready=True,
            action_desc="kill background job in",
        ) as (_, runtime, _):
            return await self._kill_background_job_in_sandbox_tracked(
                sandbox_id,
                job_id,
                signal,
                runtime,
            )

    async def _kill_background_job_in_sandbox_tracked(
        self,
        sandbox_id: str,
        job_id: str,
        signal: int,
        runtime: RuntimeAdapter,
    ) -> KillBackgroundJobResult:

        start = time.monotonic()
        try:
            result = await runtime.kill_background_job(
                sandbox_id,
                job_id,
                signum=signal,
            )
        except BackgroundJobNotFoundError:
            raise
        except Exception as exc:
            self.audit.log(
                AuditEventType.KILL_BACKGROUND_JOB,
                sandbox_id,
                job_id=job_id,
                signal=signal,
                killed=False,
                reason=repr(exc),
                duration_ms=int((time.monotonic() - start) * 1000),
            )
            raise
        self.audit.log(
            AuditEventType.KILL_BACKGROUND_JOB,
            sandbox_id,
            job_id=job_id,
            signal=signal,
            killed=result.killed,
            reason=result.reason,
            exit_code=result.exit_code,
            duration_ms=int((time.monotonic() - start) * 1000),
        )
        return result

    async def upload_file_to_sandbox(
        self,
        sandbox_id: str,
        sandbox_path: str,
        content: bytes,
    ) -> None:
        async with self._track_active_op(
            sandbox_id,
            require_ready=True,
            action_desc="upload to",
        ) as (_, runtime, _):
            await self._upload_file_to_sandbox_tracked(
                sandbox_id,
                sandbox_path,
                content,
                runtime,
            )

    async def _upload_file_to_sandbox_tracked(
        self,
        sandbox_id: str,
        sandbox_path: str,
        content: bytes,
        runtime: RuntimeAdapter,
    ) -> None:

        # One audit row per upload, emitted after the call returns so the
        # payload covers both intent (path/size) and outcome (ok, error,
        # which transport landed it). The earlier pre-call event was
        # dropped (see ``exec_in_sandbox`` for the same rationale).
        start = time.monotonic()

        def _emit_result(ok: bool, **extra) -> None:
            self.audit.log(
                AuditEventType.FILE_TRANSFER,
                sandbox_id,
                direction="upload",
                sandbox_path=sandbox_path,
                size=len(content),
                ok=ok,
                duration_ms=int((time.monotonic() - start) * 1000),
                **extra,
            )

        # Fast path: tell the in-sandbox daemon to write the file in its
        # own process. The daemon already runs with the sandbox uid/gid,
        # mount layout, seccomp filter, and Landlock ruleset, so doing
        # the write in-process is exactly equivalent (security-wise) to
        # spawning ``bash -c 'cat > "$target"'`` but skips the bash
        # cold-start and an extra fork/exec roundtrip per upload.
        try:
            result = await runtime.write_file(
                sandbox_id,
                sandbox_path,
                content,
                mkdir_parents=True,
            )
        except Exception as exc:
            _emit_result(False, error=repr(exc), path="ipc")
            raise
        if result.ok:
            _emit_result(True, path="ipc")
            return

        if result.error in ("daemon_unavailable", "transport_failure", "unsupported"):
            # Fallback path runs ``exec_in_sandbox`` internally which
            # itself emits one ``EXEC_COMMAND`` row for the bash+cat
            # invocation; we still emit ``FILE_TRANSFER`` here so the
            # per-transfer summary is one greppable line regardless of
            # whether IPC or the fallback ran.
            try:
                await self._upload_via_exec_fallback(sandbox_id, sandbox_path, content)
            except Exception as exc:
                _emit_result(False, error=repr(exc), path="exec_fallback")
                raise
            _emit_result(True, path="exec_fallback")
            return

        detail = result.detail or result.error or "unknown failure"
        _emit_result(False, error=detail, path="ipc")
        raise SandboxStateError(
            f"Failed to upload file to '{sandbox_path}': {detail}"
        )

    async def _upload_via_exec_fallback(
        self,
        sandbox_id: str,
        sandbox_path: str,
        content: bytes,
    ) -> None:
        """Legacy ``bash + cat`` upload path used only when the IPC fast
        path is unavailable (e.g. an older runtime adapter, or a sandbox
        whose daemon flagged itself unhealthy mid-request)."""
        upload_script = textwrap.dedent(
            """
            set -euo pipefail
            target="$1"
            parent=$(dirname -- "$target") || {
                status=$?
                printf "dirname failed for upload target '%s' (exit %s)\\n" "$target" "$status" >&2
                exit "$status"
            }
            mkdir -p -- "$parent" || {
                status=$?
                uid=$(id -u 2>/dev/null || true)
                gid=$(id -g 2>/dev/null || true)
                parent_parent=$(dirname -- "$parent" 2>/dev/null || true)
                printf "mkdir failed: parent='%s' target='%s'\\n" "$parent" "$target" >&2
                printf "sandbox identity: uid=%s gid=%s exit=%s\\n" "$uid" "$gid" "$status" >&2
                if [ -n "$parent_parent" ]; then
                    ls -ld -- "$parent_parent" "$parent" >&2 || true
                fi
                exit "$status"
            }
            cat > "$target" || {
                status=$?
                printf "write failed: target='%s' exit=%s\\n" "$target" "$status" >&2
                exit "$status"
            }
            """
        ).strip()
        result = await self.exec_in_sandbox(
            sandbox_id,
            SandboxExecRequest(
                command=[
                    "bash",
                    "-c",
                    upload_script,
                    "jiuwenbox-upload",
                    sandbox_path,
                ],
                stdin_data=content,
            ),
        )
        if result.exit_code != 0:
            detail = (result.stderr or result.stdout).strip()
            if not detail:
                detail = f"command exited with code {result.exit_code} without stderr/stdout"
            raise SandboxStateError(
                f"Failed to upload file to '{sandbox_path}': {detail}"
            )

    async def download_file_from_sandbox(
        self,
        sandbox_id: str,
        sandbox_path: str,
    ) -> bytes:
        async with self._track_active_op(
            sandbox_id,
            require_ready=True,
            action_desc="download from",
        ) as (_, runtime, runtime_name):
            return await self._download_file_from_sandbox_tracked(
                sandbox_id,
                sandbox_path,
                runtime,
                runtime_name,
            )

    async def _download_file_from_sandbox_tracked(
        self,
        sandbox_id: str,
        sandbox_path: str,
        runtime: RuntimeAdapter,
        runtime_name: str,
    ) -> bytes:
        # Mirror of ``upload_file_to_sandbox``: a single post-result row
        # carrying intent + outcome. ``size`` is filled in on success
        # (from the actual bytes returned), 0 otherwise.
        start = time.monotonic()

        def _emit_result(ok: bool, size: int = 0, **extra) -> None:
            self.audit.log(
                AuditEventType.FILE_TRANSFER,
                sandbox_id,
                direction="download",
                sandbox_path=sandbox_path,
                size=size,
                ok=ok,
                duration_ms=int((time.monotonic() - start) * 1000),
                **extra,
            )

        # Fast path: ask the daemon to read the file directly. The daemon
        # carries the sandbox's full security envelope so it cannot read
        # any path that user code couldn't read. Binary content survives
        # the IPC unchanged - no base64 round-trip.
        try:
            result = await runtime.read_file(sandbox_id, sandbox_path)
        except Exception as exc:
            _emit_result(False, error=repr(exc), path="ipc")
            raise
        if (
            runtime_name == RUNTIME_PROCESS
            and _is_daemon_ipc_file_op_failure(result)
            and self._is_sandbox_ready_for_restart(sandbox_id)
        ):
            logger.warning(
                "Daemon IPC read failed for sandbox %s (%s), restarting sandbox once",
                sandbox_id,
                result.error,
            )
            await self.restart_sandbox(sandbox_id)
            result = await runtime.read_file(sandbox_id, sandbox_path)
        if result.ok:
            content = result.content or b""
            _emit_result(True, size=len(content), path="ipc")
            return content

        if result.error == "not_found":
            _emit_result(False, error="not_found", path="ipc")
            raise FileNotFoundError(sandbox_path)
        if result.error in ("is_directory", "is_a_directory"):
            _emit_result(False, error=result.error, path="ipc")
            raise SandboxStateError(f"Sandbox path '{sandbox_path}' is a directory")
        if result.error == "is_symlink":
            _emit_result(False, error="is_symlink", path="ipc")
            raise SandboxStateError(
                f"Refusing to follow symlink at '{sandbox_path}'"
            )
        if result.error in ("daemon_unavailable", "transport_failure", "unsupported"):
            # Fallback path emits its own ``EXEC_COMMAND`` row for the
            # bash+base64 invocation; we still emit ``FILE_TRANSFER`` so
            # the per-transfer summary is one greppable line regardless
            # of which transport landed it.
            try:
                content = await self._download_via_exec_fallback(sandbox_id, sandbox_path)
            except Exception as exc:
                _emit_result(False, error=repr(exc), path="exec_fallback")
                raise
            _emit_result(True, size=len(content), path="exec_fallback")
            return content

        detail = result.detail or result.error or "unknown failure"
        _emit_result(False, error=detail, path="ipc")
        raise SandboxStateError(
            f"Failed to download file from '{sandbox_path}': {detail}"
        )

    async def _download_via_exec_fallback(
        self,
        sandbox_id: str,
        sandbox_path: str,
    ) -> bytes:
        """Legacy bash+base64 download path used only when the IPC fast
        path is unavailable."""
        result = await self.exec_in_sandbox(
            sandbox_id,
            SandboxExecRequest(
                command=[
                    "bash",
                    "-c",
                    (
                        "set -euo pipefail; "
                        'target="$1"; '
                        'if [ ! -e "$target" ]; then exit 44; fi; '
                        'if [ -d "$target" ]; then exit 45; fi; '
                        'base64 -w 0 -- "$target"'
                    ),
                    "jiuwenbox-download",
                    sandbox_path,
                ],
            ),
        )
        if result.exit_code == 44:
            raise FileNotFoundError(sandbox_path)
        if result.exit_code == 45:
            raise SandboxStateError(f"Sandbox path '{sandbox_path}' is a directory")
        if result.exit_code != 0:
            raise SandboxStateError(
                f"Failed to download file from '{sandbox_path}': {result.stderr or result.stdout}"
            )

        try:
            return base64.b64decode(result.stdout.encode(), validate=True)
        except binascii.Error as exc:
            raise SandboxStateError(
                f"Failed to decode downloaded file from '{sandbox_path}'"
            ) from exc

    async def list_files_in_sandbox(
        self,
        sandbox_id: str,
        request: SandboxListRequest,
    ) -> list[dict[str, object]]:
        async with self._track_active_op(
            sandbox_id,
            require_ready=True,
            action_desc="list files in",
        ) as (_, runtime, _):
            return await self._list_files_in_sandbox_tracked(
                sandbox_id,
                request,
                runtime,
            )

    async def _list_files_in_sandbox_tracked(
        self,
        sandbox_id: str,
        request: SandboxListRequest,
        runtime: RuntimeAdapter,
    ) -> list[dict[str, object]]:

        # Fast path: ask the daemon to walk the directory in-process.
        # Saves the python3 cold start and the fork+exec that the legacy
        # helper paid on every call.
        result = await runtime.list_dir(
            sandbox_id,
            request.sandbox_path,
            recursive=request.recursive,
            max_depth=request.max_depth,
            include_files=request.include_files,
            include_dirs=request.include_dirs,
        )
        if result.ok:
            return list(result.items or [])

        if result.error == "not_found":
            raise FileNotFoundError(request.sandbox_path)
        if result.error in ("not_a_directory", "is_not_a_directory"):
            raise SandboxStateError(
                f"Sandbox path '{request.sandbox_path}' is not a directory"
            )
        if result.error in ("daemon_unavailable", "transport_failure", "unsupported"):
            return await self._list_via_exec_fallback(sandbox_id, request)

        detail = result.detail or result.error or "unknown failure"
        raise SandboxStateError(
            f"Failed to list files in '{request.sandbox_path}': {detail}"
        )

    async def _list_via_exec_fallback(
        self,
        sandbox_id: str,
        request: SandboxListRequest,
    ) -> list[dict[str, object]]:
        """Legacy ``python3`` helper kept for runtimes without a daemon
        IPC channel."""
        script = textwrap.dedent(
            """
            import datetime
            import json
            import os
            from pathlib import Path
            import sys

            root = Path(sys.argv[1])
            recursive = sys.argv[2] == "1"
            max_depth = None if sys.argv[3] == "" else int(sys.argv[3])
            include_files = sys.argv[4] == "1"
            include_dirs = sys.argv[5] == "1"

            if not root.exists():
                sys.exit(44)
            if not root.is_dir():
                sys.exit(45)

            if recursive:
                entries = root.rglob("*")
            else:
                entries = root.iterdir()

            items = []
            for entry in entries:
                try:
                    stat = entry.stat()
                except OSError:
                    continue

                rel_parts = entry.relative_to(root).parts
                if max_depth is not None and len(rel_parts) > max_depth:
                    continue

                is_dir = entry.is_dir()
                if is_dir and not include_dirs:
                    continue
                if not is_dir and not include_files:
                    continue

                items.append({
                    "name": entry.name,
                    "path": str(entry),
                    "size": 0 if is_dir else stat.st_size,
                    "is_directory": is_dir,
                    "modified_time": datetime.datetime.fromtimestamp(stat.st_mtime).isoformat(),
                    "type": None if is_dir else os.path.splitext(entry.name)[1] or None,
                })

            items.sort(key=lambda item: item["path"])
            print(json.dumps(items, ensure_ascii=False))
            """
        ).strip()

        result = await self.exec_in_sandbox(
            sandbox_id,
            SandboxExecRequest(
                command=[
                    "python3",
                    "-S",
                    "-c",
                    script,
                    request.sandbox_path,
                    "1" if request.recursive else "0",
                    "" if request.max_depth is None else str(request.max_depth),
                    "1" if request.include_files else "0",
                    "1" if request.include_dirs else "0",
                ],
            ),
        )
        if result.exit_code == 44:
            raise FileNotFoundError(request.sandbox_path)
        if result.exit_code == 45:
            raise SandboxStateError(
                f"Sandbox path '{request.sandbox_path}' is not a directory"
            )
        if result.exit_code != 0:
            raise SandboxStateError(
                f"Failed to list files in '{request.sandbox_path}': {result.stderr or result.stdout}"
            )
        return json.loads(result.stdout or "[]")

    async def search_files_in_sandbox(
        self,
        sandbox_id: str,
        sandbox_path: str,
        pattern: str,
        exclude_patterns: list[str] | None = None,
    ) -> list[dict[str, object]]:
        async with self._track_active_op(
            sandbox_id,
            require_ready=True,
            action_desc="search files in",
        ) as (_, runtime, _):
            return await self._search_files_in_sandbox_tracked(
                sandbox_id,
                sandbox_path,
                pattern,
                exclude_patterns,
                runtime,
            )

    async def _search_files_in_sandbox_tracked(
        self,
        sandbox_id: str,
        sandbox_path: str,
        pattern: str,
        exclude_patterns: list[str] | None,
        runtime: RuntimeAdapter,
    ) -> list[dict[str, object]]:

        result = await runtime.search_files(
            sandbox_id,
            sandbox_path,
            [pattern],
            exclude_patterns=exclude_patterns,
        )
        if result.ok:
            return list(result.items or [])
        if result.error != "unsupported":
            if result.error == "not_found":
                raise FileNotFoundError(sandbox_path)
            raise SandboxStateError(
                f"Failed to search files in '{sandbox_path}': "
                f"{result.detail or result.error}"
            )

        script = textwrap.dedent(
            """
            import datetime
            import fnmatch
            import json
            import os
            from pathlib import Path
            import sys

            root = Path(sys.argv[1])
            pattern = sys.argv[2]
            exclude_patterns = json.loads(sys.argv[3])

            if not root.exists():
                sys.exit(44)
            if not root.is_dir():
                sys.exit(45)

            items = []
            for entry in root.rglob("*"):
                if not entry.is_file():
                    continue
                rel = str(entry.relative_to(root))
                if not (fnmatch.fnmatch(entry.name, pattern) or fnmatch.fnmatch(rel, pattern)):
                    continue
                if any(fnmatch.fnmatch(entry.name, item) or fnmatch.fnmatch(rel, item) for item in exclude_patterns):
                    continue

                try:
                    stat = entry.stat()
                except OSError:
                    continue

                items.append({
                    "name": entry.name,
                    "path": str(entry),
                    "size": stat.st_size,
                    "is_directory": False,
                    "modified_time": datetime.datetime.fromtimestamp(stat.st_mtime).isoformat(),
                    "type": os.path.splitext(entry.name)[1] or None,
                })

            items.sort(key=lambda item: item["path"])
            print(json.dumps(items, ensure_ascii=False))
            """
        ).strip()

        result = await self.exec_in_sandbox(
            sandbox_id,
            SandboxExecRequest(
                # ``-S`` skips ``import site`` for the in-sandbox python3 cold
                # start; the helper script only needs the standard library.
                command=[
                    "python3",
                    "-S",
                    "-c",
                    script,
                    sandbox_path,
                    pattern,
                    json.dumps(exclude_patterns or []),
                ],
            ),
        )
        if result.exit_code == 44:
            raise FileNotFoundError(sandbox_path)
        if result.exit_code == 45:
            raise SandboxStateError(f"Sandbox path '{sandbox_path}' is not a directory")
        if result.exit_code != 0:
            raise SandboxStateError(
                f"Failed to search files in '{sandbox_path}': {result.stderr or result.stdout}"
            )
        return json.loads(result.stdout or "[]")

    async def get_logs(self, sandbox_id: str) -> str:
        async with self._lock:
            self._get_sandbox(sandbox_id)
            return self.audit.read_logs_raw(sandbox_id)

    async def get_policy(self, sandbox_id: str) -> SecurityPolicy | None:
        async with self._lock:
            policy = self._policies.get(sandbox_id)
            if policy is not None:
                return policy

            if self._sandboxes.get(sandbox_id) is None:
                return None

            policy_path = self.policy_engine.get_sandbox_policy_path(sandbox_id)
            if policy_path is None:
                return None

            policy = self.policy_engine.load_policy_from_file(policy_path)
            self._policies[sandbox_id] = policy
            return policy

    _POLICY_UPDATE_TOP_KEYS = frozenset({"network", "conch"})
    _CONCH_UPDATE_KEYS = frozenset({"network"})
    _NETWORK_UPDATE_KEYS = frozenset({"egress", "ingress"})

    @classmethod
    def validate_network_policy_update(
        cls,
        policy_data: Mapping[str, object] | None,
    ) -> tuple[dict[str, object] | None, dict[str, object] | None]:
        """Validate a process-runtime network update payload.

        Kept for compatibility with callers that only touch ``policy.network``.
        """
        process = cls.validate_policy_update_payload(
            policy_data,
            allow_network=True,
            allow_conch=False,
            require_any=True,
        )
        return process["network"]

    def _merge_network_rules_update(
        self,
        current: SecurityPolicy,
        egress: dict[str, object] | None,
        ingress: dict[str, object] | None,
        policy_mode: PolicyMode,
    ) -> SecurityPolicy:
        """Apply egress/ingress update onto a sandbox's current effective policy."""
        if not self._policy_updates_enabled and policy_mode == PolicyMode.OVERRIDE:
            # Personal ProcessRuntime retains develop's full directional
            # replacement. AgentOS updates instead preserve absent leaves.
            network = current.network.model_copy(deep=True)
            if egress is not None:
                network.egress = NetworkRulePolicy.model_validate(egress)
            if ingress is not None:
                network.ingress = NetworkRulePolicy.model_validate(ingress)
            return current.model_copy(deep=True, update={"network": network})
        network_fragment: dict[str, object] = {}
        if egress is not None:
            network_fragment["egress"] = egress
        if ingress is not None:
            network_fragment["ingress"] = ingress
        fragment: dict[str, object] = {"network": network_fragment}
        return self.policy_engine.merge_policy(
            current, fragment, mode=policy_mode.value,
        )

    async def _load_sandbox_policy_unlocked(self, sandbox_id: str) -> SecurityPolicy:
        policy = self._policies.get(sandbox_id)
        if policy is not None:
            return policy
        policy_path = self.policy_engine.get_sandbox_policy_path(sandbox_id)
        if policy_path is None:
            raise SandboxStateError(f"No policy found for sandbox {sandbox_id}")
        policy = self.policy_engine.load_policy_from_file(policy_path)
        self._policies[sandbox_id] = policy
        return policy

    async def _apply_network_policy_update_unlocked(
        self,
        sandbox_id: str,
        egress: dict[str, object] | None,
        ingress: dict[str, object] | None,
        policy_mode: PolicyMode,
        *,
        reject_host: bool,
    ) -> SecurityPolicy | None:
        """Merge, persist, and optionally hot-apply process network rules."""
        ref = self._get_sandbox(sandbox_id)
        if ref.runtime != RUNTIME_PROCESS:
            if reject_host:
                raise PolicyValidationError(
                    f"Sandbox '{sandbox_id}' uses runtime '{ref.runtime}'; "
                    "update policy.conch.network instead of policy.network"
                )
            return None

        current = await self._load_sandbox_policy_unlocked(sandbox_id)
        if current.network.mode != NetworkMode.ISOLATED:
            if reject_host:
                raise PolicyValidationError(
                    f"Cannot update network rules for sandbox '{sandbox_id}': "
                    f"network.mode is '{current.network.mode.value}' "
                    "(only isolated sandboxes support dynamic network updates)"
                )
            return None

        updated = self._merge_network_rules_update(
            current, egress, ingress, policy_mode,
        )
        self.policy_engine.validate_policy(updated)
        self._persist_updated_policy(sandbox_id, updated)

        runtime = self._runtime_for(ref)
        hot_apply = (
            ref.phase == SandboxPhase.READY
            and await runtime.is_running(sandbox_id)
        )
        if hot_apply:
            update_fn = getattr(runtime, "update_network_policy", None)
            if update_fn is None:
                raise SandboxStateError(
                    f"Runtime cannot hot-update network policy for sandbox '{sandbox_id}'"
                )
            await update_fn(sandbox_id, updated.network)

        return updated

    async def update_policy(
        self,
        sandbox_id: str,
        policy_data: Mapping[str, object] | None,
        policy_mode: PolicyMode = PolicyMode.OVERRIDE,
    ) -> SecurityPolicy:
        """Update network ingress/egress for a single sandbox."""
        if self._get_sandbox(sandbox_id).runtime != RUNTIME_CONCH:
            return await self._update_process_policy(sandbox_id, policy_data=policy_data, policy_mode=policy_mode)
        async with self._lock:
            ref = self._get_sandbox(sandbox_id)
            if ref.runtime == RUNTIME_CONCH:
                fragments = self.validate_policy_update_payload(
                    policy_data,
                    allow_network=False,
                    allow_conch=True,
                    require_any=True,
                )
                conch = fragments["conch"]
                if conch is None:
                    raise PolicyValidationError(
                        "policy.conch.network is required for Conch network update"
                    )
                egress, ingress = conch
                updated = await self._apply_conch_network_policy_update_unlocked(
                    sandbox_id,
                    egress,
                    ingress,
                    policy_mode,
                    reject_mismatch=True,
                )
            else:
                fragments = self.validate_policy_update_payload(
                    policy_data,
                    allow_network=True,
                    allow_conch=False,
                    require_any=True,
                )
                network = fragments["network"]
                if network is None:
                    raise PolicyValidationError(
                        "policy.network is required for process network update"
                    )
                egress, ingress = network
                updated = await self._apply_network_policy_update_unlocked(
                    sandbox_id,
                    egress,
                    ingress,
                    policy_mode,
                    reject_host=True,
                )
            if updated is None:
                raise SandboxStateError(
                    f"Failed to update network policy for sandbox '{sandbox_id}'"
                )
            return updated

    async def update_all_policies(
        self,
        policy_data: Mapping[str, object] | None,
        policy_mode: PolicyMode = PolicyMode.OVERRIDE,
        update_default_policy: bool = False,
        update_existing_sandboxes: bool = True,
    ) -> dict[str, object]:
        """Apply a policy fragment to the default template and/or live sandboxes.

        When ``update_default_policy`` is true the (full sandbox) fragment is
        deep-merged into ``self.policy`` and the result is written to
        ``update_policy.yaml`` (single merged document, overwritten each time).
        The next process start ignores that file and loads
        ``JIUWENBOX_POLICY_PATH`` (or the bundled YAML) again.
        The warm pool then adopts that policy: parked sandboxes that no longer
        match are discarded and later refills use the new template.
        ``timeout`` changes also restart the idle reaper.
        ``inference_privacy_proxies`` is ignored.

        When ``update_existing_sandboxes`` is true only ``network`` /
        ``conch.network`` egress/ingress are hot-applied to registered sandboxes.
        """
        # Fast path: no default-policy persistence and no conch sandbox to
        # fan out to, so only live network policies need a hot update.
        fast_path = (
            not self._policy_updates_enabled
            and not update_default_policy
            and update_existing_sandboxes
        )
        if fast_path and all(
            ref.runtime != RUNTIME_CONCH for ref in self._sandboxes.values()
        ):
            result = await self._update_all_network_policies(policy_data=policy_data, policy_mode=policy_mode)
            return {**result, "default_updated": False, "default_policy": None}
        if update_default_policy and not self._policy_updates_enabled:
            raise PolicyValidationError("default policy persistence requires AgentOS profile")
        fragment = self._strip_batch_policy_fragment(policy_data)
        process_fragment = None
        conch_fragment = None
        if update_existing_sandboxes:
            hot_fragments = self._extract_hot_update_network_fragments(fragment)
            process_fragment = hot_fragments["network"]
            conch_fragment = hot_fragments["conch"]

        default_policy: dict[str, object] | None = None
        sandbox_ids: list[str] = []
        async with self._lock:
            if update_default_policy:
                # Merge against the latest committed default under the lock;
                # concurrent API and watch updates must not lose each other.
                candidate = self.policy_engine.merge_policy(
                    self.policy, fragment, mode=policy_mode.value,
                )
                self.policy_engine.validate_policy(candidate)
                self.policy_engine.validate_conch_policy(candidate)
                previous_timeout = self.policy.timeout
                self.update_store.save(candidate)
                self._replace_default_policy(candidate)
                default_policy = self.policy.model_dump(mode="json")
                logger.info(
                    "default sandbox policy updated (mode=%s); "
                    "persisted to %s",
                    policy_mode.value,
                    self.update_store.path,
                )
                if self.policy.timeout != previous_timeout:
                    # update_timeout_policy grabs no outer lock itself; we already
                    # hold ``self._lock``. Re-apply timeout via stop/start reaper
                    # without re-entering the lock-dependent paths that mutate
                    # ``self.policy`` twice: set timeout is already on self.policy.
                    await self.stop_idle_reaper()
                    self.start_idle_reaper()
            if update_existing_sandboxes:
                sandbox_ids = list(self._sandboxes.keys())

        if update_default_policy:
            await self._refresh_warm_pool(self.policy)

        updated_ids: list[str] = []
        skipped: list[dict[str, str]] = []
        failed: list[dict[str, str]] = []

        if not update_existing_sandboxes:
            return {
                "updated": updated_ids,
                "skipped": skipped,
                "failed": failed,
                "default_updated": update_default_policy,
                "default_policy": default_policy,
            }

        for sandbox_id in sandbox_ids:
            try:
                async with self._lock:
                    ref = self._get_sandbox(sandbox_id)
                    if ref.runtime == RUNTIME_CONCH:
                        if conch_fragment is None:
                            skipped.append({
                                "sandbox_id": sandbox_id,
                                "reason": "no conch.network fragment in request",
                            })
                            continue
                        egress, ingress = conch_fragment
                        result = await self._apply_conch_network_policy_update_unlocked(
                            sandbox_id,
                            egress,
                            ingress,
                            policy_mode,
                            reject_mismatch=False,
                        )
                        skip_reason = "runtime mismatch"
                    else:
                        if process_fragment is None:
                            skipped.append({
                                "sandbox_id": sandbox_id,
                                "reason": "no network fragment in request",
                            })
                            continue
                        egress, ingress = process_fragment
                        result = await self._apply_network_policy_update_unlocked(
                            sandbox_id,
                            egress,
                            ingress,
                            policy_mode,
                            reject_host=False,
                        )
                        skip_reason = "network.mode is host"
                if result is None:
                    skipped.append({
                        "sandbox_id": sandbox_id,
                        "reason": skip_reason,
                    })
                else:
                    updated_ids.append(sandbox_id)
            except SandboxNotFoundError:
                skipped.append({
                    "sandbox_id": sandbox_id,
                    "reason": "sandbox no longer exists",
                })
            except Exception as exc:
                logger.exception(
                    "Failed to update network policy for sandbox %s",
                    sandbox_id,
                )
                failed.append({
                    "sandbox_id": sandbox_id,
                    "error": str(exc) or exc.__class__.__name__,
                })

        return {
            "updated": updated_ids,
            "skipped": skipped,
            "failed": failed,
            "default_updated": update_default_policy,
            "default_policy": default_policy,
        }

    async def _refresh_warm_pool(self, policy: SecurityPolicy) -> None:
        """Apply a new default policy to the process warm pool, if one is running."""
        replace = getattr(self.runtime, "replace_warm_pool_template", None)
        if replace is None:
            return
        try:
            await asyncio.to_thread(replace, policy)
        except Exception:
            logger.exception(
                "Failed to refresh warm pool after default policy update",
            )

    @staticmethod
    def _strip_batch_policy_fragment(
        policy_data: Mapping[str, object] | None,
    ) -> dict[str, object]:
        if policy_data is None:
            raise PolicyValidationError("'policy' is required")
        if not isinstance(policy_data, Mapping):
            raise PolicyValidationError("'policy' must be an object")
        fragment = dict(policy_data)
        fragment.pop("inference_privacy_proxies", None)
        return fragment


    def _extract_hot_update_network_fragments(
        self,
        policy_data: Mapping[str, object],
    ) -> dict[str, tuple[dict[str, object] | None, dict[str, object] | None] | None]:
        """Pull egress/ingress for live sandboxes; ignore other policy fields."""
        result: dict[
            str, tuple[dict[str, object] | None, dict[str, object] | None] | None
        ] = {"network": None, "conch": None}

        network = policy_data.get("network")
        if isinstance(network, Mapping) and (
            "egress" in network or "ingress" in network
        ):
            result["network"] = self._parse_network_directions(
                {
                    key: network[key]
                    for key in ("egress", "ingress")
                    if key in network
                },
                label="network",
                model_cls=NetworkRulePolicy,
            )

        conch = policy_data.get("conch")
        if isinstance(conch, Mapping) and "network" in conch:
            conch_network = conch["network"]
            if not isinstance(conch_network, Mapping):
                raise PolicyValidationError("'policy.conch.network' must be an object")
            if "egress" in conch_network or "ingress" in conch_network:
                result["conch"] = self._parse_network_directions(
                    {
                        key: conch_network[key]
                        for key in ("egress", "ingress")
                        if key in conch_network
                    },
                    label="conch.network",
                    model_cls=ConchDirectionPolicy,
                )
        return result


    def _runtime_for(self, ref: SandboxRef) -> RuntimeAdapter:
        if ref.runtime == RUNTIME_CONCH:
            if self._conch_runtime is None:
                from jiuwenbox.server.runtime.conch import ConchRuntime
                self._conch_runtime = ConchRuntime()
            return self._conch_runtime
        if ref.runtime == RUNTIME_LITE:
            if getattr(self, "_lite", None) is None:
                from jiuwenbox.server.runtime.lite import LiteRuntime
                self._lite = LiteRuntime()
            return self._lite
        return self.runtime


    @classmethod
    def _parse_direction_fragment(
        cls,
        raw: object,
        *,
        label: str,
        model_cls: type,
    ) -> dict[str, object] | None:
        if raw is None:
            return None
        if not isinstance(raw, Mapping):
            raise PolicyValidationError(f"'{label}' must be an object")
        try:
            model_cls.model_validate(raw)
        except Exception as exc:
            raise PolicyValidationError(f"Invalid {label}: {exc}") from exc
        fields = set(model_cls.model_fields)
        return {key: raw[key] for key in raw if key in fields}


    @classmethod
    def _parse_network_directions(
        cls,
        network: object,
        *,
        label: str,
        model_cls: type,
    ) -> tuple[dict[str, object] | None, dict[str, object] | None]:
        if not isinstance(network, Mapping):
            raise PolicyValidationError(f"'{label}' must be an object")
        unexpected_net = sorted(set(network.keys()) - cls._NETWORK_UPDATE_KEYS)
        if unexpected_net:
            raise PolicyValidationError(
                f"Only {label}.egress/ingress can be updated dynamically; "
                f"unsupported fields: {unexpected_net}"
            )
        if "egress" not in network and "ingress" not in network:
            raise PolicyValidationError(
                f"At least one of {label}.egress or {label}.ingress is required"
            )
        egress = cls._parse_direction_fragment(
            network.get("egress"), label=f"{label}.egress", model_cls=model_cls,
        )
        ingress = cls._parse_direction_fragment(
            network.get("ingress"), label=f"{label}.ingress", model_cls=model_cls,
        )
        return egress, ingress


    @classmethod
    def validate_policy_update_payload(
        cls,
        policy_data: Mapping[str, object] | None,
        *,
        allow_network: bool,
        allow_conch: bool,
        require_any: bool,
    ) -> dict[str, tuple[dict[str, object] | None, dict[str, object] | None] | None]:
        """Validate dynamic network update payload for process and/or Conch."""
        if policy_data is None:
            raise PolicyValidationError("'policy' is required")
        if not isinstance(policy_data, Mapping):
            raise PolicyValidationError("'policy' must be an object")

        allowed: set[str] = set()
        if allow_network:
            allowed.add("network")
        if allow_conch:
            allowed.add("conch")
        unexpected = sorted(set(policy_data.keys()) - allowed)
        if unexpected:
            supported = " / ".join(f"'policy.{key}'" for key in sorted(allowed)) or "none"
            raise PolicyValidationError(
                f"Only {supported} updates are supported in this API; "
                f"unsupported fields: {unexpected}"
            )

        result: dict[
            str, tuple[dict[str, object] | None, dict[str, object] | None] | None
        ] = {"network": None, "conch": None}

        if allow_network and "network" in policy_data:
            result["network"] = cls._parse_network_directions(
                policy_data["network"],
                label="network",
                model_cls=NetworkRulePolicy,
            )

        if allow_conch and "conch" in policy_data:
            conch = policy_data["conch"]
            if not isinstance(conch, Mapping):
                raise PolicyValidationError("'policy.conch' must be an object")
            unexpected_conch = sorted(set(conch.keys()) - cls._CONCH_UPDATE_KEYS)
            if unexpected_conch:
                raise PolicyValidationError(
                    "Only 'policy.conch.network' can be updated dynamically; "
                    f"unsupported fields: {unexpected_conch}"
                )
            if "network" not in conch:
                raise PolicyValidationError("'policy.conch.network' is required")
            result["conch"] = cls._parse_network_directions(
                conch["network"],
                label="conch.network",
                model_cls=ConchDirectionPolicy,
            )

        if require_any and result["network"] is None and result["conch"] is None:
            raise PolicyValidationError(
                "At least one of policy.network or policy.conch.network is required"
            )
        return result


    def _merge_conch_network_rules_update(
        self,
        current: SecurityPolicy,
        egress: dict[str, object] | None,
        ingress: dict[str, object] | None,
        policy_mode: PolicyMode,
    ) -> SecurityPolicy:
        """Apply Conch egress/ingress update onto current effective policy."""
        network_fragment: dict[str, object] = {}
        if egress is not None:
            network_fragment["egress"] = egress
        if ingress is not None:
            network_fragment["ingress"] = ingress
        fragment: dict[str, object] = {
            "conch": {"network": network_fragment},
        }
        return self.policy_engine.merge_policy(
            current, fragment, mode=policy_mode.value,
        )


    def _persist_updated_policy(
        self,
        sandbox_id: str,
        updated: SecurityPolicy,
    ) -> None:
        self.policy_engine.write_sandbox_policy(sandbox_id, updated)
        self._policies[sandbox_id] = updated
        self.audit.log(
            AuditEventType.POLICY_APPLIED,
            sandbox_id,
            policy_name=updated.name,
        )


    async def _apply_conch_network_policy_update_unlocked(
        self,
        sandbox_id: str,
        egress: dict[str, object] | None,
        ingress: dict[str, object] | None,
        policy_mode: PolicyMode,
        *,
        reject_mismatch: bool,
    ) -> SecurityPolicy | None:
        """Merge and optionally hot-apply Conch network rules for one sandbox."""
        ref = self._get_sandbox(sandbox_id)
        if ref.runtime != RUNTIME_CONCH:
            if reject_mismatch:
                raise PolicyValidationError(
                    f"Sandbox '{sandbox_id}' uses runtime '{ref.runtime}'; "
                    "update policy.network instead of policy.conch.network"
                )
            return None

        current = await self._load_sandbox_policy_unlocked(sandbox_id)
        updated = self._merge_conch_network_rules_update(
            current, egress, ingress, policy_mode,
        )
        # Re-validate Conch network constraints (destination limits, IPv4).
        ConchNetworkPolicy.model_validate(updated.conch.network.model_dump())
        self.policy_engine.validate_policy(updated)

        runtime = self._runtime_for(ref)
        hot_apply = (
            ref.phase == SandboxPhase.READY
            and await runtime.is_running(sandbox_id)
        )
        if hot_apply:
            update_fn = getattr(runtime, "update_network_policy", None)
            if update_fn is None:
                raise SandboxStateError(
                    f"Runtime cannot hot-update Conch network policy for "
                    f"sandbox '{sandbox_id}'"
                )
            await update_fn(sandbox_id, updated.conch.network)
            try:
                self._persist_updated_policy(sandbox_id, updated)
            except Exception:
                try:
                    await update_fn(sandbox_id, current.conch.network)
                except Exception:
                    logger.exception(
                        "Failed to rollback Conch network policy for sandbox %s "
                        "after persist failure",
                        sandbox_id,
                    )
                raise
            return updated

        # STOPPED/ERROR (or not running): persist only; next start applies rules.
        self._persist_updated_policy(sandbox_id, updated)
        return updated


    async def _update_all_network_policies(
        self,
        policy_data: Mapping[str, object] | None,
        policy_mode: PolicyMode = PolicyMode.OVERRIDE,
    ) -> dict[str, object]:
        """Apply the same network update to every registered sandbox.

        Request-body validation failures raise before any sandbox is touched.
        Per-sandbox host-mode sandboxes are skipped; other failures are
        collected without aborting the batch.
        """
        egress, ingress = self.validate_network_policy_update(policy_data)

        async with self._lock:
            sandbox_ids = list(self._sandboxes.keys())

        updated_ids: list[str] = []
        skipped: list[dict[str, str]] = []
        failed: list[dict[str, str]] = []

        for sandbox_id in sandbox_ids:
            try:
                async with self._lock:
                    result = await self._apply_network_policy_update_unlocked(
                        sandbox_id,
                        egress,
                        ingress,
                        policy_mode,
                        reject_host=False,
                    )
                if result is None:
                    skipped.append({
                        "sandbox_id": sandbox_id,
                        "reason": "network.mode is host",
                    })
                else:
                    updated_ids.append(sandbox_id)
            except SandboxNotFoundError:
                # Deleted between snapshot and update — treat as skip.
                skipped.append({
                    "sandbox_id": sandbox_id,
                    "reason": "sandbox no longer exists",
                })
            except Exception as exc:
                logger.exception(
                    "Failed to update network policy for sandbox %s",
                    sandbox_id,
                )
                failed.append({
                    "sandbox_id": sandbox_id,
                    "error": str(exc) or exc.__class__.__name__,
                })

        return {
            "updated": updated_ids,
            "skipped": skipped,
            "failed": failed,
        }

    async def _update_process_policy(
        self,
        sandbox_id: str,
        policy_data: Mapping[str, object] | None,
        policy_mode: PolicyMode = PolicyMode.OVERRIDE,
    ) -> SecurityPolicy:
        """Update network ingress/egress for a single sandbox."""
        egress, ingress = self.validate_network_policy_update(policy_data)
        async with self._lock:
            updated = await self._apply_network_policy_update_unlocked(
                sandbox_id,
                egress,
                ingress,
                policy_mode,
                reject_host=True,
            )
            if updated is None:
                raise SandboxStateError(
                    f"Failed to update network policy for sandbox '{sandbox_id}'"
                )
            return updated
