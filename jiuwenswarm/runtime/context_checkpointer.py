# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Attach history replay metadata to Core writes without storing a second window."""
from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from copy import deepcopy
from dataclasses import dataclass
from typing import Any
import uuid
import weakref

from openjiuwen.core.session.agent import Session as NativeSession
from openjiuwen.core.session.checkpointer.base import Checkpointer, safe_agent_id
from openjiuwen.core.session.state.agent_state import StateCollection
from openjiuwen.core.session.state.base import GLOBAL_STATE_KEY

OWNER_KEY = "jiuwenswarm_context_checkpoint_owner_v1"
_prepared = ContextVar("swarm_prepared_context_checkpoint", default=None)
_by_session = weakref.WeakKeyDictionary()
_by_key = weakref.WeakValueDictionary()
_recovered_ids = weakref.WeakKeyDictionary()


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
    pending_close: bool | None = None
    last_revision: int | None = None

    @property
    def native(self) -> Any:
        # Core passes this exact session to the checkpointer. The host's
        # get_state() returns a deep copy, unsuitable for a version check.
        return self.session()._inner

    def installed_context(self) -> dict[str, Any] | None:
        return _installed_context(self.native)

    def restore_request_ids(self, context: Any) -> None:
        recovered = _recovered_ids.pop(self.native, None)
        if recovered and not hasattr(context, "history_recovery_recorded_ids"):
            context.history_recovery_recorded_ids = recovered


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
    # Keep only identities in the ContextVar so child tasks cannot retain a window.
    key = (binding.token, id(asyncio.current_task()), id(states)) if binding is not None else None
    token = _prepared.set(key)
    try:
        yield
    finally:
        _prepared.reset(token)


@asynccontextmanager
async def context_checkpoint_lock(binding: _Binding | None):
    if binding is None:
        yield
    else:
        async with binding.lock:
            yield


class _CommitView:
    """Keep the same Core state across an interrupt append and its later blob.

    ContextEngine.save_contexts replaces the installed context mapping. Keep
    that already detached mapping and isolate only the mutable session fields
    which update_state can merge in place. No context serialization or disk I/O.
    """

    def __init__(self, native: Any):
        self._native = native
        state = native.state().get_state(copied=False)
        contexts = state[GLOBAL_STATE_KEY].get("context")
        # update_state may also merge a single context field. Detach the
        # dictionaries, while sharing the installed message and offload lists.
        memo = {}
        if isinstance(contexts, dict):
            memo[id(contexts)] = {key: dict(value) for key, value in contexts.items()}
        self._state = StateCollection()
        self._state.set_state(deepcopy(state, memo))

    def state(self) -> StateCollection:
        return self._state

    def __getattr__(self, name: str) -> Any:
        return getattr(self._native, name)


