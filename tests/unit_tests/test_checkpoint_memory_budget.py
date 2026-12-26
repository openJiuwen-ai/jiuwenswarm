# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Core commits are independent across members."""
import asyncio

import pytest
from openjiuwen.core.context_engine import ContextEngine
from openjiuwen.core.foundation.llm import UserMessage
from openjiuwen.core.session.agent import create_agent_session
from openjiuwen.core.session.checkpointer import CheckpointerFactory
from openjiuwen.core.session.checkpointer.inmemory import InMemoryCheckpointer
from openjiuwen.core.single_agent import AgentCard

from jiuwenswarm.runtime.context_checkpointer import ContextCheckpointer, bind_context_checkpoint
from jiuwenswarm.server.runtime.session import context_snapshot as snapshots, lifecycle as lc, session_history


@pytest.mark.asyncio
@pytest.mark.parametrize("first_kind", ["normal", "explicit", "interrupt"])
@pytest.mark.parametrize("shared_session_id", [False, True])
async def test_slow_core_commit_does_not_queue_another_member(monkeypatch, tmp_path, first_kind, shared_session_id):
    monkeypatch.setenv("JIUWENSWARM_HOME", str(tmp_path))
    entered, release = asyncio.Event(), asyncio.Event()
    delegate = InMemoryCheckpointer()
    post = delegate.post_agent_execute
    committed = []

    async def persist(session):
        committed.append((session.session_id(), session.agent_id()))
        if len(committed) == 1:
            entered.set()
            await release.wait()
        await post(session)

    monkeypatch.setattr(delegate, "post_agent_execute", persist)
    monkeypatch.setattr(delegate, "interrupt_agent_execute", persist)
    monkeypatch.setattr(CheckpointerFactory, "_default_checkpointer", ContextCheckpointer(delegate))
    members = []
    for index in range(2):
        sid = "shared-team" if shared_session_id else f"checkpoint-member-{index}"
        lc.claim_runtime(sid)
        path = session_history.get_write_history_path(sid)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
        session = create_agent_session(session_id=sid, card=AgentCard(id=f"member-{index}", name="member"))
        await session.pre_run(inputs=None)
        engine = ContextEngine()
        await engine.create_context(session=session, history_messages=[UserMessage(content=f"window-{index}")])
        await engine.save_contexts(session)
        bind_context_checkpoint(engine, session)
        members.append((session, engine))
    first_session, first_engine = members[0]
    if first_kind == "explicit":
        first = asyncio.create_task(snapshots.commit_context(context_engine=first_engine, session=first_session))
    else:
        first = asyncio.create_task(first_session.commit_interrupt() if first_kind == "interrupt"
                                    else first_session.commit())
    second = None
    try:
        await asyncio.wait_for(entered.wait(), 5)
        second = asyncio.create_task(members[1][0].commit())
        # The first member is still in its writer. A second member can
        # prepare and durably commit independently of the first.
        await asyncio.wait_for(asyncio.shield(second), 5)
        assert not first.done()
        assert committed == [(session.get_session_id(), session.get_agent_id()) for session, _ in members]
        release.set()
        await asyncio.wait_for(first, 5)
        for index, (session, _engine) in enumerate(members):
            assert session.get_state("context")["default_context_id"]["messages"][0].content == f"window-{index}"
            assert not snapshots.snapshot_directory(session.get_session_id()).exists()
    finally:
        release.set()
        for task in [first, second]:
            if task is not None:
                task.cancel()
        await asyncio.gather(*(task for task in [first, second] if task is not None), return_exceptions=True)
