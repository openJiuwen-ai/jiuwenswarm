# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Host-executed public checks.

Checks run on the host, never through a model: the command, the directory (a
scratch copy of the candidate), the environment and the timeout are explicit.
The executor is the Leader's ``sys_operation`` shell -- the Leader harness
hosts the run and stays alive for its whole duration, while a SwarmFlow
worker's ``sys_operation`` is torn down with the worker. Each command needs
an explicit non-interactive allow from the Leader's live permission policy.
There is no fallback executor.

A :class:`Verification` binds its results to a checkpoint, tree, runtime
contract and check definitions. Identical trees can have different histories.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from openjiuwen.core.sys_operation.execution_environment import ExecutionEnvironment, execution_environment_scope

logger = logging.getLogger(__name__)

_TAIL_CHARS = 12_000
_MIN_CHECK_SECONDS = 5.0
DEFAULT_CHECK_TIMEOUT_SECONDS = 1800.0
VERIFICATION_RUNTIME = "detached-checkpoint-v2"


def verification_key(commit: str, tree: str, digest: str) -> str:
    """Bind history-sensitive checks to this version of the checkout contract."""
    if not commit:
        raise ValueError("a verification cache key requires a candidate commit")
    return f"verify:{VERIFICATION_RUNTIME}:{commit}:{tree}:{digest}"


@dataclass(frozen=True)
class CheckSpec:
    """One public check definition.

    Attributes:
        name: Stable check name.
        command: Shell command, run from the candidate root.
        requirement: The task requirement the check evidences.
        source: ``supplied`` (user), ``suite`` (S0 public verification) or
            ``role`` (proposed by a Worker / Reviewer).
        disposition: ``pending`` / ``admitted`` / ``suspended``.
        version: Bumped when the definition changes.
    """

    name: str
    command: str
    requirement: str = ""
    source: str = "suite"
    disposition: str = "pending"
    version: int = 1

    def fingerprint(self) -> str:
        """Digest of the definition (name, command, requirement)."""
        payload = json.dumps([self.name, self.command, self.requirement], ensure_ascii=False)
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def checks_digest(checks: list[CheckSpec]) -> str:
    """Digest of the active check definitions, order-independent."""
    rows = sorted(check.fingerprint() for check in checks if check.disposition != "suspended")
    return hashlib.sha256(json.dumps(rows).encode("utf-8")).hexdigest()


@dataclass
class CheckResult:
    """Outcome of one check command."""

    name: str
    command: str
    fingerprint: str
    status: str  # passed | failed | timeout | error | skipped
    exit_code: int | None
    stdout_tail: str
    stderr_tail: str
    duration_seconds: float


@dataclass
class Verification:
    """All active checks run once against one candidate.

    Attributes:
        candidate: Candidate name.
        candidate_tree: Candidate content digest the results are bound to.
        checks_digest: Digest of the definitions that ran.
        status: ``passed`` / ``failed`` / ``timeout`` / ``unavailable``
            (``unavailable`` = no check to run).
        results: Per-check results in run order.
    """

    candidate: str
    candidate_tree: str
    checks_digest: str
    status: str
    results: list[CheckResult] = field(default_factory=list)
    started_at: float = 0.0
    duration_seconds: float = 0.0
    candidate_commit: str = ""
    runtime_contract: str = VERIFICATION_RUNTIME

    @property
    def passed(self) -> bool:
        """Whether every active check passed."""
        return self.status == "passed"

    def bound_to(self, candidate_tree: str, digest: str, *, commit: str = "") -> bool:
        """Check every input, including the history visible to git log."""
        return (self.runtime_contract == VERIFICATION_RUNTIME and self.candidate_commit == commit
                and self.candidate_tree == candidate_tree and self.checks_digest == digest)

    def to_dict(self) -> dict:
        """JSON-ready form for run records and prompts."""
        return asdict(self)

    @classmethod
    def from_dict(cls, value: dict) -> "Verification":
        """Rebuild a verification saved with :meth:`to_dict` (resume)."""
        return cls(
            candidate=str(value["candidate"]),
            candidate_tree=str(value["candidate_tree"]),
            candidate_commit=str(value.get("candidate_commit") or ""),
            runtime_contract=str(value.get("runtime_contract") or ""),
            checks_digest=str(value["checks_digest"]),
            status=str(value["status"]),
            results=[CheckResult(**row) for row in value.get("results") or []],
            started_at=float(value.get("started_at") or 0.0),
            duration_seconds=float(value.get("duration_seconds") or 0.0),
        )

    def summary(self, limit: int = 8000) -> str:
        """Compact text for prompts (untrusted diagnostic data)."""
        lines = [f"Public checks on candidate {self.candidate}: {self.status}"]
        for result in self.results:
            lines.append(f"- {result.name}: {result.status} (exit {result.exit_code}) $ {result.command}")
            if result.status != "passed":
                tail = (result.stderr_tail or result.stdout_tail)[-1500:]
                if tail.strip():
                    lines.append("  " + tail.strip().replace("\n", "\n  "))
        text = "\n".join(lines)
        return text if len(text) <= limit else text[: limit - 20] + "\n...[truncated]"


