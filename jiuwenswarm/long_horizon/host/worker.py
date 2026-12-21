# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""SwarmFlow-backed drop-in for the LH worker transport.

The LH libraries (clarification, localization, planning ...) issue every model
call through ``await worker.run(...) -> WorkerResult`` and may continue a turn
by passing the returned ``session_id`` back. :class:`SwarmflowWorker` serves
that contract with native SwarmFlow workers:

* every new call opens a :class:`~.scope.ScopedSession` pinned to the stage
  (root = the requested ``workspace``, tool policy from ``read_only`` /
  ``tool_policy``), so a later continuation reuses the same avatar;
* the LH schema instruction is appended to the prompt exactly as the LH native
  worker did, and the libraries parse ``final_text`` themselves (no native
  ``schema``), keeping their correction loops unchanged;
* tool evidence comes from the stage rail's :class:`~.scope.CallRecord`, in the
  native ``chat.tool_call`` / ``chat.tool_result`` shape;
* the role limit and run deadline cap each turn; SwarmFlow pause/stop and token-budget
  signals propagate untouched.

Idle sessions are closed LRU-first and all of them on :meth:`aclose`, so a
phase never keeps more avatars than it uses.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from jiuwenswarm.long_horizon.host.context import ROLE_TURN_SECONDS
from jiuwenswarm.long_horizon.host.scope import (
    POLICIES,
    POLICY_FULL,
    POLICY_NONE,
    POLICY_READ_ONLY,
    ScopedSession,
    render_events_json,
)
from jiuwenswarm.long_horizon.transport import (
    WorkerBudgetExhaustedError,
    WorkerConfigurationError,
    WorkerExecutionError,
    WorkerResult,
    WorkerTimeoutError,
)

logger = logging.getLogger(__name__)

_DEFAULT_MAX_SESSIONS = 8
_SCHEMA_INSTRUCTION = {
    "en": "\n\nReturn ONLY one JSON value satisfying this JSON Schema, without Markdown fences:\n",
    "cn": "\n\n只返回一个满足以下 JSON Schema 的 JSON 值，不要使用 Markdown 代码块：\n",
}


@dataclass
class _Lease:
    session: ScopedSession
    identity: str
    active: bool = False
    usable: bool = True


