# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Capture completed JEV tasks and optimize their shared consultation policy."""

from __future__ import annotations

import asyncio
from collections import deque
from contextvars import Context, ContextVar, Token
from dataclasses import dataclass
import json
import logging
from pathlib import Path
import re
from typing import TYPE_CHECKING, Any

from openjiuwen.core.single_agent.rail.base import AgentCallbackContext, RunKind
from openjiuwen.harness.moa.integration import MoAProposalOwner
from openjiuwen.harness.moa.state import active_moa_work_binding, get_moa_snapshot
from openjiuwen.harness.rails.base import DeepAgentRail

from jiuwenswarm.agents.harness.common.rails.permissions.reviewer_redaction import redact_reviewer_value
from jiuwenswarm.server.runtime.moa_policy import (
    SKILL_NAME,
    ConsultationPolicyStore,
    is_legacy_policy_directory,
)

if TYPE_CHECKING:
    from openjiuwen.core.foundation.llm.model import Model
    from openjiuwen.core.session.agent import Session
    from openjiuwen.harness.moa.integration import _WorkBinding

logger = logging.getLogger(__name__)
_MAX_TRAJECTORY_BYTES = 256_000
_MAX_PENDING_TASKS = 64
_PRIVATE_MARKUP = re.compile(
    r"(?is)<(?:think|thinking|reasoning|analysis)>.*?(?:</(?:think|thinking|reasoning|analysis)>|\Z)"
)
_PRIVATE_KEYS = {"analysis", "reasoning", "reasoning_content", "internal_reasoning", "thinking", "thought"}
_IDENTITY_KEYS = {
    "userid", "tenantid", "sessionid", "accountid", "workspaceid", "requestid", "username",
    "customerid", "customername", "customernumber", "contactname", "fullname", "email", "phone",
}
_IDENTIFIERS = re.compile(
    r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}|"
    r"(?<![\w/])(?:https?://|[A-Za-z]:[\\/]|/(?:Users|home|private|tmp|workspace)/)[^\s\"'<>]+|"
    r"\b[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}\b"
)
_active_capture: ContextVar[tuple[PolicyTaskOwner, str] | None] = ContextVar("moa_policy_capture", default=None)


@dataclass(frozen=True)
class _PolicyJob:
    store: ConsultationPolicyStore
    model: Model
    records: tuple[str, ...]
    revision: int


@dataclass(frozen=True)
class _PolicyWorker:
    queue: deque[_PolicyJob]
    task: asyncio.Task[None]


_workers: dict[tuple[asyncio.AbstractEventLoop, Path], _PolicyWorker] = {}


def _visible(value: Any) -> Any:
    if isinstance(value, str):
        value = _PRIVATE_MARKUP.sub("", value)
        if value.lstrip().startswith(("{", "[")):
            try:
                parsed = json.loads(value)
            except ValueError:
                pass
            else:
                return redact_reviewer_value(_visible(parsed))
        return _IDENTIFIERS.sub("[redacted]", value)
    if isinstance(value, dict):
        if value.get("type") in ("analysis", "reasoning", "thinking", "redacted_thinking"):
            return {"type": "redacted"}
        return {
            key: _visible(item)
            for key, item in value.items()
            if key.lower() not in _PRIVATE_KEYS and re.sub(r"[^a-z]", "", key.lower()) not in _IDENTITY_KEYS
        }
    if isinstance(value, (list, tuple)):
        return [_visible(item) for item in value]
    return value


def _evidence(record: dict[str, Any]) -> str:
    # Serialize first so callback objects cannot be retained by a background task.
    plain = json.loads(json.dumps(record, default=str, ensure_ascii=False))
    return json.dumps(redact_reviewer_value(_visible(plain)), ensure_ascii=False)


def _record(event_type: str, fields: dict[str, Any]) -> None:
    capture = _active_capture.get()
    if capture is not None:
        owner, identity = capture
        owner.record(identity, event_type, fields)


def record_collaboration_event(source: str, event: str, outcome: str | None, *, stage: str | None = None) -> None:
    """Collect the product's collaboration lifecycle without request bodies."""
    _record(source, {"event": event, "outcome": outcome, "stage": stage})


