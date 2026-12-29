"""为用户给出的代码片段添加行号。"""

from openjiuwen.core.foundation.tool import Tool, ToolCard


class NumberReviewLinesTool(Tool):
    def __init__(self):
        super().__init__(ToolCard(
            id="number_review_lines",
            name="number_review_lines",
            description="给代码片段逐行编号，从 1 开始。保留空行和缩进，不执行代码。",
            input_params={
                "type": "object",
                "properties": {"code": {"type": "string", "description": "原始代码片段"}},
                "required": ["code"],
            },
        ))

    async def invoke(self, inputs, **kwargs):
        code = inputs["code"]
        return "\n".join(f"{i} | {line}" for i, line in enumerate(code.splitlines(), 1))

    async def stream(self, inputs, **kwargs):
        yield await self.invoke(inputs, **kwargs)
