# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Unit tests for FIFO queueing, use_id CAS & durable expiry notice (T05 / T06)."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from openjiuwen.core.foundation.runtime_resource import (
    RuntimeResourceError,
    RuntimeResourceScope,
)

from jiuwenswarm.extensions.agentarts_browser.client import (
    AgentArtsCreateTimeoutError,
    CloudSessionInfo,
    CloudSessionStatus,
)
from jiuwenswarm.extensions.agentarts_browser.manager import AgentArtsSessionManager


class FakeClock:
    def __init__(self, initial: float = 1000.0) -> None:
        self.now = initial

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class FakeClient:
    def __init__(self) -> None:
        self._seq = 0
        self.live: dict[str, CloudSessionStatus] = {}
        self.stopped: list[str] = []
        self.start_hook: Any = None

    async def start_session(
        self, name: str, session_timeout: int = 900, *, timeout_s: float | None = None
    ) -> CloudSessionInfo:
        del name, session_timeout, timeout_s
        if self.start_hook is not None:
            res = self.start_hook()
            if asyncio.iscoroutine(res):
                return await res
            return res
        self._seq += 1
        sid = f"sid-{self._seq:04d}-aaaa-bbbb-cccc"
        ep = "wss://api.agentarts.test/v1/browsers/demo/automation"
        self.live[sid] = CloudSessionStatus(
            session_id=sid, status="RUNNING", stream_endpoint=ep
        )
        return CloudSessionInfo(session_id=sid, stream_endpoint=ep)

    async def show_session(
        self, session_id: str, *, timeout_s: float | None = None
    ) -> CloudSessionStatus | None:
        del timeout_s
        return self.live.get(session_id)

    async def stop_session(
        self, session_id: str, *, timeout_s: float | None = None
    ) -> bool:
        del timeout_s
        self.stopped.append(session_id)
        self.live.pop(session_id, None)
        return True

    async def aclose(self) -> None:
        return None


def _cfg() -> dict[str, Any]:
    return {
        "endpoint": "api.agentarts.test",
        "browser_name": "demo",
        "api_key": "ak-secret-123",
        "prewarm_count": 0,
        "max_sessions": -1,
    }


async def test_same_slot_fifo_serial_and_distinct_slots_parallel(
    tmp_path: Path,
) -> None:
    """T05: same slot executes FIFO; distinct slots run concurrently."""
    mgr = AgentArtsSessionManager(
        client_factory=lambda _c: FakeClient(),
        reaper_interval_s=0,
        temp_root=tmp_path,
    )
    await mgr.start(_cfg())
    try:
        scope_a = RuntimeResourceScope(owner_scope="s1", slot_key="s1")
        scope_b = RuntimeResourceScope(owner_scope="s2", slot_key="s2")
        events: list[str] = []

        lease1 = await mgr.acquire(scope_a)
        events.append("t1_acquired")

        # Distinct slot B acquires immediately while slot A is held.
        lease_b = await mgr.acquire(scope_b)
        events.append("b_acquired")
        assert lease_b.lease_id != lease1.lease_id

        async def _waiter(tag: str) -> None:
            ls = await mgr.acquire(scope_a)
            events.append(f"{tag}_acquired")
            await mgr.finish_use(scope_a.slot_key, ls.use_id)

        t2 = asyncio.create_task(_waiter("t2"))
        await asyncio.sleep(0.02)
        t3 = asyncio.create_task(_waiter("t3"))
        await asyncio.sleep(0.02)
        assert events == ["t1_acquired", "b_acquired"]

        await mgr.finish_use(scope_a.slot_key, lease1.use_id)
        await asyncio.gather(t2, t3)
        await mgr.finish_use(scope_b.slot_key, lease_b.use_id)

        assert events == ["t1_acquired", "b_acquired", "t2_acquired", "t3_acquired"]
    finally:
        await mgr.shutdown()


