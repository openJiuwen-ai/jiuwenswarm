# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Coding-only native round limits, request overrides and redacted diagnostics."""

from __future__ import annotations

import asyncio
import json
import logging
import shlex
import time
from pathlib import PurePath
from threading import Lock
from typing import TYPE_CHECKING, Any

from jiuwenswarm.common.reasoning_config import SUPPORTED_REASONING_LEVELS, reasoning_config_for_level
from jiuwenswarm.long_horizon.clarification.compat import atomic_write_owner_only_text

if TYPE_CHECKING:
    from jiuwenswarm.long_horizon.host.context import LHRunContext
    from jiuwenswarm.long_horizon.host.scope import CallRecord

logger = logging.getLogger(__name__)

_FINISH_REASONS = frozenset({"length", "max_tokens", "stop", "tool_calls", "content_filter", "function_call"})
_WRITES = frozenset({"edit_file", "write_file", "apply_patch", "multi_edit"})


def _field(obj: Any, name: str) -> Any:
    return obj.get(name) if isinstance(obj, dict) else getattr(obj, name, None)


def _usage(usage: Any, name: str) -> int | None:
    value = _field(usage, name)
    # The native adapter also explicitly assigns zero when the provider
    # omitted reasoning details. Zero cannot prove measured zero usage.
    if name == "reasoning_tokens" and not value:
        return None
    if name not in getattr(usage, "model_fields_set", {name}):
        return None
    return value if type(value) is int and value >= 0 else None


def bash_result_fields(result: Any, raw: Any, cwd: str) -> dict[str, Any]:
    """Keep native bash evidence without inferring an exit code from success."""
    fields: dict[str, Any] = {"cwd": cwd, "success": None}
    for source in (result, raw, _field(result, "data"), _field(raw, "data")):
        success = _field(source, "success")
        if fields["success"] is None and isinstance(success, bool):
            fields["success"] = success
        code = _field(source, "exit_code")
        if type(code) is int:
            fields.setdefault("exit_code", code)
    return fields


def _action_kind(tool: str, arguments: dict) -> str | None:
    """Recognize direct test commands for latency diagnostics, never acceptance."""
    if tool in _WRITES:
        return "write"
    if tool != "bash":
        return None
    command = str(arguments.get("command") or "").strip()
    if command.startswith("(") and command.endswith(")"):
        command = command[1:-1].strip()
    try:
        parts = shlex.split(command)
    except ValueError:
        return "shell"
    if len(parts) >= 4 and parts[0] == "cd" and parts[2] == "&&":
        parts = parts[3:]
    if not parts:
        return "shell"
    program = PurePath(parts[0]).name
    if program in ("pytest", "py.test", "ctest"):
        return "test"
    if program in ("go", "cargo", "npm", "yarn", "pnpm", "make") and parts[1:2] == ["test"]:
        return "test"
    if program.startswith("python") and len(parts) > 1:
        script = PurePath(parts[1]).name
        if (parts[1] == "-m" and parts[2:3] in (["pytest"], ["unittest"])) or (
            script.endswith(".py") and (script.startswith("test_") or script.endswith(("test.py", "tests.py")))
        ):
            return "test"
    return "shell"


