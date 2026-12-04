# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""主循环停摆 watchdog 单测。

背景：sidecar 主线程被同步操作钉住后，心跳协程永远不会恢复；原有
StackSampler 只在恢复后回放栈，进程既不退出也不留下现场。watchdog 在
采样线程内独立判断心跳是否超时，超时即落盘并 os._exit，交由父进程重启。
"""

from __future__ import annotations

import asyncio
import json
import os
import threading
import time

import pytest

from jiuwenswarm.server import event_loop_monitor as m


@pytest.fixture(autouse=True)
def _reset_watchdog_state(monkeypatch):
    """每个用例从干净的 watchdog 状态开始。"""
    monkeypatch.setattr(m, "_last_heartbeat", None)
    monkeypatch.setattr(m, "_WATCHDOG_THRESHOLD_S", 120.0)
    monkeypatch.setattr(m, "_stop_sampler", threading.Event())
    monkeypatch.setattr(m, "_sampler_thread", None)
    yield


def test_stall_exceeded_false_when_disabled():
    assert m._stall_exceeded(1000.0, 0.0, 0.0) is False
    assert m._stall_exceeded(1000.0, 0.0, -1.0) is False


def test_stall_exceeded_false_without_heartbeat():
    assert m._stall_exceeded(1000.0, None, 120.0) is False


def test_stall_exceeded_at_threshold_is_true():
    assert m._stall_exceeded(1120.0, 1000.0, 120.0) is True
    assert m._stall_exceeded(1119.9, 1000.0, 120.0) is False


def test_watchdog_check_exits_when_beat_stale(monkeypatch):
    monkeypatch.setattr(m, "_last_heartbeat", 1000.0)
    dumped: list[float] = []
    exited: list[int] = []

    triggered = m._watchdog_check(
        1121.0,
        dump_fn=dumped.append,
        exit_fn=exited.append,
    )

    assert triggered is True
    assert dumped == [pytest.approx(121.0)]
    assert exited == [m._WATCHDOG_EXIT_CODE]


def test_watchdog_check_skips_when_beat_fresh(monkeypatch):
    monkeypatch.setattr(m, "_last_heartbeat", 1000.0)
    dumped: list[float] = []
    exited: list[int] = []

    triggered = m._watchdog_check(
        1001.0,
        dump_fn=dumped.append,
        exit_fn=exited.append,
    )

    assert triggered is False
    assert dumped == []
    assert exited == []


def test_watchdog_check_skips_without_heartbeat():
    dumped: list[float] = []
    exited: list[int] = []

    triggered = m._watchdog_check(
        1000.0,
        dump_fn=dumped.append,
        exit_fn=exited.append,
    )

    assert triggered is False
    assert dumped == []
    assert exited == []


def test_watchdog_exits_even_if_dump_fails(monkeypatch):
    monkeypatch.setattr(m, "_last_heartbeat", 1000.0)
    exited: list[int] = []

    def boom(_gap: float) -> None:
        raise RuntimeError("disk full")

    triggered = m._watchdog_check(1121.0, dump_fn=boom, exit_fn=exited.append)

    assert triggered is True
    assert exited == [m._WATCHDOG_EXIT_CODE]


def test_dump_loop_stall_writes_jsonl_and_fault_log(tmp_path, monkeypatch):
    monkeypatch.setattr(m, "_logs_dir", lambda: tmp_path)
    monkeypatch.setattr(m, "_mem_stats", lambda: (321.0, 1000.0))

    m._dump_loop_stall(121.5)

    lines = (tmp_path / "loop_stall.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    record = json.loads(lines[0])
    assert record["event"] == "loop_stall_watchdog"
    assert record["pid"] == os.getpid()
    assert record["gap_s"] == pytest.approx(121.5)
    assert record["threshold_s"] == pytest.approx(120.0)
    assert record["rss_mb"] == pytest.approx(321.0)
    assert record["main_thread_stack"]

    fault = (tmp_path / "agentserver_fault.log").read_text(
        encoding="utf-8", errors="replace"
    )
    assert "loop watchdog" in fault
    assert "thread" in fault.lower()


@pytest.mark.asyncio
async def test_heartbeat_arms_and_refreshes_watchdog(monkeypatch):
    monkeypatch.setattr(m, "_HEARTBEAT_INTERVAL_S", 0.01)
    assert m._last_heartbeat is None

    task = asyncio.create_task(m.loop_heartbeat_loop())
    try:
        await asyncio.sleep(0.03)
        first = m._last_heartbeat
        assert first is not None
        await asyncio.sleep(0.03)
        assert m._last_heartbeat > first
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task


def test_stop_monitor_disarms_watchdog():
    m._last_heartbeat = time.monotonic()

    m.stop_event_loop_monitor()

    assert m._last_heartbeat is None
    exited: list[int] = []
    assert (
        m._watchdog_check(
            time.monotonic() + 1000.0,
            dump_fn=lambda _gap: None,
            exit_fn=exited.append,
        )
        is False
    )
    assert exited == []
