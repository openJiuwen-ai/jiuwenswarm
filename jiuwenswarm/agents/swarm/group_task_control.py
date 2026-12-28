"""Card-level execution control (stop / resume / retry) for SwarmChat."""

from __future__ import annotations

import asyncio
import logging
from weakref import WeakValueDictionary

from openjiuwen.agent_teams.context import reset_session_id, set_session_id
from openjiuwen.agent_teams.tools.team import TeamBackend

from jiuwenswarm.common.i18n import resolved_runtime_language
from jiuwenswarm.server.runtime.group_execution import GroupExecutions, TERMINAL, public_execution
from jiuwenswarm.server.runtime.group_service import GroupError, group_lock, resolve_group_backend

logger = logging.getLogger(__name__)

VALID_ACTIONS = frozenset({"stop", "resume", "retry"})
STOPPABLE_STATUSES = frozenset({"pending", "queued", "running", "planning", "in_progress", "in_review"})
RESUMABLE_STATUSES = frozenset({"paused", "stopped"})
RETRYABLE_STATUSES = frozenset({"failed", "timed_out", "interrupted"})

_CONTROL_LOCKS: WeakValueDictionary[tuple[str, str], asyncio.Lock] = WeakValueDictionary()
_PENDING_STOP_TASKS: dict[str, asyncio.Task] = {}
_STOP_RPC_WAIT_SECONDS = 10.0


def _control_lock(group_id: str, execution_id: str) -> asyncio.Lock:
    key = (group_id, execution_id)
    lock = _CONTROL_LOCKS.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _CONTROL_LOCKS[key] = lock
    return lock


def _is_external_group_member(group: dict, member_name: str | None) -> bool:
    if not member_name:
        return False
    compiled = (group.get("compiled") or {}).get(member_name, {}).get("member", {})
    return compiled.get("external_cli") is not None


def _validate_target_action(status: str, action: str) -> bool:
    """Validate card transition; returns True when the action is already satisfied (idempotent no-op)."""
    if status in {"completed", "cancelled"}:
        raise GroupError("CONFLICT", f"cannot {action} a {status} execution")
    if action == "stop":
        if status in {"paused", "pausing"}:
            return True
        if status not in STOPPABLE_STATUSES:
            raise GroupError("CONFLICT", f"cannot stop execution from status '{status}'")
        return False
    if action == "resume":
        if status == "pausing":
            raise GroupError("CONFLICT", "execution is still pausing; wait for stop to finish")
        if status not in RESUMABLE_STATUSES:
            raise GroupError("CONFLICT", f"cannot resume execution from status '{status}'")
        return False
    if action == "retry":
        if status not in RETRYABLE_STATUSES:
            raise GroupError("CONFLICT", f"cannot retry execution from status '{status}'")
        return False
    raise GroupError("BAD_REQUEST", "action must be stop, resume or retry")


async def _ensure_private_worker_running(
    group: dict,
    record: dict,
    *,
    reopen_status: str = "running",
    restore_paused_subtasks: bool = False,
    reset_failed_subtasks: bool = False,
    restart_query: str | None = None,
) -> tuple[dict, bool]:
    from jiuwenswarm.agents.harness.team import get_team_manager
    from jiuwenswarm.agents.swarm.group_chat import (
        _execution_workers,
        _private_run_tools,
        _session_tails,
    )

    group_id = group["group_id"]
    execution_id = record["execution_id"]
    store = GroupExecutions(group_id)
    reopening = (
        record.get("status") in TERMINAL
        or record.get("status") == "paused"
        or restore_paused_subtasks
        or reset_failed_subtasks
    )
    updated = record
    if reopening:
        updated = await store.reopen(
            execution_id,
            status=reopen_status,
            phase="executing",
            clear_error=True,
            restore_paused_subtasks=restore_paused_subtasks,
            reset_failed_subtasks=reset_failed_subtasks,
        )

    worker = _execution_workers.get(execution_id)
    if not reopening and worker is not None and not worker.done():
        return updated, False

    tool = _private_run_tools.get(execution_id)
    child_session = updated.get("team_session_id")
    if tool is not None and child_session:
        manager = get_team_manager(group["channel_id"])
        # Wait in the scheduled worker, outside the adjustment lock needed by queued runs.
        previous = _session_tails.get(child_session)
        if previous is None or previous.done():
            previous = manager.get_stream_task(child_session)
        after = previous if previous is not None and not previous.done() else None
        tool.schedule_background_run(updated, manager, after=after, query=restart_query)
        return updated, True
    return updated, False


