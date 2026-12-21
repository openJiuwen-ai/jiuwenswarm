# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Session controller that binds trusted Long Horizon runs to their host.

SwarmFlow registers each run's control handle with the session's
``BackgroundTaskController`` from ``run_swarmflow`` -- synchronously, in the
run's own task, right before the workflow script starts (and again on every
relaunch). This subclass keeps the parent's pause / resume / stop behaviour and
additionally binds an :class:`~.context.LHRunContext` when the run executes the
published Long Horizon workflow. Every other run is untouched.
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from contextvars import Token
from pathlib import Path
from typing import Any

from openjiuwen.agent_teams.runtime.background_task_controller import (
    BackgroundTaskController,
    SwarmflowRunHandle,
)
from openjiuwen.agent_teams.workflow.engine.errors import BackendError

from jiuwenswarm.long_horizon.clarification.compat import atomic_write_owner_only_text
from jiuwenswarm.long_horizon.host import locks
from jiuwenswarm.long_horizon.host.context import (
    RESUME_RELAUNCH_KINDS,
    LHRunContext,
    LongHorizonConfig,
    bind_run,
    compute_deadline,
    current_run,
    parse_run_args,
    reset_run,
    resolve_artifacts_root,
    resolve_run_language,
)
from jiuwenswarm.long_horizon.host.scope import active_scope
from jiuwenswarm.long_horizon.host.trust import is_published_workflow, published_workflow_digest

logger = logging.getLogger(__name__)

try:  # Keep the marker name in one place when agent-core exposes it.
    from openjiuwen.agent_teams.workflow.tool_swarmflow import _RELAUNCH_KIND_KEY as _RELAUNCH_KEY
except ImportError:  # pragma: no cover - defensive for older agent-core builds
    _RELAUNCH_KEY = "_relaunch_kind"


def _optional_path(value: Any) -> Path | None:
    text = str(value or "").strip()
    return Path(text) if text else None


def build_run_context(handle: SwarmflowRunHandle, *, now: float | None = None) -> LHRunContext | None:
    """Return the LH context for ``handle``, or ``None`` for any other run.

    Args:
        handle: The run handle SwarmFlow is registering.
        now: Wall-clock override for tests.

    Returns:
        The bound-to-be context when the run executes the published LH
        workflow and the feature is enabled; otherwise ``None``.
    """
    inputs = handle.inputs if isinstance(handle.inputs, dict) else {}
    leader = handle.native
    build_context = getattr(leader, "build_context", None)
    config = LongHorizonConfig.from_mapping(getattr(build_context, "config", None))
    if not config.enabled:
        return None
    script_path = str(inputs.get("script_path") or "")
    if not is_published_workflow(script_path):
        return None
    current = time.time() if now is None else now
    args = parse_run_args(inputs.get("args"))
    marker = inputs.get(_RELAUNCH_KEY)
    project_dir = _optional_path(getattr(build_context, "project_dir", None))
    team_ws_root = _optional_path(getattr(build_context, "team_ws_root", None))
    context = LHRunContext(
        run_id=handle.run_id,
        session_id=str(handle.session_id or getattr(build_context, "session_id", "") or ""),
        script_path=script_path,
        workflow_sha256=published_workflow_digest(),
        project_dir=project_dir.resolve() if project_dir is not None else None,
        team_ws_root=team_ws_root.resolve() if team_ws_root is not None else None,
        artifacts_root=resolve_artifacts_root(team_ws_root, handle.run_id),
        args=args,
        relaunch_kind=marker if isinstance(marker, str) and marker in RESUME_RELAUNCH_KINDS else None,
        leader=leader,
        build_context=build_context,
        config=config,
        bound_at=current,
        deadline_unix=compute_deadline(args, config, now=current),
        language=resolve_run_language(build_context),
    )
    if context.project_dir is None:
        context.unavailable_reason = (
            "Long Horizon Coding needs a Team Code session bound to a project directory"
        )
    return context


