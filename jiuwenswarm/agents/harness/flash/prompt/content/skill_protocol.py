# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""skill_protocol 段 flash 侧正文转换纯函数：todo 禁用删规则。

730 / 45 段正文已终态化（todo 工具名直接用 ``todo(action=…)``、todo 消歧已 bake 进
``content/skill.py``），本模块只留 todo 禁用时的运行时条件分支：删「必须使用 todo」
整条（规则 2）+ 规则 9 引用改中性。
"""

from __future__ import annotations

import re


def _strip_todo_rules(text: str, language: str) -> str | None:
    """todo 禁用时删「必须使用 todo」整条（规则 2）+ 规则 9 引用改中性；锚点缺失返回 None。"""
    if language == "cn":
        rule2 = "2. **必须使用 todo**："
        rule3 = "\n3. **严格顺序**"
        neutral2 = "2. **无需维护 todo**：当前环境未启用 todo 工具，本任务无需创建或更新 todo 列表。"
    else:
        rule2 = "2. **Use todo (mandatory)**:"
        rule3 = "\n3. **Strict order**"
        neutral2 = (
            "2. **No todo needed**: the todo tool is disabled in this environment; "
            "do not create or update a todo list for this task."
        )

    idx2 = text.find(rule2)
    idx3 = text.find(rule3)
    if idx2 < 0 or idx3 < 0 or idx2 >= idx3:
        return None
    text = text[:idx2] + neutral2 + text[idx3:]

    if language == "cn":
        text = text.replace(
            "先用 `todo(action=\"modify\")` 把所有 `in_progress`/`pending` 项标为 `cancelled`，再回应新请求。",
            "直接回应新请求。",
        )
        text = text.replace(
            "不要沿用旧 todo。",
            "不要沿用旧任务步骤。",
        )
    else:
        text = re.sub(
            r"abandoned: first call\s+`todo\(action=\"modify\"\)` to mark every "
            r"`in_progress`/`pending` item `cancelled`, then respond to the new request\.",
            "abandoned: respond to the new request directly.",
            text,
        )
        text = text.replace(
            "do not reuse the old todos.",
            "do not reuse the old task steps.",
        )
    return text


__all__ = [
    "_strip_todo_rules",
]