async def _control_agent_execution(group: dict, record: dict, *, action: str) -> dict:
    member_name = record.get("member_name")
    if _is_external_group_member(group, member_name) or record.get("controllable") is False:
        raise GroupError("UNSUPPORTED_RUNTIME", "external third-party agent does not support task control")

    status = str(record.get("status") or "")
    if _validate_target_action(status, action):
        return public_execution(record)

    group_id = group["group_id"]
    store = GroupExecutions(group_id)
    backend = await resolve_group_backend(group)
    if backend is None:
        raise GroupError("GROUP_BUSY", "group runtime is not ready")

    return await _control_member_round(store, record, backend, action=action)


def _member_query(record: dict, action: str) -> str:
    execution_id = record["execution_id"]
    task = record.get("task", "")
    if resolved_runtime_language() == "cn":
        instruction = "用户要求重试失败或中断的群任务" if action == "retry" else "用户已恢复群任务"
        return (
            f"{instruction} (execution_id={execution_id})。原任务：{task}\n"
            "请在原卡片上完成任务，通过 group_send_message 携带此 execution_id 交付最终结果。"
        )
    instruction = "The user resumed your group task"
    if action == "retry":
        instruction = "The user requested a retry of your group task"
    return (
        f"{instruction} (execution_id={execution_id}). Original task: {task}\n"
        "Complete the original card and deliver the final result via group_send_message with this execution_id."
    )


async def _control_member_round(store: GroupExecutions, record: dict, backend: TeamBackend, *, action: str) -> dict:
    """Publish the transition before the member can run its exit or entry callbacks."""
    execution_id = record["execution_id"]
    member_name = record["member_name"]
    paused = action == "stop"
    # Older team backends must not leave a card paused without a way to resume it.
    failure = "failed to pause member" if paused else "failed to resume member"
    can_resume = callable(getattr(backend, "resume_member", None))
    can_pause = callable(getattr(backend, "pause_member", None))
    legacy_retry = action == "retry" and not can_resume
    if legacy_retry:
        send = getattr(getattr(backend, "message_manager", None), "send_message", None)
        if not callable(send):
            raise GroupError("UNSUPPORTED_RUNTIME", "cannot deliver retry instruction")
    elif not can_resume or (paused and not can_pause):
        raise GroupError("UNSUPPORTED_RUNTIME", failure)
    if paused:
        updated = await store.update(
            execution_id,
            expected_status=record["status"],
            expected_control_epoch=record.get("control_epoch", 0),
            status="paused",
            phase="paused",
        )
        if updated["status"] != "paused":
            raise GroupError("CONFLICT", f"cannot stop execution from status '{updated['status']}'")
    else:
        updated = await store.reopen(execution_id, expected_status=record["status"])

    token = set_session_id(store.group_id)
    try:
        if legacy_retry:
            try:
                sent = await send(content=_member_query(record, action), to_member_name=member_name)
            except Exception as exc:
                raise GroupError("GROUP_BUSY", "could not deliver retry instruction") from exc
            if not sent:
                raise GroupError("GROUP_BUSY", "could not deliver retry instruction")
            return public_execution(store.get(execution_id))
        if paused:
            result = await backend.pause_member(member_name, reason="user_paused")
        else:
            # Native member input starts an idle round and resumes a paused one.
            result = await backend.resume_member(member_name, query=_member_query(record, action))
        if not result.ok:
            code = "UNSUPPORTED_RUNTIME" if "unsupported_runtime" in result.reason else "CONFLICT"
            raise GroupError(code, result.reason or failure)
    except (Exception, asyncio.CancelledError):
        await store.update(
            execution_id,
            expected_status=updated["status"],
            expected_control_epoch=updated.get("control_epoch", 0),
            status=record["status"],
            phase=record["phase"],
            result=record["result"],
            attachments=record["attachments"],
            owner=record["owner"],
            error_code=record.get("error_code"),
            cancellation_reason=record.get("cancellation_reason"),
        )
        raise
    finally:
        reset_session_id(token)
    return public_execution(store.get(execution_id))


