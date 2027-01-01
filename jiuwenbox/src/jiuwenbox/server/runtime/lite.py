# Copyright (c) Huawei Technologies Co., Ltd. 2025-2026. All rights reserved.
"""Lite runtime adapter backed by a one-shot sandboxed command engine.

Design reference: LiteRuntime implementation design v4, section 11.

The adapter is the only jiuwenbox code that talks to the engine, and it does
so exclusively through the ``LiteSandboxEngine`` contract. All per-sandbox
runtime state (policy, active cancellation events) lives here; the
SandboxManager never sees it. Four methods (exec + three file helpers plus
search) are the only paths that call ``engine.run()``.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import json
import logging
import os
import posixpath
import shutil
import stat
import sys
import tempfile
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from pathlib import Path

import yaml

from jiuwenbox.enclio._policy import (
    CompiledPlan,
    compile_plan_from_snapshot,
    snapshot_deployment,
    snapshot_policy,
    validate_persistent_policy,
)
from jiuwenbox.enclio import (
    CommandRequest,
    Deployment,
    EgressRules,
    FileOpRequest,
    InstanceCoordinator,
    LiteSandboxEngine,
    Mount,
    Network,
    RunResult,
    SandboxPolicy,
)
from jiuwenbox.models.policy import SecurityPolicy
from jiuwenbox.models.sandbox import (
    BackgroundExecResult,
    BackgroundJobStatus,
    BackgroundJobSummary,
    ExecResult,
    KillBackgroundJobResult,
)
from jiuwenbox.server.runtime.base import (
    RuntimeAdapter,
    RuntimeBackgroundExecRequest,
    RuntimeExecRequest,
    RuntimeFileOpResult,
)
from jiuwenbox.server.runtime.errors import (
    PolicyValidationError,
    SandboxNotFoundError,
    SandboxStateError,
)
from jiuwenbox.server.workspace import JIUWENBOX_HOME
from jiuwenbox.supervisor.network import ResolutionSession, build_network_rules

# How long cleanup waits for an in-flight run to drain before it gives up and
# records the workspace as pending. Manager calls cleanup outside its lock, so
# this wait does not block other sandboxes.
CLEANUP_WAIT_SECONDS = 5.0
CLEANUP_POLL_SECONDS = 0.02

# Total wall-clock budget for DNS resolution during one create(). Once
# exceeded, the rules snapshot is rejected as potentially partial and
# create() raises — a truncated snapshot must not reach the proxy.
# Exposed as a module constant so tests can shorten it.
DNS_RESOLUTION_BUDGET = 30.0

# Maximum concurrent DNS resolution threads. The resolver executor is
# process-global and lifecycle-independent from any temporary event loop
# (create() may run inside asyncio.run() on a worker thread). A bounded
# pool prevents timed-out creates from accumulating unbounded background
# getaddrinfo work: each timed-out request holds its slot until the
# underlying getaddrinfo call actually returns.
_DNS_EXECUTOR_MAX_WORKERS = 8
_dns_executor: ThreadPoolExecutor | None = None
_dns_executor_lock = threading.Lock()


def _resolver_executor() -> ThreadPoolExecutor:
    """Return the process-global DNS resolver executor.

    The executor is created lazily and lives for the process lifetime, so
    a temporary event loop created by ``asyncio.run()`` inside
    ``SandboxManager._prepare_and_start`` does NOT wait for in-flight
    resolution threads when it shuts down. Without this, ``asyncio.run``
    would call ``loop.run_until_complete(loop.shutdown_default_executor())``
    on exit and block until the default executor drains — potentially
    hanging the worker thread on a slow ``getaddrinfo``.
    """
    global _dns_executor
    if _dns_executor is not None:
        return _dns_executor
    with _dns_executor_lock:
        if _dns_executor is None:
            _dns_executor = ThreadPoolExecutor(
                max_workers=_DNS_EXECUTOR_MAX_WORKERS,
                thread_name_prefix="lite-dns",
            )
    return _dns_executor

logger = logging.getLogger(__name__)

# Sandbox-side helper exit codes, aligned with the Manager fast-path fallbacks.
_EXIT_NOT_FOUND = 44
_EXIT_IS_DIRECTORY = 45
_EXIT_TOO_LARGE = 46
_EXIT_PERMISSION_DENIED = 13
# Read helper rejects files above this size before base64 so the engine's
# output cap cannot turn a normal read into resource_limit.
MAX_READ_BYTES = 64 * 1024 * 1024


# The engine's PolicyEngine reserves the whole ~/.jiuwenbox tree (both the
# workspace subtree and the server home) as un-referenceable host paths. Our
# /workspace bind source therefore must live OUTSIDE that tree. The default
# backing root uses the temp dir, scoped by uid and by the server instance's
# JIUWENBOX_HOME, so two instances sharing a host uid cannot collide on the
# same sandbox_id. Multi-worker launchers give every worker its own
# JIUWENBOX_HOME under <root>/workers/<index>; workers of one group must share
# the group-level root because requests for one sandbox can reach any worker.
# It is overridable by the operator.
_DEFAULT_BACKING_SUBDIR = "jiuwenbox-lite-runs"
_INSTANCE_KEY_HEX_LEN = 12
_LEGACY_WARNING_PATHS: set[str] = set()
_LEGACY_WARNING_LOCK = threading.Lock()


def _legacy_default_backing_root() -> str:
    uid = os.getuid() if hasattr(os, "getuid") else 0
    return str(Path(tempfile.gettempdir()) / f"{_DEFAULT_BACKING_SUBDIR}-{uid}")


def _backing_root_instance_key() -> str:
    """Return the JIUWENBOX_HOME that identifies the backing-root group.

    Launcher workers use ``<root>/workers/<index>``. Collapse that path back to
    ``<root>`` so all workers launched for one server share one backing root;
    unrelated server instances keep distinct roots.
    """
    home = Path(JIUWENBOX_HOME)
    if home.parent.name == "workers" and home.name.isdigit():
        home = home.parent.parent
    return str(home)


def _default_backing_root() -> str:
    uid = os.getuid() if hasattr(os, "getuid") else 0
    instance_digest = hashlib.sha256(
        _backing_root_instance_key().encode("utf-8")
    ).hexdigest()
    return str(
        Path(tempfile.gettempdir())
        / f"{_DEFAULT_BACKING_SUBDIR}-{uid}-{instance_digest[:_INSTANCE_KEY_HEX_LEN]}"
    )


def _explicit_backing_root(deployment: Deployment | None = None) -> str | None:
    root = getattr(deployment, "backing_root", None) if deployment is not None else None
    return root or os.getenv("JIUWENBOX_LITE_BACKING_ROOT")


def _backing_root(deployment: Deployment | None = None) -> str:
    """Root for per-run engine storage (host facts, not sandbox policy).

    Must stay outside JIUWENBOX_HOME: the engine rejects any policy host path
    inside that tree, and our /workspace bind source derives from here.
    """
    return _explicit_backing_root(deployment) or _default_backing_root()


def _warn_legacy_backing_path(path: Path, sandbox_id: str) -> None:
    key = str(path)
    with _LEGACY_WARNING_LOCK:
        if key in _LEGACY_WARNING_PATHS:
            return
        _LEGACY_WARNING_PATHS.add(key)
    logger.warning(
        "Using legacy Lite backing path %s for sandbox %s because the "
        "instance-scoped root has no entry; move it manually or set "
        "JIUWENBOX_LITE_BACKING_ROOT to reuse the legacy root",
        path,
        sandbox_id,
    )


def _backing_path(kind: str, sandbox_id: str, deployment: Deployment | None = None) -> str:
    """Resolve a per-sandbox directory, falling back to legacy shared data.

    The pre-instance-scoped default root was shared by every instance and
    worker under the same uid, so ownership of its entries cannot be
    determined safely. Leave that tree in place and resolve existing sandbox
    entries from it when the new instance-scoped root has no entry yet.
    """
    explicit = _explicit_backing_root(deployment)
    root = Path(explicit) if explicit else Path(_default_backing_root())
    candidate = root / kind / sandbox_id
    if not explicit and not (candidate.exists() or candidate.is_symlink()):
        legacy = Path(_legacy_default_backing_root()) / kind / sandbox_id
        if legacy.exists() or legacy.is_symlink():
            _warn_legacy_backing_path(legacy, sandbox_id)
            return str(legacy)
    return str(candidate)


def _workspace_of(sandbox_id: str, deployment: Deployment | None = None) -> str:
    """Host backing directory bind-mounted at ``/workspace``.

    Deliberately under the engine backing root, NOT under SANDBOX_WORKSPACE:
    the engine's PolicyEngine rejects bind sources inside the reserved
    workspace subtree before a sandbox can start.
    """
    return _backing_path("workspaces", sandbox_id, deployment)


def _sandbox_backing_root(sandbox_id: str, deployment: Deployment | None = None) -> str:
    """Per-logical-sandbox engine backing root (codex #1).

    The engine resolves ``filesystem_policy.directories/files`` backing paths
    as ``<backing_root>/<encoded sandbox path>`` with NO sandbox id. A shared
    backing root therefore makes two sandboxes declaring ``/home`` or ``/tmp``
    bind-mount the SAME host directory. Scoping the backing root per sandbox
    keeps managed directories isolated while still letting repeated runs of
    one sandbox reuse the same storage.
    """
    return _backing_path("sandboxes", sandbox_id, deployment)


async def _acquire_serial_lock(lock: asyncio.Lock, cancel: asyncio.Event) -> bool:
    """Acquire *lock* while staying cancellable via *cancel*; never leaks *lock*."""
    if cancel.is_set():
        return False
    acquire_task = asyncio.create_task(lock.acquire())
    cancel_task = asyncio.create_task(cancel.wait())
    acquired = False
    try:
        done, _ = await asyncio.wait(
            (acquire_task, cancel_task),
            return_when=asyncio.FIRST_COMPLETED,
        )
        if acquire_task in done and not acquire_task.cancelled():
            if not cancel.is_set():
                acquired = True
                return True
        return False
    finally:
        cancel_task.cancel()
        if not acquired:
            if not acquire_task.done():
                acquire_task.cancel()
                try:
                    await acquire_task
                except asyncio.CancelledError:
                    pass
                else:
                    lock.release()
            elif not acquire_task.cancelled():
                lock.release()


@dataclass
class _LiteState:
    """Per-sandbox adapter state. Object identity is the generation token."""

    active: set[asyncio.Event] = field(default_factory=set)
    cleanup_failed: bool = False
    resolution: ResolutionSession | None = None
    execution_mode: str = "persistent"
    generation_id: str = field(default_factory=lambda: "gen-" + uuid.uuid4().hex)
    # Used only when execution_mode == "persistent" (one_shot stays concurrent).
    serial_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    starting: bool = False
    start_cancel: asyncio.Event | None = None
    # Once closing, no new command is accepted, but the object stays in
    # _states until all calls drain. _pending guards workspace reuse.
    closing: bool = False

    @property
    def inflight(self) -> int:
        """Count running/queued calls plus any in-flight persistent startup."""
        return len(self.active) + (1 if self.starting else 0)

    def close(self) -> None:
        """Close admission and signal both running, queued, and starting calls."""
        self.closing = True
        if self.resolution is not None:
            self.resolution.cancelled = True
        if self.start_cancel is not None:
            self.start_cancel.set()
        for event in self.active:
            event.set()


def _state_ready(state: _LiteState | None) -> bool:
    if state is None or state.closing:
        return False
    return state.resolution is None and not state.starting


def _engine_needs_close(engine: object | None, state: _LiteState | None = None) -> bool:
    if engine is None:
        return False
    if state is not None and state.execution_mode == "persistent":
        return True
    if getattr(engine, "has_live_instance", False) or getattr(engine, "_instance", None) is not None:
        return True
    return bool(getattr(engine, "_pending_mounts", None))


class LiteRuntime(RuntimeAdapter):
    """Runtime adapter for Enclio zero-privilege Lite sandboxes."""

    def __init__(
        self,
        deployment: Deployment | None = None,
        engine: LiteSandboxEngine | None = None,
    ) -> None:
        # Host facts are built lazily when no deployment is injected.
        self._deployment = deployment if deployment is not None else build_default_deployment()
        self._injected_engine = engine
        self._coordinator = InstanceCoordinator(self._deployment.max_resident_instances)
        self._policies: dict[str, SandboxPolicy] = {}
        self._prepared_plans: dict[str, tuple[bytes | None, CompiledPlan]] = {}
        self._states: dict[str, _LiteState] = {}
        # Per-sandbox engine instances. The engine snapshots its deployment
        # (including backing_root) at construction, so isolation requires one
        # engine per logical sandbox (codex #1). Injected engines (tests) are
        # shared deliberately so fake-engine assertions stay valid.
        self._engines: dict[str, LiteSandboxEngine] = {}
        # workspace -> sandbox_id whose previous run was not confirmed reclaimed
        self._pending: dict[str, str] = {}

    def _deployment_for(self, sandbox_id: str) -> Deployment:
        return replace(
            self._deployment,
            backing_root=_sandbox_backing_root(sandbox_id, self._deployment),
        )

    def _existing_engine(self, sandbox_id: str) -> LiteSandboxEngine | None:
        if self._injected_engine is not None:
            return self._injected_engine
        return self._engines.get(sandbox_id)

    def _engine_for(self, sandbox_id: str) -> LiteSandboxEngine:
        if self._injected_engine is not None:
            return self._injected_engine
        eng = self._engines.get(sandbox_id)
        if eng is None:
            eng = LiteSandboxEngine(
                self._deployment_for(sandbox_id),
                coordinator=self._coordinator,
            )
            prepared = self._prepared_plans.get(sandbox_id)
            if prepared is not None:
                eng.load_prepared_policy(*prepared)
            self._engines[sandbox_id] = eng
        return eng

    # ------------------------------------------------------------------ #
    # 1. create
    # ------------------------------------------------------------------ #
    async def create(
        self,
        sandbox_id: str,
        policy_path: Path,
        env: dict[str, str] | None = None,
        stdout: str = "",
        stderr: str = "",
    ) -> int | None:
        """Translate the jiuwenbox YAML into an engine policy and open intake.

        No process is started and no directory is created — a fresh sandbox is
        built by ``engine.run()`` per command. Returns ``None`` (no pid).
        The manager always passes the host redirect paths; Lite has nowhere
        to attach them.
        """
        if stdout or stderr:
            raise ValueError("Lite does not support host stdout/stderr redirects")
        spec = SecurityPolicy.model_validate(
            yaml.safe_load(Path(policy_path).read_text(encoding="utf-8"))
        )
        # The engine never applies Landlock (codex #3): fail closed instead of
        # silently running a caller that demanded hard enforcement.
        if spec.landlock.compatibility == "hard_requirement":
            raise PolicyValidationError(
                "Lite cannot honour landlock compatibility=hard_requirement "
                "(the engine does not apply Landlock); use best_effort or disabled"
            )
        # Workspace mount source must derive from the ORIGINAL backing root:
        # _workspace_of() already appends sandbox_id, and the per-sandbox engine
        # adds its own <root>/sandboxes/<id> scope. Passing the derived
        # deployment here would double-nest the path and desync it from the
        # directory actually created below (codex #1 integration fix).
        #
        # Compile the egress rules snapshot in a background thread so DNS
        # resolution does not block the API event loop. start_sandbox and
        # restart_sandbox call create() directly on the event loop; without
        # this, a slow getaddrinfo would stall every other request on the
        # same worker.
        #
        # Two failure modes are distinguished:
        # - Single-domain DNS error (decision B): build_network_rules logs a
        #   warning and skips that domain; the snapshot is still valid and
        #   published.
        # - Total budget exceeded or task cancelled: the snapshot is NOT
        #   published and create() raises. This prevents a partial rules
        #   snapshot from reaching the proxy.
        #
        # Generation guard: if the sandbox is deleted and recreated with the
        # same ID while DNS is in-flight, the old task's result must NOT
        # overwrite the new generation's policy/state. The _LiteState object
        # identity serves as the generation token: we install it before DNS
        # starts and verify it is still current before publishing the policy.
        mode = spec.network.mode.value
        execution_mode = spec.lite.execution_mode

        # Pre-check workspace and inflight state before the (possibly slow)
        # DNS resolution. This matches the pre-existing ordering and ensures
        # a create that will fail fast does not waste time on DNS.
        ws = _workspace_of(sandbox_id, self._deployment)
        Path(ws).mkdir(parents=True, exist_ok=True)
        if ws in self._pending:
            raise SandboxStateError(
                f"workspace for sandbox '{sandbox_id}' has an unconfirmed cleanup; "
                "retry after the previous run is reclaimed"
            )
        previous = self._states.get(sandbox_id)
        if previous is not None and previous.inflight > 0:
            raise SandboxStateError(
                f"sandbox '{sandbox_id}' still has {previous.inflight} in-flight "
                "run(s); refusing to open a new generation before reclamation"
            )

        # Determine whether a prior physical instance or pending mount must be reclaimed.
        prev_engine = self._existing_engine(sandbox_id) if previous is not None else self._engines.get(sandbox_id)
        candidate_close = getattr(prev_engine, "close_instance", None) if prev_engine is not None else None
        needs_reclaim = callable(candidate_close) and _engine_needs_close(prev_engine, previous)
        prev_close_fn = candidate_close if needs_reclaim else None

        # Reserve the new generation before any await (instance reclamation or DNS).
        # If reclaiming a live predecessor, close its intake immediately so no exec()
        # can enter while close_instance() is in flight.
        previous_resolution = previous.resolution if previous is not None else None
        if previous_resolution is not None:
            previous_resolution.cancelled = True
        if needs_reclaim and previous is not None:
            previous.close()
        session = ResolutionSession(timeout=DNS_RESOLUTION_BUDGET) if mode == "isolated" else None
        generation = _LiteState(
            resolution=session,
            execution_mode=execution_mode,
            starting=needs_reclaim or execution_mode == "persistent",
        )
        self._states[sandbox_id] = generation
        try:
            return await self._finish_create(
                sandbox_id,
                spec,
                env,
                ws=ws,
                execution_mode=execution_mode,
                previous=previous,
                previous_resolution=previous_resolution,
                prev_close_fn=prev_close_fn,
                needs_reclaim=needs_reclaim,
                session=session,
                generation=generation,
            )
        finally:
            generation.starting = False
            generation.start_cancel = None

    async def _finish_create(
        self,
        sandbox_id: str,
        spec: SecurityPolicy,
        env: dict[str, str] | None,
        *,
        ws: str,
        execution_mode: str,
        previous: _LiteState | None,
        previous_resolution: ResolutionSession | None,
        prev_close_fn,
        needs_reclaim: bool,
        session: ResolutionSession | None,
        generation: _LiteState,
    ) -> None:
        def _rollback_generation() -> None:
            """Restore an untouched settled predecessor if this generation still owns the slot."""
            if self._states.get(sandbox_id) is not generation or generation.closing:
                return
            if previous is not None and previous_resolution is None and not needs_reclaim:
                self._states[sandbox_id] = previous
            else:
                self._states.pop(sandbox_id, None)

        if needs_reclaim and prev_close_fn is not None:
            try:
                reclaimed = await prev_close_fn()
            except BaseException:
                self._pending[ws] = sandbox_id
                _rollback_generation()
                raise
            if not reclaimed:
                self._pending[ws] = sandbox_id
                _rollback_generation()
                raise SandboxStateError(
                    f"previous physical instance for sandbox '{sandbox_id}' could not be reclaimed"
                )
            if self._states.get(sandbox_id) is not generation or generation.closing:
                raise SandboxStateError(
                    f"sandbox '{sandbox_id}' was stopped or replaced during create; "
                    "the stale generation is discarded"
                )
            if execution_mode != "persistent":
                generation.starting = False

        rules: EgressRules | None = None
        if session is not None:
            loop = asyncio.get_running_loop()
            # Use the process-global resolver executor, NOT the event loop's
            # default executor. create() may run inside asyncio.run() on a
            # worker thread; asyncio.run() calls shutdown_default_executor()
            # on exit, which would block waiting for an in-flight getaddrinfo
            # thread. The global executor's lifecycle is independent.
            try:
                resolve_future = loop.run_in_executor(
                    _resolver_executor(),
                    _egress_rules_from_policy,
                    spec,
                    session,
                )
                # Enforce a real wall-clock upper bound on the caller's wait.
                # asyncio.to_thread alone has no timeout — it waits until the
                # underlying getaddrinfo returns, which can be arbitrarily long.
                # wait_for cancels the *future* on timeout; the background thread
                # keeps running (we cannot kill threads) but holds its slot in
                # the bounded executor until getaddrinfo actually returns.
                rules = await asyncio.wait_for(resolve_future, timeout=DNS_RESOLUTION_BUDGET)
            except asyncio.TimeoutError as exc:
                session.cancelled = True
                _rollback_generation()
                raise PolicyValidationError(
                    "Lite egress rule compilation exceeded the DNS resolution budget; "
                    "retry or reduce the number of domains in the policy"
                ) from exc
            except BaseException:
                session.cancelled = True
                _rollback_generation()
                raise
            # If the session expired during resolution (getaddrinfo returned
            # after the budget but before wait_for's own timeout), the
            # snapshot may be partial (remaining domains skipped). Reject it.
            if session.expired:
                session.cancelled = True
                _rollback_generation()
                raise PolicyValidationError(
                    "Lite egress rule compilation exceeded the DNS resolution budget; "
                    "retry or reduce the number of domains in the policy"
                )

        if self._states.get(sandbox_id) is not generation or generation.closing:
            raise SandboxStateError(
                f"sandbox '{sandbox_id}' was stopped or replaced during create; "
                "the stale generation is discarded"
            )

        try:
            policy = to_sandbox_policy(spec, sandbox_id, env, self._deployment, rules=rules)
            prepared = check_deployment(policy, self._deployment_for(sandbox_id))
            if execution_mode == "persistent":
                try:
                    validate_persistent_policy(policy, prepared[1])
                except ValueError as exc:
                    raise PolicyValidationError(str(exc)) from exc
        except Exception:
            _rollback_generation()
            raise

        def _publish_policy() -> None:
            """Atomically publish policy, prepared plan, and engine cache for this generation."""
            self._policies[sandbox_id] = policy
            if prepared is not None:
                self._prepared_plans[sandbox_id] = prepared
            else:
                self._prepared_plans.pop(sandbox_id, None)
            existing_engine = self._existing_engine(sandbox_id)
            if existing_engine is not None:
                invalidate = getattr(existing_engine, "invalidate_policy_cache", None)
                if callable(invalidate):
                    invalidate()
                if prepared is not None:
                    load = getattr(existing_engine, "load_prepared_policy", None)
                    if callable(load):
                        load(*prepared)

        if execution_mode == "persistent":
            engine = self._engine_for(sandbox_id)
            start_fn = getattr(engine, "start_instance", None)
            if not callable(start_fn):
                _rollback_generation()
                raise PolicyValidationError("configured engine does not support persistent mode")
            start_cancel = asyncio.Event()
            generation.starting = True
            generation.start_cancel = start_cancel
            generation.resolution = None
            try:
                await start_fn(policy, generation.generation_id, cancel=start_cancel)
            except BaseException as exc:
                if getattr(engine, "_cleanup_failed", False):
                    generation.cleanup_failed = True
                    generation.close()
                    self._pending[ws] = sandbox_id
                else:
                    _rollback_generation()
                if isinstance(exc, (PolicyValidationError, SandboxStateError, TimeoutError, asyncio.CancelledError)):
                    raise
                raise SandboxStateError(f"failed to start persistent sandbox '{sandbox_id}': {exc}") from exc

            if self._states.get(sandbox_id) is not generation or generation.closing:
                close_fn = getattr(engine, "close_instance", None)
                if callable(close_fn) and not await close_fn():
                    self._pending[ws] = sandbox_id
                raise SandboxStateError(
                    f"sandbox '{sandbox_id}' was stopped or replaced during create; "
                    "the stale generation is discarded"
                )
            _publish_policy()
        else:
            _publish_policy()
            generation.resolution = None
        return None

    # ------------------------------------------------------------------ #
    # 2. stop
    # ------------------------------------------------------------------ #
    async def stop(self, sandbox_id: str, timeout: float = 10.0) -> None:
        """Close intake, cancel, wait for inflight to drain, and destroy physical instance."""
        state = self._states.get(sandbox_id)
        if state is None:
            return
        state.close()
        deadline = time.monotonic() + min(timeout, CLEANUP_WAIT_SECONDS)
        while state.inflight > 0 and time.monotonic() < deadline:
            await asyncio.sleep(CLEANUP_POLL_SECONDS)
        if self._states.get(sandbox_id) is not state:
            return
        workspace = _workspace_of(sandbox_id, self._deployment)
        engine = self._existing_engine(sandbox_id)
        needs_close = _engine_needs_close(engine, state)
        if state.inflight > 0:
            if needs_close:
                state.cleanup_failed = True
                self._pending[workspace] = sandbox_id
                raise SandboxStateError(
                    f"stop for persistent sandbox '{sandbox_id}' timed out with "
                    f"{state.inflight} run(s) still in flight; physical instance not confirmed destroyed"
                )
            return
        if needs_close:
            close_fn = getattr(engine, "close_instance", None)
            if callable(close_fn):
                remaining = max(0.1, deadline - time.monotonic())
                if not await close_fn(timeout=remaining):
                    state.cleanup_failed = True
                    self._pending[workspace] = sandbox_id
                    raise SandboxStateError(
                        f"stop for persistent sandbox '{sandbox_id}' failed to confirm "
                        "physical instance destruction"
                    )
                if self._states.get(sandbox_id) is state:
                    state.cleanup_failed = False
                    self._pending.pop(workspace, None)

    # ------------------------------------------------------------------ #
    # 3. is_running
    # ------------------------------------------------------------------ #
    async def is_running(self, sandbox_id: str) -> bool:
        """Whether this logical sandbox can still accept commands (memory only)."""
        return _state_ready(self._states.get(sandbox_id))

    # ------------------------------------------------------------------ #
    # 4. exec — persistent (serial) and one_shot (concurrent) dispatch
    # ------------------------------------------------------------------ #
    async def _run_persistent_dispatch(
        self,
        sandbox_id: str,
        state: _LiteState,
        *,
        command: CommandRequest | None = None,
        file_op: FileOpRequest | None = None,
    ) -> RunResult:
        ev = asyncio.Event()
        state.active.add(ev)
        locked = False
        try:
            locked = await _acquire_serial_lock(state.serial_lock, ev)
            if not locked or self._states.get(sandbox_id) is not state or state.closing:
                raise SandboxStateError(
                    f"sandbox '{sandbox_id}' was stopped or replaced while queued"
                )
            result = await self._engine_for(sandbox_id).run_persistent(
                self._policies[sandbox_id],
                state.generation_id,
                command=command,
                file_op=file_op,
                cancel=ev,
            )
            if _status_value(result.status) == "cleanup_error" or not result.cleanup_complete:
                state.cleanup_failed = True
                state.close()
                self._pending[_workspace_of(sandbox_id, self._deployment)] = sandbox_id
                if _status_value(result.status) != "cleanup_error":
                    raise SandboxStateError(f"run {result.run_id} cleanup unconfirmed")
            return result
        finally:
            if locked:
                state.serial_lock.release()
            state.active.discard(ev)

    async def exec(self, sandbox_id: str, request: RuntimeExecRequest) -> ExecResult:
        """Run one command: persistent serializes via serial_lock; one_shot stays concurrent."""
        state = self._states.get(sandbox_id)
        if not _state_ready(state):
            raise SandboxNotFoundError(f"Sandbox '{sandbox_id}' not found")

        cmd = CommandRequest(
            argv=tuple(request.command),
            cwd=request.workdir,
            env=dict(request.env or {}),
            stdin=request.stdin_data or b"",
            timeout_seconds=request.timeout,
        )
        if state.execution_mode == "persistent":
            result = await self._run_persistent_dispatch(sandbox_id, state, command=cmd)
            return to_exec_result(result)

        # one_shot: preserve existing lock-free same-sandbox concurrency (9aa904c1c).
        ev = asyncio.Event()
        state.active.add(ev)
        try:
            result = await self._engine_for(sandbox_id).run(
                self._policies[sandbox_id],
                cmd,
                cancel=ev,
            )
            if _status_value(result.status) == "cleanup_error" or not result.cleanup_complete:
                state.cleanup_failed = True
                state.close()
                self._pending[_workspace_of(sandbox_id, self._deployment)] = sandbox_id
                if _status_value(result.status) != "cleanup_error":
                    raise SandboxStateError(f"run {result.run_id} cleanup unconfirmed")
        finally:
            state.active.remove(ev)
        return to_exec_result(result)

    # ------------------------------------------------------------------ #
    # 5-8. background methods — consistent "no background jobs" contract
    # ------------------------------------------------------------------ #
    async def exec_background(
        self,
        sandbox_id: str,
        request: RuntimeBackgroundExecRequest,
    ) -> BackgroundExecResult:
        raise NotImplementedError("lite does not support background jobs")

    async def get_background_job(
        self, sandbox_id: str, job_id: str
    ) -> BackgroundJobStatus:
        raise SandboxNotFoundError(f"background job {job_id!r} not found")

    async def list_background_jobs(
        self, sandbox_id: str, *, running_only: bool = False
    ) -> list[BackgroundJobSummary]:
        return []

    async def kill_background_job(
        self, sandbox_id: str, job_id: str, signum: int = 15
    ) -> KillBackgroundJobResult:
        raise SandboxNotFoundError(f"background job {job_id!r} not found")

    # ------------------------------------------------------------------ #
    # 9. cleanup
    # ------------------------------------------------------------------ #
    async def cleanup(self, sandbox_id: str) -> None:
        """Cancel, wait for inflight to drain, then drop cached state.

        Never deletes the workspace — that is the user's project directory.
        Keep live calls registered until they drain. After that, logical
        deletion can finish even if the engine could not confirm reclamation.
        In that case _pending continues to block workspace reuse.
        """
        workspace = _workspace_of(sandbox_id, self._deployment)
        state = self._states.get(sandbox_id)
        if state is not None:
            state.close()
            deadline = time.monotonic() + CLEANUP_WAIT_SECONDS
            while state.inflight > 0 and time.monotonic() < deadline:
                await asyncio.sleep(CLEANUP_POLL_SECONDS)
            if self._states.get(sandbox_id) is not state:
                return
            if state.inflight > 0:
                self._pending[workspace] = sandbox_id
                raise SandboxStateError(
                    f"cleanup for sandbox '{sandbox_id}' unconfirmed: "
                    f"{state.inflight} run(s) still in flight"
                )
            engine = self._existing_engine(sandbox_id)
            if _engine_needs_close(engine, state):
                close_fn = getattr(engine, "close_instance", None)
                if callable(close_fn):
                    remaining = max(0.1, deadline - time.monotonic())
                    if not await close_fn(timeout=remaining):
                        state.cleanup_failed = True
                        self._pending[workspace] = sandbox_id
                    elif self._states.get(sandbox_id) is state:
                        state.cleanup_failed = False
            if self._states.get(sandbox_id) is not state:
                return
            if state.cleanup_failed:
                # exec()/close_instance() already fenced this workspace. Let Manager finish deletion.
                logger.warning(
                    "Lite sandbox %s drained with unconfirmed cleanup; workspace reuse blocked",
                    sandbox_id,
                )
            else:
                # A prior drain timeout is now resolved.
                self._pending.pop(workspace, None)
            self._states.pop(sandbox_id, None)
            self._policies.pop(sandbox_id, None)
            self._prepared_plans.pop(sandbox_id, None)
            self._engines.pop(sandbox_id, None)
            return

        engine = self._engines.get(sandbox_id)
        if _engine_needs_close(engine):
            close_fn = getattr(engine, "close_instance", None)
            if callable(close_fn):
                if not await close_fn():
                    self._pending[workspace] = sandbox_id
        if self._states.get(sandbox_id) is not None:
            return
        self._policies.pop(sandbox_id, None)
        self._prepared_plans.pop(sandbox_id, None)
        if self._engines.get(sandbox_id) is engine:
            self._engines.pop(sandbox_id, None)

    # ------------------------------------------------------------------ #
    # 11-14. file methods — native in-sandbox worker (persistent) / helper (one_shot)
    # ------------------------------------------------------------------ #
    async def _run_helper(
        self,
        sandbox_id: str,
        argv: list[str],
        *,
        stdin: bytes = b"",
        timeout: float | None = None,
    ) -> ExecResult:
        """Single file-op entry for one_shot mode."""
        return await self.exec(
            sandbox_id,
            RuntimeExecRequest(command=argv, stdin_data=stdin, timeout=timeout),
        )

    async def _run_native_file_op(
        self,
        sandbox_id: str,
        op: FileOpRequest,
    ) -> RunResult:
        state = self._states.get(sandbox_id)
        if not _state_ready(state):
            raise SandboxNotFoundError(f"Sandbox '{sandbox_id}' not found")
        return await self._run_persistent_dispatch(sandbox_id, state, file_op=op)

    def _is_persistent_sandbox(self, sandbox_id: str) -> bool:
        state = self._states.get(sandbox_id)
        return state is not None and state.execution_mode == "persistent"

    async def write_file(
        self,
        sandbox_id: str,
        sandbox_path: str,
        content: bytes,
        *,
        mkdir_parents: bool = True,
        mode: int | None = None,
    ) -> RuntimeFileOpResult:
        policy = self._policies.get(sandbox_id)
        _check_path(sandbox_path, policy)
        if self._is_persistent_sandbox(sandbox_id):
            try:
                res = await self._run_native_file_op(
                    sandbox_id,
                    FileOpRequest(
                        operation="write_file",
                        path=sandbox_path,
                        content=content,
                        mkdir_parents=mkdir_parents,
                        mode=mode,
                    ),
                )
                r = to_exec_result(res)
            except TimeoutError as exc:
                return RuntimeFileOpResult(ok=False, error="timeout", detail=str(exc))
            except SandboxStateError as exc:
                return RuntimeFileOpResult(ok=False, error="sandbox_state", detail=str(exc))
            return _map_write_error(r)
        try:
            r = await self._run_helper(
                sandbox_id,
                [
                    "python3", "-I", "-S", "-c", _WRITE_FILE_SCRIPT, "lite-write",
                    sandbox_path, "1" if mkdir_parents else "0",
                    f"{mode:o}" if mode is not None else "", str(len(content)),
                ],
                stdin=content,
            )
        except SandboxStateError as exc:
            return RuntimeFileOpResult(ok=False, error="sandbox_state", detail=str(exc))
        return _map_write_error(r)

    async def read_file(
        self, sandbox_id: str, sandbox_path: str
    ) -> RuntimeFileOpResult:
        policy = self._policies.get(sandbox_id)
        _check_path(sandbox_path, policy)
        if self._is_persistent_sandbox(sandbox_id):
            try:
                res = await self._run_native_file_op(
                    sandbox_id,
                    FileOpRequest(operation="read_file", path=sandbox_path),
                )
                status = _status_value(res.status)
                if status == "exited" and res.exit_code == 0:
                    if len(res.stdout) > MAX_READ_BYTES:
                        return RuntimeFileOpResult(
                            ok=False, error="too_large", detail="read result exceeds MAX_READ_BYTES"
                        )
                    return RuntimeFileOpResult(ok=True, content=res.stdout)
                r = to_exec_result(res)
            except TimeoutError as exc:
                return RuntimeFileOpResult(ok=False, error="timeout", detail=str(exc))
            except SandboxStateError as exc:
                return RuntimeFileOpResult(ok=False, error="sandbox_state", detail=str(exc))
            return _map_file_error(r)
        try:
            r = await self._run_helper(
                sandbox_id,
                ["bash", "-c", _READ_FILE_SCRIPT, "lite-read", sandbox_path],
            )
        except SandboxStateError as exc:
            return RuntimeFileOpResult(ok=False, error="sandbox_state", detail=str(exc))
        if r.exit_code != 0:
            return _map_file_error(r)
        if r.stdout and len(r.stdout) > MAX_READ_BYTES * 2:
            return RuntimeFileOpResult(
                ok=False, error="too_large", detail="read result exceeds engine output cap"
            )
        try:
            # GNU base64 folds at 76 columns by default; strip all whitespace
            # before strict decoding so ordinary non-empty files decode.
            content = base64.b64decode("".join(r.stdout.split()), validate=True)
        except binascii.Error:
            return RuntimeFileOpResult(
                ok=False, error="decode_error", detail="invalid base64 from sandbox"
            )
        return RuntimeFileOpResult(ok=True, content=content)

    async def list_dir(
        self,
        sandbox_id: str,
        sandbox_path: str,
        *,
        recursive: bool = False,
        max_depth: int | None = None,
        include_files: bool = True,
        include_dirs: bool = True,
    ) -> RuntimeFileOpResult:
        policy = self._policies.get(sandbox_id)
        _check_path(sandbox_path, policy)
        if self._is_persistent_sandbox(sandbox_id):
            try:
                res = await self._run_native_file_op(
                    sandbox_id,
                    FileOpRequest(
                        operation="list_dir",
                        path=sandbox_path,
                        recursive=recursive,
                        max_depth=max_depth,
                        include_files=include_files,
                        include_dirs=include_dirs,
                    ),
                )
                r = to_exec_result(res)
            except TimeoutError as exc:
                return RuntimeFileOpResult(ok=False, error="timeout", detail=str(exc))
            except SandboxStateError as exc:
                return RuntimeFileOpResult(ok=False, error="sandbox_state", detail=str(exc))
            return _map_list_result(r)
        script = _LIST_DIR_SCRIPT
        argv = [
            "python3", "-S", "-c", script, sandbox_path,
            "1" if recursive else "0",
            str(max_depth) if max_depth is not None else "",
            "1" if include_files else "0",
            "1" if include_dirs else "0",
        ]
        try:
            r = await self._run_helper(sandbox_id, argv)
        except SandboxStateError as exc:
            return RuntimeFileOpResult(ok=False, error="sandbox_state", detail=str(exc))
        return _map_list_result(r)

    async def search_files(
        self,
        sandbox_id: str,
        sandbox_path: str,
        patterns: list[str],
        *,
        exclude_patterns: list[str] | None = None,
    ) -> RuntimeFileOpResult:
        policy = self._policies.get(sandbox_id)
        _check_path(sandbox_path, policy)
        if self._is_persistent_sandbox(sandbox_id):
            try:
                res = await self._run_native_file_op(
                    sandbox_id,
                    FileOpRequest(
                        operation="search_files",
                        path=sandbox_path,
                        patterns=tuple(patterns),
                        exclude_patterns=tuple(exclude_patterns or ()),
                    ),
                )
                r = to_exec_result(res)
            except TimeoutError as exc:
                return RuntimeFileOpResult(ok=False, error="timeout", detail=str(exc))
            except SandboxStateError as exc:
                return RuntimeFileOpResult(ok=False, error="sandbox_state", detail=str(exc))
            return _map_list_result(r)
        argv = [
            "python3", "-S", "-c", _SEARCH_FILES_SCRIPT, sandbox_path,
            json.dumps(list(patterns)),
            json.dumps(list(exclude_patterns or [])),
        ]
        try:
            r = await self._run_helper(sandbox_id, argv)
        except SandboxStateError as exc:
            return RuntimeFileOpResult(ok=False, error="sandbox_state", detail=str(exc))
        return _map_list_result(r)


# ---------------------------------------------------------------------- #
# Strategy mapping: SecurityPolicy -> engine SandboxPolicy (design §12.2)
# ---------------------------------------------------------------------- #
def _egress_rules_from_policy(
    spec: SecurityPolicy,
    session: ResolutionSession | None = None,
) -> EgressRules:
    """Compile a Process-compatible egress rule snapshot from the merged YAML.

    Reuses :func:`build_network_rules` so Lite isolated egress matches the
    Process iptables path exactly: same default allow/deny semantics, same
    CIDR normalization, same policy-domain DNS resolution with per-domain
    failure logging and skip, and the allowed_ips / blocked_ips subtraction
    under ``default: deny``.

    When a *session* is provided, DNS resolution respects the session's
    timeout budget and cancellation flag, and late-arriving results from a
    cancelled session are not published to the shared cache.

    The returned snapshot is an immutable, serializable
    :class:`EgressRules` carried in ``Network.rules``. Empty collections are
    valid (e.g. ``default_deny=True`` with all lists empty means "deny all").
    No implicit ``[443, 80]`` ports are injected and no address×port expansion
    or 256-endpoint truncation is performed.
    """
    resolved = build_network_rules(spec.network.egress, session)
    return EgressRules(
        default_deny=resolved.default_deny,
        allow_dns=resolved.allow_dns,
        allowed_ips=tuple(resolved.allowed_ips),
        blocked_ips=tuple(resolved.blocked_ips),
        allowed_ports=tuple(resolved.allowed_ports),
        blocked_ports=tuple(resolved.blocked_ports),
    )


def to_sandbox_policy(
    spec: SecurityPolicy,
    sandbox_id: str,
    env: dict[str, str] | None = None,
    deployment: Deployment | None = None,
    rules: EgressRules | None = None,
) -> SandboxPolicy:
    """Translate a jiuwenbox policy into the colleague engine's policy.

    Uses the engine's own pydantic syscall / cgroup models. For ``isolated``
    mode it compiles a full :class:`EgressRules` snapshot (Process-compatible
    egress semantics) and carries it in ``Network.rules``. The engine's
    legacy ``Network.endpoints`` path is not used by the YAML policy adapter.

    When *rules* is provided (pre-compiled by the caller, e.g. via
    ``asyncio.to_thread`` in ``LiteRuntime.create``), the snapshot is used
    directly and no synchronous DNS resolution happens in this function.
    """
    ws = _workspace_of(sandbox_id, deployment)
    mounts = (Mount(source=ws, target="/workspace", kind="directory", mode="rw"),)

    mode = spec.network.mode.value
    if rules is None and mode == "isolated":
        rules = _egress_rules_from_policy(spec)

    environment = dict(spec.environment)
    if env:
        environment.update(env)

    return SandboxPolicy(
        mounts=tuple(mounts),
        default_cwd="/workspace",
        network=Network(mode=mode, rules=rules),
        syscall=spec.syscall,
        limits=spec.cgroup,
        version=str(spec.version),
        filesystem_policy=spec.filesystem_policy,
        environment=environment,
        process=spec.process,
    )


def check_deployment(
    policy: SandboxPolicy, deployment: Deployment,
) -> tuple[bytes | None, CompiledPlan]:
    """Reject policies this host cannot honour, before any command runs."""
    # A bwrap path that merely looks absolute is not enough: a missing
    # binary would surface as setup_error on the first exec (codex #4).
    if not deployment.bwrap or not Path(deployment.bwrap).exists():
        raise PolicyValidationError(
            f"Lite requires bubblewrap; bwrap path {deployment.bwrap!r} does not exist"
        )
    # The engine rejects JIUWENBOX_*/ENCLIO_* env keys on every run; catch
    # that at create too so a READY sandbox cannot be permanently unrunnable.
    try:
        from jiuwenbox.enclio._policy import validate_environment
        validate_environment(policy.environment)
    except ValueError as exc:
        raise PolicyValidationError(f"invalid environment for Lite: {exc}") from exc
    # cgroup limits are enforced by the engine itself (it detects the host
    # backend and verifies applied limits); the engine Deployment has no
    # adapter-side "cgroup parent" knob.
    if not deployment.bwrap:
        raise PolicyValidationError(
            "Lite requires bubblewrap; no bwrap path configured or discovered"
        )
    if policy.network.mode == "isolated" and policy.network.rules is None:
        # The rules snapshot is compiled in to_sandbox_policy. If it is missing
        # the adapter never produced one — fail at create, not on first exec.
        raise PolicyValidationError(
            "Lite isolated mode requires an egress rule snapshot; "
            "set network.egress rules or use mode: host to share the host network"
        )
    # P1: the adapter must never hand the engine a policy it will reject on
    # every run. Try the real compile_plan at create time and fail closed
    # with the reason instead of leaving a READY sandbox whose first exec
    # always returns invalid_policy. This also validates egress rule ports,
    # CIDR format and budget (E18).
    try:
        package_root = str(Path(__file__).resolve().parents[2])
        dep_snapshot = snapshot_deployment(deployment, package_root)
        policy_snap = snapshot_policy(policy, dep_snapshot)
        plan = compile_plan_from_snapshot(policy_snap, dep_snapshot)
        cache_key = policy_snap.key
    except ValueError as exc:
        raise PolicyValidationError(
            f"Lite policy cannot be compiled by the engine: {exc}"
        ) from exc
    if not policy.limits.is_empty():
        # Fail at create, not at first exec (codex #4): a READY sandbox that
        # cannot establish cgroup limits is worse than a clear refusal.
        try:
            from jiuwenbox.supervisor.cgroup import detect_backend
            backend = detect_backend()
        except Exception:  # non-Linux / import guarded: treat as unavailable
            backend = None
        if backend is None:
            raise PolicyValidationError(
                "cgroup limits are configured but no writable cgroup backend is "
                "available; Lite cannot run sandboxes with resource limits here"
            )
    return cache_key, plan


# ---------------------------------------------------------------------- #
# Result normalization: RunResult -> ExecResult or exception
# ---------------------------------------------------------------------- #
def _status_value(status) -> str:
    """Engine reports plain strings; tolerate enum-like values in tests."""
    return getattr(status, "value", status)


def to_exec_result(r: RunResult) -> ExecResult:
    """Collapse the engine's rich status into the 3-field adapter result."""
    status = _status_value(r.status)
    if status == "exited":
        return ExecResult(
            exit_code=r.exit_code,
            stdout=r.stdout.decode("utf-8", "replace"),
            stderr=r.stderr.decode("utf-8", "replace"),
        )
    if status == "signalled":
        return ExecResult(
            exit_code=-(r.term_signal or 0),
            stdout=r.stdout.decode("utf-8", "replace"),
            stderr=r.stderr.decode("utf-8", "replace"),
        )
    if status == "timed_out":
        raise TimeoutError(f"run {r.run_id} timed out")
    if status == "cancelled":
        raise SandboxStateError(f"run {r.run_id} cancelled")
    if status == "resource_limit":
        raise SandboxStateError(f"run {r.run_id} hit {r.limit_reason or 'resource limit'}")
    if status == "cleanup_error":
        raise SandboxStateError(
            f"run {r.run_id} cleanup failed after {r.initial_status or 'unknown status'}"
        )
    cwd_setup_error = status == "setup_error" and r.error_stage == "cwd"
    cwd_startup_error = r.error_code in {
        "workdir_not_found", "workdir_permission_denied",
        "workdir_not_directory", "workdir_unavailable",
    }
    cleaned_before_start = r.command_started is False and r.cleanup_complete
    if cwd_setup_error and cwd_startup_error and cleaned_before_start:
        # Match ProcessRuntime's command-start failure instead of HTTP 409.
        return ExecResult(
            exit_code=127,
            stdout=r.stdout.decode("utf-8", "replace"),
            stderr=r.stderr.decode("utf-8", "replace") or f"failed to start command: {r.error_code}",
        )
    # setup_error / invalid_policy / invalid_request
    raise SandboxStateError(
        f"run {r.run_id} {status} at {r.error_stage or 'engine'}: "
        f"{r.error_code or r.stderr.decode('utf-8', 'replace')}"
    )


# ---------------------------------------------------------------------- #
# Path light-validation and file-op result mapping
# ---------------------------------------------------------------------- #
def _check_path(sandbox_path: str, policy: SandboxPolicy | None) -> None:
    """Light checks only; the sandbox mount view is the real boundary."""
    if not sandbox_path.startswith("/"):
        raise PolicyValidationError(f"sandbox path must be absolute: {sandbox_path!r}")
    normalized = posixpath.normpath(sandbox_path)
    if ".." in normalized.split("/"):
        raise PolicyValidationError(f"sandbox path must not contain '..': {sandbox_path!r}")
    if policy is not None:
        targets = [m.target.rstrip("/") or "/" for m in policy.mounts]
        filesystem = policy.filesystem_policy
        if filesystem is not None:
            targets.extend(mount.sandbox_path.rstrip("/") or "/" for mount in filesystem.bind_mounts)
            # Engine mounts these as rw binds, but they are not in policy.mounts
            # (codex #6). Accept them so /home and /tmp file ops can reach the
            # engine instead of being rejected at the adapter boundary.
            for entry in (*filesystem.directories, *filesystem.files):
                path = entry if isinstance(entry, str) else getattr(entry, "path", None)
                if path:
                    targets.append(str(path).rstrip("/") or "/")
        if not any(
            t == "/" or normalized == t or normalized.startswith(t.rstrip("/") + "/")
            for t in targets
        ):
            raise PolicyValidationError(
                f"path {sandbox_path!r} is outside declared mounts"
            )


def _map_write_error(r: ExecResult) -> RuntimeFileOpResult:
    if r.exit_code == 0:
        return RuntimeFileOpResult(ok=True)
    return _map_file_error(r)


def _map_file_error(r: ExecResult) -> RuntimeFileOpResult:
    code = r.exit_code
    if code == _EXIT_NOT_FOUND:
        return RuntimeFileOpResult(ok=False, error="not_found", errno=2, detail=r.stderr)
    if code == _EXIT_IS_DIRECTORY:
        return RuntimeFileOpResult(ok=False, error="is_directory", errno=21, detail=r.stderr)
    if code == _EXIT_TOO_LARGE:
        return RuntimeFileOpResult(ok=False, error="too_large", detail=r.stderr)
    if code == _EXIT_PERMISSION_DENIED:
        return RuntimeFileOpResult(ok=False, error="permission_denied", errno=13, detail=r.stderr)
    return RuntimeFileOpResult(
        ok=False, error="io_error", errno=code, detail=r.stderr or r.stdout
    )


def _map_list_result(r: ExecResult) -> RuntimeFileOpResult:
    if r.exit_code != 0:
        return _map_file_error(r)
    try:
        items = json.loads(r.stdout)
    except json.JSONDecodeError:
        return RuntimeFileOpResult(
            ok=False, error="decode_error", detail="invalid JSON from sandbox helper"
        )
    return RuntimeFileOpResult(ok=True, items=items)


# ---------------------------------------------------------------------- #
# Sandbox-side helper scripts (python3 -S, stdlib only)
# ---------------------------------------------------------------------- #
_WRITE_FILE_SCRIPT = r'''
import os, stat, sys, tempfile

_, path, parents, mode, size = sys.argv[1:]
if mode and not 0 <= int(mode, 8) <= 0o777:
    sys.exit("only ordinary permission bits are supported")
parent = os.path.dirname(path)
if parents == "1":
    os.makedirs(parent, exist_ok=True)
fd, tmp = tempfile.mkstemp(dir=parent, prefix=".lite-write-")
try:
    with os.fdopen(fd, "wb") as out:
        if sys.platform == "linux" and "system.posix_acl_access" in os.listxattr(fd):
            sys.exit("atomic replacement with an inherited ACL is not supported")
        remaining = int(size)
        while remaining:
            chunk = sys.stdin.buffer.read(min(remaining, 65536))
            if not chunk:
                sys.exit("incomplete file upload")
            out.write(chunk)
            remaining -= len(chunk)
        out.flush()
        # Another upload may have replaced the destination while stdin was streaming.
        try:
            old = os.lstat(path)
        except FileNotFoundError:
            old = None
        if old is not None:
            if stat.S_ISDIR(old.st_mode):
                sys.exit(45)
            if not stat.S_ISREG(old.st_mode) or old.st_nlink != 1:
                sys.exit("atomic write requires a regular file with one link")
            if not os.access(path, os.W_OK):
                sys.exit(13)

            if sys.platform == "linux" and "system.posix_acl_access" in os.listxattr(path):
                sys.exit("atomic replacement of a file with an ACL is not supported")

            created = os.fstat(fd)
            if (created.st_uid, created.st_gid) != (old.st_uid, old.st_gid):
                os.fchown(fd, old.st_uid, old.st_gid)
            permissions = old.st_mode & 0o777
        else:
            mask = os.umask(0o077)
            os.umask(mask)
            permissions = 0o666 & ~mask
        os.fchmod(fd, int(mode, 8) if mode else permissions)
    os.replace(tmp, path)
    tmp = None
finally:
    if tmp is not None:
        os.unlink(tmp)
'''

# Explicit exit-code protocol for read: 44 missing, 45 is-directory. The
# caller strips base64 whitespace before strict decoding (GNU base64 folds
# at 76 columns by default).
_READ_FILE_SCRIPT = (
    f'if [ ! -e "$1" ]; then exit 44; fi; '
    'if [ -d "$1" ]; then exit 45; fi; '
    'if [ ! -r "$1" ]; then exit 13; fi; '
    'if [ $(stat -c %s "$1") -gt 67108864 ]; then exit 46; fi; '
    'base64 -w 0 < "$1"'
)

# Entry shape matches Manager/Conch: ISO modified_time, extension-based type,
# permissions field. Callers filter by extension, so "file" breaks them.
_LIST_DIR_SCRIPT = r'''
import datetime, json, os, sys
root, recursive, max_depth, want_files, want_dirs = (
    sys.argv[1], sys.argv[2] == "1",
    int(sys.argv[3]) if sys.argv[3] else None,
    sys.argv[4] == "1", sys.argv[5] == "1",
)
if not os.path.exists(root):
    sys.exit(44)
if not os.path.isdir(root):
    sys.exit(45)
def entry(p, isdir, st):
    name = os.path.basename(p)
    return {
        "name": name, "path": p,
        "size": 0 if isdir else st.st_size,
        "is_directory": isdir,
        "modified_time": datetime.datetime.fromtimestamp(st.st_mtime).isoformat(),
        "type": None if isdir else (os.path.splitext(name)[1] or None),
        "permissions": None,
    }
out = []
if recursive:
    for dirpath, dirnames, filenames in os.walk(root):
        for name in dirnames + filenames:
            p = os.path.join(dirpath, name)
            rel_parts = os.path.relpath(p, root).split(os.sep)
            if max_depth is not None and len(rel_parts) > max_depth:
                continue
            isdir = os.path.isdir(p)
            if (isdir and not want_dirs) or (not isdir and not want_files):
                continue
            try:
                out.append(entry(p, isdir, os.stat(p)))
            except OSError:
                continue
else:
    for name in os.listdir(root):
        if max_depth is not None and max_depth < 1:
            continue
        p = os.path.join(root, name)
        isdir = os.path.isdir(p)
        if (isdir and not want_dirs) or (not isdir and not want_files):
            continue
        try:
            out.append(entry(p, isdir, os.stat(p)))
        except OSError:
            continue
out.sort(key=lambda e: e["path"])
print(json.dumps(out, ensure_ascii=False))
'''

# Search matches BOTH basename and relative path (like Conch), returns files
# only, and keeps the same entry shape as list_dir.
_SEARCH_FILES_SCRIPT = r'''
import datetime, fnmatch, json, os, sys
root, patterns, excludes = sys.argv[1], json.loads(sys.argv[2]), json.loads(sys.argv[3])
if not os.path.exists(root):
    sys.exit(44)
if not os.path.isdir(root):
    sys.exit(45)
def matched(name, rel):
    if any(fnmatch.fnmatch(name, p) or fnmatch.fnmatch(rel, p) for p in excludes):
        return False
    return any(fnmatch.fnmatch(name, p) or fnmatch.fnmatch(rel, p) for p in patterns)
out = []
for dirpath, dirnames, filenames in os.walk(root):
    for name in filenames:
        p = os.path.join(dirpath, name)
        rel = os.path.relpath(p, root)
        if not matched(name, rel):
            continue
        try:
            st = os.stat(p)
        except OSError:
            continue
        out.append({
            "name": name, "path": p, "size": st.st_size,
            "is_directory": False,
            "modified_time": datetime.datetime.fromtimestamp(st.st_mtime).isoformat(),
            "type": os.path.splitext(name)[1] or None,
            "permissions": None,
        })
out.sort(key=lambda e: e["path"])
print(json.dumps(out, ensure_ascii=False))
'''


# ---------------------------------------------------------------------- #
# Service-level deployment facts (host paths and budgets, not policy)
# ---------------------------------------------------------------------- #
ENV_LITE_ALLOW_HOST_PROC = "JIUWENBOX_LITE_ALLOW_HOST_PROC"


def _env_flag_enabled(name: str) -> bool:
    raw = os.getenv(name, "")
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def build_default_deployment() -> Deployment:
    """Build the engine Deployment from process facts and env (design §12.1)."""
    bwrap = os.getenv("JIUWENBOX_LITE_BWRAP") or shutil.which("bwrap") or "/usr/bin/bwrap"
    sandbox_python = os.getenv("JIUWENBOX_LITE_SANDBOX_PYTHON") or "/usr/bin/python3"
    allow_host_proc = _env_flag_enabled(ENV_LITE_ALLOW_HOST_PROC)
    if allow_host_proc:
        logger.warning(
            "%s is enabled: Lite sandboxes will bind the host /proc and can "
            "read process metadata from other sandboxes and services on this "
            "host. Use only in restricted containers that cannot mount a fresh procfs.",
            ENV_LITE_ALLOW_HOST_PROC,
        )
    runtime_mounts = tuple(
        Mount(source=src, target=src, kind="directory", mode="ro")
        for src in ("/usr", "/lib", "/lib64", "/etc/ssl/certs")
    )
    return Deployment(
        runtime_mounts=runtime_mounts,
        bwrap=bwrap,
        python=sys.executable,
        sandbox_python=sandbox_python,
        service_uid=os.getuid() if hasattr(os, "getuid") else 0,
        service_gid=os.getgid() if hasattr(os, "getgid") else 0,
        # The policy is the source of truth: mode host shares the host netns
        # without proxy control, matching ProcessRuntime. This is the engine
        # Deployment capability flag, not a new policy-selection switch.
        allow_host_network=True,
        allow_host_proc=allow_host_proc,
        backing_root=_backing_root(),
    )