class CodingCall:
    """One shared wall-clock limit for all builds of a logical coding call."""

    def __init__(self, run: LHRunContext, record: CallRecord, timeout: float | None) -> None:
        self.run = run
        self.record = record
        self.started = time.time()
        self._write_lock = Lock()
        self._revision = 0
        self.deadline = None if timeout is None else asyncio.get_running_loop().time() + timeout
        self.timeout = timeout
        config = run.config
        tokens = config.coding_max_tokens
        level = config.coding_reasoning_level
        if tokens is not None and level is not None:
            raise ValueError("coding_max_tokens and coding_reasoning_level are mutually exclusive")
        if tokens is not None and (type(tokens) is not int or tokens <= 0):
            raise ValueError("coding_max_tokens must be a positive integer")
        if level is not None and level not in SUPPORTED_REASONING_LEVELS:
            raise ValueError("unsupported coding_reasoning_level")

    def suppress_retry(self) -> bool:
        """Allow native retries only before the worker can touch the project."""
        started = self.record.worker_started
        if self.record.attempts:
            row = self.record.attempts[-1]
            row["retry_suppressed" if started else "failed_before_invoke"] = True
        return started

    async def invoke(self, awaitable: Any) -> Any:
        """Await the engine in the current task and retain diagnostics on cancellation."""
        status = "aborted"
        record = self.record
        try:
            async with asyncio.timeout_at(self.deadline):
                result = await awaitable
            status = "completed" if result is not None and str(result).strip() else "missing_output"
            return result
        except TimeoutError:
            status = "stage_timeout"
            raise
        except asyncio.CancelledError:
            status = "cancelled"
            raise
        finally:
            rows = record.attempts
            record.worker_stopped = bool(
                rows and record.worker_started and len(rows) == record.builds
                and all(
                    (row.get("failed_before_invoke") or (row["invoke_started"] and row["invoke_finished"]))
                    and not row["pending_tools"]
                    and all(item["ended_unix"] is not None for item in row["rounds"])
                    for row in rows
                )
            )
            if status == "missing_output":
                record.failure_reason = (rows[-1]["failure_reason"] if rows else None) or "unknown"
            elif status != "completed":
                record.failure_reason = status
            if rows and not rows[-1]["ended_unix"]:
                rows[-1]["ended_unix"] = time.time()
            await self.persist(status)

    async def persist(self, status: str = "running") -> None:
        """Publish intermediate builds without letting a cancelled write replace the final report."""
        record = self.record
        self._revision += 1
        revision = self._revision
        data = {
            "run_id": self.run.run_id, "epoch": self.run.epoch, "stage": record.stage,
            "call_id": record.call_id, "started_unix": self.started,
            "recovery_from": record.recovery_from,
            "ended_unix": None if status == "running" else time.time(),
            "stage_timeout_seconds": self.timeout, "status": status, "failure_reason": record.failure_reason,
            "worker_started": record.worker_started, "worker_stopped": record.worker_stopped,
            "builds": record.builds, "attempts": record.attempts,
        }
        path = self.run.artifacts_root / "records" / "coding-calls" / f"{record.call_id}.json"

        def write(text: str) -> None:
            with self._write_lock:
                if revision == self._revision:
                    atomic_write_owner_only_text(path, text)

        try:
            await asyncio.to_thread(write, json.dumps(data, indent=2))
        except OSError:
            logger.warning("[long_horizon] could not save coding diagnostics for %s", record.call_id)


