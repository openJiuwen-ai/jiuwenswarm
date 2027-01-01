# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Unit tests for the cron runaway guard (issue #5018)."""

from __future__ import annotations

import time
from types import SimpleNamespace

import pytest

# 本单是三单拆分里的第三单，地基（config/identity/ledger，!12159）与检查点隔离
# （!12160）合入前，cron_guard 包不完整，收尾阶段抛 ImportError 会把整份报告带红。
# 缺包时整文件跳过，三单按序合入后自动恢复执行。
pytest.importorskip("jiuwenswarm.common.cron_guard.config", reason="needs !12159")
pytest.importorskip("jiuwenswarm.common.cron_guard.checkpoint_guard", reason="needs !12160")

from jiuwenswarm.common.cron_guard import config as cfg_mod
from jiuwenswarm.common.cron_guard.identity import (
    CronRunContext,
    RunBudget,
    current_cron_run,
    sign_run_token,
)
from jiuwenswarm.common.cron_guard.ledger import (
    STATE_FAILED,
    STATE_FINISHED,
    STATE_RUNNING,
    STATE_TRIPPED,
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


def test_watchdog_begin_interactive_none(monkeypatch):
    import copy
    base = copy.deepcopy(cfg_mod.DEFAULTS)
    base["enabled"] = True
    monkeypatch.setattr(cfg_mod, "get_cron_guard_config", lambda: base)
    from jiuwenswarm.common.cron_guard import watchdog as wd

    monkeypatch.setattr(wd, "_orphans_marked", True)
    req = SimpleNamespace(metadata={}, params={})
    ctx, token, timer = wd.cron_guard_begin(req, "sid-x")
    assert ctx is None and token is None and timer is None
    wd.cron_guard_end(None, None, None)  # no-op, no raise


def test_watchdog_begin_end_lifecycle(tmp_path, monkeypatch):
    import copy
    base = copy.deepcopy(cfg_mod.DEFAULTS)
    base["enabled"] = True
    base["budget_ledger"]["path"] = str(tmp_path / "ledger.db")
    monkeypatch.setattr(cfg_mod, "get_cron_guard_config", lambda: base)
    monkeypatch.setenv("JIUWENSWARM_CRON_RUN_SECRET", "sec")
    from jiuwenswarm.common.cron_guard import watchdog as wd
    from jiuwenswarm.common.cron_guard import ledger as led_mod

    led_mod.reset_run_ledger()
    try:
        monkeypatch.setattr(wd, "_orphans_marked", True)
        tok = sign_run_token("rW", "jW", "sW", b"sec")
        req = SimpleNamespace(
            metadata={"cron": {"job_id": "jW", "run_id": "rW", "run_token": tok, "timeout_seconds": 3600}},
            params={},
        )
        ctx, cvar_token, timer = wd.cron_guard_begin(req, "sW")
        assert ctx is not None and ctx.trusted is True
        led = led_mod.get_run_ledger()
        assert led.lookup_run("rW")["state"] == STATE_RUNNING
        wd.cron_guard_end(ctx, cvar_token, timer, final_state="finished")
        assert led.lookup_run("rW")["state"] == STATE_FINISHED
        assert wd.get_run_registry().get("rW") is None
    finally:
        led_mod.reset_run_ledger()


# ---------------------------------------------------------------- review fixes (static scan + code review)


def test_watchdog_begin_quarantine_rolls_back_registry(tmp_path, monkeypatch):
    """A quarantined entry must not leave the run registered forever."""
    import copy

    base = copy.deepcopy(cfg_mod.DEFAULTS)
    base["enabled"] = True
    base["budget_ledger"]["path"] = str(tmp_path / "ledger.db")
    monkeypatch.setattr(cfg_mod, "get_cron_guard_config", lambda: base)
    monkeypatch.setenv("JIUWENSWARM_CRON_RUN_SECRET", "sec")
    from jiuwenswarm.common.cron_guard import checkpoint_guard as cg
    from jiuwenswarm.common.cron_guard import ledger as led_mod
    from jiuwenswarm.common.cron_guard import watchdog as wd

    led_mod.reset_run_ledger()
    try:
        monkeypatch.setattr(wd, "_orphans_marked", True)

        def _quarantine(ctx):
            raise cg.CronCheckpointQuarantined("quarantined in test")

        monkeypatch.setattr(cg, "govern_restore_at_entry", _quarantine)
        tok = sign_run_token("rQ", "jQ", "sQ", b"sec")
        req = SimpleNamespace(
            metadata={
                "cron": {
                    "job_id": "jQ",
                    "run_id": "rQ",
                    "run_token": tok,
                    "timeout_seconds": 3600,
                }
            },
            params={},
        )
        with pytest.raises(cg.CronCheckpointQuarantined):
            wd.cron_guard_begin(req, "sQ")
        assert wd.get_run_registry().get("rQ") is None
        assert wd.get_run_registry().get_by_session("sQ") is None
        assert led_mod.get_run_ledger().lookup_run("rQ")["state"] == STATE_TRIPPED
    finally:
        led_mod.reset_run_ledger()


# ---------------------------------------------------------------- async end path + terminal state (AI review 2026-10-14)


def test_cron_guard_end_async_lifecycle(tmp_path, monkeypatch):
    """cron_guard_end_async mirrors the sync end: terminal ledger row + unregister; ctx=None is a no-op."""
    import asyncio
    import copy

    base = copy.deepcopy(cfg_mod.DEFAULTS)
    base["enabled"] = True
    base["budget_ledger"]["path"] = str(tmp_path / "ledger.db")
    monkeypatch.setattr(cfg_mod, "get_cron_guard_config", lambda: base)
    monkeypatch.setenv("JIUWENSWARM_CRON_RUN_SECRET", "sec")
    from jiuwenswarm.common.cron_guard import watchdog as wd
    from jiuwenswarm.common.cron_guard import ledger as led_mod

    led_mod.reset_run_ledger()
    try:
        monkeypatch.setattr(wd, "_orphans_marked", True)
        asyncio.run(wd.cron_guard_end_async(None, None, None))  # no-op, no raise
        tok = sign_run_token("rWA", "jWA", "sWA", b"sec")
        req = SimpleNamespace(
            metadata={"cron": {"job_id": "jWA", "run_id": "rWA", "run_token": tok, "timeout_seconds": 3600}},
            params={},
        )
        ctx, cvar_token, timer = wd.cron_guard_begin(req, "sWA")
        assert ctx is not None
        led = led_mod.get_run_ledger()
        asyncio.run(wd.cron_guard_end_async(ctx, cvar_token, timer, final_state="finished"))
        assert led.lookup_run("rWA")["state"] == STATE_FINISHED
        assert wd.get_run_registry().get("rWA") is None
    finally:
        led_mod.reset_run_ledger()


def test_cron_guard_end_async_reap_off_event_loop(tmp_path, monkeypatch):
    """The blocking reap poll must run on a worker thread: a loop task proceeds
    while reap is still blocked (and reap itself runs off the main thread)."""
    import asyncio
    import copy
    import threading

    base = copy.deepcopy(cfg_mod.DEFAULTS)
    base["enabled"] = True
    base["budget_ledger"]["path"] = str(tmp_path / "ledger.db")
    monkeypatch.setattr(cfg_mod, "get_cron_guard_config", lambda: base)
    from jiuwenswarm.common.cron_guard import watchdog as wd
    from jiuwenswarm.common.cron_guard import ledger as led_mod

    led_mod.reset_run_ledger()
    try:
        ctx = SimpleNamespace(run_id="rOff", budget=SimpleNamespace(snapshot=lambda: {}))
        release = threading.Event()
        order = []
        ran_off_main = {}

        def blocked_reap(run_id, kill_grace_seconds=3.0):
            ran_off_main["value"] = threading.current_thread() is not threading.main_thread()
            order.append("reap_start")
            release.wait(timeout=5)
            order.append("reap_end")
            return True

        reg = wd.get_run_registry()
        monkeypatch.setattr(reg, "reap", blocked_reap)

        async def probe():
            order.append("probe")
            release.set()

        async def main():
            task = asyncio.create_task(
                wd.cron_guard_end_async(ctx, None, None, final_state="finished")
            )
            await asyncio.sleep(0.05)  # let the end path enter to_thread(reap)
            await probe()
            await task

        asyncio.run(main())
        assert ran_off_main["value"] is True
        assert order == ["reap_start", "probe", "reap_end"]
    finally:
        led_mod.reset_run_ledger()


def test_cron_guard_end_async_survives_reap_raise(tmp_path, monkeypatch):
    """never-raises contract holds on the async path; the ledger still gets its terminal row."""
    import asyncio
    import copy

    base = copy.deepcopy(cfg_mod.DEFAULTS)
    base["enabled"] = True
    base["budget_ledger"]["path"] = str(tmp_path / "ledger.db")
    monkeypatch.setattr(cfg_mod, "get_cron_guard_config", lambda: base)
    from jiuwenswarm.common.cron_guard import watchdog as wd
    from jiuwenswarm.common.cron_guard import ledger as led_mod

    led_mod.reset_run_ledger()
    try:
        ctx = SimpleNamespace(run_id="rBR", budget=SimpleNamespace(snapshot=lambda: {}))

        def boom(run_id, kill_grace_seconds=3.0):
            raise RuntimeError("reap exploded")

        reg = wd.get_run_registry()
        monkeypatch.setattr(reg, "reap", boom)
        asyncio.run(wd.cron_guard_end_async(ctx, None, None, final_state="finished"))
        row = led_mod.get_run_ledger().lookup_run("rBR")
        assert row["state"] == STATE_FINISHED
    finally:
        led_mod.reset_run_ledger()


def test_cron_guard_end_async_cancelled_reap_still_finishes(tmp_path, monkeypatch):
    """Review root 200900679: cancellation while awaiting the reap (hard
    deadline / client disconnect) must still land the terminal ledger row —
    the row would otherwise stay ``running`` and be mislabelled orphaned by
    mark_orphans at the next process start."""
    import asyncio
    import copy

    base = copy.deepcopy(cfg_mod.DEFAULTS)
    base["enabled"] = True
    base["budget_ledger"]["path"] = str(tmp_path / "ledger.db")
    monkeypatch.setattr(cfg_mod, "get_cron_guard_config", lambda: base)
    from jiuwenswarm.common.cron_guard import watchdog as wd
    from jiuwenswarm.common.cron_guard import ledger as led_mod

    led_mod.reset_run_ledger()
    try:
        ctx = SimpleNamespace(run_id="rCX", budget=SimpleNamespace(snapshot=lambda: {}))

        def cancelled(run_id, kill_grace_seconds=3.0):
            raise asyncio.CancelledError()

        reg = wd.get_run_registry()
        monkeypatch.setattr(reg, "reap", cancelled)
        # cancellation semantics are preserved (CancelledError propagates)…
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(wd.cron_guard_end_async(ctx, None, None, final_state="finished"))
        # …but the ledger still got its terminal row (fallback insert path)
        row = led_mod.get_run_ledger().lookup_run("rCX")
        assert row is not None
        assert row["state"] == STATE_FINISHED
        assert row["reaped"] == 0
    finally:
        led_mod.reset_run_ledger()


def test_cron_terminal_state_mapping():
    """Guard trips are 'tripped'; a producer crash is 'failed'; clean is 'finished'."""
    from jiuwenswarm.common.cron_guard.watchdog import cron_terminal_state

    assert cron_terminal_state(None) == "finished"
    assert cron_terminal_state("deadline_exceeded") == "tripped"
    assert cron_terminal_state("budget_exceeded") == "tripped"
    assert cron_terminal_state("producer_error") == "failed"


def test_cron_deadline_error_is_the_client_visible_type(cron_ctx):
    """A hard-deadline trip reports its own error_type, not a generic one."""
    from jiuwenswarm.common.cron_guard.watchdog import cron_deadline_error

    err = cron_deadline_error(cron_ctx)

    # stream_projection publishes type(exc).__name__ as chat.error.error_type
    assert type(err).__name__ == "CronDeadlineExceeded"
    assert "run-1" in str(err)
    assert "3600s base" in str(err)


def test_cron_guard_end_async_producer_error_records_failed(tmp_path, monkeypatch):
    """A producer crash must land in the ledger as state=failed with its reason, not a green finished."""
    import asyncio
    import copy

    base = copy.deepcopy(cfg_mod.DEFAULTS)
    base["enabled"] = True
    base["budget_ledger"]["path"] = str(tmp_path / "ledger.db")
    monkeypatch.setattr(cfg_mod, "get_cron_guard_config", lambda: base)
    monkeypatch.setenv("JIUWENSWARM_CRON_RUN_SECRET", "sec")
    from jiuwenswarm.common.cron_guard import watchdog as wd
    from jiuwenswarm.common.cron_guard import ledger as led_mod
    from jiuwenswarm.common.cron_guard import identity as id_mod

    led_mod.reset_run_ledger()
    try:
        monkeypatch.setattr(wd, "_orphans_marked", True)
        tok = sign_run_token("rPE", "jPE", "sPE", b"sec")
        req = SimpleNamespace(
            metadata={"cron": {"job_id": "jPE", "run_id": "rPE", "run_token": tok, "timeout_seconds": 3600}},
            params={},
        )
        ctx, cvar_token, timer = wd.cron_guard_begin(req, "sPE")
        assert ctx is not None
        led = led_mod.get_run_ledger()
        asyncio.run(wd.cron_guard_end_async(
            ctx, cvar_token, timer,
            final_state=wd.cron_terminal_state("producer_error"),
            trip_reason="producer_error",
        ))
        row = led.lookup_run("rPE")
        assert row["state"] == STATE_FAILED
        assert row["trip_reason"] == "producer_error"
    finally:
        # asyncio.run() isolates contextvars in a copied context, so the
        # current_cron_run.reset inside cron_guard_end_async never reaches
        # this thread — restore it here or rPE leaks into later tests.
        id_mod.current_cron_run.set(None)
        led_mod.reset_run_ledger()


def test_leftover_orphan_marking_runs_exactly_once_under_contention():
    """SF-4: concurrent cron_guard entrants mark leftovers at most once."""
    import threading as _threading
    import time as _time

    from jiuwenswarm.common.cron_guard import watchdog as wd

    calls = []
    barrier = _threading.Barrier(4)

    class _CountingLedger:
        def mark_orphans(self):
            calls.append(1)
            _time.sleep(0.05)
            return 0

    original = wd._orphans_marked
    wd._orphans_marked = False
    try:
        def _enter():
            barrier.wait()
            wd._mark_leftover_orphans_once(_CountingLedger())

        threads = [_threading.Thread(target=_enter) for _ in range(4)]
        for th in threads:
            th.start()
        for th in threads:
            th.join()
        assert len(calls) == 1
    finally:
        wd._orphans_marked = original
