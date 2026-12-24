# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""主循环停摆 watchdog 单测。

背景：sidecar 主线程被同步操作钉住后，心跳协程永远不会恢复；原有
StackSampler 只在恢复后回放栈，进程既不退出也不留下现场。watchdog 在
采样线程内独立判断心跳是否超时，超时即落盘并 os._exit，交由父进程重启。
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import threading
import time

import pytest

from jiuwenswarm.server import event_loop_monitor as m


class _ListHandler(logging.Handler):
    """直接挂在模块 logger 上的日志捕获 handler。

    ``jiuwenswarm`` 根 logger 被 openjiuwen 日志配置置为 propagate=False，
    caplog（挂在 root）捕不到本模块的记录，因此自带 handler。
    """

    def __init__(self) -> None:
        super().__init__()
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


@contextlib.contextmanager
def _capture_module_logs():
    """临时给 event_loop_monitor 模块 logger 挂捕获 handler（INFO 起捕）。"""
    lg = logging.getLogger("jiuwenswarm.server.event_loop_monitor")
    handler = _ListHandler()
    old_level = lg.level
    lg.addHandler(handler)
    lg.setLevel(logging.INFO)
    try:
        yield handler.records
    finally:
        lg.removeHandler(handler)
        lg.setLevel(old_level)


@pytest.fixture(autouse=True)
def _reset_watchdog_state(monkeypatch):
    """每个用例从干净的 watchdog 状态开始。"""
    monkeypatch.setattr(m, "_last_heartbeat", None)
    monkeypatch.setattr(m, "_WATCHDOG_THRESHOLD_S", 120.0)
    monkeypatch.setattr(m, "_stop_sampler", threading.Event())
    monkeypatch.setattr(m, "_sampler_thread", None)
    monkeypatch.setattr(m, "_watchdog_logs_dir", None)
    monkeypatch.setattr(m, "_watchdog_fault_fh", None)
    monkeypatch.setattr(m, "_stall_clock", m._AwakeStallClock())
    yield


class _Sampler:
    """按假时钟逐拍驱动 watchdog，模拟采样线程。"""

    def __init__(self, start: float = 1000.0) -> None:
        self.now = start
        self.dumped: list[float] = []
        self.exited: list[int] = []

    def tick(self, elapsed: float = m._SAMPLE_INTERVAL_S) -> bool:
        self.now += elapsed
        return m._watchdog_check(
            self.now, dump_fn=self.dumped.append, exit_fn=self.exited.append
        )

    def run(self, seconds: float) -> bool:
        """连续正常采样 seconds 秒；触发即停。"""
        return any(self.tick() for _ in range(int(seconds / m._SAMPLE_INTERVAL_S)))


def test_watchdog_disabled_never_exits(monkeypatch):
    monkeypatch.setattr(m, "_WATCHDOG_THRESHOLD_S", 0.0)
    monkeypatch.setattr(m, "_last_heartbeat", 1000.0)
    sampler = _Sampler()

    assert sampler.run(1000.0) is False
    assert sampler.exited == []


def test_watchdog_exits_when_loop_stalls_while_process_runs(monkeypatch):
    """真卡死：采样线程照常走、心跳不动，到阈值判死。"""
    monkeypatch.setattr(m, "_last_heartbeat", 1000.0)
    sampler = _Sampler()

    assert sampler.run(119.5) is False
    assert sampler.tick() is True
    assert sampler.dumped == [pytest.approx(120.0)]
    assert sampler.exited == [m._WATCHDOG_EXIT_CODE]


def test_watchdog_survives_host_suspend(monkeypatch):
    """issue 现场：休眠 692.9s，唤醒时采样线程先于心跳协程运行，不得判死。"""
    monkeypatch.setattr(m, "_last_heartbeat", 1000.0)
    sampler = _Sampler()
    sampler.tick()

    assert sampler.tick(692.9) is False
    assert sampler.tick() is False
    monkeypatch.setattr(m, "_last_heartbeat", sampler.now)  # 心跳恢复

    assert sampler.run(1.0) is False
    assert sampler.exited == []


def test_watchdog_survives_suspend_at_minimum_threshold(monkeypatch):
    """阈值调到下限 2s：心跳已旧 1s 时入睡，唤醒后仍要给心跳一拍机会。"""
    monkeypatch.setattr(m, "_WATCHDOG_THRESHOLD_S", 2.0)
    monkeypatch.setattr(m, "_last_heartbeat", 1000.0)
    sampler = _Sampler()
    sampler.run(1.0)

    assert sampler.tick(692.9) is False


