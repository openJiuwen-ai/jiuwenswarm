# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Session-bound access to the optional AgentNS file rollback integration."""

from __future__ import annotations

import asyncio
import contextvars
import logging
import re
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

from agent_gateway.common.mode_matrix import is_single_agent_mode

from jiuwenswarm.common.schema.agent import AgentRequest, AgentResponse
from jiuwenswarm.common.utils import get_agent_sessions_dir
from jiuwenswarm.enterprise import is_enterprise
from jiuwenswarm.server.control.responses import build_error_response
from jiuwenswarm.server.runtime.session import lifecycle
from jiuwenswarm.server.runtime.session.project_store import file_lock
from jiuwenswarm.server.startup_switches import resolve_rns_enabled

logger = logging.getLogger(__name__)
_SESSION_ID = re.compile(r"[A-Za-z0-9_.-]{1,128}")
_OPERATION_ID = re.compile(r"[a-f0-9]{32}")
_PENDING = {"queued", "running"}
_REJECTED_BY_NATIVE = {
    "BAD_REQUEST", "STALE_HISTORY", "RESTORE_PENDING", "RESTORE_IDENTITY_MISMATCH", "INCOMPLETE_HISTORY",
}


class _RnsError(ValueError):
    def __init__(self, message: str, code: str = "BAD_REQUEST") -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class _Binding:
    sessions_dir: Path
    workspace: Path
    session_id: str
    user_id: str
    project_id: str
    generation: int

    @property
    def receipt_path(self) -> Path:
        return self.sessions_dir.parent / "lifecycle" / "rns" / f"{self.session_id}.json"

    @property
    def scope(self) -> dict[str, str]:
        return {"user_id": self.user_id, "workspace": str(self.workspace), "project_id": self.project_id}


@dataclass(frozen=True)
class _Selection:
    k: int
    snapshot: str
    event_id: str
    resume: bool = False  # Preserve the existing journal selection shape.


_restore_tasks: set[asyncio.Task[None]] = set()


def _resolve_binding(request: AgentRequest) -> _Binding:
    params = request.params
    sid = request.session_id
    if request.channel_id != "tui" or not isinstance(sid, str):
        raise _RnsError("A matching routed TUI session is required for RNS")
    if not _SESSION_ID.fullmatch(sid) or params.get("session_id", sid) != sid:
        raise _RnsError("A matching routed TUI session is required for RNS")
    lifecycle.validate_id(sid)
    sessions_dir = get_agent_sessions_dir().resolve()
    session_dir, _ = lifecycle.session_paths(sid, sessions_root=sessions_dir)
    metadata = lifecycle.read_json(session_dir / "metadata.json")
    user_id = "" if request.user_id is None else request.user_id
    owner_id = metadata.get("user_id")
    if owner_id is None:
        owner_id = ""
    if not metadata or not isinstance(user_id, str) or user_id != user_id.strip():
        raise _RnsError("RNS session was not found", "NOT_FOUND")
    if user_id != owner_id or (not user_id and is_enterprise()):
        raise _RnsError("RNS session was not found", "NOT_FOUND")
    mode = metadata.get("mode")
    if metadata.get("team_name") or (mode and not is_single_agent_mode(mode)):
        raise _RnsError("RNS is available only in single-agent TUI sessions", "RNS_UNAVAILABLE")
    project_id = lifecycle.project_id_for(metadata)
    lifecycle.guard(sid, project_id)
    bound_path = metadata.get("project_dir")
    if not isinstance(bound_path, str) or not Path(bound_path).is_absolute():
        raise _RnsError("The session has no bound RNS workspace", "RNS_UNAVAILABLE")
    try:
        workspace = Path(bound_path).resolve(strict=True)
        if not workspace.is_dir():
            raise OSError("workspace is not a directory")
    except (OSError, RuntimeError, ValueError):
        raise _RnsError("The session's RNS workspace is unavailable", "RNS_UNAVAILABLE") from None
    project_dir = params.get("project_dir")
    if project_dir is not None:
        try:
            matches = (
                isinstance(project_dir, str)
                and Path(project_dir).is_absolute()
                and Path(project_dir).resolve(strict=True) == workspace
            )
        except (OSError, RuntimeError, ValueError):
            matches = False
        if not matches:
            raise _RnsError("RNS project path differs from the session's bound workspace")
    return _Binding(
        sessions_dir, workspace, sid, user_id, project_id,
        lifecycle.state("session", sid).get("generation", 0),
    )


