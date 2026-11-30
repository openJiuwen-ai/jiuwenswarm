# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""技能执行规范（skill_protocol 段）的 flash 侧正文转换纯函数。

从 :class:`FlashSkillProtocolRail` 拆出：旧 todo 工具名 → flash 统一 ``todo(action=…)``，
及 todo 禁用时删除「必须使用 todo」整条。两者都是带守卫的定向改写，返回 ``None`` 表示
守卫命中（上游已改文案/锚点缺失），调用方保留原段不盲改。
"""

from __future__ import annotations

import re


def _rewrite_todo_names(text: str) -> str | None:
    """把 Deep 旧 todo 工具名改成 flash 统一 ``todo(action=…)``。

    顺序敏感，分三步收敛、均不引入双括号：
    1. 示例里的 ``todo_modify(action="update", …)``——旧子动作名映射为 ``modify_action``；
    2. 带括号的其它形态——只收敛函数名并补 ``action``（``todo_modify(x)`` →
       ``todo(action="modify", x)``，而非 ``todo(action="modify")(x)``）；
    3. 裸名（不带 ``(``）——补 ``action`` + 括号（此时带括号形态已收敛，不会双括号）。
    返回 ``None`` 表示旧工具名已不存在（上游已改/已移除），调用方保留原段不盲改。
    """
    if "todo_create" not in text and "todo_modify" not in text:
        return None

    rewritten = text
    rewritten = rewritten.replace(
        'todo_modify(action="update"',
        'todo(action="modify", modify_action="update"',
    )
    rewritten = rewritten.replace("todo_modify(", 'todo(action="modify", ')
    rewritten = rewritten.replace("todo_create(", 'todo(action="create", ')
    rewritten = rewritten.replace("todo_modify", 'todo(action="modify")')
    rewritten = rewritten.replace("todo_create", 'todo(action="create")')
    return rewritten


def _strip_todo_rules(text: str, language: str) -> str | None:
    """todo 禁用时删掉「必须使用 todo」整条（规则 2）并把规则 9 的 todo 引用改中性。

    锚点守卫：规则 2 的起止锚点任一缺失即返回 ``None``（调用方保留原正文），避免
    上游改文案后盲删导致整段丢失。规则 9 的引用替换是 best-effort——替换不到就
    保留原句、不抛错。
    """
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
            "先用 `todo_modify` 把所有 `in_progress`/`pending` 项标为 `cancelled`，再回应新请求。",
            "直接回应新请求。",
        )
        text = text.replace(
            "按第 2 条的适用规则处理 todo，不要沿用旧 todo。",
            "不要沿用旧任务步骤。",
        )
    else:
        text = re.sub(
            r"abandoned: first call\s+`todo_modify` to mark every "
            r"`in_progress`/`pending` item `cancelled`, then respond to the new request\.",
            "abandoned: respond to the new request directly.",
            text,
        )
        text = re.sub(
            r"handle todos under the applicable rules in item 2\s+instead of reusing the old one\.",
            "do not reuse the old task steps.",
            text,
        )
    return text


# ── todo 状态纪律消歧（PR 11000：批量更新句删除 + 例外句扩展）──────────────
_BATCH_UPDATE_LINE = {
    "cn": "   - 可在连续推进多个任务后用一次 `todo_modify` 统一批量更新状态。\n",
    "en": (
        "   - You may run several tasks back-to-back and update statuses in a single "
        "batched `todo_modify`.\n"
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
    """对 skill_protocol 正文做 todo 状态纪律消歧，返回 ``(new_text, anchors_complete)``。

    best-effort：锚点缺失时不改动该处（不抛错、不阻断后续工具名改写）。``anchors_complete``
    为 True 表示两处锚点都已命中，供调用方区分「正常改写」与「上游漂移」。
    """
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