def test_watchdog_still_catches_deadlock_across_suspend(monkeypatch):
    """休眠前后都卡死：休眠不清零已累计的停摆，醒来继续累计到阈值。"""
    monkeypatch.setattr(m, "_last_heartbeat", 1000.0)
    sampler = _Sampler()

    assert sampler.run(60.0) is False
    assert sampler.tick(600.0) is False
    assert sampler.run(59.0) is False
    assert sampler.tick() is True
    assert sampler.exited == [m._WATCHDOG_EXIT_CODE]


def test_watchdog_restarts_count_after_heartbeat(monkeypatch):
    monkeypatch.setattr(m, "_last_heartbeat", 1000.0)
    sampler = _Sampler()

    assert sampler.run(119.0) is False
    monkeypatch.setattr(m, "_last_heartbeat", sampler.now)
    assert sampler.run(119.0) is False
    assert sampler.exited == []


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
    monkeypatch.setattr(m, "_WATCHDOG_THRESHOLD_S", m._SAMPLE_INTERVAL_S)
    exited: list[int] = []

    def boom(_gap: float) -> None:
        raise RuntimeError("disk full")

    triggered = m._watchdog_check(1121.0, dump_fn=boom, exit_fn=exited.append)

    assert triggered is True
    assert exited == [m._WATCHDOG_EXIT_CODE]


