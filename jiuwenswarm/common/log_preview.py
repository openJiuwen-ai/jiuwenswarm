# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Bounded text previews for single-line log entries.

The message-pipeline instrumentation logs a fragment of the user's query so a
slow turn can be tied back to the request that caused it. That is user content
landing in a long-lived log file, so it is gated: set
``logging.preview_user_content: false`` in ``config.yaml`` (or
``JIUWENSWARM_LOG_PREVIEW_USER_CONTENT=0``) to keep the timing data and drop the
text, which is replaced by a length-only placeholder.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from typing import Any

logger = logging.getLogger(__name__)

# Default number of characters kept when previewing user content in a log line.
DEFAULT_PREVIEW_MAX_CHARS = 200

# Env override, checked before config so an operator can turn previews off
# without editing config.yaml. Any of these values disables them.
_PREVIEW_ENV_VAR = "JIUWENSWARM_LOG_PREVIEW_USER_CONTENT"
_FALSE_VALUES = frozenset({"0", "false", "no", "off"})

#: (monotonic_at, value) —— 配置派生值的进程内快照，避免在事件循环线程上读配置。
_PREVIEW_SNAPSHOT_TTL_S = 5.0
_preview_snapshot: tuple[float, bool] | None = None
#: 快照是否被一次真实配置刷新过。未初始化时读路径会尝试在非 loop 上下文补读。
_preview_initialized: bool = False


def refresh_preview_snapshot(logging_config: Any = None, *, partial: bool = False) -> None:
    """用调用方已持有的 logging 段刷新预览开关快照（零 IO）。

    与 ``request_summary_log.refresh_request_summary_snapshot`` 同构：
    写路径只由「已经有配置值」的一方调用，读路径永不触发 IO。

    ``partial=True`` 表示传入的 body 不保证包含 ``preview_user_content``
    （如企业库只含级别字段的扁平行）：此时缺失该键就**保留**上一次的快照值，
    否则会把运维显式关闭的预览重新打开。
    """
    global _preview_snapshot, _preview_initialized
    if partial and not (isinstance(logging_config, dict) and 'preview_user_content' in logging_config):
        return
    if isinstance(logging_config, dict):
        value = bool(logging_config.get("preview_user_content", True))
    else:
        value = True
    _preview_snapshot = (time.monotonic(), value)
    _preview_initialized = True


def _preview_user_content_enabled() -> bool:
    """Return whether log previews may include user-authored text.

    Returns:
        True unless the env var or ``logging.preview_user_content`` disables it.

    Resolution order, cheapest and safest first:

    1. env var — no IO, checked every call;
    2. process snapshot — refreshed by ``refresh_preview_snapshot`` (startup
       and config hot-reload) and by the lazy read below;
    3. lazy config read — **only outside a running event loop**.  This runs
       while logging a request (``pipeline.py`` ``chat input received``),
       i.e. already inside the loop; the synchronous bridge would then park
       the loop on a ``thread.join()`` (2026-12-15 incident E-1215-1456-a84c).
       Inside the loop we therefore use the snapshot as-is instead of reading.

    Config failures fall back to the last known value, else True:
    instrumentation must not be the thing that breaks a request path.
    """
    global _preview_snapshot

    env_value = os.environ.get(_PREVIEW_ENV_VAR)
    if env_value is not None:
        return env_value.strip().lower() not in _FALSE_VALUES

    now = time.monotonic()
    fresh = _preview_snapshot is not None and now - _preview_snapshot[0] < _PREVIEW_SNAPSHOT_TTL_S
    if fresh:
        return _preview_snapshot[1]

    # 在事件循环线程上绝不读配置：那正是死锁入口。
    # 但若快照**从未初始化过**（个人版进程没有 Repository / 不进企业热更分支），
    # 就返回「未知」并留待下一个同步上下文补读；见 preview_text 的说明。
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        pass
    else:
        if _preview_snapshot is not None:
            return _preview_snapshot[1]
        return _preview_default_when_unknown()

    try:
        from jiuwenswarm.gateway.config.logging.access import (
            get_logging_config_section_sync,
        )

        logging_config = get_logging_config_section_sync()
    except ImportError:
        # 配置层不可导入（如精简部署）：保持默认，不视为错误。
        return _preview_snapshot[1] if _preview_snapshot is not None else True
    except Exception:  # noqa: BLE001
        # 读不到就沿用上一次的成功值，首次失败按默认开启处理；
        # 保留上下文以便定位是哪次读取失败。
        logger.debug("[log_preview] config read failed; keeping last snapshot", exc_info=True)
        return _preview_snapshot[1] if _preview_snapshot is not None else True
    if not isinstance(logging_config, dict):
        value = True
    else:
        value = bool(logging_config.get("preview_user_content", True))
    _preview_snapshot = (now, value)
    _preview_initialized = True
    return value


def _preview_default_when_unknown() -> bool:
    """快照尚未初始化且当前在 loop 线程上时该返回什么。

    默认返回 True（沿用历史行为：没配置就预览），但允许启动期通过
    ``prime_preview_snapshot_from_config`` 提前固化真实配置，避免在
    运维显式关闭预览后仍把用户原文写进日志。
    """
    return True


def prime_preview_snapshot_from_config() -> None:
    """启动期在**同步上下文**里固化一次预览开关。

    个人版进程既没有 PersistentStore Repository，也不会进入
    ``reload_logging_levels`` 的企业分支，``refresh_preview_snapshot`` 因此
    无人调用；而 ``preview_text`` 的全部调用点都在事件循环线程上，读路径
    又必须避免同步读配置。结果是 ``logging.preview_user_content: false``
    永远不生效。启动期调用本函数即可闭合这个缺口。

    在事件循环线程上调用是无害的空操作（留给后续同步上下文）。
    """
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        pass
    else:
        return
    try:
        from jiuwenswarm.gateway.config.logging.access import (
            get_logging_config_section_sync,
        )

        logging_config = get_logging_config_section_sync()
    except ImportError:
        # 配置层不可导入（如精简部署）：保持默认，不视为错误。
        return
    except Exception:  # noqa: BLE001
        # 配置读取失败不应阻断日志初始化，但也不能静默：留痕后按默认继续。
        logger.debug(
            "[log_preview] snapshot priming skipped: config read failed",
            exc_info=True,
        )
        return
    refresh_preview_snapshot(logging_config)


def preview_text(value: Any, limit: int = DEFAULT_PREVIEW_MAX_CHARS) -> str:
    """Render a value as a bounded single-line log fragment.

    Args:
        value: Value to preview; non-string values are rendered with ``str``.
        limit: Max characters kept from the rendered text.

    Returns:
        The rendered text when short enough, otherwise a clipped form with the
        number of omitted characters appended. When user-content previews are
        disabled, a length-only placeholder instead of any of the text.
    """
    text = value if isinstance(value, str) else str(value)
    if not _preview_user_content_enabled():
        return f"<{len(text)} chars omitted>"
    if len(text) <= limit:
        return text
    return f"{text[:limit]}...(+{len(text) - limit} chars)"


__all__ = ["DEFAULT_PREVIEW_MAX_CHARS", "preview_text"]
