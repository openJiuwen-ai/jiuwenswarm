# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""skill_protocol 段 flash 侧正文转换纯函数：todo 工具名改写 + todo 禁用删规则。"""

from __future__ import annotations

import re


def _rewrite_todo_names(text: str) -> str | None:
    """Deep 旧 todo 名 → flash 统一 todo(action=…)，三步收敛不引入双括号；无旧名返回 None。"""
    if "todo_create" not in text and "todo_modify" not in text:
        return None

    rewritten = text
    # 任意子动作映射为 modify_action（update/cancel/delete/append 等），避免重复 action 键。
    rewritten = re.sub(
        r'todo_modify\(action="([^"]+)"',
        r'todo(action="modify", modify_action="\1"',
        rewritten,
    )
    # 带括号的其它形态：补 action、不造双括号（todo_modify(x) → todo(action="modify", x)）。
    rewritten = rewritten.replace("todo_modify(", 'todo(action="modify", ')
    rewritten = rewritten.replace("todo_create(", 'todo(action="create", ')
    # 裸名：此时带括号形态已收敛，补 action + 括号不会双括号。
    rewritten = rewritten.replace("todo_modify", 'todo(action="modify")')
    rewritten = rewritten.replace("todo_create", 'todo(action="create")')
    return rewritten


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
        # 旧拼写（shared skill_protocol 源）：todo_modify。
        text = text.replace(
            "先用 `todo_modify` 把所有 `in_progress`/`pending` 项标为 `cancelled`，再回应新请求。",
            "直接回应新请求。",
        )
        # 终态拼写（730 硬编码正文）：todo(action="modify")。
        text = text.replace(
            '先用 `todo(action="modify")` 把所有 `in_progress`/`pending` 项标为 `cancelled`，再回应新请求。',
            "直接回应新请求。",
        )
        text = text.replace(
            "按第 2 条的适用规则处理 todo，不要沿用旧 todo。",
            "不要沿用旧任务步骤。",
        )
        text = text.replace(
            "若新请求需要技能，重新用 `skill_tool` 加载，不要沿用旧 todo。",
            "若新请求需要技能，重新用 `skill_tool` 加载。",
        )
    else:
        text = re.sub(
            r"abandoned: first call\s+`todo_modify` to mark every "
            r"`in_progress`/`pending` item `cancelled`, then respond to the new request\.",
            "abandoned: respond to the new request directly.",
            text,
        )
        # 终态拼写（730 硬编码正文）：todo(action="modify")。
        text = text.replace(
            'first mark all `in_progress`/`pending` items `cancelled` via '
            '`todo(action="modify")`, then respond to the new request.',
            "respond to the new request directly.",
        )
        text = re.sub(
            r"handle todos under the applicable rules in item 2\s+instead of reusing the old one\.",
            "do not reuse the old task steps.",
            text,
        )
        text = text.replace(
            "If the new request needs a skill, reload with `skill_tool`; do not reuse the old todo.",
            "If the new request needs a skill, reload with `skill_tool`.",
        )
    return text


# ── todo 状态纪律消歧（PR 11000：批量更新句删除 + 例外句扩展）──────────────
_BATCH_UPDATE_LINE = {
    "cn": (
        "   - 批量更新仅限补标已完成项的 completed；若同轮已开始执行下一项任务，"
        "必须在同一次 `todo_modify` 里把该项置为 in_progress——"
        "**禁止出现没有任何 in_progress 项的空窗**。\n"
    ),
    "en": (
        "   - Batched updates may only backfill `completed` for finished items. "
        "If you have already started the next task, the same `todo_modify` MUST set it "
        "to `in_progress` — never leave a window where no item is `in_progress`.\n"
    ),
}

_SOLE_ROUND_OLD = {
    "cn": (
        "   - 唯一例外：纯文本最终回复的前一轮。若仍有 `in_progress`，这一轮必须单独调 "
        "`todo_modify`，不要在这一轮写给用户的正文。"
    ),
    "en": (
        "   - The ONLY exception: the turn immediately before the plain-text final reply. "
        "If any item is still `in_progress`, that turn MUST call `todo_modify` alone and must "
        "not contain the user-facing answer."
    ),
}

_SOLE_ROUND_NEW = {
    "cn": (
        "   - 例外（`todo_modify` 可独占一轮）：① 纯文本最终回复的前一轮——若仍有 "
        "`in_progress`，这一轮必须单独调 `todo_modify`，不要在这一轮写给用户的正文；"
        "② 放弃、跳过或取消任务且本轮没有可搭便车的工作工具时（如用户说「不生成 PPT 了」，"
        "或第 9 条的用户打断）——必须立即用 `todo_modify` 标为 `cancelled`，允许独占一轮。"
        "搭便车是省轮次的效率约束，状态正确性优先；其它段若明确要求逐个串行推进，按该段执行。"
    ),
    "en": (
        "   - Exceptions (a standalone `todo_modify` round is allowed): (1) the turn immediately "
        "before the plain-text final reply — if any item is still `in_progress`, that turn MUST "
        "call `todo_modify` alone and must not contain the user-facing answer; (2) abandoning, "
        "skipping or cancelling work when no work tool is available to piggyback on in that round "
        "(e.g. the user says not to generate the PPT, or the user-interruption cases in rule 9) — "
        "you **must** mark it `cancelled` right away, and a standalone round is allowed. "
        "Piggybacking is an efficiency constraint to save rounds; status correctness takes "
        "precedence. If another section explicitly requires strictly serial steps, follow that "
        "section."
    ),
}


def _fix_todo_status_discipline(text: str, language: str) -> tuple[str, bool]:
    """删批量更新句 + 扩例外句，best-effort；返回 (new_text, anchors_complete)。"""
    complete = True

    batch = _BATCH_UPDATE_LINE.get(language)
    if batch and batch in text:
        text = text.replace(batch, "")
    else:
        complete = False

    old = _SOLE_ROUND_OLD.get(language)
    new = _SOLE_ROUND_NEW.get(language)
    if old and new and old in text:
        text = text.replace(old, new)
    else:
        complete = False

    return text, complete


__all__ = ["_fix_todo_status_discipline", "_rewrite_todo_names", "_strip_todo_rules"]
