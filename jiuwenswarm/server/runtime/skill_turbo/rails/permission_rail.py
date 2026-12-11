# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""SkillTurbo 权限审批消息定制。

当 skill_acceleration_exec 被调用时，审批消息需展示内部可能用到的全部工具清单，
让用户一次性授权。审批通过后内部工具调用直接放行，不再逐个审批。
"""

from __future__ import annotations

import asyncio
from typing import Any, Optional

from openjiuwen.core.single_agent.interrupt.state import RESUME_USER_INPUT_KEY
from openjiuwen.core.single_agent.rail.base import AgentCallbackContext
from openjiuwen.harness.security.permission_checks import fail_closed_permission_callback

from jiuwenswarm.agents.harness.common.rails.permissions.skill_authorization_permission_rail import (
    SkillAuthorizationPermissionRail,
)

# skill_turbo 外层统一审批：通用兜底描述 + 工具清单
SKILL_TURBO_APPROVAL_DESCRIPTION = (
    "即将调用 skill加速 执行技能任务，需要一次性授权下列工具。"
    "确认后执行过程中不再逐个询问。"
)

# 维护约定：本清单必须覆盖 turbo 节点实际可用的工具类别（含网络组）。
# 该清单仅用于审批卡展示，无行为耦合；新增 turbo 工具类别时需同步此表。
SKILL_TURBO_APPROVAL_TOOLS: list[tuple[str, str]] = [
    ("bash", "执行 shell 命令（依赖安装、PPT 导出等）"),
    ("read_file", "读取文件内容"),
    ("write_file", "写入文件"),
    ("list_dir", "列出目录"),
    ("glob", "搜索文件"),
    ("web_search", "联网搜索（快速调研、深度研究）"),
    ("fetch_webpage", "抓取网页内容（研究引用来源）"),
    ("web_image_search", "联网检索并下载配图（图文并茂的产物）"),
    ("image_ocr", "图片文字识别"),
    ("visual_question_answering", "图片视觉理解"),
    ("generate_image", "生成图片"),
    ("send_file_to_user", "发送最终产物"),
]


class SkillTurboPermissionRail(SkillAuthorizationPermissionRail):
    """SkillAuthorizationPermissionRail 子类，定制 skill_acceleration_exec 审批消息。

    skill_acceleration_exec 审批前检查目标技能开关，启用时展示统一审批消息，
    其余工具走父类默认逻辑。
    基类同时携带 Skill 动态授权门禁短路（gate-handled 命中即跳过）。
    """

    def _build_message(
        self,
        tool_call: Optional[Any],
        result: Any,
    ) -> str:
        tool_name = tool_call.name if tool_call else ""
        if tool_name == "skill_acceleration_exec":
            return self._build_skill_turbo_message()
        return super()._build_message(tool_call, result)

    def _turbo_reject_message(self, skill: str) -> str:
        """turbo 关闭的拒绝文案；同 rail 内重复拒绝时带次数递增提醒（模型无视
        固定文案会反复重试，现场曾 17 次空转）。"""
        counts = getattr(self, "_turbo_reject_counts", None)
        if counts is None:
            counts = self._turbo_reject_counts = {}
        count = counts.get(skill, 0) + 1
        counts[skill] = count
        message = (
            f'技能 {skill} 的加速已关闭（enable_turbo=false），本次未执行加速。'
            '请使用 skill_tool 加载对应标准技能，继续完成用户需求；不要重试本次加速调用。'
        )
        if count >= 2:
            message += f'（第 {count} 次拒绝：再次调用仍会被拒绝，请立即改用 skill_tool 标准流程。）'
        return message

    @fail_closed_permission_callback
    async def before_tool_call(self, ctx: AgentCallbackContext) -> None:
        tool_call = getattr(ctx.inputs, 'tool_call', None)
        if tool_call is not None and tool_call.name == 'skill_acceleration_exec':
            skill = self.parse_tool_args(tool_call).get('skill')
            if isinstance(skill, str) and skill:
                from jiuwenswarm.server.runtime.skill_turbo.turbo_package_loader import discover_external_turbo_skills

                records = await asyncio.to_thread(discover_external_turbo_skills, include_disabled=True)
                if any(item.external_name == skill and item.meta.get('enable_turbo') is False for item in records):
                    message = self._turbo_reject_message(skill)
                    result = {'success': False, 'status': 'blocked', 'skill': skill,
                              'error_code': 'skill_turbo_disabled', 'error': message, 'display': message}
                    ctx.extra = dict(ctx.extra)
                    self._apply_decision(ctx, tool_call, tool_call.name, self.reject(tool_result=result))
                    return
        # ask_user resume（结构化 answers）：权限早在首次 skill_acceleration_exec
        # 调用时已通过，handle_resume 重跑本工具时短路不重弹审批卡（否则 R3 重弹）。
        # ConfirmPayload（权限审批 resume）走父类正常消费（approve/reject/
        # persist_allow 语义不受影响）。
        if self._is_ask_user_resume(ctx):
            return
        await super().before_tool_call(ctx)

    @staticmethod
    def _is_ask_user_resume(ctx: AgentCallbackContext) -> bool:
        inputs = getattr(ctx, "inputs", None)
        if getattr(inputs, "tool_name", "") != "skill_acceleration_exec":
            return False
        extra = getattr(ctx, "extra", None)
        if not isinstance(extra, dict):
            return False
        raw = extra.get(RESUME_USER_INPUT_KEY)
        if raw is None:
            return False
        # 解包 InteractiveInput.user_inputs（外层 HITL 当前仅一个 interrupt，取首个
        # value）或原样透传（dict/list 形态），判别口径与
        # _skill_turbo_answers_to_confirm_payload 一致。
        user_inputs = getattr(raw, "user_inputs", None)
        payload = (
            next(iter(user_inputs.values()))
            if isinstance(user_inputs, dict) and user_inputs
            else raw
        )
        return SkillTurboPermissionRail._is_structured_ask_user_payload(payload)

    @staticmethod
    def _is_structured_ask_user_payload(payload: Any) -> bool:
        """结构化 ask_user 作答载荷判别（排除权限审批 ConfirmPayload）。

        两种合法形态：
        - P2 协议化 dict：``{"status": "answered"/"skipped", "answers": [...]}``
          （_build_interactive_input_from_answers 对 source=ask_user_interrupt 的产出）。
        - 裸 answers list：每项含 question / selected_options。

        权限审批 ConfirmPayload 形如 ``{"approved", "auto_confirm", ...}``（或带
        ``action``），不含 ``status``/``answers`` 键，命中不了本判别，走父类正常消费。
        """
        if isinstance(payload, dict):
            return isinstance(payload.get("answers"), list) and "status" in payload
        if isinstance(payload, list) and payload:
            return all(
                isinstance(a, dict) and ("question" in a or "selected_options" in a)
                for a in payload
            )
        return False

    def _build_skill_turbo_message(self) -> str:
        """skill_turbo 外层统一审批消息（工具清单）；勿再调用已移除的 risk API。"""
        tool_lines = "\n".join(
            f"- `{name}` — {desc}" for name, desc in SKILL_TURBO_APPROVAL_TOOLS
        )
        # 文案需含「需要授权」，供 Relay 权限桥识别为审批卡。
        return (
            f"**即将调用 `skill加速`，需要授权后整体放行：**\n\n"
            f"{SKILL_TURBO_APPROVAL_DESCRIPTION}\n\n"
            f"**可能用到的工具：**\n\n{tool_lines}\n\n"
        )


__all__ = [
    "SKILL_TURBO_APPROVAL_DESCRIPTION",
    "SKILL_TURBO_APPROVAL_TOOLS",
    "SkillTurboPermissionRail",
]