class PolicyTaskOwner(MoAProposalOwner):
    """Use the native MoA scope as the boundary for one optimization input."""

    def __init__(self, store: ConsultationPolicyStore, model: Model) -> None:
        super().__init__()
        self.store = store
        self.model = model
        self._records: dict[str, list[str]] = {}
        self._last_snapshots: dict[str, tuple[Any, ...]] = {}
        self._record_sizes: dict[str, int] = {}
        self._user_interaction_scopes: set[str] = set()

    def begin_work(
        self, session_id: str, *, work: Any = None, interaction_response: bool = False,
    ) -> _WorkBinding:
        binding = super().begin_work(session_id, work=work, interaction_response=interaction_response)
        if work is not None and binding.origin == "user_request":
            self._user_interaction_scopes.add(binding.scope_id)
        return binding

    def activate(self, identity: str, *, internal: bool = False) -> tuple[tuple, Token]:
        core_tokens = super().activate(identity, internal=internal)
        return core_tokens, _active_capture.set((self, identity))

    @staticmethod
    def reset(tokens: tuple[tuple, Token]) -> None:
        core_tokens, capture_token = tokens
        try:
            _active_capture.reset(capture_token)
        finally:
            MoAProposalOwner.reset(core_tokens)

    def start_capture(self, kind: RunKind | None) -> str | None:
        identity = active_moa_work_binding.get()
        binding = self.resolve(identity)
        if binding is None or binding.store.closed or kind not in (None, RunKind.NORMAL):
            return None
        if binding.origin == "user_request" and (
            kind is RunKind.NORMAL or binding.scope_id in self._user_interaction_scopes
        ):
            self._records.setdefault(binding.scope_id, [])
            self._record_sizes.setdefault(binding.scope_id, 0)
        return identity if binding.scope_id in self._records else None

    def record(self, identity: str, event_type: str, fields: dict[str, Any]) -> None:
        binding = self.resolve(identity)
        if binding is None or binding.store.closed:
            return
        records = self._records.get(binding.scope_id)
        if records is not None:
            try:
                record = _evidence({"type": event_type} | fields)
                size = self._record_sizes[binding.scope_id] + len(record.encode("utf-8")) + 1
                if size > _MAX_TRAJECTORY_BYTES:
                    self._records.pop(binding.scope_id)
                    self._record_sizes.pop(binding.scope_id)
                    logger.info("JEV consultation policy skipped (trajectory too large)")
                else:
                    self._record_sizes[binding.scope_id] = size
                    records.append(record)
            except Exception:
                self._records.pop(binding.scope_id, None)
                self._record_sizes.pop(binding.scope_id, None)
                logger.warning("Could not capture complete JEV strategy evidence")

    def record_snapshot(self, identity: str) -> None:
        binding = self.resolve(identity)
        snapshot = get_moa_snapshot()
        if binding is None or snapshot is None or binding.scope_id not in self._records:
            return
        attempt = snapshot.latest_attempt
        event = (
            snapshot.jev_calls, snapshot.last_jev_decision, snapshot.last_jev_reason,
            snapshot.last_execution_score, snapshot.proposal_score_calls,
            attempt.identity if attempt else None, attempt.injected if attempt else None,
            attempt.reason if attempt else None,
        )
        if event == self._last_snapshots.get(binding.scope_id):
            return
        self._last_snapshots[binding.scope_id] = event
        if snapshot.jev_calls or snapshot.proposal_score_calls or attempt:
            self.record(
                identity, "moa_decision", {
                    "primary_turn": snapshot.completed_turns, "jev_calls": snapshot.jev_calls,
                    "decision": snapshot.last_jev_decision, "reason": snapshot.last_jev_reason,
                    "execution_score": snapshot.last_execution_score, "proposal_scores": snapshot.proposal_score_calls,
                    "injected": event[-2], "injection_reason": event[-1],
                },
            )

    def finish_work(
        self,
        identity: str,
        *,
        result: dict[str, Any] | None,
        succeeded: bool,
        continuing: bool = False,
    ) -> None:
        binding = self.resolve(identity)
        if binding is not None and result is not None:
            interrupted = result.get("truncated_by_max_iterations") or result.get("stop_reason")
            if interrupted:
                self._records.pop(binding.scope_id, None)
        super().finish_work(identity, result=result, succeeded=succeeded, continuing=continuing)

    def close_scope(self, scope_id: str, reason: str) -> None:
        records = self._records.pop(scope_id, None)
        self._last_snapshots.pop(scope_id, None)
        self._record_sizes.pop(scope_id, None)
        self._user_interaction_scopes.discard(scope_id)
        super().close_scope(scope_id, reason)
        if reason == "request_completed" and records:
            try:
                _enqueue(self.store, self.model, tuple(records))
            except Exception as exc:
                logger.warning("Could not schedule JEV policy optimization (%s)", type(exc).__name__)


