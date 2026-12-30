# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Memory's V2 event handlers and trusted Work/Code/Team request binding."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
import weakref
from collections.abc import Mapping
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from functools import partial
from types import SimpleNamespace
from typing import Any

from .channel_access import _callback_access, memory_access_allowed, memory_access_scope

logger = logging.getLogger(__name__)
PACKAGE_ID = "agent-memory"
_REQUEST: ContextVar[Any] = ContextVar("system_memory_request", default=None)
_EXTENSIONS: dict[tuple[str, int], Any] = {}
_INVOCATIONS: dict[int, Any] = {}
_TEAM_CONTEXTS: weakref.WeakKeyDictionary[Any, Any] = weakref.WeakKeyDictionary()
_TEAM_TURN: ContextVar[TeamMemoryInvocation | None] = ContextVar("system_team_memory_turn", default=None)
_TEAM_TURN_BINDING = "system_team_memory_turn_binding"
_TEAM_ITERATION_BINDING = "system_team_memory_iteration_binding"
_NATIVE_TEAM_TURNS: weakref.WeakKeyDictionary[Any, TeamMemoryInvocation] = weakref.WeakKeyDictionary()


@dataclass
class TeamMemoryInvocation:
    agent: Any
    access: tuple[bool, bool]
    human_text: str
    human_token: str
    active: bool = True
    native_round: Any = None
    turn_id: str = ""


def _team_user_input(ctx) -> tuple[str, str]:
    from jiuwenswarm.common.team_memory_binding import TEAM_MEMORY_TURN_ID

    run = getattr(ctx.inputs, "run_context", None) or ctx.extra.get("run_context")
    extra = run.get("extra") if isinstance(run, Mapping) else getattr(run, "extra", None)
    if not isinstance(extra, Mapping) or extra.get("raw_query_origin") != "human":
        return "", ""
    text = extra.get("raw_query")
    if not isinstance(text, str):
        return "", ""
    token = extra.get(TEAM_MEMORY_TURN_ID)
    return text.strip(), token if isinstance(token, str) else ""


def _team_access(ctx) -> tuple[bool, bool]:
    from openjiuwen.core.single_agent.rail.base import RunKind

    kind = getattr(ctx.inputs, "run_kind", None)
    if ctx.extra.get("background_system_turn") or kind in (RunKind.HEARTBEAT, RunKind.CRON):
        return False, False
    return _callback_access(ctx) or (memory_access_allowed(), memory_access_allowed(write=True))


def begin_team_memory_turn(ctx, *, native_round=None) -> None:
    """Carry member invocation facts across Core events and tool tasks."""
    human, token = _team_user_input(ctx)
    turn = TeamMemoryInvocation(ctx.agent, _team_access(ctx), human, token, native_round=native_round)
    ctx.extra[_TEAM_TURN_BINDING] = turn, _TEAM_TURN.set(turn)
    if native_round is not None:
        turn.turn_id = native_round.turn.turn_id
        _NATIVE_TEAM_TURNS[ctx.agent] = turn


def end_team_memory_turn(ctx) -> None:
    binding = ctx.extra.pop(_TEAM_TURN_BINDING, None)
    if binding is not None:
        turn, token = binding
        turn.active = False
        turn.human_text = ""
        if turn.native_round is not None and _NATIVE_TEAM_TURNS.get(ctx.agent) is turn:
            _NATIVE_TEAM_TURNS.pop(ctx.agent, None)
        _TEAM_TURN.reset(token)


def _team_turn(agent) -> TeamMemoryInvocation | None:
    turn = _TEAM_TURN.get()
    if turn is not None and turn.active and turn.agent is agent:
        return turn
    # NativeHarness runs the model and tools in its scheduler's task.
    turn = _NATIVE_TEAM_TURNS.get(agent)
    if turn is not None and turn.active and agent.active_round is turn.native_round:
        return turn
    return None