def _load_backend() -> tuple[Any, Any]:
    try:
        from agentns_jiuwen import rns_control
        from openjiuwen.core.sys_operation.execution_runtime import runtime

        operations = (
            rns_control.list_checkpoints,
            rns_control.restore_checkpoint,
            runtime.request,
            runtime.suppress_checkpoint,
        )
        if not all(callable(operation) for operation in operations):
            raise TypeError("Missing AgentNS control API")
        get_agentns = getattr(rns_control, "get_agentns", None)
        if callable(get_agentns):
            get_agentns()
    except (ImportError, OSError, AttributeError, TypeError):
        raise _RnsError("AgentNS file rollback is unavailable", "RNS_UNAVAILABLE") from None
    return rns_control, runtime


def _is_bounded_string(value: object, max_length: int) -> bool:
    return isinstance(value, str) and bool(value.strip()) and len(value) <= max_length


def _read_selection(params: dict[str, Any]) -> _Selection:
    k, snapshot, event_id = params.get("k"), params.get("snapshot"), params.get("event_id")
    if params.get("resume", False) is not False:
        raise _RnsError("The TUI does not continue pending AgentNS restores")
    if not isinstance(k, int) or isinstance(k, bool) or not 1 <= k <= 10000:
        raise _RnsError("RNS rollback number must be an integer from 1 to 10000")
    if not _is_bounded_string(snapshot, 256) or not _is_bounded_string(event_id, 128):
        raise _RnsError("RNS rollback requires a snapshot and event ID from the checkpoint list")
    return _Selection(k, snapshot, event_id)


def _plugin_call(function: Callable[..., Any], params: dict[str, Any], sid: str) -> dict[str, Any]:
    try:
        result = function(params, sid)
    except ValueError as exc:
        code = getattr(exc, "code", "RNS_ERROR")
        raise _RnsError(str(exc), code if isinstance(code, str) else "RNS_ERROR") from exc
    if not isinstance(result, dict):
        raise TypeError("Invalid AgentNS response")
    return result


def _plugin_params(binding: _Binding) -> dict[str, str]:
    return {"project_dir": str(binding.workspace), "session_id": binding.session_id}


def _read_journal(binding: _Binding) -> dict[str, Any]:
    receipt_path = binding.receipt_path
    if not receipt_path.exists():
        return {"version": 1, "receipts": {}}
    journal = lifecycle.read_json(receipt_path)
    if journal.get("version") != 1 or not isinstance(journal.get("receipts"), dict):
        raise _RnsError("RNS restore receipts are unavailable", "RNS_ERROR")
    return journal


def _attempt_lock(binding: _Binding) -> AbstractContextManager[None]:
    return file_lock(binding.receipt_path.with_suffix(".run"), blocking=False)


def _active_restore(binding: _Binding, journal: dict[str, Any]) -> str | None:
    operation_id = journal.get("active")
    if operation_id is None:
        return None
    receipt = journal["receipts"][operation_id]
    if receipt["state"] not in _PENDING:
        raise _RnsError("RNS restore receipts are inconsistent", "RNS_ERROR")
    try:
        with _attempt_lock(binding):
            pass
    except BlockingIOError:
        return operation_id

    # A released execution lock and an unsettled receipt indicate an interrupted
    # Worker. The running marker is written before any native restore call.
    if receipt["state"] == "queued":
        receipt.update(
            state="interrupted", code="RNS_INTERRUPTED",
            message="The Worker stopped before the RNS restore started. List checkpoints again.",
        )
    else:
        receipt.update(state="unknown")
    journal.pop("active")
    lifecycle.atomic_json(binding.receipt_path, journal)
    return None


def _settle_receipt(binding: _Binding, operation_id: str, outcome: dict[str, Any]) -> None:
    with file_lock(binding.receipt_path):
        journal = _read_journal(binding)
        if journal.get("active") != operation_id:
            raise _RnsError("RNS restore receipt lost its execution ownership", "RNS_ERROR")
        journal["receipts"][operation_id].update(outcome)
        if outcome["state"] not in _PENDING:
            journal.pop("active")
        lifecycle.atomic_json(binding.receipt_path, journal)


def _known_failure(exc: _RnsError | lifecycle.LifecycleError) -> dict[str, Any]:
    return {"state": "failed", "code": exc.code, "message": str(exc)}