class PolicyCaptureRail(DeepAgentRail):
    """Capture visible callbacks from the root before MoA clears its task state."""

    inherit_to_subagents = False

    # The old Skill baseline needs migration before MoARail validates it.
    priority = 20

    def __init__(self, owner: PolicyTaskOwner, skill_dir: Path) -> None:
        super().__init__()
        self._owner = owner
        self._skill_dir = skill_dir

    async def before_invoke(self, ctx: AgentCallbackContext) -> None:
        self._migrate_skill_baseline(ctx.session)
        self._owner.start_capture(getattr(ctx.inputs, "run_kind", None))

    async def on_user_message(self, ctx: AgentCallbackContext) -> None:
        _record("user", {"source": ctx.inputs.source, "parts": ctx.inputs.parts})

    async def after_model_call(self, ctx: AgentCallbackContext) -> None:
        response = ctx.inputs.response
        if response is None:
            return
        calls = [
            {"name": call.name, "call_id": call.id, "arguments": call.arguments}
            for call in (getattr(response, "tool_calls", None) or [])
        ]
        _record("assistant", {"content": getattr(response, "content", None), "tool_calls": calls})
        capture = _active_capture.get()
        if capture is not None:
            self._owner.record_snapshot(capture[1])

    async def on_model_exception(self, ctx: AgentCallbackContext) -> None:
        _record("model_error", {})

    async def before_tool_call(self, ctx: AgentCallbackContext) -> None:
        call = ctx.inputs.tool_call
        _record("tool_call", {
            "name": ctx.inputs.tool_name, "arguments": ctx.inputs.tool_args, "call_id": getattr(call, "id", None),
        })

    async def after_tool_call(self, ctx: AgentCallbackContext) -> None:
        message = ctx.inputs.tool_msg
        if message is not None:
            _record("tool_result", {
                "name": ctx.inputs.tool_name, "content": message.content,
                "call_id": getattr(message, "tool_call_id", None),
            })

    async def on_tool_exception(self, ctx: AgentCallbackContext) -> None:
        _record("tool_error", {"name": ctx.inputs.tool_name})

    async def after_invoke(self, ctx: AgentCallbackContext) -> None:
        capture = _active_capture.get()
        if capture is not None:
            self._owner.record_snapshot(capture[1])
        result = getattr(ctx.inputs, "result", None) or {}
        if result.get("result_type") != "interrupt" and "output" in result:
            _record("result", {"output": result["output"]})

    def _migrate_skill_baseline(self, session: Session | None) -> None:
        if session is None:
            return
        state = session.get_state("skill_use")
        if not isinstance(state, dict) or state.get("schema_version") != 1:
            return
        baseline = state.get("baseline_skills")
        if not isinstance(baseline, list):
            return
        for index, entry in enumerate(baseline):
            if not isinstance(entry, dict) or entry.get("name") != SKILL_NAME:
                continue
            directory = entry.get("directory")
            if isinstance(directory, str) and is_legacy_policy_directory(Path(directory)):
                updated = list(baseline)
                updated[index] = {**entry, "directory": str(self._skill_dir)}
                session.update_state({"skill_use": {**state, "baseline_skills": updated}})
                return


def _enqueue(
    store: ConsultationPolicyStore, model: Model, records: tuple[str, ...],
) -> None:
    revision = store.revision_hint()
    if revision is None:
        return
    loop = asyncio.get_running_loop()
    key = (loop, store.root.resolve())
    job = _PolicyJob(store, model, records, revision)
    worker = _workers.get(key)
    if worker is None:
        queue = deque([job])
        task = loop.create_task(_drain(key, queue), name="jev-consultation-policy", context=Context())
        _workers[key] = _PolicyWorker(queue, task)
    elif len(worker.queue) < _MAX_PENDING_TASKS:
        worker.queue.append(job)
    else:
        logger.warning("JEV consultation policy skipped (worker backlog full)")


async def _drain(key: tuple[asyncio.AbstractEventLoop, Path], queue: deque[_PolicyJob]) -> None:
    try:
        while queue:
            job = queue.popleft()
            try:
                snapshot = await asyncio.to_thread(job.store.snapshot, job.revision)
                if snapshot is None:
                    continue
                revision, base = snapshot
                from openjiuwen.harness.moa.skillopt import optimize_consultation_skill

                edit = await optimize_consultation_skill(base, job.records, job.model)
                if edit is not None and await asyncio.to_thread(job.store.publish, revision, edit):
                    logger.info("Published JEV consultation policy revision %d", revision + 1)
            except Exception as exc:
                logger.warning("JEV consultation policy optimization skipped (%s)", type(exc).__name__)
    finally:
        worker = _workers.get(key)
        if worker is not None and worker.queue is queue:
            _workers.pop(key)


async def stop_policy_workers() -> None:
    loop = asyncio.get_running_loop()
    keys = [key for key in _workers if key[0] is loop]
    tasks = [_workers.pop(key).task for key in keys]
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
