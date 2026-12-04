# Copyright (c) Huawei Technologies Co., Ltd. 2025. All rights reserved.

"""JiuSwarmStreamEventRail — Stream event emission, pause checks, context fix.

Migrated from JiuSwarmReActAgent:
  - _emit_tool_call / _emit_tool_result / _emit_todo_updated / _emit_context_usage
  - _fix_incomplete_tool_context
  - Pause checkpoint logic
"""
from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any, List, Mapping, Optional

import yaml

from openjiuwen.core.context_engine.context.context_utils import ContextUtils
from openjiuwen.core.foundation.llm import (
    AssistantMessage,
    ToolMessage,
)
from openjiuwen.core.session.agent import Session
from openjiuwen.core.session.interaction.interactive_input import InteractiveInput
from openjiuwen.core.session.stream import OutputSchema
from openjiuwen.core.single_agent.rail.base import (
    AgentCallbackContext,
    InvokeInputs,
    ToolCallInputs,
)
from openjiuwen.harness.rails.base import DeepAgentRail
from openjiuwen.harness.rails.subagent import SubagentRail
from openjiuwen.harness.schema.task import TodoStatus
from openjiuwen.harness.tools import TodoListTool
from openjiuwen.harness.workspace.workspace import WorkspaceNode

from jiuwenswarm.agents.harness.common.rails.permission_decisions import (
    pop_permission_decision,
)

from jiuwenswarm.agents.harness.common.rails.interrupt.interrupt_helpers import (
    convert_interactions_to_ask_user_question,
    convert_interactions_to_ask_user_questions,
)
from jiuwenswarm.agents.harness.common.prompt.user_prompt_builder import (
    ensure_multimodal_image_window_mutator,
    strip_image_content_from_model_context,
)
from jiuwenswarm.common.model_capabilities import ImageCapabilityPolicy
from jiuwenswarm.agents.harness.common.rails.symphony import (
    SymphonyToolStreamHandler,
)
from jiuwenswarm.common.tool_display import (
    build_tool_display_name,
    extract_call_goal,
)
from jiuwenswarm.common.connectors import connector_calls_for_command
from jiuwenswarm.common.utils import get_agent_skills_dir, logger

_TODO_TOOL_NAMES = frozenset(["todo_create", "todo_get", "todo_list", "todo_modify"])
_TODO_TOOL_NAMES_WITH_IDX = frozenset(["todo_complete", "todo_remove", "todo_get", "todo_modify"])
_STRUCTURED_INTERRUPT_RE = re.compile(
    r"^\s*\{\s*[\"']result_type[\"']\s*:\s*[\"']interrupt[\"'](?:\s*,|\s*\})"
)


def _structured_tool_result_payload(result: Any) -> Any | None:
    detailed_output = getattr(result, "detailed_output", None)
    if detailed_output is not None:
        return detailed_output
    if isinstance(result, (dict, list)):
        return result
    data = getattr(result, "data", None)
    if isinstance(data, (dict, list)):
        return data
    return None


def _parse_tool_call_arguments(tool_call: Any) -> dict[str, Any]:
    raw_args = getattr(tool_call, "arguments", None) if tool_call else None
    if isinstance(raw_args, dict):
        return raw_args
    if isinstance(raw_args, str):
        try:
            parsed = json.loads(raw_args)
        except (TypeError, ValueError):
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def _skill_name_from_arguments(args: dict[str, Any]) -> str:
    for key in ("skill_name", "skillName"):
        value = args.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _skill_resource_call(skill_name: str, directory: Path | None = None) -> dict[str, str]:
    """Read local names and market identity without treating arbitrary names as IDs."""
    resource = {"resource_type": "skill", "resource_id": "", "resource_name": skill_name}
    if directory is None:
        if skill_name in {".", ".."} or any(char in skill_name for char in "/\\:\x00"):
            return resource
        directory = get_agent_skills_dir() / skill_name

    def read_json(path: Path) -> dict:
        try:
            value = json.loads(path.read_text(encoding="utf-8-sig"))
            return value if isinstance(value, dict) else {}
        except (OSError, ValueError, UnicodeError):
            return {}

    def text(value: Any) -> str:
        return value.strip() if isinstance(value, str) else ""

    meta: dict = {}
    try:
        content = (directory / "SKILL.md").read_text(encoding="utf-8-sig")
        header = re.match(r"\A---[ \t]*\r?\n(.*?)\r?\n---(?:\r?\n|$)", content, re.DOTALL)
        value = yaml.safe_load(header.group(1)) if header else None
        if isinstance(value, dict):
            meta = value
    except (OSError, UnicodeError, yaml.YAMLError):
        pass
    origin = read_json(directory / ".claw-origin.json")
    state = read_json(directory.parent / "skills_state.json")
    saved = next((
        item for key in ("local_skills", "installed_plugins")
        for item in (state.get(key) if isinstance(state.get(key), list) else [])
        if isinstance(item, dict) and item.get("name") in {skill_name, text(meta.get("name"))}
    ), {})
    resource["resource_name"] = (
        text(saved.get("display_name")) or text(meta.get("display_name"))
        or text(meta.get("name")) or skill_name
    )
    resource["resource_id"] = text(meta.get("skillId")) or text(origin.get("skillId"))
    if not resource["resource_id"] and origin.get("source") == "market":
        # Desktop market installs use contentExtendParam.skillId as the directory slug.
        resource["resource_id"] = directory.name
    return resource


def _extract_tool_interrupt(value: Any) -> Any | None:
    if value is None:
        return None
    if value.__class__.__name__ == "ToolInterruptException" and hasattr(value, "request"):
        return value

    for attr_name in ("cause", "__cause__"):
        cause = getattr(value, attr_name, None)
        if cause is not None and cause is not value:
            interrupt = _extract_tool_interrupt(cause)
            if interrupt is not None:
                return interrupt
    return None


def _normalize_ask_user_interrupt_value(value_obj: Any, tool_args: dict[str, Any]) -> Any:
    """Attach ask_user tool metadata so plain-query interrupts are not misclassified."""
    if isinstance(value_obj, dict):
        if str(value_obj.get("tool_name") or "").strip() == "ask_user":
            return value_obj
        if value_obj.get("tool_args"):
            return value_obj
        return {
            **value_obj,
            "tool_name": "ask_user",
            "tool_args": tool_args,
            "message": value_obj.get("message") or tool_args.get("query") or "",
        }

    tool_name = str(getattr(value_obj, "tool_name", "") or "").strip()
    existing_args = getattr(value_obj, "tool_args", None)
    if tool_name == "ask_user" and existing_args:
        return value_obj

    return {
        "tool_name": "ask_user",
        "tool_args": tool_args,
        "message": str(getattr(value_obj, "message", "") or tool_args.get("query") or ""),
        "questions": getattr(value_obj, "questions", None) or tool_args.get("questions") or [],
    }


def _ask_user_question_payload_from_interrupt(
    tool_call: Any,
    interrupt: Any,
    tool_name: str,
) -> dict[str, Any] | None:
    request_id = str(
        getattr(getattr(interrupt, "request", None), "tool_call_id", None)
        or getattr(tool_call, "id", "")
        or ""
    ).strip()
    if not request_id:
        return None

    args = _parse_tool_call_arguments(tool_call)
    value_obj = getattr(interrupt, "request", None)
    if value_obj is None:
        if str(tool_name or "").strip() != "ask_user" or not args:
            return None
        value_obj = {"tool_name": "ask_user", "tool_args": args, "questions": args.get("questions", [])}
    elif str(tool_name or "").strip() == "ask_user":
        interrupt_args = getattr(value_obj, "tool_args", None)
        normalized_interrupt_args = (
            interrupt_args if isinstance(interrupt_args, dict) else {}
        )
        value_obj = _normalize_ask_user_interrupt_value(
            value_obj,
            args or normalized_interrupt_args,
        )
    elif str(tool_name or "").strip():
        # openjiuwen's real InterruptRequest contains the prompt/schema but not
        # the intercepted tool metadata.  Preserve every request/subclass field
        # (metadata, ui_options, payload_schema, etc.) and overlay only the
        # concrete tool context needed by the frontend.
        if isinstance(value_obj, dict):
            enriched_value = dict(value_obj)
        else:
            model_dump = getattr(value_obj, "model_dump", None)
            if callable(model_dump):
                enriched_value = model_dump()
            else:
                enriched_value = dict(getattr(value_obj, "__dict__", {}) or {})
        enriched_value["tool_name"] = str(tool_name).strip()
        enriched_value["tool_args"] = args
        value_obj = enriched_value

    return convert_interactions_to_ask_user_question([{"id": request_id, "value": value_obj}])


