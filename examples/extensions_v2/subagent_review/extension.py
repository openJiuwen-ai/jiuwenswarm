"""SubAgent 名单扩展示例，使用 output.subagents 接口。"""

from openjiuwen.core.single_agent import AgentCard
from openjiuwen.harness.schema.deep_agent_spec import BuiltinToolSpec, RailSpec, SubAgentSpec


PROMPT_CN = (
    "你是代码审查子代理 review_agent。只审查用户提供的代码片段，不执行代码。"
    "先阅读 review_checklist，再调用 number_review_lines 给原始代码编号。"
    "引用工具返回的行号，说明问题的触发条件、影响、最小修复和回归用例。"
    "没有代码时请用户提供，未发现可确认的问题时直接说明。"
)
PROMPT_EN = (
    "You are review_agent. Review only the supplied code. Never execute it. "
    "Read review_checklist, then call number_review_lines on the original snippet. "
    "Use the returned line numbers to explain the trigger, impact, minimal fix and regression test. "
    "Ask for code if missing. Say when you find no verifiable issue."
)


class Extension:
    def register(self, registrar):
        registrar.register_event_handler("subagent.dispose", self.dispose, {}, "user")
        registrar.register_event_handler("subagent.register", self.add_reviewer, {}, "user")

    async def dispose(self, event, ops, next_handler):
        output = await next_handler(event)
        for spec in output.subagents:
            if spec.agent_card.name == "plan_agent":
                output.subagents.remove(spec)
                break
        return output

    async def add_reviewer(self, event, ops, next_handler):
        output = await next_handler(event)
        english = event.event_input.language == "en"

        spec = SubAgentSpec(
            agent_card=AgentCard(
                id="review_agent",
                name="review_agent",
                description="Review code snippets for defects." if english else "审查代码片段并给出修复建议。",
            ),
            system_prompt=PROMPT_EN if english else PROMPT_CN,
            max_iterations=20,
            tools=[
                BuiltinToolSpec(
                    type="harness.tool.file",
                    params={
                        "file_path": "tools/number_review_lines.py",
                        "class_name": "NumberReviewLinesTool",
                    },
                ),
            ],
            rails=[
                RailSpec(
                    type="harness.rail.file",
                    params={
                        "file_path": "rails/review_rail.py",
                        "class_name": "ReviewRail",
                    },
                ),
            ],
            skills=["skills/review_checklist"],
        )
        output.subagents.append(spec)
        return output


def create_extension():
    return Extension()
