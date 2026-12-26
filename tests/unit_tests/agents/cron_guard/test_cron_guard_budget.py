# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Unit tests for the cron runaway guard (issue #5018)."""

from __future__ import annotations

import os
import sqlite3
import time

import pytest

from jiuwenswarm.common.cron_guard import config as cfg_mod
from jiuwenswarm.common.cron_guard.identity import (
    CronRunContext,
    RunBudget,
    RunRegistry,
    current_cron_run,
)
from jiuwenswarm.common.cron_guard.ledger import (
    STATE_FAILED,
    STATE_FINISHED,
    STATE_ORPHANED,
    STATE_RUNNING,
    STATE_TRIPPED,
    CronRunLedger,
)


# ---------------------------------------------------------------- fixtures

@pytest.fixture
def cron_ctx(tmp_path, monkeypatch):
    """An enabled-guard, trusted cron run context bound via ContextVar."""
    monkeypatch.setenv("JIUWENSWARM_CRON_RUN_SECRET", "test-secret")
    ctx = CronRunContext(
        run_id="run-1",
        job_id="job-1",
        sid="sid-1",
        trusted=True,
        max_iterations=30,
        base_timeout_seconds=3600,
        deadline_soft=time.monotonic() + 3000,
        deadline_hard=time.monotonic() + 3400,
        budget=RunBudget(run_id="run-1", max_iterations=30),
    )
    token = current_cron_run.set(ctx)
    yield ctx
    current_cron_run.reset(token)


@pytest.fixture
def guard_enabled(monkeypatch):
    """Force get_cron_guard_config to return enabled defaults."""
    import copy

    base = copy.deepcopy(cfg_mod.DEFAULTS)
    base["enabled"] = True
    monkeypatch.setattr(cfg_mod, "get_cron_guard_config", lambda: base)
    # sleep_guard imports the function lazily from the module — patch there too.
    return base


@pytest.fixture
def guard_config(guard_enabled):
    """Mutable enabled config for per-test tweaks."""
    return guard_enabled



def _sdk_session(sid: str):
    """真 SDK Session（uv.lock 388467b6）只给 get_session_id()，没有 session_id 属性。"""

    class _Session:
        def get_session_id(self) -> str:
            return sid

    return _Session()


