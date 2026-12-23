import faulthandler
import os
import threading
import time

import pytest

from jiuwenswarm.common import debug_dump


@pytest.fixture
def _restore_fault_log_state():
    """测试结束后清理模块级句柄与存活标记线程，并还原 faulthandler 状态。"""
    was_enabled = faulthandler.is_enabled()
    yield
    stop = debug_dump._fault_log_stop_event
    if stop is not None:
        stop.set()
    thread = debug_dump._fault_log_alive_thread
    if thread is not None and thread is not threading.current_thread():
        thread.join(timeout=2)
    handle = debug_dump._fault_log_handle
    debug_dump._fault_log_handle = None
    debug_dump._fault_log_alive_thread = None
    debug_dump._fault_log_stop_event = None
    if handle is not None:
        handle.close()
    if not was_enabled:
        faulthandler.disable()


def _reset_globals_before_install() -> None:
    debug_dump._fault_log_alive_thread = None
    debug_dump._fault_log_stop_event = None


def test_install_fault_log_enables_faulthandler(tmp_path, monkeypatch, _restore_fault_log_state) -> None:
    monkeypatch.setattr(debug_dump, "get_logs_dir", lambda: tmp_path)
    monkeypatch.setattr(debug_dump, "_fault_log_handle", None)
    _reset_globals_before_install()
    debug_dump.install_fault_log("agentserver")
    assert faulthandler.is_enabled()
    assert (tmp_path / "agentserver_fault.log").is_file()
    first_thread = debug_dump._fault_log_alive_thread
    debug_dump.install_fault_log("agentserver")
    assert debug_dump._fault_log_handle is not None
    # 幂等：重复调用不得替换句柄或重启存活标记线程
    assert debug_dump._fault_log_alive_thread is first_thread
    assert debug_dump._fault_log_stop_event is not None


def test_install_fault_log_writes_attribution_header(
    tmp_path, monkeypatch, _restore_fault_log_state
) -> None:
    """回归：fault log 多进程多轮追加且转储不带 pid，打开时必须写入归属头。"""
    monkeypatch.setattr(debug_dump, "get_logs_dir", lambda: tmp_path)
    monkeypatch.setattr(debug_dump, "_fault_log_handle", None)
    _reset_globals_before_install()

    debug_dump.install_fault_log("agentserver")

    content = (tmp_path / "agentserver_fault.log").read_text(encoding="utf-8")
    assert "fault-log open" in content
    assert "service=agentserver" in content
    assert f"pid={os.getpid()}" in content


def test_fault_log_alive_loop_writes_marks_and_stops_on_event(tmp_path) -> None:
    """存活标记线程按间隔追加带 pid 的标记，置位停止信号后退出。"""
    path = tmp_path / "fault.log"
    handle = open(path, "ab", buffering=0)
    stop = threading.Event()
    thread = threading.Thread(
        target=debug_dump._fault_log_alive_loop,
        args=(handle, stop, 0.01),
        daemon=True,
    )
    thread.start()
    try:
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and b"fault-log alive" not in path.read_bytes():
            time.sleep(0.01)
        content = path.read_bytes()
        assert b"fault-log alive" in content
        assert f"pid={os.getpid()}".encode() in content
    finally:
        stop.set()
        thread.join(timeout=2)
        handle.close()
    assert not thread.is_alive()


def test_fault_log_alive_loop_exits_silently_on_write_error(tmp_path) -> None:
    """句柄失效（已关闭/盘满等）时线程静默退出，不得抛异常影响主流程。"""
    handle = open(tmp_path / "fault.log", "wb", buffering=0)
    handle.close()
    stop = threading.Event()
    thread = threading.Thread(
        target=debug_dump._fault_log_alive_loop,
        args=(handle, stop, 0.01),
        daemon=True,
    )
    thread.start()
    thread.join(timeout=2)
    assert not thread.is_alive()


def test_install_fault_log_survives_alive_thread_start_failure(
    tmp_path, monkeypatch, _restore_fault_log_state
) -> None:
    """存活标记线程创建/启动失败只记日志，不得影响 faulthandler 生效。"""
    monkeypatch.setattr(debug_dump, "get_logs_dir", lambda: tmp_path)
    monkeypatch.setattr(debug_dump, "_fault_log_handle", None)
    _reset_globals_before_install()

    class _BoomThread:
        def __init__(self, *args, **kwargs) -> None:
            pass

        def start(self) -> None:
            raise RuntimeError("cannot start new thread")

    monkeypatch.setattr(debug_dump.threading, "Thread", _BoomThread)

    debug_dump.install_fault_log("agentserver")

    # faulthandler 保持生效；线程相关全局回滚为 None，不得向调用方抛异常
    assert faulthandler.is_enabled()
    assert debug_dump._fault_log_handle is not None
    assert debug_dump._fault_log_alive_thread is None
    assert debug_dump._fault_log_stop_event is None