class CodingBuild:
    """Evidence for one fresh worker, isolated from earlier retries and sibling roles."""

    def __init__(self, call: CodingCall, attempt: int) -> None:
        self.call = call
        self.config = call.run.config
        self._prior_response_id: int | None = None
        self.pending: dict[str, str] = {}
        self._tool_starts: dict[str, float] = {}
        self.previous = call.record.attempts[-1] if call.record.attempts else None
        if self.previous and self.previous["ended_unix"] is None:
            self.previous["ended_unix"] = time.time()
        self.row: dict[str, Any] = {
            "build_attempt": attempt, "started_unix": time.time(), "ended_unix": None,
            "configured_round_seconds": self.config.coding_round_timeout_seconds,
            "remaining_seconds": None, "completion_timeout": None, "failure_reason": None,
            "invoke_started": False, "invoke_finished": False, "pending_tools": 0,
            "last_confirmed_action": None, "requests": [], "rounds": [], "actions": [],
        }
        call.record.attempts.append(self.row)

    def configure(self, agent: Any) -> None:
        """Use the remaining stage budget unless an explicit round limit is tighter."""
        seconds = self.config.coding_round_timeout_seconds
        if self.call.deadline is not None:
            remaining = self.call.deadline - asyncio.get_running_loop().time()
            self.row["remaining_seconds"] = max(0.0, remaining)
            if remaining <= 0:
                self.row["failure_reason"] = "stage_timeout"
                raise TimeoutError("coding stage deadline reached before worker initialization")
            seconds = remaining if seconds is None else min(seconds, remaining)
        agent.deep_config.completion_timeout = seconds
        self.row["completion_timeout"] = agent.deep_config.completion_timeout

    def start(self) -> None:
        """Observe native entry, which distinguishes a worker from rejected admission."""
        self.row["invoke_started"] = True
        self.call.record.worker_started = True

    def finish(self, result: Any) -> None:
        """Only a native timeout result proves the round limit was hit."""
        self.row.update(ended_unix=time.time(), invoke_finished=True)
        if _field(result, "error") == "completion_timeout":
            self.row["failure_reason"] = "completion_timeout"
        elif _field(result, "error") and not self.row["failure_reason"]:
            self.row["failure_reason"] = "unknown"

    def start_round(self, iteration: int | None) -> None:
        """Track native outer iterations separately from build attempts."""
        self.row["rounds"].append({"iteration": iteration, "started_unix": time.time(), "ended_unix": None})

    def finish_round(self, iteration: int | None) -> None:
        """Pair native cleanup even when the model or a tool was cancelled."""
        for item in reversed(self.row["rounds"]):
            if item["iteration"] == iteration and item["ended_unix"] is None:
                item["ended_unix"] = time.time()
                break

    def before_request(self, ctx: Any) -> None:
        """Override only the inner agent's request after model selection rails."""
        from openjiuwen.core.foundation.llm import Model
        from openjiuwen.core.foundation.llm.schema.config import ModelRequestConfig, ReasoningConfig

        agent = ctx.agent
        live = agent.get_llm()
        request = live.model_config or ModelRequestConfig()
        level = self.config.coding_reasoning_level
        tokens = self.config.coding_max_tokens
        reasoning = _field(request, "reasoning")
        override = (ReasoningConfig.model_validate(reasoning_config_for_level(level))
                    if level is not None else None)
        if ((tokens is not None and request.max_tokens != tokens)
                or (override is not None and reasoning != override)):
            request = request.model_copy(deep=True)
            if tokens is not None:
                request.max_tokens = tokens
            if override is not None:
                request.reasoning = override
            agent.set_llm(Model(model_client_config=live.model_client_config, model_config=request))
            request = agent.get_llm().model_config
            reasoning = _field(request, "reasoning")
        self.row["failure_reason"] = None
        self._prior_response_id = id(getattr(ctx.inputs, "response", None))
        self.row["requests"].append({
            "started_unix": time.time(), "model_name": request.model_name, "max_tokens": request.max_tokens,
            "iteration": self.row["rounds"][-1]["iteration"] if self.row["rounds"] else None,
            "reasoning_mode": _field(reasoning, "mode"), "reasoning_effort": _field(reasoning, "effort"),
        })

    def after_request(self, ctx: Any, *, failed: bool) -> None:
        """Record selected protocol fields only. Never retain a response or exception string."""
        if not self.row["requests"]:
            return
        request = self.row["requests"][-1]
        if "ended_unix" in request:
            return
        response = getattr(ctx.inputs, "response", None)
        # Native model retries can reuse the same callback inputs. A failure
        # without a new response must not inherit an earlier truncation.
        if id(response) == self._prior_response_id:
            response = None
        usage = _field(response, "usage_metadata")
        error = getattr(ctx, "exception", None) if failed else None
        details = getattr(error, "details", None)
        finish = str(_field(response, "finish_reason") or _field(details, "finish_reason") or "").strip().lower()
        code = getattr(error, "code", None)
        request.update(
            ended_unix=time.time(), failed=failed if failed or response is not None else None,
            error_code=code if type(code) is int else None,
            finish_reason=finish if finish in _FINISH_REASONS else None,
            input_tokens=_usage(usage, "input_tokens"), output_tokens=_usage(usage or details, "output_tokens"),
            reasoning_tokens=_usage(usage, "reasoning_tokens"),
        )
        if failed:
            self.row["failure_reason"] = "length" if finish in ("length", "max_tokens") else "unknown"

    def start_tool(self, call_id: str, cwd: str) -> None:
        """An unmatched tool start prevents assuming the worker is safe to retry."""
        self.pending[call_id] = cwd
        self._tool_starts[call_id] = time.time()
        self.row["pending_tools"] = len(self.pending)

    def finish_tool(self, call_id: str, payload: dict[str, Any], arguments: dict) -> None:
        """Keep tool contents out of the diagnostic file."""
        self.pending.pop(call_id, None)
        started = self._tool_starts.pop(call_id, None)
        self.row["pending_tools"] = len(self.pending)
        name = payload["tool_name"]
        kind = _action_kind(name, arguments)
        if kind is None or started is None:
            return
        action = {
            "tool": name, "kind": kind, "started_unix": started, "ended_unix": time.time(),
            "success": payload.get("success"), "exit_code": payload.get("exit_code"),
        }
        self.row["actions"].append(action)
        if kind in ("write", "test") and action["success"] is True and action["exit_code"] in (None, 0):
            self.row["last_confirmed_action"] = action

    def retry_hint(self) -> tuple[str, str]:
        """Use just the immediately preceding attempt for a bilingual retry hint."""
        if self.previous is None:
            return "", ""
        reason = self.previous["failure_reason"]
        if reason == "length":
            cn, en = "上次模型输出被截断。", "The preceding model output was truncated."
        elif reason == "completion_timeout":
            cn, en = "上次执行轮次超时。", "The preceding worker round timed out."
        else:
            return "请先核对当前项目现场再继续。", "Inspect the current project state before continuing."
        action = self.previous["last_confirmed_action"]
        if action:
            cn += f"最近确认完成的操作：{action['tool']}。"
            en += f" Last confirmed operation: {action['tool']}."
        return (
            cn + "先核对已保存的修改、最近测量和未完成项。选一个小改动，写入并做最小验证。不要重放残缺的工具参数。",
            en + " Inspect saved changes, recent measurements and unfinished work. Make one small change, "
            "save it and run a minimal check. Never replay incomplete tool arguments.",
        )