def _tail(text: Any) -> str:
    value = text if isinstance(text, str) else ("" if text is None else str(text))
    return value[-_TAIL_CHARS:]


def _leader_operation(leader: Any) -> Any:
    sys_operation = getattr(leader, "sys_operation", None)
    if sys_operation is None:
        config = getattr(leader, "deep_config", None)
        sys_operation = getattr(config, "sys_operation", None)
    return sys_operation


async def _authorized(leader: Any, arguments: dict[str, Any]) -> bool:
    """Preflight the exact Bash call against the Leader's installed session policy.

    A background check has no approval UI. A missing or ambiguous binding,
    ASK, or an unavailable snapshot must leave the command unexecuted.
    """
    from openjiuwen.core.foundation.llm.schema.tool_call import ToolCall

    from jiuwenswarm.agents.harness.common.rails.permissions.auto_permission_rail import ToolInvocation
    from jiuwenswarm.agents.harness.common.rails.permissions.permission_compose import permission_rail_required
    from jiuwenswarm.agents.harness.common.rails.permissions.permission_interrupt_rail import (
        JiuwenSwarmPermissionInterruptRail,
    )
    from jiuwenswarm.agents.harness.common.rails.permissions.permission_key import session_permission_key
    from jiuwenswarm.agents.harness.common.rails.permissions.policy_eval import OpenJiuwenPolicyEvaluator

    session_id = getattr(getattr(leader, "build_context", None), "session_id", None)
    find_rails = getattr(leader, "find_rails_by_type", None)
    if not isinstance(session_id, str) or not session_id.strip() or not callable(find_rails):
        return False
    rails = find_rails((JiuwenSwarmPermissionInterruptRail,))
    if len(rails) != 1 or not leader.is_registered_rail(rails[0]):
        return False
    if rails[0].permission_key != session_permission_key(session_id):
        return False
    rail = rails[0]
    snapshot = rail.get_permission_snapshot(session_id=session_id)
    if not permission_rail_required(snapshot):
        return False
    evaluator = OpenJiuwenPolicyEvaluator(rail, permission_config_getter=lambda: snapshot)
    call = ToolCall(id=None, type="function", name="bash", arguments=json.dumps(arguments))
    result = await evaluator.evaluate(ToolInvocation(ctx=None, tool_call=call, tool_name="bash", tool_args=arguments))
    return result.level == "allow" and not result.manual_approval_required and result.source != "fail_closed"