def begin_team_memory_iteration(ctx) -> None:
    """Bind the scheduler to the same host input even if orchestration copied the context."""
    turn = _team_turn(ctx.agent)
    if turn is None or not turn.human_token:
        return
    if not _team_access(ctx)[1] or _team_user_input(ctx) != (turn.human_text, turn.human_token):
        turn = None
    ctx.extra[_TEAM_ITERATION_BINDING] = _TEAM_TURN.set(turn)


def end_team_memory_iteration(ctx) -> None:
    token = ctx.extra.pop(_TEAM_ITERATION_BINDING, None)
    if token is not None:
        _TEAM_TURN.reset(token)


def bind_team_memory_agent(agent, context) -> None:
    """Bind trusted Team coordinates to a native member runtime."""
    _TEAM_CONTEXTS[agent] = context


def unbind_team_memory_agent(agent) -> None:
    """Drop trusted Team coordinates when a member runtime is unloaded."""
    _TEAM_CONTEXTS.pop(agent, None)
    turn = _NATIVE_TEAM_TURNS.pop(agent, None)
    if turn is not None:
        turn.active = False
        turn.human_text = ""


def _team_context(agent):
    try:
        return _TEAM_CONTEXTS.get(agent)
    except TypeError:
        return None


def _agent_matches_request(binding, agent) -> bool:
    if binding is None or not binding.active:
        return False
    return binding.adapter.get_plugin_runtime_host().instance is agent


@dataclass
class MemoryInvocation:
    request: Any
    adapter: Any
    active: bool = True
    access: tuple[bool, bool] = (True, True)


@asynccontextmanager
async def bind_memory_request(request, adapter):
    """Keep untrusted request fields separate from the host-bound Agent instance."""
    invocation = MemoryInvocation(request, adapter)
    invocation.access = (memory_access_allowed(), memory_access_allowed(write=True))
    _INVOCATIONS[id(invocation)] = invocation
    token = _REQUEST.set(invocation)
    try:
        yield
    finally:
        invocation.active = False
        _INVOCATIONS.pop(id(invocation), None)
        _REQUEST.reset(token)


def _request_binding(session_id, agent):
    """Find a live host invocation even when Core resumes an older execution task."""
    if agent is None:
        return None

    def matches(binding):
        return (
            binding is not None and binding.active
            and (binding.request.session_id or "default") == session_id
            and _agent_matches_request(binding, agent)
        )

    current = _REQUEST.get()
    if matches(current):
        return current
    candidates = [binding for binding in _INVOCATIONS.values() if matches(binding)]
    return candidates[0] if len(candidates) == 1 else None


@dataclass
class MemoryTurn:
    started: float
    prompt: str | None
    prompt_role: str
    context: str = ""


@dataclass
class MemorySession:
    agent: Any
    provider: Any
    identity: dict
    project: str
    scene: str = "agent"
    tools: dict = field(default_factory=dict)
    resources: dict = field(default_factory=dict)
    turns: dict[str, MemoryTurn] = field(default_factory=dict)
    tasks: set = field(default_factory=set)
    current_turn: str = ""
    project_locked: bool = False
    session_end_extract: bool = False
    has_capture: bool = False
    configuration: str = ""
    closing: bool = False

    def turn_id_for(self, bound: TeamMemoryInvocation | MemoryInvocation) -> str:
        # A resumed direct invocation reuses the open turn without another turn.start.
        if isinstance(bound, TeamMemoryInvocation) and bound.turn_id:
            return bound.turn_id if bound.turn_id in self.turns else ""
        return self.current_turn


