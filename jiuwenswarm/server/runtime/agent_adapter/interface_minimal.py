"""Independent minimal adapter over the public DeepAgent runtime."""
from __future__ import annotations

import asyncio
from contextlib import aclosing, asynccontextmanager
from copy import deepcopy
from dataclasses import dataclass, field, replace
import hashlib
import json
import os
import random
import re
import secrets
from pathlib import Path
from typing import Any, AsyncIterator

from agent_gateway.common.model_selection import ModelSelection
from openjiuwen.core.runner import Runner
from openjiuwen.core.single_agent import AgentCard
from openjiuwen.core.single_agent.rail.base import AgentCallbackContext
from openjiuwen.core.single_agent.skills.skill_manager import Skill
from openjiuwen.core.foundation.llm import UserMessage
from openjiuwen.core.sys_operation.cwd import get_cwd
from openjiuwen.harness.tools.base_tool import ToolOutput
from openjiuwen.core.session.interaction.interactive_input import InteractiveInput
from openjiuwen.core.session.agent import create_agent_session
from openjiuwen.core.session.checkpointer.noop import NoopCheckpointer
from openjiuwen.harness.rails.context_engineer.context_processor_rail import ContextProcessorRail
from openjiuwen.harness.rails.model_anomaly_detection_rail import ModelAnomalyDetectionRail
from openjiuwen.harness.schema.build_context import BuildContext
from openjiuwen.harness.schema.deep_agent_spec import ModelSpec, SysOperationSpec
from openjiuwen.harness.tools import BashTool, ReadFileTool, SkillTool
from openjiuwen.harness.tools.filesystem import EditFileTool, GlobTool, GrepTool, WriteFileTool

from jiuwenswarm.agents.harness.common.rails.interrupt.interrupt_helpers import build_permission_rail
from jiuwenswarm.agents.harness.common.rails.permissions.auto_config import is_auto_permission_enabled
from jiuwenswarm.agents.harness.common.rails.permissions.owner_scopes import setup_permission_context, cleanup_permission_context
from jiuwenswarm.agents.harness.common.rails.permissions.root_context import (
    RootDecisionContext, RootIntentTurnKind, build_root_intent_projection, put_root_decision_context_in_inputs,
)
from jiuwenswarm.agents.harness.common.rails.permissions.root_context_rail import RootContextRail, put_permission_owner_in_inputs
from jiuwenswarm.agents.harness.common.rails.permissions.root_permission_queue import RootPermissionQueue
from jiuwenswarm.agents.harness.common.rails.permissions.root_permission_queue_rail import (
    RootPermissionQueueRail, RootPermissionCompletionRail,
    bind_root_permission_request, reset_root_permission_request,
)
from jiuwenswarm.agents.harness.common.a4p.execution_context import AUTHORIZATION_EXECUTION_CONTEXTS, build_authorization_execution_context
from jiuwenswarm.agents.harness.common.rails.permissions.tool_permission_context import (
    TOOL_PERMISSION_CHANNEL_ID, TOOL_PERMISSION_REQUEST_ID,
)
from jiuwenswarm.agents.harness.common.rails.stream_event_rail import JiuSwarmStreamEventRail
from jiuwenswarm.agents.harness.minimal.attachments import MinimalAttachments, render_skill
from jiuwenswarm.agents.harness.minimal.prompt import (
    EDIT_FILE_GUIDANCE, SKILL_TOOL_DESCRIPTION, WRITE_FILE_DESCRIPTION, normal_bash_description,
)
from jiuwenswarm.agents.harness.minimal.spec import (
    RAILS_PROVIDER, TOOLS_PROVIDER, build_minimal_spec, register_minimal_spec_providers,
)
from jiuwenswarm.common.config import get_config, get_sandbox_endpoint, get_sandbox_runtime
from jiuwenswarm.common.agentos_runtime import AGENTOS_DEFAULT_WORKSPACE, is_agentos_runtime
from jiuwenswarm.common.eval_mode import NORMAL_MODE, is_eval_mode, is_normal_mode
from jiuwenswarm.common.model_catalog import ModelCatalog
from jiuwenswarm.common.model_routing_registry import ModelExecutionContext, ModelSelectionResolver
from jiuwenswarm.common.opencode_go import inject_session_into_selection, resolve_scope
from jiuwenswarm.common.runtime_workspace import bind_session_runtime_workspace, resolve_bound_runtime_workspace_paths
from jiuwenswarm.common.schema.agent import AgentRequest, AgentResponse, AgentResponseChunk
from jiuwenswarm.common.utils import get_agent_workspace_dir
from jiuwenswarm.runtime.checkpointer import ensure_persistent_checkpointer
from jiuwenswarm.server.runtime.agent_adapter.sysop_builder import create_local_sysop_card, create_sandbox_sysop_card
from jiuwenswarm.server.runtime.agent_adapter.permission_rail_group import PERMISSION_RAIL_TYPES
from jiuwenswarm.server.runtime.agent_adapter.permission_continuation import discard_permission_continuation
from jiuwenswarm.server.runtime.agent_adapter.user_turn import TEAM_USER_TURN_KEY, UserTurn
from jiuwenswarm.server.runtime.agent_adapter.sysop_builder import TurnOperationSpec
from jiuwenswarm.server.runtime.moa_retry import exception_chain
from jiuwenswarm.server.runtime.model_compiler_adapter import build_model_from_selection
from jiuwenswarm.server.utils.stream_utils import parse_stream_chunk


def _evaluation_root(params: dict[str, Any]) -> str | None:
    """Use an existing task directory inside the user's mounted AgentOS workspace."""
    cwd = params.get("cwd")
    if not (is_eval_mode() and is_agentos_runtime() and isinstance(cwd, str)):
        return None
    root = Path(AGENTOS_DEFAULT_WORKSPACE)
    path = Path(cwd)
    trusted = params.get("trusted_dirs")
    if not isinstance(trusted, list) or cwd not in trusted or path == root or not path.is_relative_to(root):
        return None
    try:
        if path.resolve(strict=True) == path and path.is_dir():
            return str(path)
    except (OSError, ValueError, RuntimeError):
        pass
    return None


