from __future__ import annotations

import asyncio
import threading
from pathlib import Path

import pytest

from jiuwenswarm.server.runtime.agent_manager import AgentManager
from jiuwenswarm.server.runtime.agent_warm_pool import AgentWarmPool


class _FakeRootAgent:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.prepared: list[str] = []
        self.cleaned: list[str] = []

    async def prepare_session(self, *, session_id: str, **_kwargs) -> None:
        await asyncio.sleep(0)
        if self.fail:
            raise RuntimeError("prepare failed")
        self.prepared.append(session_id)

    async def cleanup_session_runtime(self, session_id: str) -> bool:
        self.cleaned.append(session_id)
        return True


class _ControlledRootAgent(_FakeRootAgent):
    def __init__(self) -> None:
        super().__init__()
        self.started: list[str] = []
        self.cancelled: list[str] = []
        self.gates: dict[str, asyncio.Event] = {}

    async def prepare_session(self, *, session_id: str, **_kwargs) -> None:
        gate = asyncio.Event()
        self.gates[session_id] = gate
        self.started.append(session_id)
        try:
            await gate.wait()
        except asyncio.CancelledError:
            self.cancelled.append(session_id)
            raise
        self.prepared.append(session_id)


class _SlowCleanupAgent(_ControlledRootAgent):
    def __init__(self, *, cleanup_fails: bool = False) -> None:
        super().__init__()
        self.cleanup_started = asyncio.Event()
        self.allow_cleanup = asyncio.Event()
        self.cleanup_fails = cleanup_fails

    async def cleanup_session_runtime(self, session_id: str) -> bool:
        self.cleanup_started.set()
        await self.allow_cleanup.wait()
        if self.cleanup_fails:
            raise RuntimeError("late cleanup failure")
        return await super().cleanup_session_runtime(session_id)


class _FakeManager:
    def __init__(self, agent: _FakeRootAgent) -> None:
        self.agent = agent
        self.pins = 0
        self.get_agent_calls: list[dict] = []

    async def get_agent(self, **kwargs):
        self.get_agent_calls.append(kwargs)
        return self.agent

    def pin_agent(self, _agent) -> None:
        self.pins += 1

    def unpin_agent(self, _agent) -> None:
        self.pins -= 1


async def _wait_until(predicate, *, attempts: int = 100) -> None:
    for _ in range(attempts):
        if predicate():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("condition did not become true")


@pytest.mark.asyncio
async def test_persist_session_is_create_identity_but_not_warm_key() -> None:
    class WarmPool:
        def __init__(self):
            self.claim_calls = 0

        @staticmethod
        def make_key(**kwargs):
            return AgentWarmPool.make_key(**kwargs)

        async def claim(self, _key):
            self.claim_calls += 1
            return object()

    warm_pool = WarmPool()
    manager = object.__new__(AgentManager)
    manager.warm_pool = warm_pool
    manager._session_create_token_lock = asyncio.Lock()
    manager._session_create_tokens = {}
    manager._session_create_tokens_max = 8192
    params = {
        "channel_id": "web",
        "project_id": "default",
        "project_dir": "",
        "work_mode": "work",
        "is_swarm": False,
        "create_token": "stable-token",
    }

    first = await manager.claim_prewarmed_session(**params, persist_session=True)
    second = await manager.claim_prewarmed_session(**params, persist_session=True, prewarm_eligible=False)

    assert first is second
    assert warm_pool.claim_calls == 1
    with pytest.raises(ValueError, match="different session parameters"):
        await manager.claim_prewarmed_session(**params, persist_session=False)
    assert warm_pool.claim_calls == 1

    role_params = {**params, "create_token": "role-token", "execution_profile": "app_role",
                   "role_instructions": "fisherman"}
    await manager.claim_prewarmed_session(**role_params)
    with pytest.raises(ValueError, match="different session parameters"):
        await manager.claim_prewarmed_session(**{**role_params, "role_instructions": "researcher"})


