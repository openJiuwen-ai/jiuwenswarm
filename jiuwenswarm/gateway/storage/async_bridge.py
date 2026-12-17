# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Sync callers 中运行 async 协程的桥接 helper。"""

from __future__ import annotations

import asyncio
import threading
from typing import Any

#: 兼容分支等待上限（秒）。
#:
#: 该分支只在「已有运行中 loop 的线程上调用」时进入。对纯计算 / 内存后端的
#: 协程它可以正常完成；但对依赖主 loop 唤醒的协程（主 loop 已被 join 挂起）
#: 会永久等待。设上限让后者退化为一次可观测的失败，而不是把进程拖到只有
#: faulthandler 看门狗才能收场。
_BRIDGE_TIMEOUT_S = 10.0


def run_awaitable(awaitable: Any) -> Any:
    """在同步上下文中运行协程。

    三种上下文，行为不同：

    1. **无运行中 loop**（启动期、纯同步代码）→ 直接 ``asyncio.run``。
    2. **有运行中 loop，且协程不依赖该 loop**（纯计算、内存后端）→ 派发到
       临时线程执行并等待结果，语义与历史上一致，调用方无感知。
    3. **有运行中 loop，且协程依赖该 loop**（PersistentStore / aiosqlite 等
       需要主循环唤醒的资源）→ 临时线程里的 ``asyncio.run`` 永远等不到结果。
       此时最多等待 ``_BRIDGE_TIMEOUT_S`` 后抛 ``RuntimeError``，不再无限阻塞。

    历史实现没有第 3 类的上限，主循环被 ``thread.join()`` 挂起后双方互等，
    只能由 faulthandler 的 C 级看门狗收场（2026-12-15 事故 E-1215-1456-a84c：
    主线程卡在 ``thread.join``，进程在 150s 后被 ``_exit(1)``）。

    因此第 3 类调用方应改为在 async 侧直接 ``await``，或由已经持有配置值的
    一方传入快照（见 ``request_summary_log.refresh_request_summary_snapshot``）；
    第 2 类调用方无需改动。
    """
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(awaitable)

    result: dict[str, Any] = {}
    error: dict[str, BaseException] = {}

    def _runner() -> None:
        try:
            result["value"] = asyncio.run(awaitable)
        except BaseException as exc:  # noqa: BLE001
            error["exc"] = exc

    thread = threading.Thread(target=_runner, daemon=True)
    thread.start()
    thread.join(timeout=_BRIDGE_TIMEOUT_S)

    if thread.is_alive():
        # 协程仍在临时线程里等待（通常是依赖主 loop 的资源）。不 join 第二次：
        # 那正是历史死锁的来源。丢弃结果并由调用方感知失败。
        raise RuntimeError(
            "run_awaitable() timed out after "
            f"{_BRIDGE_TIMEOUT_S:.0f}s on the event-loop thread; the coroutine "
            "is waiting on resources bound to the running loop. "
            "await it directly instead, or pass a pre-resolved snapshot "
            "from a caller that already holds the value"
        )
    if "exc" in error:
        raise error["exc"]
    return result.get("value")


__all__ = ["run_awaitable"]