class _EvaluationModelRail(ModelAnomalyDetectionRail):
    """Count transient failures per model request across multi-step tasks."""

    async def on_model_exception(self, ctx: AgentCallbackContext) -> None:
        # Only extend retries for a structured, short-lived provider rate limit.
        limited = any(
            getattr(error, "status_code", None) == 429 and str(getattr(error, "code", "")) == "1302"
            for error in exception_chain(ctx.exception)
        )
        if not limited:
            await super().on_model_exception(ctx)
            return
        previous = self.transient_max_retries, self.transient_base_delay_seconds
        try:
            self.transient_max_retries = 5
            self.transient_base_delay_seconds = random.uniform(0.25, 0.75)
            await super().on_model_exception(ctx)
        finally:
            self.transient_max_retries, self.transient_base_delay_seconds = previous

    async def after_model_call(self, ctx: AgentCallbackContext) -> None:
        await super().after_model_call(ctx)
        if ctx.exception is None:
            self.transient_retry_count = 0


def _normalize_session_id(session_id: str | None) -> str:
    return str(session_id or "").strip()


class _NormalBashTool(BashTool):
    """Keep the raw tool output and omit only the exact command echo in model text."""

    async def invoke(self, inputs: dict[str, Any], **kwargs: Any) -> ToolOutput:
        result = await super().invoke(inputs, **kwargs)
        self._mark_echo(result, inputs)
        return result

    async def stream(self, inputs: dict[str, Any], **kwargs: Any) -> AsyncIterator[ToolOutput]:
        async with aclosing(super().stream(inputs, **kwargs)) as results:
            async for result in results:
                self._mark_echo(result, inputs)
                yield result

    @staticmethod
    def _mark_echo(result: ToolOutput, inputs: dict[str, Any]) -> None:
        command = inputs.get("command")
        if isinstance(command, str) and isinstance(result.data, dict) and "content" in result.data:
            # Keep concurrent calls separate and the original serialized result intact.
            result._normal_command = command.strip()

    def render_for_llm(self, output: ToolOutput) -> str:
        text = super().render_for_llm(output)
        command = getattr(output, "_normal_command", None)
        if command:
            echo = f"Command: {command}\n"
            start = text.find(echo + "Stdout: ")
            if start == 0 or (start > 0 and text[start - 1] == "\n"):
                return text[:start] + text[start + len(echo):]
        return text