def _execute_restore(
    request: AgentRequest,
    binding: _Binding,
    operation_id: str,
    selection: _Selection,
    backend: Any,
    is_busy: Callable[[str], bool],
) -> None:
    native_started = False
    sid = binding.session_id
    try:
        with lifecycle.resource_lock("project", binding.project_id), lifecycle.resource_lock("session", sid):
            if _resolve_binding(request) != binding:
                raise _RnsError("The RNS session workspace changed", "STALE_HISTORY")
            lifecycle.assert_runtime_owner(sid)
            if is_busy(sid):
                raise _RnsError("Stop or finish the active session before restoring files", "SESSION_BUSY")

            params = _plugin_params(binding)
            history = _plugin_call(backend.list_checkpoints, params, sid)
            if history.get("pending_restore") or history.get("pending_external_restore"):
                raise _RnsError("An unfinished AgentNS restore must be resolved first", "RESTORE_PENDING")
            if history.get("snapshot") != selection.snapshot or not any(
                row.get("k") == selection.k and row.get("event_id") == selection.event_id
                for row in history.get("turns", ())
            ):
                raise _RnsError("RNS checkpoint history changed. List checkpoints again", "STALE_HISTORY")

            if is_busy(sid):
                raise _RnsError("Stop or finish the active session before restoring files", "SESSION_BUSY")
            _settle_receipt(binding, operation_id, {"state": "running"})
            native_started = True
            result = _plugin_call(backend.restore_checkpoint, {**params, **asdict(selection)}, sid)
            if result.get("k") != selection.k or result.get("event_id") != selection.event_id:
                raise ValueError("AgentNS returned a different restore target")
            outcome = {"state": "completed", "result": result}
    except (_RnsError, lifecycle.LifecycleError) as exc:
        outcome = (
            {"state": "unknown"}
            if native_started and exc.code not in _REJECTED_BY_NATIVE
            else _known_failure(exc)
        )
    except Exception as exc:
        logger.warning("AgentNS restore failed (%s)", type(exc).__name__)
        outcome = (
            {"state": "unknown"}
            if native_started
            else _known_failure(_RnsError("AgentNS restore could not start", "RNS_ERROR"))
        )
    _settle_receipt(binding, operation_id, outcome)


async def _run_restore(
    request: AgentRequest,
    binding: _Binding,
    operation_id: str,
    selection: _Selection,
    backend: Any,
    runtime: Any,
    is_busy: Callable[[str], bool],
) -> None:
    submitted = False
    try:
        async with runtime.request(str(binding.workspace), binding.session_id, None):
            runtime.suppress_checkpoint()
            if is_busy(binding.session_id):
                raise _RnsError("Stop or finish the active session before restoring files", "SESSION_BUSY")
            # Cancellation of a client request or Worker task cannot stop a
            # native call in a thread. Keep the turn gate and lease until it ends.
            future = asyncio.get_running_loop().run_in_executor(
                None, contextvars.copy_context().run,
                _execute_restore, request, binding, operation_id, selection, backend, is_busy,
            )
            submitted = True
            await _finish_submitted(future)
    except Exception as exc:
        if submitted:
            raise
        if not isinstance(exc, (_RnsError, lifecycle.LifecycleError)):
            logger.warning("AgentNS could not obtain the turn gate (%s)", type(exc).__name__)
            exc = _RnsError("AgentNS restore could not start", "RNS_ERROR")
        await asyncio.to_thread(_settle_receipt, binding, operation_id, _known_failure(exc))


async def _finish_submitted(future: asyncio.Future[Any]) -> Any:
    while not future.done():
        try:
            await asyncio.shield(future)
        except asyncio.CancelledError:
            continue
    return future.result()


def _note_restore_done(task: asyncio.Task[None], lease: AbstractContextManager[None]) -> None:
    lease.__exit__(None, None, None)
    _restore_tasks.discard(task)
    if not task.cancelled():
        exc = task.exception()
        if exc is not None:
            logger.warning("AgentNS restore task did not settle (%s)", type(exc).__name__)


def _admit_restore(
    request: AgentRequest, binding: _Binding, request_id: str, selection: _Selection, busy: bool,
) -> tuple[str, tuple[Any, Any, AbstractContextManager[None]] | None]:
    with file_lock(binding.receipt_path):
        if _resolve_binding(request) != binding:
            raise _RnsError("The RNS session workspace changed", "STALE_HISTORY")
        journal = _read_journal(binding)
        active = _active_restore(binding, journal)
        for operation_id, receipt in journal["receipts"].items():
            if receipt["scope"]["user_id"] == binding.user_id and receipt["request_id"] == request_id:
                if receipt["scope"] != binding.scope or receipt["selection"] != asdict(selection):
                    raise _RnsError("RNS request ID is already bound to a different checkpoint")
                return operation_id, None
        if active is not None:
            raise _RnsError("An RNS restore is still running for this session", "RESTORE_PENDING")
        if busy:
            raise _RnsError("Stop or finish the active session before restoring files", "SESSION_BUSY")
        backend, runtime = _load_backend()
        lease = _attempt_lock(binding)
        try:
            lease.__enter__()
        except BlockingIOError as exc:
            raise _RnsError("An RNS restore is still settling for this session", "RESTORE_PENDING") from exc
        operation_id = uuid4().hex
        try:
            journal["receipts"][operation_id] = {
                "state": "queued", "scope": binding.scope, "request_id": request_id, "selection": asdict(selection),
            }
            journal["active"] = operation_id
            lifecycle.atomic_json(binding.receipt_path, journal)
        except BaseException:
            lease.__exit__(None, None, None)
            raise
        return operation_id, (backend, runtime, lease)


