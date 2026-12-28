# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Desktop backend-pair watcher crash-restart regressions (issue #8895).

运行期后端对（AgentServer/Gateway）崩溃退出后，desktop 壳原来只终止对端并
把进程对从登记表弹出，从不主动拉回——web 进程仍在服务前端页面，用户永远停
在「连接已关闭」，重试与刷新都连不回已死端口。修复后 watcher 必须带指数退
避地冷重启后端对。
"""

import importlib.machinery
import importlib.util
import sys
import threading
import types

if importlib.util.find_spec("webview") is None:
    stub = types.ModuleType("webview")
    # 带上 __spec__：同一会话里后收集的测试文件（如 test_desktop_blob_save）
    # 用 find_spec("webview") 做守卫，裸 stub 会让 find_spec 抛 ValueError
    # 而不是返回 None，直接打断整场收集。
    stub.__spec__ = importlib.machinery.ModuleSpec("webview", None)
    sys.modules["webview"] = stub

import pytest

pytest.importorskip("webview")

from jiuwenswarm.channels.desktop import desktop_app
from jiuwenswarm.common import system_plugin_recovery


class _FakeProcess:
    """poll() 可编程的最小进程替身。"""

    def __init__(self, exit_code: int | None = None) -> None:
        self._exit_code = exit_code

    def poll(self) -> int | None:
        return self._exit_code


class _BreakLoop(Exception):
    """让 watcher 循环在断言点退出的哨兵。"""


class _SleepBudget:
    """记录 sleep 时长，预算耗尽后抛 _BreakLoop 结束 while True。"""

    def __init__(self, calls: int) -> None:
        self._remaining = calls
        self.durations: list[float] = []

    def __call__(self, seconds: float) -> None:
        self.durations.append(seconds)
        self._remaining -= 1
        if self._remaining <= 0:
            raise _BreakLoop()


def _app_with_empty_backend(monkeypatch: pytest.MonkeyPatch, sleep_budget: _SleepBudget):
    app = desktop_app.DesktopRuntime(frontend_host="127.0.0.1", ports={
        "app": 19001, "web": 19000, "frontend": 5173, "tui": 19002, "third_party": 19003,
    })
    monkeypatch.setattr(desktop_app.time, "sleep", sleep_budget)
    restarts: list[bool] = []

    def fake_restart() -> None:
        restarts.append(True)
        # 重启成功后登记一对存活进程，模拟真实 _restart_backend_processes 行为。
        app.processes["agent"] = _FakeProcess()
        app.processes["gateway"] = _FakeProcess()

    monkeypatch.setattr(app, "_restart_backend_processes", fake_restart)
    monkeypatch.setattr(
        system_plugin_recovery, "SystemPluginRecovery",
        lambda: types.SimpleNamespace(consume_backend_restart=lambda session_id: False),
    )
    return app, restarts


def test_watch_backend_pair_cold_restarts_after_crash(monkeypatch: pytest.MonkeyPatch) -> None:
    """后端对双亡弹出登记表后，watcher 必须自动冷重启而不是永久闲置。"""
    budget = _SleepBudget(calls=4)
    app, restarts = _app_with_empty_backend(monkeypatch, budget)

    with pytest.raises(_BreakLoop):
        app._watch_backend_pair()

    assert restarts == [True]
    assert app.processes["agent"].poll() is None
    assert app.processes["gateway"].poll() is None
    # 首次重试零退避；存活后循环回到 0.25s 例行轮询。
    assert budget.durations[0] == 0.0
    assert 0.25 in budget.durations


def test_watch_backend_pair_backs_off_when_restart_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    """冷重启失败必须按指数退避重试（1s→2s），而不是热循环打满 CPU。"""
    budget = _SleepBudget(calls=6)
    app = desktop_app.DesktopRuntime(frontend_host="127.0.0.1", ports={
        "app": 19001, "web": 19000, "frontend": 5173, "tui": 19002, "third_party": 19003,
    })
    monkeypatch.setattr(desktop_app.time, "sleep", budget)

    restart_attempts: list[int] = []

    def flaky_restart() -> None:
        restart_attempts.append(1)
        if len(restart_attempts) == 1:
            raise OSError("backend still crashing")
        app.processes["agent"] = _FakeProcess()
        app.processes["gateway"] = _FakeProcess()

    monkeypatch.setattr(app, "_restart_backend_processes", flaky_restart)
    monkeypatch.setattr(
        system_plugin_recovery, "SystemPluginRecovery",
        lambda: types.SimpleNamespace(consume_backend_restart=lambda session_id: False),
    )

    with pytest.raises(_BreakLoop):
        app._watch_backend_pair()

    assert len(restart_attempts) == 2
    # 失败后首次退避 1s，成功后例行轮询回到 0.25s。
    assert budget.durations[0] == 0.0
    assert budget.durations[1] == 1.0
    assert 0.25 in budget.durations


def test_watch_backend_pair_honours_shutdown(monkeypatch: pytest.MonkeyPatch) -> None:
    """关闭中不得再拉起后端。"""
    app = desktop_app.DesktopRuntime(frontend_host="127.0.0.1", ports={
        "app": 19001, "web": 19000, "frontend": 5173, "tui": 19002, "third_party": 19003,
    })
    app._is_shutting_down = True
    started = threading.Event()
    monkeypatch.setattr(app, "_restart_backend_processes", lambda: started.set())
    # watcher 应在首轮循环直接 return，不调用重启。
    app._watch_backend_pair()
    assert not started.is_set()