class _SandboxEvalBashTool(_NormalBashTool):
    """The SDK saves large output on the host, outside the tool sandbox."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._jobs = {}
        self.card.input_params = deepcopy(self.card.input_params)
        props = self.card.input_params["properties"]
        props["job_id"] = {
            "type": "string",
            "description": 'Poll a continuing job with command="" instead of running it again.',
        }
        props["timeout"]["description"] = (
            "Foreground wait in seconds (default 20). Slow commands can continue "
            "as jobs within the sandbox limit. Poll the returned job_id."
        )
        props["max_output_chars"]["description"] = (
            "Output budget (default 50000 chars). Long output keeps the start and tail, "
            "including stderr. Use a smaller budget for targeted reads. Deployment limits apply."
        )

    def _parse_inputs(self, inputs: dict[str, Any]) -> Any:
        # The SDK caps even explicit sizes at 20k by default. Keep caller and
        # deployment overrides under SDK control, without changing process env.
        if "max_output_chars" in inputs or os.getenv("BASH_TOOL_MAX_OUTPUT_CHARS"):
            return super()._parse_inputs(inputs)
        return replace(super()._parse_inputs(inputs), max_output_chars=50_000)

    def _budget(self, inputs):
        limit = self._parse_inputs(inputs).max_output_chars
        if not os.getenv("BASH_TOOL_MAX_OUTPUT_CHARS") and limit == 20000:
            try:
                limit = max(limit, min(50000, int(inputs.get("max_output_chars", limit))))
            except (TypeError, ValueError):
                pass
        return limit

    @staticmethod
    def _clip(result, limit):
        data = result.data
        if not limit or not isinstance(data, dict) or not isinstance(data.get("content"), str):
            return result
        raw = data["content"]
        if len(raw) <= limit:
            return result

        def trim(s, size):
            if size <= 0:
                return ""
            if len(s) <= size:
                return s
            marker = "\n... [truncated] ...\n"
            if size <= len(marker):
                return s[-size:]
            head = (size - len(marker)) // 3
            return s[:head] + marker + s[-(size - len(marker) - head):]

        command = getattr(result, "_normal_command", "")
        header, sep, body = raw.partition(f"Command: {command}\nStdout: ")
        merged, footer, code = body.rpartition("\nExit Code: ")
        stdout, tag, stderr = merged.rpartition("\n\nStderr: ")
        if sep and tag and footer and len(code) < 32:
            # Reserve half for the error stream and give unused space back to stdout.
            err_size = min(len(stderr), max(limit // 2, limit - len(stdout)))
            text = (header + sep + trim(stdout, limit - err_size) + tag
                    + trim(stderr, err_size) + footer + code)
        else:
            text = trim(raw, limit)
        data["content"] = text
        if result.error == raw:
            result.error = text
        return result

    async def _execute(self, inputs, kwargs):
        # Ask Core for both streams instead of a host-only preview, then
        # bound the output before it reaches tool history or a pending job.
        limit = self._budget(inputs)
        result = await super().invoke(dict(inputs, max_output_chars=0), **kwargs)
        return self._clip(result, limit)

    async def _poll(self, key, wait):
        task = self._jobs[key][1]
        done, _ = await asyncio.wait({task}, timeout=wait)
        if not done:
            return ToolOutput(success=True, data={"content": (
                'Command still running. Do not restart or consume unfinished output. '
                f'Check progress or poll bash: {{"command":"","job_id":"{key}"}}'
            )})
        self._jobs.pop(key, None)
        return task.result()

    async def invoke(self, inputs, **kwargs):
        if "job_id" in inputs:
            key = inputs["job_id"]
            if not isinstance(key, str) or key not in self._jobs:
                return ToolOutput(success=False, error="Unknown or finished job_id in this session.")
            if inputs.get("command"):
                return ToolOutput(success=False, error=(
                    f'Command not run. Poll only: {{"command":"","job_id":"{key}"}}. '
                    'For a separate command omit job_id.'
                ))
            return await self._poll(key, 5)
        p = self._parse_inputs(inputs)
        identity = (p.command, p.workdir or get_cwd(), p.shell_type)
        for key, (other, _) in self._jobs.items():
            if identity == other:
                return await self._poll(key, 3)
        if not p.command or p.run_in_background:
            return await super().invoke(inputs, **kwargs)
        # Yield control earlier by default without shortening the command's
        # existing execution budget. Respect explicit waits and deployment caps.
        wait = p.timeout if "timeout" in inputs else min(20, p.timeout)
        hard = p.timeout if "timeout" in inputs else self._resolve_timeout(p.timeout + 300)
        if hard <= p.timeout or len(self._jobs) >= 4:
            return await self._execute(inputs, kwargs)
        key = secrets.token_hex(6)
        task = asyncio.create_task(self._execute(dict(inputs, timeout=hard), kwargs))
        self._jobs[key] = (identity, task)
        try:
            return await self._poll(key, wait)
        except asyncio.CancelledError:
            self._jobs.pop(key, None)
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            raise

    async def close_jobs(self):
        tasks = [task for _, task in self._jobs.values()]
        self._jobs.clear()
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def stream(self, inputs, **kwargs):
        if "job_id" in inputs:
            yield await self.invoke(inputs, **kwargs)
            return
        budget = self._budget(inputs)
        async with aclosing(super().stream(dict(inputs, max_output_chars=0), **kwargs)) as results:
            async for result in results:
                yield self._clip(result, budget)

    def render_for_llm(self, output: Any) -> str:
        text = super().render_for_llm(output)
        return re.sub(
            r"(?m)^(Stdout: <persisted-output>\nOutput too large \([0-9.]+[KMG]?B\)\.) "
            r"Full output saved to: /tmp/openjiuwen_bash_outputs-\d+/bash_[0-9a-f]{12}\.txt(?=\n\nPreview \(first )",
            r"\1 Preview only. Read a bounded range from the original input for more detail.",
            text,
            count=1,
        )


_EVAL_FILE_GUIDANCE = (
    "Work directly in the current directory. Inspect related inputs together, selecting the fields needed. "
    "For data or document tasks, prefer one reproducible script to many shell probes: process the inputs, "
    "produce the requested artifacts and check them against the requirements in the same run. "
    "Print compact diagnostics. Fix specific failures, then recheck affected outputs. "
    "Once all requirements are verified, stop calling tools and report the result concisely.\n"
    "Read an existing file in full before overwriting it with write_file. "
    "Prefer edit_file for targeted changes. Read a file before editing it unless "
    "you just created or edited it in this session."
)


def _configure_eval_tools(tools):
    for tool in tools:
        card = tool.card
        if card.name == "bash":
            card.description = (
                "Fresh shell in the current workspace. Use relative paths. Use workdir only to change directory. "
                "Batch related checks in one command or script, preserve exit codes and print concise results. "
                'For a running job, poll with command="" and job_id. '
                "For explicit run_in_background, log to a file and track the PID. "
                "Respect permissions and leave changes uncommitted unless requested."
            )
        elif card.name == "read_file":
            card.description = (
                "Read a file. Text includes line numbers. offset skips lines (0 starts at the first line)."
            )
        elif card.name == "edit_file":
            card.description = (
                "Replace exact text in an existing file. Use a unique old_string "
                "unless replacing all matches. Reread if the file changed."
            )
            from .normal_file_recovery import EvalEditor

            if isinstance(tool, EvalEditor):
                tool.direct_edit = True
            else:
                card.description += " Read the target with read_file first."
        elif card.name == "write_file":
            card.description = "Create or fully replace a file. Read all lines before overwriting existing content."
            if "retry_id" in card.input_params["properties"]:
                card.description += (
                    " To reuse a draft after reading, use file_path and retry_id (omit content). "
                    "For new text use file_path and content (omit retry_id)."
                )


def _build_session_tools(operation: Any, get_skills: Any, *, sandboxed: bool = False) -> list[Any]:
    """Build the Minimal tool set.

    Evaluation mode keeps the file and shell tools: the skill tool belongs to
    the skill library, which unattended dataset runs do not use.

    Args:
        operation: Resolved system operation bound to this session.
        get_skills: Callable returning the enabled skill list for SkillTool.
        sandboxed: Whether the operation uses an isolated sandbox.
    """
    # The pinned Core builds an invalid ripgrep command on Windows PowerShell.
    search_tool = "bash" if os.name == "nt" else "grep"
    evaluation = sandboxed and is_eval_mode()
    write_description = WRITE_FILE_DESCRIPTION.format(search_tool=search_tool)
    if evaluation and os.getenv("JIUWENSWARM_EVAL_FILE_RECOVERY", "1") == "1":
        from .normal_file_recovery import EvalEditor, EvalReader, EvalWriter

        reader = EvalReader(operation, language="en", enable_image_multimodal=True)
        edit_tool = EvalEditor(reader)
        write_tool = EvalWriter(reader)
        write_description += " " + EvalWriter.RETRY_GUIDANCE
    else:
        reader = ReadFileTool(operation, language="en", enable_image_multimodal=True)
        edit_tool = EditFileTool(operation, language="en")
        write_tool = WriteFileTool(operation, language="en")
    shell = _SandboxEvalBashTool if evaluation else _NormalBashTool
    tools = [shell(operation, language="en"), reader]
    tools[0].card.description = normal_bash_description(
        tools[0].card.description, sandboxed=evaluation
    )
    if search_tool == "bash":
        for tool in tools:
            tool.card.description = tool.card.description.replace("grep to locate text", "bash to locate text")
    if evaluation:
        tools[0].card.description += (
            "\n- Group related read-only checks into one bounded command. Inspect file names and sizes first. "
            "For large inputs, select the relevant rows, columns or line ranges at the source. "
            "If output is truncated, narrow the read instead of opening a host temporary preview path."
        )
    edit_tool.card.description = EDIT_FILE_GUIDANCE.format(search_tool=search_tool) + edit_tool.card.description
    tools.append(edit_tool)
    if search_tool == "grep":
        tools.append(GrepTool(operation, language="en"))
    tools.append(GlobTool(operation, language="en"))
    write_tool.card.description = write_description
    tools.append(write_tool)
    if evaluation:
        _configure_eval_tools(tools)
    if not is_eval_mode():
        skill_tool = SkillTool(operation, get_skills=get_skills, language="en")
        skill_tool.card.description = SKILL_TOOL_DESCRIPTION
        tools.append(skill_tool)
    return tools


@dataclass
class _MinimalSession:
    agent: Any
    paths: Any
    operation_id: str | None
    attachments: MinimalAttachments
    model_identity: str
    operation: Any
    sandboxed: bool
    permission_queue: RootPermissionQueue
    permission: Any
    prewarm_sandbox: tuple[dict[str, Any], dict[str, Any]] | None = None
    trusted_history: list[Any] = field(default_factory=list)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    task: asyncio.Task | None = None
    pending: list[dict[str, Any]] = field(default_factory=list)
    job_shell: _SandboxEvalBashTool | None = None


class MinimalAdapter:
    """Own Minimal assembly and sessions without constructing a Code/Work adapter."""

    def __init__(self) -> None:
        self._sessions: dict[str, _MinimalSession] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self._config_cache: dict[str, Any] = {}
        self._catalog: ModelCatalog | None = None
        self._model_template: tuple[Any, ModelSpec] | None = None
        self._overrides: dict[str, Any] = {}
        self._skill_manager: Any = None
        self._permissions_changed_notifier: Any = None
        self._instance: Any = None
        self._model_selection_can_access: Any = None

    def set_skill_manager(self, manager: Any) -> None:
        self._skill_manager = manager

    def set_permissions_changed_notifier(self, notifier: Any) -> None:
        self._permissions_changed_notifier = notifier

    async def create_instance(
        self, config: dict[str, Any] | None = None, *, mode: str = NORMAL_MODE,
        sub_mode: str | None = None, agent_definition: dict[str, Any] | None = None,
    ) -> None:
        if not is_normal_mode(mode) or sub_mode:
            raise ValueError("MinimalAdapter only supports normal")
        if agent_definition is not None:
            raise ValueError("normal does not accept custom Agent definitions")
        self._overrides = deepcopy(config or {})
        self._config_cache = get_config()
        self._catalog = None
        self._model_template = None
        register_minimal_spec_providers()
        if not is_eval_mode():
            await ensure_persistent_checkpointer()

    async def prepare_session(
        self,
        *,
        session_id: str,
        channel_id: str,
        mode: str,
        project_dir: str | None = None,
        speculative_prewarm: bool = False,
    ) -> None:
        """Prepare a new Normal conversation with an already known project root."""
        if not is_normal_mode(mode) or not speculative_prewarm or not project_dir:
            raise ValueError("Normal prewarming requires a new session with a project directory")
        await self._session(AgentRequest(
            request_id="", session_id=session_id, channel_id=channel_id,
            params={"mode": NORMAL_MODE, "project_dir": project_dir},
        ), restore_history=False)

    def get_session_workspace_paths(self, session_id: str) -> Any:
        state = self._sessions.get(_normalize_session_id(session_id))
        return state.paths if state is not None else None

    def has_session_runtime(self, session_id: str | None = None) -> bool:
        """Report retained sessions and in-progress creation to the Host."""
        if session_id is None:
            return bool(self._sessions) or any(lock.locked() for lock in self._locks.values())
        sid = _normalize_session_id(session_id)
        lock = self._locks.get(sid)
        return sid in self._sessions or bool(lock is not None and lock.locked())

    @asynccontextmanager
    async def _request_session(self, request: AgentRequest, inputs: dict[str, Any] | None = None):
        request = replace(request, session_id=_normalize_session_id(request.session_id))
        # An idle cleanup can win after _session() returns. Retry admission
        # rather than dispatching onto that retired Agent and system operation.
        resolved = self._resolve_model_selection(request) if is_eval_mode() else None
        while True:
            if resolved is None:
                state = await self._session(request, inputs)
            else:
                try:
                    state = await self._session(request, inputs, resolved=resolved)
                except BaseException:
                    await self.cleanup_session_adapter(request.session_id)
                    raise
            await state.lock.acquire()
            if self._sessions.get(request.session_id) is state:
                break
            state.lock.release()
        try:
            yield state, resolved
        finally:
            state.lock.release()
            if is_eval_mode():
                await self.cleanup_session_adapter(request.session_id)

    async def _discard_pending(self, session_id: str, state: _MinimalSession) -> None:
        keys = state.permission_queue.snapshot_scope(root_session_id=session_id)
        if not keys:
            state.pending.clear()
            return
        # Single-round DeepAgent persists its Session after each request. Load
        # that exact checkpoint; the common helper validates the paused calls
        # and appends cancellation results without executing the old tools.
        session = create_agent_session(session_id=session_id, card=state.agent.card)
        await session.pre_run(inputs={"conversation_id": session_id})
        try:
            discarded = await discard_permission_continuation(
                state.agent, session_id, session_id, keys, session=session,
            )
            if not discarded:
                raise RuntimeError("Minimal pending approval could not be safely discarded")
            await session.commit()
            state.permission_queue.cancel_snapshot(keys)
            state.pending.clear()
        finally:
            await session.post_run()

    async def cancel_session_tasks(self, session_id: str) -> int:
        """Cancel and join this session's active request before Host cleanup."""
        state = self._sessions.get(_normalize_session_id(session_id))
        if state is None:
            return 0
        await state.agent.abort()
        task = state.task
        if task is None or task is asyncio.current_task() or task.done():
            return 0
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        return 1

    async def cleanup_session_adapter(self, session_id: str | None) -> bool:
        """Release one idle session without deleting its persisted history."""
        sid = _normalize_session_id(session_id)
        lock = self._locks.get(sid)
        if lock is None:
            return False
        async with lock:
            state = self._sessions.get(sid)
            if state is not None and state.lock.locked():
                return False
            if state is not None:
                async with state.lock:
                    await self._stop_session(sid, state)
        # A waiter already owns a reference to this lock; preserve it until all
        # admitted creators have settled so another lock cannot split admission.
        if not lock.locked() and not any(not waiter.done() for waiter in (getattr(lock, "_waiters", None) or ())):
            self._locks.pop(sid, None)
        return state is not None

    async def _stop_session(self, sid: str, state: _MinimalSession) -> None:
        from jiuwenswarm.agents.harness.common.a4p.preflight import unregister_preflight_rail

        await self._discard_pending(sid, state)
        try:
            if state.job_shell is not None:
                await state.job_shell.close_jobs()
            await state.agent.stop()
        finally:
            unregister_preflight_rail(sid)
            if state.operation_id is not None:
                Runner.resource_mgr.remove_sys_operation(state.operation_id)
            self._sessions.pop(sid)
            if self._instance is state.agent:
                self._instance = next((item.agent for item in self._sessions.values()), None)

    def _resolve_model_selection(self, request: AgentRequest) -> tuple[Any, str]:
        from jiuwenswarm.server.runtime.session.model_selection_store import get_session_model_selection

        params = request.params or {}
        raw = params.get("model_selection")
        selection = ModelSelection.model_validate(raw) if isinstance(raw, dict) else None
        sid = _normalize_session_id(request.session_id)
        stored = get_session_model_selection(sid) if sid else None
        if is_eval_mode():
            if self._catalog is None:
                self._catalog = ModelCatalog(self._config_cache)
            resolver = ModelSelectionResolver(self._catalog)
        else:
            resolver = ModelSelectionResolver(ModelCatalog(self._config_cache))
        resolved = resolver.resolve(selection, ModelExecutionContext(
            session_selection=stored,
            legacy_model_name=str(params.get("model_name") or "").strip() or None,
            can_access=self._model_selection_can_access,
        ))
        identity = hashlib.sha256(resolved.model_dump_json().encode()).hexdigest()
        scope = resolve_scope(sid)
        return inject_session_into_selection(resolved, scope), identity

    def _build_model(self, selection: Any) -> Any:
        """Reuse compilation only for equal resolved settings, including session headers."""
        if not is_eval_mode():
            return build_model_from_selection(selection)
        if self._model_template is not None and self._model_template[0] == selection:
            return self._model_template[1].model_copy(deep=True).build()
        model = build_model_from_selection(selection)
        spec = ModelSpec(model_client_config=model.model_client_config, model_request_config=model.model_config)
        self._model_template = (selection, spec.model_copy(deep=True))
        return model

    def _affinity_config(self, model: Any) -> Any:
        from jiuwenswarm.server.runtime.agent_adapter.interface_deep import _deep_agent_kv_cache_affinity_config
        return _deep_agent_kv_cache_affinity_config(self._config_cache, model)

    def _context_config(self, model: Any) -> Any:
        # These are shared configuration functions, not a Work adapter build.
        from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
            _ContextEngineModelState, _deep_agent_context_engine_config_for_model,
        )
        config = _deep_agent_context_engine_config_for_model(
            self._config_cache.get("react") or {},
            model_state=_ContextEngineModelState(
                full_config=self._config_cache, model=model,
                model_name=model.model_config.model_name, config_base=self._config_cache,
            ),
        )
        if is_eval_mode() and hasattr(config, "enable_iteration_checkpoint"):
            config = config.model_copy(update={"enable_iteration_checkpoint": False})
        # Compression remains active; optional recall tools/instructions would
        # exceed this profile's explicit tools and short system prompt.
        return config.model_copy(update={
            "enable_reload": False,
            "compression_recall_config": config.compression_recall_config.model_copy(update={"enabled": False}),
        })

    def _compression_rail(self) -> ContextProcessorRail:
        config = (self._config_cache.get("react") or {}).get("context_engine_config") or {}
        processors = []
        for key, name in (
            ("message_summary_offloader_config", "MessageSummaryOffloader"),
            ("dialogue_compressor_config", "DialogueCompressor"),
            ("current_round_compressor_config", "CurrentRoundCompressor"),
            ("round_level_compressor_config", "RoundLevelCompressor"),
        ):
            if config.get(key):
                processors.append((name, config[key]))
        return ContextProcessorRail(processors=processors or None, preset=True)

    def _skills(self, **_kwargs: Any) -> list[Skill]:
        if self._skill_manager is None:
            return []
        skills = []
        for name in self._skill_manager.list_enabled_skill_names():
            meta = self._skill_manager.get_skill_meta(name)
            if meta:
                skills.append(Skill(name=name, description=meta.get("description") or "",
                                    directory=Path(meta["skill_dir"])))
        return skills

    def _permission_rail(self, *, model: Any, sid: str, paths: Any, operation: Any, channel: str) -> Any:
        if is_eval_mode():
            return None
        rail = build_permission_rail(
            self._config_cache, llm=model, model_name=model.model_config.model_name,
            session_id=sid, workspace_root=paths.runtime_workspace_root,
            sys_operation=operation, channel_id=channel,
            permissions_changed_notifier=self._permissions_changed_notifier,
            enable_auto_permission=is_auto_permission_enabled(self._config_cache.get("permissions") or {}),
        )
        if (self._config_cache.get("permissions") or {}).get("enabled") and rail is None:
            raise RuntimeError("Enabled Minimal permission checks could not be initialized")
        return rail

    async def _skill_attachment(self, selectors: list[str]) -> str:
        if not selectors:
            return ""
        if self._skill_manager is None:
            raise ValueError("Selected skills are unavailable")
        available = {skill.name for skill in await asyncio.to_thread(self._skills)}
        blocks = []
        for name in dict.fromkeys(selectors):
            if name not in available:
                raise ValueError(f"Selected skill is unavailable: {name}")
            meta = await asyncio.to_thread(self._skill_manager.get_skill_meta, name)
            path = Path(meta["skill_file"])
            body = await asyncio.to_thread(path.read_text, encoding="utf-8")
            blocks.append(render_skill(name, str(path), body))
        return "\n\n".join(blocks)

    async def _session(
        self, request: AgentRequest, inputs: dict[str, Any] | None = None, *, restore_history: bool = True,
        resolved: tuple[Any, str] | None = None,
    ) -> _MinimalSession:
        sid = _normalize_session_id(request.session_id)
        if not sid:
            raise ValueError("normal requires a session_id")
        lock = self._locks.setdefault(sid, asyncio.Lock())
        async with lock:
            state = self._sessions.get(sid)
            if state is not None and (state.prewarm_sandbox is None or not restore_history):
                return state
            sandbox_config = get_config()
            endpoint = get_sandbox_endpoint(config=sandbox_config)
            runtime = get_sandbox_runtime(config=sandbox_config)
            if state is not None:
                if state.prewarm_sandbox == (endpoint, runtime):
                    state.prewarm_sandbox = None
                    return state
                async with state.lock:
                    await self._stop_session(sid, state)
            selection, identity = resolved or self._resolve_model_selection(request)
            model = self._build_model(selection)
            params = request.params or {}
            metadata = request.metadata or {}
            effective = inputs or {}
            # Bind the same effective root that request validation will use.
            # Host admission can clear project_dir for the default project,
            # while the facade still accepts a legacy workspace_dir override.
            # Do not revive an override rejected by the facade's mkdir check.
            workspace = effective.get("workspace_dir") if inputs is not None else params.get("workspace_dir")
            candidates = (
                effective.get("project_dir"), params.get("project_dir"), metadata.get("project_dir"),
                self._overrides.get("project_dir"), workspace,
            )
            project = next((value for value in candidates if str(value or "").strip()), None)
            if not project and runtime.get("enabled"):
                project = _evaluation_root(params)
            paths = bind_session_runtime_workspace(
                internal_workspace_dir=get_agent_workspace_dir(), project_dir=project, session_id=sid,
            )
            if runtime.get("enabled"):
                if not endpoint.get("url") or not endpoint.get("type"):
                    raise RuntimeError("Enabled sandbox requires an endpoint and type")
                card = create_sandbox_sysop_card(
                    endpoint["url"], endpoint["type"], project_dir=paths.runtime_workspace_root,
                    files_runtime=runtime.get("files"), excluded_commands=runtime.get("excluded_commands"),
                    fallback_on_failure=False, isolation_custom_id=sid,
                )
            else:
                card = create_local_sysop_card()
            if card is None:
                raise RuntimeError("Minimal system operation could not be initialized")
            card.id = "minimal.sysop." + hashlib.sha256(sid.encode()).hexdigest()[:24]
            spec_type = TurnOperationSpec if is_eval_mode() else SysOperationSpec
            op_spec = spec_type(id=card.id, mode=card.mode, work_config=card.work_config,
                                gateway_config=card.gateway_config)
            operation_id = None if isinstance(op_spec, TurnOperationSpec) else card.id
            operation = op_spec.resolve()
            cwd = str(paths.cwd)
            sandboxed = bool(runtime.get("enabled"))
            attachments = MinimalAttachments(cwd=cwd, shell=(
                "auto (use bash.shell_type to select explicitly)" if sandboxed
                else "auto (PowerShell or Git Bash on Windows)" if os.name == "nt"
                else "auto (POSIX shell; use bash.shell_type for Bash)"
            ), platform_name="sandbox" if sandboxed else None)
            tools = _build_session_tools(operation, self._skills, sandboxed=sandboxed)
            try:
                permission = self._permission_rail(
                    model=model, sid=sid, paths=paths, operation=operation,
                    channel=request.channel_id or "web",
                )
            except BaseException:
                if operation_id is not None:
                    Runner.resource_mgr.remove_sys_operation(operation_id)
                raise
            queue = RootPermissionQueue()
            if is_eval_mode():
                # Evaluation runs are unattended: no approval rails or
                # permission gate; the stream rail keeps the queue object but
                # never has to drain it.
                rails = [attachments, self._compression_rail(), _EvaluationModelRail(),
                         JiuSwarmStreamEventRail(root_permission_queue=queue,
                                                 project_interruption_snapshots=True,
                                                 checkpoint_model_steps=False)]
            else:
                rails = [attachments, self._compression_rail(),
                         RootPermissionQueueRail(queue),
                         RootContextRail(root_permission_queue=queue, sys_operation=operation, sandboxed=sandboxed),
                         RootPermissionCompletionRail(queue),
                         JiuSwarmStreamEventRail(root_permission_queue=queue, project_interruption_snapshots=True)]
                if permission is not None:
                    rails.append(permission)
            spec = build_minimal_spec(
                model=model, card=AgentCard(id="jiuwenswarm.minimal", name="JiuwenSwarm"),
                sys_operation=op_spec, cwd=cwd, context_engine_config=self._context_config(model),
                kv_cache_affinity_config=self._affinity_config(model),
                max_iterations=(self._config_cache.get("react") or {}).get("max_iterations"),
            )
            if sandboxed and is_eval_mode():
                spec.system_prompt += "\n\n" + _EVAL_FILE_GUIDANCE
            context = BuildContext(language="en", tool_owner_id=f"minimal:{sid}", extras={
                TOOLS_PROVIDER: tools, RAILS_PROVIDER: rails,
            })
            agent = None
            try:
                agent = spec.build(context)
                await agent.ensure_initialized()
                if restore_history and not is_eval_mode():
                    from jiuwenswarm.agents.harness.common.session_ops_service import warmup_session_context
                    await warmup_session_context(deep_agent=agent, session_id=sid,
                                                 history_before_request_id=request.request_id)
            except BaseException:
                try:
                    if agent is not None:
                        await agent.stop()
                finally:
                    from jiuwenswarm.agents.harness.common.a4p.preflight import unregister_preflight_rail
                    unregister_preflight_rail(sid)
                    if operation_id is not None:
                        Runner.resource_mgr.remove_sys_operation(operation_id)
                raise
            state = _MinimalSession(agent, paths, operation_id, attachments, identity, operation, sandboxed, queue, permission)
            if not restore_history:
                state.prewarm_sandbox = deepcopy((endpoint, runtime))
            if isinstance(tools[0], _SandboxEvalBashTool):
                state.job_shell = tools[0]
            self._sessions[sid] = state
            self._instance = agent
            return state

    @staticmethod
    async def _stream_turn(state: _MinimalSession, sid: str, inputs: dict[str, Any]) -> AsyncIterator[Any]:
        """Own the injected Session without changing the process-wide checkpointer."""
        from jiuwenswarm.server.runtime.session.kv_cache.kv_cache_application_runtime import (
            get_kv_cache_runtime,
        )

        session = None
        try:
            evaluation = is_eval_mode()
            runtime = get_kv_cache_runtime()
            if evaluation or runtime is not None:
                # Core-created turns lack the application runtime. Only one-shot evaluations skip history.
                turn_session = create_agent_session(
                    session_id=sid,
                    card=state.agent.card,
                    checkpointer=NoopCheckpointer() if evaluation else None,
                    kv_cache_runtime=runtime,
                )
                await turn_session.pre_run(inputs=inputs)
                session = turn_session
            stream = state.agent.stream(inputs, session=session) if session is not None else state.agent.stream(inputs)
            async with aclosing(stream):
                async for chunk in stream:
                    yield chunk
        finally:
            try:
                if state.job_shell is not None:
                    await state.job_shell.close_jobs()
            finally:
                if session is not None:
                    await session.post_run()

    async def process_message_stream_impl(
        self, request: AgentRequest, inputs: dict[str, Any],
    ) -> AsyncIterator[AgentResponseChunk]:
        request = replace(request, session_id=_normalize_session_id(request.session_id))
        async with self._request_session(request, inputs) as (state, resolved):
            selection, identity = resolved or self._resolve_model_selection(request)
            if identity != state.model_identity:
                model = self._build_model(selection)
                permission = self._permission_rail(model=model, sid=request.session_id, paths=state.paths,
                                                   operation=state.operation, channel=request.channel_id or "web")
                state.agent.strip_rails_by_type(PERMISSION_RAIL_TYPES)
                if permission is not None:
                    state.agent.add_rail(permission)
                state.permission = permission
                # The pinned SDK replaces only the supplied rail types, and
                # stream() initializes pending rails before the next round.
                state.agent.configure(replace(state.agent.deep_config,
                    model=model, context_engine_config=self._context_config(model),
                    kv_cache_affinity_config=self._affinity_config(model),
                    rails=[self._compression_rail()],
                    max_iterations=(self._config_cache.get("react") or {}).get("max_iterations"),
                ))
                state.model_identity = identity
            state.task = asyncio.current_task()
            channel_token = TOOL_PERMISSION_CHANNEL_ID.set(request.channel_id or "web")
            request_token = TOOL_PERMISSION_REQUEST_ID.set(request.request_id or "")
            owner_token = setup_permission_context(request)
            root_token = bind_root_permission_request(root_session_id=request.session_id,
                request_id=request.request_id, enabled=True, queue=state.permission_queue)
            authorization = build_authorization_execution_context(
                request, agent_id="jiuwenswarm.minimal", mode=NORMAL_MODE,
            )
            AUTHORIZATION_EXECUTION_CONTEXTS.activate(authorization)
            answer = None
            try:
                turn = inputs.get(TEAM_USER_TURN_KEY)
                if not isinstance(turn, UserTurn):
                    turn = UserTurn(text=inputs.get("query", ""), channel=request.channel_id or "web",
                                    language="en", files={}, skills=(request.params or {}).get("skills"))
                if not isinstance(turn.text, InteractiveInput):
                    await self._discard_pending(request.session_id, state)
                paths = resolve_bound_runtime_workspace_paths(
                    state.paths, project_dir=inputs.get("project_dir"),
                    workspace_dir=inputs.get("workspace_dir"), cwd=inputs.get("cwd"),
                )
                if str(paths.cwd) != state.attachments.cwd:
                    state.attachments.cwd = str(paths.cwd)
                    state.agent.configure(replace(state.agent.deep_config, cwd=str(paths.cwd), rails=[]))
                from openjiuwen.core.sys_operation.cwd import init_cwd
                init_cwd(str(paths.cwd), project_root=str(state.paths.runtime_workspace_root),
                         workspace=str(state.paths.runtime_workspace_root))
                if state.permission is not None:
                    from jiuwenswarm.agents.harness.common.rails.interrupt.interrupt_helpers import apply_permission_trusted_dirs
                    apply_permission_trusted_dirs(state.permission, trusted_dirs=turn.trusted_dirs,
                                                  project_dir=str(state.paths.runtime_workspace_root))
                body = await self._skill_attachment(turn.resolved_skills)
                if turn.files:
                    body += "\nAttached files:\n" + json.dumps(turn.files, ensure_ascii=False)
                state.attachments.prepare(str(request.request_id), body)
                sdk_inputs = {"query": turn.text, "conversation_id": request.session_id}
                if inputs.get("run"):
                    sdk_inputs["run"] = inputs["run"]
                if isinstance(turn.text, InteractiveInput):
                    incoming = turn.text
                    if incoming.interrupt_answers:
                        if incoming.user_inputs or incoming.raw_inputs is not None or len(incoming.interrupt_answers) != 1:
                            raise ValueError("Minimal requires exactly one permission answer")
                        interrupt_id, value = next(iter(incoming.interrupt_answers.items()))
                        head = state.pending[0] if state.pending else {}
                        if interrupt_id != head.get("interrupt_id"):
                            raise ValueError("Minimal permission answer does not match the current question")
                        incoming = InteractiveInput()
                        incoming.update(head["request_id"], value)
                    answer = state.permission_queue.reserve_answer(request.session_id, incoming)
                    sdk_inputs["query"] = answer.interactive_input
                    decision = answer.card.root_context
                else:
                    projection = build_root_intent_projection(state.trusted_history,
                        context_available=True, current_text=turn.text, current_request_id=request.request_id,
                        current_kind=RootIntentTurnKind.FRESH)
                    decision = RootDecisionContext(request.session_id, request.request_id, request.channel_id or "web",
                                                   projection.turns, projection.auto_review_block_reason)
                    if isinstance(turn.text, str):
                        state.trusted_history.append(UserMessage(content=turn.text))
                        state.trusted_history[:] = state.trusted_history[-20:]
                sdk_inputs = put_root_decision_context_in_inputs(sdk_inputs, decision)
                from jiuwenswarm.agents.harness.common.rails.permissions.owner_scopes import TOOL_PERMISSION_CONTEXT
                sdk_inputs = put_permission_owner_in_inputs(sdk_inputs, TOOL_PERMISSION_CONTEXT.get())
                completed = False
                interruptions = []
                stream = self._stream_turn(state, request.session_id, sdk_inputs)
                async with aclosing(stream):
                    async for chunk in stream:
                        chunk_type = chunk.get("type") if isinstance(chunk, dict) else getattr(chunk, "type", None)
                        if chunk_type == "__interaction__":
                            interruptions.append(chunk)
                            continue
                        payload = parse_stream_chunk(chunk)
                        if payload is None:
                            continue
                        event = payload.get("event_type")
                        if event == "chat.ask_user_question":
                            state.pending.append(payload)
                        if event in {"chat.final", "chat.error"}:
                            completed = True
                        yield AgentResponseChunk(
                            request_id=request.request_id, channel_id=request.channel_id,
                            payload=payload, is_complete=event in {"chat.final", "chat.error"},
                        )
                if interruptions:
                    from jiuwenswarm.agents.harness.common.rails.interrupt.interrupt_helpers import build_verified_permission_ask_user_question
                    ids = []
                    for chunk in interruptions:
                        value = chunk.get("payload") if isinstance(chunk, dict) else chunk.payload
                        ids.append(value.get("id") if isinstance(value, dict) else value.id)
                    snapshot = state.permission_queue.reconcile({
                        "result_type": "interrupt", "state": interruptions, "interrupt_ids": ids,
                    }, root_session_id=request.session_id)
                    if snapshot is None:
                        raise RuntimeError("Minimal received an unowned tool interruption")
                    payload = build_verified_permission_ask_user_question(snapshot.interactions[0], snapshot.cards[0])
                    if payload is None:
                        raise RuntimeError("Minimal permission question could not be rendered")
                    state.pending[:] = [payload]
                    yield AgentResponseChunk(request_id=request.request_id, channel_id=request.channel_id,
                                             payload=payload, is_complete=False)
                if not completed and not state.pending:
                    yield AgentResponseChunk(request_id=request.request_id, channel_id=request.channel_id,
                                             payload={"event_type": "chat.final", "content": ""}, is_complete=True)
            finally:
                if answer is not None:
                    state.permission_queue.release_answer(answer)
                if not state.permission_queue.has_live(root_session_id=request.session_id):
                    state.pending.clear()
                AUTHORIZATION_EXECUTION_CONTEXTS.release(request.session_id, request.request_id)
                reset_root_permission_request(root_token)
                cleanup_permission_context(owner_token)
                TOOL_PERMISSION_CHANNEL_ID.reset(channel_token)
                TOOL_PERMISSION_REQUEST_ID.reset(request_token)
                state.task = None

    async def process_message_impl(self, request: AgentRequest, inputs: dict[str, Any]) -> AgentResponse:
        payload: dict[str, Any] = {}
        async for chunk in self.process_message_stream_impl(request, inputs):
            payload = chunk.payload
        return AgentResponse(request_id=request.request_id, channel_id=request.channel_id,
                             ok=payload.get("event_type") != "chat.error", payload=payload)

    async def process_interrupt(self, request: AgentRequest) -> AgentResponse:
        request = replace(request, session_id=_normalize_session_id(request.session_id))
        state = self._sessions.get(request.session_id)
        intent = (request.params or {}).get("intent", "cancel")
        if intent != "cancel":
            return self._unsupported(request, "Only cancel is supported by normal")
        if state is not None:
            await self.cancel_session_tasks(request.session_id)
            async with state.lock:
                await self._discard_pending(request.session_id, state)
        return AgentResponse(request_id=request.request_id, channel_id=request.channel_id,
                             ok=True, payload={"event_type": "interrupt_result", "intent": intent, "success": True})

    async def handle_user_answer(self, request: AgentRequest) -> AgentResponse:
        from jiuwenswarm.server.runtime.agent_adapter.interface import JiuWenSwarm

        params = request.params or {}
        reply = JiuWenSwarm._build_interactive_input_from_answers(
            params.get("request_id", ""), params.get("answers", []), params.get("source", ""),
            interrupt_id=str(params.get("interrupt_id") or ""),
        )
        if reply is None:
            return self._unsupported(request, "No matching permission answer")
        state = self._sessions.get(_normalize_session_id(request.session_id))
        if state is None or not state.pending:
            return self._unsupported(request, "No pending Minimal permission question")
        return await self.process_message_impl(request, {"query": reply})

    async def pending_interactions(self, session_id: str) -> list[dict[str, Any]]:
        state = self._sessions.get(_normalize_session_id(session_id))
        return deepcopy(state.pending) if state is not None else []

    async def handle_heartbeat(self, request: AgentRequest) -> AgentResponse:
        return self._unsupported(request, "normal has no heartbeat execution")

    async def handle_swarmflow_reply(self, request: AgentRequest) -> AgentResponse:
        return self._unsupported(request, "normal has no swarmflow execution")

    @staticmethod
    def _unsupported(request: AgentRequest, message: str) -> AgentResponse:
        return AgentResponse(request_id=request.request_id, channel_id=request.channel_id,
                             ok=False, payload={"error": message, "code": "NOT_SUPPORTED"})

    async def get_context_usage(self, session_id: str) -> dict[str, Any]:
        sid = _normalize_session_id(session_id)
        state = self._sessions.get(sid)
        return state.agent.get_context_usage(session_id=sid) if state is not None else {}

    async def reload_agent_config(
        self, config_base: dict[str, Any] | None = None, env_overrides: dict[str, Any] | None = None,
        target_session_id: str | None = None, reload_scopes: set[str] | None = None,
    ) -> None:
        self._config_cache = deepcopy(config_base) if config_base is not None else get_config()
        self._catalog = None
        self._model_template = None
        target_session_id = _normalize_session_id(target_session_id)
        # Keep live histories and permissions. The next request resolves its
        # model again; replacing the adapter cannot silently select Code tools.
        for sid, state in list(self._sessions.items()):
            if target_session_id and sid != target_session_id:
                continue
            async with state.lock:
                if self._sessions.get(sid) is not state:
                    continue
                state.model_identity = ""
                state.agent.strip_rails_by_type((ContextProcessorRail,))
                state.agent.add_rail(self._compression_rail())

    async def cleanup(self) -> None:
        for sid in list(self._sessions):
            await self.cancel_session_tasks(sid)
            if not await self.cleanup_session_adapter(sid):
                raise RuntimeError(f"Minimal session cleanup did not settle: {sid}")
        self._locks.clear()
