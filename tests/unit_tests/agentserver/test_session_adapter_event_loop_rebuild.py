# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Session child adapters must not be reused across event loops (issue13).

Cloud symptom: after the AgentServer host started serving a session on a new
event loop, every chat failed with
``<Queue at 0x... maxsize=0 tasks=N> is bound to a different event loop``:
the cached DeepAgent's output queue had bound to the previous loop.
"""

from __future__ import annotations

import asyncio
import gc
import threading
import warnings

import pytest
from openjiuwen.harness.schema.interaction import OutputLeaseManager

from jiuwenswarm.server.runtime.agent_adapter.deep.pure_helpers import (
    _is_cross_loop_error,
)
from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
    JiuWenSwarmDeepAdapter,
)


class _FakeChild:
    """Session child whose DeepAgent output is a real OutputLeaseManager."""

    def __init__(self, *, cleanup_error: BaseException | None = None) -> None:
        self.output = OutputLeaseManager()
        self.cleaned = False
        self.cleanup_error = cleanup_error

    async def create_instance(self, config=None, **_kwargs) -> None:
        del config

    async def start_interaction(self, session_id=None) -> None:
        del session_id

    async def cleanup(self) -> None:
        self.cleaned = True
        if self.cleanup_error is not None:
            raise self.cleanup_error

    async def run_turn(self) -> list[str]:
        """Attach, emit one chunk and read until the stream ends, like one chat turn."""
        lease = await self.output.attach()

        async def produce() -> None:
            await asyncio.sleep(0)
            await self.output.emit("chunk")
            await self.output.finish_current()

        producer = asyncio.create_task(produce())
        items = []
        while (item := await self.output.next_item(lease)) is not None:
            items.append(item)
        await producer
        return items


def _make_parent(children: list[_FakeChild]) -> JiuWenSwarmDeepAdapter:
    parent = JiuWenSwarmDeepAdapter()
    pending = list(children)
    parent._new_session_scoped_adapter = lambda _sid, **_kw: pending.pop(0)

    async def _reload_noop(_sid, _child) -> None:
        return None

    parent._reload_session_adapter_if_stale = _reload_noop
    parent._touch_session_adapter = lambda _sid: None
    return parent


def test_cross_loop_error_matcher() -> None:
    assert _is_cross_loop_error(
        RuntimeError("<Queue at 0xff72 maxsize=0 tasks=5780> is bound to a different event loop")
    )
    assert _is_cross_loop_error(
        RuntimeError("Task <Task pending> got Future <Future pending> attached to a different loop")
    )
    assert not _is_cross_loop_error(RuntimeError("interaction_terminated"))
    assert not _is_cross_loop_error(ValueError("is bound to a different event loop"))


def test_new_event_loop_rebuilds_session_child_instead_of_failing() -> None:
    """Loop A serves a turn; the next request on loop B gets a fresh, working child."""
    first, second = _FakeChild(), _FakeChild()
    holder: dict[str, JiuWenSwarmDeepAdapter] = {}

    async def on_loop_a() -> None:
        parent = _make_parent([first, second])
        holder["parent"] = parent
        child = await parent._get_or_create_session_adapter("sess_a")
        assert child is first
        assert await child.run_turn() == ["chunk"]

    asyncio.run(on_loop_a())

    # Without the fix the old child is returned and this is the cloud error.
    async def old_child_on_loop_b() -> None:
        with pytest.raises(RuntimeError, match="is bound to a different event loop"):
            await first.run_turn()

    asyncio.run(old_child_on_loop_b())

    async def on_loop_b() -> None:
        parent = holder["parent"]
        child = await parent._get_or_create_session_adapter("sess_a")
        assert child is second
        assert child.owner_event_loop is asyncio.get_running_loop()
        assert await child.run_turn() == ["chunk"]
        # Same loop again: the rebuilt child is reused, not rebuilt every turn.
        assert await parent._get_or_create_session_adapter("sess_a") is second

    asyncio.run(on_loop_b())
    assert first.cleaned is True
    assert second.cleaned is False


@pytest.mark.asyncio
async def test_same_loop_reuses_session_child() -> None:
    only = _FakeChild()
    parent = _make_parent([only])

    assert await parent._get_or_create_session_adapter("sess_a") is only
    assert await parent._get_or_create_session_adapter("sess_a") is only
    assert only.cleaned is False


@pytest.mark.asyncio
async def test_poisoned_child_is_rebuilt_on_next_request() -> None:
    """A cross-loop error seen by the stream marks the child; the retry gets a new one."""
    first, second = _FakeChild(), _FakeChild()
    parent = _make_parent([first, second])
    assert await parent._get_or_create_session_adapter("sess_a") is first

    first._event_loop_poisoned = True

    assert await parent._get_or_create_session_adapter("sess_a") is second
    assert first.cleaned is True


@pytest.mark.asyncio
async def test_failed_cleanup_still_rebuilds_child() -> None:
    first = _FakeChild(cleanup_error=RuntimeError("Event loop is closed"))
    second = _FakeChild()
    parent = _make_parent([first, second])
    assert await parent._get_or_create_session_adapter("sess_a") is first
    first.owner_event_loop = asyncio.new_event_loop()
    first.owner_event_loop.close()

    assert await parent._get_or_create_session_adapter("sess_a") is second
    assert first.cleaned is True


def test_cleanup_runs_on_owner_loop_while_it_is_still_running() -> None:
    """Old loop alive in another thread: its tasks must be stopped on that loop."""
    class _LoopRecordingChild(_FakeChild):
        cleanup_loop = None

        async def cleanup(self) -> None:
            self.cleanup_loop = asyncio.get_running_loop()
            await super().cleanup()

    loop_a = asyncio.new_event_loop()
    thread = threading.Thread(target=loop_a.run_forever, daemon=True)
    thread.start()
    try:
        first, second = _LoopRecordingChild(), _FakeChild()
        parent = _make_parent([first, second])
        built = asyncio.run_coroutine_threadsafe(
            parent._get_or_create_session_adapter("sess_a"), loop_a
        ).result(10)
        assert built is first

        async def on_loop_b() -> None:
            assert await parent._get_or_create_session_adapter("sess_a") is second

        asyncio.run(on_loop_b())
        assert first.cleaned is True
        assert first.cleanup_loop is loop_a
    finally:
        loop_a.call_soon_threadsafe(loop_a.stop)
        thread.join(5)
        loop_a.close()


class _LoopThread:
    """An event loop kept running in its own thread, like the host's previous loop."""

    def __init__(self) -> None:
        self.loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self._thread.start()

    def run(self, coro):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(10)

    def close(self) -> None:
        self.loop.call_soon_threadsafe(self.loop.stop)
        self._thread.join(5)
        self.loop.close()


