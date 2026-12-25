# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Outer model-facing PTC tools: ``run_code`` and ``wait_code``.

Both follow standard OpenAI Chat Completions and Anthropic Messages tool schemas
without relying on vendor-specific extensions.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any, AsyncIterator

from openjiuwen.core.foundation.tool import Tool, ToolCard, ToolExposure

from jiuwenswarm.agents.harness.ptc.manager import (
    PTCExecutionContext,
    PTCScriptRunManager,
)
from jiuwenswarm.agents.harness.ptc.prompts import (
    WAIT_CODE_DESCRIPTION_EN,
    WAIT_CODE_DESCRIPTION_ZH,
    render_run_code_description,
    render_wait_code_description,
)

ContextProvider = Callable[..., PTCExecutionContext]


def _extract_session_id(session: Any) -> str:
    if session is None:
        return ""
    for attr in ("get_session_id", "session_id"):
        val = getattr(session, attr, None)
        if callable(val):
            sid = val()
            if sid:
                return str(sid)
        elif isinstance(val, str) and val:
            return val
    return ""


def _resolve_invoke_meta(kwargs: dict[str, Any]) -> tuple[Any, Any, str]:
    callback_context = kwargs.get("_tool_callback_context")
    session = kwargs.get("session")
    if session is None and callback_context is not None:
        session = getattr(callback_context, "session", None)
    parent_tool_call_id = str(kwargs.get("tool_call_id") or "")
    if not parent_tool_call_id and callback_context is not None:
        cb_inputs = getattr(callback_context, "inputs", None)
        cb_tc = getattr(cb_inputs, "tool_call", None)
        parent_tool_call_id = str(getattr(cb_tc, "id", "") or "")
    return session, callback_context, parent_tool_call_id


def build_run_code_input_params(
    *, language: str = "en", profile: str = "work", store_enabled: bool = True
) -> dict[str, Any]:
    zh = profile != "code" and str(language or "").strip().lower() in {"zh", "cn", "zh-cn", "zh_cn"}
    store_guidance = (
        "只 store 后续会 load 的中间态，"
        if store_enabled
        else "不要依赖跨脚本中间态，"
    )
    store_guidance_en = (
        "store only values a later script will load, "
        if store_enabled
        else "do not rely on cross-script intermediate state, "
    )
    return {
        "type": "object",
        "properties": {
            "code": {
                "type": "string",
                "description": (
                    "纯 JavaScript 语句体/函数体；运行时会自动提供异步外壳，直接使用顶层 await 与 return。"
                    "不要再包裹 async IIFE（如 (async () => { ... })()），不要添加 Markdown 代码围栏；"
                    "禁止 TypeScript 类型注解、import/require 与 Node 全局对象。"
                    "每轮仅调用 1 次 run_code；独立 I/O 默认使用 helpers.mapConcurrent 或 "
                    "helpers.mapConcurrentStream，仅少量 all-or-nothing 调用才使用 Promise.all，"
                    "需要保留部分成功结果时使用 Promise.allSettled 或 helpers.mapConcurrent（上限 8），"
                    f"{store_guidance}禁止 console.log 原始大包，并返回紧凑摘要。"
                    if zh
                    else "Pure JavaScript statement/function body (ES2024+, top-level await/return allowed). "
                    "The runtime supplies the async wrapper; do not wrap the code in an async IIFE such as "
                    "(async () => { ... })() or add Markdown fences. NO TypeScript annotations, import/require, "
                    "or Node globals. Emit only one run_code per turn; prefer helpers.mapConcurrent or "
                    "helpers.mapConcurrentStream for independent I/O, use Promise.all only for small "
                    f"all-or-nothing batches, and use Promise.allSettled or helpers.mapConcurrent for partial "
                    f"successes (cap 8), {store_guidance_en}never print raw "
                    "payloads, and return a compact summary."
                ),
            },
            "description": {
                "type": "string",
                "description": (
                    "5–10 词简短意图描述，用于前端卡片标题与日志展示。"
                    if zh
                    else "Short 5–10 word summary of what this script does, shown in the UI card and logs."
                ),
            },
            "yield_time_ms": {
                "type": "integer",
                "description": (
                    "可选单次同步等待时间片（毫秒，默认 30000，范围 1000–120000）。"
                    if zh
                    else "Optional sync wait slice in ms (default 30000, clamped to 1000–120000)."
                ),
            },
        },
        "required": ["code", "description"],
        "additionalProperties": False,
    }


