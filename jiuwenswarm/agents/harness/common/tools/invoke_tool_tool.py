# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""invoke_tool: Invoke a deferred (on-demand) tool with validated arguments."""

from __future__ import annotations

import logging
from typing import Any, AsyncIterator, Awaitable, Callable

from openjiuwen.core.foundation.tool import Tool, ToolCard
from pydantic import BaseModel, Field

from jiuwenswarm.agents.harness.common.tool_result_schema import (
    build_failure_result,
)
from jiuwenswarm.common.tool_ownership import qualify_tool_id

logger = logging.getLogger(__name__)


def _model_schema(model: type[BaseModel]) -> dict[str, Any]:
    """Return JSON schema for a pydantic model."""
    schema_fn = getattr(model, "model_json_schema", None)
    if callable(schema_fn):
        return schema_fn()
    return model.schema()


class InvokeToolInput(BaseModel):
    """Input schema for invoke_tool meta tool."""

    tool_name: str = Field(
        ...,
        description="目标工具名，必须精确匹配 tools_search 返回的工具名",
    )
    arguments: dict[str, Any] = Field(
        default_factory=dict,
        description="目标工具的参数，根据 tools_search 返回的 input_schema 构造",
    )


class InvokeToolTool(Tool):
    """Invoke a deferred tool discovered via tools_search."""

    TOOL_NAME = "invoke_tool"
    TOOL_ID = "InvokeToolTool"

    def __init__(
        self,
        invoke_target_tool: Callable[
            [Any, InvokeToolInput],
            Awaitable[dict[str, Any]],
        ],
        *,
        language: str = "cn",
        agent_card_id: str | None = None,
        agent_id: str | None = None,
    ) -> None:
        _ = language
        scope_id = str(agent_card_id or agent_id or "").strip()
        card = ToolCard(
            id=self.TOOL_ID,
            name=self.TOOL_NAME,
            description=(
                "调用按需可见工具。入参 tool_name 须与 tools_search / 导航列表中的注册名一致，"
                "arguments 根据 tools_search 返回的 input_schema 构造。"
                "目标工具不在当前 tools schema 中时，须通过本工具间接执行。"
            ),
            input_params=_model_schema(InvokeToolInput),
            properties={"resilience": {"timeout_s": None}},
        )
        if scope_id:
            card.id = qualify_tool_id(card, scope_id)
        super().__init__(card)
        self._invoke_target_tool = invoke_target_tool

    async def invoke(self, inputs: dict[str, Any], **kwargs) -> dict[str, Any]:
        logger.info("[InvokeTool] invoke inputs: %s", inputs)
        session = kwargs.get("session")
        kwargs_without_session = {
            k: v for k, v in kwargs.items() if k != "session"
        }
        raw_name = inputs.get("tool_name", "") if isinstance(inputs, dict) else ""
        try:
            parsed = InvokeToolInput(**(inputs or {}))
        except Exception as exc:
            # 入参校验失败是模型调用契约错误，不是目标工具执行失败：给
            # ``invalid_argument``，让模型下一轮改写参数而不是重试同一调用。
            logger.warning("[InvokeTool] invalid input: %s", exc, exc_info=True)
            return build_failure_result(
                str(exc),
                error_code="invalid_argument",
                extra={"tool_name": raw_name},
            )
        try:
            return await self._invoke_target_tool(
                session, parsed, **kwargs_without_session
            )
        except Exception as exc:
            logger.warning("[InvokeTool] invoke failed: %s", exc, exc_info=True)
            # 目标工具异常也必须带完整 schema；消费方可能跳过归一 rail
            # （code/team/auto_harness 未挂载），半套字段会被当成功。
            return build_failure_result(
                str(exc),
                error_code="tool_error",
                extra={"tool_name": parsed.tool_name},
            )

    async def stream(self, inputs: dict[str, Any], **kwargs) -> AsyncIterator[Any]:
        if False:
            yield None