def test_each_loop_keeps_one_lock_per_session() -> None:
    """Review case: loop B takes the session while a loop A request holds the lock.

    The next loop A request must still get loop A's lock (and wait on it),
    not a second lock that would let two loop A requests in at once.
    """
    loop_a = _LoopThread()
    try:
        parent = JiuWenSwarmDeepAdapter()

        async def hold_on_a():
            lock = parent._session_adapter_lock("sess_a")
            await lock.acquire()
            return lock

        lock_a = loop_a.run(hold_on_a())

        async def on_loop_b():
            lock_b = parent._session_adapter_lock("sess_a")
            assert lock_b is not lock_a
            assert parent._session_adapter_lock("sess_a") is lock_b
            async with lock_b:  # never touches loop A's lock, so no cross-loop error
                pass
            return lock_b

        lock_b = asyncio.run(on_loop_b())

        async def again_on_a():
            assert parent._session_adapter_lock("sess_a") is lock_a
            assert lock_a.locked()
            lock_a.release()

        loop_a.run(again_on_a())
        assert parent._session_adapter_locks["sess_a"] is lock_a
        assert lock_b is not lock_a
    finally:
        loop_a.close()


def test_lock_of_closed_loop_is_replaced_and_not_parked() -> None:
    parent = JiuWenSwarmDeepAdapter()

    async def take():
        return parent._session_adapter_lock("sess_a")

    old = asyncio.run(take())
    new = asyncio.run(take())
    assert new is not old
    assert parent._session_adapter_locks["sess_a"] is new
    assert parent._parked_session_adapter_locks() == {}


def test_lock_made_elsewhere_is_adopted_by_its_loop() -> None:
    parent = JiuWenSwarmDeepAdapter()
    lock = asyncio.Lock()
    parent._session_adapter_locks["sess_a"] = lock

    async def take():
        assert parent._session_adapter_lock("sess_a") is lock
        assert parent._session_adapter_lock("sess_a") is lock

    asyncio.run(take())


def test_cleanup_scheduling_failure_still_rebuilds(monkeypatch) -> None:
    """Review case: the owner loop closes between the check and the hand-off."""
    from jiuwenswarm.server.runtime.agent_adapter import interface_deep

    loop_a = _LoopThread()
    try:
        first, second = _FakeChild(), _FakeChild()
        parent = _make_parent([first, second])
        assert loop_a.run(parent._get_or_create_session_adapter("sess_a")) is first

        def closed_loop(coro, loop):
            raise RuntimeError("Event loop is closed")

        monkeypatch.setattr(interface_deep.asyncio, "run_coroutine_threadsafe", closed_loop)

        async def on_loop_b():
            with warnings.catch_warnings():
                warnings.simplefilter("error", RuntimeWarning)
                assert await parent._get_or_create_session_adapter("sess_a") is second
                gc.collect()

        asyncio.run(on_loop_b())
        assert parent._session_adapters["sess_a"] is second
        assert first.cleaned is False  # cleanup never ran; its coroutine was closed
    finally:
        monkeypatch.undo()
        loop_a.close()