async def test_cancelled_waiter_removed_and_prepare_error_wakes_next(
    tmp_path: Path,
) -> None:
    """Cancelling a queued waiter or failing during prepare never deadlocks queue."""
    client = FakeClient()
    mgr = AgentArtsSessionManager(
        client_factory=lambda _c: client,
        reaper_interval_s=0,
        temp_root=tmp_path,
    )
    await mgr.start(_cfg())
    try:
        scope = RuntimeResourceScope(owner_scope="s1", slot_key="s1")
        lease1 = await mgr.acquire(scope)

        # Queue t2 (will cancel) and t3 (should acquire cleanly after t1 finishes).
        t2 = asyncio.create_task(mgr.acquire(scope))
        await asyncio.sleep(0.02)
        t3 = asyncio.create_task(mgr.acquire(scope))
        await asyncio.sleep(0.02)

        t2.cancel()
        with pytest.raises(asyncio.CancelledError):
            await t2

        await mgr.finish_use(scope.slot_key, lease1.use_id)
        lease3 = await asyncio.wait_for(t3, timeout=1.0)
        assert lease3.lease_id == lease1.lease_id
        await mgr.finish_use(scope.slot_key, lease3.use_id)

        # Now expire the binding and fail prepare for t4 -> t5 must still wake up.
        client.live.clear()
        calls = 0

        def _fail_once():
            nonlocal calls
            calls += 1
            if calls == 1:
                raise AgentArtsCreateTimeoutError("boom")
            return CloudSessionInfo(
                session_id="sid-recovered",
                stream_endpoint="wss://api.agentarts.test/v1/browsers/demo/automation",
            )

        client.start_hook = _fail_once
        with pytest.raises(RuntimeResourceError):
            await mgr.acquire(scope)

        lease5 = await mgr.acquire(scope)
        assert lease5.lease_id == "sid-recovered"
        await mgr.finish_use(scope.slot_key, lease5.use_id)

        # R7: newly arrived task during handoff window cannot jump ahead of waiters.
        order: list[int] = []
        hold = await mgr.acquire(scope)

        async def _take(num: int) -> None:
            ls = await mgr.acquire(scope)
            order.append(num)
            await mgr.finish_use(scope.slot_key, ls.use_id)

        w2 = asyncio.create_task(_take(2))
        w3 = asyncio.create_task(_take(3))
        await asyncio.sleep(0)
        w4 = asyncio.create_task(_take(4))
        await mgr.finish_use(scope.slot_key, hold.use_id)
        await asyncio.wait_for(asyncio.gather(w2, w3, w4), timeout=3.0)
        assert order == [2, 3, 4]
    finally:
        await mgr.shutdown()


async def test_stale_use_id_cas_ignored_by_finish_use_and_mark_ready(
    tmp_path: Path,
) -> None:
    """T05 CAS: duplicate/late old use_id cannot disturb active task or temp file."""
    clock = FakeClock(initial=3000.0)
    mgr = AgentArtsSessionManager(
        client_factory=lambda _c: FakeClient(),
        clock=clock,
        reaper_interval_s=0,
        temp_root=tmp_path,
    )
    await mgr.start(_cfg())
    try:
        scope = RuntimeResourceScope(owner_scope="s1", slot_key="s1")
        lease1 = await mgr.acquire(scope)
        await mgr.mark_ready(scope.slot_key, lease1.use_id)
        await mgr.finish_use(scope.slot_key, lease1.use_id)

        clock.advance(10.0)
        lease2 = await mgr.acquire(scope)
        tmp2 = Path(lease2.extra_args[1])
        assert tmp2.exists()

        # Stale callbacks with old use_id must be pure no-ops.
        await mgr.mark_ready(scope.slot_key, lease1.use_id)
        await mgr.finish_use(scope.slot_key, lease1.use_id)

        assert tmp2.exists()
        assert mgr.store.bindings[scope.slot_key].current_use_id == lease2.use_id
        assert mgr.store.bindings[scope.slot_key].idle_since is None

        # Current use_id properly finishes and removes its temp file.
        await mgr.finish_use(scope.slot_key, lease2.use_id)
        assert not tmp2.exists()
        assert mgr.store.bindings[scope.slot_key].idle_since == 3010.0
    finally:
        await mgr.shutdown()