async def _start_team_stop(
    group: dict,
    record: dict,
    *,
    lock_key: str,
) -> tuple[dict, asyncio.Task | None]:
    from openjiuwen.core.runner import Runner
    from jiuwenswarm.agents.swarm.group_chat import _execution_workers

    group_id = group["group_id"]
    execution_id = record["execution_id"]
    store = GroupExecutions(group_id)

    if record.get("controllable") is False or _is_external_group_member(group, record.get("member_name")):
        raise GroupError("UNSUPPORTED_RUNTIME", "external third-party agent does not support task control")
    if record.get("error_code") == "EXECUTION_OWNER_LOST":
        raise GroupError("GROUP_BUSY", "private team runtime was lost after restart; start a new task")

    status = str(record.get("status") or "")
    if _validate_target_action(status, "stop"):
        return public_execution(record), None

    child_session = record.get("team_session_id")
    team_id = record.get("team_id")

    # Broadcast 'pausing' + bump control_epoch BEFORE pausing the team stream so the
    # UI shows "Stopping..." (not a premature disabled "Resume") and the exiting
    # background worker never overwrites the card to failed.
    pausing_record = await store.reopen(
        execution_id,
        status="pausing",
        phase="pausing",
        clear_error=False,
        pause_subtasks=True,
    )
    stop_epoch = int(pausing_record.get("control_epoch") or 0)

    async def _finish_team_stop() -> dict:
        paused: bool | None = True
        pause_error: Exception | None = None
        if child_session and team_id:
            try:
                paused = await Runner.pause_agent_team(team_name=team_id, session_id=child_session)
            except Exception as exc:
                pause_error = exc
                paused = False
        if paused is False:
            async with _control_lock(group_id, execution_id):
                async with group_lock(f"group-adjust-{lock_key}"):
                    cur = store.get(execution_id)
                    if int(cur.get("control_epoch") or 0) == stop_epoch and cur.get("status") == "pausing":
                        # The previous worker can no longer publish. Let the user retry
                        # explicitly instead of leaving a running card without an owner.
                        await store.reopen(
                            execution_id,
                            expected_status="pausing",
                            status="interrupted",
                            phase="interrupted",
                            clear_error=False,
                            restore_paused_subtasks=True,
                        )
            if pause_error is not None:
                raise GroupError("GROUP_BUSY", f"private team could not be paused: {pause_error}") from pause_error
            raise GroupError("GROUP_BUSY", "private team could not be paused")

        # Wait for the exiting background worker to wind down before settling to 'paused'
        # so an immediate subsequent 'resume' always spawns a fresh worker cleanly.
        worker = _execution_workers.get(execution_id)
        if worker is not None and not worker.done():
            await asyncio.wait({worker}, timeout=5.0)

        async with _control_lock(group_id, execution_id):
            async with group_lock(f"group-adjust-{lock_key}"):
                cur = store.get(execution_id)
                if int(cur.get("control_epoch") or 0) == stop_epoch and cur.get("status") == "pausing":
                    return await store.update(
                        execution_id, expected_status="pausing", expected_control_epoch=stop_epoch,
                        status="paused", phase="paused",
                    )
                return cur

    stop_task = asyncio.create_task(_finish_team_stop(), name=f"group-stop-{execution_id}")
    _PENDING_STOP_TASKS[execution_id] = stop_task

    def _cleanup_stop_task(task: asyncio.Task) -> None:
        if _PENDING_STOP_TASKS.get(execution_id) is task:
            _PENDING_STOP_TASKS.pop(execution_id, None)
        if not task.cancelled():
            exc = task.exception()
            if exc is not None:
                logger.warning("background team stop failed for %s: %s", execution_id, exc)

    stop_task.add_done_callback(_cleanup_stop_task)
    return public_execution(pausing_record), stop_task