class AgentMemoryExtension:
    def __init__(self) -> None:
        self._sessions: dict[tuple[str, int], MemorySession] = {}
        self._lock = asyncio.Lock()
        self._closing = False
        self._in_flight: set[asyncio.Task] = set()

    def register(self, registrar) -> None:
        for event, callback in (
            ("turn.start", self.on_start), ("prompt.compose", self.on_prompt),
            ("turn.complete", self.on_complete), ("server.end", self.on_shutdown),
            ("session.end", self.on_session_end),
        ):
            registrar.register_event_handler(event, callback, {}, "user")

    def _host(self, ops):
        if self._closing or ops.session_context is None:
            return None
        from openjiuwen.core.single_agent.agent_runtime import get_agent_runtime
        from .plugin import supported_memory_session

        session = ops.session_context
        agent = get_agent_runtime().get(session.session_id, agent_id=session.agent_id)
        team_context = _team_context(agent)
        if team_context is not None:
            from jiuwenswarm.common.team_memory_binding import uses_jiuwen_team_memory

            bound = _team_turn(agent)
            if bound is None or not bound.access[0] or team_context.session_id != session.session_id:
                return None
            config = team_context.config or {}
            if not uses_jiuwen_team_memory(config, team_context.mode):
                return None
            host = SimpleNamespace(config=config)
        else:
            bound = _request_binding(session.session_id, agent)
            if bound is None or not bound.access[0]:
                return None
            request, adapter = bound.request, bound.adapter
            params = request.params or {}
            if not supported_memory_session(params) or params.get("background"):
                return None
            if request.channel_id == "video_tool" or getattr(adapter, "_single_use_evaluation", False):
                return None
            host = adapter.get_plugin_runtime_host()
        # The EventBus has already verified this package invocation.
        from jiuwenswarm.extensions_v2.assembly import get_extension_manager

        manager = get_extension_manager()
        if manager is None or not manager.is_active_invocation(ops):
            return None
        record = next((r for r in manager.active_packages() if r.package_id == PACKAGE_ID), None)
        if record is None:
            return None
        _EXTENSIONS[(PACKAGE_ID, record.generation)] = self
        return host, (session.session_id, id(agent)), bound, team_context, agent

    async def _session(self, host, key, team_context=None, agent=None) -> MemorySession:
        from .jiuwen_rail_builder import (
            SCENE_FACTORIES, _instantiate_memory_provider, get_jiuwen_builtin_config,
            memory_connection_options, memory_provider_identity, resolve_coding_memory_project_name,
        )
        from .plugin import mutable_config, system_memory_options

        async with self._lock:
            config = mutable_config(host.config)
            settings = get_jiuwen_builtin_config(config)
            scene = "team" if team_context is not None else ("code" if host.profile == "code" else "agent")
            project = (
                team_context.memory_project
                if team_context is not None
                else resolve_coding_memory_project_name(host.project_dir)
            )
            team_subject = ""
            team_binding = {}
            if team_context is not None:
                from jiuwenswarm.agents.swarm.providers.team_memory import _team_identity

                team_subject, team_binding = _team_identity(team_context)
            configuration = hashlib.sha256(json.dumps(
                {
                    "settings": settings, "scene": scene, "project": project,
                    "team": team_binding,
                    "subject": team_subject,
                },
                sort_keys=True, default=str,
            ).encode()).hexdigest()
            if key in self._sessions:
                previous = self._sessions[key]
                if not previous.closing and previous.configuration == configuration:
                    return previous
                await self._close_state(previous)
                self._sessions.pop(key)
            options = await system_memory_options(config)
            if scene == "code" and options.get("space"):
                # Tenant Work and Team share memory across chats. Code keeps its session scope.
                options = {**options, "session_id": key[0]}
            config.setdefault("memory", {}).setdefault("builtin", {})["jiuwen"] = options
            factory_settings = options
            if team_context is not None:
                if team_context.extras.get("team.memory_members_ready") is not True:
                    from .team_memory_members import prepare_team_memory

                    if not await prepare_team_memory(team_context, active_config=config):
                        raise ValueError("Team memory membership is unavailable")
                factory_settings = {**options, "_team_binding": team_binding}
            spec = SCENE_FACTORIES[scene](factory_settings, project)
            if team_binding.get("ordinary_project"):
                spec.provider_options.update(
                    ordinary_project=team_binding["ordinary_project"],
                    personal_daily_source=partial(self._personal_daily_source, key),
                )
            connection, root = memory_connection_options(config)
            identity = memory_provider_identity(config)
            if team_context is not None:
                identity["agent_id"] = team_subject
                identity["session_id"] = ""
            provider = _instantiate_memory_provider(
                config, options=connection, markdown_root=root, scene=scene,
                provider_options=spec.provider_options, agent_id=identity["agent_id"],
            )
            try:
                await provider.initialize(**identity)
                state = MemorySession(agent or host.instance, provider, identity, project, scene)
                state.session_end_extract = scene == "agent" and options.get("session_end_extract") is True
                state.project_locked = scene in {"code", "team"}
                state.configuration = configuration
                self._sessions[key] = state
                self._register_tools(state, key)
                return state
            except BaseException:
                if key in self._sessions:
                    await self._close_state(self._sessions[key])
                    self._sessions.pop(key)
                else:
                    await provider.shutdown()
                raise

    def _personal_daily_source(self, key: tuple[str, int]) -> str:
        """Authorize only the live human input, not cached prompts or assignments."""
        from .forbidden import contains_forbidden_memory_content

        state = self._sessions.get(key)
        if state is None or state.closing:
            return ""
        # A member's active round alone cannot authorize a scheduler task.
        bound = _TEAM_TURN.get()
        if bound is None or not bound.active or bound.agent is not state.agent:
            return ""
        if not bound.access[1]:
            return ""
        if bound.native_round is not None and state.agent.active_round is not bound.native_round:
            return ""
        if not bound.human_token or not bound.human_text or contains_forbidden_memory_content(bound.human_text):
            return ""
        turn = state.turns.get(state.turn_id_for(bound))
        if turn is None:
            return ""
        # Core resumes the same turn ID after ask_user. Revoke capture for the
        # whole turn, leaving its recalled context available for later prompts.
        turn.prompt = None
        return bound.human_text

    def _register_tools(self, state, key) -> None:
        from openjiuwen.core.foundation.tool import LocalFunction, ToolCard

        for schema in state.provider.get_tool_schemas():
            name = schema["name"]
            if state.agent.ability_manager.get(name) is not None:
                continue
            card = ToolCard(
                id=f"system_memory_{id(self)}_{id(state.agent)}_{name}", name=name,
                description=schema.get("description", ""), input_params=schema.get("parameters", {}),
            )

            resource = LocalFunction(card=card, func=self._tool_handler(state, key, name))
            result = state.agent.ability_manager.add_ability(card, resource)
            if result.added:
                state.tools[name] = card
                state.resources[name] = resource

    def _tool_handler(self, state, key, name):
        async def invoke(**arguments):
            from jiuwenswarm.common.i18n import resolved_runtime_language, t

            unavailable = {"success": False, "error": t(
                "tools.memory.system_unavailable", language=resolved_runtime_language(),
            )}
            bound = _team_turn(state.agent) if state.scene == "team" else _request_binding(key[0], state.agent)
            from jiuwenswarm.common.memory_config import bundled_memory_enabled

            if bound is None or not bound.access[0]:
                return unavailable
            if not await asyncio.to_thread(bundled_memory_enabled):
                return unavailable
            if self._closing or state.closing:
                return unavailable
            turn_id = state.turn_id_for(bound)
            if not turn_id:
                return unavailable
            task = asyncio.current_task()
            self._in_flight.add(task)
            state.tasks.add(task)
            try:
                with memory_access_scope(bound.access), state.provider.bind_system_memory_turn(key[0], turn_id):
                    result = await state.provider.handle_tool_call(name, {
                        **arguments, **state.identity,
                        "project": state.project if state.project_locked else arguments.get("project") or state.project,
                    })
                try:
                    return json.loads(result)
                except (TypeError, json.JSONDecodeError):
                    return {"result": result}
            finally:
                self._in_flight.discard(task)
                state.tasks.discard(task)

        return invoke

    async def on_start(self, event, ops, next_handler):
        output = await next_handler(event)
        host = self._host(ops)
        if host is None:
            return output
        snapshot, key, bound, team_context, agent = host
        turn = event.event_input
        if team_context is not None and bound.native_round is not None:
            if turn.turn_id != bound.native_round.turn.turn_id:
                return output
        task = asyncio.current_task()
        self._in_flight.add(task)
        try:
            from .plugin import session_memory_enabled

            if not await asyncio.to_thread(session_memory_enabled, key[0], snapshot.config):
                async with self._lock:
                    previous = self._sessions.get(key)
                    if previous is not None:
                        await self._close_state(previous)
                        self._sessions.pop(key)
                return output
            state = await self._session(snapshot, key, team_context, agent)
            state.tasks.add(task)
            state.current_turn = turn.turn_id
            if team_context is not None:
                bound.turn_id = turn.turn_id
            now = time.monotonic()
            state.turns = {k: v for k, v in state.turns.items() if now - v.started < 1800}
            if turn.turn_id not in state.turns:
                human_text = bound.human_text if team_context is not None else ""
                query = human_text or turn.text
                while len(state.turns) >= 32:
                    state.turns.pop(next(iter(state.turns)))
                prompt_role = "agent" if team_context is not None and not human_text else "user"
                cached = MemoryTurn(now, query, prompt_role)
                state.turns[turn.turn_id] = cached
                with memory_access_scope(bound.access), state.provider.bind_system_memory_turn(key[0], turn.turn_id):
                    async with asyncio.timeout(6.0):
                        cached.context = await state.provider.prefetch(
                            query, **state.identity, host_session_id=key[0], event_id=turn.turn_id,
                            project=state.project,
                        )
        except Exception:
            logger.exception("System memory recall unavailable")
        finally:
            self._in_flight.discard(task)
            if "state" in locals():
                state.tasks.discard(task)
        return output

    async def on_prompt(self, event, ops, next_handler):
        output = await next_handler(event)
        host = self._host(ops)
        if host is None:
            return output
        state = self._sessions.get(host[1])
        if state is None or state.closing:
            return output
        from openjiuwen.core.events.builtins.event_types.prompt_compose import PromptSectionSpec

        cached = state.turns.get(state.turn_id_for(host[2]))
        text = "\n\n".join(filter(None, (
            state.provider.system_prompt_block(),
            f"<memory-context>\n{cached.context}\n</memory-context>" if cached and cached.context else "",
        )))
        section = PromptSectionSpec("agent_memory", text, 80, "memory", "system_message", {})
        return replace(output, sections=(*output.sections, section))

    async def on_complete(self, event, ops, next_handler):
        output = await next_handler(event)
        host = self._host(ops)
        if host is None:
            return output
        _, key, bound, team_context, _ = host
        state = self._sessions.get(key)
        if state is None or state.closing:
            return output
        turn = event.event_input
        if team_context is not None and bound.native_round is not None:
            if turn.turn_id != bound.native_round.turn.turn_id:
                return output
        cached = state.turns.pop(turn.turn_id, None)
        if state.current_turn == turn.turn_id:
            state.current_turn = ""
        if cached is None or cached.prompt is None:
            return output
        if turn.reason != "completed" or not bound.access[1]:
            return output
        from jiuwenswarm.common.memory_config import bundled_memory_enabled

        if not await asyncio.to_thread(bundled_memory_enabled):
            return output
        if self._closing or state.closing:
            return output
        if len(state.tasks) >= 16:
            logger.warning("System memory capture backlog full")
            return output
        task = asyncio.create_task(self._capture(
            state, key[0], turn.turn_id, cached.prompt, output.text, bound.access,
            prompt_role=cached.prompt_role,
        ))
        self._in_flight.add(task)
        state.tasks.add(task)

        def finished(done):
            self._in_flight.discard(done)
            state.tasks.discard(done)

        task.add_done_callback(finished)
        return output

    async def _capture(self, state, session_id, turn_id, prompt, answer, access, *, prompt_role="user") -> None:
        try:
            options = {}
            if state.scene == "team":
                options["sources"] = [
                    {"id": f"{turn_id}:{role}", "role": role, "text": text.strip()}
                    for role, text in ((prompt_role, prompt), ("assistant", answer))
                    if text.strip()
                ]
                if not options["sources"]:
                    return
                if prompt_role != "user":
                    prompt = ""
            with memory_access_scope(access), state.provider.bind_system_memory_turn(session_id, turn_id):
                result = await state.provider.sync_turn(
                    prompt, answer, **state.identity, host_session_id=session_id,
                    event_id=turn_id, project=state.project, **options,
                )
                if isinstance(result, dict) and result.get("status") in {
                    "partial", "unknown", "unconfirmed", "conflict", "rejected",
                }:
                    logger.warning("System memory capture status=%s", result["status"])
                else:
                    state.has_capture = True
        except Exception:
            logger.exception("System memory capture unavailable")

    async def _close_state(self, state, *, session_ended: bool = False) -> None:
        state.closing = True
        tasks = state.tasks - {asyncio.current_task()}
        if tasks:
            await asyncio.gather(*(asyncio.shield(task) for task in tasks), return_exceptions=True)
        for name, card in state.tools.items():
            if state.agent.ability_manager.get(name) is card:
                from openjiuwen.core.runner import Runner

                if Runner.resource_mgr.get_tool(card.id) is state.resources[name]:
                    state.agent.ability_manager.remove_ability(name)
                else:
                    state.agent.ability_manager.remove(name)
        state.tools.clear()
        state.resources.clear()
        state.turns.clear()
        # The session.end callback runs outside the original request's write permissions.
        try:
            if session_ended and state.session_end_extract and state.has_capture:
                await state.provider.on_session_end([])
        except Exception as exc:
            logger.warning("Memory session extraction failed (%s)", type(exc).__name__)
        finally:
            await state.provider.shutdown()

    async def on_session_end(self, event, ops, next_handler):
        output = await next_handler(event)
        async with self._lock:
            for key, state in list(self._sessions.items()):
                if key[0] == event.event_input.sessionId:
                    await self._close_state(state, session_ended=True)
                    self._sessions.pop(key)
        return output

    async def on_shutdown(self, event, ops, next_handler):
        try:
            await self.close()
        except Exception:
            logger.exception("System memory plugin shutdown failed")
        return await next_handler(event)

    async def drain(self) -> None:
        tasks = self._in_flight - {asyncio.current_task()}
        if tasks:
            await asyncio.gather(*(asyncio.shield(task) for task in tasks), return_exceptions=True)

    async def close(self) -> None:
        self._closing = True
        await self.release_sessions()

    async def release_sessions(self) -> None:
        """Drain writes and detach tools while retaining the package's handlers."""
        await self.drain()
        async with self._lock:
            failures = []
            for key, state in list(self._sessions.items()):
                try:
                    await self._close_state(state)
                    self._sessions.pop(key)
                except Exception as error:
                    failures.append(error)
            if failures:
                raise failures[0]


async def cleanup_memory_package(package_id: str, generation: int) -> None:
    extension = _EXTENSIONS.get((package_id, generation))
    if extension is not None:
        await extension.close()
        _EXTENSIONS.pop((package_id, generation), None)


async def drain_system_memory_writes() -> None:
    """Keep the built-in listener alive until its accepted plugin writes finish."""
    for extension in set(_EXTENSIONS.values()):
        await extension.drain()


async def release_system_memory_sessions() -> None:
    """Close all live providers before stopping the shared memory service."""
    results = await asyncio.gather(
        *(extension.release_sessions() for extension in set(_EXTENSIONS.values())),
        return_exceptions=True,
    )
    for result in results:
        if isinstance(result, BaseException):
            raise result