class ContextCheckpointer(Checkpointer):
    """Couple a history cursor to the exact Session state that Core will persist.

    Core unwraps "delegate" for its step API. Implement that API explicitly:
    steps and interrupts also need the cursor when a process dies before post_run.
    Core owns every storage operation, including diffing and final consolidation.
    """

    def __init__(self, backend: Checkpointer):
        self.backend = backend

    def __getattr__(self, name: str) -> Any:
        return getattr(self.backend, name)

    @asynccontextmanager
    async def _prepare(
        self,
        native: Any,
        *,
        step: bool = False,
        closing: bool | None = None,
    ) -> AsyncIterator[_Binding | None]:
        from jiuwenswarm.server.runtime.session.context_snapshot import (
            SNAPSHOT_KEY, context_snapshot_lock, prepare_history_boundary,
        )
        from jiuwenswarm.server.runtime.session.history_replay import HistoryReplayError

        binding = _current_binding(native)
        if binding is None:
            yield None
            return
        key = binding.key
        prepared = _prepared.get()
        if prepared and prepared[:2] == (binding.token, id(asyncio.current_task())):
            if prepared[2] != id(_installed_context(native)):
                raise HistoryReplayError("The native context changed", code="HISTORY_RESTORE_CHANGED")
            yield binding
            return

        async with binding.lock:
            session, engine = binding.session(), binding.engine()
            if session is None or engine is None or _by_key.get(key) is not binding:
                raise HistoryReplayError("The context checkpoint owner changed", code="HISTORY_RESTORE_CHANGED")
            # Core catches failures in end_agent_steps. Record the requested
            # transition before any fallible history reads so post can retry.
            if closing is not None:
                binding.pending_close = closing
            context = engine.get_context(session_id=key[0])
            if context is None:
                states = _installed_context(native)
                if not states and session.get_state(SNAPSHOT_KEY):
                    raise HistoryReplayError("Cannot overwrite a committed window with an empty context pool")
                yield binding
                return
            async with context_snapshot_lock(context):
                binding.restore_request_ids(context)

                # ReAct installs its own step state. A host can also edit the
                # live window between ordinary commits without taking a step.
                states = _installed_context(native)
                revision = context.message_revision()
                changed = binding.last_revision is not None and revision != binding.last_revision
                if not states or (not step and changed):
                    if states and len(states) > 1:
                        await engine.save_contexts(session, context_ids=[context.context_id()])
                    else:
                        await engine.save_contexts(session)
                    states = _installed_context(native)
                async with prepare_history_boundary(session, context, states, step=step):
                    if _current_binding(native) is not binding:
                        raise HistoryReplayError("The context checkpoint owner changed", code="HISTORY_RESTORE_CHANGED")
                    if _installed_context(native) is not states:
                        raise HistoryReplayError("The native context changed", code="HISTORY_RESTORE_CHANGED")
                    yield binding
                binding.last_revision = revision

    async def save_agent_step(self, session: Any, iteration: int, query: str = "", final: bool = False) -> None:
        async with self._prepare(session, step=True):
            await self.backend.save_agent_step(session, iteration=iteration, query=query, final=final)

    def begin_agent_steps(self, session: Any) -> Any:
        binding = _current_binding(session)
        resume = self.backend.begin_agent_steps(session)
        if binding is not None:
            # A failed close may only be retried for the run that requested it.
            binding.pending_close = None
        return resume

    def peek_agent_step_resume(self, session: Any) -> Any:
        return self.backend.peek_agent_step_resume(session)

    async def end_agent_steps(self, session: Any, interrupted: bool) -> None:
        async with self._prepare(session, step=True, closing=interrupted) as binding:
            await self.backend.end_agent_steps(session, interrupted=interrupted)
            if binding is not None:
                binding.pending_close = None

    def settle_agent_steps(self, session: Any) -> None:
        self.backend.settle_agent_steps(session)

    def forget_agent_steps(self, session_id: str) -> None:
        self.backend.forget_agent_steps(session_id)

    async def pre_agent_execute(self, session: Any, inputs: Any) -> Any:
        from jiuwenswarm.server.runtime.session.context_snapshot import SNAPSHOT_KEY, recorded_request_ids

        result = await self.backend.pre_agent_execute(session, inputs)
        state = session.state().get_state(copied=False)[GLOBAL_STATE_KEY]
        reference = state.get(SNAPSHOT_KEY)
        _recovered_ids.pop(session, None)
        if isinstance(reference, dict) and reference.get("version") == 2 and isinstance(state.get("context"), dict):
            # A native resume can skip Swarm warmup. Capture only previously
            # persisted tags, before any new query or tool result is added.
            _recovered_ids[session] = recorded_request_ids(state["context"])
        return result

    async def post_agent_execute(self, session: Any) -> Any:
        async with self._prepare(session) as binding:
            if binding is None:
                return await self.backend.post_agent_execute(session)
            view = _CommitView(session)
            if binding.pending_close is not None:
                # Without end, Core treats this as an in-flight commit and
                # returns successfully without writing or clearing old steps.
                await self.backend.end_agent_steps(view, interrupted=binding.pending_close)
                binding.pending_close = None
            return await self.backend.post_agent_execute(view)

    async def interrupt_agent_execute(self, session: Any) -> Any:
        async with self._prepare(session) as binding:
            result = await self.backend.interrupt_agent_execute(session)
            if binding is not None:
                binding.pending_close = None
            return result

    async def pre_agent_team_execute(self, session: Any, inputs: Any) -> Any:
        return await self.backend.pre_agent_team_execute(session, inputs)

    async def post_agent_team_execute(self, session: Any) -> Any:
        return await self.backend.post_agent_team_execute(session)

    async def pre_workflow_execute(self, session: Any, inputs: Any) -> Any:
        return await self.backend.pre_workflow_execute(session, inputs)

    async def post_workflow_execute(self, session: Any, result: Any, exception: Any) -> Any:
        return await self.backend.post_workflow_execute(session, result, exception)

    async def session_exists(self, session_id: str) -> bool:
        return await self.backend.session_exists(session_id)

    async def release(self, session_id: str) -> Any:
        return await self.backend.release(session_id)

    def graph_store(self) -> Any:
        return self.backend.graph_store()