@pytest.fixture
def isolated_pool(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.agent_warm_pool.get_agent_sessions_dir",
        lambda: tmp_path,
    )
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.agent_warm_pool.project_store.list_projects",
        lambda **_kwargs: [],
    )

    def factory(agent: _FakeRootAgent, *, max_ready_slots: int = 1) -> AgentWarmPool:
        # Prewarming is off by default; stay explicit so a developer environment
        # that opts in cannot silently turn these cases into no-ops.
        return AgentWarmPool(_FakeManager(agent), max_concurrency=4, enabled=True, max_ready_slots=max_ready_slots)

    yield factory


def test_prewarm_is_disabled_unless_the_environment_opts_in(
    monkeypatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.agent_warm_pool.get_agent_sessions_dir",
        lambda: tmp_path,
    )

    def build() -> AgentWarmPool:
        return AgentWarmPool(_FakeManager(_FakeRootAgent()))

    monkeypatch.delenv("JIUWENSWARM_AGENT_PREWARM", raising=False)
    assert build()._enabled is False

    monkeypatch.setenv("JIUWENSWARM_AGENT_PREWARM", " OFF ")
    assert build()._enabled is False

    monkeypatch.setenv("JIUWENSWARM_AGENT_PREWARM", "1")
    assert build()._enabled is True


@pytest.mark.asyncio
async def test_default_web_work_slot_prepares_the_claimed_session(monkeypatch, tmp_path):
    monkeypatch.delenv("JIUWENSWARM_AGENT_PREWARM", raising=False)
    monkeypatch.setattr("jiuwenswarm.server.runtime.agent_warm_pool.get_agent_sessions_dir", lambda: tmp_path)
    from agent_gateway.common.work_mode import DEFAULT_PROJECT_ID_WORK

    class WorkspaceAgent(_FakeRootAgent):
        async def prepare_session(self, *, session_id, speculative_prewarm, **kwargs):
            assert speculative_prewarm is True
            workspace = tmp_path / session_id
            workspace.mkdir()
            (workspace / "scratch").write_text("prewarm", encoding="utf-8")
            await super().prepare_session(session_id=session_id, **kwargs)

    agent = WorkspaceAgent()
    agent.prepare_kernel = pytest.fail
    pool = AgentWarmPool(_FakeManager(agent), default_web_work=True)
    try:
        stats = await pool.sync(["web", "tui"], config={"model": "default"})
        assert stats["target"] == 1
        await _wait_until(lambda: bool(pool._slots))
        key = pool.make_key(channel_id="web", project_id=DEFAULT_PROJECT_ID_WORK,
                            project_dir=None, work_mode="work")
        claim = await pool.claim(key)
        assert claim.prewarm_hit
        assert claim.session_id == agent.prepared[0]
        assert not (tmp_path / claim.session_id / "metadata.json").exists()
        claimed_metadata = tmp_path / claim.session_id / "metadata.json"
        claimed_metadata.write_text('{"mode":"agent.work.normal"}', encoding="utf-8")
        pool.clear_marker(claim.session_id)
        await pool.wait_for_session(claim.session_id)
        code_key = pool.make_key(channel_id="web", project_id="other-project",
                                 project_dir=str(tmp_path), work_mode="code")
        assert (await pool.claim(code_key)).prewarm_status == "bypassed"
        # Resume the idle pump so the retired, unclaimed replacement has a workspace.
        await pool.begin_foreground()
        await pool.end_foreground()
        await _wait_until(lambda: len(agent.prepared) == 2 and bool(pool._slots))
        unclaimed = tmp_path / agent.prepared[1]
        assert unclaimed.is_dir()
    finally:
        await pool.close()
    assert not unclaimed.exists()
    assert claimed_metadata.is_file()
    monkeypatch.setenv("JIUWENSWARM_AGENT_PREWARM", "0")
    disabled = AgentWarmPool(_FakeManager(agent), default_web_work=True)
    try:
        assert (await disabled.sync(["web"], config={}))["target"] == 0
        assert (await disabled.claim(key)).prewarm_status == "bypassed"
    finally:
        await disabled.close()


