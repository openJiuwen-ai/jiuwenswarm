# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""请求级 recommendation 配置快照（对齐 a2ui 的 ContextVar 读源）。

企业版：本轮 ``resolve_agent_config`` 合并后的 config 挂在快照里，
``is_topic_recommendation_enabled`` / ``is_prompt_suggestion_enabled`` 优先读它。
企业版没有快照时 fail closed，不回落个人版 yaml。
个人版不挂快照，继续读进程 ``config.yaml``。
后台任务在请求结束前复制快照，任务内重新挂上这份副本。
"""

from __future__ import annotations

import copy
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

__all__ = [
    "begin_recommendation_snapshot",
    "refresh_recommendation_snapshot",
    "end_recommendation_snapshot",
    "recommendation_config_source",
    "get_current_recommendation_config",
    "copy_current_recommendation_config",
    "get_recommendation_config",
]

_ENTERPRISE_FAIL_CLOSED = {
    "recommendation": {
        "topic_enabled": False,
        "prompt_enabled": False,
        "model": "",
    }
}


class _RecommendationSnapshot:
    """一轮请求里的一份 Agent 级 recommendation 快照。"""

    __slots__ = ("config", "closed")

    def __init__(self, config: dict[str, Any] | None) -> None:
        self.config = config if isinstance(config, dict) else None
        self.closed = False

    def update(self, config: dict[str, Any] | None) -> None:
        if not self.closed:
            self.config = config if isinstance(config, dict) else None

    def close(self) -> None:
        self.closed = True
        self.config = None


_CURRENT: ContextVar[_RecommendationSnapshot | None] = ContextVar(
    "recommendation_config_source",
    default=None,
)


def begin_recommendation_snapshot(config: dict[str, Any] | None) -> _RecommendationSnapshot:
    """为本轮挂上一份快照。调用方必须在轮次结束时 :func:`end_recommendation_snapshot`。"""
    snapshot = _RecommendationSnapshot(config)
    _CURRENT.set(snapshot)
    return snapshot


def refresh_recommendation_snapshot(
    config: dict[str, Any] | None,
) -> _RecommendationSnapshot | None:
    """本轮已有快照则就地更新；否则新开一份并返回（调用方负责 end）。"""
    current = _CURRENT.get()
    if current is not None and not current.closed:
        current.update(config)
        return None
    return begin_recommendation_snapshot(config)


def end_recommendation_snapshot(snapshot: _RecommendationSnapshot | None) -> None:
    """作废 begin 返回的那一份。传入 None 则什么都不做。"""
    if snapshot is None or snapshot.closed:
        return
    snapshot.close()


@contextmanager
def recommendation_config_source(config: dict[str, Any] | None) -> Iterator[None]:
    """Request-scope：让开关函数优先读这份快照里的 ``recommendation``。"""
    snapshot = begin_recommendation_snapshot(config)
    try:
        yield
    finally:
        end_recommendation_snapshot(snapshot)


def get_current_recommendation_config() -> dict[str, Any] | None:
    """有未作废快照时返回整份 Agent config；否则 ``None``。"""
    snapshot = _CURRENT.get()
    if snapshot is not None and not snapshot.closed and isinstance(snapshot.config, dict):
        return snapshot.config
    return None


def copy_current_recommendation_config() -> dict[str, Any] | None:
    """复制当前快照，供请求结束后的后台任务重新挂上。"""
    snapshot = get_current_recommendation_config()
    if not isinstance(snapshot, dict):
        return None
    return copy.deepcopy(snapshot)


def get_recommendation_config() -> dict[str, Any]:
    """开关和选题模型共用的配置源。

    有快照读快照。企业版没有快照时关闭推荐，不读个人版 yaml。
    个人版没有快照时读进程 yaml。
    """
    snapshot = get_current_recommendation_config()
    if isinstance(snapshot, dict):
        return snapshot
    from jiuwenswarm.common.edition import is_enterprise

    if is_enterprise():
        return copy.deepcopy(_ENTERPRISE_FAIL_CLOSED)
    from jiuwenswarm.common.config import get_config

    return get_config() or {}
