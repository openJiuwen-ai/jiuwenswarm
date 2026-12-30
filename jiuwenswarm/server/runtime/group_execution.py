"""Durable group execution cards; core remains the task scheduler."""

from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import logging
import time
import uuid

from openjiuwen.agent_teams.team_workspace.frontmatter import atomic_write

from jiuwenswarm.server.runtime.group_service import GroupError, group_lock, group_path, read_group
from jiuwenswarm.server.runtime.session import lifecycle
from jiuwenswarm.server.runtime import group_files

logger = logging.getLogger(__name__)
TERMINAL = frozenset({"completed", "failed", "cancelled", "interrupted", "timed_out"})
_IN_FLIGHT_SUBTASK_STATUSES = frozenset({"pending", "queued", "running", "planning", "in_progress", "in_review"})
_PUBLICATION_BLOCKED = TERMINAL | {"paused", "pausing"}


def _discard_staged_result(record: dict) -> None:
    if record["phase"] == "publishing":
        record.update(result=None, attachments=[])
        record.pop("attachments_published_at", None)


def _interrupt_active_subtasks(record: dict) -> None:
    """Mark in-flight subtasks as interrupted when their owning worker dies."""
    tasks = record.get("tasks")
    if not isinstance(tasks, dict) or not tasks:
        return
    details = record.get("task_details")
    updated_tasks = dict(tasks)
    updated_details = copy.deepcopy(details) if isinstance(details, dict) else {}
    for tid, status in tasks.items():
        if str(status) in _IN_FLIGHT_SUBTASK_STATUSES:
            updated_tasks[tid] = "interrupted"
            if tid in updated_details and isinstance(updated_details[tid], dict):
                updated_details[tid]["status"] = "interrupted"
    record["tasks"] = updated_tasks
    if isinstance(details, dict):
        record["task_details"] = updated_details


def _organization_owner_lost(record: dict) -> bool:
    """An organization card interrupted only because its writer process did not match.

    That check does not mean the organization failed. A later progress write
    replaces it. A completed or failed card stays terminal.
    """
    return (
        record.get("execution_kind") == "organization"
        and record.get("status") == "interrupted"
        and (
            record.get("phase") == "owner_lost"
            or record.get("error_code") == "EXECUTION_OWNER_LOST"
        )
    )