class _CodingRetryGuard:
    """Let LH checkpoint a started coding worker before another one can run.

    SwarmFlow creates one backend per run and passes that same instance to
    the engine after registration. Only wrap its single-shot entry point.
    """

    def __init__(self, backend: Any) -> None:
        self._owners: list[LHRunContext] = []
        self._original = backend.run
        if not callable(self._original):
            raise TypeError("the workflow backend has no callable run method")
        self._instance_override = "run" in vars(backend)

    @classmethod
    def bind(cls, backend: Any, context: LHRunContext) -> None:
        """Share a guard if a host reuses the backend across overlapping epochs."""
        if not isinstance(backend.run, cls):
            backend.run = cls(backend)
        backend.run._owners.append(context)

    async def __call__(
        self, prompt: str, opts: dict, schema_json: dict | None, *, call_key: str | None = None,
    ) -> Any:
        try:
            return await self._original(prompt, opts, schema_json, call_key=call_key)
        except Exception as exc:
            # Cancellation, WorkflowAborted and BudgetExhausted are BaseException.
            scope = active_scope()
            coding = scope.record.coding if scope is not None else None
            if coding is None or not any(coding.run is owner for owner in self._owners):
                raise
            if not coding.suppress_retry():
                raise
            # The engine handles non-retryable backend errors before its timeout
            # retry branch. Preserve the original usage on the failure event.
            raise BackendError(
                str(exc) or type(exc).__name__, retryable=False,
                tokens=getattr(exc, "tokens", None), model=getattr(exc, "model", None),
            ) from exc

    def unbind(self, backend: Any, context: LHRunContext) -> None:
        """Restore exactly the method binding that registration found."""
        self._owners = [owner for owner in self._owners if owner is not context]
        if self._owners:
            return
        if self._instance_override:
            backend.run = self._original
        else:
            del backend.run


class LongHorizonAwareController(BackgroundTaskController):
    """``BackgroundTaskController`` that also binds trusted LH runs.

    Binding happens in ``register`` (same task as the workflow, before it
    starts); ``deregister`` only resets the binding, releases the project lock
    and defers to the parent. Run results and interruption records are handled
    by the workflow itself because ``deregister`` does not know whether the run
    completed, failed or was paused.

    A resumed run registers again under the same run id. While an earlier
    registration (epoch) of that run is still bound -- it is still unwinding
    -- the new one does not take the project lock; it waits in ``lh.start``
    until :meth:`_take_over` succeeds (see ``LHRunContext.take_over``).
    """

    def __init__(self) -> None:
        super().__init__()
        self._lh_bindings: dict[str, list[tuple[Token, LHRunContext, SwarmflowRunHandle]]] = {}

    def register(self, handle: SwarmflowRunHandle) -> None:
        """Register the handle, then bind the LH context when applicable."""
        super().register(handle)
        try:
            context = build_run_context(handle)
        except Exception:  # noqa: BLE001 - never break SwarmFlow registration
            logger.warning("[long_horizon] run context build failed for %s", handle.run_id, exc_info=True)
            return
        if context is None:
            return
        if handle.backend is not None and context.unavailable_reason is None:
            try:
                _CodingRetryGuard.bind(handle.backend, context)
            except Exception:  # noqa: BLE001 - fail closed without breaking native deregistration
                context.unavailable_reason = "Long Horizon Coding cannot prevent unsafe retries on this backend"
                logger.warning("[long_horizon] cannot guard backend for %s", handle.run_id, exc_info=True)
        if self._lh_bindings.get(handle.run_id) and context.unavailable_reason is None:
            context.waiting_for_previous = True
            context.take_over = lambda: self._take_over(context)
        if (context.unavailable_reason is None and context.project_dir is not None
                and not context.waiting_for_previous):
            if locks.try_acquire(context.project_dir, context.run_id):
                context.lock_held = True
            else:
                context.unavailable_reason = (
                    "another Long Horizon run is active on this project "
                    f"(run {locks.holder(context.project_dir)})"
                )
        self._lh_bindings.setdefault(handle.run_id, []).append((bind_run(context), context, handle))
        logger.info(
            "[long_horizon] bound run %s (resume=%s, project=%s, unavailable=%s)",
            context.run_id, context.is_resume, context.project_dir, context.unavailable_reason,
        )

    def deregister(self, run_id: str) -> None:
        """Reset the binding and release the project lock, then deregister.

        The parent keeps one control handle per run id; when a newer
        registration of the same run already replaced it (a resume that arrived
        while this one was unwinding), that handle stays so the resumed run can
        still be paused and stopped.
        """
        handle = self._unbind(run_id)
        active = getattr(self, "_active", {})
        still_bound = any(bound is handle for _, _, bound in self._lh_bindings.get(run_id, ()))
        if handle is not None and run_id in active and (active.get(run_id) is not handle or still_bound):
            logger.info("[long_horizon] run %s: a newer registration owns the control handle", run_id)
            return
        super().deregister(run_id)

    def _take_over(self, context: LHRunContext) -> bool:
        """Take the project lock once no earlier registration of the run is bound."""
        bindings = self._lh_bindings.get(context.run_id) or []
        if any(other is not context for _token, other, _handle in bindings) or context.project_dir is None:
            return False
        if not locks.try_acquire(context.project_dir, context.run_id):
            return False
        context.lock_held = True
        context.waiting_for_previous = False
        return True

    def bound_context(self, run_id: str) -> LHRunContext | None:
        """Return the latest LH context bound for ``run_id`` (diagnostics and tests)."""
        bindings = self._lh_bindings.get(run_id)
        return bindings[-1][1] if bindings else None

    def _unbind(self, run_id: str) -> SwarmflowRunHandle | None:
        """Unbind the registration of the calling run task (the oldest one otherwise).

        Returns:
            The control handle of the unbound registration, ``None`` when the
            run had no LH binding.
        """
        bindings = self._lh_bindings.get(run_id)
        if not bindings:
            return None
        mine = current_run()
        index = next((number for number, (_token, context, _handle) in enumerate(bindings) if context is mine), 0)
        token, context, handle = bindings.pop(index)
        try:
            guard = getattr(handle.backend, "run", None)
            if isinstance(guard, _CodingRetryGuard):
                guard.unbind(handle.backend, context)
        except Exception:  # noqa: BLE001 - cleanup must still release the lock and handle
            logger.warning("[long_horizon] cannot restore backend for %s", run_id, exc_info=True)
        if not bindings:
            del self._lh_bindings[run_id]
        reset_run(token)
        if context.lock_held and context.project_dir is not None:
            locks.release(context.project_dir, run_id)
            context.lock_held = False
        if context.unavailable_reason is None:
            record_unbound(context)
        return handle


