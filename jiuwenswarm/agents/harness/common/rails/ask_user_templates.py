# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""ask_user 模板引用。

模型调用 ``ask_user(template_id="revise")`` 时，固定题目在这里展开成与手写
``questions`` 相同的结构，再走 StructuredAskUserRail 原有的逐题校验、中断和
作答回收。System Prompt 因此只需保留触发规则，不必携带题目全文。
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

REVISE_TEMPLATE_ID = "revise"

# 与 ask_user_rail 的逐题校验一致：options 只能是 0 个或 2-4 个。
MIN_FOLLOW_UP_OPTIONS = 2
MAX_FOLLOW_UP_OPTIONS = 4


class AskUserTemplateError(ValueError):
    """模型传入的模板参数不合法。str(exc) 是给模型看的说明，不含错误码前缀。"""


@dataclass(frozen=True)
class AskUserTemplate:
    """一张固定卡片：第 1 题给出若干大类，其后每个大类对应一道细化题。"""

    template_id: str
    intro_question: str
    intro_header: str
    # 第 1 题的选项；label 同时是 follow_up_options 的键。
    category_options: tuple[dict[str, str], ...]
    # 以下三项都与 category_options 一一对应。
    follow_up_questions: tuple[str, ...]
    follow_up_headers: tuple[str, ...]
    default_follow_up_options: tuple[tuple[dict[str, str], ...], ...]

    @property
    def category_labels(self) -> tuple[str, ...]:
        return tuple(option["label"] for option in self.category_options)

    def expand(self, follow_up_options: Any = None) -> list[dict[str, Any]]:
        """展开成 ask_user 的 questions；每次调用返回新的对象。"""
        options_by_label = normalize_follow_up_options(follow_up_options, self)
        questions: list[dict[str, Any]] = [
            {
                "question": self.intro_question,
                "header": self.intro_header,
                "multi_select": True,
                "options": [dict(option) for option in self.category_options],
            }
        ]
        for index, label in enumerate(self.category_labels):
            questions.append(
                {
                    "question": self.follow_up_questions[index],
                    "header": self.follow_up_headers[index],
                    "multi_select": True,
                    "options": options_by_label[label],
                }
            )
        return questions


def normalize_follow_up_options(
    raw: Any, template: AskUserTemplate
) -> dict[str, list[dict[str, str]]]:
    """校验模型给出的小点；未给出的大类用模板默认小点补齐。"""
    if raw is None:
        raw = {}
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError as exc:
            raise AskUserTemplateError(
                "follow_up_options must be a JSON object when sent as a string."
            ) from exc
    if not isinstance(raw, Mapping):
        raise AskUserTemplateError(
            "follow_up_options must be an object whose keys are category labels."
        )

    labels = template.category_labels
    unknown_keys = [key for key in raw if key not in labels]
    if unknown_keys:
        raise AskUserTemplateError(
            "follow_up_options has unknown keys: "
            + ", ".join(repr(key) for key in unknown_keys)
            + f". Available keys: {', '.join(labels)}."
        )

    normalized: dict[str, list[dict[str, str]]] = {}
    for index, label in enumerate(labels):
        if label not in raw:
            normalized[label] = [
                dict(option) for option in template.default_follow_up_options[index]
            ]
            continue
        items = raw[label]
        path = f"follow_up_options.{label}"
        if not isinstance(items, list):
            raise AskUserTemplateError(
                f"{path} must be an array of {MIN_FOLLOW_UP_OPTIONS}-"
                f"{MAX_FOLLOW_UP_OPTIONS} option objects."
            )
        if not MIN_FOLLOW_UP_OPTIONS <= len(items) <= MAX_FOLLOW_UP_OPTIONS:
            raise AskUserTemplateError(
                f"{path} must contain {MIN_FOLLOW_UP_OPTIONS}-"
                f"{MAX_FOLLOW_UP_OPTIONS} items; received {len(items)}."
            )
        normalized[label] = [
            _normalize_option(item, f"{path}[{option_index}]")
            for option_index, item in enumerate(items)
        ]
    return normalized


def _normalize_option(item: Any, path: str) -> dict[str, str]:
    if not isinstance(item, Mapping):
        raise AskUserTemplateError(f"{path} must be an object with a label.")
    label = item.get("label")
    if not isinstance(label, str) or not label.strip():
        raise AskUserTemplateError(
            f"{path}.label is required and must be a non-empty string."
        )
    description = item.get("description")
    if description is not None and not isinstance(description, str):
        raise AskUserTemplateError(
            f"{path}.description must be a string when provided."
        )
    option = {"label": label.strip()}
    if description is not None:
        option["description"] = description
    return option


_REVISE_CATEGORY_LABELS = ("内容", "设计", "结构", "细节")