def build_wait_code_input_params(*, language: str = "en", profile: str = "work") -> dict[str, Any]:
    zh = profile != "code" and str(language or "").strip().lower() in {"zh", "cn", "zh-cn", "zh_cn"}
    return {
        "type": "object",
        "properties": {
            "run_id": {
                "type": "string",
                "description": (
                    "当前会话前一次返回 Running 状态的 run_code 或 wait_code 给出的 run_id。"
                    if zh
                    else "The run_id returned by a previous Running run_code or wait_code call in this session."
                ),
            },
            "yield_time_ms": {
                "type": "integer",
                "description": (
                    "可选续等时间片（毫秒，默认 30000，范围 1000–120000）；terminate=true 时忽略。"
                    if zh
                    else (
                        "Optional wait slice in ms (default 30000, clamped to 1000–120000); "
                        "ignored when terminate=true."
                    )
                ),
            },
            "terminate": {
                "type": "boolean",
                "description": (
                    "设为 true 立即终止脚本并返回截至中止前的增量输出（默认 false）。"
                    if zh
                    else (
                        "Set true to stop the running script immediately and return output collected so far "
                        "(default false)."
                    )
                ),
            },
        },
        "required": ["run_id"],
        "additionalProperties": False,
    }


class RunCodeTool(Tool):
    """Outer ``run_code`` tool launching a single isolated PTC Script Run."""

    accepts_tool_callback_context = True

    def __init__(
        self,
        *,
        manager: PTCScriptRunManager,
        context_provider: ContextProvider,
        description: str | None = None,
        language: str = "en",
        profile: str = "work",
        store_enabled: bool = True,
    ) -> None:
        card = ToolCard(
            id="ptc_run_code",
            name="run_code",
            description=description
            or render_run_code_description(
                (), language=language, profile=profile, store_enabled=store_enabled
            ),
            exposure=ToolExposure.DIRECT,
            input_params=build_run_code_input_params(
                language=language, profile=profile, store_enabled=store_enabled
            ),
        )
        super().__init__(card)
        self._manager = manager
        self._context_provider = context_provider

    def update_description(self, description: str) -> None:
        self.card.description = description

    async def invoke(self, inputs: dict[str, Any], **kwargs: Any) -> str:
        session, callback_context, parent_tool_call_id = _resolve_invoke_meta(kwargs)
        try:
            ctx = self._context_provider(session=session, callback_context=callback_context)
        except TypeError:
            ctx = self._context_provider()
        code = inputs.get("code")
        description = str(inputs.get("description") or "")
        yield_time_ms = inputs.get("yield_time_ms")
        result = await self._manager.start_run(
            ctx.session_id,
            code=code if isinstance(code, str) else "",
            description=description,
            yield_time_ms=yield_time_ms,
            parent_tool_call_id=parent_tool_call_id,
            ctx=ctx,
        )
        return result.rendered_text

    async def stream(self, inputs: dict[str, Any], **kwargs: Any) -> AsyncIterator[Any]:
        yield await self.invoke(inputs, **kwargs)


class WaitCodeTool(Tool):
    """Outer ``wait_code`` tool observing or terminating an active PTC Script Run."""

    accepts_tool_callback_context = True

    def __init__(
        self,
        *,
        manager: PTCScriptRunManager,
        session_id_provider: Callable[[], str],
        language: str = "en",
        profile: str = "work",
    ) -> None:
        card = ToolCard(
            id="ptc_wait_code",
            name="wait_code",
            description=render_wait_code_description(language=language, profile=profile),
            exposure=ToolExposure.DIRECT,
            input_params=build_wait_code_input_params(language=language, profile=profile),
        )
        super().__init__(card)
        self._manager = manager
        self._session_id_provider = session_id_provider

    async def invoke(self, inputs: dict[str, Any], **kwargs: Any) -> str:
        session, _, parent_tool_call_id = _resolve_invoke_meta(kwargs)
        session_id = _extract_session_id(session) or self._session_id_provider()
        run_id = str(inputs.get("run_id") or "").strip()
        yield_time_ms = inputs.get("yield_time_ms")
        terminate = bool(inputs.get("terminate", False))
        result = await self._manager.wait_run(
            session_id,
            run_id=run_id,
            yield_time_ms=yield_time_ms,
            terminate=terminate,
            parent_tool_call_id=parent_tool_call_id,
        )
        return result.rendered_text

    async def stream(self, inputs: dict[str, Any], **kwargs: Any) -> AsyncIterator[Any]:
        yield await self.invoke(inputs, **kwargs)


__all__ = [
    "RunCodeTool",
    "WAIT_CODE_DESCRIPTION_EN",
    "WAIT_CODE_DESCRIPTION_ZH",
    "WaitCodeTool",
    "build_run_code_input_params",
    "build_wait_code_input_params",
]
