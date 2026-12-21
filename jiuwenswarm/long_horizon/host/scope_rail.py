# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Stage-scope rail: confine one SwarmFlow worker to one LH stage.

The ``swarm.long_horizon_stage_scope`` rail spec sits first in the Team Code
member rails, so every SwarmFlow worker resolves it. :func:`build_stage_scope_rail`
returns ``None`` (no rail) unless an LH :class:`~.scope.StageScope` is active in
the building task, so ordinary teammates, other workflows and the Leader are
unaffected.

For an active scope the provider re-roots the worker's *derived* build context
(``project_dir`` and ``trusted_dirs``) before later providers run, so the
runtime-prompt, project-instruction and permission rails all see the stage
root. The returned :class:`StageScopeRail` then:

1. binds the shell cwd to the stage root inside the agent's own round task;
2. keeps only the stage's tools (low-priority init and every model call),
   and rejects anything else before permission approval;
3. records real tool calls/results as native-shaped evidence events;
4. mounts stage-specific tools (e.g. MemGraph queries) when the scope has any.

The rail never changes agent-core behaviour; every mechanism mirrors an
existing JiuwenSwarm rail (DesignerSurfaceSanitizerRail pruning, AgentModeRail
rejection, RuntimePromptRail cwd binding, SwarmflowActivityRail late reading).
"""

from __future__ import annotations

import json
import logging
import os
from contextvars import ContextVar
from pathlib import Path
from typing import Any

from openjiuwen.core.foundation.llm import ToolMessage
from openjiuwen.core.single_agent.rail.base import AgentCallbackContext, AgentCallbackEvent
from openjiuwen.harness.prompts import PromptSection
from openjiuwen.harness.rails.base import DeepAgentRail
from openjiuwen.harness.rails.security.tool_security_rail import PermissionInterruptRail

from jiuwenswarm.long_horizon.host.coding import CodingBuild, bash_result_fields
from jiuwenswarm.long_horizon.host.command_receipt import CommandReceipts
from jiuwenswarm.long_horizon.host.scope import (
    POLICY_FULL,
    POLICY_NONE,
    POLICY_READ_ONLY,
    POLICY_REVIEW,
    StageScope,
    active_scope,
)

logger = logging.getLogger(__name__)

SECTION_NAME = "long_horizon.stage_scope"
# Reject before PermissionInterruptRail (and the Code plan pre-permission guard)
# so a forbidden call never reaches an approval card.
BEFORE_TOOL_PRIORITY = PermissionInterruptRail.priority + 2
# Read tool results after every other rail rewrote them.
AFTER_TOOL_PRIORITY = -1_000_000
# File tool argument keys that name a path.
_PATH_ARGUMENTS = ("file_path", "path", "dir_path")
_PATH_TOOLS = frozenset({"read_file", "grep", "glob", "list_files", "write_file", "edit_file"})

_CWD_BOUND: ContextVar[object | None] = ContextVar("long_horizon_stage_cwd", default=None)

_POLICY_TEXT = {
    POLICY_READ_ONLY: (
        "本阶段只读：只能用 read_file、grep 查看工作目录内的文件，不要修改任何文件。",
        "This stage is read-only: inspect files under the working directory with read_file and grep only; "
        "do not change any file.",
    ),
    POLICY_NONE: (
        "本阶段不使用文件或命令工具，直接根据提供的材料作答。",
        "This stage uses no file or command tools; answer from the material provided.",
    ),
    POLICY_REVIEW: (
        "你在当前候选代码的独立副本中工作：可以构建和运行检查，但不要修改源码；副本外的项目不受影响。",
        "You work in an isolated copy of the current candidate: you may build and run checks, but do not "
        "change source files; the project outside the copy is unaffected.",
    ),
    POLICY_FULL: (
        "你可以在工作目录中修改代码以完成任务。",
        "You may change code under the working directory to complete the task.",
    ),
}


def _within(root: str, candidate: str) -> bool:
    try:
        return os.path.commonpath([root, candidate]) == root
    except ValueError:
        return False


def _tool_name_of(item: Any) -> str:
    """Best-effort tool name of a model tool definition (object or dict)."""
    name = getattr(item, "name", None)
    if isinstance(name, str):
        return name
    if isinstance(item, dict):
        function = item.get("function")
        if isinstance(function, dict) and isinstance(function.get("name"), str):
            return function["name"]
        if isinstance(item.get("name"), str):
            return item["name"]
    function = getattr(item, "function", None)
    name = getattr(function, "name", None)
    return name if isinstance(name, str) else ""


def _tool_arguments(value: Any) -> dict:
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except ValueError:
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def rebind_build_context(context: Any, scope: StageScope) -> None:
    """Point the worker's derived build context at the stage root.

    ``resolve_parts`` passes one derived context to every provider in rails
    order; this provider runs first, so the runtime-prompt, project-instruction
    and permission providers that follow read the stage root. ``derive()`` is
    a shallow copy, so ``trusted_dirs`` gets a new list instead of an in-place
    append that would leak into other workers.
    """
    if context is None:
        return
    root = str(scope.root)
    if hasattr(context, "project_dir"):
        context.project_dir = root
    if hasattr(context, "trusted_dirs"):
        current = list(getattr(context, "trusted_dirs", None) or [])
        additions = [path for path in (root, *scope.trusted_dirs) if path and path not in current]
        if additions:
            context.trusted_dirs = [*current, *additions]


def build_stage_scope_rail(context: Any) -> "StageScopeRail | None":
    """Provider body: a rail for the active LH stage, or ``None``.

    Args:
        context: The per-worker derived build context passed to providers.

    Returns:
        A :class:`StageScopeRail` when a stage scope is active in the building
        task; otherwise ``None`` (the rail spec is then a no-op).
    """
    scope = active_scope()
    if scope is None:
        return None
    rebind_build_context(context, scope)
    attempt = scope.record.begin_build()
    return StageScopeRail(scope, build_attempt=attempt)


class StageScopeRail(DeepAgentRail):
    """Confine one worker to its LH stage and record its tool evidence."""

    # Initialise (and prune on every model call) after the core rails, so the
    # keep-list sees the fully assembled tool surface.
    priority = 10

    def __init__(self, scope: StageScope, *, build_attempt: int) -> None:
        super().__init__()
        self._scope = scope
        self._attempt = scope.record.current_attempt(build_attempt)
        self._coding = CodingBuild(scope.record.coding, build_attempt) if scope.record.coding else None
        # A required command needs a real exit code even if optional process discovery is off.
        observe_commands = self._coding is not None and (
            self._coding.config.require_complete_public_review or self._coding.config.process_evidence_enabled
        )
        self._receipts = CommandReceipts() if observe_commands else None
        self._agent: Any = None
        self._builder: Any = None
        self._mounted: list[str] = []
        self._recorded_calls: set[str] = set()
        self._marker = object()

    @property
    def scope(self) -> StageScope:
        """The stage this rail enforces."""
        return self._scope

    # ------------------------------------------------------------------
    # callback ordering
    # ------------------------------------------------------------------

    def callback_priority(self, event: AgentCallbackEvent) -> int:
        """Reject early, record late, prune late."""
        if event == AgentCallbackEvent.BEFORE_TOOL_CALL:
            return BEFORE_TOOL_PRIORITY
        if event in (AgentCallbackEvent.AFTER_TOOL_CALL, AgentCallbackEvent.ON_TOOL_EXCEPTION):
            return AFTER_TOOL_PRIORITY
        return self.priority

    # ------------------------------------------------------------------
    # lifecycle
    # ------------------------------------------------------------------

    def init(self, agent: Any) -> None:
        super().init(agent)
        if self._coding is not None:
            self._coding.configure(agent)
        elif self._scope.bounded_one_shot:
            # run_once otherwise applies the teammate's 600 s round clock inside the LH call deadline.
            agent.deep_config.completion_timeout = None
        self._agent = agent
        self._builder = getattr(agent, "system_prompt_builder", None)
        self._mount_stage_tools(agent)
        self._prune(agent)

    def uninit(self, agent: Any) -> None:
        if self._receipts is not None:
            self._receipts.close()
        manager = getattr(agent, "ability_manager", None)
        for name in self._mounted:
            try:
                if manager is not None:
                    manager.remove_ability(name)
            except Exception:  # noqa: BLE001 - teardown is best effort
                logger.debug("[long_horizon] stage tool %s already absent", name)
        self._mounted = []
        if self._builder is not None:
            try:
                self._builder.remove_section(SECTION_NAME)
            except Exception:  # noqa: BLE001
                pass
        self._builder = None
        self._agent = None

    async def before_invoke(self, ctx: AgentCallbackContext) -> None:
        if self._coding is not None:
            self._coding.start()
            await self._coding.call.persist()

    async def after_invoke(self, ctx: AgentCallbackContext) -> None:
        if self._coding is not None:
            self._coding.finish(getattr(ctx.inputs, "result", None))
            await self._coding.call.persist()

    async def before_task_iteration(self, ctx: AgentCallbackContext) -> None:
        if self._coding is not None:
            self._coding.start_round(getattr(ctx.inputs, "iteration", None))

    async def after_task_iteration(self, ctx: AgentCallbackContext) -> None:
        if self._coding is not None:
            self._coding.finish_round(getattr(ctx.inputs, "iteration", None))

    async def before_model_call(self, ctx: AgentCallbackContext) -> None:
        if self._coding is not None:
            self._coding.before_request(ctx)
        if self._agent is not None:
            self._prune(self._agent)
        self._filter_model_tools(getattr(ctx, "inputs", None))
        self._bind_cwd()
        self._add_section()

    async def after_model_call(self, ctx: AgentCallbackContext) -> None:
        if self._coding is not None:
            self._coding.after_request(ctx, failed=getattr(ctx, "exception", None) is not None)

    async def on_model_exception(self, ctx: AgentCallbackContext) -> None:
        if self._coding is not None:
            self._coding.after_request(ctx, failed=True)

    async def before_tool_call(self, ctx: AgentCallbackContext) -> None:
        inputs = ctx.inputs
        tool_call = getattr(inputs, "tool_call", None)
        name = str(getattr(inputs, "tool_name", "") or getattr(tool_call, "name", "") or "")
        reason = self._violation(name, getattr(inputs, "tool_args", None) or getattr(tool_call, "arguments", None))
        if reason is None:
            if self._coding is not None:
                from openjiuwen.core.sys_operation.cwd import get_cwd

                call_id = str(getattr(tool_call, "id", "") or "")
                self._coding.start_tool(call_id, get_cwd() or str(self._scope.root))
                if name == "bash" and self._receipts is not None:
                    self._receipts.begin(self._agent, call_id)
            return
        self._reject(ctx, name, reason)

    async def after_tool_call(self, ctx: AgentCallbackContext) -> None:
        inputs = ctx.inputs
        tool_call = getattr(inputs, "tool_call", None)
        call_id = str(getattr(tool_call, "id", "") or "")
        if call_id and call_id in self._recorded_calls:
            return
        error = getattr(ctx, "exception", None)
        result = getattr(inputs, "tool_result", None)
        if result is None and error is not None:
            self._record(tool_call, getattr(inputs, "tool_name", ""), getattr(inputs, "tool_args", None),
                         result={"error": str(error)}, rendered=_rendered_text(inputs, error), status="error")
            return
        self._record(
            tool_call,
            getattr(inputs, "tool_name", ""),
            getattr(inputs, "tool_args", None),
            result=result,
            rendered=_rendered_text(inputs, error),
            status=None,
        )

    async def on_tool_exception(self, ctx: AgentCallbackContext) -> None:
        inputs = ctx.inputs
        tool_call = getattr(inputs, "tool_call", None)
        call_id = str(getattr(tool_call, "id", "") or "")
        if call_id and call_id in self._recorded_calls:
            return
        error = getattr(ctx, "exception", None)
        self._record(
            tool_call,
            getattr(inputs, "tool_name", ""),
            getattr(inputs, "tool_args", None),
            result={"error": str(error) if error is not None else "tool raised"},
            rendered=_rendered_text(inputs, error),
            status="error",
        )

    # ------------------------------------------------------------------
    # helpers
    # ------------------------------------------------------------------

    def _mount_stage_tools(self, agent: Any) -> None:
        manager = getattr(agent, "ability_manager", None)
        if manager is None:
            return
        for factory in self._scope.extra_tools:
            try:
                card, tool = factory()
                manager.add_ability(card, tool)
            except Exception:  # noqa: BLE001 - a missing optional tool must not break the stage
                logger.warning("[long_horizon] stage tool mount failed", exc_info=True)
                continue
            self._mounted.append(card.name)

    def _prune(self, agent: Any) -> None:
        keep = self._scope.allowed_tools()
        manager = getattr(agent, "ability_manager", None)
        if keep is None or manager is None:
            return
        from openjiuwen.core.foundation.tool import ToolCard

        for card in list(manager.list()):
            if not isinstance(card, ToolCard):
                continue
            name = card.name
            if not name or name in keep:
                continue
            try:
                manager.remove_ability(name)
            except Exception:  # noqa: BLE001 - already absent
                continue

    def _filter_model_tools(self, inputs: Any) -> None:
        keep = self._scope.allowed_tools()
        tools = getattr(inputs, "tools", None)
        if keep is None or not isinstance(tools, list):
            return
        filtered = [item for item in tools if _tool_name_of(item) in keep]
        if len(filtered) != len(tools):
            inputs.tools = filtered

    def _bind_cwd(self) -> None:
        if _CWD_BOUND.get() is self._marker:
            return
        from openjiuwen.core.sys_operation.cwd import get_team_workspace, get_workspace, init_cwd

        root = str(self._scope.root)
        init_cwd(root, project_root=root, workspace=get_workspace(), team_workspace=get_team_workspace())
        _CWD_BOUND.set(self._marker)

    def _add_section(self) -> None:
        if self._builder is None:
            return
        cn_policy, en_policy = _POLICY_TEXT.get(self._scope.policy, _POLICY_TEXT[POLICY_FULL])
        root = str(self._scope.root)
        stage = self._scope.stage
        content = {
            "cn": f"## 当前阶段\n阶段：{stage}。工作目录：{root}。{cn_policy}",
            "en": f"## Current stage\nStage: {stage}. Working directory: {root}. {en_policy}",
        }
        if self._coding is not None and self._coding.previous is not None:
            cn_hint, en_hint = self._coding.retry_hint()
            content["cn"] += "\n" + cn_hint
            content["en"] += "\n" + en_hint
        try:
            self._builder.add_section(PromptSection(name=SECTION_NAME, content=content, priority=55))
        except Exception:  # noqa: BLE001 - the prompt hint is advisory
            logger.debug("[long_horizon] stage section not added", exc_info=True)

    def _violation(self, name: str, raw_arguments: Any) -> str | None:
        cn = self._scope.language == "cn"
        keep = self._scope.allowed_tools()
        if keep is not None and name not in keep:
            if cn:
                return f"工具 {name!r} 在长程编码阶段 {self._scope.stage!r} 中不可用"
            return f"tool {name!r} is not available in Long Horizon stage {self._scope.stage!r}"
        if self._scope.path_scoped and name in _PATH_TOOLS:
            root = os.path.realpath(str(self._scope.root))
            arguments = _tool_arguments(raw_arguments)
            for key in _PATH_ARGUMENTS:
                value = arguments.get(key)
                if not isinstance(value, str) or not value.strip():
                    continue
                path = Path(value)
                resolved = os.path.realpath(str(path if path.is_absolute() else Path(root) / path))
                if not _within(root, resolved):
                    if cn:
                        return f"路径 {value!r} 超出了长程编码阶段的根目录 {root!r}；请在阶段工作目录下解析任务路径"
                    return (
                        f"path {value!r} is outside the Long Horizon stage root {root!r}; "
                        "resolve task paths under the stage working directory"
                    )
        return None

    def _reject(self, ctx: AgentCallbackContext, name: str, reason: str) -> None:
        from jiuwenswarm.agents.harness.common.rails.permissions.permission_interrupt_rail import (
            mark_plan_hard_reject,
        )

        inputs = ctx.inputs
        tool_call = getattr(inputs, "tool_call", None)
        call_id = str(getattr(tool_call, "id", "") or "")
        message = f"[LONG_HORIZON_STAGE] {reason}"
        ctx.extra["_skip_tool"] = True
        inputs.tool_result = {"error": message}
        inputs.tool_msg = ToolMessage(content=message, tool_call_id=call_id)
        # Let the permission rail skip approval for a call already rejected.
        mark_plan_hard_reject(ctx)
        self._record(tool_call, name, getattr(inputs, "tool_args", None),
                     result={"error": message}, rendered=message, status="rejected")

    def _record(self, tool_call: Any, tool_name: Any, tool_args: Any, *, result: Any,
                rendered: Any, status: str | None) -> None:
        name = str(tool_name or getattr(tool_call, "name", "") or "")
        call_id = str(getattr(tool_call, "id", "") or "")
        if not name or not call_id or call_id in self._recorded_calls:
            return
        self._recorded_calls.add(call_id)
        arguments = tool_args if tool_args is not None else getattr(tool_call, "arguments", None)
        record = self._scope.record
        attempt = self._attempt
        record.add_event("chat.tool_call", {"tool_call": {
            "tool_call_id": call_id, "tool_name": name, "arguments": _tool_arguments(arguments),
        }}, attempt=attempt)
        payload: dict[str, Any] = {
            "tool_call_id": call_id,
            "tool_name": name,
            "result": _text_of(result),
            "rendered_result": rendered if isinstance(rendered, str) else _text_of(rendered),
        }
        raw_output = _structured_payload(result)
        if raw_output is not None:
            payload["raw_output"] = raw_output
        if status in ("rejected", "error"):
            payload.update(success=False, status=status, is_error=True)
        else:
            error_state = _infer_error(raw_output if raw_output is not None else result)
            if error_state is not None:
                payload["success"] = not error_state
                if error_state:
                    payload.update(status="error", is_error=True)
        if self._coding is not None:
            if name == "bash":
                cwd = self._coding.pending.get(call_id, str(self._scope.root))
                if status in ("rejected", "error"):
                    payload["cwd"] = cwd
                else:
                    payload.update(bash_result_fields(result, raw_output, cwd))
                if self._receipts is not None:
                    self._receipts.finish(call_id, _tool_arguments(arguments), payload)
            elif isinstance(getattr(result, "success", None), bool):
                payload.setdefault("success", result.success)
            self._coding.finish_tool(call_id, payload, _tool_arguments(arguments))
        record.add_event("chat.tool_result", {"tool_result": payload}, attempt=attempt)


def _rendered_text(inputs: Any, error: BaseException | None) -> str | None:
    """The tool result text the model actually read (same source as the history stream)."""
    try:
        from openjiuwen.core.single_agent.ability_manager import resolve_tool_result_text

        text = resolve_tool_result_text(inputs, error)
    except Exception:  # noqa: BLE001 - fall back to the tool message
        message = getattr(inputs, "tool_msg", None)
        text = getattr(message, "content", None)
    if text is None and error is not None:
        return str(error)
    return text if isinstance(text, str) or text is None else _text_of(text)


def _text_of(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        return str(value)


def _structured_payload(result: Any) -> Any | None:
    detailed = getattr(result, "detailed_output", None)
    if detailed is not None:
        return detailed
    if isinstance(result, (dict, list)):
        return result
    return None


def _infer_error(value: Any) -> bool | None:
    # Same success semantics as the session history stream (StreamEventRail).
    from jiuwenswarm.agents.harness.common.rails.stream_event_rail import _infer_tool_result_error

    try:
        return _infer_tool_result_error(value)
    except Exception:  # noqa: BLE001 - unknown stays unknown
        return None


__all__ = [
    "AFTER_TOOL_PRIORITY",
    "BEFORE_TOOL_PRIORITY",
    "SECTION_NAME",
    "StageScopeRail",
    "build_stage_scope_rail",
    "rebind_build_context",
]
