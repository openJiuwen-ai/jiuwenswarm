# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Attach history replay metadata to Core writes without storing a second window."""
from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, contextmanager
from copy import deepcopy
from dataclasses import dataclass
from typing import Any
import uuid
import weakref

from openjiuwen.core.session.agent import Session as NativeSession
from openjiuwen.core.session.checkpointer.base import Checkpointer, safe_agent_id
from openjiuwen.core.session.state.base import GLOBAL_STATE_KEY

OWNER_KEY = "jiuwenswarm_context_checkpoint_owner_v1"
_by_session = weakref.WeakKeyDictionary()
_by_key = weakref.WeakValueDictionary()


def _installed_context(native: Any) -> dict[str, Any] | None:
    return native.state().get_state(copied=False)[GLOBAL_STATE_KEY].get("context")


@dataclass
class _Binding:
    key: tuple[str, str]
    token: str
    session: Any
    engine: Any
    lock: asyncio.Lock
    loop: Any
    last_revision: int | None = None
    prepared: tuple[asyncio.Task, dict[str, Any]] | None = None


def bind_context_checkpoint(context_engine: Any, session: Any) -> _Binding | None:
    """Bind one live host Session without retaining it past its owner's lifetime."""
    if not isinstance(session, NativeSession):
        return None
    previous = _by_session.get(session)
    if previous is not None and previous.engine() is context_engine:
        return previous
    agent_id = session.get_agent_id()
    if not agent_id:
        return None
    key = (str(session.get_session_id()), str(agent_id))
    active = _by_key.get(key)
    loop = asyncio.get_running_loop()
    lock = active.lock if active is not None and active.loop is loop else asyncio.Lock()
    binding = _Binding(key, uuid.uuid4().hex, weakref.ref(session), weakref.ref(context_engine), lock, loop)
    context = context_engine.get_context(session_id=key[0])
    if context is not None:
        binding.last_revision = context.message_revision()
        admitted = getattr(context, "history_recovery_covered", None)
        if admitted:
            from jiuwenswarm.server.runtime.session.context_snapshot import stage_history_inputs

            stage_history_inputs(session, admitted)
    _by_session[session] = binding
    _by_key[key] = binding
    session.update_state({OWNER_KEY: {"session_id": key[0], "agent_id": key[1], "token": binding.token}})
    return binding


def _current_binding(native: Any) -> _Binding | None:
    from jiuwenswarm.server.runtime.session.history_replay import HistoryReplayError

    agent_id = safe_agent_id(native)
    if not agent_id:
        return None
    key = (str(native.session_id()), str(agent_id))
    binding = _by_key.get(key)
    if binding is None:
        return None
    owner = native.state().get_global(OWNER_KEY)
    if not isinstance(owner, dict) or (owner.get("session_id"), owner.get("agent_id")) != key:
        return None
    if owner.get("token") != binding.token:
        raise HistoryReplayError("The context checkpoint owner changed", code="HISTORY_RESTORE_CHANGED")
    return binding


@contextmanager
def prepared_context_checkpoint(binding: _Binding | None, states: dict[str, Any]):
    """A manual commit already prepared the boundary under the same Session lock."""
    if binding is None:
        yield
        return
    # The binding lock serializes manual edits. Child tasks must neither
    # inherit this shortcut nor keep the prepared window alive after commit.
    binding.prepared = (asyncio.current_task(), states)
    try:
        yield
    finally:
        binding.prepared = None


@asynccontextmanager
async def context_checkpoint_lock(binding: _Binding | None):
    if binding is None:
        yield
    else:
        async with binding.lock:
            yield


class _CheckpointState:
    def __init__(self, state: Any):
        # Core replaces the installed window on save. Isolate mutable
        # dictionaries for the two reads during interrupt consolidation, but
        # reuse the detached message lists instead of copying the window.
        value = state.get_state(copied=False)
        contexts = value[GLOBAL_STATE_KEY].get("context")
        memo = {}
        if isinstance(contexts, dict):
            memo[id(contexts)] = {key: dict(item) for key, item in contexts.items()}
        self.value = deepcopy(value, memo)

    def dump(self) -> dict[str, Any]:
        return self.value

    def get_state(self, *, copied: bool = True, **kwargs: Any) -> dict[str, Any]:
        return deepcopy(self.value) if copied else self.value

    def get_global(self, key: Any = None) -> Any:
        value = self.value.get("global_state", {})
        return value if key is None else value.get(key)


