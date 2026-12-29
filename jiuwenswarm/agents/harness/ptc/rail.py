# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Orthogonal ``PTCRail`` layered on top of Work (Deep) and Code base adapters.

Implements Sections 5.2, 5.11.1, and INV-01 / INV-02 / INV-06:
- Never loads ``jiuwenswarm_ptc_v8`` during init or ``before_model_call``.
- Partitions ``AbilityManager`` tools into Classes A / B / C / D from a single
  authoritative snapshot on first ``before_model_call`` (preserving KV Cache):
  - Keeps Class A outer tools (`run_code`, `wait_code`, user interaction &
    delivery, subagent delegation, multimodal tools, ClientTools) in
    `inputs.tools`.
  - Removes `tool_search` / `tool_call` from top-level `inputs.tools` and
    removes conflicting `progressive_tool_rules` / `tool_retrieval` prompt
    sections.
  - Injects `ptc_programmatic_tools` prompt section at priority 74
    (`SystemPromptPriority.PTC_PROGRAMMATIC_TOOLS`).
  - Freezes `run_code.description` with the high-frequency tool TS
    signatures intersected with live registrations.
- Cleans up any lingering active Script Run / Isolate on `after_invoke`.
"""

from __future__ import annotations

import json
import logging
from typing import Any
from uuid import uuid4

from openjiuwen.core.foundation.tool import ToolExposure, ToolInfo
from openjiuwen.core.foundation.llm import UserMessage
from openjiuwen.core.session import with_session
from openjiuwen.core.single_agent.rail.base import AgentCallbackContext
from openjiuwen.harness.prompts import PromptSection
from openjiuwen.harness.rails.base import DeepAgentRail
from openjiuwen.harness.rails.progressive_tool_rail import _NESTED_TOOL_CALL_KEY

from jiuwenswarm.agents.harness.common.prompt.priority_registry import (
    SystemPromptPriority,
)
from jiuwenswarm.agents.harness.ptc.config import PTCConfig, load_ptc_config
from jiuwenswarm.agents.harness.ptc.declarations import (
    PTC_ENTRY_TOOLS,
    PTC_OUTER_DIRECT_TOOLS,
    PTCToolPartition,
    PTCTypeDeclarationGenerator,
    is_outer_direct_tool,
)
from jiuwenswarm.agents.harness.ptc.manager import (
    PTCExecutionContext,
    PTCScriptRunManager,
    get_ptc_run_manager,
)
from jiuwenswarm.agents.harness.ptc.store.manager import get_ptc_store_manager
from jiuwenswarm.agents.harness.ptc.prompts import (
    render_ptc_prompt_section,
    render_run_code_description,
    render_wait_code_description,
)
from jiuwenswarm.agents.harness.ptc.tools import RunCodeTool, WaitCodeTool

logger = logging.getLogger(__name__)

PTC_PROMPT_SECTION_NAME = "ptc_programmatic_tools"
_CONFLICTING_PROMPT_SECTIONS = ("progressive_tool_rules", "tool_retrieval")
_PTC_NESTED_TOOL_CALL_COUNT_KEY = "__ptc_progressive_nested_tool_call_count__"
_PTC_NESTED_TOOL_CALL_PREVIOUS_KEY = "__ptc_progressive_nested_tool_call_previous__"


def _list_ability_tool_cards(ability_manager: Any) -> list[Any]:
    if ability_manager is None:
        return []
    for attr in ("list_tool_cards", "get_tool_cards", "list_abilities"):
        fn = getattr(ability_manager, attr, None)
        if callable(fn):
            try:
                cards = fn()
                if cards is not None:
                    return list(cards)
            except Exception:  # noqa: BLE001
                continue
    raw_map = getattr(ability_manager, "_tools", None) or getattr(ability_manager, "tools", None)
    if isinstance(raw_map, dict):
        out = []
        for item in raw_map.values():
            card = getattr(item, "card", item)
            out.append(card)
        return out
    return []


def _get_tool_name(tool_obj: Any) -> str:
    if isinstance(tool_obj, dict):
        if "function" in tool_obj and isinstance(tool_obj["function"], dict):
            return str(tool_obj["function"].get("name") or "")
        return str(tool_obj.get("name") or "")
    card = getattr(tool_obj, "card", None)
    if card is not None and getattr(card, "name", None):
        return str(card.name)
    return str(getattr(tool_obj, "name", "") or "")


def _session_id_from_session(session: Any) -> str:
    if session is None:
        return ""
    for attr in ("get_session_id", "session_id"):
        val = getattr(session, attr, None)
        if callable(val):
            sid = val()
            if sid:
                return str(sid)
        elif isinstance(val, str) and val:
            return val
    return ""


def _session_id_from_ctx(ctx: AgentCallbackContext) -> str:
    return _session_id_from_session(getattr(ctx, "session", None)) or "default"


class PTCRail(DeepAgentRail):
    """Orthogonal PTC rail attached to ``ptc:work:*`` and ``ptc:code:*`` instances."""

    priority = 80

    @staticmethod
    def _expose_outer_tools(agent: Any) -> None:
        """Keep registered outer-only tools directly visible on this PTC agent."""
        manager = getattr(agent, "ability_manager", None)
        # The memory plugin and dynamic capability providers register tools
        # after before_invoke. Extend this manager's registration-time policy
        # before those callbacks so the bundled ProgressiveToolRail never
        # observes a transient deferred registration for an outer-only tool.
        direct_names = getattr(manager, "_direct_tool_names", None)
        if isinstance(direct_names, set):
            direct_names.update(PTC_OUTER_DIRECT_TOOLS)
        # openjiuwen restores stateless cards from a per-manager exposure cache
        # on get/list. Keep that cache in sync without changing other agents'
        # policies for the shared card.
        stateless_exposures = getattr(manager, "_stateless_tool_exposures", None)
        for card in _list_ability_tool_cards(manager):
            name = _get_tool_name(card)
            if is_outer_direct_tool(name, card):
                card.exposure = ToolExposure.DIRECT
                if isinstance(stateless_exposures, dict) and name in stateless_exposures:
                    stateless_exposures[name] = ToolExposure.DIRECT

    async def before_invoke(self, ctx: AgentCallbackContext) -> None:
        """Resolve outer exposure before progressive discovery caches its catalog."""
        self._expose_outer_tools(ctx.agent)

    def __init__(
        self,
        *,
        profile: str = "work",
        run_manager: PTCScriptRunManager | None = None,
        config: PTCConfig | None = None,
        language: str = "en",
    ) -> None:
        super().__init__()
        self._profile = "code" if str(profile).strip().lower().startswith("code") else "work"
        self._run_manager = run_manager or get_ptc_run_manager()
        self._config = config
        self._language = "en" if self._profile == "code" else (language or "en")
        self._frozen_partition: PTCToolPartition | None = None
        self._frozen_run_code_desc: str | None = None
        self._frozen_prompt_body: str | None = None
        self._frozen_store_enabled: bool | None = None
        self._active_session_id: str = "default"
        self._active_session: Any = None
        self._active_agent: Any = None
        self._run_code_tool: RunCodeTool | None = None
        self._wait_code_tool: WaitCodeTool | None = None

    @property
    def profile(self) -> str:
        return self._profile

    @property
    def run_manager(self) -> PTCScriptRunManager:
        return self._run_manager

    @property
    def frozen_partition(self) -> PTCToolPartition | None:
        return self._frozen_partition

    def init(self, agent: Any) -> None:
        """Attach ``run_code`` and ``wait_code`` to *agent* without loading V8."""
        super().init(agent)
        self._active_agent = agent
        self._expose_outer_tools(agent)
        if getattr(self, "system_prompt_builder", None) is None:
            self.system_prompt_builder = getattr(agent, "system_prompt_builder", None)
        cfg = self._config or load_ptc_config()
        self._run_code_tool = RunCodeTool(
            manager=self._run_manager,
            context_provider=self._build_execution_context,
            language=self._language,
            profile=self._profile,
            store_enabled=cfg.store_enabled,
        )
        self._wait_code_tool = WaitCodeTool(
            manager=self._run_manager,
            session_id_provider=lambda: self._active_session_id,
            language=self._language,
            profile=self._profile,
        )
        ability_mgr = getattr(agent, "ability_manager", None)
        if ability_mgr is not None:
            add_ability_fn = getattr(ability_mgr, "add_ability", None)
            add_fn = getattr(ability_mgr, "add", None) or getattr(ability_mgr, "register", None)
            for tool in (self._run_code_tool, self._wait_code_tool):
                try:
                    if callable(add_ability_fn):
                        add_ability_fn(tool.card, tool)
                    elif callable(add_fn):
                        add_fn(tool.card)
                except Exception:  # noqa: BLE001 - duplicate registration is harmless
                    logger.debug("[PTCRail] tool registration skipped for %s", tool.card.name)

    def uninit(self, agent: Any) -> None:
        """Mirror ``init`` by removing ``run_code`` and ``wait_code`` from *agent*."""
        ability_mgr = getattr(agent, "ability_manager", None)
        if ability_mgr is not None:
            remove_ability_fn = getattr(ability_mgr, "remove_ability", None)
            remove_fn = getattr(ability_mgr, "remove", None)
            for name in ("run_code", "wait_code"):
                try:
                    if callable(remove_ability_fn):
                        remove_ability_fn(name)
                    elif callable(remove_fn):
                        remove_fn(name)
                except Exception:  # noqa: BLE001
                    logger.debug("[PTCRail] tool unregistration skipped for %s", name)
        self._run_code_tool = None
        self._wait_code_tool = None

    def _build_execution_context(
        self,
        *,
        session: Any = None,
        callback_context: Any = None,
    ) -> PTCExecutionContext:
        partition = self._frozen_partition
        if partition is None:
            ability_mgr = getattr(self._active_agent, "ability_manager", None)
            partition = PTCTypeDeclarationGenerator.partition_tools(
                _list_ability_tool_cards(ability_mgr)
            )
            self._frozen_partition = partition
        effective_session = (
            session
            or (getattr(callback_context, "session", None) if callback_context is not None else None)
            or self._active_session
        )
        effective_session_id = _session_id_from_session(effective_session) or self._active_session_id
        cfg = self._config or load_ptc_config()

        async def _bound_executor(tool_name: str, args: dict[str, Any]) -> Any:
            return await self._execute_host_tool(
                tool_name,
                args,
                session=effective_session,
                callback_context=callback_context,
            )

        return PTCExecutionContext(
            session_id=effective_session_id,
            tool_names=partition.all_script_tool_names,
            all_tools=partition.all_tools_metadata,
            executor=_bound_executor,
            session=effective_session,
            config=cfg,
            permission_future_holder=None,  # P2 seam
            store_enabled=(
                self._frozen_store_enabled
                if self._frozen_store_enabled is not None
                else cfg.store_enabled
            ),
        )

    async def _execute_host_tool(
        self,
        tool_name: str,
        args: dict[str, Any],
        *,
        session: Any = None,
        callback_context: Any = None,
    ) -> Any:
        """Execute one tool through the host agent's AbilityManager (including TOOL_CHECK & rails)."""
        agent = (
            getattr(callback_context, "agent", None)
            if callback_context is not None
            else None
        ) or self._active_agent
        ability_mgr = getattr(agent, "ability_manager", None) if agent is not None else None
        if ability_mgr is None:
            raise RuntimeError(f"AbilityManager unavailable for PTC sub-call '{tool_name}'")

        effective_session = session or self._active_session
        execute_fn = getattr(ability_mgr, "execute", None)
        if callable(execute_fn):
            from openjiuwen.core.foundation.llm.schema.tool_call import ToolCall

            serialized_args = json.dumps(args or {}, ensure_ascii=False, default=str)
            tc = ToolCall(
                id=f"ptc_{tool_name}_{uuid4().hex[:8]}",
                type="function",
                name=tool_name,
                arguments=serialized_args,
            )
            exec_ctx = callback_context
            if exec_ctx is None:
                exec_ctx = AgentCallbackContext(
                    agent=agent,
                    session=effective_session,
                )
            # PTC dispatches deferred tools from inside the run_code host
            # callback instead of through AgentCore's tool_call wrapper.  Keep
            # the same marker on the callback context so ProgressiveToolRail
            # recognizes this as an authorized nested call after tool_search.
            extra = getattr(exec_ctx, "extra", None)
            if not isinstance(extra, dict):
                extra = {}
                try:
                    exec_ctx.extra = extra
                except Exception:  # noqa: BLE001 - lightweight test contexts may be immutable
                    extra = None
            if extra is not None:
                raw_count = extra.get(_PTC_NESTED_TOOL_CALL_COUNT_KEY, 0)
                try:
                    count = max(0, int(raw_count))
                except (TypeError, ValueError):
                    count = 0
                if count == 0:
                    extra[_PTC_NESTED_TOOL_CALL_PREVIOUS_KEY] = (
                        _NESTED_TOOL_CALL_KEY in extra,
                        extra.get(_NESTED_TOOL_CALL_KEY),
                    )
                extra[_PTC_NESTED_TOOL_CALL_COUNT_KEY] = count + 1
                extra[_NESTED_TOOL_CALL_KEY] = True
            try:
                # File tools read the current session from the core context variable.
                # Passing session to AbilityManager alone does not bind that context.
                res = await with_session(effective_session)(execute_fn)(exec_ctx, tc, session=effective_session)
            finally:
                if extra is not None:
                    raw_count = extra.get(_PTC_NESTED_TOOL_CALL_COUNT_KEY, 1)
                    try:
                        count = max(0, int(raw_count)) - 1
                    except (TypeError, ValueError):
                        count = 0
                    if count > 0:
                        extra[_PTC_NESTED_TOOL_CALL_COUNT_KEY] = count
                    else:
                        previous = extra.pop(_PTC_NESTED_TOOL_CALL_PREVIOUS_KEY, (False, None))
                        extra.pop(_PTC_NESTED_TOOL_CALL_COUNT_KEY, None)
                        if previous[0]:
                            extra[_NESTED_TOOL_CALL_KEY] = previous[1]
                        else:
                            extra.pop(_NESTED_TOOL_CALL_KEY, None)
            raw_result: Any = res
            if isinstance(res, list) and len(res) == 1:
                entry = res[0]
                if isinstance(entry, tuple) and len(entry) == 2:
                    raw_result = entry[0]
                else:
                    raw_result = entry
            if isinstance(raw_result, BaseException):
                raise raw_result
            if isinstance(raw_result, str) and raw_result.startswith("[PERMISSION_DENIED]"):
                raise PermissionError(raw_result)
            return raw_result

        tool = None
        get_fn = getattr(ability_mgr, "get", None)
        if callable(get_fn):
            tool = get_fn(tool_name)
        if tool is not None and callable(getattr(tool, "invoke", None)):
            return await with_session(effective_session)(tool.invoke)(args)
        raise RuntimeError(f"Tool '{tool_name}' could not be dispatched")

    def _normalize_deferred_exposure(self, partition: PTCToolPartition) -> None:
        """Normalize Class C tools that were originally DIRECT into DEFERRED on PTC-only instance."""
        for card in partition.deferred_cards:
            if getattr(card, "exposure", None) == ToolExposure.DIRECT:
                try:
                    card.exposure = ToolExposure.DEFERRED
                except Exception:  # noqa: BLE001
                    pass

    def _ensure_frozen_surface(self, ctx: AgentCallbackContext) -> PTCToolPartition:
        if self._frozen_partition is not None:
            return self._frozen_partition

        agent = getattr(ctx, "agent", None) or self._active_agent
        if agent is not None:
            self._active_agent = agent
        ability_mgr = getattr(agent, "ability_manager", None) if agent is not None else None
        cards = _list_ability_tool_cards(ability_mgr)
        self._expose_outer_tools(agent)

        # Also inspect inputs.tools if AbilityManager cards were not populated (e.g. unit test mocks).
        inputs = getattr(ctx, "inputs", None)
        input_tools = getattr(inputs, "tools", None) if inputs is not None else None
        if not cards and isinstance(input_tools, list):
            cards = list(input_tools)

        partition = PTCTypeDeclarationGenerator.partition_tools(cards)
        self._normalize_deferred_exposure(partition)
        cfg = self._config or load_ptc_config()
        self._frozen_store_enabled = bool(cfg.store_enabled)
        self._frozen_partition = partition
        self._frozen_run_code_desc = render_run_code_description(
            partition.high_freq_direct_cards,
            language=self._language,
            profile=self._profile,
            store_enabled=self._frozen_store_enabled,
        )
        self._frozen_prompt_body = render_ptc_prompt_section(
            partition.deferred_cards,
            language=self._language,
            profile=self._profile,
            store_enabled=self._frozen_store_enabled,
        )
        if self._run_code_tool is not None:
            self._run_code_tool.update_description(self._frozen_run_code_desc)
        return partition

    async def before_model_call(self, ctx: AgentCallbackContext) -> None:
        """Filter top-level ``inputs.tools`` and inject frozen PTC prompt section."""
        self._active_session = getattr(ctx, "session", None)
        self._active_session_id = _session_id_from_ctx(ctx)
        self._ensure_frozen_surface(ctx)
        # Runtime settings can register outer tools after the prompt is frozen.
        # Their visibility follows the live registry on every model call.
        agent = getattr(ctx, "agent", None) or self._active_agent
        self._expose_outer_tools(agent)

        # 1. Replace conflicting progressive disclosure sections with ptc_programmatic_tools (priority 74).
        builder = getattr(self, "system_prompt_builder", None) or getattr(
            getattr(ctx, "agent", None), "system_prompt_builder", None
        )
        if builder is not None:
            remove_fn = getattr(builder, "remove_section", None)
            if callable(remove_fn):
                for section_name in _CONFLICTING_PROMPT_SECTIONS:
                    try:
                        remove_fn(section_name)
                    except Exception:  # noqa: BLE001
                        pass
            add_fn = getattr(builder, "add_section", None)
            if callable(add_fn) and self._frozen_prompt_body is not None:
                add_fn(
                    PromptSection(
                        name=PTC_PROMPT_SECTION_NAME,
                        content={"en": self._frozen_prompt_body, "cn": self._frozen_prompt_body},
                        priority=int(SystemPromptPriority.PTC_PROGRAMMATIC_TOOLS),
                    )
                )

        # 2. Filter top-level inputs.tools: keep only Class A outer direct tools + run_code/wait_code.
        inputs = getattr(ctx, "inputs", None)
        tools_list = getattr(inputs, "tools", None) if inputs is not None else None
        if isinstance(tools_list, list):
            kept: list[Any] = []
            seen_names: set[str] = set()
            for tool_item in tools_list:
                name = _get_tool_name(tool_item)
                if not name or name in seen_names:
                    continue
                if is_outer_direct_tool(name, tool_item):
                    if name == "run_code" and self._frozen_run_code_desc is not None:
                        _apply_tool_description(tool_item, self._frozen_run_code_desc)
                    elif name == "wait_code":
                        _apply_tool_description(
                            tool_item,
                            render_wait_code_description(
                                language=self._language, profile=self._profile
                            ),
                        )
                    kept.append(tool_item)
                    seen_names.add(name)

            # Ensure run_code and wait_code are present on the outer surface.
            if "run_code" not in seen_names and self._run_code_tool is not None:
                kept.insert(0, _card_to_outer_tool_item(self._run_code_tool.card, tools_list))
                seen_names.add("run_code")
            if "wait_code" not in seen_names and self._wait_code_tool is not None:
                kept.insert(
                    1 if "run_code" in seen_names else 0,
                    _card_to_outer_tool_item(self._wait_code_tool.card, tools_list),
                )
                seen_names.add("wait_code")

            # Guarantee any Class A tool registered as DEFERRED still remains visible top-level.
            ability_mgr = getattr(agent, "ability_manager", None)
            for card in _list_ability_tool_cards(ability_mgr):
                cname = _get_tool_name(card)
                if is_outer_direct_tool(cname, card) and cname not in seen_names and cname not in PTC_ENTRY_TOOLS:
                    kept.append(_card_to_outer_tool_item(card, tools_list))
                    seen_names.add(cname)

            inputs.tools = kept

        await self._maybe_add_store_compaction_reminder(ctx)

    async def _maybe_add_store_compaction_reminder(self, ctx: AgentCallbackContext) -> None:
        context = getattr(ctx, "context", None)
        session = getattr(ctx, "session", None)
        if not self._frozen_store_enabled or context is None or session is None:
            return
        compaction_id = str(getattr(context, "summary_compaction_id", "") or "").strip()
        if not compaction_id:
            return
        get_state = getattr(session, "get_state", None)
        update_state = getattr(session, "update_state", None)
        if not callable(get_state) or not callable(update_state):
            return
        state = get_state("ptc_store_reminder") or {}
        if state.get("last_compaction_id") == compaction_id:
            return
        get_messages = getattr(context, "get_messages", None)
        if not callable(get_messages):
            return
        messages = get_messages(with_history=True)
        if any(
            isinstance(getattr(message, "metadata", None), dict)
            and message.metadata.get("ptc_store_compaction_reminder") is True
            and message.metadata.get("summary_compaction_id") == compaction_id
            for message in messages
        ):
            update_state({"ptc_store_reminder": {"last_compaction_id": compaction_id}})
            return

        cfg = self._config or load_ptc_config()
        store = get_ptc_store_manager().get_session_store(
            self._active_session_id,
            max_key_length=cfg.store_max_key_length,
        )
        await store.prepare()
        entries = sorted(store.index(), key=lambda entry: (-entry.seq, entry.key))
        if not entries:
            return
        entries = entries[: cfg.store_reminder_max_entries]
        lines = []
        for entry in entries:
            desc = entry.desc[: cfg.store_reminder_desc_chars]
            suffix = f", {desc}" if desc else ""
            lines.append(f"- {entry.key}: {entry.value_type}, {entry.value_bytes} bytes{suffix}")
        if self._language == "en":
            body = (
                "PTC stored values (available via `await load(key)` in `run_code`; "
                "re-read files after edits instead of relying on stale stored copies):\n"
                + "\n".join(lines)
            )
        else:
            body = (
                "当前会话已有 PTC 持久化数据（可在 `run_code` 中通过 `await load(key)` 按需读取；"
                "文件被修改后请重读文件，勿依赖旧副本）：\n"
                + "\n".join(lines)
            )
        await context.add_messages(
            UserMessage(
                content=f"<system-reminder>\n{body}\n</system-reminder>",
                metadata={
                    "ptc_store_compaction_reminder": True,
                    "summary_compaction_id": compaction_id,
                },
            )
        )
        update_state({"ptc_store_reminder": {"last_compaction_id": compaction_id}})

    async def after_invoke(self, ctx: AgentCallbackContext) -> None:
        """Always terminate and reclaim any active Script Run / Isolate at turn end (INV-02/06)."""
        sid = _session_id_from_ctx(ctx) or self._active_session_id
        if sid:
            await self._run_manager.cleanup_session(sid, reason="turn_ended")