async def _control_team_execution(group: dict, record: dict, *, action: str) -> dict:
    from openjiuwen.core.runner import Runner

    if record.get("controllable") is False or _is_external_group_member(group, record.get("member_name")):
        raise GroupError("UNSUPPORTED_RUNTIME", "external third-party agent does not support task control")
    if record.get("error_code") == "EXECUTION_OWNER_LOST":
        raise GroupError("GROUP_BUSY", "private team runtime was lost after restart; start a new task")

    status = str(record.get("status") or "")
    if _validate_target_action(status, action):
        return public_execution(record)

    child_session = record.get("team_session_id")
    team_id = record.get("team_id")

    if action == "resume":
        resume_query = (
            "The user resumed this expert-team execution. Inspect the existing task board and teammate statuses, "
            "continue coordinating your teammates to complete the remaining board tasks (do not take over their "
            "work directly or cancel active/pending teammate tasks unless genuinely obsolete), and once the team "
            "finishes, submit the final deliverable with complete_team_run."
        )
        updated, started_new = await _ensure_private_worker_running(
            group,
            record,
            restore_paused_subtasks=True,
            restart_query=resume_query,
        )
        if not started_new and child_session and team_id:
            from openjiuwen.agent_teams.interaction.payload import GodViewMessage

            await Runner.interact_agent_team(
                GodViewMessage(body=resume_query),
                team_name=team_id,
                session_id=child_session,
            )
        return public_execution(updated)

    # action == "retry"
    retry_query = (
        f"The user requested a retry of this failed/interrupted task:\n{record.get('task', '')}\n\n"
        "Inspect any existing progress and task board, coordinate your teammates to finish the remaining "
        "tasks (do not cancel valid teammate tasks unnecessarily), and submit the final deliverable with "
        "complete_team_run."
    )
    updated, started_new = await _ensure_private_worker_running(
        group,
        record,
        reset_failed_subtasks=True,
        restart_query=retry_query,
    )
    if not started_new and child_session and team_id:
        from openjiuwen.agent_teams.interaction.payload import GodViewMessage

        await Runner.interact_agent_team(
            GodViewMessage(body=retry_query),
            team_name=team_id,
            session_id=child_session,
        )
    return public_execution(updated)


async def control_execution_task(
    group: dict,
    *,
    execution_id: str,
    action: str,
) -> dict:
    """Validate and execute card-level stop / resume / retry for one SwarmChat execution card."""
    if not isinstance(execution_id, str) or not execution_id.strip():
        raise GroupError("BAD_REQUEST", "execution_id must be nonempty text")
    if not isinstance(action, str) or action not in VALID_ACTIONS:
        raise GroupError("BAD_REQUEST", "action must be stop, resume or retry")

    group_id = group["group_id"]
    pending_stop_task: asyncio.Task | None = None
    pausing_snapshot: dict | None = None
    async with _control_lock(group_id, execution_id):
        store = GroupExecutions(group_id)
        record = store.get(execution_id)
        kind = record.get("execution_kind")
        if kind == "organization":
            raise GroupError("UNSUPPORTED_RUNTIME", "organization task control is deferred to phase 2")
        if kind == "agent":
            return await _control_agent_execution(group, record, action=action)
        if kind == "team":
            lock_key = record.get("private_team_key") or record.get("run_key") or execution_id
            async with group_lock(f"group-adjust-{lock_key}"):
                record = store.get(execution_id)
                if action == "stop":
                    pausing_snapshot, pending_stop_task = await _start_team_stop(
                        group,
                        record,
                        lock_key=lock_key,
                    )
                else:
                    return await _control_team_execution(group, record, action=action)
        else:
            raise GroupError("UNSUPPORTED_RUNTIME", f"unsupported execution_kind: {kind}")

    if pending_stop_task is None:
        return pausing_snapshot  # type: ignore[return-value]

    # Wait briefly outside locks so fast pauses return 'paused' directly, while slow
    # pauses (e.g. an in-flight shell tool) return 'pausing' before the 30s RPC timeout
    # and settle to 'paused' via WebSocket once the background task completes.
    done, _ = await asyncio.wait({pending_stop_task}, timeout=_STOP_RPC_WAIT_SECONDS)
    if pending_stop_task in done:
        return public_execution(pending_stop_task.result())
    return public_execution(GroupExecutions(group_id).get(execution_id))
