# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Unit tests for 3-step delete, 10s shutdown budget & temp files (T10 / T11)."""

from __future__ import annotations

import asyncio
import json
import os
import stat
from pathlib import Path
from typing import Any

import pytest
from openjiuwen.core.foundation.runtime_resource import (
    RuntimeResourceNonRetryableError,
    RuntimeResourceScope,
)

from jiuwenswarm.extensions.agentarts_browser import _temp_files
from jiuwenswarm.extensions.agentarts_browser._temp_files import (
    ControlledTempConfigManager,
)
from jiuwenswarm.extensions.agentarts_browser.client import (
    CloudSessionInfo,
    CloudSessionStatus,
)
from jiuwenswarm.extensions.agentarts_browser.manager import AgentArtsSessionManager


class ControllableClient:
    def __init__(self) -> None:
        self._seq = 0
        self.live: dict[str, CloudSessionStatus] = {}
        self.stop_calls: list[str] = []
        self.slow_stop_ids: set[str] = set()
        self.slow_stop_delay_s: float = 30.0
        self.start_gate: asyncio.Event | None = None
        self.start_entered: asyncio.Event | None = None
        self.closed = False

    async def start_session(
        self, name: str, session_timeout: int = 900, *, timeout_s: float | None = None
    ) -> CloudSessionInfo:
        del name, session_timeout, timeout_s
        if self.start_entered is not None:
            self.start_entered.set()
        if self.start_gate is not None:
            await self.start_gate.wait()
        self._seq += 1
        sid = f"sid-{self._seq:04d}-9999-8888-7777"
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
        self.stop_calls.append(session_id)
        if session_id in self.slow_stop_ids:
            await asyncio.sleep(self.slow_stop_delay_s)
        self.live.pop(session_id, None)
        return True

    async def aclose(self) -> None:
        self.closed = True


def _cfg(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "endpoint": "api.agentarts.test",
        "browser_name": "demo",
        "api_key": "ak-secret-t10-t11",
        "prewarm_count": 0,
        "max_sessions": -1,
    }
    base.update(overrides)
    return base


async def test_release_owner_scope_three_step_race_safety_and_team_members(
    tmp_path: Path,
) -> None:
    """T10: closing+fail waiters -> on_close_local (raising) -> concurrent stop."""
    client = ControllableClient()
    mgr = AgentArtsSessionManager(
        client_factory=lambda _c: client,
        reaper_interval_s=0,
        drain_timeout_s=0.3,
        temp_root=tmp_path,
    )
    await mgr.start(_cfg())
    try:
        owner = "team-root"
        # 1. Exited member slot (bound, idle)
        sc_exited = RuntimeResourceScope(
            owner_scope=owner, slot_key=f"{owner}::exited_member"
        )
        l_exited = await mgr.acquire(sc_exited)
        await mgr.mark_ready(sc_exited.slot_key, l_exited.use_id)
        await mgr.finish_use(sc_exited.slot_key, l_exited.use_id)

        # 2. Active member slot with queued waiter
        sc_active = RuntimeResourceScope(
            owner_scope=owner, slot_key=f"{owner}::active_member"
        )
        l_active = await mgr.acquire(sc_active)
        active_tmp = Path(l_active.extra_args[1])
        assert active_tmp.exists()
        queued_task = asyncio.create_task(mgr.acquire(sc_active))
        await asyncio.sleep(0.02)

        # 3. Late-returning in-flight create on another member slot
        sc_late = RuntimeResourceScope(
            owner_scope=owner, slot_key=f"{owner}::late_member"
        )
        client.start_entered = asyncio.Event()
        client.start_gate = asyncio.Event()
        late_task = asyncio.create_task(mgr.acquire(sc_late))
        await asyncio.wait_for(client.start_entered.wait(), timeout=1.0)

        # Make one stop slower (0.15s) to verify concurrent stopping works.
        client.slow_stop_ids.add(l_exited.lease_id)
        client.slow_stop_delay_s = 0.15

        order: list[str] = []

        async def _close_local_raises() -> None:
            order.append("on_close_local")
            # At this point closing_owners must already be set and queued waiter failed.
            assert owner in mgr.store.closing_owners
            raise RuntimeError("local close failure must not block cloud stop")

        await mgr.release_owner_scope(
            owner,
            reason="session_delete",
            on_close_local=_close_local_raises,
        )

        # Queued waiter failed with NonRetryableError.
        with pytest.raises(RuntimeResourceNonRetryableError, match="closing"):
            await queued_task

        assert order == ["on_close_local"]
        assert l_exited.lease_id in client.stop_calls
        assert l_active.lease_id in client.stop_calls
        assert not active_tmp.exists()

        # Release the late-returning create -> must fail & route to pending_reclaim!
        client.start_gate.set()
        with pytest.raises(RuntimeResourceNonRetryableError, match="closing"):
            await late_task
        await asyncio.sleep(0.05)
        # Reclaim task stops the late-created cloud session.
        assert len(client.live) == 0
    finally:
        await mgr.shutdown()


