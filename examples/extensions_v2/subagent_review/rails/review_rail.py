"""只记录子代理和工具调用的开始，不在日志中打印用户代码。"""

import logging

from openjiuwen.harness.rails.base import DeepAgentRail


logger = logging.getLogger(__name__)


class ReviewRail(DeepAgentRail):
    async def before_invoke(self, ctx):
        logger.info("ReviewRail invoked by review_agent")

    async def before_tool_call(self, ctx):
        if getattr(ctx.inputs, "tool_name", None) == "number_review_lines":
            logger.info("ReviewRail calling number_review_lines")