@pytest.mark.asyncio
async def test_bypassed_foreground_waits_for_cleanup_within_timeout(monkeypatch, tmp_path):
    monkeypatch.delenv("JIUWENSWARM_AGENT_PREWARM", raising=False)
    monkeypatch.setattr("jiuwenswarm.server.runtime.agent_warm_pool.get_agent_sessions_dir", lambda: tmp_path)
    agent = _SlowCleanupAgent()
    pool = AgentWarmPool(_FakeManager(agent), default_web_work=True)
    try:
        await pool.sync(["web"], config={})
        await _wait_until(lambda: bool(agent.started))
        code_key = pool.make_key(channel_id="web", project_id="code-project",
                                 project_dir=str(tmp_path), work_mode="code")
        assert (await pool.claim(code_key)).prewarm_status == "bypassed"
        first = asyncio.create_task(pool.begin_foreground())
        await asyncio.wait_for(agent.cleanup_started.wait(), timeout=1)
        second = asyncio.create_task(pool.begin_foreground())
        await asyncio.sleep(0)
        assert not first.done() and not second.done()
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        agent.allow_cleanup.set()
        await asyncio.wait_for(second, timeout=1)
        assert agent.cleaned == agent.started
        assert pool._foreground_count == 1
        await pool.end_foreground()
        assert pool._foreground_count == 0
    finally:
        agent.allow_cleanup.set()
        await pool.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("cleanup_fails", [False, True])
async def test_foreground_can_proceed_while_cancelled_prewarm_cleanup_is_stuck(
    isolated_pool, monkeypatch, caplog, cleanup_fails: bool,
):
    monkeypatch.setattr("jiuwenswarm.server.runtime.agent_warm_pool._PREWARM_DRAIN_TIMEOUT_SECONDS", 0.01)
    agent = _SlowCleanupAgent(cleanup_fails=cleanup_fails)
    pool = isolated_pool(agent)
    try:
        await pool.sync(["web"], config={})
        await _wait_until(lambda: bool(agent.started))
        await asyncio.wait_for(pool.begin_foreground(), timeout=1)
        assert agent.cancelled and not agent.cleaned
        assert "Agent prewarm cleanup still pending" in caplog.text
        agent.allow_cleanup.set()
        await _wait_until(lambda: not pool._draining_preparations)
        failures = [record for record in caplog.records if "Agent prewarm cleanup failed" in record.message]
        if cleanup_fails:
            assert len(failures) == 1
            assert "RuntimeError: late cleanup failure" in caplog.text
        else:
            assert not failures
            assert sorted(agent.cleaned) == sorted(agent.cancelled)
        await pool.end_foreground()
    finally:
        agent.allow_cleanup.set()
        await pool.close()


@pytest.mark.asyncio
async def test_drain_timeout_still_waits_for_promoted_build(isolated_pool, monkeypatch, caplog):
    from agent_gateway.common.work_mode import DEFAULT_PROJECT_ID_CODE

    monkeypatch.setattr("jiuwenswarm.server.runtime.agent_warm_pool._PREWARM_DRAIN_TIMEOUT_SECONDS", 0.01)
    agent = _SlowCleanupAgent()
    pool = isolated_pool(agent, max_ready_slots=2)
    try:
        await pool.sync(["web"], config={})
        await _wait_until(lambda: bool(agent.started))
        key = pool.make_key(channel_id="web", project_id=DEFAULT_PROJECT_ID_CODE, project_dir=None, work_mode="code")
        claim = await pool.claim(key)
        assert claim.prewarm_status == "warming"
        foreground = asyncio.create_task(pool.begin_foreground())
        await _wait_until(lambda: "Agent prewarm cleanup still pending" in caplog.text)
        assert not foreground.done()
        await _wait_until(lambda: claim.session_id in agent.gates)
        agent.gates[claim.session_id].set()
        await asyncio.wait_for(foreground, timeout=1)
        assert agent.prepared == [claim.session_id]
        assert not agent.cleaned
        await pool.end_foreground()
    finally:
        agent.allow_cleanup.set()
        await pool.close()


