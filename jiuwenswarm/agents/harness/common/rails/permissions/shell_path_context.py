# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Bridge native Shell evidence across the SDK dependency upgrade.

P3-2：证据通道切到 manager 架构的宿主侧上下文
``openjiuwen.harness.security.shell_path_context``（core rail 的
``_native_access_binding`` 只消费该 ContextVar；旧
``permission_engine.shell_path_context`` 的绑定对新判定链不可见）。
路径证据模型来自 agent_shield 的 ``ShellPathAnalysis``。
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any, Protocol

from openjiuwen.harness.security.shell_path_context import (
    current_shell_path_analysis as _core_current_shell_paths,
    shell_path_call as _core_shell_path_call,
)

if TYPE_CHECKING:
    from agent_shield.tool_permission.fileguard.shell_paths import ShellPathAnalysis


class ShellPathScope(Protocol):
    def bind(self, tool: Any, args: dict[str, Any]) -> None:
        """Bind evidence for the trusted tool and its final execution arguments."""


@contextmanager
def shell_path_call() -> Iterator[ShellPathScope | None]:
    """Enter the SDK evidence scope when the capability is available."""
    if _core_shell_path_call is None:
        # SDK downgrade: the core bridge is absent, so callers proceed
        # without executor evidence instead of failing the tool call.
        yield None
        return
    with _core_shell_path_call() as scope:
        if not callable(getattr(scope, "bind", None)):
            raise RuntimeError("Core shell path scope does not provide bind()")
        yield scope


def current_shell_paths(name: str, args: Mapping[str, Any]) -> ShellPathAnalysis | None:
    """Look up the SDK result for these exact shell arguments."""
    if _core_current_shell_paths is None:
        return None
    return _core_current_shell_paths(name, args)


def shell_path_digest(name: str, args: Mapping[str, Any]) -> str | None:
    """Fingerprint a pending approval's executor evidence without storing raw paths."""
    analysis = current_shell_paths(name, args)
    if analysis is None:
        return None
    return hashlib.sha256(repr(analysis).encode("utf-8")).hexdigest()
