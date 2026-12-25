# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Unit tests for prewarm pool, unified quota ledger & 960s cooldown (T02 / T03)."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from openjiuwen.core.foundation.runtime_resource import (
    RuntimeResourceError,
    RuntimeResourceNonRetryableError,
    RuntimeResourceScope,
)

from jiuwenswarm.extensions.agentarts_browser.client import (
    AgentArtsCreateTimeoutError,
    AgentArtsIncompleteCreateError,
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


class FakeAgentArtsClient:
    def __init__(self) -> None:
        self._seq = 0
        self.live: dict[str, CloudSessionStatus] = {}
        self.started_names: list[str] = []
        self.stopped_ids: list[str] = []
        self.start_hook: Any = None
        self.closed = False

    async def start_session(
        self, name: str, session_timeout: int = 900, *, timeout_s: float | None = None
    ) -> CloudSessionInfo:
        del session_timeout, timeout_s
        self.started_names.append(name)
        if self.start_hook is not None:
            result = self.start_hook(name)
            if asyncio.iscoroutine(result):
                return await result
            return result
        self._seq += 1
        sid = f"sid-{self._seq:04d}-1111-2222-3333"
        ep = "wss://api.agentarts.test/v1/browsers/demo/automation"
        self.live[sid] = CloudSessionStatus(
            session_id=sid,
            status="RUNNING",
            stream_endpoint=ep,
            stream_status="enabled",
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
        self.stopped_ids.append(session_id)
        self.live.pop(session_id, None)
        return True

    async def aclose(self) -> None:
        self.closed = True


def _base_cfg(**overrides: Any) -> dict[str, Any]:
    cfg: dict[str, Any] = {
        "endpoint": "api.agentarts.test",
        "browser_name": "demo",
        "api_key": "ak-test-key",
        "prewarm_count": 0,
        "max_sessions": -1,
    }
    cfg.update(overrides)
    return cfg


async def _wait_until(predicate, *, timeout: float = 2.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        if predicate():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("Condition not met within timeout")


async def test_lazy_mode_zero_prewarm_reuse_and_never_returns_to_pool(
    tmp_path: Path,
) -> None:
    """prewarm_count=0 creates on demand, reuses same cloud session, never returns."""
    clock = FakeClock()
    fake_client = FakeAgentArtsClient()
    mgr = AgentArtsSessionManager(
        client_factory=lambda _cfg: fake_client,
        clock=clock,
        reaper_interval_s=0,
        temp_root=tmp_path,
    )
    await mgr.start(_base_cfg(prewarm_count=0, max_sessions=-1))
    try:
        assert len(fake_client.started_names) == 0
        assert len(mgr.store.prewarm_pool) == 0

        scope = RuntimeResourceScope(owner_scope="sess-1", slot_key="sess-1")
        lease1 = await mgr.acquire(scope)
        await mgr.mark_ready(scope.slot_key, lease1.use_id)
        await mgr.finish_use(scope.slot_key, lease1.use_id)

        assert len(fake_client.started_names) == 1
        assert len(mgr.store.prewarm_pool) == 0

        lease2 = await mgr.acquire(scope)
        await mgr.finish_use(scope.slot_key, lease2.use_id)

        assert lease2.lease_id == lease1.lease_id
        assert lease2.revision == lease1.revision == 1
        assert len(fake_client.started_names) == 1
        assert len(mgr.store.prewarm_pool) == 0
    finally:
        await mgr.shutdown()


async def test_prewarm_pool_replenish_and_capacity_limit_fail_closed(
    tmp_path: Path,
) -> None:
    """T02: prewarm=2, max=4 -> warm 2, take 1 replenish 1, cap at 3+1, 5th fails."""
    clock = FakeClock()
    fake_client = FakeAgentArtsClient()
    mgr = AgentArtsSessionManager(
        client_factory=lambda _cfg: fake_client,
        clock=clock,
        reaper_interval_s=0,
        temp_root=tmp_path,
    )
    await mgr.start(_base_cfg(prewarm_count=2, max_sessions=4))
    try:
        await _wait_until(lambda: len(mgr.store.prewarm_pool) == 2)
        assert len(fake_client.started_names) == 2

        # Slot 1 takes 1 -> replenishes back to 2 (1 bound + 2 blank = 3)
        s1 = RuntimeResourceScope(owner_scope="s1", slot_key="s1")
        l1 = await mgr.acquire(s1)
        await mgr.mark_ready(s1.slot_key, l1.use_id)
        await mgr.finish_use(s1.slot_key, l1.use_id)
        await _wait_until(lambda: len(mgr.store.prewarm_pool) == 2)
        assert len(fake_client.started_names) == 3

        # Slot 2 takes 1 -> replenishes 1 (2 bound + 2 blank = 4 == max_sessions)
        s2 = RuntimeResourceScope(owner_scope="s2", slot_key="s2")
        l2 = await mgr.acquire(s2)
        await mgr.mark_ready(s2.slot_key, l2.use_id)
        await mgr.finish_use(s2.slot_key, l2.use_id)
        await _wait_until(
            lambda: len(mgr.store.bindings) == 2 and len(mgr.store.prewarm_pool) == 2
        )
        assert len(fake_client.started_names) == 4

        # Slot 3 takes 1 -> now 3 bound + 1 blank = 4 (at max_sessions, no replenish)
        s3 = RuntimeResourceScope(owner_scope="s3", slot_key="s3")
        l3 = await mgr.acquire(s3)
        await mgr.mark_ready(s3.slot_key, l3.use_id)
        await mgr.finish_use(s3.slot_key, l3.use_id)
        await asyncio.sleep(0.05)
        assert len(mgr.store.bindings) == 3
        assert len(mgr.store.prewarm_pool) == 1
        assert len(fake_client.started_names) == 4

        # Slot 4 takes the last blank -> 4 bound + 0 blank = 4
        s4 = RuntimeResourceScope(owner_scope="s4", slot_key="s4")
        l4 = await mgr.acquire(s4)
        await mgr.mark_ready(s4.slot_key, l4.use_id)
        await mgr.finish_use(s4.slot_key, l4.use_id)
        assert len(mgr.store.bindings) == 4
        assert len(mgr.store.prewarm_pool) == 0

        # 5th realtime demand fails closed without fallback.
        s5 = RuntimeResourceScope(owner_scope="s5", slot_key="s5")
        with pytest.raises(RuntimeResourceNonRetryableError, match="capacity limit"):
            await mgr.acquire(s5)
    finally:
        await mgr.shutdown()


async def test_unknown_inflight_960s_cooldown_occupies_quota_and_releases(
    tmp_path: Path,
) -> None:
    """T03: timeout create holds 960s cooldown (+959s blocked, +960s released)."""
    clock = FakeClock(initial=2000.0)
    fake_client = FakeAgentArtsClient()
    mgr = AgentArtsSessionManager(
        client_factory=lambda _cfg: fake_client,
        clock=clock,
        reaper_interval_s=0,
        temp_root=tmp_path,
    )
    await mgr.start(_base_cfg(prewarm_count=0, max_sessions=4))
    try:
        # Occupy 3 slots normally.
        for idx in range(1, 4):
            sc = RuntimeResourceScope(owner_scope=f"o{idx}", slot_key=f"o{idx}")
            ls = await mgr.acquire(sc)
            await mgr.mark_ready(sc.slot_key, ls.use_id)
            await mgr.finish_use(sc.slot_key, ls.use_id)
        assert len(mgr.store.bindings) == 3

        # 4th create times out -> enters unknown_inflight with 960s cooldown.
        def _fail_timeout(_name: str):
            raise AgentArtsCreateTimeoutError("create timed out")

        fake_client.start_hook = _fail_timeout
        s4 = RuntimeResourceScope(owner_scope="o4", slot_key="o4")
        with pytest.raises(RuntimeResourceError):
            await mgr.acquire(s4)

        assert len(mgr.store.unknown_inflight) == 1
        assert len(fake_client.started_names) == 4

        # Advance +959s -> still occupies the 4th quota slot, no duplicate create!
        fake_client.start_hook = None
        clock.advance(959.0)
        with pytest.raises(RuntimeResourceNonRetryableError, match="capacity limit"):
            await mgr.acquire(s4)
        assert len(fake_client.started_names) == 4
        assert len(mgr.store.unknown_inflight) == 1

        # Advance +1s (total +960s) -> cooldown expires, 4th slot succeeds.
        clock.advance(1.0)
        lease4 = await mgr.acquire(s4)
        await mgr.finish_use(s4.slot_key, lease4.use_id)
        assert len(mgr.store.unknown_inflight) == 0
        assert len(mgr.store.bindings) == 4
        assert len(fake_client.started_names) == 5
    finally:
        await mgr.shutdown()


async def test_incomplete_create_recovers_or_reclaims_preserving_quota(
    tmp_path: Path,
) -> None:
    """R3: 200+session_id without endpoint recovers via show_session or reclaims."""
    fake_client = FakeAgentArtsClient()
    fake_client.live["known-live"] = CloudSessionStatus(
        session_id="known-live",
        status="RUNNING",
        stream_endpoint="wss://api.agentarts.test/v1/browsers/demo/automation",
        stream_status="enabled",
    )
    fake_client.start_hook = lambda _n: (_ for _ in ()).throw(
        AgentArtsIncompleteCreateError("missing endpoint", session_id="known-live")
    )
    mgr = AgentArtsSessionManager(
        client_factory=lambda _cfg: fake_client,
        reaper_interval_s=0,
        temp_root=tmp_path,
    )
    await mgr.start(_base_cfg(prewarm_count=0, max_sessions=1))
    try:
        # 1. Recoverable via show_session -> takes over without extra create.
        s1 = RuntimeResourceScope(owner_scope="s1", slot_key="s1")
        lease = await mgr.acquire(s1)
        assert lease.lease_id == "known-live"
        await mgr.finish_use("s1", lease.use_id)
        await mgr.release_owner_scope("s1")

        # 2. Unrecoverable (show_session returns None) -> enqueues reclaim and
        # keeps quota occupied until stopped (no second create while blocked).
        orig_stop = fake_client.stop_session

        async def _block_orphan_stop(
            session_id: str, *, timeout_s: float | None = None
        ) -> bool:
            if session_id == "known-orphan":
                return False
            return await orig_stop(session_id, timeout_s=timeout_s)

        fake_client.stop_session = _block_orphan_stop  # type: ignore[method-assign]
        fake_client.start_hook = lambda _n: (_ for _ in ()).throw(
            AgentArtsIncompleteCreateError(
                "missing endpoint", session_id="known-orphan"
            )
        )
        with pytest.raises(RuntimeResourceError):
            await mgr.acquire(RuntimeResourceScope(owner_scope="s2", slot_key="s2"))
        assert "known-orphan" in mgr.store.pending_reclaim
        assert mgr.store.quota_snapshot(0, 1).occupied == 1
        with pytest.raises(RuntimeResourceNonRetryableError, match="capacity limit"):
            await mgr.acquire(RuntimeResourceScope(owner_scope="s3", slot_key="s3"))
    finally:
        fake_client.stop_session = orig_stop  # type: ignore[method-assign]
        await mgr.shutdown()


async def test_prewarm_780s_retires_blank_only_not_bound_instances(
    tmp_path: Path,
) -> None:
    """Blank prewarm >=780s retires & replenishes; bound instance at 780s stays."""
    clock = FakeClock(initial=5000.0)
    fake_client = FakeAgentArtsClient()
    mgr = AgentArtsSessionManager(
        client_factory=lambda _cfg: fake_client,
        clock=clock,
        reaper_interval_s=0,
        temp_root=tmp_path,
    )
    await mgr.start(_base_cfg(prewarm_count=1, max_sessions=4))
    try:
        await _wait_until(lambda: len(mgr.store.prewarm_pool) == 1)
        blank_id = mgr.store.prewarm_pool[0].lease_id

        # Also bind a real user slot at the same timestamp.
        sc = RuntimeResourceScope(owner_scope="user-a", slot_key="user-a")
        lease = await mgr.acquire(sc)
        await mgr.mark_ready(sc.slot_key, lease.use_id)
        await mgr.finish_use(sc.slot_key, lease.use_id)
        bound_id = lease.lease_id

        # Replenish brought a fresh blank instance.
        await _wait_until(lambda: len(mgr.store.prewarm_pool) == 1)
        current_blank_id = mgr.store.prewarm_pool[0].lease_id
        assert current_blank_id != bound_id
        assert blank_id == bound_id

        # Advance clock to +780s and run one reaper pass.
        clock.advance(780.0)
        await mgr.reap_once()
        await _wait_until(
            lambda: (
                len(mgr.store.prewarm_pool) == 1
                and mgr.store.prewarm_pool[0].lease_id != current_blank_id
            )
        )

        # Old blank was retired & stopped; bound instance is untouched!
        assert current_blank_id in fake_client.stopped_ids
        assert bound_id not in fake_client.stopped_ids
        assert mgr.store.bindings["user-a"].lease_id == bound_id
    finally:
        await mgr.shutdown()
