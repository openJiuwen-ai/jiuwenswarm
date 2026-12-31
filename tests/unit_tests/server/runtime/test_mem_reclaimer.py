# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Tests for the periodic memory reclaimer."""

from __future__ import annotations

import threading
import time

import pytest

from jiuwenswarm.server.runtime import mem_reclaimer


@pytest.fixture(autouse=True)
def _reset_reclaimer_state(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(mem_reclaimer, "_reclaimer_thread", None)
    monkeypatch.setattr(mem_reclaimer, "_once_thread", None)
    monkeypatch.setattr(mem_reclaimer, "_reclaim_pending", False)
    mem_reclaimer._periodic_event.clear()
    yield


def test_setup_disabled_by_default(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("JIUWENSWARM_GC_RECLAIM_INTERVAL", raising=False)
    mem_reclaimer.setup()
    assert mem_reclaimer._reclaimer_thread is None


def test_setup_disabled_when_interval_zero(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("JIUWENSWARM_GC_RECLAIM_INTERVAL", "0")
    mem_reclaimer.setup()
    assert mem_reclaimer._reclaimer_thread is None


def test_setup_is_idempotent(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("JIUWENSWARM_GC_RECLAIM_INTERVAL", "3600")
    release = threading.Event()

    def fake_loop(interval: int) -> None:
        release.wait(5)

    monkeypatch.setattr(mem_reclaimer, "_loop", fake_loop)
    mem_reclaimer.setup()
    first = mem_reclaimer._reclaimer_thread
    assert first is not None and first.is_alive()

    mem_reclaimer.setup()
    assert mem_reclaimer._reclaimer_thread is first
    assert sum(1 for t in threading.enumerate() if t.name == "mem-reclaimer") == 1

    release.set()
    first.join(timeout=5)


def test_reclaim_now_runs_synchronously(monkeypatch: pytest.MonkeyPatch):
    calls: list[int] = []
    monkeypatch.setattr(mem_reclaimer, "_run_reclaim", lambda: calls.append(1))
    mem_reclaimer.reclaim_now()
    assert calls == [1]


def test_request_reclaim_spawns_one_off_thread(monkeypatch: pytest.MonkeyPatch):
    done = threading.Event()
    calls: list[int] = []

    def fake_run() -> None:
        calls.append(1)
        done.set()

    monkeypatch.setattr(mem_reclaimer, "_run_reclaim", fake_run)
    assert mem_reclaimer.request_reclaim() is True
    assert done.wait(5)
    assert calls == [1]
    deadline = time.monotonic() + 5
    while mem_reclaimer._once_thread is not None and time.monotonic() < deadline:
        time.sleep(0.01)
    assert mem_reclaimer._once_thread is None


def test_request_reclaim_while_one_off_in_flight_schedules_follow_up(
    monkeypatch: pytest.MonkeyPatch,
):
    started = threading.Event()
    release = threading.Event()
    second_done = threading.Event()
    calls: list[int] = []

    def fake_run() -> None:
        calls.append(1)
        if len(calls) == 1:
            started.set()
            release.wait(5)
        else:
            second_done.set()

    monkeypatch.setattr(mem_reclaimer, "_run_reclaim", fake_run)
    assert mem_reclaimer.request_reclaim() is True
    assert started.wait(5)
    assert mem_reclaimer.request_reclaim() is True
    release.set()
    assert second_done.wait(5)
    assert len(calls) == 2


def test_request_reclaim_signals_periodic_thread(monkeypatch: pytest.MonkeyPatch):
    class _AliveThread:
        def is_alive(self) -> bool:
            return True

    monkeypatch.setattr(mem_reclaimer, "_reclaimer_thread", _AliveThread())
    assert mem_reclaimer.request_reclaim() is True
    assert mem_reclaimer._periodic_event.is_set()


def test_request_reclaim_returns_false_when_thread_spawn_fails(
    monkeypatch: pytest.MonkeyPatch,
):
    def boom(*args, **kwargs):
        raise RuntimeError("cannot spawn")

    monkeypatch.setattr(mem_reclaimer.threading, "Thread", boom)
    assert mem_reclaimer.request_reclaim() is False


def test_periodic_loop_wakes_on_request_reclaim(monkeypatch: pytest.MonkeyPatch):
    class _StopLoop(Exception):
        pass

    calls: list[float] = []

    def fake_run() -> None:
        calls.append(time.monotonic())
        raise _StopLoop

    def runner() -> None:
        try:
            mem_reclaimer._loop(3600)
        except _StopLoop:
            pass

    monkeypatch.setattr(mem_reclaimer, "_run_reclaim", fake_run)
    thread = threading.Thread(
        target=runner,
        daemon=True,
        name="mem-reclaimer",
    )
    mem_reclaimer._reclaimer_thread = thread
    thread.start()
    time.sleep(0.05)
    assert calls == []

    assert mem_reclaimer.request_reclaim() is True
    thread.join(timeout=2)
    assert len(calls) == 1