class GroupExecutions:
    def __init__(self, group_id: str):
        self.group_id = group_id
        self.path = group_path(group_id).with_name("executions.json")

    def read(self) -> dict:
        if not self.path.is_file():
            return {}
        try:
            records = json.loads(self.path.read_text(encoding="utf-8"))
        except (ValueError, OSError) as exc:
            raise GroupError("GROUP_CORRUPT", "invalid execution state") from exc
        if not isinstance(records, dict):
            raise GroupError("GROUP_CORRUPT", "invalid execution state")
        for record in records.values():
            record.pop("result_source", None)
            if "definition_id" in record:
                record.setdefault("id", record.pop("definition_id"))
            if "member_kind" in record:
                record["member_kind"] = {"expert": "agent_template", "expert_team": "agent_group"}.get(
                    record["member_kind"], record["member_kind"]
                )
            record.setdefault("reply_id", record["execution_id"])
            if record["execution_kind"] == "team" and not record.get("run_key") and not record.get("team_id"):
                record["execution_kind"] = "agent"
            record.setdefault("presentation", "card")
        return records

    def get(self, execution_id: str) -> dict:
        if not isinstance(execution_id, str) or not execution_id:
            raise GroupError("BAD_REQUEST", "execution_id must be nonempty text")
        record = self.read().get(execution_id)
        if record is None:
            raise GroupError("NOT_FOUND", "execution not found")
        return copy.deepcopy(record)

    def active(self, member_name: str | None) -> dict | None:
        """Return the member's own unfinished execution, if any.

        A member works on one execution of its own at a time. Background
        private-team runs are excluded: a proxy may run several concurrently
        (see ``background_runs``) while staying free for its own work.
        """
        for record in self.read().values():
            # An organization card has no member slot. It must not block a proxy
            # or be treated as the outer group leader's active execution.
            if record.get("execution_kind") == "organization" or record.get("background"):
                continue
            if record.get("member_name") == member_name and record["status"] not in TERMINAL:
                return copy.deepcopy(record)
        return None

    def background_runs(self, member_name: str) -> list[dict]:
        """Return the member's unfinished private-team runs, oldest first."""
        records = []
        for record in self.read().values():
            if not record.get("background") or record.get("member_name") != member_name:
                continue
            if record["status"] not in TERMINAL:
                records.append(record)
        records.sort(key=lambda item: (item["created_at"], item["execution_id"]))
        return copy.deepcopy(records)

    async def cancel_for_member(self, member_name: str, *, phase: str = "member_removed") -> list[dict]:
        """Cancel unfinished executions owned by a removed member and publish card updates."""
        changed: list[dict] = []
        async with group_lock(self.group_id):
            records = self.read()
            now = time.time()
            for record in records.values():
                if record.get("execution_kind") == "organization":
                    continue
                if record.get("member_name") != member_name or record.get("status") in TERMINAL:
                    continue
                record.update(status="cancelled", phase=phase, updated_at=now)
                record["revision"] = int(record.get("revision", 0)) + 1
                changed.append(copy.deepcopy(record))
            if changed:
                self.save(records)
        for record in changed:
            await self.publish(record, "updated")
        return changed

    async def upsert_organization_card(
        self,
        execution_id: str,
        *,
        title: str,
        task: str,
        organization_id: str,
        owner_member: str,
        team_id: str,
        root_task_id: str,
        tasks: dict,
        task_details: dict,
        status: str,
        phase: str,
        message_id: str | None = None,
        organization_stage: str | None = None,
        organization_plan_id: str | None = None,
        organization_run_id: str | None = None,
        only_if_missing: bool = False,
    ) -> dict:
        """Write one organization card. Re-entry updates that record and never posts."""
        if not isinstance(execution_id, str) or not execution_id:
            raise GroupError("BAD_REQUEST", "execution_id must be nonempty text")
        title = str(title or "")[:200]
        task = str(task or "")[:20000]
        async with group_lock(self.group_id):
            records = self.read()
            current = records.get(execution_id)
            plan = next((p for p in (read_group(self.group_id) or {}).get("organization_plans", [])
                         if p.get("plan_id") == organization_plan_id), {})
            if plan.get("cleanup_status") or (plan.get("run_id") and plan["run_id"] != organization_run_id):
                return copy.deepcopy(current or {})
            if only_if_missing and current is not None:
                return copy.deepcopy(current)
            if (
                current is not None
                and current["status"] in TERMINAL
                and not _organization_owner_lost(current)
            ):
                return copy.deepcopy(current)
            now = time.time()
            created = current is None
            record = {
                "execution_id": execution_id,
                "reply_id": execution_id,
                "presentation": "card",
                "owner": lifecycle.current_runtime_owner(),
                "delivery_status": "pending",
                "member_kind": "agent_group",
                "id": None,
                "display_name": "",
                "execution_kind": "organization",
                "member_name": None,
                "title": title,
                "task": task,
                "status": status,
                "phase": phase,
                "organization_stage": organization_stage,
                "organization_plan_id": organization_plan_id,
                "organization_run_id": organization_run_id,
                "progress": {
                    "completed": sum(value == "completed" for value in tasks.values()),
                    "total": len(tasks),
                },
                "tasks": tasks,
                "task_details": task_details,
                "team_id": team_id,
                "organization_id": organization_id,
                "owner_member": owner_member,
                "root_task_id": root_task_id,
                "revision": 1 if created else current["revision"] + 1,
                "created_at": now if created else current["created_at"],
                "updated_at": now,
                "result": None,
                "attachments": [],
                "message_id": message_id if message_id is not None else (
                    None if created else current.get("message_id")
                ),
            }
            fields = ("status", "phase", "organization_stage", "tasks", "task_details", "message_id", "title")
            if not created and all(current.get(key) == record[key] for key in fields):
                return copy.deepcopy(current)
            records[execution_id] = record
            self.save(records)
            snapshot = copy.deepcopy(record)
        await self.publish(snapshot, "created" if created else "updated")
        return snapshot

    def save(self, records: dict) -> None:
        with lifecycle.resource_lock("session", self.group_id):
            lifecycle.guard(self.group_id)
            group = read_group(self.group_id)
            if group is None or group["status"] == "deleting":
                raise GroupError("GROUP_BUSY", "group is unavailable")
            atomic_write(self.path, json.dumps(records, ensure_ascii=False))

    async def reconcile(self) -> None:
        """Release orphaned executions without rerunning work or disturbing live owners."""
        from jiuwenswarm.agents.swarm.group_org_recovery import reconcile_group, close_card

        await reconcile_group(self.group_id)
        changed = []
        async with group_lock(self.group_id):
            records = self.read()
            group = read_group(self.group_id) or {}
            plans = {plan["plan_id"]: plan for plan in group.get("organization_plans", [])}
            for record in records.values():
                # Organization progress is written by the run itself. A mismatched
                # writer process must not freeze the card while that run continues.
                if record.get("execution_kind") == "organization":
                    # An early card can outlive a failed startup before the Owner
                    # background exists. Reconcile only its explicit plan binding.
                    plan = plans.get(record.get("organization_plan_id"), {})
                    if record["status"] != "completed" and plan.get("status") in {"failed", "expired"}:
                        status = "interrupted" if plan.get("runtime_interrupted") else "failed"
                        if close_card(record, status):
                            changed.append(copy.deepcopy(record))
                    continue
                if record["status"] in TERMINAL:
                    continue
                owner = record.get("owner")
                if owner is None:
                    from jiuwenswarm.server.runtime.group_service import resolve_group_backend

                    group = read_group(self.group_id)
                    if group is None:
                        return
                    if await resolve_group_backend(group) is not None:
                        continue
                else:
                    try:
                        if lifecycle.runtime_owner_alive(owner):
                            continue
                    except lifecycle.LifecycleError:
                        # Lack of process access is not proof that a worker has died.
                        continue
                record.update(status="interrupted", phase="owner_lost", error_code="EXECUTION_OWNER_LOST")
                _interrupt_active_subtasks(record)
                record["revision"] += 1
                record["updated_at"] = time.time()
                changed.append(copy.deepcopy(record))
            if changed:
                self.save(records)
        for record in changed:
            await self.publish(record, "updated")

    async def fail_pending(self, execution_ids: list[str], phase: str, *, include_accepted=False) -> None:
        """Finish only this request's undelivered work; other members keep running."""
        changed = []
        async with group_lock(self.group_id):
            records = self.read()
            for execution_id in execution_ids:
                record = records.get(execution_id)
                # A background run waiting for its private session is not an undelivered message.
                if record is None or record["status"] != "queued" or record.get("background"):
                    continue
                if record.get("delivery_status") == "accepted" and not include_accepted:
                    continue
                record.update(status="failed", phase=phase, error_code="TASK_NOT_DELIVERED")
                record["revision"] += 1
                record["updated_at"] = time.time()
                changed.append(copy.deepcopy(record))
            if changed:
                self.save(records)
        for record in changed:
            await self.publish(record, "updated")

    async def accept_delivery(self, client_message_id: str) -> None:
        request_key = hashlib.sha256(client_message_id.encode()).hexdigest()
        for record in self.read().values():
            if record.get("request_key") == request_key:
                await self.update(record["execution_id"], delivery_status="accepted")

    async def publish(self, record: dict, action: str) -> None:
        from jiuwenswarm.server.gateway_push.transport import WebSocketGatewayPushTransport

        if record.get("presentation", "card") != "card":
            return
        group = await asyncio.to_thread(read_group, self.group_id)
        if group is None or group["status"] == "deleting":
            return
        payload = {
            "event_type": f"group.execution.{action}",
            "group_id": self.group_id,
            **copy.deepcopy(public_execution(record)),
        }
        try:
            await WebSocketGatewayPushTransport().send_push({
                "request_id": f'{record["execution_id"]}:{record["revision"]}',
                "session_id": self.group_id,
                "channel_id": group["channel_id"],
                "payload": payload,
                "is_complete": False,
            })
        except Exception:
            # The persisted snapshot is authoritative when delivery is unavailable.
            logger.warning("Group execution push failed group=%s", self.group_id, exc_info=True)

    async def create(
        self, members: list[str], task: str, token: str, *, defer_card: bool = False,
        concurrent: bool = False,
    ) -> list[dict]:
        if not isinstance(task, str) or not task.strip():
            raise GroupError("BAD_REQUEST", "task must be nonempty text")
        if len(task) > 20000:
            raise GroupError("BAD_REQUEST", "task exceeds 20000 characters")
        if not isinstance(token, str) or not token.strip():
            raise GroupError("BAD_REQUEST", "client_request_id must be nonempty text")
        if len(token) > 256:
            raise GroupError("BAD_REQUEST", "client_request_id exceeds 256 characters")
        if not isinstance(members, list) or not members:
            raise GroupError("BAD_REQUEST", "task requires member names")
        if any(not isinstance(name, str) for name in members):
            raise GroupError("BAD_REQUEST", "task members must be strings")
        if len(set(members)) != len(members):
            raise GroupError("BAD_REQUEST", "duplicate task member")
        await self.reconcile()
        result = []
        async with group_lock(self.group_id):
            group = read_group(self.group_id)
            if group is None:
                raise GroupError("NOT_FOUND", "group not found")
            roster = {member["member_name"]: member for member in group["members"]}
            records = self.read()
            request_key = hashlib.sha256(token.encode()).hexdigest()
            for record in records.values():
                if record.get("request_key") != request_key:
                    continue
                if record["task"] != task or record["request_members"] != sorted(members):
                    raise GroupError("CONFLICT", "request ID was used for another task or member set")
            for name in members:
                if name not in roster:
                    raise GroupError("BAD_REQUEST", "task target is not a group expert")
                compiled = group["compiled"][name]["member"]
                if compiled.get("external_cli") is not None:
                    raise GroupError("UNSUPPORTED_RUNTIME", "CLI task cards require a runtime lifecycle adapter")
                key = hashlib.sha256(json.dumps([self.group_id, token, name]).encode()).hexdigest()
                existing = records.get(key)
                if existing is not None:
                    if existing["task"] != task:
                        raise GroupError("CONFLICT", "request ID was used for another task")
                    result.append(copy.deepcopy(existing))
                    continue
                # A concurrent private-team run does not occupy the member's own slot.
                if not concurrent and self.active(name) is not None:
                    raise GroupError("MEMBER_BUSY", "member already has an active execution")
                now = time.time()
                record = {
                    "execution_id": key,
                    "reply_id": key,
                    "presentation": "message" if defer_card else "card",
                    "owner": lifecycle.current_runtime_owner(),
                    "delivery_status": "pending",
                    "member_kind": roster[name]["kind"],
                    "id": roster[name]["id"],
                    "display_name": roster[name].get("display_name") or name,
                    "request_key": request_key,
                    "request_members": sorted(members),
                    "execution_kind": "agent",
                    "member_name": name,
                    "title": task[:200],
                    "task": task,
                    "status": "queued",
                    "phase": "queued",
                    "progress": None,
                    "team_id": None,
                    "organization_id": None,
                    "root_task_id": None,
                    "revision": 1,
                    "created_at": now,
                    "updated_at": now,
                    "result": None,
                    "attachments": [],
                    "message_id": None,
                }
                records[key] = record
                result.append(copy.deepcopy(record))
            self.save(records)
        for record in result:
            await self.publish(record, "created")
        return result

    async def begin_task(self, execution_id: str, member_name: str) -> dict:
        """Publish a card only when its owner explicitly starts substantive work."""
        async with group_lock(self.group_id):
            records = self.read()
            record = records.get(execution_id)
            if record is None or record["member_name"] != member_name:
                raise GroupError("NOT_FOUND", "execution not found")
            if record["status"] in TERMINAL:
                raise GroupError("CONFLICT", "execution has ended")
            if record.get("phase") == "publishing":
                raise GroupError("CONFLICT", "result submission has begun")
            if record["presentation"] == "card":
                return copy.deepcopy(record)
            record.update(presentation="card", status="running", phase="executing")
            record["revision"] += 1
            record["updated_at"] = time.time()
            self.save(records)
            result = copy.deepcopy(record)
        await self.publish(result, "created")
        return result

    async def update(
        self,
        execution_id: str,
        *,
        expected_status: str | None = None,
        expected_control_epoch: int | None = None,
        **changes,
    ) -> dict:
        """Apply changes only while the observed status and control generation still match."""
        async with group_lock(self.group_id):
            records = self.read()
            if execution_id not in records:
                raise GroupError("NOT_FOUND", "execution not found")
            record = records[execution_id]
            if record["status"] in TERMINAL:
                return copy.deepcopy(record)
            if expected_status is not None and record["status"] != expected_status:
                return copy.deepcopy(record)
            if expected_control_epoch is not None and record.get("control_epoch", 0) != expected_control_epoch:
                return copy.deepcopy(record)
            if all(record.get(key) == value for key, value in changes.items()):
                return copy.deepcopy(record)
            if changes.get("status") == "paused":
                _discard_staged_result(record)
            if "attachments" in changes and record.get("attachments") != changes["attachments"]:
                record["attachments_published_at"] = time.time()
            record.update(changes)
            record["revision"] += 1
            record["updated_at"] = time.time()
            self.save(records)
            result = copy.deepcopy(record)
        await self.publish(result, "updated")
        return result

    async def reopen(
        self,
        execution_id: str,
        *,
        status: str = "running",
        phase: str = "executing",
        clear_error: bool = True,
        expected_status: str | None = None,
        pause_subtasks: bool = False,
        restore_paused_subtasks: bool = False,
        reset_failed_subtasks: bool = False,
    ) -> dict:
        """Transition a non-completed execution card for card-level stop/resume/retry."""
        async with group_lock(self.group_id):
            records = self.read()
            if execution_id not in records:
                raise GroupError("NOT_FOUND", "execution not found")
            record = records[execution_id]
            if record.get("status") == "completed":
                raise GroupError("CONFLICT", "completed execution cannot be modified")
            if expected_status is not None and record["status"] != expected_status:
                raise GroupError("CONFLICT", f"cannot resume execution from status '{record['status']}'")
            if record["execution_kind"] == "agent" and status == "running" and record["status"] in TERMINAL:
                active = self.active(record["member_name"])
                if active is not None:
                    raise GroupError("MEMBER_BUSY", "member already has an active execution")
                # A retry can run on a different worker after the previous owner exited.
                record["owner"] = lifecycle.current_runtime_owner()
            if pause_subtasks:
                _discard_staged_result(record)
            record["status"] = status
            record["phase"] = phase
            if clear_error:
                record.pop("error_code", None)
                record.pop("cancellation_reason", None)
            tasks = dict(record.get("tasks", {}))
            details = copy.deepcopy(record.get("task_details", {}))
            if tasks and pause_subtasks:
                snapshot = dict(record.get("paused_task_statuses") or {})
                for tid, cur_status in list(tasks.items()):
                    if str(cur_status) in _IN_FLIGHT_SUBTASK_STATUSES:
                        snapshot[tid] = str(cur_status)
                        tasks[tid] = "paused"
                        if tid in details and isinstance(details[tid], dict):
                            details[tid]["status"] = "paused"
                record["paused_task_statuses"] = snapshot
            elif tasks and restore_paused_subtasks:
                snapshot = record.pop("paused_task_statuses", None) or {}
                for tid, cur_status in list(tasks.items()):
                    if str(cur_status) == "paused":
                        restored = str(snapshot.get(tid) or "in_progress")
                        tasks[tid] = restored
                        if tid in details and isinstance(details[tid], dict):
                            details[tid]["status"] = restored
            elif tasks and reset_failed_subtasks:
                record.pop("paused_task_statuses", None)
                for tid, cur_status in list(tasks.items()):
                    if str(cur_status) in {"failed", "interrupted", "timed_out", "paused"}:
                        tasks[tid] = "pending"
                        if tid in details and isinstance(details[tid], dict):
                            details[tid]["status"] = "pending"
            if tasks:
                record["tasks"] = tasks
                if isinstance(record.get("task_details"), dict):
                    record["task_details"] = details
                completed = sum(value == "completed" for value in tasks.values())
                record["progress"] = {"completed": completed, "total": len(tasks)}
            if status == "interrupted":
                _interrupt_active_subtasks(record)
            record["control_epoch"] = int(record.get("control_epoch", 0) or 0) + 1
            record["revision"] = int(record.get("revision", 0) or 0) + 1
            record["updated_at"] = time.time()
            if record["execution_kind"] == "agent" and status == "running":
                record["member_round_started_ms"] = round(record["updated_at"] * 1000)
                record.pop("pause_cancel_pending", None)
            self.save(records)
            result = copy.deepcopy(record)
        await self.publish(result, "updated")
        return result

    async def member_status_changed(self, member_name: str | None, status: str, timestamp: int | None = None) -> None:
        """Ignore events already received by the monitor before the current round was opened."""
        active = self.active(member_name)
        if active is None:
            return
        execution_id = active["execution_id"]
        if status == "cancelled":
            before_resume = isinstance(timestamp, int) and timestamp < active.get("member_round_started_ms", 0)
            if active["status"] == "paused" or before_resume:
                return
        if status in {"failed", "cancelled", "timed_out"}:
            await self.update(
                execution_id,
                expected_status=active["status"],
                expected_control_epoch=active.get("control_epoch", 0),
                status=status,
                phase=status,
            )

    async def finish(
        self, execution_id: str, backend, result: str, attachments: list, *, expected_control_epoch: int | None = None,
    ) -> dict:
        if not isinstance(result, str) or not result.strip():
            raise GroupError("BAD_REQUEST", "result must be nonempty")
        if not isinstance(attachments, list) or any(not isinstance(item, dict) for item in attachments):
            raise GroupError("BAD_REQUEST", "attachments must be JSON objects")
        if expected_control_epoch is None:
            expected_control_epoch = self.get(execution_id).get("control_epoch", 0)
        # Publication has a separate cross-process lock; state updates still use the group lock.
        lock_key = hashlib.sha256(json.dumps([self.group_id, execution_id]).encode()).hexdigest()
        async with group_lock(f"group-result-{lock_key}"):
            record = self.get(execution_id)
            if record["member_name"] != backend.member_name:
                raise GroupError("NOT_FOUND", "execution not found")
            if record["status"] == "completed":
                if (record["result"], record["attachments"]) != (result, attachments):
                    raise GroupError("CONFLICT", "execution already has another result")
                return record
            if record["status"] in _PUBLICATION_BLOCKED:
                raise GroupError("CONFLICT", "execution is no longer active")
            if record["result"] is not None:
                if (record["result"], record["attachments"]) != (result, attachments):
                    raise GroupError("CONFLICT", "execution already has another result")
            await self.update(
                execution_id, expected_status=record["status"], expected_control_epoch=expected_control_epoch,
                phase="publishing", result=result, attachments=attachments,
            )
            async with group_lock(self.group_id):
                records = self.read()
                record = records[execution_id]
                if record["status"] in _PUBLICATION_BLOCKED or record["phase"] != "publishing":
                    raise GroupError("CONFLICT", "execution is no longer active")
                if record.get("control_epoch", 0) != expected_control_epoch:
                    raise GroupError("CONFLICT", "execution control changed before publication")
                if (record["result"], record["attachments"]) != (result, attachments):
                    raise GroupError("CONFLICT", "execution result changed before publication")
                group = read_group(self.group_id)
                if group is None or group["status"] == "deleting":
                    raise GroupError("GROUP_BUSY", "group is unavailable")
                lifecycle.guard(self.group_id)
                posted = await backend.append_group_message(
                    backend.member_name, result, attachments=attachments,
                    client_message_id=f"execution-result-{execution_id}", mentions=[],
                )
                record.update(status="completed", phase="completed", message_id=posted.message.message_id)
                record["revision"] += 1
                record["updated_at"] = time.time()
                self.save(records)
                completed = copy.deepcopy(record)
            await self.publish(completed, "updated")
            return completed

    async def task_event(self, execution_id: str, payload: dict) -> None:
        """Count authoritative core task states, never model-written percentages."""
        event = payload.get("event")
        if payload.get("event_type") != "team.task" or not isinstance(event, dict):
            return
        task_id, status = event.get("task_id"), event.get("status")
        if status is None:
            states = {
                "team.task.created": "pending", "team.task.claimed": "in_progress",
                "team.task.started": "in_progress", "team.task.completed": "completed",
                "team.task.cancelled": "cancelled",
            }
            status = states.get(event.get("type"))
        if not task_id or not status:
            return
        async with group_lock(self.group_id):
            records = self.read()
            if execution_id not in records:
                raise GroupError("NOT_FOUND", "execution not found")
            record = records[execution_id]
            if record.get("execution_kind") == "organization":
                return
            if record["status"] in TERMINAL or record["status"] in {"paused", "pausing"}:
                return
            tasks = dict(record.get("tasks", {}))
            details = copy.deepcopy(record.get("task_details", {}))
            detail = dict(details.get(str(task_id), {}))
            for field in ("task_id", "title", "content", "member_id", "team_id", "type"):
                if field in event:
                    detail[field] = event[field]
            detail["status"] = str(status)
            if tasks.get(str(task_id)) == str(status) and details.get(str(task_id)) == detail:
                return
            tasks[str(task_id)] = str(status)
            details[str(task_id)] = detail
            completed = sum(value == "completed" for value in tasks.values())
            record.update(
                tasks=tasks, task_details=details, phase="executing",
                progress={"completed": completed, "total": len(tasks)},
            )
            record["revision"] += 1
            record["updated_at"] = time.time()
            self.save(records)
            result = copy.deepcopy(record)
        await self.publish(result, "updated")


