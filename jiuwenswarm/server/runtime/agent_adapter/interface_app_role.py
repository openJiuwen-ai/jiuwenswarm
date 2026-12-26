# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Application conversations using product model and history services.

No DeepAgent is assembled here: project instructions, extensions,
and memory rails cannot contribute to the final model input. Lead sessions expose one
``ask_<member>`` tool per roster member that routes the question into the
member's own app_role session (see ``AppRoleMemberExecutor``).
"""

from __future__ import annotations

import asyncio
import json
import re
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import aclosing
from dataclasses import dataclass
from functools import partial
from types import SimpleNamespace
from typing import Any

from openjiuwen.core.foundation.llm.schema.message import (
    AssistantMessage,
    SystemMessage,
    ToolMessage,
    UserMessage,
)
from openjiuwen.core.foundation.llm.schema.message_chunk import AssistantMessageChunk
from openjiuwen.core.foundation.tool import McpServerConfig

from jiuwenswarm.common.config import get_config
from jiuwenswarm.common.schema.agent import AgentRequest, AgentResponse, AgentResponseChunk
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.runtime.app_role import (
    ROLE_FETCH_TOOLS,
    ROLE_FILE_TOOLS,
    ROLE_SEARCH_TOOLS,
    app_role_instructions,
    app_role_npc_team,
    app_role_system_prompt,
    normalize_role_selection,
    validate_app_role_member,
    validate_app_role_request,
)
from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter
from jiuwenswarm.server.runtime.session.session_history import (
    append_history_record,
    flush_history_writes,
    load_history_records,
)
from jiuwenswarm.server.runtime.session.session_metadata import get_session_metadata

MAX_CONTEXT_CHARS = 48_000
MAX_LEADER_TOOL_ROUNDS = 5
MAX_MEMBER_QUESTION_CHARS = 8_000


def build_role_messages(
    system: str, records: list[dict[str, Any]], query: str, request_id: str,
) -> list[Any]:
    """Keep recent completed dialogue pairs, never host events or other roles."""
    remaining = MAX_CONTEXT_CHARS - len(system) - len(query)
    if remaining < 0:
        raise ValueError("app_role input exceeds the conversation size limit")
    pairs = []
    pending = None
    failed_requests = {r.get("request_id") for r in records if r.get("feedback_only") and r.get("status") != "success"}
    for record in records:
        if record.get("request_id") == request_id:
            break
        content = record.get("content")
        if not isinstance(content, str) or not content:
            continue
        if record.get("request_id") in failed_requests:
            continue
        if record.get("role") == "user" and not record.get("event_type"):
            pending = record
        elif _completes_pending_pair(record, pending):
            pairs.append((pending["content"], content))
            pending = None
    recent = []
    for user, assistant in reversed(pairs):
        size = len(user) + len(assistant)
        if size > remaining:
            break
        remaining -= size
        recent.append((UserMessage(content=user), AssistantMessage(content=assistant)))
    return [SystemMessage(content=system), *[m for pair in reversed(recent) for m in pair], UserMessage(content=query)]


def _completes_pending_pair(record: dict[str, Any], pending: dict[str, Any] | None) -> bool:
    """Return True when ``record`` is the completed final answer of ``pending``."""
    if pending is None or record.get("role") != "assistant":
        return False
    if record.get("event_type") != "chat.final":
        return False
    if record.get("request_id") != pending.get("request_id"):
        return False
    return record.get("completion_state", "completed") == "completed"


RoleInvoker = Callable[[dict[str, Any]], Awaitable[Any]]


class RoleToolError(ValueError):
    """Keep connector diagnostics out of user-facing responses."""

    detail_key = "appMarket.roleToolFailed"


class RolePermissionError(RoleToolError):
    detail_key = "appMarket.roleToolPermission"


@dataclass(frozen=True)
class RoleTool:
    policy_name: str
    invoke: RoleInvoker
    server: McpServerConfig | None = None
    inherited: tuple[list[str], str] | None = None


async def _check_role_permission(
    name: str, arguments: dict[str, Any], config: dict[str, Any], session_id: str,
) -> None:
    """Use the host policy layers. A lightweight role cannot resume an approval interrupt."""
    from agent_shield.tool_permission import PermissionLevel, get_permission_manager

    from jiuwenswarm.agents.harness.common.rails.permissions.permission_compose import (
        compose_host_effective_permissions,
    )
    from jiuwenswarm.agents.harness.common.rails.permissions.permissions_layers import (
        load_session_permissions,
        load_user_permissions,
    )
    from jiuwenswarm.common.permission_mode import is_auto_permission_enabled
    from jiuwenswarm.enterprise.edition import is_enterprise

    policy = config.get("permissions")
    if not isinstance(policy, dict):
        raise RolePermissionError("Tool permissions unavailable")
    session = load_session_permissions(session_id)
    if not is_enterprise():
        # A selected capability grants this call only. Host denies and argument guards still apply.
        session = {**session, "allow_tools": [name]}
    effective = compose_host_effective_permissions(
        global_permissions=policy,
        user_permissions=load_user_permissions(),
        session_permissions=session,
        session_id=session_id,
        auto_mode=is_auto_permission_enabled(policy),
    )
    decision = await get_permission_manager().check_permission(name, arguments, config=effective)
    if (
        decision.permission != PermissionLevel.ALLOW
        or decision.manual_approval_required
        or decision.undetermined
    ):
        raise RolePermissionError("Tool execution requires permission")


def _role_server_config(server: str, config: dict[str, Any], *, inherited: bool = False) -> McpServerConfig:
    from jiuwenswarm.common.edition import is_enterprise
    from jiuwenswarm.common.mcp_config import (
        build_mcp_credential_resolver,
        build_mcp_server_config,
        extract_enabled_mcp_server_entries,
    )

    if inherited and not is_enterprise():
        from jiuwenswarm.common.config import get_mcp_servers

        # Like explicit Web equipment, the TUI default flag does not govern this choice.
        entries = get_mcp_servers()
    else:
        entries = extract_enabled_mcp_server_entries(config, use_config_snapshot=is_enterprise())
    matches = [entry for entry in entries if entry.get("name") == server]
    if len(matches) != 1:
        raise RoleToolError("selected MCP service is unavailable or ambiguous")
    resolved = build_mcp_server_config(
        matches[0], server_id_scope="jiuwenswarm", credential_resolver=build_mcp_credential_resolver(server),
        resolve_node_launcher=True,
    )
    if resolved is None:
        raise RoleToolError("invalid MCP server configuration")
    return resolved


async def _invoke_role_mcp(
    selected: McpServerConfig, name: str, arguments: dict[str, Any],
) -> Any:
    from jiuwenswarm.server.runtime.mcp.apps import call_role_tool, role_client

    return await call_role_tool(await role_client(selected), name, arguments)


async def _fetch_role_page(arguments: dict[str, Any]) -> str:
    """Use the host public HTTPS policy for the initial URL and redirects."""
    from jiuwenswarm.agents.harness.common.rails.permissions.tool_permission_context import (
        PUBLIC_HTTPS_FETCH_CONTEXT_ATTR,
    )
    from jiuwenswarm.agents.harness.common.tools.web_fetch_tools import mcp_fetch_webpage

    context = SimpleNamespace()
    setattr(context, PUBLIC_HTTPS_FETCH_CONTEXT_ATTR, True)
    return await mcp_fetch_webpage.invoke(
        {"url": arguments["url"], "max_chars": 12000, "timeout_seconds": 30},
        _tool_callback_context=context,
    )


async def _selected_tools(
    metadata: dict[str, Any], config: dict[str, Any],
) -> tuple[list[dict[str, Any]], dict[str, RoleTool]]:
    """Build the model declarations and dispatch table together for this turn."""
    selected = metadata.get("role_selection")
    if not selected or metadata.get("npc_member"):
        return [], {}
    selection = normalize_role_selection(selected.get("tools"), selected.get("mcp"))
    definitions = []
    invokers = {}
    if selection.get("tools"):
        from jiuwenswarm.common.i18n import resolved_runtime_language

        language = resolved_runtime_language()
        names = set(selection["tools"])
        file_names = names & ROLE_FILE_TOOLS
        files = {}
        if file_names:
            from .app_role_files import role_file_tools

            files = role_file_tools(file_names, language)
        searches = {}
        if names & ROLE_SEARCH_TOOLS:
            from jiuwenswarm.agents.harness.common.tools.mcp_toolkits import get_mcp_tools

            searches = {tool.card.name: tool for tool in get_mcp_tools()}
        for name in selection["tools"]:
            if name in ROLE_FETCH_TOOLS:
                description = {
                    "cn": "按已知的公开 HTTPS 网址读取网页正文，最多 12000 字符。不能按关键词搜索。",
                    "en": "Read up to 12000 characters from a known public HTTPS URL. No keyword search.",
                }[language]
                parameters = {
                    "type": "object", "properties": {"url": {"type": "string"}}, "required": ["url"],
                    "additionalProperties": False,
                }
                invokers[name] = RoleTool("mcp_fetch_webpage", _fetch_role_page)
            elif name in files:
                description, parameters, invoke_file = files[name]
                invokers[name] = RoleTool(name, invoke_file)
            else:
                tool = searches.get("mcp_free_search" if name == "web_search" else name)
                if tool is None:
                    if files or names & ROLE_FETCH_TOOLS:
                        continue
                    raise RoleToolError("selected search tool is unavailable")
                description = {
                    "cn": "使用已配置的搜索服务查询网页，返回来源链接和摘要。",
                    "en": "Search the web using the configured service and return links and snippets.",
                }[language]
                parameters = tool.card.input_params
                invokers[name] = RoleTool(tool.card.name, tool.invoke)
            definitions.append({"type": "function", "function": {
                "name": name, "description": description, "parameters": parameters,
            }})
    if selection.get("mcp"):
        from openjiuwen.core.foundation.tool.mcp.base import mcp_model_tool_name
        from jiuwenswarm.server.runtime.mcp.apps import list_role_tools, role_client

        inherited = bool(selected.get("inherited_mcp"))
        binding = selected.get("app_instance", [])
        if inherited:
            from jiuwenswarm.extensions.app_market.app_mcp import allowed_defaults

            allowed = await asyncio.to_thread(allowed_defaults, binding)
        for index, server in enumerate(selection["mcp"]):
            if inherited and server not in allowed:
                continue
            try:
                if binding and server.startswith("app:"):
                    from jiuwenswarm.extensions.app_market.app_mcp import role_service

                    selected_server = None
                    invoke = partial(role_service, binding, server)
                    specs = (await invoke())["tools"]
                else:
                    selected_server = _role_server_config(server, config, inherited=inherited)
                    invoke = partial(_invoke_role_mcp, selected_server)
                    specs = await list_role_tools(await role_client(selected_server))
                if not specs:
                    raise RoleToolError("selected MCP service has no available tools")
            except Exception:
                # An offline optional default must not disable the role's other tools.
                if inherited:
                    continue
                raise
            for number, spec in enumerate(specs):
                original = spec["name"]
                alias = f"mcp_{index}_{number}_" + re.sub(r"[^a-zA-Z0-9_-]", "_", original)
                alias = alias[:64]
                definitions.append({"type": "function", "function": {
                    "name": alias, "description": f"{server} / {original} {spec.get('description') or ''}",
                    "parameters": spec["inputSchema"],
                }})
                invokers[alias] = RoleTool(
                    mcp_model_tool_name(server, original),
                    partial(invoke, original),
                    server=selected_server,
                    inherited=(binding, server) if inherited else None,
                )
    return definitions, invokers


async def invoke_role_tool(
    name: str, tool: RoleTool, arguments: dict[str, Any], config: dict[str, Any], session_id: str,
) -> Any:
    """Apply the same dispatch-time checks for standalone and native Team roles."""
    try:
        if name == "extract_archive":
            from .app_role_files import extraction_arguments

            arguments = extraction_arguments(arguments)
        await _check_role_permission(tool.policy_name, arguments, config, session_id)
        if tool.inherited:
            from jiuwenswarm.extensions.app_market.app_mcp import allowed_defaults

            binding, service = tool.inherited
            if service not in await asyncio.to_thread(allowed_defaults, binding):
                raise RolePermissionError("MCP selection changed")
        if tool.server is not None:
            current = _role_server_config(
                tool.server.server_name, config, inherited=bool(tool.inherited),
            )
            if current != tool.server:
                raise RoleToolError("MCP selection changed")
        return await tool.invoke(arguments)
    except RolePermissionError:
        raise
    except Exception as exc:
        raise RoleToolError("Selected tool call failed") from exc


def _member_tool_definition(name: str, desc: str) -> dict[str, Any]:
    function = {
        "name": f"ask_{name}",
        "description": f"Consult the supporting character '{name}'. {desc}"[:1024],
        "parameters": {
            "type": "object",
            "properties": {
                "question": {
                    "type": "string",
                    "description": "A self-contained question for this character.",
                }
            },
            "required": ["question"],
        },
    }
    return {"type": "function", "function": function}


class AppRoleMemberExecutor:
    """Run one consultation against a member's own app_role session.

    The member processes the question through the standard app_role path
    (its own rebuilt history and no host tools) and the exchange
    is persisted into the member session's history with the same record shape
    as an external chat, so the session page shows every consultation.
    """

    def __init__(self, facade: JiuWenSwarmDeepAdapter, leader_session_id: str) -> None:
        self._facade = facade
        self._leader_session_id = leader_session_id

    async def ask(
        self, member_session_id: str, name: str, question: str, channel_id: str,
    ) -> tuple[str, dict[str, Any] | None]:
        """Return ``(answer, usage)``; raises when the member cannot answer."""
        question = str(question or "").strip()[:MAX_MEMBER_QUESTION_CHARS]
        if not question:
            raise ValueError("empty consultation question")
        member_metadata = await asyncio.to_thread(
            get_session_metadata, member_session_id, cache_bust=True, enable_writeback=False,
        )
        binding = {"leader_session_id": self._leader_session_id, "name": name}
        validate_app_role_member(member_metadata, binding)
        adapter = await self._facade.get_or_create_member_session_adapter(
            member_session_id, binding,
        )
        member_request_id = str(uuid.uuid4())
        request = AgentRequest(
            request_id=member_request_id,
            channel_id=channel_id,
            session_id=member_session_id,
            req_method=ReqMethod.CHAT_SEND,
            params={"query": question, "mode": member_metadata.get("mode") or "agent"},
            is_stream=True,
            timestamp=time.time(),
        )
        inputs = {
            "conversation_id": member_session_id,
            "query": question,
            "enable_memory": False,
            "supports_user_interaction": False,
        }
        await asyncio.to_thread(
            append_history_record,
            session_id=member_session_id,
            request_id=member_request_id,
            channel_id=channel_id,
            role="user",
            content=question,
            timestamp=time.time(),
            mode=member_metadata.get("mode"),
        )
        answer = ""
        usage: dict[str, Any] | None = None
        async with aclosing(adapter.process_message_stream_impl(request, inputs)) as stream:
            async for chunk in stream:
                payload = chunk.payload or {}
                if payload.get("event_type") == "chat.final":
                    answer = str(payload.get("content") or "")
                elif payload.get("event_type") == "chat.usage_summary":
                    usage = payload.get("usage") if isinstance(payload.get("usage"), dict) else None
        if not answer:
            raise ValueError(f"member '{name}' returned an empty answer")
        await asyncio.to_thread(
            append_history_record,
            session_id=member_session_id,
            request_id=member_request_id,
            channel_id=channel_id,
            role="assistant",
            event_type="chat.final",
            content=answer,
            timestamp=time.time(),
            extra={"completion_state": "completed", "npc_member_reply": True},
            mode=member_metadata.get("mode"),
        )
        return answer, usage


class AppRoleAdapter(JiuWenSwarmDeepAdapter):
    """Reuse product model selection and lifecycle without general-agent prompts."""

    def __init__(self) -> None:
        super().__init__()
        self._member_executor: AppRoleMemberExecutor | None = None

    def bind_member_executor(self, executor: AppRoleMemberExecutor | None) -> None:
        """Attach the facade-owned executor used by ask_<member> tool calls."""
        self._member_executor = executor

    def adopt_model_selection_access(self, can_access: Callable | None) -> None:
        """Inherit the channel facade's model-selection access checker."""
        self._model_selection_can_access = can_access

    async def create_instance(
        self, config: dict[str, Any] | None = None, *, mode: str = "agent",
        sub_mode: str | None = None, agent_definition: dict[str, Any] | None = None,
    ) -> None:
        self._session_instance_config = dict(config or {})
        self._instance_overrides = dict(config or {})
        self._session_instance_mode = mode
        self._session_instance_sub_mode = sub_mode
        self._config_base_cache = get_config()
        self._channel_id = str((config or {}).get("channel_id") or "web")
        self._role_lock = asyncio.Lock()
        self._role_task: asyncio.Task | None = None
        self._role_context_usage: dict[str, Any] = {}

    async def reload_agent_config(
        self, config_base: dict[str, Any] | None = None, env_overrides: dict[str, Any] | None = None,
        target_session_id: str | None = None, reload_scopes: set[str] | None = None,
    ) -> None:
        # A reload may update model configuration, never assemble ordinary rails.
        self._config_base_cache = get_config() if config_base is None else config_base

    def _role_tool_definitions(self, metadata: dict[str, Any]) -> list[dict[str, Any]]:
        """Expose only consultation tools for the fixed member roster."""
        definitions: list[dict[str, Any]] = []
        is_member = bool(metadata.get("npc_member"))
        if not is_member:
            bindings = metadata.get("npc_member_sessions")
            npc_team = app_role_npc_team(metadata)
            if npc_team is not None and isinstance(bindings, dict):
                for member in npc_team["members"]:
                    sid = str(bindings.get(member["name"]) or "")
                    if sid and self._member_executor is not None:
                        definitions.append(_member_tool_definition(member["name"], member["desc"]))
        return definitions

    async def _execute_role_tool_call(
        self,
        call: Any,
        metadata: dict[str, Any],
        request: AgentRequest,
        invokers: dict[str, RoleTool],
    ) -> tuple[ToolMessage, list[dict[str, Any]]]:
        """Dispatch one tool call; return its reply message and UI events.

        Events are plain payloads (``npc.member`` phases) that the caller
        yields as chunks; the tool reply itself stays in-memory for the model
        round and is never forwarded to clients.
        """
        name = str(getattr(call, "name", "") or "")
        call_id = str(getattr(call, "id", "") or "")
        try:
            arguments = json.loads(str(getattr(call, "arguments", "") or "{}"))
        except ValueError as exc:
            raise ValueError(f"invalid tool arguments for {name}: {exc}") from exc
        if not isinstance(arguments, dict):
            raise RoleToolError("tool arguments must be an object")
        if name in invokers:
            result = await invoke_role_tool(
                name, invokers[name], arguments, self._config_base_cache, request.session_id,
            )
            content = result if isinstance(result, str) else json.dumps(result, ensure_ascii=False)
            return ToolMessage(tool_call_id=call_id, content=content), []
        if name.startswith("ask_"):
            if self._member_executor is None:
                raise ValueError(f"app_role does not support tool: {name}")
            bindings = metadata.get("npc_member_sessions")
            member_name = name[len("ask_"):]
            member_sid = (
                str(bindings.get(member_name) or "")
                if isinstance(bindings, dict) else ""
            )
            if not member_sid:
                raise ValueError(f"member '{member_name}' is not available")
            question = str(arguments.get("question") or "")
            events: list[dict[str, Any]] = [
                {
                    "event_type": "npc.member",
                    "member": member_name,
                    "member_session_id": member_sid,
                    "phase": "started",
                }
            ]
            try:
                answer, usage = await self._member_executor.ask(
                    member_sid, member_name, question, request.channel_id or "web",
                )
            except Exception as exc:
                events.append(
                    {
                        "event_type": "npc.member",
                        "member": member_name,
                        "member_session_id": member_sid,
                        "phase": "finished",
                        "error": str(exc),
                    }
                )
                return (
                    ToolMessage(
                        tool_call_id=call_id,
                        content=f"Member '{member_name}' could not answer: {exc}",
                    ),
                    events,
                )
            events.append(
                {
                    "event_type": "npc.member",
                    "member": member_name,
                    "member_session_id": member_sid,
                    "phase": "finished",
                    "usage": usage or {},
                    "summary": answer[:500],
                }
            )
            return ToolMessage(tool_call_id=call_id, content=answer), events
        raise ValueError(f"app_role does not support tool: {name}")

    async def process_message_stream_impl(
        self, request: AgentRequest, inputs: dict[str, Any],
    ) -> AsyncIterator[AgentResponseChunk]:
        async with self._role_lock:
            sid = request.session_id
            self._role_task = asyncio.current_task()
            self._mark_session_active(sid)
            try:
                metadata = await asyncio.to_thread(get_session_metadata, sid, cache_bust=True, enable_writeback=False)
                validate_app_role_request(metadata, request.params or {})
                instructions = app_role_instructions(metadata)
                if instructions is None:
                    raise ValueError("app_role execution configuration is missing")
                query = inputs.get("query")
                if not isinstance(query, str) or not query.strip():
                    raise ValueError("app_role requires a non-empty text message")
                system = app_role_system_prompt(metadata) + "\nApplication character instructions:\n" + instructions
                try:
                    tool_definitions, invokers = await _selected_tools(metadata, self._config_base_cache)
                except Exception as exc:
                    raise RoleToolError("Selected tools are unavailable") from exc
                tool_definitions.extend(self._role_tool_definitions(metadata))
                max_tool_rounds = MAX_LEADER_TOOL_ROUNDS if tool_definitions else 0
                config = get_config()
                self._create_model(config)
                model = self._resolve_model_for_request(request)
                await asyncio.to_thread(flush_history_writes)
                records = await asyncio.to_thread(load_history_records, sid)
                messages: list[Any] = build_role_messages(system, records, query, request.request_id)
                usage = None
                for _tool_round in range(max_tool_rounds + 1):
                    stream = model.stream(
                        messages=messages,
                        tools=tool_definitions or None,
                    )
                    accumulated: AssistantMessageChunk | None = None
                    round_content: list[str] = []
                    async with aclosing(stream):
                        async for chunk in stream:
                            if chunk.tool_calls:
                                accumulated = (
                                    chunk if accumulated is None else accumulated + chunk
                                )
                                continue
                            if chunk.usage_metadata is not None:
                                usage = chunk.usage_metadata
                            if chunk.content:
                                if not isinstance(chunk.content, str):
                                    raise ValueError("app_role only supports text responses")
                                round_content.append(chunk.content)
                                if tool_definitions:
                                    continue
                                yield AgentResponseChunk(
                                    request_id=request.request_id, channel_id=request.channel_id,
                                    payload={"event_type": "chat.delta", "content": chunk.content},
                                )
                    tool_calls = accumulated.tool_calls if accumulated is not None else None
                    if not tool_calls:
                        if tool_definitions:
                            for text in round_content:
                                yield AgentResponseChunk(
                                    request_id=request.request_id, channel_id=request.channel_id,
                                    payload={"event_type": "chat.delta", "content": text},
                                )
                        break
                    if not tool_definitions:
                        # No tools were offered this session: an unexpected tool
                        # call stays an explicit error, never an execution path.
                        raise ValueError("app_role does not execute tool calls")
                    if _tool_round >= max_tool_rounds:
                        raise ValueError("app_role exceeded its tool call budget")
                    # One assistant message carries the round's streamed text
                    # (if any) together with its tool calls, matching the wire
                    # protocol shape providers expect for tool rounds.
                    messages.append(
                        AssistantMessage(
                            content="".join(round_content),
                            tool_calls=tool_calls,
                        )
                    )
                    for call in tool_calls:
                        tool_message, events = await self._execute_role_tool_call(
                            call, metadata, request, invokers,
                        )
                        for event in events:
                            yield AgentResponseChunk(
                                request_id=request.request_id,
                                channel_id=request.channel_id,
                                payload=event,
                            )
                        messages.append(tool_message)
                if not round_content:
                    raise ValueError("app_role model returned an empty response")
                if usage is not None:
                    summary: dict[str, Any] = {}
                    for key in ("input_tokens", "output_tokens", "total_tokens", "cache_tokens"):
                        summary[key] = getattr(usage, key, 0)
                    self._role_context_usage = summary
                    payload: dict[str, Any] = {
                        "event_type": "chat.usage_summary",
                        "session_id": sid,
                        "usage": summary,
                    }
                    if request.request_id:
                        payload["request_id"] = request.request_id
                    yield AgentResponseChunk(
                        request_id=request.request_id, channel_id=request.channel_id,
                        payload=payload,
                    )
                yield AgentResponseChunk(
                    request_id=request.request_id, channel_id=request.channel_id,
                    payload={"event_type": "chat.final", "content": "".join(round_content),
                             "completion_state": "completed"},
                    is_complete=True,
                )
            except Exception as exc:
                error = {"event_type": "chat.error", "error": str(exc)}
                if isinstance(exc, RoleToolError):
                    error["detail_key"] = exc.detail_key
                yield AgentResponseChunk(
                    request_id=request.request_id, channel_id=request.channel_id,
                    payload=error, is_complete=True,
                )
            finally:
                self._role_task = None
                self._unmark_session_active(sid)

    async def process_message_impl(self, request: AgentRequest, inputs: dict[str, Any]) -> AgentResponse:
        payload = {}
        async for chunk in self.process_message_stream_impl(request, inputs):
            payload = chunk.payload
        return AgentResponse(
            request_id=request.request_id, channel_id=request.channel_id,
            ok=payload.get("event_type") != "chat.error", payload=payload,
        )

    async def process_interrupt(self, request: AgentRequest) -> AgentResponse:
        intent = (request.params or {}).get("intent", "cancel")
        if intent != "cancel":
            return AgentResponse(
                request_id=request.request_id, channel_id=request.channel_id, ok=False,
                payload={"error": "app_role only supports cancel", "code": "BAD_REQUEST"},
            )
        task = self._role_task
        if task is not None and task is not asyncio.current_task():
            task.cancel()
            if (request.params or {}).get("wait_for_stop"):
                await asyncio.gather(task, return_exceptions=True)
        return AgentResponse(
            request_id=request.request_id, channel_id=request.channel_id, ok=True,
            payload={"event_type": "interrupt_result", "intent": intent, "success": True},
        )

    async def get_context_usage(self, session_id: str) -> dict[str, Any]:
        return dict(self._role_context_usage)
