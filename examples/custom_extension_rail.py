#!/usr/bin/env python
"""自定义 Rail 示例：通过环境变量非侵入式注册（AGENT_EXTRA_RAILS，通用）。

使用方式：
    export AGENT_EXTRA_RAILS=examples.custom_extension_rail
    # 然后启动 AgentServer

本模块演示 ``register_rails()`` 装载契约：返回一个（或一组）DeepAgentRail
实例，AgentServer 会在会话装配时把它挂进 rails 链。示例只验证「钩子被调
用」，不做任何拦截。
"""

from __future__ import annotations

import logging

from openjiuwen.core.single_agent.rail.base import AgentCallbackContext
from openjiuwen.harness.rails.base import DeepAgentRail

logger = logging.getLogger(__name__)


class CustomExtensionConfigRail(DeepAgentRail):
    """示例：自定义 Rail，演示钩子生命周期（只读日志，不拦截）。

    ``priority`` 与内置 rail 的约定一致：数值越大越先执行 ``before_*``
    （higher=first）。
    """

    priority = 60

    async def before_invoke(self, ctx: AgentCallbackContext) -> None:
        """invoke 开始时打印回调上下文形态（演示用）。"""
        logger.info(
            "[CustomExtensionConfigRail] before_invoke: ctx=%s",
            type(ctx).__name__,
        )

    async def after_invoke(self, ctx: AgentCallbackContext) -> None:
        """invoke 结束时打印结果类型（演示用）。

        框架回调链只传 ``ctx`` 一个参数；本次回合结果在 ``ctx.inputs.result``。
        """
        inputs = getattr(ctx, "inputs", None)
        result = getattr(inputs, "result", None) if inputs is not None else None
        logger.info("[CustomExtensionConfigRail] after_invoke: result=%s", type(result).__name__)


def register_rails():
    """AGENT_EXTRA_RAILS 注册入口：返回要挂载的 rail 实例（单个或列表均可）。"""
    return [CustomExtensionConfigRail()]
