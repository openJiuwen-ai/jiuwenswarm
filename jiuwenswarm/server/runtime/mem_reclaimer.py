# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""周期内存回收:主动 gc.collect() + glibc malloc_trim 还页。

背景(ns wmq 2026-10-14 压测定位):会话 adapter 逐出后其对象图以**循环引用**
死亡,refcount 无法回收;而 Python gc 的代际阈值(700,10,10)按"净存活分配数"
推进——短命非循环对象即时 refcount 释放、不推计数,循环垃圾要攒够 ~70k 净存活
才触发一次 gen2 全量收集。高并发会话轮换下,两次 gen2 之间堆积大量待收循环图
(实测 4 分钟窗口 +567 套 agent 图 ≈ 数百 MB),RSS 高水位只升不降。

修复:后台线程按间隔执行 gc.collect()(顺带 malloc_trim(0) 让 glibc 归还空闲
arena 页)。gc.collect() 在 1.8M 对象堆上实测 ~1-4s,放在独立线程不阻塞事件
循环;默认关闭(JIUWENSWARM_GC_RECLAIM_INTERVAL=0),部署侧显式开启。
"""

from __future__ import annotations

import ctypes
import gc
import logging
import os
import threading
import time

logger = logging.getLogger(__name__)

_reclaimer_thread: threading.Thread | None = None
_once_thread: threading.Thread | None = None
_reclaimer_lock = threading.Lock()
_periodic_event = threading.Event()
_reclaim_pending = False


def _rss_kb() -> int:
    try:
        with open("/proc/self/status", encoding="ascii") as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1])
    except OSError:
        pass
    return -1


def _malloc_trim() -> bool:
    try:
        libc = ctypes.CDLL("libc.so.6")
        return bool(libc.malloc_trim(0))
    except (OSError, AttributeError):
        return False


def _reclaim_once() -> None:
    rss_before = _rss_kb()
    t0 = time.monotonic()
    collected = gc.collect()
    duration_ms = (time.monotonic() - t0) * 1000
    trimmed = _malloc_trim()
    rss_after = _rss_kb()
    logger.info(
        "[mem-reclaimer] gc.collect freed=%d objs duration_ms=%.0f "
        "malloc_trim=%s rss %d->%d kB",
        collected, duration_ms, trimmed, rss_before, rss_after,
    )


def _run_reclaim() -> None:
    try:
        _reclaim_once()
    except Exception:  # noqa: BLE001 - 回收失败不终止线程
        logger.warning("[mem-reclaimer] reclaim failed", exc_info=True)


def _loop(interval: int) -> None:
    next_run = time.monotonic() + interval
    while True:
        timeout = max(0.0, next_run - time.monotonic())
        _periodic_event.wait(timeout)
        _periodic_event.clear()
        _run_reclaim()
        next_run = time.monotonic() + interval


def _run_once_worker() -> None:
    global _once_thread, _reclaim_pending
    while True:
        with _reclaimer_lock:
            _reclaim_pending = False
        _run_reclaim()
        with _reclaimer_lock:
            if _reclaim_pending:
                continue
            _once_thread = None
            return


def reclaim_now() -> None:
    """Run one gc.collect() + malloc_trim(0) synchronously on the caller thread.

    Blocks for the duration of the collection (can take seconds) and must not be
    called from an event loop or request path; use ``request_reclaim()`` there.
    """
    _run_reclaim()


def request_reclaim() -> bool:
    """Request an immediate gc.collect() + malloc_trim(0).

    Wakes the periodic reclaimer thread when it is running; otherwise starts a
    short-lived daemon one-off reclaimer thread so explicit reclaim still works
    when the periodic interval is disabled or ``setup()`` was not called. The
    one-off thread has its own lifecycle (no shared event with the periodic
    loop), so signalling one can never wake the other into a duplicate run.

    Returns True when a reclaim was scheduled (periodic thread signalled or
    one-off thread started / already running); False when the thread could not
    be spawned. A request that arrives while the one-off worker is in flight
    marks a pending flag that the worker re-checks after its current run, so a
    True return always corresponds to a reclaim that starts after the request.
    """
    global _once_thread, _reclaim_pending
    with _reclaimer_lock:
        thread = _reclaimer_thread
        if thread is not None and thread.is_alive():
            _periodic_event.set()
            return True
        once = _once_thread
        if once is not None and once.is_alive():
            _reclaim_pending = True
            return True
        try:
            once = threading.Thread(
                target=_run_once_worker, daemon=True, name="mem-reclaimer-once"
            )
            once.start()
        except Exception:  # noqa: BLE001 - 线程创建失败由调用方降级
            logger.warning(
                "[mem-reclaimer] failed to spawn one-off reclaimer thread",
                exc_info=True,
            )
            return False
        _once_thread = once
        return True


def setup() -> None:
    global _reclaimer_thread
    raw = os.getenv("JIUWENSWARM_GC_RECLAIM_INTERVAL", "")
    interval = int(raw) if raw.strip().isdigit() else 0
    if interval <= 0:
        return
    with _reclaimer_lock:
        if _reclaimer_thread is not None and _reclaimer_thread.is_alive():
            return
        _reclaimer_thread = threading.Thread(
            target=_loop, args=(interval,), daemon=True, name="mem-reclaimer"
        )
        _reclaimer_thread.start()
    logger.info(
        "[mem-reclaimer] enabled: interval=%ss gc_thresholds=%s",
        interval, gc.get_threshold(),
    )