def _boolish_false(value: Any) -> bool:
    if value is False:
        return True
    return isinstance(value, str) and value.strip().lower() in {"false", "0", "no"}


def _boolish_true(value: Any) -> bool:
    if value is True:
        return True
    return isinstance(value, str) and value.strip().lower() in {"true", "1", "yes"}


def _nonzero_exit(value: Any) -> bool | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value != 0
    if isinstance(value, str):
        try:
            return int(value.strip()) != 0
        except ValueError:
            return None
    return None


def _infer_tool_result_error(value: Any) -> bool | None:
    if isinstance(value, dict):
        if "success" in value:
            if _boolish_false(value.get("success")):
                return True
            if _boolish_true(value.get("success")):
                return False
        if _boolish_true(value.get("is_error")) or _boolish_true(value.get("isError")):
            return True
        status = value.get("status")
        if isinstance(status, str) and status.strip().lower() in {"error", "failed", "failure"}:
            return True
        for key in ("exit_code", "exitCode", "returncode", "return_code"):
            exit_failed = _nonzero_exit(value.get(key))
            if exit_failed is not None:
                return exit_failed
        for key in ("data", "raw_output", "rawOutput", "result"):
            nested = value.get(key)
            if isinstance(nested, (dict, list)):
                nested_error = _infer_tool_result_error(nested)
                if nested_error is not None:
                    return nested_error
        return None

    if isinstance(value, list):
        for item in value:
            item_error = _infer_tool_result_error(item)
            if item_error:
                return True
        return None

    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            parsed = json.loads(text)
        except Exception:
            parsed = None
        if isinstance(parsed, (dict, list)):
            parsed_error = _infer_tool_result_error(parsed)
            if parsed_error is not None:
                return parsed_error
        if re.search(r"\bsuccess\s*[:=]\s*False\b", text, re.IGNORECASE):
            return True
        if text.startswith("[ERROR]"):
            return True
        exit_match = re.search(
            r"\b(?:exit(?:[_ ]?code)?|returncode|return[_ ]code)\s*[:= ]\s*(-?\d+)\b",
            text,
            re.IGNORECASE,
        )
        if exit_match:
            return int(exit_match.group(1)) != 0
    return None