async def run_command(command: str, cwd: Path, *, timeout: float, leader: Any = None,
                      environment: dict[str, str] | None = None) -> tuple[int | None, str, str, bool]:
    """Run one authorized command through the Leader's own shell.

    Returns:
        ``(exit_code, stdout_tail, stderr_tail, timed_out)``. No exit code is
        asserted when the command could not run or its outcome is unknown.
    """
    try:
        operation = _leader_operation(leader)
        factory = getattr(operation, "shell", None)
        shell = factory() if callable(factory) else None
        if not callable(getattr(shell, "execute_cmd", None)):
            return None, "", "leader shell operation is unavailable", False
        arguments = {
            "command": command, "workdir": str(cwd), "timeout": max(1, int(timeout)),
            "shell_type": "bash" if os.name != "nt" else "auto",
        }
        # Use the same per-call session policy as the native ability manager.
        execution_environment = await leader.build_context.resolve_execution_environment()
        if not isinstance(execution_environment, ExecutionEnvironment):
            return None, "", "leader execution environment is unavailable", False
        with execution_environment_scope(execution_environment):
            if not await _authorized(leader, arguments):
                return None, "", "leader shell authorization is unavailable or denied", False
            result = await shell.execute_cmd(
                command, cwd=str(cwd), timeout=arguments["timeout"], environment=environment,
                shell_type=arguments["shell_type"],
            )
        data = getattr(result, "data", None)
        message = _tail(getattr(result, "message", ""))
        if getattr(data, "timed_out", False) or (data is None and "timeout" in message.lower()):
            return None, _tail(getattr(data, "stdout", "")), message, True
        code = getattr(result, "code", None)
        exit_code = getattr(data, "exit_code", None)
        if type(code) is not int or code != 0 or type(exit_code) is not int:
            return None, "", message or "leader shell did not report a valid result", False
        return exit_code, _tail(getattr(data, "stdout", "")), _tail(getattr(data, "stderr", "")), False
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 - execution may have started, never retry on another shell
        logger.warning("[long_horizon] leader check failed (%s)", type(exc).__name__)
        return None, "", "leader check failed (outcome unknown)", False


async def run_checks(checks: list[CheckSpec], *, cwd: Path, candidate: str, candidate_tree: str,
                     deadline_unix: float | None, leader: Any = None,
                     candidate_commit: str = "",
                     environment: dict[str, str] | None = None,
                     timeout_seconds: float = DEFAULT_CHECK_TIMEOUT_SECONDS) -> Verification:
    """Run every active check in ``cwd`` and bind the results to the candidate.

    Checks run in order; a failed check does not stop later ones. The overall
    time is bounded by ``timeout_seconds`` and the run deadline; checks that
    cannot start before it are recorded as ``skipped`` and the verification as
    ``timeout``.
    """
    active = [check for check in checks if check.disposition != "suspended"]
    digest = checks_digest(checks)
    started = time.time()
    verification = Verification(candidate=candidate, candidate_tree=candidate_tree, checks_digest=digest,
                                status="unavailable", started_at=started, candidate_commit=candidate_commit)
    if not active:
        return verification
    end = started + float(timeout_seconds)
    if deadline_unix is not None:
        end = min(end, deadline_unix)
    any_failed = False
    any_timeout = False
    for check in active:
        remaining = end - time.time()
        if remaining < _MIN_CHECK_SECONDS:
            verification.results.append(CheckResult(check.name, check.command, check.fingerprint(), "skipped",
                                                    None, "", "check budget exhausted", 0.0))
            any_timeout = True
            continue
        begin = time.monotonic()
        exit_code, stdout, stderr, timed_out = await run_command(
            check.command, cwd, timeout=remaining, leader=leader, environment=environment,
        )
        if timed_out:
            status = "timeout"
            any_timeout = True
        elif exit_code is None:
            status = "error"
            any_failed = True
        elif exit_code == 0:
            status = "passed"
        else:
            status = "failed"
            any_failed = True
        verification.results.append(CheckResult(check.name, check.command, check.fingerprint(), status, exit_code,
                                                stdout, stderr, round(time.monotonic() - begin, 3)))
    verification.status = "timeout" if any_timeout else ("failed" if any_failed else "passed")
    verification.duration_seconds = round(time.time() - started, 3)
    return verification


__all__ = [
    "CheckResult",
    "CheckSpec",
    "DEFAULT_CHECK_TIMEOUT_SECONDS",
    "Verification",
    "checks_digest",
    "run_checks",
    "run_command",
    "verification_key",
]