async def test_shutdown_converges_within_hard_budget_and_is_idempotent(
    tmp_path: Path,
) -> None:
    """T10: 30s hanging stop converges within shutdown_timeout_s; cleans temp dir."""
    client = ControllableClient()
    mgr = AgentArtsSessionManager(
        client_factory=lambda _c: client,
        reaper_interval_s=0,
        shutdown_timeout_s=0.4,
        temp_root=tmp_path,
    )
    await mgr.start(_cfg())
    sc1 = RuntimeResourceScope(owner_scope="o1", slot_key="o1")
    sc2 = RuntimeResourceScope(owner_scope="o2", slot_key="o2")
    l1 = await mgr.acquire(sc1)
    l2 = await mgr.acquire(sc2)
    await mgr.finish_use(sc2.slot_key, l2.use_id)

    # Hang stop for l1 by 30s; l2 stops immediately.
    client.slow_stop_ids.add(l1.lease_id)
    client.slow_stop_delay_s = 30.0

    proc_dir = mgr.temp_manager.process_dir
    assert proc_dir is not None and proc_dir.exists()

    t0 = asyncio.get_running_loop().time()
    await mgr.shutdown()
    elapsed = asyncio.get_running_loop().time() - t0

    assert elapsed < 2.0
    assert l1.lease_id in client.stop_calls
    assert l2.lease_id in client.stop_calls
    assert l2.lease_id not in client.live
    assert not proc_dir.exists()
    assert client.closed is True

    # Second shutdown call is a safe idempotent no-op.
    await mgr.shutdown()


async def test_temp_config_permissions_tls_env_and_zero_os_environ_mutation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """T11: controlled temp file, private Lease.env, zero os.environ pollution."""
    monkeypatch.delenv("NODE_EXTRA_CA_CERTS", raising=False)
    monkeypatch.delenv("NODE_TLS_REJECT_UNAUTHORIZED", raising=False)
    before_env = dict(os.environ)

    ca_file = tmp_path / "custom_ca.pem"
    ca_file.write_text("dummy-pem", encoding="utf-8")

    # 1. ssl_cert -> NODE_EXTRA_CA_CERTS
    mgr_cert = AgentArtsSessionManager(
        client_factory=lambda _c: ControllableClient(),
        reaper_interval_s=0,
        temp_root=tmp_path / "t_cert",
    )
    await mgr_cert.start(_cfg(verify_ssl=False, ssl_cert=str(ca_file)))
    try:
        sc = RuntimeResourceScope(owner_scope="s1", slot_key="s1")
        lease = await mgr_cert.acquire(sc)
        assert lease.env == {"NODE_EXTRA_CA_CERTS": str(ca_file)}
        assert lease.headers == {}
        assert lease.extra_args[0] == "--config"

        cfg_path = Path(lease.extra_args[1])
        assert cfg_path.exists()
        if os.name != "nt":
            assert stat.S_IMODE(os.lstat(cfg_path).st_mode) == 0o600
        payload = json.loads(cfg_path.read_text(encoding="utf-8"))
        assert payload["browser"]["cdpEndpoint"].startswith("wss://")
        assert payload["browser"]["cdpHeaders"]["Authorization"] == (
            "Bearer ak-secret-t10-t11"
        )
        assert (
            payload["browser"]["cdpHeaders"]["X-Hw-Agentarts-Browser-Session-Id"]
            == lease.lease_id
        )

        # finish_use deletes the per-use temp file.
        await mgr_cert.finish_use(sc.slot_key, lease.use_id)
        assert not cfg_path.exists()
    finally:
        await mgr_cert.shutdown()

    # 2. verify_ssl=False without ssl_cert -> NODE_TLS_REJECT_UNAUTHORIZED="0"
    mgr_noverify = AgentArtsSessionManager(
        client_factory=lambda _c: ControllableClient(),
        reaper_interval_s=0,
        temp_root=tmp_path / "t_noverify",
    )
    await mgr_noverify.start(_cfg(verify_ssl=False, ssl_cert=""))
    try:
        lease = await mgr_noverify.acquire(
            RuntimeResourceScope(owner_scope="s2", slot_key="s2")
        )
        assert lease.env == {"NODE_TLS_REJECT_UNAUTHORIZED": "0"}
        await mgr_noverify.finish_use("s2", lease.use_id)
    finally:
        await mgr_noverify.shutdown()

    # 3. Default (verify_ssl=True, ssl_cert="") -> env={}
    mgr_default = AgentArtsSessionManager(
        client_factory=lambda _c: ControllableClient(),
        reaper_interval_s=0,
        temp_root=tmp_path / "t_default",
    )
    await mgr_default.start(_cfg(verify_ssl=True, ssl_cert=""))
    try:
        lease = await mgr_default.acquire(
            RuntimeResourceScope(owner_scope="s3", slot_key="s3")
        )
        assert lease.env == {}
        await mgr_default.finish_use("s3", lease.use_id)
    finally:
        await mgr_default.shutdown()

    assert dict(os.environ) == before_env