class _CheckpointSession:
    """Freeze this commit while the original Session can continue receiving state."""

    def __init__(self, session: Any):
        self.delegate = session
        self.frozen_state = _CheckpointState(session.state())

    def __getattr__(self, name: str) -> Any:
        return getattr(self.delegate, name)

    def state(self) -> _CheckpointState:
        return self.frozen_state


class ContextCheckpointer(Checkpointer):
    """Prepare Swarm history metadata only at existing Core commit boundaries.

    Keep the native delegate visible. Session routes the entire step lifecycle
    directly to it, without invoking Swarm or reading the history file.
    """

    def __init__(self, delegate: Checkpointer):
        self.delegate = delegate

    def __getattr__(self, name: str) -> Any:
        return getattr(self.delegate, name)

    @asynccontextmanager
    async def _prepare(self, native: Any) -> AsyncIterator[_Binding | None]:
        from jiuwenswarm.server.runtime.session.context_snapshot import (
            SNAPSHOT_KEY, context_snapshot_lock, prepare_history_boundary,
        )
        from jiuwenswarm.server.runtime.session.history_replay import HistoryReplayError

        binding = _current_binding(native)
        if binding is None:
            yield None
            return
        key = binding.key
        prepared = binding.prepared
        if prepared is not None and prepared[0] is asyncio.current_task():
            # Core installs a detached copy of the state returned by save_contexts.
            if _installed_context(native) != prepared[1]:
                raise HistoryReplayError("The native context changed", code="HISTORY_RESTORE_CHANGED")
            yield binding
            return

        async with binding.lock:
            session, engine = binding.session(), binding.engine()
            if session is None or engine is None or _by_key.get(key) is not binding:
                raise HistoryReplayError("The context checkpoint owner changed", code="HISTORY_RESTORE_CHANGED")
            context = engine.get_context(session_id=key[0])
            if context is None:
                states = _installed_context(native)
                if not states and session.get_state(SNAPSHOT_KEY):
                    raise HistoryReplayError("Cannot overwrite a committed window with an empty context pool")
                yield binding
                return
            async with context_snapshot_lock(context):
                # ReAct has already installed its window. Only synchronize
                # host edits that have not passed through ContextEngine yet.
                states = _installed_context(native)
                revision = context.message_revision()
                changed = binding.last_revision is not None and revision != binding.last_revision
                installed = (states or {}).get(context.context_id())
                if installed is None or (changed and installed.get("messages") != context.get_messages()):
                    if states and len(states) > 1:
                        await engine.save_contexts(session, context_ids=[context.context_id()])
                    else:
                        await engine.save_contexts(session)
                    states = _installed_context(native)
                async with prepare_history_boundary(session, context, states):
                    if _current_binding(native) is not binding:
                        raise HistoryReplayError("The context checkpoint owner changed", code="HISTORY_RESTORE_CHANGED")
                    if _installed_context(native) is not states:
                        raise HistoryReplayError("The native context changed", code="HISTORY_RESTORE_CHANGED")
                    yield binding
                binding.last_revision = revision

    async def pre_agent_execute(self, session: Any, inputs: Any) -> Any:
        return await self.delegate.pre_agent_execute(session, inputs)

    async def post_agent_execute(self, session: Any) -> Any:
        async with self._prepare(session) as binding:
            if binding is None:
                return await self.delegate.post_agent_execute(session)
            return await self.delegate.post_agent_execute(_CheckpointSession(session))

    async def interrupt_agent_execute(self, session: Any) -> Any:
        async with self._prepare(session) as binding:
            if binding is None:
                return await self.delegate.interrupt_agent_execute(session)
            return await self.delegate.interrupt_agent_execute(_CheckpointSession(session))

    async def pre_agent_team_execute(self, session: Any, inputs: Any) -> Any:
        return await self.delegate.pre_agent_team_execute(session, inputs)

    async def post_agent_team_execute(self, session: Any) -> Any:
        return await self.delegate.post_agent_team_execute(session)

    async def pre_workflow_execute(self, session: Any, inputs: Any) -> Any:
        return await self.delegate.pre_workflow_execute(session, inputs)

    async def post_workflow_execute(self, session: Any, result: Any, exception: Any) -> Any:
        return await self.delegate.post_workflow_execute(session, result, exception)

    async def session_exists(self, session_id: str) -> bool:
        return await self.delegate.session_exists(session_id)

    async def release(self, session_id: str) -> Any:
        return await self.delegate.release(session_id)

    def graph_store(self) -> Any:
        return self.delegate.graph_store()