async def test_expiry_notice_via_reaper_and_show_session_persists_until_mark_ready(
    tmp_path: Path,
) -> None:
    """T06: both reaper and show_session preserve same notice_id until mark_ready."""
    clock = FakeClock(initial=1000.0)
    client = FakeClient()
    mgr = AgentArtsSessionManager(
        client_factory=lambda _c: client,
        clock=clock,
        reaper_interval_s=0,
        temp_root=tmp_path,
    )
    await mgr.start(_cfg())
    try:
        scope = RuntimeResourceScope(owner_scope="s1", slot_key="s1")
        l1 = await mgr.acquire(scope)
        await mgr.mark_ready(scope.slot_key, l1.use_id)
        await mgr.finish_use(scope.slot_key, l1.use_id)

        # Path 1: reaper detects cloud session gone.
        client.live.pop(l1.lease_id, None)
        await mgr.reap_once()
        pending = mgr.store.peek_expired_flag(scope.slot_key)
        assert pending is not None
        first_notice_id = pending.notice_id

        # First rebuild attempt times out -> notice_id MUST remain intact!
        client.start_hook = lambda: (_ for _ in ()).throw(
            AgentArtsCreateTimeoutError("timeout")
        )
        with pytest.raises(RuntimeResourceError):
            await mgr.acquire(scope)
        assert mgr.store.peek_expired_flag(scope.slot_key) == pending

        # Second rebuild succeeds, but caller finishes WITHOUT mark_ready (unconfirmed).
        client.start_hook = None
        l2 = await mgr.acquire(scope)
        assert l2.recreated_notice != ""
        assert l2.metadata["notice_id"] == first_notice_id
        # Invalidating an UNDELIVERED new instance must not overwrite notice_id!
        await mgr.invalidate(scope.slot_key, lease_id=l2.lease_id, use_id=l2.use_id)
        await mgr.finish_use(scope.slot_key, l2.use_id)
        still_pending = mgr.store.peek_expired_flag(scope.slot_key)
        assert still_pending is not None
        assert still_pending.notice_id == first_notice_id

        # Third attempt succeeds AND confirms via mark_ready -> notice cleared!
        l3 = await mgr.acquire(scope)
        assert l3.metadata["notice_id"] == first_notice_id
        await mgr.mark_ready(scope.slot_key, l3.use_id)
        assert mgr.store.peek_expired_flag(scope.slot_key) is None
        await mgr.finish_use(scope.slot_key, l3.use_id)

        # Subsequent reuse carries NO notice.
        l4 = await mgr.acquire(scope)
        assert l4.recreated_notice == ""
        assert l4.metadata["notice_id"] == ""
        await mgr.finish_use(scope.slot_key, l4.use_id)

        # Path 2: acquire's show_session discovers cloud session expired directly.
        client.live.pop(l3.lease_id, None)
        l5 = await mgr.acquire(scope)
        assert l5.lease_id != l3.lease_id
        assert l5.recreated_notice != ""
        assert l5.metadata["notice_id"] != ""
        await mgr.mark_ready(scope.slot_key, l5.use_id)
        await mgr.finish_use(scope.slot_key, l5.use_id)
        assert mgr.store.peek_expired_flag(scope.slot_key) is None
    finally:
        await mgr.shutdown()


async def test_undelivered_failure_emits_no_false_notice_and_release_clears_notices(
    tmp_path: Path,
) -> None:
    """Undelivered binding failure emits no notice; release_owner_scope clears all."""
    client = FakeClient()
    mgr = AgentArtsSessionManager(
        client_factory=lambda _c: client,
        reaper_interval_s=0,
        temp_root=tmp_path,
    )
    await mgr.start(_cfg())
    try:
        scope = RuntimeResourceScope(owner_scope="s-undeliv", slot_key="s-undeliv")
        l1 = await mgr.acquire(scope)
        # Never call mark_ready -> delivered remains False.
        await mgr.invalidate(scope.slot_key, lease_id=l1.lease_id, use_id=l1.use_id)
        await mgr.finish_use(scope.slot_key, l1.use_id)
        assert mgr.store.peek_expired_flag(scope.slot_key) is None

        # Now deliver, expire via reaper, then release_owner_scope -> notice cleared.
        l2 = await mgr.acquire(scope)
        await mgr.mark_ready(scope.slot_key, l2.use_id)
        await mgr.finish_use(scope.slot_key, l2.use_id)
        client.live.clear()
        await mgr.reap_once()
        assert mgr.store.peek_expired_flag(scope.slot_key) is not None

        await mgr.release_owner_scope("s-undeliv")
        assert mgr.store.peek_expired_flag(scope.slot_key) is None
    finally:
        await mgr.shutdown()
