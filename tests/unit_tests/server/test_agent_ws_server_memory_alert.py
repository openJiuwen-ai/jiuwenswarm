"""AgentWebSocketServer 低内存上报推送帧单测。

对应 event_loop_monitor 的 ``set_memory_alert_reporter`` 接线：MemTrend
检测到整机可用内存低于阈值后，由 ``_report_memory_alert`` 转为
``runtime.memory_pressure`` 推送帧上报网关/诊断面板。

本文件与 tests/unit_tests/agentserver 下的用例一样直接导入
``jiuwenswarm.server.agent_ws_server``，需要完整运行时依赖（CI 环境）。
"""

from __future__ import annotations

import asyncio
import contextlib
import logging

import pytest

from jiuwenswarm.server.agent_ws_server import AgentWebSocketServer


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
def _capture_ws_server_logs():
    lg = logging.getLogger("jiuwenswarm.server.agent_ws_server")
    handler = _ListHandler()
    old_level = lg.level
    lg.addHandler(handler)
    lg.setLevel(logging.INFO)
    try:
        yield handler.records
    finally:
        lg.removeHandler(handler)
        lg.setLevel(old_level)


class _StubServer:
    """被测方法挂为类属性：实例访问经描述符协议自动绑定 self。

    不能用 ``SimpleNamespace`` 实例属性挂函数——实例 ``__dict__`` 里的函数
    不走描述符协议，调用时不会绑定 self（CI 上正是这么挂的导致 TypeError）。
    """

    _report_memory_alert = AgentWebSocketServer._report_memory_alert

    def __init__(self, send_push) -> None:
        self.send_push = send_push


@pytest.mark.asyncio
async def test_report_memory_alert_schedules_push():
    """低内存告警转 runtime.memory_pressure 推送帧，channel/session 留空。"""
    pushed: list[dict] = []

    async def _fake_send_push(payload):
        pushed.append(payload)

    stub = _StubServer(_fake_send_push)
    stub._report_memory_alert(409.0, 6000.0)
    await asyncio.sleep(0)  # create_task 调度的发送任务跑一拍

    assert len(pushed) == 1
    payload = pushed[0]["payload"]
    assert payload["event_type"] == "runtime.memory_pressure"
    assert payload["avail_mb"] == pytest.approx(409.0, rel=1e-3)
    assert payload["total_mb"] == pytest.approx(6000.0, rel=1e-3)
    assert payload["reported_at"]
    assert pushed[0]["channel_id"] == ""
    assert pushed[0]["session_id"] == ""


def test_report_memory_alert_falls_back_to_log_without_loop():
    """无运行中事件循环（极端边界）时退回本地日志，不抛异常。"""
    stub = _StubServer(None)  # 无循环时不应走到 send_push

    with _capture_ws_server_logs() as records:
        stub._report_memory_alert(409.0, 6000.0)

    fallbacks = [r for r in records if "memory alert 上报跳过" in r.getMessage()]
    assert fallbacks
    assert fallbacks[-1].levelno == logging.WARNING