@pytest.mark.asyncio
async def test_foreground_waits_for_promoted_preparation_without_cancelling_it(isolated_pool):
    from agent_gateway.common.work_mode import DEFAULT_PROJECT_ID_WORK

    agent = _ControlledRootAgent()
    pool = isolated_pool(agent)
    try:
        await pool.sync(["web"], config={})
        await _wait_until(lambda: bool(agent.started))
        key = pool.make_key(channel_id="web", project_id=DEFAULT_PROJECT_ID_WORK,
                            project_dir=None, work_mode="work")
        claim = await pool.claim(key)
        assert claim.prewarm_status == "warming"
        assert claim.session_id == agent.started[0]
        foreground = asyncio.create_task(pool.begin_foreground())
        await asyncio.sleep(0)
        assert not foreground.done()
        assert agent.cancelled == []
        agent.gates[claim.session_id].set()
        await asyncio.wait_for(foreground, timeout=1)
        await pool.wait_for_session(claim.session_id)
        assert agent.prepared == [claim.session_id]
        await pool.end_foreground()
    finally:
        await pool.close()


@pytest.mark.asyncio
async def test_preparation_cancelled_before_first_dispatch_can_replenish(isolated_pool):
    agent = _FakeRootAgent()
    pool = isolated_pool(agent)
    try:
        await pool.sync(["web"], config={})
        await pool.begin_foreground()
        assert agent.prepared == []
        await pool.end_foreground()
        await _wait_until(lambda: bool(pool._slots))
        assert len(agent.prepared) == 1
    finally:
        await pool.close()


@pytest.mark.asyncio
async def test_explicit_prewarm_keeps_default_web_slot_kernel_only(monkeypatch, tmp_path):
    monkeypatch.setenv("JIUWENSWARM_AGENT_PREWARM", "1")
    monkeypatch.setattr("jiuwenswarm.server.runtime.agent_warm_pool.get_agent_sessions_dir", lambda: tmp_path)
    monkeypatch.setattr("jiuwenswarm.server.runtime.agent_warm_pool.project_store.list_projects", lambda **_: [])
    from unittest.mock import AsyncMock

    agent = _FakeRootAgent()
    agent.prepare_kernel = AsyncMock()
    pool = AgentWarmPool(_FakeManager(agent), default_web_work=True)
    try:
        await pool.sync(["web"], config={})
        await _wait_until(lambda: bool(pool._slots))
        agent.prepare_kernel.assert_awaited_once_with(mode="agent")
        assert agent.prepared == []
    finally:
        await pool.close()


@pytest.mark.asyncio
async def test_full_pool_claims_prepared_work_code_and_normal(monkeypatch, tmp_path):
    from types import SimpleNamespace

    from agent_gateway.common.work_mode import (
        DEFAULT_PROJECT_ID_CODE,
        DEFAULT_PROJECT_ID_WORK,
    )

    monkeypatch.delenv("JIUWENSWARM_AGENT_PREWARM", raising=False)
    monkeypatch.setenv("JIUWENSWARM_NORMAL_PREWARM_CHANNEL", "bench")
    monkeypatch.setattr("jiuwenswarm.server.runtime.agent_warm_pool.get_agent_sessions_dir", lambda: tmp_path)
    project = SimpleNamespace(project_id="evaluation", project_dir=str(tmp_path), work_mode="code", hidden=False)
    monkeypatch.setattr("jiuwenswarm.server.runtime.agent_warm_pool.project_store.list_projects", lambda **_: [project])

    agent = _FakeRootAgent()
    agent.prepare_kernel = pytest.fail
    manager = _FakeManager(agent)
    pool = AgentWarmPool(manager, default_web_work=True, full_sessions=True,
                         max_ready_slots=3, background_cooldown_seconds=0)
    work = pool.make_key(channel_id="web", project_id=DEFAULT_PROJECT_ID_WORK, project_dir=None, work_mode="work")
    code = pool.make_key(channel_id="web", project_id=DEFAULT_PROJECT_ID_CODE, project_dir=None, work_mode="code")
    normal = pool.make_key(channel_id="bench", project_id=project.project_id, project_dir=project.project_dir,
                           work_mode="code", mode="normal")
    projectless = pool.make_key(channel_id="bench", project_id="", project_dir=None, work_mode="work", mode="normal")

    try:
        await pool.sync(["web"], config={})
        await _wait_until(lambda: len(pool._slots) == 3)
        claims = [await pool.claim(key) for key in (work, code, normal)]
        assert all(claim.prewarm_hit for claim in claims)
        assert [claim.session_id for claim in claims] == agent.prepared[:3]
        assert [call["mode"] for call in manager.get_agent_calls[:3]] == ["agent", "code", "normal"]
        assert [call["sub_mode"] for call in manager.get_agent_calls[:3]] == [None, "normal", None]
        assert (await pool.claim(projectless)).prewarm_status == "bypassed"
        await _wait_until(lambda: len(pool._slots) == 3)
        assert pool._slots[normal].session_id != claims[-1].session_id
    finally:
        await pool.close()