async def test_insecure_temp_permissions_fail_closed_without_writing_secret(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """T11: failed ACL/mode verification raises NonRetryableError and leaves no file."""
    mgr = ControlledTempConfigManager(temp_root=tmp_path)
    await mgr.initialize()
    proc_dir = mgr.process_dir
    assert proc_dir is not None

    if os.name == "nt":
        monkeypatch.setattr(
            _temp_files, "_verify_windows_private_acl", lambda _p: False
        )
    else:
        monkeypatch.setattr(_temp_files, "_verify_posix_mode", lambda _p, _m: False)

    with pytest.raises(
        RuntimeResourceNonRetryableError, match="insecure temp file permissions"
    ):
        await mgr.write_config_file(
            use_id="u-12345678",
            cdp_endpoint="wss://api.agentarts.test/v1/browsers/demo/automation",
            auth_header="Bearer secret-never-written",
            cloud_session_id="sid-1",
        )

    cfg_files = list(proc_dir.glob("cfg-*.json"))
    assert cfg_files == []
    await mgr.cleanup_process_dir()


async def test_orphan_sweep_removes_only_confirmed_dead_plugin_dirs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """T11: orphan sweep deletes confirmed-dead p-* dirs, keeps live & unknown."""
    mgr = ControlledTempConfigManager(temp_root=tmp_path)
    base = mgr.base_dir
    base.mkdir(parents=True, exist_ok=True)

    # 1. Dead plugin process dir -> MUST be removed.
    dead_dir = base / "p-999991-deadnonce"
    dead_dir.mkdir()
    (dead_dir / ".owner").write_text(
        json.dumps(
            {
                "plugin": "agentarts_browser",
                "pid": 999991,
                "boot_nonce": "deadnonce",
            }
        ),
        encoding="utf-8",
    )
    (dead_dir / "cfg-stale.json").write_text("{}", encoding="utf-8")

    # 2. Live plugin process dir (current pid) -> MUST be preserved.
    live_dir = base / f"p-{os.getpid()}-othernonce"
    live_dir.mkdir()
    (live_dir / ".owner").write_text(
        json.dumps(
            {
                "plugin": "agentarts_browser",
                "pid": os.getpid(),
                "boot_nonce": "othernonce",
            }
        ),
        encoding="utf-8",
    )

    # 3. Unknown dir without .owner -> MUST be preserved.
    unknown_dir = base / "p-888888-noowner"
    unknown_dir.mkdir()

    # 4. Foreign plugin marker -> MUST be preserved.
    foreign_dir = base / "p-999992-foreign"
    foreign_dir.mkdir()
    (foreign_dir / ".owner").write_text(
        json.dumps({"plugin": "other_plugin", "pid": 999992, "boot_nonce": "x"}),
        encoding="utf-8",
    )

    monkeypatch.setattr(
        _temp_files,
        "is_process_definitely_dead",
        lambda pid: pid == 999991,
    )

    removed = await mgr.sweep_orphans()
    assert removed == 1
    assert not dead_dir.exists()
    assert live_dir.exists()
    assert unknown_dir.exists()
    assert foreign_dir.exists()


async def test_delete_reaper_order_and_late_create_shutdown_drain(
    tmp_path: Path,
) -> None:
    """R4 & R5: reaper skips draining delete; shutdown stops late in-flight creates."""
    client = ControllableClient()
    mgr = AgentArtsSessionManager(
        client_factory=lambda _c: client,
        reaper_interval_s=0,
        shutdown_timeout_s=5.0,
        temp_root=tmp_path,
    )
    await mgr.start(_cfg())
    try:
        # R5: reaper during on_close_local must not stop cloud before local close.
        lease = await mgr.acquire(RuntimeResourceScope(owner_scope="s1", slot_key="s1"))
        await mgr.mark_ready("s1", lease.use_id)
        local_entered = asyncio.Event()
        release_local = asyncio.Event()

        async def _local_close() -> None:
            local_entered.set()
            await release_local.wait()

        del_task = asyncio.create_task(
            mgr.release_owner_scope("s1", on_close_local=_local_close)
        )
        await asyncio.wait_for(local_entered.wait(), timeout=2.0)
        await mgr.reap_once()
        assert client.stop_calls == []
        await mgr.finish_use("s1", lease.use_id)
        release_local.set()
        await asyncio.wait_for(del_task, timeout=2.0)
        assert client.stop_calls == [lease.lease_id]

        # R4: late in-flight create finishing while shutdown stops another lease.
        l2 = await mgr.acquire(RuntimeResourceScope(owner_scope="s2", slot_key="s2"))
        await mgr.finish_use("s2", l2.use_id)

        create_started = asyncio.Event()
        allow_create = asyncio.Event()
        stop_entered = asyncio.Event()
        allow_stop = asyncio.Event()

        orig_start = client.start_session
        orig_stop = client.stop_session

        async def _slow_start(
            name: str, session_timeout: int = 900, *, timeout_s: float | None = None
        ) -> CloudSessionInfo:
            create_started.set()
            await allow_create.wait()
            return await orig_start(name, session_timeout, timeout_s=timeout_s)

        async def _slow_stop(
            session_id: str, *, timeout_s: float | None = None
        ) -> bool:
            if session_id == l2.lease_id:
                stop_entered.set()
                await allow_stop.wait()
            return await orig_stop(session_id, timeout_s=timeout_s)

        client.start_session = _slow_start  # type: ignore[method-assign]
        client.stop_session = _slow_stop  # type: ignore[method-assign]

        late_task = asyncio.create_task(
            mgr.acquire(RuntimeResourceScope(owner_scope="s3", slot_key="s3"))
        )
        await asyncio.wait_for(create_started.wait(), timeout=2.0)
        shut_task = asyncio.create_task(mgr.shutdown())
        await asyncio.wait_for(stop_entered.wait(), timeout=2.0)
        allow_create.set()
        await asyncio.gather(late_task, return_exceptions=True)
        allow_stop.set()
        await asyncio.wait_for(shut_task, timeout=3.0)
        assert len(client.stop_calls) == 3
    finally:
        await mgr.shutdown()


async def test_release_owner_scope_cancel_releases_held_flag_for_reaper(
    tmp_path: Path,
) -> None:
    """Host 10s wait_for cancelling release_owner_scope hands reclaim to reaper."""
    client = ControllableClient()
    mgr = AgentArtsSessionManager(
        client_factory=lambda _c: client,
        reaper_interval_s=0,
        temp_root=tmp_path,
    )
    await mgr.start(_cfg())
    try:
        lease = await mgr.acquire(RuntimeResourceScope(owner_scope="s1", slot_key="s1"))
        await mgr.finish_use("s1", lease.use_id)

        client.slow_stop_ids.add(lease.lease_id)
        client.slow_stop_delay_s = 30.0
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(mgr.release_owner_scope("s1"), timeout=0.1)

        rec = mgr.store.pending_reclaim.get(lease.lease_id)
        assert rec is not None
        assert rec.held_by_caller is False

        # Once cloud recovers, reaper immediately reclaims the released entry.
        client.slow_stop_ids.clear()
        await mgr.reap_once()
        assert lease.lease_id not in mgr.store.pending_reclaim
    finally:
        client.slow_stop_ids.clear()
        await mgr.shutdown()


async def test_shutdown_wakes_prewarm_waiter_without_starting_new_session(
    tmp_path: Path,
) -> None:
    """Prewarm waiter woken by shutdown fails fast and never calls start_session."""
    client = ControllableClient()
    client.start_entered = asyncio.Event()
    client.start_gate = asyncio.Event()
    start_calls = 0
    orig_start = client.start_session

    async def _counting_start(
        name: str, session_timeout: int = 900, *, timeout_s: float | None = None
    ) -> CloudSessionInfo:
        nonlocal start_calls
        start_calls += 1
        return await orig_start(name, session_timeout, timeout_s=timeout_s)

    client.start_session = _counting_start  # type: ignore[method-assign]
    mgr = AgentArtsSessionManager(
        client_factory=lambda _c: client,
        reaper_interval_s=0,
        shutdown_timeout_s=2.0,
        temp_root=tmp_path,
    )
    await mgr.start(_cfg(prewarm_count=1, max_sessions=1))
    try:
        await asyncio.wait_for(client.start_entered.wait(), timeout=2.0)
        assert start_calls == 1

        # Acquire blocks on prewarm_done_events because quota (1) is held by prewarm.
        waiter_task = asyncio.create_task(
            mgr.acquire(RuntimeResourceScope(owner_scope="w1", slot_key="w1"))
        )
        await asyncio.sleep(0.05)
        assert not waiter_task.done()

        await mgr.shutdown()
        with pytest.raises(RuntimeResourceNonRetryableError, match="shutting down"):
            await asyncio.wait_for(waiter_task, timeout=2.0)
        assert start_calls == 1
    finally:
        client.start_gate.set()
        await mgr.shutdown()


async def test_shutdown_waits_for_sole_inflight_create_and_stops_it(
    tmp_path: Path,
) -> None:
    """Sole gated in-flight create with no other leases is stopped before exit."""
    client = ControllableClient()
    client.start_entered = asyncio.Event()
    client.start_gate = asyncio.Event()
    mgr = AgentArtsSessionManager(
        client_factory=lambda _c: client,
        reaper_interval_s=0,
        shutdown_timeout_s=5.0,
        temp_root=tmp_path,
    )
    await mgr.start(_cfg())
    try:
        acq_task = asyncio.create_task(
            mgr.acquire(RuntimeResourceScope(owner_scope="sole", slot_key="sole"))
        )
        await asyncio.wait_for(client.start_entered.wait(), timeout=2.0)

        shut_task = asyncio.create_task(mgr.shutdown())
        await asyncio.sleep(0.05)
        assert not shut_task.done()

        client.start_gate.set()
        with pytest.raises(RuntimeResourceNonRetryableError):
            await asyncio.wait_for(acq_task, timeout=2.0)
        await asyncio.wait_for(shut_task, timeout=3.0)

        assert len(client.stop_calls) == 1
        assert client.live == {}
        assert mgr.store.pending_reclaim == {}
    finally:
        client.start_gate.set()
        await mgr.shutdown()


async def test_shutdown_under_matching_host_wait_for_cleans_secrets_and_closes_client(
    tmp_path: Path,
) -> None:
    """Matching outer wait_for timeout still cleans cfg-*.json and closes client."""
    client = ControllableClient()
    shutdown_budget = 0.4
    mgr = AgentArtsSessionManager(
        client_factory=lambda _c: client,
        reaper_interval_s=0,
        shutdown_timeout_s=shutdown_budget,
        temp_root=tmp_path,
    )
    await mgr.start(_cfg())
    lease = await mgr.acquire(RuntimeResourceScope(owner_scope="s1", slot_key="s1"))
    cfg_file = Path(lease.extra_args[1])
    proc_dir = mgr.temp_manager.process_dir
    assert cfg_file.exists()
    assert proc_dir is not None and proc_dir.exists()

    client.slow_stop_ids.add(lease.lease_id)
    client.slow_stop_delay_s = 30.0
    await asyncio.wait_for(mgr.shutdown(), timeout=shutdown_budget)

    assert not cfg_file.exists()
    assert not proc_dir.exists()
    assert client.closed is True