def test_budget_thread_safety():
    import threading

    b = RunBudget(run_id="r")
    threads = [
        threading.Thread(target=lambda: [b.add_model_call() for _ in range(100)])
        for _ in range(8)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert b.model_calls == 800


def test_budget_iteration_exceeded():
    b = RunBudget(run_id="r", max_iterations=3)
    assert not b.iterations_exceeded()
    for _ in range(3):
        b.add_model_call()
    assert not b.iterations_exceeded()
    b.add_model_call()
    assert b.iterations_exceeded()


@pytest.mark.skipif(
    not os.path.exists("/proc/self/stat"),
    reason="僵尸进程判定读 /proc/<pid>/stat：非 Linux 平台无法区分僵尸与存活，"
    "该用例的进程组回收契约由 Linux CI 覆盖",
)
def test_reap_kills_registered_process():
    import subprocess

    proc = subprocess.Popen(["sleep", "300"])
    reg = RunRegistry()
    reg.register_proc("r1", proc.pid)
    ok = reg.reap("r1", kill_grace_seconds=2)
    assert ok is True
    proc.wait(timeout=5)
    assert proc.returncode != 0 or proc.poll() is not None


def test_reap_no_procs_returns_true():
    reg = RunRegistry()
    assert reg.reap("nothing", kill_grace_seconds=0.1) is True


# ---------------------------------------------------------------- ledger state machine


def test_ledger_lifecycle(tmp_path):
    led = CronRunLedger(tmp_path / "ledger.db")
    led.start_run("r1", "j1", "s1")
    row = led.lookup_run("r1")
    assert row["state"] == STATE_RUNNING
    led.update_budget("r1", {"shell_seconds": 1.5, "sleep_seconds": 10, "sleep_calls": 2, "model_calls": 5})
    row = led.lookup_run("r1")
    assert row["sleep_calls"] == 2
    led.finish_run("r1", STATE_FINISHED, snapshot={"model_calls": 6})
    row = led.lookup_run("r1")
    assert row["state"] == STATE_FINISHED
    assert row["model_calls"] == 6


def test_ledger_orphans(tmp_path):
    import sqlite3

    from jiuwenswarm.common.cron_guard import ledger as ledger_mod

    led = CronRunLedger(tmp_path / "ledger.db")
    led.start_run("r1", "j1", "s1")
    led.start_run("r2", "j2", "s2")
    led.finish_run("r1", STATE_FINISHED)
    # SF-4 semantics: only rows left ``running`` by a *previous* process
    # (started before this process imported the module) are orphans.
    # Backdate from ``_PROCESS_START`` so a worker that imported this
    # module during collection still treats the row as a previous-process leftover.
    conn = sqlite3.connect(tmp_path / "ledger.db")
    conn.execute(
        "UPDATE cron_runs SET started_at = ? WHERE run_id = 'r2'",
        (ledger_mod._PROCESS_START - 3600,),
    )
    conn.commit()
    conn.close()
    n = led.mark_orphans()
    assert n == 1
    assert led.lookup_run("r2")["state"] == STATE_ORPHANED
    assert led.lookup_run("r1")["state"] == STATE_FINISHED
    # idempotent: no more previous-process running rows
    assert led.mark_orphans() == 0


def test_ledger_latest_for_sid_excludes_run(tmp_path):
    led = CronRunLedger(tmp_path / "ledger.db")
    led.start_run("r1", "j", "s")
    led.finish_run("r1", STATE_TRIPPED, trip_reason="deadline_exceeded")
    prior = led.latest_for_sid("s", exclude_run_id="r2")
    assert prior is not None
    assert prior["run_id"] == "r1"
    assert prior["trip_reason"] == "deadline_exceeded"
    assert led.latest_for_sid("s", exclude_run_id="r1") is None


def test_ledger_degraded_does_not_raise(tmp_path):
    # 用「父路径是普通文件」制造建不出来的目录：chmod 0o500 在 root 下不生效，
    # 在 Windows 上也挡不住写，只有 NotADirectoryError 是跨平台稳定的。
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("x", encoding="utf-8")
    led = CronRunLedger(blocker / "deep" / "ledger.db")
    led.start_run("r1", "j", "s")  # must not raise
    assert led.degraded is True
    assert led.lookup_run("r1") is None


# ---------------------------------------------------------------- checkpoint quarantine

def _make_checkpoint_db(path, sid, keys=None):
    conn = sqlite3.connect(str(path))
    conn.execute('CREATE TABLE kv_store ("key" VARCHAR(255) PRIMARY KEY, value VARCHAR(4096))')
    keys = keys or {
        f"{sid}:agent:jiuwenswarm:agent_state_blobs": "BLOB1",
        f"{sid}:agent:jiuwenswarm:agent_state_blobs_dump_type": "pickle",
    }
    conn.executemany("INSERT INTO kv_store VALUES (?, ?)", list(keys.items()))
    conn.commit()
    conn.close()


def _db_keys(path):
    conn = sqlite3.connect(str(path))
    try:
        return {row[0] for row in conn.execute("SELECT key FROM kv_store")}
    finally:
        conn.close()


@pytest.mark.asyncio
async def test_budget_rail_iteration_cap(guard_enabled, cron_ctx):
    from jiuwenswarm.common.cron_guard.budget_rail import (
        CronBudgetRail,
        CronBudgetExceeded,
    )

    rail = CronBudgetRail()
    cron_ctx.max_iterations = 2
    cron_ctx.budget.max_iterations = 2

    class FakeCtx:
        session = _sdk_session("sid-1")
        def request_force_finish(self, result):
            raise RuntimeError("not consumable here")

    fake = FakeCtx()
    await rail.before_model_call(fake)  # call 1
    await rail.before_model_call(fake)  # call 2
    with pytest.raises(CronBudgetExceeded):
        await rail.before_model_call(fake)  # call 3 > 2


@pytest.mark.asyncio
async def test_budget_rail_force_finish_consumed(guard_enabled, cron_ctx):
    from jiuwenswarm.common.cron_guard.budget_rail import CronBudgetRail

    rail = CronBudgetRail()
    cron_ctx.max_iterations = 1
    cron_ctx.budget.max_iterations = 1
    finished = {}

    class FakeCtx:
        session = _sdk_session("sid-1")
        def request_force_finish(self, result):
            finished["result"] = result

    await rail.before_model_call(FakeCtx())  # call 1 ok
    await rail.before_model_call(FakeCtx())  # over → force finish requested, no raise
    result = finished.get("result", {})
    # review root 200900676: repo-wide force-finish contract is
    # output/result_type (jiuwenswarm/runtime/iteration_limit.py); a
    # "content" key is not projected by the engine → empty final answer.
    assert "output" in result
    assert result.get("result_type") == "answer"
    assert result.get("code") == "CRON_BUDGET_EXCEEDED"
    assert "[cron_guard]" in result["output"]


@pytest.mark.asyncio
async def test_budget_rail_iteration_cap_force_finish_idempotent(guard_enabled, cron_ctx):
    """Review root 200900675: once the iteration cap consumed a force finish,
    later over-limit model calls must not re-inject the finish request (same
    idempotent semantics as the soft-deadline branch)."""
    from jiuwenswarm.common.cron_guard.budget_rail import CronBudgetRail

    rail = CronBudgetRail()
    cron_ctx.max_iterations = 1
    cron_ctx.budget.max_iterations = 1
    calls = []

    class FakeCtx:
        session = _sdk_session("sid-1")

        def request_force_finish(self, result):
            calls.append(result)

    await rail.before_model_call(FakeCtx())  # call 1: within budget
    assert calls == []
    await rail.before_model_call(FakeCtx())  # call 2: over → force finish
    assert cron_ctx.force_finish_requested is True
    assert len(calls) == 1
    await rail.before_model_call(FakeCtx())  # call 3: idempotent — no re-inject
    await rail.before_model_call(FakeCtx())  # call 4: still no re-inject
    assert len(calls) == 1, (
        "repeated over-limit calls must not re-request force finish"
    )


@pytest.mark.asyncio
async def test_budget_rail_interactive_noop(guard_enabled):
    from jiuwenswarm.common.cron_guard.budget_rail import CronBudgetRail

    rail = CronBudgetRail()
    calls = []

    class FakeCtx:
        session = _sdk_session("interactive-sid")
        def request_force_finish(self, result):
            calls.append(result)

    for _ in range(100):
        await rail.before_model_call(FakeCtx())
    assert calls == []


@pytest.mark.asyncio
async def test_budget_rail_soft_deadline(guard_enabled, cron_ctx):
    from jiuwenswarm.common.cron_guard.budget_rail import CronBudgetRail

    rail = CronBudgetRail()
    cron_ctx.soft_deadline_reached = True
    finished = {}

    class FakeCtx:
        session = _sdk_session("sid-1")
        def request_force_finish(self, result):
            finished["ok"] = True

    await rail.before_model_call(FakeCtx())
    assert finished.get("ok") is True


@pytest.mark.asyncio
async def test_budget_rail_contextvar_cross_session_noop(guard_enabled):
    """Leak regression #2 (PR 10210 CI UT, 242-failure permission cluster):
    a cron context leaked into a reused worker ContextVar must not govern a
    request whose session id differs; only the run's own session is governed.
    """
    from jiuwenswarm.common.cron_guard.budget_rail import CronBudgetRail

    leaked = CronRunContext(
        run_id="leak-run-2",
        job_id="job-leak-2",
        sid="cron-session",
        trusted=True,
        max_iterations=1,
        base_timeout_seconds=3600,
        deadline_soft=time.monotonic() + 3000,
        deadline_hard=time.monotonic() + 3400,
        budget=RunBudget(run_id="leak-run-2", max_iterations=1),
    )
    token = current_cron_run.set(leaked)
    try:
        rail = CronBudgetRail()
        calls = []

        class ForeignCtx:
            session = _sdk_session("web-session")

            def request_force_finish(self, result):
                calls.append(result)

        class OwnCtx:
            session = _sdk_session("cron-session")

            def request_force_finish(self, result):
                calls.append(result)

        foreign = ForeignCtx()
        for _ in range(5):
            await rail.before_model_call(foreign)
        assert calls == []
        assert leaked.budget.model_calls == 0

        own = OwnCtx()
        for _ in range(3):
            await rail.before_model_call(own)
        assert leaked.budget.model_calls == 3
        assert calls, "own-session run must still be governed"
    finally:
        current_cron_run.reset(token)


@pytest.mark.asyncio
async def test_budget_rail_ignores_registry_only_registration(guard_enabled):
    """Leak regression (PR 10210 CI UT): a cron run present in the process
    registry but NOT bound via ContextVar must never govern the same session's
    interactive requests.  Registrations can outlive their entry generator
    (abandoned/cancelled stream skips cron_guard_end), and a later interactive
    run that reuses the session id must stay untouched (design §3.1).
    """
    from jiuwenswarm.common.cron_guard.budget_rail import CronBudgetRail
    from jiuwenswarm.common.cron_guard.identity import get_run_registry

    leaked = CronRunContext(
        run_id="leak-run",
        job_id="job-leak",
        sid="session-1",
        trusted=True,
        max_iterations=1,
        base_timeout_seconds=3600,
        deadline_soft=time.monotonic() + 3000,
        deadline_hard=time.monotonic() + 3400,
        budget=RunBudget(run_id="leak-run", max_iterations=1),
    )
    reg = get_run_registry()
    reg.register(leaked)
    try:
        rail = CronBudgetRail()
        calls = []

        class FakeCtx:
            session = _sdk_session("session-1")

            def request_force_finish(self, result):
                calls.append(result)

        for _ in range(5):
            await rail.before_model_call(FakeCtx())
        assert calls == []
        assert leaked.budget.model_calls == 0
        assert not leaked.force_finish_requested
    finally:
        reg.unregister("leak-run")


@pytest.mark.asyncio
async def test_budget_rail_tool_wait_force_finish_idempotent(guard_enabled, cron_ctx):
    """atomgit 2026-11-18：tool_wait 超限分支补 force_finish 幂等守卫——
    与迭代/软截止分支同判据，finish 已消费后不得重复注入。修复前：每次
    before_model_call 重复注入 finish＝红。"""
    from jiuwenswarm.common.cron_guard.budget_rail import CronBudgetRail

    rail = CronBudgetRail()
    cron_ctx.budget.tool_wait_exceeded = lambda: True
    calls = []

    class FakeCtx:
        session = _sdk_session("sid-1")

        def request_force_finish(self, result):
            calls.append(result)

    await rail.before_model_call(FakeCtx())  # 1st: exceeded -> force finish
    assert cron_ctx.force_finish_requested is True
    assert len(calls) == 1
    await rail.before_model_call(FakeCtx())  # already consumed -> idempotent
    await rail.before_model_call(FakeCtx())
    assert len(calls) == 1, "tool_wait overrun must not re-request force finish"


def test_ledger_finish_fallback_insert_missing_start(tmp_path):
    """finish_run for a run_id whose start row is missing must still land the
    terminal row (the fallback INSERT bound 5 params against 6 placeholders
    and silently lost the write)."""
    led = CronRunLedger(tmp_path / "ledger.db")
    led.finish_run("rFB", STATE_FAILED, trip_reason="producer_error", reaped=True)
    row = led.lookup_run("rFB")
    assert row is not None
    assert row["state"] == STATE_FAILED
    assert row["trip_reason"] == "producer_error"
    assert row["reaped"] == 1
    assert row["started_at"] > 0
    assert row["ended_at"] >= row["started_at"]


def test_lazy_facade_resolves_package_root_names():
    """AIReview 10209 id=200915741：门面 __getattr__ 的 import_module 必须带
    包全名前缀（裸名会被当顶层模块导入，__all__ 经门面 100% 失败）。锁定
    package 根名解析契约：config/identity/ledger 三面全部经门面可达。"""
    import importlib
    pkg = importlib.import_module("jiuwenswarm.common.cron_guard")
    assert pkg.get_cron_guard_config is not None
    assert pkg.CronRunContext is not None
    assert pkg.CronRunLedger is not None
    assert pkg.clamp_deadlines is not None
    assert pkg.current_cron_run is not None
    assert pkg.STATE_RUNNING == "running"


def test_lazy_facade_missing_module_raises_attribute_error(monkeypatch):
    """Review root 200900677: when a split PR has not landed its submodule
    yet, the facade must raise AttributeError (the getattr protocol) instead
    of ModuleNotFoundError, so hasattr()/default probing stays fail-open."""
    import importlib
    import sys

    pkg = sys.modules["jiuwenswarm.common.cron_guard"]
    real_import = importlib.import_module

    def fake_import(name, *args, **kwargs):
        if name.startswith("jiuwenswarm.common.cron_guard."):
            raise ModuleNotFoundError(f"No module named {name!r}")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(importlib, "import_module", fake_import)
    with pytest.raises(AttributeError):
        pkg.get_cron_guard_config  # noqa: B018 — attribute probe on purpose
    with pytest.raises(AttributeError):
        pkg.STATE_RUNNING  # noqa: B018
    # unknown names keep the plain AttributeError path
    with pytest.raises(AttributeError):
        pkg.definitely_not_there  # noqa: B018


# ── R6 检视整改回归（MF-2 / SF-4）─────────────────────────────────────


def test_default_ledger_path_shares_checkpoint_root(tmp_path, monkeypatch):
    """MF-2: ledger path resolves through the checkpointer's own chain."""
    from jiuwenswarm.common import paths as cw_paths
    from jiuwenswarm.common.cron_guard import ledger as ledger_mod

    # paths refactor: _workspace_base_dir moved utils -> paths
    monkeypatch.setattr(cw_paths, "_workspace_base_dir", tmp_path)
    path = ledger_mod.default_ledger_path()
    assert path == cw_paths.get_checkpoint_dir() / "cron_run_ledger.db"


def test_mark_orphans_spares_current_process_rows(tmp_path):
    """SF-4: rows started by this process are never orphaned."""
    import sqlite3 as _sqlite3

    from jiuwenswarm.common.cron_guard import ledger as ledger_mod

    db = tmp_path / "cron_run_ledger.db"
    led = ledger_mod.CronRunLedger(db)
    led.start_run("r-mine", "job-a", "sid-a")
    old_ts = ledger_mod._PROCESS_START - 3600
    conn = _sqlite3.connect(db)
    conn.execute(
        "INSERT INTO cron_runs (run_id, job_id, sid, state, started_at)"
        " VALUES ('r-old', 'job-b', 'sid-b', 'running', ?)",
        (old_ts,),
    )
    conn.commit()
    conn.close()

    assert led.mark_orphans() == 1
    assert led.lookup_run("r-old")["state"] == ledger_mod.STATE_ORPHANED
    assert led.lookup_run("r-mine")["state"] == ledger_mod.STATE_RUNNING


def test_resolve_cron_run_context_garbage_timeout_uses_default(guard_enabled):
    from jiuwenswarm.common.cron_guard.identity import resolve_cron_run_context

    ctx = resolve_cron_run_context(
        {"cron": {"run_id": "r1", "job_id": "j1", "timeout_seconds": "abc"}},
        session_id="sid-1",
    )
    # 脏 metadata 不许抛异常逃出请求入口，回默认 3600 继续按收紧方向生效。
    assert ctx is not None
    assert ctx.base_timeout_seconds == 3600.0