@pytest.mark.asyncio
async def test_disabled_pool_never_warms_and_always_bypasses(
    monkeypatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.agent_warm_pool.get_agent_sessions_dir",
        lambda: tmp_path,
    )
    monkeypatch.setenv("JIUWENSWARM_AGENT_PREWARM", "0")
    agent = _FakeRootAgent()
    pool = AgentWarmPool(_FakeManager(agent))

    stats = await pool.sync(["web"], config={"model": "a"})
    assert stats == {"target": 0, "ready": 0, "warming": 0, "failed": 0, "stale": 0}

    key = pool.make_key(
        channel_id="web",
        project_id="default",
        project_dir="",
        work_mode="work",
    )
    claim = await pool.claim(key)
    assert claim.prewarm_hit is False
    assert claim.prewarm_status == "bypassed"
    assert claim.session_id.startswith("web_")
    assert not pool._slots
    assert not pool._tasks
    assert agent.prepared == []
    await pool.wait_for_session(claim.session_id)
    await pool.close()


def test_warm_key_normalizes_project_directory(tmp_path: Path) -> None:
    key = AgentWarmPool.make_key(
        channel_id=" web ",
        project_id="project-a",
        project_dir=str(tmp_path / ".." / tmp_path.name),
        work_mode="CODE",
    )
    assert key.channel_id == "web"
    assert key.project_dir == str(tmp_path.resolve()).lower()
    assert key.agent_mode == "code"
    assert key.agent_sub_mode == "normal"


def test_new_session_id_preserves_channel_id(monkeypatch) -> None:
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.agent_warm_pool.time.time",
        lambda: 1_787_629_558.0,
    )
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.agent_warm_pool.secrets.token_hex",
        lambda _size: "123456789abc",
    )
    channel_id = (
        "bench_20260901T101256Z_0037_"
        "scikit-learn__scikit-learn-12973"
    )

    session_id = AgentWarmPool._new_session_id(channel_id)

    assert session_id == (
        f"{channel_id}_{int(1_787_629_558.0 * 1000):x}_123456789abc"
    )


@pytest.mark.asyncio
async def test_code_prewarm_uses_same_manager_cache_identity_as_code_chat(
    isolated_pool,
) -> None:
    pool = isolated_pool(_FakeRootAgent())
    key = pool.make_key(
        channel_id="web",
        project_id="project-code",
        project_dir="/tmp/code-project",
        work_mode="code",
    )

    claim = await pool.claim(key)
    await pool.wait_for_session(claim.session_id)

    assert pool._manager.get_agent_calls == [
        {
            "channel_id": "web",
            "mode": "code",
            "project_dir": key.project_dir,
            "sub_mode": "normal",
        }
    ]
    await pool.end_foreground()
    await pool.close()


