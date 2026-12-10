# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Configuration helpers for the A2UI feature.

Dict/env parsing lives in Control so Front config queries never import Runtime.
``get_current_a2ui_config`` stays here because it reads the Runtime config cache
and the request-scoped A2UI config source.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

from jiuwenswarm.server.control.a2ui_config import (
    A2UIConfig,
    SUPPORTED_A2UI_PROTOCOL_VERSIONS,
    get_a2ui_config,
    is_a2ui_enabled as _is_a2ui_enabled_from_dict,
)

__all__ = [
    "A2UIConfig",
    "SUPPORTED_A2UI_PROTOCOL_VERSIONS",
    "get_a2ui_config",
    "get_current_a2ui_config",
    "is_a2ui_enabled",
    "begin_a2ui_snapshot",
    "refresh_a2ui_snapshot",
    "end_a2ui_snapshot",
    "a2ui_config_source",
]


class _A2UISnapshot:
    """一轮请求里的一份 Agent 级 A2UI 快照。

    对象可被多个 Task 共享。结束时只标作废并放开配置字典，不调用
    ContextVar Token.reset，因此别的 Task 关掉 async generator 也安全。
    作废后任何 Task 再读都会回退进程 yaml。
    """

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


# 没有未作废快照时，get_current_a2ui_config 读进程 config.yaml（个人版始终走这里）。
_CURRENT: ContextVar[_A2UISnapshot | None] = ContextVar(
    "a2ui_config_source",
    default=None,
)


def begin_a2ui_snapshot(config: dict[str, Any] | None) -> _A2UISnapshot:
    """为本轮挂上一份快照。调用方必须在轮次结束时 :func:`end_a2ui_snapshot`。"""
    snapshot = _A2UISnapshot(config)
    _CURRENT.set(snapshot)
    return snapshot


def refresh_a2ui_snapshot(config: dict[str, Any] | None) -> _A2UISnapshot | None:
    """本轮已有快照则就地更新，返回 None（关闭仍由 begin 的一方负责）。

    还没有快照时新开一份并返回它，调用方负责结束。
    """
    current = _CURRENT.get()
    if current is not None and not current.closed:
        current.update(config)
        return None
    return begin_a2ui_snapshot(config)


def end_a2ui_snapshot(snapshot: _A2UISnapshot | None) -> None:
    """作废 begin 返回的那一份。传入 None 则什么都不做。"""
    if snapshot is None or snapshot.closed:
        return
    snapshot.close()


@contextmanager
def a2ui_config_source(config: dict[str, Any] | None) -> Iterator[None]:
    """Request-scope：让 ``get_current_a2ui_config`` 优先读这份快照里的 a2ui。"""
    snapshot = begin_a2ui_snapshot(config)
    try:
        yield
    finally:
        end_a2ui_snapshot(snapshot)


def get_current_a2ui_config() -> A2UIConfig:
    """Read A2UI config from the live request snapshot, else process config.

    企业路径：本轮 ``resolve_agent_config`` 的结果在快照里（含无行 fail closed）。
    快照未挂上或已作废时回落进程 yaml，个人版不会挂快照，因此只读 yaml。
    """
    snapshot = _CURRENT.get()
    if snapshot is not None and not snapshot.closed and isinstance(snapshot.config, dict):
        return get_a2ui_config(snapshot.config)

    from jiuwenswarm.common.config import get_config

    return get_a2ui_config(get_config() or {})


def is_a2ui_enabled(config: dict[str, Any] | None = None) -> bool:
    """Return whether A2UI is enabled for ``config`` or the current request."""
    if config is None:
        return get_current_a2ui_config().enabled
    return _is_a2ui_enabled_from_dict(config)
