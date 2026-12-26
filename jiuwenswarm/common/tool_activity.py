# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""旁路推送型长工具的活动心跳注册表。

DeepResearch 的进度帧经 gateway 直推（``WebSocketGatewayPushTransport.send_push``）、
不进 adapter 的 ``stream_queue``，turn stall 看门狗从父流帧（``note_frame``）感知不到
"工具仍在产出"——1800s 工具阈值会把 30 分钟级的健康研究误杀（问题单 2026-12-25，
会话 ``deb58661``：第 3 次尝试 29 分 17 秒产出报告后在收尾阶段被 TurnStalled 取消）。

约定：工具侧每有**真实产物**（SDK chunk、落盘产物、HTML 生成完成）时调用
``note_tool_activity``；看门狗侧 ``TurnStallGuard.renew_from_tool_activity`` 按
帧原始 id（``_open_tools`` 登记键）查最近心跳，仍在活动窗内即视同有进展。

键为**双键**：workflow_id（执行态键，去别名后的 id）与帧原始 id 各写一份——
bridge/alias 恢复场景两者不同（帧=模型新 id / interaction_id，执行态=旧
workflow_id），双写保证看门狗按帧键查询必命中；并发会话按 id 隔离互不续期。

进程内单例、无持久化；条目按龄期修剪防无界增长。
"""

from __future__ import annotations

import time
from collections.abc import Callable

_ACTIVITY: dict[str, float] = {}

# 单条心跳的最长保留：远超任何长工具静默阈值，只为防 map 无界增长。
_RETENTION_S = 4 * 3600.0


def note_tool_activity(
    tool_call_id: str, *, clock: Callable[[], float] = time.monotonic
) -> None:
    """记录一次工具产物心跳（工具侧在每个真实产物点调用）。"""
    if not tool_call_id:
        return
    _ACTIVITY[str(tool_call_id)] = clock()


def last_tool_activity(tool_call_id: str) -> float | None:
    """返回该调用的最近心跳时刻；无记录返回 ``None``。"""
    return _ACTIVITY.get(str(tool_call_id))


def clear_tool_activity(tool_call_id: str) -> None:
    """终态后清除心跳，防止残留条目被后续无关续期误用。"""
    _ACTIVITY.pop(str(tool_call_id), None)


def prune_tool_activity(*, clock: Callable[[], float] = time.monotonic) -> None:
    """按龄期修剪过期心跳条目。"""
    now = clock()
    stale = [key for key, ts in _ACTIVITY.items() if now - ts > _RETENTION_S]
    for key in stale:
        _ACTIVITY.pop(key, None)