@pytest.mark.asyncio
async def test_pool_keeps_one_ready_slot_total_and_claim_is_atomic(isolated_pool) -> None:
    agent = _FakeRootAgent()
    pool = isolated_pool(agent)
    stats = await pool.sync(["web"], config={"model": "a"})
    assert stats["target"] == 2
    await _wait_until(lambda: len(pool._slots) == 1)

    work_key = pool.make_key(
        channel_id="web",
        project_id="default",
        project_dir="",
        work_mode="work",
    )
    claims = await asyncio.gather(pool.claim(work_key), pool.claim(work_key))
    assert len({claim.session_id for claim in claims}) == 2
    assert sum(claim.prewarm_hit for claim in claims) == 1
    assert {claim.prewarm_status for claim in claims} == {"ready", "warming"}
    await pool.end_foreground()
    await _wait_until(lambda: work_key in pool._slots)
    assert len([key for key in pool._slots if key == work_key]) == 1
    assert len(pool._slots) == 1
    await pool.close()


@pytest.mark.asyncio
async def test_sync_filters_non_user_protocol_channels(isolated_pool) -> None:
    pool = isolated_pool(_FakeRootAgent())
    stats = await pool.sync(["web", "acp", "a2a"], config={"model": "a"})
    assert stats["target"] == 2
    assert pool._enabled_channels == {"web"}
    await pool.close()


@pytest.mark.asyncio
async def test_foreground_bypasses_background_and_pauses_lazy_dispatch(
    monkeypatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.agent_warm_pool.get_agent_sessions_dir",
        lambda: tmp_path,
    )
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.agent_warm_pool.project_store.list_projects",
        lambda **_kwargs: [],
    )
    agent = _ControlledRootAgent()
    pool = AgentWarmPool(_FakeManager(agent), max_concurrency=1, enabled=True)
    await pool.sync(["web"], config={"model": "a"})
    await _wait_until(lambda: len(agent.started) == 1)
    assert len(pool._tasks) == 1
    assert len(pool._pending) == 1

    await pool.begin_foreground()
    key = pool.make_key(
        channel_id="web",
        project_id="default",
        project_dir="",
        work_mode="work",
    )
    claim = await pool.claim(key)
    assert claim.prewarm_hit is False
    await _wait_until(lambda: len(agent.started) == 2)

    background_id, foreground_id = agent.started
    await _wait_until(lambda: background_id in agent.cancelled)
    assert len(agent.started) == 2

    agent.gates[foreground_id].set()
    await pool.wait_for_session(foreground_id)
    assert len(agent.started) == 2

    await pool.end_foreground()
    await _wait_until(lambda: len(agent.started) == 3)
    for gate in agent.gates.values():
        gate.set()
    await pool.close()


@pytest.mark.asyncio
async def test_claim_promotes_matching_background_task_without_duplicate_prepare(
    monkeypatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.agent_warm_pool.get_agent_sessions_dir",
        lambda: tmp_path,
    )
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.agent_warm_pool.project_store.list_projects",
        lambda **_kwargs: [],
    )
    agent = _ControlledRootAgent()
    pool = AgentWarmPool(_FakeManager(agent), max_concurrency=1, enabled=True)
    await pool.sync(["web"], config={"model": "a"})
    await _wait_until(lambda: len(agent.started) == 1)
    background_id = agent.started[0]
    key = pool.make_key(
        channel_id="web",
        project_id="default",
        project_dir="",
        work_mode="work",
    )

    claim = await pool.claim(key)

    assert claim.session_id == background_id
    assert claim.prewarm_hit is False
    assert claim.prewarm_status == "warming"
    assert len(agent.started) == 1
    agent.gates[background_id].set()
    await pool.wait_for_session(background_id)
    assert len(agent.started) == 1
    await pool.close()


