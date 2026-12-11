"""Front 自产状态帧回放窗口（M0 spec「Front 帧回放窗口」缺口）。

Front 自己产生的版本化状态帧（受理 busy、未认领/未转发结算、派发返回
投影发布）此前只做单次发送：投递失败帧即丢失，客户端只能等下一次
metadata 快照兜底。本窗口实现「先入窗后发送」+「恢复查询时回放」，
使 Front 自产帧与 Worker 出站帧（WorkerEventStore 回放）同样具备
统一回放能力。

与 revision 单调门的关系：回放帧携带原 revision，客户端只应用更高
revision——重复回放幂等，因此窗口不做过期过滤（宁可多放，单调门兜底）。
窗口序列与 WorkerEventStore 的 after 游标是两个独立序列空间，互不混淆。

边界：每会话有界 deque（ maxlen=_WINDOW_LIMIT），老帧自动淘汰；
每轮 Front 自产帧约 2-3 条，64 帧覆盖 20+ 轮。全部操作在 event loop
内完成，无锁。
"""
from __future__ import annotations

import logging
from collections import deque
from typing import Any

logger = logging.getLogger(__name__)

_WINDOW_LIMIT = 64


class FrontStateReplay:
    """按会话保存 Front 自产版本化状态帧，供恢复查询时回放。"""

    def __init__(self, *, window_limit: int = _WINDOW_LIMIT) -> None:
        self._window_limit = window_limit
        self._sessions: dict[str, deque[dict[str, Any]]] = {}

    def record(self, session_id: str, wire: dict[str, Any]) -> None:
        """入窗（在发送尝试之前调用：投递失败帧仍在窗口内可回放）。"""
        sid = str(session_id or "").strip()
        if not sid or not isinstance(wire, dict):
            return
        window = self._sessions.get(sid)
        if window is None:
            window = deque(maxlen=self._window_limit)
            self._sessions[sid] = window
        window.append(wire)

    def replay(self, session_id: str) -> list[dict[str, Any]]:
        """按时间序返回该会话窗口内全部帧（调用方逐帧发送）。"""
        window = self._sessions.get(str(session_id or "").strip())
        return list(window) if window else []

    def forget(self, session_id: str) -> None:
        """会话运行态移除时清窗（可选调用；不调用也不影响正确性）。"""
        self._sessions.pop(str(session_id or "").strip(), None)