async def _start_restore(
    request: AgentRequest, binding: _Binding, request_id: str, selection: _Selection, is_busy: Callable[[str], bool],
) -> str:
    admission = asyncio.get_running_loop().run_in_executor(
        None, contextvars.copy_context().run,
        _admit_restore, request, binding, request_id, selection, is_busy(binding.session_id),
    )
    try:
        operation_id, admitted = await asyncio.shield(admission)
    except asyncio.CancelledError:
        _, admitted = await _finish_submitted(admission)
        if admitted is not None:
            admitted[2].__exit__(None, None, None)
        raise
    if admitted is not None:
        backend, runtime, lease = admitted
        task = asyncio.create_task(
            _run_restore(request, binding, operation_id, selection, backend, runtime, is_busy),
            name="rns-file-restore",
        )
        _restore_tasks.add(task)
        task.add_done_callback(lambda done: _note_restore_done(done, lease))
    return operation_id


def _read_restore(binding: _Binding, operation_id: str) -> dict[str, Any]:
    with file_lock(binding.receipt_path):
        journal = _read_journal(binding)
        receipt = journal["receipts"].get(operation_id)
        if receipt is None or receipt["scope"] != binding.scope:
            raise _RnsError("RNS operation is unavailable. List checkpoints again", "NOT_FOUND")
        _active_restore(binding, journal)
        state = receipt["state"]
        if state in _PENDING:
            return {"state": "pending"}
        if state == "completed":
            return {**receipt["result"], "state": "completed"}
        if state in {"failed", "interrupted"}:
            return {"state": state, "message": receipt["message"], "code": receipt["code"]}
        raise _RnsError("RNS restore outcome is unknown. List checkpoints again", "RNS_OUTCOME_UNKNOWN")


def _list(binding: _Binding) -> dict[str, Any]:
    with file_lock(binding.receipt_path):
        journal = _read_journal(binding)
        active = _active_restore(binding, journal)
        if active is not None:
            if journal["receipts"][active]["scope"] != binding.scope:
                raise _RnsError("An RNS restore is still running for this session", "RESTORE_PENDING")
            return {"active_restore_id": active, "turns": [], "total": 0, "snapshot": ""}
        scope = binding.scope
        last_restore_id = next(
            (op_id for op_id, receipt in reversed(journal["receipts"].items()) if receipt["scope"] == scope),
            None,
        )
    backend, _ = _load_backend()
    history = _plugin_call(backend.list_checkpoints, _plugin_params(binding), binding.session_id)
    if last_restore_id is not None:
        history = {**history, "last_restore_id": last_restore_id}
    return history


def _response(request: AgentRequest, payload: dict[str, Any]) -> AgentResponse:
    return AgentResponse(
        request_id=request.request_id,
        channel_id=request.channel_id,
        ok=True,
        payload={**payload, "rns_protocol": 1},
        metadata=request.metadata,
    )


async def handle_rns_control(
    request: AgentRequest,
    *,
    is_busy: Callable[[str], bool],
) -> AgentResponse:
    """List Session checkpoints or start and poll a confirmed file restore."""
    try:
        method = getattr(request.req_method, "value", request.req_method)
        params = request.params
        if not isinstance(params, dict) or method not in ("rns.list", "rns.restore", "rns.status"):
            raise _RnsError("Invalid RNS control request")
        if request.is_stream:
            raise _RnsError("RNS requests are unary")
        if not resolve_rns_enabled():
            raise _RnsError("AgentNS file rollback is disabled", "RNS_UNAVAILABLE")
        binding = await asyncio.to_thread(_resolve_binding, request)
        if method == "rns.status":
            operation_id = params.get("operation_id")
            if not isinstance(operation_id, str) or not _OPERATION_ID.fullmatch(operation_id):
                raise _RnsError("A valid RNS operation ID is required")
            result = await asyncio.to_thread(_read_restore, binding, operation_id)
            return _response(request, {**result, "operation_id": operation_id})
        if method == "rns.list":
            return _response(request, await asyncio.to_thread(_list, binding))

        request_id = params.get("request_id")
        if not _is_bounded_string(request_id, 256):
            raise _RnsError("A client-generated RNS request ID is required")
        selection = _read_selection(params)
        operation_id = await asyncio.shield(_start_restore(request, binding, request_id, selection, is_busy))
        return _response(request, {"state": "pending", "operation_id": operation_id})
    except (_RnsError, lifecycle.LifecycleError) as exc:
        return build_error_response(request, str(exc), code=exc.code, extra={"rns_protocol": 1})
    except Exception as exc:
        logger.warning("AgentNS control request failed (%s)", type(exc).__name__)
        return build_error_response(
            request, "AgentNS file rollback failed", code="RNS_ERROR", extra={"rns_protocol": 1},
        )
