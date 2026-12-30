# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Example agent.spec.build package for AgentServer."""

import logging

from openjiuwen.core.foundation.tool import tool
from openjiuwen.harness.rails.base import DeepAgentRail


class ReviewRail(DeepAgentRail):
    async def before_invoke(self, ctx):
        logging.getLogger(__name__).info("Example ReviewRail invoked")


def build_text_length():
    @tool(name="demo_text_length")
    def text_length(text: str) -> int:
        """Count Unicode characters in text. 统计文本中的 Unicode 字符数。"""
        return len(text)

    return text_length


class Extension:
    def register(self, registrar):
        registrar.register_event_handler("agent.spec.build", self.build_spec, {}, "user")

    async def build_spec(self, event, ops, next_handler):
        output = await next_handler(event)
        output.spec.max_iterations = 100
        output.spec.completion_timeout = 1800
        output.rail_factories["ReviewRail"] = ReviewRail
        output.tool_factories["demo_text_length"] = build_text_length
        return output


def create_extension():
    return Extension()