def _revise_template() -> AskUserTemplate:
    return AskUserTemplate(
        template_id=REVISE_TEMPLATE_ID,
        intro_question="你想再改哪些方面？（可多选）",
        intro_header="再改方向",
        category_options=(
            {"label": "内容", "description": "文字、数据、论据、案例、信息"},
            {"label": "设计", "description": "版式、配色、风格、模板"},
            {"label": "结构", "description": "顺序、层级、篇幅、章节、页面增删"},
            {"label": "细节", "description": "措辞、文风、语气、术语、格式"},
        ),
        follow_up_questions=tuple(
            f"「{label}」类想再改哪些小点？（可多选）"
            for label in _REVISE_CATEGORY_LABELS
        ),
        follow_up_headers=tuple(f"{label}细化" for label in _REVISE_CATEGORY_LABELS),
        default_follow_up_options=(
            (
                {"label": "论点补充", "description": "加强或新增论点"},
                {"label": "数据更新", "description": "更新/替换数据"},
                {"label": "案例替换", "description": "换用更贴切案例"},
                {"label": "受众侧重", "description": "调整面向受众"},
            ),
            (
                {"label": "风格切换", "description": "整体风格切换"},
                {"label": "版式调整", "description": "排版/布局调整"},
                {"label": "配色配图", "description": "配色/配图风格"},
                {"label": "模板切换", "description": "换用其他模板"},
            ),
            (
                {"label": "章节增删", "description": "章节/页面/段落增删"},
                {"label": "顺序调整", "description": "重新排序"},
                {"label": "层级拆合", "description": "层级合并/拆分"},
                {"label": "篇幅增减", "description": "扩充/精简篇幅"},
            ),
            (
                {"label": "措辞润色", "description": "用词/措辞打磨"},
                {"label": "术语统一", "description": "术语/命名统一"},
                {"label": "格式修正", "description": "格式/标点修正"},
                {"label": "文风调整", "description": "文风/语气调整"},
            ),
        ),
    )


ASK_USER_TEMPLATES: dict[str, AskUserTemplate] = {REVISE_TEMPLATE_ID: _revise_template()}

FOLLOW_UP_OPTION_ITEM_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "label": {
            "type": "string",
            "minLength": 1,
            "description": "Display text for this option (1-5 words).",
        },
        "description": {
            "type": "string",
            "description": "Explanation of what this option means.",
        },
    },
    "required": ["label"],
}

_TEMPLATE_DESCRIPTIONS = {
    "cn": {
        "template_id": "固定问题模板的 id。传入后由服务端展开题目，不要再传 `questions`。",
        "follow_up_options": (
            "可选。键为第 1 题的大类 label，值为该大类细化题的小点数组"
            "（2-4 项，label 必填、description 可选）。请按上轮产物和用户情况给出；"
            "未给出的大类使用模板默认小点。"
        ),
        "tool_suffix": (
            "\n3. 模板引用：传 `query` + `template_id` —— 服务端按模板展开固定问题，"
            "不要再传 `questions`；可用 `follow_up_options` 给出各细化题的小点。"
        ),
    },
    "en": {
        "template_id": (
            "Id of a fixed question template. The server expands it; "
            "do not also pass `questions`."
        ),
        "follow_up_options": (
            "Optional. Keys are the category labels of the first question; values are "
            "the follow-up options for that category (2-4 items, `label` required, "
            "`description` optional). Categories you omit use the template defaults."
        ),
        "tool_suffix": (
            "\n3. Template reference: pass `query` + `template_id` — the server expands "
            "the fixed questions, so do not also pass `questions`; use "
            "`follow_up_options` to supply the follow-up options."
        ),
    },
}


def template_input_properties(
    templates: Mapping[str, AskUserTemplate], language: str = "cn"
) -> dict[str, Any]:
    """返回要并入 ask_user input_params.properties 的两个参数；无模板时返回空字典。

    follow_up_options 的 properties 只按第一个模板的大类生成，当前仅支持单模板。
    引入第二个模板时需改为按 template_id 分别声明。
    """
    if not templates:
        return {}
    texts = _TEMPLATE_DESCRIPTIONS["en" if language == "en" else "cn"]
    first_template = next(iter(templates.values()))
    return {
        "template_id": {
            "type": "string",
            "enum": list(templates),
            "description": texts["template_id"],
        },
        "follow_up_options": {
            "type": "object",
            "description": texts["follow_up_options"],
            "properties": {
                label: {
                    "type": "array",
                    "minItems": MIN_FOLLOW_UP_OPTIONS,
                    "maxItems": MAX_FOLLOW_UP_OPTIONS,
                    "items": FOLLOW_UP_OPTION_ITEM_SCHEMA,
                }
                for label in first_template.category_labels
            },
        },
    }


def template_description_suffix(
    templates: Mapping[str, AskUserTemplate], language: str = "cn"
) -> str:
    """返回要追加到工具说明末尾的一段话；无模板时返回空字符串。"""
    if not templates:
        return ""
    texts = _TEMPLATE_DESCRIPTIONS["en" if language == "en" else "cn"]
    return texts["tool_suffix"]