@pytest.mark.asyncio
async def test_config_revision_replaces_unclaimed_slots(isolated_pool) -> None:
    agent = _FakeRootAgent()
    pool = isolated_pool(agent)
    await pool.sync(["web"], config={"model": "old"})
    await _wait_until(lambda: len(pool._slots) == 1)
    old_ids = {slot.session_id for slot in pool._slots.values()}

    await pool.sync(["web"], config={"model": "new"})
    await _wait_until(
        lambda: len(pool._slots) == 1
        and not old_ids.intersection(slot.session_id for slot in pool._slots.values())
    )
    assert old_ids.issubset(set(agent.cleaned))
    await pool.close()


@pytest.mark.asyncio
async def test_slow_older_sync_cannot_overwrite_newer_revision(
    isolated_pool, monkeypatch
) -> None:
    pool = isolated_pool(_FakeRootAgent())
    original_desired_keys = pool._desired_keys
    first_started = threading.Event()
    release_first = threading.Event()
    call_count = 0
    call_lock = threading.Lock()

    def _controlled_desired_keys(channels):
        nonlocal call_count
        with call_lock:
            call_count += 1
            call_number = call_count
        if call_number == 1:
            first_started.set()
            assert release_first.wait(timeout=5)
        return original_desired_keys(channels)

    monkeypatch.setattr(pool, "_desired_keys", _controlled_desired_keys)
    older = asyncio.create_task(pool.sync(["web"], config={"model": "old"}))
    await asyncio.wait_for(asyncio.to_thread(first_started.wait), timeout=1)
    await pool.sync(["web"], config={"model": "new"})
    release_first.set()
    await older

    assert pool._revision.config_fingerprint == pool.config_fingerprint(
        {"model": "new"}
    )
    await pool.close()


@pytest.mark.asyncio
async def test_failed_prepare_never_becomes_ready(isolated_pool) -> None:
    pool = isolated_pool(_FakeRootAgent(fail=True))
    await pool.sync(["web"], config={"model": "broken"})
    await _wait_until(lambda: not pool._tasks)
    stats = await pool.stats()
    assert stats["ready"] == 0
    assert stats["failed"] == 1
    assert stats["warming"] == 1
    await pool.close()


@pytest.mark.asyncio
async def test_claim_marker_survives_until_metadata_activation(isolated_pool) -> None:
    pool = isolated_pool(_FakeRootAgent())
    await pool.sync(["web"], config={"model": "ready"})
    await _wait_until(lambda: len(pool._slots) == 1)
    key = pool.make_key(
        channel_id="web",
        project_id="default",
        project_dir="",
        work_mode="work",
    )

    claim = await pool.claim(key)
    marker = pool._marker_path(claim.session_id)
    assert claim.prewarm_hit is True
    assert marker.is_file()

    pool.clear_marker(claim.session_id)
    assert not marker.exists()
    await pool.close()


def test_new_boot_cleans_only_metadata_less_marked_workspace(
    isolated_pool, tmp_path: Path
) -> None:
    old_pool = isolated_pool(_FakeRootAgent())
    key = old_pool.make_key(
        channel_id="web",
        project_id="default",
        project_dir="",
        work_mode="work",
    )
    stale_id = "web_stale"
    persisted_id = "web_persisted"
    for session_id in (stale_id, persisted_id):
        (tmp_path / session_id).mkdir()
        old_pool._write_marker(session_id, key)
    (tmp_path / persisted_id / "metadata.json").write_text("{}", encoding="utf-8")

    isolated_pool(_FakeRootAgent())

    assert not (tmp_path / stale_id).exists()
    assert (tmp_path / persisted_id / "metadata.json").is_file()


@pytest.mark.asyncio
async def test_ready_claim_replenishes_even_without_a_followup_chat(isolated_pool):
    pool = isolated_pool(_FakeRootAgent())
    try:
        await pool.sync(["web"], config={"model": "a"})
        await _wait_until(lambda: bool(pool._slots))
        key = next(iter(pool._slots))
        claim = await pool.claim(key)
        assert claim.prewarm_hit
        await _wait_until(lambda: key in pool._slots)
        assert pool._slots[key].session_id != claim.session_id
    finally:
        await pool.close()
