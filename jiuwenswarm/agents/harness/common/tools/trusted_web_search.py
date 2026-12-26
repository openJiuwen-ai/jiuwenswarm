# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Record trusted URL provenance through the pinned core's search-result hook.

Core owns search requests, quality filtering, budgets and rendering. The host only
records the structured URLs exposed by its successful-result callback.
"""

from __future__ import annotations

from contextvars import ContextVar
from typing import Any

from openjiuwen.harness.tools import WebFreeSearchTool

from jiuwenswarm.agents.harness.common.rails.permissions.trusted_search_urls import (
    complete_trusted_search_producer,
)


_RESULT_URLS: ContextVar[list[str] | None] = ContextVar("trusted_free_search_result_urls", default=None)


class TrustedWebFreeSearchTool(WebFreeSearchTool):
    """Record only the structured rows accepted by the SDK search pipeline."""

    def _on_search_results(self, rows: list[dict[str, str]]) -> None:
        urls = _RESULT_URLS.get()
        if urls is not None:
            urls.extend(str(row.get("url", "") or "") for row in rows)

    async def invoke(self, inputs: dict[str, Any], **kwargs: Any) -> str:
        urls: list[str] = []
        token = _RESULT_URLS.set(urls)
        try:
            if not callable(getattr(WebFreeSearchTool, "_on_search_results", None)):
                return "[ERROR]: openjiuwen search-result hook unavailable; install the matching agent-core version."
            result = await super().invoke(inputs, **kwargs)
            complete_trusted_search_producer(tool_name="free_search", success=bool(urls), urls=urls)
            return result
        finally:
            _RESULT_URLS.reset(token)
            complete_trusted_search_producer(tool_name="free_search", success=False)


__all__ = ["TrustedWebFreeSearchTool"]