def _identity(stage: str, workspace: Path, policy: str, schema: dict | None) -> str:
    payload = json.dumps(
        {"stage": stage, "workspace": str(workspace), "policy": policy, "schema": schema},
        ensure_ascii=False, sort_keys=True, default=str,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def read_only_prompt(prompt: str, workspace: Path, language: str = "en") -> str:
    """Prefix a read-only stage prompt with its source boundary (LH wording)."""
    if language == "cn":
        return (
            "只读阶段的源码边界：\n"
            f"权威的冻结源码视图是绝对路径 {workspace}，它也是你的工作目录。在该视图下解析任务源码路径，"
            "只查看、不修改。\n"
            "\n原始角色请求如下（原文）：\n" + prompt
        )
    return (
        "Read-only stage source boundary:\n"
        f"The authoritative frozen source view is the absolute path {workspace}; it is also "
        "your working directory. Resolve task source paths under that view and inspect it "
        "without changing it.\n"
        "\nOriginal role request follows verbatim:\n" + prompt
    )


def schema_prompt(prompt: str, schema: dict | None, language: str = "en") -> str:
    """Append the LH structured-reply instruction for ``schema``."""
    if schema is None:
        return prompt
    instruction = _SCHEMA_INSTRUCTION["cn" if language == "cn" else "en"]
    return prompt + instruction + json.dumps(schema, ensure_ascii=False, allow_nan=False)


class SwarmflowWorker:
    """LH worker transport served by native SwarmFlow sessions.

    Args:
        run: The bound :class:`~.context.LHRunContext`.
        phase: SwarmFlow progress phase shown for this worker's calls.
        default_timeout_seconds: Turn timeout when the caller gives none
            (``None`` = use the run remainder, still capped by the role limit).
        max_sessions: Idle sessions kept open for continuation.
        policy_overrides: Optional ``stage -> policy`` map for stages that need
            a policy other than the ``read_only`` / ``tool_policy`` default.
        extra_tools: Stage tool factories mounted on every session.
    """

    def __init__(self, run: Any, *, phase: str | None = None,
                 default_timeout_seconds: float | None = None,
                 max_sessions: int = _DEFAULT_MAX_SESSIONS,
                 policy_overrides: dict[str, str] | None = None,
                 extra_tools: tuple[Any, ...] = ()) -> None:
        self._run = run
        self._phase = phase
        self.default_timeout_seconds = default_timeout_seconds
        self._max_sessions = max(1, int(max_sessions))
        self._policy_overrides = dict(policy_overrides or {})
        self._extra_tools = tuple(extra_tools)
        self._sessions: "OrderedDict[str, _Lease]" = OrderedDict()
        self._closing: set[asyncio.Task] = set()

    # ------------------------------------------------------------------
    # transport contract
    # ------------------------------------------------------------------

    async def run(self, *, stage: str, prompt: str, workspace: Path, output_dir: Path,
                  read_only: bool = False, schema: dict | None = None,
                  timeout_seconds: float | None = None, session_id: str | None = None,
                  tool_policy: str = "configured", reviewer_launch_policy: Any = None,
                  environment: dict[str, str] | None = None) -> WorkerResult:
        """Run (or continue) one role turn; see the module docstring."""
        _ = reviewer_launch_policy, environment  # process-only knobs of the LH transport
        output_dir = Path(output_dir).resolve()
        workspace = Path(workspace).resolve()
        if tool_policy not in ("configured", "none"):
            raise WorkerConfigurationError("Native tool policy must be configured or none.",
                                           code="INVALID_TOOL_POLICY", output_dir=output_dir)
        timeout = self._timeout(timeout_seconds, output_dir)
        policy = self._policy(stage, read_only=read_only, tool_policy=tool_policy)
        identity = _identity(stage, workspace, policy, schema)
        language = str(getattr(self._run, "language", "en") or "en")
        text = read_only_prompt(prompt, workspace, language) if read_only else prompt
        text = schema_prompt(text, schema, language)

        lease = self._lease(session_id, identity, output_dir, stage=stage, workspace=workspace,
                            policy=policy)
        record = lease.session.record
        receipt = {"stage": stage, "read_only": bool(read_only), "tool_policy": tool_policy,
                   "workspace": str(workspace), "policy": policy}
        lease.active = True
        try:
            final = await lease.session.send(text, timeout=timeout)
        except TimeoutError as exc:
            # The avatar keeps running after its waiter is cancelled; stop it
            # before reporting the timeout.
            await self._discard(lease)
            result = self._result(record, "", status="timeout", exit_code=124)
            self._write(output_dir, text, result, receipt)
            raise WorkerTimeoutError(f"{stage} timed out after {timeout:.0f}s", code="timeout",
                                     output_dir=output_dir, result=result) from exc
        except asyncio.CancelledError:
            self._discard_in_background(lease)
            raise
        except BaseException:
            # Pause/stop and token-budget signals propagate untouched.
            self._discard_in_background(lease)
            raise
        finally:
            lease.active = False
        if final is None:
            await self._discard(lease)
            result = self._result(record, "", status="failed", exit_code=1)
            self._write(output_dir, text, result, receipt)
            raise WorkerExecutionError(f"{stage} native worker failed", code="failed",
                                       output_dir=output_dir, result=result)
        self._sessions.move_to_end(record.call_id)
        result = self._result(record, final if isinstance(final, str) else json.dumps(final, ensure_ascii=False),
                              status="completed", exit_code=0)
        self._write(output_dir, text, result, receipt)
        await self._evict()
        return result

    async def aclose(self, *, wait_seconds: float = 30.0) -> None:
        """Close every session this worker opened (idempotent).

        Also waits (bounded) for avatar closes started in the background when a
        turn was cancelled, so a phase does not move on with avatars running.
        """
        leases = list(self._sessions.values())
        self._sessions.clear()
        for lease in leases:
            await self._close(lease)
        pending = [task for task in self._closing if not task.done()]
        if pending:
            await asyncio.wait(pending, timeout=wait_seconds)

    # ------------------------------------------------------------------
    # helpers
    # ------------------------------------------------------------------

    def _timeout(self, requested: float | None, output_dir: Path) -> float:
        timeout = self.default_timeout_seconds if requested is None else requested
        remaining = self._run.remaining_seconds() if hasattr(self._run, "remaining_seconds") else None
        if remaining is not None and remaining <= 0:
            raise WorkerBudgetExhaustedError("Long Horizon time budget exhausted",
                                             code="budget_exhausted", output_dir=output_dir)
        if timeout is None:
            timeout = remaining
        if timeout is not None and (isinstance(timeout, bool) or not isinstance(timeout, (int, float))
                                    or not math.isfinite(timeout) or timeout <= 0):
            raise WorkerConfigurationError("Stage timeout must be finite and positive.",
                                           code="INVALID_TIMEOUT", output_dir=output_dir)
        if remaining is not None:
            timeout = remaining if timeout is None else min(float(timeout), remaining)
        if timeout is None:
            raise WorkerConfigurationError("Stage timeout must be finite and positive.",
                                           code="INVALID_TIMEOUT", output_dir=output_dir)
        return min(ROLE_TURN_SECONDS, float(timeout))

    def _policy(self, stage: str, *, read_only: bool, tool_policy: str) -> str:
        override = self._policy_overrides.get(stage)
        if override is not None:
            if override not in POLICIES:
                raise ValueError(f"unknown stage policy {override!r}")
            return override
        if tool_policy == "none":
            return POLICY_NONE
        return POLICY_READ_ONLY if read_only else POLICY_FULL

    def _lease(self, session_id: str | None, identity: str, output_dir: Path, *, stage: str,
               workspace: Path, policy: str) -> _Lease:
        if session_id is not None:
            lease = self._sessions.get(session_id)
            reason = None
            if lease is None:
                reason = "UNKNOWN_SESSION"
            elif lease.active:
                reason = "SESSION_BUSY"
            elif not lease.usable:
                reason = "SESSION_NOT_RESUMABLE"
            elif lease.identity != identity:
                reason = "CONTINUATION_IDENTITY_MISMATCH"
            if reason is not None:
                raise WorkerConfigurationError(f"Cannot continue session {session_id}: {reason}",
                                               code=reason, output_dir=output_dir)
            return lease
        session = ScopedSession(
            self._run, stage=stage, root=workspace, policy=policy, phase=self._phase,
            extra_tools=self._extra_tools if policy == POLICY_FULL else (),
        )
        lease = _Lease(session=session, identity=identity)
        self._sessions[session.record.call_id] = lease
        return lease

    async def _evict(self) -> None:
        while len(self._sessions) > self._max_sessions:
            victim_id = next((key for key, lease in self._sessions.items() if not lease.active), None)
            if victim_id is None:
                return
            await self._close(self._sessions.pop(victim_id))

    @staticmethod
    async def _close(lease: _Lease) -> None:
        try:
            await lease.session.aclose()
        except Exception:  # noqa: BLE001 - closing an avatar is best effort
            logger.debug("[long_horizon] session close failed", exc_info=True)

    async def _discard(self, lease: _Lease) -> None:
        """Make a session unusable, forget it and stop its avatar."""
        lease.usable = False
        self._sessions.pop(lease.session.record.call_id, None)
        await self._close(lease)

    def _discard_in_background(self, lease: _Lease) -> None:
        """Stop a session's avatar without awaiting (the caller is unwinding)."""
        lease.usable = False
        self._sessions.pop(lease.session.record.call_id, None)
        try:
            task = asyncio.get_running_loop().create_task(self._close(lease))
        except RuntimeError:
            return
        self._closing.add(task)
        task.add_done_callback(self._closing.discard)

    @staticmethod
    def _result(record: Any, final_text: str, *, status: str, exit_code: int) -> WorkerResult:
        return WorkerResult(
            final_text=final_text,
            events=record.events(turn=record.turn),
            session_id=record.session_id,
            usage={},
            status=status,
            exit_code=exit_code,
        )

    @staticmethod
    def _write(output_dir: Path, prompt: str, result: WorkerResult, receipt: dict[str, Any]) -> None:
        """Per-call artifacts, including the LH ``metadata.json`` / ``terminal-result.json`` receipts."""
        try:
            output_dir.mkdir(parents=True, exist_ok=True)
            (output_dir / "prompt.md").write_text(prompt, encoding="utf-8")
            (output_dir / "final.txt").write_text(result.final_text, encoding="utf-8")
            (output_dir / "events.json").write_text(render_events_json(result.events), encoding="utf-8")
            summary = {"session_id": result.session_id, "status": result.status,
                       "exit_code": result.exit_code, "event_count": len(result.events)}
            (output_dir / "result.json").write_text(json.dumps(summary, ensure_ascii=False, sort_keys=True),
                                                    encoding="utf-8")
            (output_dir / "metadata.json").write_text(json.dumps(
                {**receipt, "status": result.status, "session_id": result.session_id},
                ensure_ascii=False, sort_keys=True), encoding="utf-8")
            (output_dir / "terminal-result.json").write_text(json.dumps(
                {"status": result.status, "session_id": result.session_id, "exit_code": result.exit_code},
                ensure_ascii=False, sort_keys=True), encoding="utf-8")
        except OSError:
            logger.warning("[long_horizon] worker artifacts not written to %s", output_dir, exc_info=True)


__all__ = ["SwarmflowWorker", "read_only_prompt", "schema_prompt"]