def member_error_text(detail: str | None) -> str:
    """Group-facing text for a member's failed work, with the cause kept short."""
    detail = " ".join(str(detail or "").split())[:500]
    return f"执行失败：{detail}" if detail else "执行失败，请稍后重试。"


async def post_member_error(backend, member_name: str, detail: str | None, client_message_id: str) -> None:
    """Tell the group, as the member whose work failed, that it failed.

    A failure must never pass silently in the group. Posting is best effort:
    the failure is already recorded, so a posting error is only logged.
    """
    try:
        await backend.append_group_message(
            member_name, member_error_text(detail), client_message_id=client_message_id, mentions=[],
        )
    except Exception:
        logger.warning("Group member error was not posted member=%s", member_name, exc_info=True)


def _external_failure(row) -> dict | None:
    """The ``external_runtime_failed`` payload a CLI member sent the leader, if this is one."""
    if getattr(row, "protocol", None) != "json" or not getattr(row, "content", None):
        return None
    try:
        data = json.loads(row.content)
    except (TypeError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("type") != "external_runtime_failed":
        return None
    return data


async def _post_roster_member_error(session_id: str, group: dict, member_name, detail, client_message_id) -> None:
    from openjiuwen.agent_teams.context import set_session_id, reset_session_id
    from jiuwenswarm.server.runtime.group_service import resolve_group_backend

    if member_name not in {member["member_name"] for member in group["members"]}:
        return
    backend = await resolve_group_backend(group)
    if backend is None:
        return
    token = set_session_id(session_id)
    try:
        await post_member_error(backend, member_name, detail, client_message_id)
    finally:
        reset_session_id(token)


def public_execution(record: dict) -> dict:
    internal_fields = {
        "request_key", "request_members", "run_key", "owner", "private_team_key",
        "participants", "build_team_called", "previous_execution_id", "team_session_id", "background", "result_source",
        "control_epoch", "paused_task_statuses", "pause_cancel_pending", "member_round_started_ms",
    }
    result = {}
    for key, value in record.items():
        if key not in internal_fields:
            result[key] = value
    if result.get("execution_kind") != "organization" and result.get("error_code") == "EXECUTION_OWNER_LOST":
        # Older persisted owner_lost records may still hold stale in-flight subtasks;
        # normalize their projected status and disable controls for lost private teams.
        if isinstance(result.get("tasks"), dict):
            result["tasks"] = copy.deepcopy(result["tasks"])
        if isinstance(result.get("task_details"), dict):
            result["task_details"] = copy.deepcopy(result["task_details"])
        _interrupt_active_subtasks(result)
        if result.get("execution_kind") == "team":
            result["controllable"] = False
    if result.get("execution_kind") == "organization":
        result["controllable"] = False
    else:
        result.setdefault("controllable", True)
    if "attachments" in result:
        result["attachments"] = group_files.apply_file_overrides(result["attachments"], {})
    return result


def hide_group_internal_event(session_id: str, event: dict) -> bool:
    if event.get("event_type") not in {
        "chat.delta", "chat.reasoning", "chat.final", "chat.tool_call", "chat.tool_result",
    }:
        return False
    return group_path(session_id).is_file()


async def project_group_stream_event(session_id: str, event: dict) -> dict | None:
    """Only persisted public conversation messages cross the group chat boundary."""
    if hide_group_internal_event(session_id, event):
        return None
    event_type = event.get("event_type")
    if event_type not in {
        "team.task", "team.message", "team.member", "team.group_message.accepted", "team.error", "team.interact.failed",
    }:
        return event
    group = read_group(session_id)
    if group is None:
        return event
    if event_type == "team.group_message.accepted":
        client_id = event.get("client_message_id") or event.get("message", {}).get("client_message_id")
        if isinstance(client_id, str):
            await GroupExecutions(session_id).accept_delivery(client_id)
        return event
    if event_type in {"team.error", "team.interact.failed"}:
        store = GroupExecutions(session_id)
        await store.fail_pending(
            list(store.read()), "delivery_failed", include_accepted=event_type == "team.error",
        )
        return event
    if event_type == "team.member":
        inner = event.get("event") or {}
        status = inner.get("new_status")
        if inner.get("type") != "team.member.execution_changed":
            return event
        if status not in {"failed", "cancelled", "timed_out"}:
            return event
        await GroupExecutions(session_id).member_status_changed(inner.get("member_id"), status, inner.get("timestamp"))
        if status in {"failed", "timed_out"}:
            # core reports no cause here; the details stay in the server log.
            detail = "处理超时" if status == "timed_out" else "处理消息时出错，详情见服务日志"
            await _post_roster_member_error(
                session_id, group, inner.get("member_id"), detail, f"member-error-{uuid.uuid4().hex}",
            )
        return event
    if event_type == "team.task":
        inner = event.get("event") or {}
        member_name = inner.get("member_id")
        if member_name:
            store = GroupExecutions(session_id)
            active = store.active(member_name)
            if active is not None:
                await store.task_event(active["execution_id"], event)
        return None
    if event_type != "team.message":
        return event
    inner = event.get("event") or {}
    message_id = inner.get("message_id")
    if not message_id:
        return None
    from openjiuwen.agent_teams.context import set_session_id, reset_session_id
    from openjiuwen.agent_teams.group_chat.handler import group_metadata, conversation_message
    from jiuwenswarm.server.runtime.group_service import resolve_group_backend

    backend = await resolve_group_backend(group)
    if backend is None:
        return None
    token = set_session_id(session_id)
    try:
        row = await backend.db.message.get_message(message_id)
        failure = _external_failure(row) if row is not None else None
        if failure is not None:
            reason = (failure.get("reason") or {}).get("message") or failure.get("summary")
            await _post_roster_member_error(
                session_id, group, failure.get("member_name"), reason,
                f"member-error-{failure.get('failure_id') or message_id}",
            )
            return None
        if row is None or not group_metadata(row):
            return None
        message = conversation_message(row, session_id).model_dump(mode="json")
        from jiuwenswarm.server.runtime.group_reply import correlate_public_reply

        message["attachments"] = group_files.apply_file_overrides(
            message.get("attachments", []), group.get("file_overrides") or {},
            group_files.attachment_record_time(message),
        )
        correlation = correlate_public_reply(session_id, message)
        return {
            "event_type": "group.message", "group_id": session_id,
            "message": message, **correlation,
        }
    finally:
        reset_session_id(token)


async def project_organization_progress(session_id: str, root_team_id: str, progress: dict) -> None:
    """Project core organization milestones without fabricating a scheduler or percentage."""
    group = read_group(session_id)
    if group is None or group["team_name"] != root_team_id:
        return
    root_task_id = progress.get("root_task_id")
    phase = progress.get("phase")
    if not isinstance(root_task_id, str) or not isinstance(phase, str):
        return
    key = hashlib.sha256(json.dumps([session_id, "organization", root_team_id, root_task_id]).encode()).hexdigest()
    store = GroupExecutions(session_id)
    created = False
    async with group_lock(session_id):
        records = store.read()
        if key not in records:
            now = time.time()
            records[key] = {
                "execution_id": key, "execution_kind": "organization", "member_name": None,
                "presentation": "card", "owner": lifecycle.current_runtime_owner(),
                "team_id": root_team_id, "root_task_id": root_task_id,
                "organization_id": progress.get("organization_id"),
                "title": progress.get("title") or "Organization task", "task": None,
                "status": "queued" if phase == "queued" else "running", "phase": phase, "progress": None,
                "revision": 1, "created_at": now, "updated_at": now,
                "result": None, "attachments": [], "message_id": None,
            }
            store.save(records)
            created = True
        record = copy.deepcopy(records[key])
    if created:
        await store.publish(record, "created")
    if phase == "queued" and not created:
        return
    status = "running"
    if phase == "queued":
        status = "queued"
    elif phase in {"summary_completed", "root_completed"}:
        status = "completed"
    elif phase == "failed":
        status = "failed"
    await store.update(key, status=status, phase=phase)