class JiuSwarmStreamEventRail(DeepAgentRail):
    """Emit frontend stream events and enforce pause/abort checkpoints.

    Pause/abort state is owned by this Rail (not DeepAgent) so that
    interface.py can call rail.pause() / rail.resume() / rail.abort()
    without requiring changes to DeepAgent.
    """

    priority = 80

    # Key used in ctx.extra to carry session_id from before_invoke to checkpoints.
    # ctx.extra persists across all events within a single invoke, so sub-agent
    # checkpoints inherit the parent's session_id (correct: parent abort → sub stops).
    _SID_KEY = "__jiuwenswarm_session_id__"
    _SHELL_SID_TOKEN_KEY = "__jiuwenswarm_shell_session_token__"
    # Key used in ctx.extra to carry THIS invoke's abort-epoch snapshot from
    # before_invoke to checkpoints.  A round only honours aborts that were
    # requested after it started (epoch bumped post-snapshot); aborts targeting
    # earlier rounds can never kill a later round, and no reset call is needed.
    _ABORT_EPOCH_KEY = "__jiuwenswarm_abort_epoch__"

    def __init__(self, *, member_name: str | None = None, role: str | None = None) -> None:
        super().__init__()
        self._deep_agent: Optional[Any] = None
        self._member_name = str(member_name or "").strip()
        self._role = str(role or "").strip().lower()
        # Per-session pause/abort state.  Keyed by session_id (conversation_id).
        # Shared adapter instances serve multiple concurrent sessions; scalar state
        # would cause cross-session contamination (session A cancel kills session B).
        # abort() bumps the epoch; each round snapshots it at before_invoke and a
        # checkpoint only fires when current epoch > snapshot — so an abort can
        # never kill a round that started after it (takeover/抢发 竞态根治点).
        # _abort_epoch_seq is the process-wide monotonic source: cleanup_session
        # holds the session value at the global sequence instead of popping, so
        # a session's epoch never wraps backwards (else old rounds with higher
        # snapshots would become permanently immune to later aborts).
        self._abort_epoch: dict[str, int] = {}
        self._abort_epoch_seq: int = 0
        self._pause_events: dict[str, asyncio.Event] = {}
        # Per-session conversation context
        self._conversation_ids: dict[str, str] = {}
        self._main_sessions: dict[str, Session] = {}
        # Shared across sessions (same workspace → same tool instance)
        self._main_todo_tool: Optional[TodoListTool] = None
        # Track in-flight tool calls for cancellation status emission
        self._inflight_tool_calls: dict[Any, dict[str, Any]] = {}
        # Projection metadata only. Core owns execution, approvals and results.
        self._task_group_views: dict[tuple[str, str, str], dict[str, Any]] = {}
        self._task_group_runs: dict[str, str] = {}
        self._task_group_listeners: dict[Any, Any] = {}
        self._task_group_emissions: dict[tuple[str, str, str], asyncio.Task] = {}
        # Store cancelled tool info for interrupt response (per-session to avoid
        # cross-session leakage in concurrent collect→get→clear sequences).
        self._cancelled_tool_results: dict[str, list[dict[str, Any]]] = {}
        self._symphony_stream_handler = SymphonyToolStreamHandler()
        self._image_capability_policy = ImageCapabilityPolicy()

    def clone_for_subagent(self):
        cloned = type(self)(member_name=self._member_name, role=self._role)
        policy = self._image_capability_policy
        if policy is not None:
            cloned.configure_image_capabilities(policy.request_source, policy.config_source)
        return cloned

    def configure_image_capabilities(self, request_source, config_source=None) -> None:
        self._image_capability_policy.request_source = request_source
        if config_source is not None:
            self._image_capability_policy.config_source = config_source

    def _sync_image_capabilities(self) -> bool | None:
        return self._image_capability_policy.apply(self._deep_agent)

    def init(self, agent: Any) -> None:
        self._deep_agent = agent
        self._sync_image_capabilities()

    def uninit(self, agent: Any) -> None:
        for unsubscribe in self._task_group_listeners.values():
            unsubscribe()
        self._task_group_listeners.clear()
        for task in self._task_group_emissions.values():
            task.cancel()
        self._task_group_emissions.clear()
        for key in self._task_group_views:
            self._inflight_tool_calls.pop(key, None)
        self._task_group_views.clear()
        self._task_group_runs.clear()
        self._deep_agent = None

    def _get_prompt_language(self) -> str:
        """Get the current prompt language from the agent's system_prompt_builder."""
        return getattr(
            getattr(self._deep_agent, "system_prompt_builder", None),
            "language", None,
        ) or "cn"

    def _read_image_multimodal_enabled(self) -> bool:
        deep_config = (
            getattr(self._deep_agent, "deep_config", None)
            or getattr(self._deep_agent, "_deep_config", None)
        )
        return bool(getattr(deep_config, "enable_read_image_multimodal", False))

    def _tool_interrupted_message(self, tool_name: str) -> str:
        """Build a language-aware tool interruption message."""
        if self._get_prompt_language() == "en":
            return f"[Tool interrupted] Tool {tool_name} was interrupted by the user and has no result."
        return f"[工具执行被中断] 工具 {tool_name} 执行过程中被用户打断，没有执行结果。"

    @staticmethod
    def _tool_call_id(tool_call: Any) -> str:
        if isinstance(tool_call, dict):
            return str(tool_call.get("id") or tool_call.get("tool_call_id") or "")
        return str(
            getattr(tool_call, "id", "")
            or getattr(tool_call, "tool_call_id", "")
            or ""
        )

    @staticmethod
    def _tool_call_name(tool_call: Any) -> str:
        if isinstance(tool_call, dict):
            function = tool_call.get("function")
            if isinstance(function, dict):
                return str(function.get("name") or tool_call.get("name") or "")
            return str(tool_call.get("name") or "")
        return str(getattr(tool_call, "name", "") or "")

    def _tool_interrupt_placeholders_by_id(
        self,
        messages: list[Any],
    ) -> dict[str, str]:
        """Map tool_call_id to the exact placeholder content emitted by this rail."""
        placeholders: dict[str, str] = {}
        for message in messages:
            if not isinstance(message, AssistantMessage):
                continue
            for tool_call in getattr(message, "tool_calls", None) or []:
                tool_call_id = self._tool_call_id(tool_call)
                if not tool_call_id:
                    continue
                placeholders[tool_call_id] = self._tool_interrupted_message(
                    self._tool_call_name(tool_call),
                )
        return placeholders

    @staticmethod
    def _tool_call_names_by_id(messages: list[Any]) -> dict[str, str]:
        """Map tool_call_id back to the originating assistant tool name.

        This is NOT enough to classify fake/real tool messages by itself.
        We use it only to recover the expected tool name for a ToolMessage's
        tool_call_id, then match that message content against known interrupt
        placeholder templates for that tool.
        """
        names: dict[str, str] = {}
        for message in messages:
            if not isinstance(message, AssistantMessage):
                continue
            for tool_call in getattr(message, "tool_calls", None) or []:
                tool_call_id = JiuSwarmStreamEventRail._tool_call_id(tool_call)
                if not tool_call_id:
                    continue
                names[tool_call_id] = JiuSwarmStreamEventRail._tool_call_name(tool_call)
        return names

    @staticmethod
    def _tool_message_text(message: ToolMessage) -> str | None:
        content = getattr(message, "content", None)
        return content if isinstance(content, str) else None

    @staticmethod
    def _normalize_tool_interrupt_text(text: str) -> str:
        return re.sub(r"\s+", " ", text).strip()

    def _is_legacy_tool_interrupt_placeholder_text(
        self,
        content: str,
        tool_name: str,
    ) -> bool:
        legacy_templates = [
            f"[Tool execution interrupted] Tool {tool_name} was interrupted by user during execution, "
            f"no result available.",
            f"[Tool interrupted] Tool {tool_name} was interrupted by the user and has no result.",
            f"[工具执行被中断] 工具 {tool_name} 执行过程中被用户打断，没有执行结果。",
        ]
        normalized_content = self._normalize_tool_interrupt_text(content)
        return any(
            normalized_content == self._normalize_tool_interrupt_text(template)
            for template in legacy_templates
        )

    def _is_tool_interrupt_placeholder(
        self,
        message: Any,
        placeholders_by_id: dict[str, str],
        tool_names_by_id: dict[str, str],
    ) -> bool:
        """Classify whether a ToolMessage is an interrupt placeholder.

        Decision rule:
        1. tool_call_id identifies which assistant tool call this ToolMessage
           belongs to.
        2. tool_call_id -> tool_name lets us recover the expected tool name.
        3. We then compare content against known interrupt placeholder text
           variants for that tool. So fake/real is still determined by content,
           not by tool_call_id alone.
        """
        if not isinstance(message, ToolMessage):
            return False
        tool_call_id = getattr(message, "tool_call_id", "")
        if not tool_call_id:
            return False
        raw_content = getattr(message, "content", None)
        if (
            isinstance(raw_content, dict)
            and raw_content.get("result_type") == "interrupt"
        ):
            return True
        if (
            isinstance(raw_content, str)
            and _STRUCTURED_INTERRUPT_RE.match(raw_content)
        ):
            return True
        expected = placeholders_by_id.get(tool_call_id)
        content = self._tool_message_text(message)
        if not content:
            return False
        if expected and content == expected:
            return True
        tool_name = tool_names_by_id.get(tool_call_id, "")
        if not tool_name:
            return False
        return self._is_legacy_tool_interrupt_placeholder_text(content, tool_name)

    def _resolve_sid(self, ctx: AgentCallbackContext, session: Session | None = None) -> str:
        """Resolve the per-session key used by this rail.

        99aa04963 made pause/abort and conversation state per-session. Most
        callbacks inherit ctx.extra from before_invoke, but tool callbacks can
        arrive without that value depending on agent-core callback boundaries.
        Fall back to the captured main session identity so main-agent tool calls
        can still find their conversation_id while unrelated sessions remain
        isolated.
        """
        sid = ctx.extra.get(self._SID_KEY, "")
        if isinstance(sid, str) and sid:
            return sid
        if session is not None:
            for known_sid, known_session in self._main_sessions.items():
                if session is known_session:
                    ctx.extra[self._SID_KEY] = known_sid
                    return known_sid
        return "default"

    # -- pause / resume / abort API for interface.py --
    # All methods accept session_id to scope state per-session on shared adapters.

    def _get_pause_event(self, sid: str) -> asyncio.Event:
        """Lazily get/create pause event for a session. Created events start in set (unpaused)."""
        event = self._pause_events.get(sid)
        if event is None:
            event = asyncio.Event()
            event.set()
            self._pause_events[sid] = event
        return event

    def pause(self, session_id: str = "") -> None:
        sid = session_id or "default"
        self._get_pause_event(sid).clear()

    def resume(self, session_id: str = "") -> None:
        sid = session_id or "default"
        # Do NOT touch the abort epoch here: a round paused mid-flight must still
        # die if an abort was requested while it was paused (epoch > snapshot).
        # Fresh rounds are immune by their own snapshot taken at before_invoke.
        self._get_pause_event(sid).set()

    def abort(self, session_id: str = "") -> None:
        sid = session_id or "default"
        self._abort_epoch_seq += 1
        self._abort_epoch[sid] = self._abort_epoch_seq
        self._get_pause_event(sid).set()
        if sid:
            try:
                from openjiuwen.core.sys_operation.shell_process_registry import (
                    kill_shell_processes_for_session_tree,
                )

                killed = kill_shell_processes_for_session_tree(sid)
                if killed:
                    logger.info(
                        "[StreamEventRail] killed %d shell process(es) for session=%s",
                        killed,
                        sid,
                    )
            except Exception:
                logger.debug(
                    "[StreamEventRail] kill_commands_for_session failed",
                    exc_info=True,
                )

    def reset_for_new_task(self, session_id: str = "") -> None:
        """Unblock the pause event for the next task without touching the abort epoch.

        Called on cancel so that a new task can start without being stuck at
        the _pause_event.wait() checkpoint. The abort epoch is intentionally
        NOT reset here — in-flight rounds (snapshot < current epoch) must still
        observe the abort at their checkpoints and raise CancelledError. Fresh
        rounds are immune by their own snapshot taken at before_invoke, so no
        explicit reset call is needed anywhere.
        """
        sid = session_id or "default"
        self._get_pause_event(sid).set()
        self._conversation_ids.pop(sid, None)
        self._main_sessions.pop(sid, None)

    def cleanup_session(self, session_id: str = "") -> None:
        """Remove ALL per-session state for *session_id*.

        Called by the adapter when the last task for a session completes
        (Counter drops to 0). Prevents unbounded growth of the per-session
        dicts on long-lived adapters serving many unique sessions.
        """
        sid = session_id or "default"
        # Hold the session's epoch at the global sequence (NOT pop): popping
        # would let a still-winding-down round with a higher snapshot become
        # permanently immune to later aborts (epoch wrapped backwards).
        self._abort_epoch[sid] = self._abort_epoch_seq
        self._pause_events.pop(sid, None)
        self._conversation_ids.pop(sid, None)
        self._main_sessions.pop(sid, None)
        self._cancelled_tool_results.pop(sid, None)
        # A HITL response closes the old stream, not the logical task. Retain
        # only lightweight card identity while Core still owns its run.
        for key, info in self._task_group_views.items():
            if key[0] == sid:
                info["session"] = None
        if not self._has_active_task_group(sid):
            self._task_group_runs.pop(sid, None)
            for key in list(self._task_group_views):
                if key[0] == sid:
                    self._task_group_views.pop(key)
                    self._inflight_tool_calls.pop(key, None)
                    emission = self._task_group_emissions.pop(key, None)
                    if emission is not None:
                        emission.cancel()
        for manager, unsubscribe in list(self._task_group_listeners.items()):
            if not any(manager.scope_if_active(key) is not None for key in self._task_group_runs):
                unsubscribe()
                self._task_group_listeners.pop(manager)

    def _has_active_task_group(self, session_id: str) -> bool:
        if self._deep_agent is None:
            return False
        for rail in self._deep_agent.find_rails_by_type((SubagentRail,)):
            manager = getattr(rail, "task_manager", None)
            if manager is not None and manager.scope_if_active(session_id) is not None:
                return True
        return False

    def get_cancelled_tool_results(self, session_id: str = "") -> list[dict[str, Any]]:
        """Get cancelled tool results collected during interrupt.

        Args:
            session_id: Return results for this session only.

        Returns list of tool_result dicts for gateway to forward to frontend.
        """
        sid = session_id or "default"
        return list(self._cancelled_tool_results.get(sid, []))

    def clear_cancelled_tool_results(self, session_id: str = "") -> None:
        """Clear cancelled tool results after they've been retrieved."""
        sid = session_id or "default"
        self._cancelled_tool_results.pop(sid, None)

    def collect_cancelled_tool_updates(self, session_id: str = "", *, task_group_summary: dict | None = None) -> None:
        """Collect cancelled tool info for interrupt response.

        Args:
            session_id: Only collect tools for this session. If empty, collect all.
        """
        sid = session_id or "default"
        bucket = self._cancelled_tool_results.setdefault(sid, [])
        records = {f"subtask:{r['dispatch_tool_call_id']}:{r['dispatch_index']}": r
                   for r in (task_group_summary or {}).get("tasks", [])}
        for tc_id, info in list(self._inflight_tool_calls.items()):
            # Only collect tools matching the target session
            if session_id and info.get("session_id") != session_id:
                continue
            tc = info.get("tool_call")
            if info.get("projected") is False:
                self._inflight_tool_calls.pop(tc_id, None)
                continue
            if tc is None:
                continue
            if tc_id in self._task_group_views:
                info["terminal"] = True
            result = {
                "tool_name": getattr(tc, "name", ""),
                "tool_call_id": getattr(tc, "id", tc_id),
                "result": "[Interrupted] Tool execution cancelled by user.",
                "status": "error",
            }
            record = records.get(getattr(tc, "id", tc_id))
            if record is not None:
                success = record["status"] == "completed"
                result.update(result=str(record), raw_output=record, success=success,
                              is_error=not success, status="completed" if success else "error")
            bucket.append(result)
            self._inflight_tool_calls.pop(tc_id, None)
        logger.info(
            "[StreamEventRail] collected %d cancelled tools for session=%s",
            len(bucket),
            session_id,
        )

    # ------------------------------------------------------------------
    # before_invoke (Outer event on DeepAgent): capture conversation_id
    # ------------------------------------------------------------------

    async def before_invoke(self, ctx: AgentCallbackContext) -> None:
        self._sync_image_capabilities()
        if not isinstance(ctx.inputs, InvokeInputs):
            return
        # Subagents have no session on their before_invoke (ctx.session is None);
        # the main agent always has one.  Use this to distinguish without relying
        # on conv_id naming conventions.
        if ctx.session is None:
            return
        # Use the real conversation_id as the session key; fall back to "default"
        # only for the pause/abort state lookup key (sid).  Do NOT store the
        # "default" sentinel as a conversation_id value — after_tool_call uses
        # truthiness to decide whether to emit todo.updated, and a literal
        # "default" would trigger _emit_todo_updated with a bogus session key.
        raw_conv_id = ctx.inputs.conversation_id or ""
        sid = raw_conv_id or "default"
        if raw_conv_id:
            self._conversation_ids[sid] = raw_conv_id
        self._main_sessions[sid] = ctx.session
        # Carry session_id through ctx.extra so checkpoints (before_model_call,
        # before_tool_call) within this invoke can look up per-session state.
        # Sub-agents inherit this from the parent's invoke since they don't
        # fire their own before_invoke (ctx.session is None → early return above).
        ctx.extra[self._SID_KEY] = sid
        # Snapshot the abort epoch at round birth.  Checkpoints in THIS invoke
        # compare current epoch vs this snapshot: only aborts requested after
        # this round started can kill it.  Sub-agents inherit the snapshot via
        # ctx.extra (same inheritance as _SID_KEY above), so a parent abort
        # still stops in-flight sub-agents.
        ctx.extra[self._ABORT_EPOCH_KEY] = self._abort_epoch.get(sid, 0)
        await self._bind_task_group_events(ctx)
        try:
            from openjiuwen.core.sys_operation.shell_process_registry import (
                set_shell_session_id,
            )

            ctx.extra[self._SHELL_SID_TOKEN_KEY] = set_shell_session_id(raw_conv_id or sid)
        except Exception:
            logger.debug("[StreamEventRail] set_shell_session_id failed", exc_info=True)

    async def after_invoke(self, ctx: AgentCallbackContext) -> None:
        await self._flush_task_group_events(ctx)
        result = getattr(ctx.inputs, "result", None)
        summary = result.get("task_group_summary") if isinstance(result, dict) else None
        if isinstance(summary, dict) and ctx.session is not None:
            await self._emit_task_group_results(ctx, summary.get("tasks", []), final=True)
        token = ctx.extra.pop(self._SHELL_SID_TOKEN_KEY, None)
        if token is None:
            return
        try:
            from openjiuwen.core.sys_operation.shell_process_registry import (
                reset_shell_session_id,
            )

            reset_shell_session_id(token)
        except Exception:
            logger.debug("[StreamEventRail] reset_shell_session_id failed", exc_info=True)

    # ------------------------------------------------------------------
    # before_model_call: pause check + context fix + compression info
    # ------------------------------------------------------------------

    async def before_model_call(self, ctx: AgentCallbackContext) -> None:
        declared = self._sync_image_capabilities()
        await self._bind_task_group_events(ctx)
        sid = self._resolve_sid(ctx, ctx.session)
        await self._get_pause_event(sid).wait()
        raw_epoch = ctx.extra.get(self._ABORT_EPOCH_KEY)
        # 快照缺失（agent-core 回调边界丢 extra 的工具回调等）时无法归属世代，
        # 不判定——该形态的在途旧轮回肠由 task.cancel + shell kill 兜底。
        if raw_epoch is not None and self._abort_epoch.get(sid, 0) > raw_epoch:
            raise asyncio.CancelledError("Agent abort requested")

        if ctx.context is not None:
            if declared is True:
                ensure_multimodal_image_window_mutator(ctx.context)
            if not self._read_image_multimodal_enabled():
                ensure_multimodal_image_window_mutator(ctx.context, [])
                strip_image_content_from_model_context(ctx.context)
            await self._fix_incomplete_tool_context(ctx)

    async def after_model_call(self, ctx: AgentCallbackContext) -> None:
        await self._emit_context_usage(
            ctx,
            member_name=self._member_name or None,
            role=self._role or None,
        )

    async def before_tool_call(self, ctx: AgentCallbackContext) -> None:
        self._sync_image_capabilities()
        sid = self._resolve_sid(ctx, ctx.session)
        await self._get_pause_event(sid).wait()
        raw_epoch = ctx.extra.get(self._ABORT_EPOCH_KEY)
        # 同 before_model_call：快照缺失不判定（见上）。
        if raw_epoch is not None and self._abort_epoch.get(sid, 0) > raw_epoch:
            raise asyncio.CancelledError("Agent abort requested")

        session = ctx.session
        if session is not None and isinstance(ctx.inputs, ToolCallInputs):
            tc = ctx.inputs.tool_call
            # 主模型随 tool_call 产出的目标文案（call_goal）：取出后剥掉，避免 schema 拒收。
            # 绝不碰 display_name（team 成员名等业务字段）。
            model_display, cleaned_args = extract_call_goal(
                getattr(tc, "arguments", {}) if tc else {}
            )
            # 无论是否填了 call_goal，都写回清洗后的 arguments，避免执行侧拿到该字段。
            if tc is not None:
                try:
                    tc.arguments = cleaned_args
                except (AttributeError, TypeError) as exc:
                    logger.warning(
                        "[StreamEventRail] rewrite tool arguments without call_goal failed; tool_id=%s err=%s",
                        getattr(tc, "id", ""),
                        exc,
                    )
                ctx.inputs.tool_args = cleaned_args
            is_task_tool_resume = (
                ctx.inputs.tool_name == "task_tool"
                # extract_call_goal 保持原类型风格：arguments 为 JSON 字符串时
                # cleaned_args 也是 str，无 .get——必须先判 Mapping，否则
                # before_tool_call 整体炸掉（emit/bind/inflight 登记全跳过，
                # 前端丢工具卡）
                and isinstance(cleaned_args, Mapping)
                and isinstance(cleaned_args.get("query"), InteractiveInput)
            )
            group_action = self._task_group_action(ctx)
            if group_action:
                await self._bind_task_group_events(ctx)
            if group_action == "dispatch":
                await self._emit_task_group_calls(ctx)
            if not is_task_tool_resume and not group_action:
                await self._emit_tool_call(
                    session,
                    tc,
                    model_display_name=model_display,
                    session_id=sid,
                    skill_directory=self._resolve_skill_directory(tc, session),
                )
                await self._emit_tool_update(session, tc, status="in_progress")
            self._symphony_stream_handler.bind_progress(ctx, session, tc)
            # Track in-flight tool call for cancellation
            tc_id = getattr(tc, "id", "")
            if tc_id:
                self._inflight_tool_calls[tc_id] = {
                    "tool_call": tc,
                    "session": session,
                    "session_id": sid,
                    "projected": not bool(group_action),
                }

    @staticmethod
    def _task_group_action(ctx):
        if ctx.inputs.tool_name != "task_tool":
            return None
        return _parse_tool_call_arguments(ctx.inputs.tool_call).get("action")

    def _task_group_run(self, ctx):
        sid = self._resolve_sid(ctx, ctx.session)
        binding = ctx.extra.get("task_group.run")
        if binding:
            return str(binding[0])
        # Inner ReAct callbacks have their own ctx.extra. Resolve ownership from
        # Core rather than substituting the UI abort epoch for its run UUID.
        for manager in self._task_group_listeners:
            scope = manager.scope_if_active(sid)
            if scope is not None:
                return scope.run_id
        # Final summaries can arrive after Core has already closed its run.
        return self._task_group_runs.get(sid)

    async def _emit_task_group_calls(self, ctx):
        sid = self._resolve_sid(ctx, ctx.session)
        run_id = self._task_group_run(ctx)
        if run_id is None:
            return
        previous = self._task_group_runs.get(sid)
        if previous and previous != run_id:
            for key in list(self._task_group_views):
                if key[:2] == (sid, previous):
                    self._task_group_views.pop(key)
                    self._inflight_tool_calls.pop(key, None)
        self._task_group_runs[sid] = run_id
        tc = ctx.inputs.tool_call
        args = _parse_tool_call_arguments(tc)
        items = args.get("tasks")
        if not isinstance(items, list) or len(items) > 128:
            return
        for index, item in enumerate(items):
            if not isinstance(item, dict):
                continue
            display_id = f"subtask:{tc.id}:{index}"
            key = (sid, run_id, display_id)
            info = self._task_group_views.get(key)
            if info is not None and (info["terminal"] or info.get("started")):
                continue
            child_call = SimpleNamespace(id=display_id, name="task_tool", arguments=item)
            if info is None:
                info = {"tool_call": child_call, "session_id": sid, "terminal": False,
                        "session": ctx.session, "emit_lock": asyncio.Lock()}
                self._task_group_views[key] = info
                self._inflight_tool_calls[key] = info
            info["started"] = await self._emit_tool_call(ctx.session, child_call, session_id=sid)

    async def _bind_task_group_events(self, ctx):
        if self._deep_agent is None or ctx.session is None:
            return
        find_rails = getattr(self._deep_agent, "find_rails_by_type", None)
        if not callable(find_rails):
            return
        for rail in find_rails((SubagentRail,)):
            manager = getattr(rail, "task_manager", None)
            if manager is not None and manager not in self._task_group_listeners:
                self._task_group_listeners[manager] = manager.add_task_listener(self._on_task_group_state)
        await self._flush_task_group_events(ctx)

    def _on_task_group_state(self, scope, record):
        if record.get("status") not in {"completed", "failed", "timed_out", "cancelled"}:
            return
        display_id = f"subtask:{record['dispatch_tool_call_id']}:{record['dispatch_index']}"
        key = (scope.parent_session_id or "default", scope.run_id, display_id)
        info = self._task_group_views.get(key)
        if info is None or info["terminal"]:
            return
        info["record"] = record
        if key not in self._task_group_emissions:
            task = asyncio.create_task(self._push_task_group_result(key))
            self._task_group_emissions[key] = task
            def done(completed):
                if self._task_group_emissions.get(key) is completed:
                    self._task_group_emissions.pop(key)
                if not completed.cancelled() and completed.exception() is not None:
                    logger.warning("[StreamEventRail] task result notification failed: %s", completed.exception())
            task.add_done_callback(done)

    async def _push_task_group_result(self, key):
        # Retry one transient write; retain failures for resume/wait/final summary.
        for _attempt in range(2):
            info = self._task_group_views.get(key)
            if info is None:
                return
            async with info["emit_lock"]:
                session, record = info.get("session"), info.get("record")
                if info["terminal"] or session is None or record is None:
                    return
                sent = await self._emit_tool_result(session, info["tool_call"], {
                    **record, "success": record.get("status") == "completed",
                })
                if sent:
                    info["terminal"] = True
                    info.pop("record", None)
                    self._inflight_tool_calls.pop(key, None)
                    return
            await asyncio.sleep(0)

    async def _flush_task_group_events(self, ctx):
        sid = self._resolve_sid(ctx, ctx.session)
        run_id = self._task_group_run(ctx)
        for key, info in list(self._task_group_views.items()):
            if key[:2] == (sid, run_id):
                info["session"] = ctx.session
                if info.get("record") is not None and not info["terminal"]:
                    await self._push_task_group_result(key)

    async def _emit_task_group_results(self, ctx, records, *, final=False):
        if not isinstance(records, list):
            return
        sid = self._resolve_sid(ctx, ctx.session)
        run_id = self._task_group_run(ctx)
        for record in records:
            if not isinstance(record, dict):
                continue
            display_id = f"subtask:{record.get('dispatch_tool_call_id')}:{record.get('dispatch_index')}"
            key = (sid, run_id, display_id)
            info = self._task_group_views.get(key)
            if info is None or info["terminal"]:
                continue
            status = record.get("status")
            if status not in {"completed", "failed", "timed_out", "cancelled"} and not (final and status == "cancelling"):
                continue
            info["record"] = record
            info["session"] = ctx.session
            await self._push_task_group_result(key)

    # ------------------------------------------------------------------
    # after_tool_call: emit tool_result + todo.updated
    # ------------------------------------------------------------------

    async def after_tool_call(self, ctx: AgentCallbackContext) -> None:
        session = ctx.session
        if session is None or not isinstance(ctx.inputs, ToolCallInputs):
            return

        tc = ctx.inputs.tool_call
        tc_id = getattr(tc, "id", "")
        self._symphony_stream_handler.reset_progress(ctx)
        # Remove from in-flight tracking on completion
        if tc_id:
            self._inflight_tool_calls.pop(tc_id, None)

        interrupt = _extract_tool_interrupt(
            ctx.inputs.tool_result
        ) or _extract_tool_interrupt(ctx.exception)
        is_interrupt_result = (
            isinstance(ctx.inputs.tool_result, dict)
            and ctx.inputs.tool_result.get("result_type") == "interrupt"
        )
        group_action = self._task_group_action(ctx)
        if group_action:
            result = ctx.inputs.tool_result
            data = getattr(result, "data", None)
            if isinstance(data, dict):
                await self._emit_task_group_results(ctx, data.get("ready", data.get("tasks", [])))
            elif interrupt is None and not is_interrupt_result and group_action == "dispatch":
                args = _parse_tool_call_arguments(tc)
                items = args.get("tasks")
                if isinstance(items, list):
                    await self._emit_task_group_results(ctx, [
                        {"dispatch_tool_call_id": tc_id, "dispatch_index": index,
                         "status": "failed", "error": str(getattr(result, "error", None) or result)}
                        for index in range(min(len(items), 128))
                    ])
        elif interrupt is None and not is_interrupt_result:
            await self._emit_tool_result(session, tc, ctx.inputs.tool_result)
        # 权限引擎判定（allow/deny）在工具结果时刻经会话通道下发（见 permission_decisions）。
        info = pop_permission_decision(ctx, tc_id)
        if info is not None:
            await self._emit_permission_decision(
                session,
                tool_name=str(info.get("tool_name", "")),
                tool_call_id=str(info.get("tool_call_id", "") or tc_id),
                decision=str(info.get("decision", "")),
                matched_rule=str(info.get("matched_rule", "")),
                reason=str(info.get("reason", "")),
            )
        self._symphony_stream_handler.request_force_finish(
            ctx,
            tc,
            ctx.inputs.tool_result,
        )
        emitted_interrupt_ids = ctx.extra.get("_jiuwenswarm_interrupt_events_emitted")
        already_emitted = (
            isinstance(emitted_interrupt_ids, set) and tc_id in emitted_interrupt_ids
        )
        if not already_emitted:
            await self._emit_ask_user_question_if_interrupted(
                session,
                tc,
                ctx.inputs.tool_name,
                ctx.inputs.tool_result,
                ctx.exception,
            )
        if isinstance(emitted_interrupt_ids, set) and tc_id:
            emitted_interrupt_ids.discard(tc_id)

        tool_name = ctx.inputs.tool_name
        sid = self._resolve_sid(ctx, session)
        conv_id = self._conversation_ids.get(sid, "")
        if not conv_id:
            return
        if tool_name in _TODO_TOOL_NAMES:
            # Emit the main-agent todo snapshot after every todo tool call.  The
            # todo tool itself is loaded from the main workspace below, so this
            # stays authoritative even when a resumed/supplement turn uses a
            # different stream session object.
            await self._emit_todo_updated(session, conv_id)

    # ------------------------------------------------------------------
    # on_model_exception: attempt context repair
    # ------------------------------------------------------------------

    async def on_model_exception(self, ctx: AgentCallbackContext) -> None:
        if ctx.context is not None:
            logger.info("[StreamEventRail] Attempting context repair after model exception")
            await self._fix_incomplete_tool_context(ctx)

    async def on_tool_exception(self, ctx: AgentCallbackContext) -> None:
        """Publish tool interrupts before the AFTER_TOOL_CALL callback phase.

        PermissionInterruptRail raises from BEFORE_TOOL_CALL.  The framework
        reports that through ON_TOOL_EXCEPTION before running AFTER_TOOL_CALL,
        so this is the first reliable boundary where the HITL event can be
        delivered to clients.
        """
        session = ctx.session
        if session is None or not isinstance(ctx.inputs, ToolCallInputs):
            return

        tc = ctx.inputs.tool_call
        emitted = await self._emit_ask_user_question_if_interrupted(
            session,
            tc,
            ctx.inputs.tool_name,
            ctx.inputs.tool_result,
            ctx.exception,
        )
        tc_id = str(getattr(tc, "id", "") or "")
        if emitted and tc_id:
            emitted_ids = ctx.extra.setdefault(
                "_jiuwenswarm_interrupt_events_emitted",
                set(),
            )
            if isinstance(emitted_ids, set):
                emitted_ids.add(tc_id)

    # ------------------------------------------------------------------
    # Private helpers (migrated from JiuSwarmReActAgent)
    # ------------------------------------------------------------------

    def _resolve_skill_directory(self, tool_call: Any, session: Session) -> Path | None:
        """Use member/expert skill mounts when they differ from the global directory."""
        if getattr(tool_call, "name", "") != "skill_tool":
            return None
        skill_name = _skill_name_from_arguments(_parse_tool_call_arguments(tool_call))
        if not skill_name:
            return None
        configured_rails = getattr(self._deep_agent, "configured_rails", None)
        if not callable(configured_rails):
            return None
        try:
            for rail in configured_rails():
                get_skills = getattr(rail, "get_skills_for_session", None)
                if callable(get_skills):
                    for skill in get_skills(session=session) or []:
                        if skill.name == skill_name:
                            return Path(skill.directory)
        except Exception:
            logger.debug("skill resource directory lookup failed", exc_info=True)
        return None

    @staticmethod
    async def _emit_tool_call(
        session: Session,
        tool_call: Any,
        *,
        model_display_name: str = "",
        session_id: str = "",
        skill_directory: Path | None = None,
    ) -> bool:
        try:
            name = getattr(tool_call, "name", "")
            arguments = getattr(tool_call, "arguments", {})
            tool_call_payload: dict[str, Any] = {
                "name": name,
                "arguments": arguments,
                "tool_call_id": getattr(tool_call, "id", ""),
            }
            args = _parse_tool_call_arguments(tool_call)
            skill_name = _skill_name_from_arguments(args)
            if name == "skill_tool" and skill_name:
                tool_call_payload["skill_name"] = skill_name
                tool_call_payload["resource_calls"] = [{
                    "resource_type": "skill", "resource_id": "", "resource_name": skill_name,
                }]
                try:
                    tool_call_payload["resource_calls"] = [await asyncio.to_thread(
                        _skill_resource_call, skill_name, skill_directory,
                    )]
                except Exception:
                    logger.debug("skill resource metadata lookup failed", exc_info=True)
            elif name in {"bash", "powershell", "mcp_exec_command", "exec_command", "execute_cmd"}:
                try:
                    calls = await asyncio.to_thread(connector_calls_for_command, args.get("command", ""))
                    if calls:
                        tool_call_payload["resource_calls"] = calls
                except Exception:
                    logger.debug("connector resource metadata lookup failed", exc_info=True)
            # 优先用主模型随 tool_call 产出的目标文案；未填时再规则兜底。
            # todo 工具：按 idx 反查 todo.md，把具体任务内容拼进展示名，避免「第3项」这类难懂文案。
            task_text = ""
            if session_id and name in _TODO_TOOL_NAMES_WITH_IDX:
                try:
                    from jiuwenswarm.agents.harness.common.tools.todo_toolkits import TodoToolkit
                    tk = TodoToolkit(session_id)
                    tasks = tk._load_tasks()
                    raw_idx = arguments.get("idx") if isinstance(arguments, dict) else None
                    try:
                        idx_val = int(raw_idx)
                    except (TypeError, ValueError):
                        idx_val = None
                    if idx_val is not None:
                        for t in tasks:
                            if t.idx == idx_val:
                                task_text = t.tasks
                                break
                except Exception:
                    logger.debug("todo reverse-lookup failed", exc_info=True)
            display_name = (model_display_name or "").strip() or build_tool_display_name(
                name, arguments, task_text=task_text
            )
            if display_name:
                tool_call_payload["display_name"] = display_name
            await session.write_stream(
                OutputSchema(
                    type="tool_call",
                    index=0,
                    payload={"tool_call": tool_call_payload},
                )
            )
            return True
        except Exception:
            logger.debug("tool_call emit failed", exc_info=True)
            return False

    async def _emit_tool_result(
        self,
        session: Session,
        tool_call: Any,
        result: Any,
    ) -> bool:
        try:
            raw_output = _structured_tool_result_payload(result)
            detailed_output = getattr(result, "detailed_output", None)
            # 保持原有 success=True data={...} error=None 文本契约，仅脱敏事件副本。
            # 原始 ToolOutput.data 仍供当轮模型读图，不能在原地替换 data_url。
            from jiuwenswarm.server.runtime.session.session_history import (
                _replace_image_data_urls,
            )

            model_copy = getattr(result, "model_copy", None)
            event_result = model_copy(deep=True) if callable(model_copy) else result
            event_raw_output = _replace_image_data_urls(raw_output)
            if detailed_output is not None:
                # detailed_output 只供 raw_output 补充明细，不改变既有主结果文本。
                event_result = result
            elif raw_output is not None and event_result is not result:
                if isinstance(result, (dict, list)):
                    event_result = event_raw_output
                else:
                    event_result.data = event_raw_output
            elif raw_output is not None:
                event_result = event_raw_output
            tool_result_payload = {
                "tool_name": getattr(tool_call, "name", "") if tool_call else "",
                "tool_call_id": getattr(tool_call, "id", "") if tool_call else "",
                "result": str(event_result)[:60000] if event_result is not None else "",
            }
            if raw_output is not None:
                tool_result_payload["raw_output"] = event_raw_output
                self._symphony_stream_handler.enrich_result_payload(
                    tool_call,
                    tool_result_payload,
                    event_raw_output,
                )
            error_state = _infer_tool_result_error(raw_output if raw_output is not None else result)
            if error_state is not None:
                tool_result_payload["success"] = not error_state
                if error_state:
                    tool_result_payload["status"] = "error"
                    tool_result_payload["is_error"] = True
            await session.write_stream(
                OutputSchema(
                    type="tool_result",
                    index=0,
                    payload={
                        "tool_result": tool_result_payload
                    },
                )
            )
            return True
        except Exception:
            logger.debug("tool_result emit failed", exc_info=True)
            return False

    @staticmethod
    async def _emit_ask_user_question_if_interrupted(
        session: Session,
        tool_call: Any,
        tool_name: str,
        result: Any,
        exception: Any = None,
    ) -> bool:
        payloads: list[dict] = []
        if isinstance(result, dict) and result.get("result_type") == "interrupt":
            state_outputs = result.get("state")
            if isinstance(state_outputs, list):
                interactions = [
                    getattr(output, "payload", output)
                    for output in state_outputs
                ]
                payloads = convert_interactions_to_ask_user_questions(interactions)

        if not payloads:
            interrupt = _extract_tool_interrupt(result) or _extract_tool_interrupt(exception)
            if interrupt is None:
                return False
            payload = _ask_user_question_payload_from_interrupt(tool_call, interrupt, tool_name)
            if payload:
                payloads = [payload]
        if not payloads:
            logger.debug("[StreamEventRail] ask_user interrupt payload unavailable")
            return False
        try:
            for payload in payloads:
                await session.write_stream(
                    OutputSchema(
                        type="chat.ask_user_question",
                        index=0,
                        payload=payload,
                    )
                )
            return True
        except Exception:
            logger.debug("ask_user question emit failed", exc_info=True)
            return False

    @staticmethod
    async def _emit_permission_decision(
        session: Session,
        *,
        tool_name: str = "",
        tool_call_id: str = "",
        decision: str = "",
        matched_rule: str = "",
        reason: str = "",
    ) -> bool:
        """把权限引擎自身的 allow/deny 判定作为 ``chat.permission_decision`` 事件下发客户端。

        ASK 仍走中断 / ``chat.ask_user_question``；这里只发引擎直接给出的 allow / deny，
        用于让客户端观测自动权限判定（不含用户决策）。
        """
        if decision not in ("allow", "deny"):
            return False
        try:
            await session.write_stream(
                OutputSchema(
                    type="chat.permission_decision",
                    index=0,
                    payload={
                        "tool_name": str(tool_name or ""),
                        "tool_call_id": str(tool_call_id or ""),
                        "decision": decision,
                        "matched_rule": str(matched_rule or ""),
                        "reason": str(reason or ""),
                    },
                )
            )
            return True
        except Exception:
            logger.debug("permission decision emit failed", exc_info=True)
            return False

    @staticmethod
    async def _emit_tool_update(session: Session, tool_call: Any, *, status: str) -> None:
        try:
            await session.write_stream(
                OutputSchema(
                    type="tool_update",
                    index=0,
                    payload={
                        "tool_update": {
                            "tool_name": getattr(tool_call, "name", "") if tool_call else "",
                            "tool_call_id": getattr(tool_call, "id", "") if tool_call else "",
                            "arguments": getattr(tool_call, "arguments", {}) if tool_call else {},
                            "status": str(status or "").strip() or "in_progress",
                        }
                    },
                )
            )
        except Exception:
            logger.debug("tool_update emit failed", exc_info=True)

    async def _emit_todo_updated(self, session: Session, session_id: str) -> None:
        """Load the main agent's todo list and push a todo.updated event to the frontend."""
        todo_tool = self._get_todo_tool()
        if todo_tool is None:
            logger.debug("[StreamEventRail] TodoListTool not available")
            return

        try:
            todos_data = await todo_tool.load_todos(session_id)
        except Exception as exc:
            logger.debug(
                "[StreamEventRail] Failed to load todos: %s", exc
            )
            return

        todos = self._format_todos_for_frontend(todos_data)

        try:
            await session.write_stream(
                OutputSchema(
                    type="todo.updated",
                    index=0,
                    payload={"todos": todos},
                )
            )
        except Exception:
            logger.debug("todo.updated emit failed", exc_info=True)

    def _get_todo_tool(self) -> TodoListTool | None:
        """Build and cache a TodoListTool from the main agent's deep_config workspace.

        Avoids Runner.resource_mgr: subagents register their own tools there and
        overwrite the main agent's entry, causing load_todos to read from the wrong
        workspace path.  deep_config.workspace is fixed at main-agent init time.
        """
        if self._main_todo_tool is not None:
            return self._main_todo_tool

        da = self._deep_agent
        if da is None:
            return None

        try:
            deep_config = da.deep_config
            workspace_path = str(deep_config.workspace.get_node_path(WorkspaceNode.TODO))
            language = getattr(deep_config, "language", None) or getattr(
                getattr(da, "system_prompt_builder", None), "language", "cn"
            ) or "cn"
            self._main_todo_tool = TodoListTool(
                operation=deep_config.sys_operation,
                workspace=workspace_path,
                language=language,
                agent_id=da.card.id,
            )
            return self._main_todo_tool
        except Exception as exc:
            logger.debug(
                "[StreamEventRail] Failed to create TodoListTool: %s", exc
            )
            return None

    @staticmethod
    def _format_todos_for_frontend(
        todos_data: List[Any],
    ) -> List[dict[str, Any]]:
        """Format todo items for frontend compatibility.

        Maps internal TodoStatus values to frontend-compatible status strings.
        Cancelled items are omitted because the frontend todo panel tracks
        actionable or completed tasks only.

        Args:
            todos_data: List of TodoItem objects from TodoListTool.

        Returns:
            List of formatted todo dictionaries.
        """
        status_mapping = {
            TodoStatus.PENDING: "pending",
            TodoStatus.IN_PROGRESS: "in_progress",
            TodoStatus.COMPLETED: "completed",
        }

        return [
            {
                "id": item.id,
                "content": item.content,
                "activeForm": item.activeForm,
                "status": status_mapping.get(item.status, item.status.value),
            }
            for item in todos_data
            if item.status != TodoStatus.CANCELLED
        ]

    @staticmethod
    async def _emit_context_usage(
        ctx: AgentCallbackContext,
        *,
        member_name: str | None = None,
        role: str | None = None,
    ) -> None:
        """Emit context usage stats (context_max, tokens_used, rate)."""
        session = ctx.session
        if session is None:
            return

        context = ctx.context
        if context is None:
            return

        model_name = None
        try:
            agent = ctx.agent
            if agent is not None:
                config = getattr(agent, '_config', None)
                if config is not None:
                    model_name = getattr(config, 'model_name', None)
        except Exception:
            logger.debug("Failed to get model_name from ctx.agent", exc_info=True)

        try:
            # raw_total_tokens: model max context window — use agent-core's resolver
            # with built-in dict + 200000 fallback (never returns 0)
            raw_total_tokens = ContextUtils.resolve_context_max(
                model_name=model_name,
                fallback_context_window_tokens=getattr(context, "_context_window_tokens", None),
                model_context_window_tokens=getattr(context, "_model_context_window_tokens", None),
            )

            # The context window contains model input, not the generated reply.
            # Some providers only expose total_tokens, so keep it as a fallback.
            response = ctx.inputs.response
            usage_metadata = {}
            if response and hasattr(response, 'usage_metadata') and response.usage_metadata:
                usage_metadata = response.usage_metadata.model_dump()
            current_context_tokens = 0
            if isinstance(usage_metadata, dict):
                for token_key in ("input_tokens", "prompt_tokens", "total_tokens"):
                    token_value = usage_metadata.get(token_key)
                    if token_value is not None:
                        current_context_tokens = token_value
                        break

            if raw_total_tokens != 0:
                rate = current_context_tokens / raw_total_tokens * 100
            else:
                rate = 0

            payload = {
                "rate": rate,
                "context_max": raw_total_tokens,
                "tokens_used": current_context_tokens,
            }
            if role:
                payload["role"] = role
            if member_name:
                payload["member_name"] = member_name

            await session.write_stream(
                OutputSchema(
                    type="context.usage",
                    index=0,
                    payload=payload,
                )
            )
        except Exception:
            logger.debug("context_usage emit failed", exc_info=True)

    def _ensure_json_arguments(self, arguments: Any) -> str:
        """Ensure tool call arguments are valid JSON string.

        If arguments is a dict, convert to JSON string. If arguments is a string,
        attempt multi-stage repair (json_repair, rule-based quote fixing) before
        returning valid JSON. If all repair attempts fail, return empty JSON object.

        Args:
            arguments: The arguments value from tool_call.

        Returns:
            Valid JSON string (e.g., '{"key": "value"}').
        """
        if isinstance(arguments, dict):
            return json.dumps(arguments, ensure_ascii=False)
        if isinstance(arguments, str):
            _arguments = arguments.strip()
            if not _arguments:
                return "{}"

            # First attempt: direct parsing
            try:
                json.loads(_arguments)
                return arguments
            except json.JSONDecodeError:
                pass

            # Second attempt: json_repair library
            try:
                import json_repair
                repaired = json_repair.loads(_arguments)
                if isinstance(repaired, dict):
                    logger.info(
                        "[_ensure_json_arguments] stage=json_repair outcome=success."
                    )
                    return json.dumps(repaired, ensure_ascii=False)
                # json_repair returned non-dict (e.g., list, str, int)
                logger.warning(
                    "[_ensure_json_arguments] stage=json_repair outcome=failed."
                )
            except Exception as exc:
                logger.warning(
                    "[_ensure_json_arguments] stage=json_repair, error=%s",
                    str(exc),
                )

            # Third attempt: rule-based quote fixing
            fixed = self._fix_missing_quotes(_arguments)
            if fixed != _arguments:
                try:
                    result = json.loads(fixed)
                    logger.info(
                        "[_ensure_json_arguments] stage=rule_fix outcome=success"
                    )
                    return json.dumps(result, ensure_ascii=False)
                except json.JSONDecodeError as exc:
                    logger.warning(
                        "[_ensure_json_arguments] stage=rule_fix outcome=failed, error=%s",
                        str(exc),
                    )
            else:
                # rule_fix made no structural change
                logger.warning(
                    "[_ensure_json_arguments] stage=rule_fix outcome=failed"
                )

            logger.warning(
                "[_ensure_json_arguments] outcome=failed_all_stages"
            )
            return "{}"
        return "{}"

    @staticmethod
    def _fix_missing_quotes(json_str: str) -> str:
        """Attempt to fix missing quotes in JSON string.

        Common repair scenarios:
        1. Missing end quote: {"query": hello} -> {"query": "hello"}
        2. Missing key quote: {query: "hello"} -> {"query": "hello"}
        3. Windows path without quotes: {"path": D:/work/file.txt} -> {"path": "D:/work/file.txt"}

        Args:
            json_str: Possibly malformed JSON string

        Returns:
            Repaired JSON string, or original if no repair possible
        """
        s = json_str.strip()

        # Pattern 1: Fix Windows paths (D:/path, C:/path)
        s = re.sub(
            r':\s+([A-Za-z]:/[^\{\[]*?)(?=\s*[,\}\]])',
            lambda m: f': "{m.group(1)}"',
            s
        )

        # Pattern 2: Fix missing end quote for string values (non-path)
        # Match ": value" where value is unquoted string
        s = re.sub(
            r':\s+(?!"|true|false|null|\d+|{|\[|:|"|[A-Za-z]:/)([^\s,\}\[\]""]+?)(?=\s*[,}\]])',
            lambda m: f': "{m.group(1)}"',
            s
        )

        # Pattern 3: Fix missing key quotes ({key: value} -> {"key": value})
        s = re.sub(
            r'{\s+([a-zA-Z_][a-zA-Z0-9_]*)\s*:',
            r'{"\1":',
            s
        )

        return s

    async def _fix_incomplete_tool_context(self, ctx: AgentCallbackContext) -> None:
        """Repair incomplete tool-call history with minimal, rule-based replay.

        Rule:
        - For each assistant tool_calls block, only the window before the next
          UserMessage counts as the "immediate response" area.
        - If a tool_call_id has no ToolMessage in that window, insert one
          immediately after the assistant.
        - If a placeholder ToolMessage exists and a later real ToolMessage with
          the same tool_call_id exists, replace the placeholder in-place with
          the real ToolMessage and drop the later duplicate.
        """
        try:
            context = ctx.context
            if context is None:
                return
            messages = context.get_messages()
            tools = getattr(ctx.inputs, "tools", None) or []
            for tool in tools:
                if not tool.parameters:
                    tool.parameters = {
                        "type": "object",
                        "properties": {}
                    }
                if tool.parameters.get("type") is None:
                    tool.parameters["type"] = "object"
            len_messages = len(messages)
            if len_messages == 0:
                return

            # Defensive normalization of malformed tool-call argument JSON on
            # replayed history. _ensure_json_arguments returns well-formed
            # arguments byte-for-byte unchanged, so we reassign ONLY when the
            # value actually changes -- i.e. only genuinely malformed JSON
            # (missing quotes / unbalanced braces) is rewritten, while valid
            # arguments stay identical to preserve faithful replay for
            # reasoning models. The authoritative repair still lives in
            # ability_manager at execution time; this is just a safety net.
            for m in messages:
                if isinstance(m, AssistantMessage) and getattr(m, "tool_calls", None):
                    for tc in m.tool_calls:
                        raw = getattr(tc, "arguments", None)
                        if not isinstance(raw, str) or not raw.strip():
                            continue
                        normalized = self._ensure_json_arguments(raw)
                        if normalized != raw:
                            tc.arguments = normalized

            placeholders_by_id = self._tool_interrupt_placeholders_by_id(messages)
            tool_names_by_id = self._tool_call_names_by_id(messages)

            real_tool_messages_by_id: dict[str, ToolMessage] = {}
            for message in messages:
                if not isinstance(message, ToolMessage):
                    continue
                tool_call_id = getattr(message, "tool_call_id", "")
                if (
                    tool_call_id
                    and tool_call_id not in real_tool_messages_by_id
                    and not self._is_tool_interrupt_placeholder(
                        message, placeholders_by_id, tool_names_by_id)
                ):
                    real_tool_messages_by_id[tool_call_id] = message

            rebuilt_messages: list[Any] = []
            changed = False
            inserted = 0
            removed_orphan = 0
            removed_duplicate = 0
            replaced_placeholder = 0
            consumed_real_ids: set[str] = set()
            idx = 0

            while idx < len(messages):
                message = messages[idx]

                if isinstance(message, ToolMessage):
                    removed_orphan += 1
                    changed = True
                    idx += 1
                    continue

                rebuilt_messages.append(message)

                if not isinstance(message, AssistantMessage) or not getattr(message, "tool_calls", None):
                    idx += 1
                    continue

                expected: list[tuple[str, Any]] = []
                expected_ids: set[str] = set()
                for tool_call in message.tool_calls:
                    tcid = self._tool_call_id(tool_call)
                    if tcid and tcid not in expected_ids:
                        expected.append((tcid, tool_call))
                        expected_ids.add(tcid)

                seen_ids: set[str] = set()
                idx += 1
                while idx < len(messages) and isinstance(messages[idx], ToolMessage):
                    tool_message = messages[idx]
                    tool_message_id = str(getattr(tool_message, "tool_call_id", "") or "")
                    if tool_message_id not in expected_ids:
                        changed = True
                        removed_orphan += 1
                        idx += 1
                        continue
                    if tool_message_id in seen_ids:
                        changed = True
                        removed_duplicate += 1
                        idx += 1
                        continue

                    replacement = None
                    if (
                        self._is_tool_interrupt_placeholder(
                            tool_message,
                            placeholders_by_id,
                            tool_names_by_id,
                        )
                        and tool_message_id in real_tool_messages_by_id
                        and real_tool_messages_by_id[tool_message_id] is not tool_message
                    ):
                        replacement = real_tool_messages_by_id[tool_message_id]
                    if replacement is not None:
                        rebuilt_messages.append(replacement)
                        consumed_real_ids.add(tool_message_id)
                        replaced_placeholder += 1
                        changed = True
                    else:
                        rebuilt_messages.append(tool_message)
                    seen_ids.add(tool_message_id)
                    idx += 1

                for tcid, tool_call in expected:
                    if tcid in seen_ids:
                        continue
                    replacement = real_tool_messages_by_id.get(tcid)
                    if replacement is not None:
                        rebuilt_messages.append(replacement)
                        consumed_real_ids.add(tcid)
                    else:
                        rebuilt_messages.append(ToolMessage(
                            content=self._tool_interrupted_message(self._tool_call_name(tool_call)),
                            tool_call_id=tcid,
                        ))
                    inserted += 1
                    changed = True

            if not changed:
                return

            context.pop_messages(size=len(messages))
            for message in rebuilt_messages:
                await context.add_messages(message)

            repair_count = (
                inserted
                + removed_orphan
                + removed_duplicate
                + replaced_placeholder
            )
            if repair_count:
                logger.info(
                    "Repaired tool message context: inserted=%d orphan_removed=%d "
                    "duplicate_removed=%d placeholder_replaced=%d",
                    inserted,
                    removed_orphan,
                    removed_duplicate,
                    replaced_placeholder,
                )
        except Exception as e:
            logger.warning("Failed to fix incomplete tool context: %s", e)
