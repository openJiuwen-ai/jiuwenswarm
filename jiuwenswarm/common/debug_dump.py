# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Live async-state dump for diagnosing coroutine stalls and deadlocks.

Service entrypoints call :func:`install_async_dump_handler` once; afterwards
``kill -USR1 <pid>`` snapshots the process without stopping it: every thread
stack, every pending asyncio task (repr, awaited future, coroutine stack) and
every asyncio primitive/queue that currently has waiters. Suspended coroutines
live on no thread stack, so thread-level tools (py-spy, faulthandler) cannot
see them; this dump is the coroutine-level complement.

SIGUSR1 does not exist on Windows, so installation is a no-op there.
:func:`dump_async_state` remains directly callable on all platforms.
"""

from __future__ import annotations

import asyncio
import gc
import io
import logging
import os
import signal
import sys
import threading
import time
import traceback
from pathlib import Path
from types import FrameType
from typing import BinaryIO, TextIO

from jiuwenswarm.common.utils import get_logs_dir

logger = logging.getLogger(__name__)

_SYNC_PRIMITIVE_TYPES = (asyncio.Lock, asyncio.Event, asyncio.Condition, asyncio.Semaphore)
_fault_log_handle: BinaryIO | None = None
#: 存活标记写入间隔（秒）。fault log 以 append 模式跨进程、跨运行轮次追加，
#: 标记用于界定每段转储的崩溃时间窗、确认最后存活的进程。
_FAULT_LOG_ALIVE_MARK_INTERVAL_S = 300.0
#: 存活标记后台线程句柄与停止信号（幂等安装与测试清理用）
_fault_log_alive_thread: threading.Thread | None = None
_fault_log_stop_event: threading.Event | None = None


def _write_thread_stacks(out: TextIO) -> None:
    out.write("\n########## THREAD STACKS ##########\n")
    thread_names = {t.ident: t.name for t in threading.enumerate()}
    for thread_id, frame in sys._current_frames().items():
        out.write(f"\n--- Thread {thread_id} ({thread_names.get(thread_id, '?')}) ---\n")
        out.write("".join(traceback.format_stack(frame)))


def _collect_async_objects() -> tuple[list[asyncio.Task], list[object], list[asyncio.Queue]]:
    """Scan the gc heap once for tasks, sync primitives and queues.

    ``asyncio.all_tasks()`` needs a running loop in the calling thread and
    misses loops owned by other threads, so a full gc scan is used instead.
    """
    tasks: list[asyncio.Task] = []
    primitives: list[object] = []
    queues: list[asyncio.Queue] = []
    for obj in gc.get_objects():
        try:
            if isinstance(obj, asyncio.Task):
                tasks.append(obj)
            elif isinstance(obj, _SYNC_PRIMITIVE_TYPES):
                primitives.append(obj)
            elif isinstance(obj, asyncio.Queue):
                queues.append(obj)
        except Exception:
            continue
    return tasks, primitives, queues


def _write_tasks(out: TextIO, tasks: list[asyncio.Task]) -> None:
    pending = [t for t in tasks if not t.done()]
    out.write("\n########## ASYNCIO TASKS ##########\n")
    out.write(f"total={len(tasks)} pending={len(pending)}\n")
    for index, task in enumerate(pending):
        out.write(f"\n===== Task #{index} =====\n")
        try:
            out.write(f"repr: {task!r}\n")
            out.write(f"waiting on: {getattr(task, '_fut_waiter', None)!r}\n")
            stack_buf = io.StringIO()
            task.print_stack(file=stack_buf)
            out.write(stack_buf.getvalue())
        except Exception as exc:
            out.write(f"<error dumping task: {exc!r}>\n")


def _write_waiting_primitives(out: TextIO, primitives: list[object], queues: list[asyncio.Queue]) -> None:
    out.write("\n########## SYNC PRIMITIVES WITH WAITERS ##########\n")
    waiting_count = 0
    for primitive in primitives:
        try:
            waiters = getattr(primitive, "_waiters", None)
            if waiters:
                waiting_count += 1
                out.write(f"{primitive!r}  waiters={len(waiters)}\n")
        except Exception:
            continue
    for queue in queues:
        try:
            getters = getattr(queue, "_getters", ())
            putters = getattr(queue, "_putters", ())
            if getters or putters:
                waiting_count += 1
                out.write(f"{queue!r}  getters={len(getters)} putters={len(putters)}\n")
        except Exception:
            continue
    out.write(f"primitives_with_waiters={waiting_count}\n")


def dump_async_state(service_name: str) -> Path | None:
    """Write a full thread/coroutine snapshot to the dump directory.

    Safe to call from a signal handler: it only reads interpreter state and
    never raises. The gc heap scan can pause the process for a few seconds,
    which is acceptable while diagnosing a stall.

    Args:
        service_name: Short service identifier used in the dump file name.

    Returns:
        Path of the written dump file, or None if the dump failed.
    """
    try:
        dump_dir = get_logs_dir() / "async_dump"
        dump_dir.mkdir(parents=True, exist_ok=True)
        now = time.time()
        millis = int(now * 1000) % 1000
        timestamp = time.strftime("%Y%m%d_%H%M%S", time.localtime(now)) + f"_{millis:03d}"
        dump_path = dump_dir / f"{service_name}_{os.getpid()}_{timestamp}.txt"
        with open(dump_path, "w", encoding="utf-8") as out:
            out.write(f"===== ASYNC STATE DUMP service={service_name} pid={os.getpid()} time={timestamp} =====\n")
            out.write(f"argv: {sys.argv!r}\n")
            _write_thread_stacks(out)
            tasks, primitives, queues = _collect_async_objects()
            _write_tasks(out, tasks)
            _write_waiting_primitives(out, primitives, queues)
            out.write("\n===== END OF DUMP =====\n")
        logger.info("[debug_dump] async state dumped to %s", dump_path)
        return dump_path
    except Exception:
        logger.exception("[debug_dump] async state dump failed")
        return None


def install_async_dump_handler(service_name: str) -> None:
    """Register a SIGUSR1 handler that snapshots live async state to a file.

    Must be called from the main thread, before the event loop starts. On
    platforms without SIGUSR1 (Windows) this is a no-op.

    Args:
        service_name: Short service identifier used in dump file names.
    """
    if not hasattr(signal, "SIGUSR1"):
        logger.debug("[debug_dump] SIGUSR1 unavailable; async dump handler not installed")
        return

    def _handler(_signum: int, _frame: FrameType | None) -> None:
        dump_async_state(service_name)

    signal.signal(signal.SIGUSR1, _handler)
    logger.info(
        "[debug_dump] async dump handler installed for %s: kill -USR1 %s",
        service_name,
        os.getpid(),
    )


def _write_fault_log_header(handle: BinaryIO, service_name: str) -> None:
    """追加本次进程的归属头：其后到下次归属头之间的所有转储都归属该 pid。

    faulthandler/watchdog 的转储大多不带 pid（Windows 原生崩溃栈更没有），
    fault log 又是多进程多轮追加的，没有归属头时只能靠旁证推断转储归属；
    时间戳同时带本地时间与 epoch，便于与宿主侧日志对齐。
    """
    now = time.time()
    handle.write(
        f"\n===== fault-log open service={service_name} pid={os.getpid()} "
        f"time={time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(now))} "
        f"epoch={int(now)} =====\n".encode("utf-8")
    )


def _write_fault_log_alive_mark(handle: BinaryIO) -> None:
    """追加一条存活标记：证明该 pid 在此时刻仍然存活。"""
    now = time.time()
    handle.write(
        f"---- fault-log alive pid={os.getpid()} "
        f"time={time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(now))} "
        f"epoch={int(now)} ----\n".encode("utf-8")
    )


def _fault_log_alive_loop(handle: BinaryIO, stop_event: threading.Event, interval_s: float) -> None:
    """后台线程：周期性追加存活标记，置位 ``stop_event`` 后退出。

    纯 daemon 线程、不依赖事件循环，事件循环停摆期间仍能落盘；写失败
    （句柄被关闭、盘满等）即静默退出，绝不影响主流程。
    """
    while not stop_event.wait(interval_s):
        try:
            _write_fault_log_alive_mark(handle)
        except Exception:  # noqa: BLE001, S110  # 存活标记失败不能影响服务
            return


def install_fault_log(service_name: str) -> None:
    """Write native crash tracebacks into the log directory.

    Windows has no SIGUSR1, and a hard crash skips the atexit exit-reason log.
    The file handle stays open for the process lifetime so faulthandler can
    write after the logging system is already dead.

    打开文件后先写归属头，再启动存活标记线程：多进程多轮追加时，
    每段转储都能归属到具体 pid 与存活时间窗。
    """
    global _fault_log_handle, _fault_log_alive_thread, _fault_log_stop_event
    if _fault_log_handle is not None:
        return
    import faulthandler

    try:
        dump_dir = get_logs_dir()
        dump_dir.mkdir(parents=True, exist_ok=True)
        path = dump_dir / f"{service_name}_fault.log"
        handle = open(path, "ab", buffering=0)
    except Exception:
        logger.exception("[debug_dump] faulthandler file open failed")
        return
    try:
        # 先写归属头再 enable：本进程后续写入的全部转储都归属该 pid
        _write_fault_log_header(handle, service_name)
        faulthandler.enable(file=handle, all_threads=True)
    except Exception:
        handle.close()
        logger.exception("[debug_dump] faulthandler enable failed")
        return
    _fault_log_handle = handle
    _fault_log_stop_event = threading.Event()
    try:
        _fault_log_alive_thread = threading.Thread(
            target=_fault_log_alive_loop,
            args=(handle, _fault_log_stop_event, _FAULT_LOG_ALIVE_MARK_INTERVAL_S),
            name="fault-log-alive-mark",
            daemon=True,
        )
        _fault_log_alive_thread.start()
    except Exception:
        # 存活标记是增强取证，线程起不来不得影响服务启动；
        # faulthandler 已 enable，保持生效即可。
        _fault_log_alive_thread = None
        _fault_log_stop_event = None
        logger.exception("[debug_dump] fault-log alive mark thread start failed")
    logger.info(
        "[debug_dump] faulthandler enabled file=%s pid=%s",
        path,
        os.getpid(),
    )