def test_dump_loop_stall_writes_jsonl_and_fault_log(tmp_path, monkeypatch):
    monkeypatch.setattr(m, "_watchdog_logs_dir", tmp_path)
    monkeypatch.setattr(m, "_mem_stats", lambda: (321.0, 1000.0, 87.0))

    def _provider_should_not_run():
        raise RuntimeError("path provider must not run at stall time")

    monkeypatch.setattr(m, "_logs_dir", _provider_should_not_run)

    m._dump_loop_stall(121.5)

    lines = (tmp_path / "loop_stall.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    record = json.loads(lines[0])
    assert record["event"] == "loop_stall_watchdog"
    assert record["pid"] == os.getpid()
    assert record["gap_s"] == pytest.approx(121.5)
    assert record["awake_stall_s"] == pytest.approx(0.0)
    assert record["threshold_s"] == pytest.approx(120.0)
    assert record["rss_mb"] == pytest.approx(321.0)
    assert record["avail_mb"] == pytest.approx(87.0)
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


def test_resolve_watchdog_threshold_disables_on_non_positive():
    assert m._resolve_watchdog_threshold(0.0, 1.0) == 0.0
    assert m._resolve_watchdog_threshold(-5.0, 1.0) == 0.0


def test_resolve_watchdog_threshold_clamps_to_two_heartbeat_intervals():
    assert m._resolve_watchdog_threshold(0.5, 1.0) == 2.0
    assert m._resolve_watchdog_threshold(1.5, 1.0) == 2.0
    assert m._resolve_watchdog_threshold(120.0, 1.0) == 120.0


def test_pick_watchdog_logs_dir_falls_back_when_provider_fails(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(m, "_resolve_watchdog_logs_dir", lambda: None)
    monkeypatch.setattr(m, "_fallback_watchdog_logs_dir", lambda: tmp_path)

    assert m._pick_watchdog_logs_dir() == tmp_path


def test_fallback_watchdog_logs_dir_respects_log_root_path(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("LOG_ROOT_PATH", str(tmp_path))

    assert m._fallback_watchdog_logs_dir() == tmp_path


def test_fallback_watchdog_logs_dir_respects_data_dir(tmp_path, monkeypatch):
    import jiuwenswarm.common.utils as u

    monkeypatch.delenv("LOG_ROOT_PATH", raising=False)
    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(u, "_workspace_base_dir", None)

    assert (
        m._fallback_watchdog_logs_dir()
        == tmp_path / "service_default" / ".logs"
    )


def test_sampler_thread_invokes_watchdog(monkeypatch):
    """_run 的 watchdog 接线必须有护栏：删掉接线行时本用例会失败。"""
    calls: list[float] = []
    monkeypatch.setattr(m, "_SAMPLE_INTERVAL_S", 0.01)
    monkeypatch.setattr(
        m, "_watchdog_check", lambda now: calls.append(now) or False
    )

    m.StackSampler.start()
    try:
        time.sleep(0.1)
    finally:
        m._stop_sampler.set()
        if m._sampler_thread is not None:
            m._sampler_thread.join(timeout=2)
            m._sampler_thread = None

    assert calls


def test_sampler_marks_whole_process_freeze_in_ring(monkeypatch):
    """采样线程自己也断拍时留下标记，日志才分得清休眠与主循环停摆。"""
    real_sleep = time.sleep
    monkeypatch.setattr(m, "_SAMPLE_INTERVAL_S", 0.01)
    monkeypatch.setattr(m, "_STALL_THRESHOLD_S", 0.1)
    monkeypatch.setattr(m, "_ring", m.deque(maxlen=m._RING_SIZE))
    naps = iter([0.01, 0.2])
    monkeypatch.setattr(m.time, "sleep", lambda _s: real_sleep(next(naps, 0.01)))

    m.StackSampler.start()
    real_sleep(0.4)
    m._stop_sampler.set()
    m._sampler_thread.join(timeout=2)

    marks = [sig for _ts, sig in m._ring if "进程整体冻结" in sig]
    assert len(marks) == 1


def test_arm_faulthandler_watchdog_uses_margin(monkeypatch):
    armed: list[tuple[float, dict]] = []
    monkeypatch.setattr(m, "_WATCHDOG_THRESHOLD_S", 120.0)
    monkeypatch.setattr(m, "_WATCHDOG_FAULTHANDLER_MARGIN_S", 30.0)
    monkeypatch.setattr(m, "_watchdog_fault_fh", object())
    monkeypatch.setattr(m.faulthandler, "cancel_dump_traceback_later", lambda: None)
    monkeypatch.setattr(
        m.faulthandler,
        "dump_traceback_later",
        lambda timeout, **kwargs: armed.append((timeout, kwargs)),
    )

    m._arm_faulthandler_watchdog()

    assert len(armed) == 1
    timeout, kwargs = armed[0]
    assert timeout == pytest.approx(150.0)
    assert kwargs.get("exit") is True


def test_arm_faulthandler_watchdog_skips_without_file(monkeypatch):
    armed: list[float] = []
    monkeypatch.setattr(m, "_watchdog_fault_fh", None)
    monkeypatch.setattr(
        m.faulthandler,
        "dump_traceback_later",
        lambda timeout, **kwargs: armed.append(timeout),
    )

    m._arm_faulthandler_watchdog()

    assert armed == []


@pytest.mark.asyncio
async def test_memory_trend_warns_and_reports_on_low_system_memory(monkeypatch):
    """回归：整机内存耗尽时升级 warning 并上报宿主。

    事故现场同款量级：总内存 6GB、可用仅 409MB，进程 RSS 占比约 5.4%；
    旧实现只盯 RSS/总内存占比，该场景根本不会告警。
    """
    monkeypatch.setattr(m, "_MEM_TREND_INTERVAL_S", 0.01)
    monkeypatch.setattr(m, "_mem_stats", lambda: (321.0, 6000.0, 409.0))
    reported: list[tuple[float, float]] = []
    monkeypatch.setattr(
        m, "_memory_alert_reporter", lambda avail, total: reported.append((avail, total))
    )
    with _capture_module_logs() as records:
        task = asyncio.create_task(m.memory_trend_loop())
        try:
            await asyncio.sleep(0.06)
        finally:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

    assert reported
    assert reported[0] == (pytest.approx(409.0), pytest.approx(6000.0))
    low_warnings = [
        r
        for r in records
        if r.levelno == logging.WARNING and "整机内存紧张" in r.getMessage()
    ]
    assert low_warnings
    assert low_warnings[-1].mem_avail_pct == pytest.approx(
        round(409.0 / 6000.0 * 100, 1), rel=1e-3
    )
    assert low_warnings[-1].mem_avail_mb == pytest.approx(409.0, rel=1e-3)


@pytest.mark.asyncio
async def test_memory_trend_skips_alert_when_stats_unavailable(monkeypatch):
    """内存信息读取失败（全 0）时只提示读取失败，不得误报低内存、不上报。"""
    monkeypatch.setattr(m, "_MEM_TREND_INTERVAL_S", 0.01)
    monkeypatch.setattr(m, "_mem_stats", lambda: (0.0, 0.0, 0.0))
    reported: list[tuple[float, float]] = []
    monkeypatch.setattr(
        m, "_memory_alert_reporter", lambda avail, total: reported.append((avail, total))
    )
    with _capture_module_logs() as records:
        task = asyncio.create_task(m.memory_trend_loop())
        try:
            await asyncio.sleep(0.03)
        finally:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

    assert reported == []
    assert any("内存信息读取失败" in r.getMessage() for r in records)


@pytest.mark.asyncio
async def test_memory_trend_warns_on_high_process_rss_without_low_avail(monkeypatch):
    """RSS 占比超阈值且可用内存充足：走原 RSS warning 分支，不上报宿主。"""
    monkeypatch.setattr(m, "_MEM_TREND_INTERVAL_S", 0.01)
    monkeypatch.setattr(m, "_mem_stats", lambda: (5300.0, 6000.0, 3000.0))
    reported: list[tuple[float, float]] = []
    monkeypatch.setattr(
        m, "_memory_alert_reporter", lambda avail, total: reported.append((avail, total))
    )
    with _capture_module_logs() as records:
        task = asyncio.create_task(m.memory_trend_loop())
        try:
            await asyncio.sleep(0.03)
        finally:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

    rss_warnings = [
        r
        for r in records
        if r.levelno == logging.WARNING and "占比超阈值" in r.getMessage()
    ]
    assert rss_warnings
    assert "整机内存紧张" not in rss_warnings[-1].getMessage()
    assert rss_warnings[-1].mem_avail_mb == pytest.approx(3000.0, rel=1e-3)
    assert reported == []


@pytest.mark.asyncio
async def test_memory_trend_info_when_healthy(monkeypatch):
    """内存健康时打 info 趋势日志，带 avail 字段，不告警、不上报。"""
    monkeypatch.setattr(m, "_MEM_TREND_INTERVAL_S", 0.01)
    monkeypatch.setattr(m, "_mem_stats", lambda: (100.0, 6000.0, 4000.0))
    reported: list[tuple[float, float]] = []
    monkeypatch.setattr(
        m, "_memory_alert_reporter", lambda avail, total: reported.append((avail, total))
    )
    with _capture_module_logs() as records:
        task = asyncio.create_task(m.memory_trend_loop())
        try:
            await asyncio.sleep(0.03)
        finally:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

    infos = [
        r
        for r in records
        if r.levelno == logging.INFO and "[MemTrend]" in r.getMessage()
    ]
    assert infos
    assert all("整机内存紧张" not in r.getMessage() for r in infos)
    assert infos[-1].mem_avail_mb == pytest.approx(4000.0, rel=1e-3)
    assert reported == []


@pytest.mark.asyncio
async def test_memory_trend_swallows_reporter_exception(monkeypatch):
    """上报回调抛异常只记日志，趋势协程必须继续跑（后续拍仍告警）。"""
    monkeypatch.setattr(m, "_MEM_TREND_INTERVAL_S", 0.01)
    monkeypatch.setattr(m, "_mem_stats", lambda: (321.0, 6000.0, 409.0))

    def _boom(avail, total):
        raise RuntimeError("push failed")

    monkeypatch.setattr(m, "_memory_alert_reporter", _boom)
    with _capture_module_logs() as records:
        task = asyncio.create_task(m.memory_trend_loop())
        try:
            # 跑过至少两拍，证明回调异常没有拖垮趋势协程
            await asyncio.sleep(0.06)
        finally:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

    assert any("低内存上报回调失败" in r.getMessage() for r in records)


def test_set_memory_alert_reporter_set_and_clear():
    """set_memory_alert_reporter 注册/清除回调，语义与 set_stall_reporter 一致。"""

    def _sentinel(avail, total):
        return None

    try:
        m.set_memory_alert_reporter(_sentinel)
        assert m._memory_alert_reporter is _sentinel
    finally:
        m.set_memory_alert_reporter(None)
    assert m._memory_alert_reporter is None


def test_mem_stats_returns_triplet():
    """_mem_stats 必须返回三元组 (rss, total, avail)；可读取时值域自洽。"""
    rss, total, avail = m._mem_stats()
    if total <= 0:
        # psutil 缺失且无 /proc（如 Windows 测试环境）：约定返回全 0
        assert (rss, total, avail) == (0.0, 0.0, 0.0)
    else:
        assert rss >= 0
        assert 0 < avail <= total


@pytest.mark.asyncio
async def test_heartbeat_rearms_faulthandler_and_disarms_on_cancel(monkeypatch):
    armed: list[float] = []
    cancelled: list[bool] = []
    monkeypatch.setattr(m, "_HEARTBEAT_INTERVAL_S", 0.01)
    monkeypatch.setattr(m, "_watchdog_fault_fh", object())
    monkeypatch.setattr(
        m.faulthandler,
        "cancel_dump_traceback_later",
        lambda: cancelled.append(True),
    )
    monkeypatch.setattr(
        m.faulthandler,
        "dump_traceback_later",
        lambda timeout, **kwargs: armed.append(timeout),
    )

    task = asyncio.create_task(m.loop_heartbeat_loop())
    try:
        await asyncio.sleep(0.05)
        assert len(armed) >= 2  # 起跳 + 至少一拍
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    assert m._last_heartbeat is None
    assert cancelled  # finally 里也 cancel 了 C 级定时器

