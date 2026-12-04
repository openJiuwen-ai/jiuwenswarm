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
    "refresh_a2ui_config_source",
    "reset_a2ui_config_source",
    "reset_a2ui_config_tokens",
    "a2ui_config_source",
    "set_a2ui_config_source",
]


class _A2UIBinding:
    """一份请求级读源。对象本身可被多个 Context 共享。

    async generator 常在别的 Task 里被 close。ContextVar Token 不能跨 Context
    reset，所以结束时只把这份绑定标作废并放开配置字典：原 Task、拷贝出去的
    子 Task 再读都会跳过它。
    """

    __slots__ = ("config", "parent", "closed")

    def __init__(
        self,
        config: dict[str, Any] | None,
        parent: "_A2UIBinding | None",
    ) -> None:
        self.config = config
        self.parent = parent
        self.closed = False

    def close(self) -> None:
        self.closed = True
        self.config = None


# 仅服务 A2UI。无活绑定时 get_current_a2ui_config 回退进程 get_config()（个人版 yaml）。
_A2UI_CONFIG_SOURCE: ContextVar[_A2UIBinding | None] = ContextVar(
    "a2ui_config_source",
    default=None,
)


def _live_binding(binding: _A2UIBinding | None) -> _A2UIBinding | None:
    while binding is not None and binding.closed:
        binding = binding.parent
    return binding


def set_a2ui_config_source(config: dict[str, Any] | None) -> _A2UIBinding:
    """Bind a config dict that ``get_current_a2ui_config`` can read for this task."""
    parent = _live_binding(_A2UI_CONFIG_SOURCE.get())
    binding = _A2UIBinding(config if isinstance(config, dict) else None, parent)
    _A2UI_CONFIG_SOURCE.set(binding)
    return binding


def reset_a2ui_config_source(binding: _A2UIBinding | None) -> None:
    """作废一份绑定。换 Task 调用也安全，不使用 ContextVar Token.reset。"""
    if binding is None or binding.closed:
        return
    binding.close()
    if _A2UI_CONFIG_SOURCE.get() is binding:
        _A2UI_CONFIG_SOURCE.set(binding.parent)


def refresh_a2ui_config_source(config: dict[str, Any] | None) -> _A2UIBinding:
    """Replace the A2UI read source mid-request (e.g. Team 重新 resolve 后).

    未绑定时也会写入。返回的绑定必须在请求结束时交给
    :func:`reset_a2ui_config_tokens`（后进先出）。
    """
    return set_a2ui_config_source(config)


def reset_a2ui_config_tokens(bindings: list[_A2UIBinding | None]) -> None:
    """后进先出作废本请求的绑定，并放开其中的配置字典。"""
    while bindings:
        reset_a2ui_config_source(bindings.pop())


@contextmanager
def a2ui_config_source(config: dict[str, Any] | None) -> Iterator[None]:
    """Request-scope：让 ``get_current_a2ui_config`` 优先读这份快照里的 a2ui。"""
    binding = set_a2ui_config_source(config)
    try:
        yield
    finally:
        reset_a2ui_config_source(binding)


def get_current_a2ui_config() -> A2UIConfig:
    """Read A2UI config from the request source, else process config.

    企业路径：会话 / 请求上 ``resolve_agent_config`` 的结果已写入
    ``config.a2ui``（含无行 fail closed）。活绑定优先；已作废的绑定会顺着
    parent 回到更外层，最外层没有时回落进程 yaml。
    """
    binding = _live_binding(_A2UI_CONFIG_SOURCE.get())
    if binding is not None and isinstance(binding.config, dict):
        return get_a2ui_config(binding.config)

    from jiuwenswarm.common.config import get_config

    return get_a2ui_config(get_config() or {})


def is_a2ui_enabled(config: dict[str, Any] | None = None) -> bool:
    """Return whether A2UI is enabled for ``config`` or the current request."""
    if config is None:
        return get_current_a2ui_config().enabled
    return _is_a2ui_enabled_from_dict(config)