LIFECYCLE_RECORD = "lifecycle.json"


def record_unbound(context: LHRunContext, *, now: float | None = None) -> None:
    """Append when this registration of the run ended (pause, stop, error or completion).

    A resumed epoch uses the last entry to report time spent paused. Best effort: a missing record only makes the resumed
    run count the time since its last saved state as paused.
    """
    path = context.artifacts_root / "records" / LIFECYCLE_RECORD
    try:
        entries = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else []
        if not isinstance(entries, list):
            entries = []
        # An epoch ending on time is not proof of completion. The outer observer
        # also needs the matching terminal workflow event and the Leader's reply.
        ended = time.time() if now is None else now
        deadline = context.deadline_unix
        entries.append({
            "run_id": context.run_id,
            "session_id": context.session_id,
            "epoch": context.epoch,
            "workflow_sha256": context.workflow_sha256,
            "task_sha256": hashlib.sha256(context.args.task.encode("utf-8")).hexdigest(),
            "bound_at": context.bound_at,
            "unbound_at": ended,
            "deadline_unix": deadline,
            "within_deadline": None if deadline is None or ended < context.bound_at else ended <= deadline,
        })
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_owner_only_text(path, json.dumps(entries, indent=2) + "\n")
    except (OSError, ValueError):
        logger.warning("[long_horizon] lifecycle record not written for %s", context.run_id, exc_info=True)


def last_unbound_at(artifacts_root: Path) -> float | None:
    """When the latest registration of the run ended, if recorded."""
    path = artifacts_root / "records" / LIFECYCLE_RECORD
    try:
        entries = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    times = [float(entry["unbound_at"]) for entry in entries if isinstance(entry, dict)
             and isinstance(entry.get("unbound_at"), (int, float))] if isinstance(entries, list) else []
    return max(times) if times else None


__all__ = ["LIFECYCLE_RECORD", "LongHorizonAwareController", "build_run_context", "last_unbound_at",
           "record_unbound"]