def _card_to_outer_tool_item(card: Any, existing_tools: list[Any]) -> Any:
    """Convert a ToolCard to the ToolInfo/dict shape expected in ``inputs.tools``."""
    if isinstance(card, (dict, ToolInfo)):
        return card
    if existing_tools and all(
        isinstance(item, dict) and "function" in item for item in existing_tools
    ):
        return {
            "type": "function",
            "function": {
                "name": str(getattr(card, "name", "") or ""),
                "description": str(getattr(card, "description", "") or ""),
                "parameters": getattr(card, "input_params", None) or {},
            },
        }
    to_info = getattr(card, "tool_info", None)
    if callable(to_info):
        return to_info()
    return ToolInfo(
        name=str(getattr(card, "name", "") or ""),
        description=str(getattr(card, "description", "") or ""),
        parameters=getattr(card, "input_params", None) or {},
    )


def _apply_tool_description(tool_item: Any, description: str) -> None:
    if isinstance(tool_item, dict):
        if "function" in tool_item and isinstance(tool_item["function"], dict):
            tool_item["function"]["description"] = description
        else:
            tool_item["description"] = description
        return
    card = getattr(tool_item, "card", None)
    if card is not None and hasattr(card, "description"):
        card.description = description
    elif hasattr(tool_item, "description"):
        tool_item.description = description


__all__ = [
    "PTC_PROMPT_SECTION_NAME",
    "PTCRail",
]
