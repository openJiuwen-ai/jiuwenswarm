# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Extended AskUserRail that supports structured questions with options.

The upstream AskUserRail (from openjiuwen) only accepts a plain `query` string.
This subclass extends the `ask_user` tool schema with an optional `questions`
parameter, allowing the LLM to present multi-choice options to the user.

When `questions` is provided, the interrupt payload includes structured
question data that the frontend TUI renders as clickable options instead
of a free-text input box.

The key mechanism: ToolCallInterruptRequest.tool_args preserves the original
tool call arguments (including `questions`). The interrupt_helpers pipeline
extracts questions from tool_args so the frontend can render them.
"""

from __future__ import annotations

import json
import logging
import uuid
from typing import Any, Iterable, Mapping, Optional

from pydantic import BaseModel, Field

from openjiuwen.core.foundation.llm.schema.tool_call import ToolCall
from openjiuwen.core.foundation.tool import Tool
from openjiuwen.core.foundation.tool.base import ToolCard
from openjiuwen.core.single_agent.interrupt import InterruptRequest
from openjiuwen.core.single_agent.interrupt.state import (
    INTERRUPTION_KEY,
    ToolInterruptionState,
)
from openjiuwen.core.single_agent.rail import AgentCallbackContext
from openjiuwen.harness.prompts import resolve_language
from openjiuwen.harness.rails.interrupt.ask_user_rail import (
    AskUserPayload,
    AskUserRail,
)
from openjiuwen.harness.rails.interrupt.interrupt_base import (
    InterruptDecision,
)

from jiuwenswarm.agents.harness.common.rails.ask_user_contract import (
    MAX_STRUCTURED_QUESTIONS,
)

logger = logging.getLogger(__name__)


def _is_saved_pending_tool_call(
    ctx: AgentCallbackContext,
    tool_call: Optional[ToolCall],
) -> bool:
    """Use Core's persisted interruption state to identify sparse replay."""
    session = getattr(ctx, "session", None)
    get_state = getattr(session, "get_state", None)
    if tool_call is None or not callable(get_state):
        return False
    state = get_state(INTERRUPTION_KEY)
    if not isinstance(state, ToolInterruptionState):
        return False
    call_id = str(tool_call.id or "")
    return bool(
        call_id
        and any(
            call_id in entry.interrupt_requests
            for entry in state.interrupted_tools.values()
        )
    )


def _ctx_session_id(ctx: AgentCallbackContext) -> str:
    """Read the host session id from a rail callback context."""
    session = getattr(ctx, "session", None)
    if session is None:
        return ""
    for attr_name in ("get_session_id", "session_id"):
        attr = getattr(session, attr_name, None)
        try:
            value = attr() if callable(attr) else attr
        except Exception:
            value = None
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _unattended_cron_turn(ctx: AgentCallbackContext) -> bool:
    """Whether this turn is unattended cron, matching permission-rail detection.

    Enterprise cron now runs on the Web identity, so channel alone is not
    enough. The current request ``metadata.cron``, ``__cron__``, or a
    ``cron-`` host request id all count. A later ordinary message on the
    same session is interactive again.
    """
    from jiuwenswarm.agents.harness.common.a4p.execution_context import (
        AUTHORIZATION_EXECUTION_CONTEXTS,
    )
    from jiuwenswarm.agents.harness.common.rails.permissions.tool_permission_context import (
        TOOL_PERMISSION_CHANNEL_ID,
        TOOL_PERMISSION_REQUEST_ID,
    )

    session_id = _ctx_session_id(ctx)
    execution_context = AUTHORIZATION_EXECUTION_CONTEXTS.get(session_id)
    host_request_id = str(TOOL_PERMISSION_REQUEST_ID.get() or "").strip()
    if execution_context is None and host_request_id:
        execution_context = AUTHORIZATION_EXECUTION_CONTEXTS.get_by_request_id(
            host_request_id
        )

    channel = str(TOOL_PERMISSION_CHANNEL_ID.get() or "").strip()
    metadata: dict[str, Any] = {}
    if execution_context is not None:
        if execution_context.channel_id:
            channel = str(execution_context.channel_id).strip()
        if isinstance(execution_context.metadata, dict):
            metadata = execution_context.metadata
        if execution_context.request_id:
            host_request_id = str(execution_context.request_id).strip()

    if channel == "__cron__":
        return True
    if metadata.get("cron"):
        return True
    if host_request_id.startswith("cron-"):
        return True
    return False


_CRON_ASK_USER_REJECT = (
    "[CRON_INTERACTION_UNAVAILABLE] Unattended scheduled execution cannot "
    "ask the user. Continue with the information already available, write "
    "the assumptions and missing details into the report, and do not call "
    "ask_user again."
)

# ---------------------------------------------------------------------------
# Extended input schema
# ---------------------------------------------------------------------------


def _build_questions_item_schema(language: str) -> dict[str, Any]:
    english = language == "en"
    option_item = {
        "type": "object",
        "properties": {
            "label": {
                "type": "string",
                "minLength": 1,
                "description": "Display text for this option (1-5 words)." if english else "选项名称，简短易懂。",
            },
            "description": {
                "type": "string",
                "description": "Explanation of what this option means." if english else "说明选项的含义。",
            },
            "preview": {
                "type": "string",
                "description": (
                    "Optional markdown/fenced artifact comparison; shown for single-select, ignored for "
                    "multi-select."
                    if english else "可用 Markdown 或代码块对比产物，只在单选时展示。"
                ),
            },
        },
        "required": ["label"],
    }
    return {
        "type": "object",
        "properties": {
            "question": {
                "type": "string",
                "minLength": 1,
                "description": "The question to present to the user." if english else "向用户展示的问题。",
            },
            "header": {
                "type": "string",
                "description": "A short label displayed as a chip/tag." if english else "显示在界面上的简短标签。",
            },
            "options": {
                "description": "Available choices for this question (2-4 items)." if english else "本题可选答案（2–4 项）。",
                # Moonshot/Kimi 的 flavored JSON Schema 校验器要求：parent schema 里
                # 不得同时存在 type 与 anyOf，type 必须写进 anyOf 的每个分支
                # （报错 "type should be defined in anyOf items instead of the parent
                # schema"）。语义不变：数组元素由 items 约束（object + required label），
                # 数量由 anyOf 约束（0 个，或 2-4 个）。Google Gemini 还要求
                # 每个 array 分支自己声明 items，不能只在 anyOf 的父级声明。
                "anyOf": [
                    {
                        "type": "array",
                        "items": option_item,
                        "maxItems": 0,
                    },
                    {
                        "type": "array",
                        "items": option_item,
                        "minItems": 2,
                        "maxItems": 4,
                    },
                ],
            },
            "multi_select": {
                "type": "boolean",
                "default": False,
                "description": "Allow multiple selections instead of just one." if english else "允许选择多个答案。",
            },
        },
        "required": ["question"],
    }


_QUESTIONS_ITEM_SCHEMA = _build_questions_item_schema("en")

EXTENDED_INPUT_PARAMS_EN: dict[str, Any] = {
    "type": "object",
    "properties": {
        "query": {
            "type": "string",
            "description": "The question to present to the user (required).",
        },
        "questions": {
            "type": "array",
            "description": "Up to 4 questions. Omit options for text; otherwise 2–4 choices plus Other.",
            "items": _QUESTIONS_ITEM_SCHEMA,
            "maxItems": MAX_STRUCTURED_QUESTIONS,
        },
    },
    "required": ["query"],
}

EXTENDED_INPUT_PARAMS_CN: dict[str, Any] = {
    "type": "object",
    "properties": {
        "query": {
            "type": "string",
            "description": "向用户展示的问题（必填）。",
        },
        "questions": {
            "type": "array",
            "description": "最多 4 题。自由输入题省略 options，否则给 2–4 个选项，用户也可选「其他」。",
            "items": _build_questions_item_schema("cn"),
            "maxItems": MAX_STRUCTURED_QUESTIONS,
        },
    },
    "required": ["query"],
}

_EXTENDED_DESCRIPTION_EN: str = (
    "Request user input: query alone for text; add questions for structured choices (max 4). Omit "
    "options for text; otherwise 2–4 options, with Other available. Optional markdown preview helps "
    "compare artifacts in single-select only."
)

_EXTENDED_DESCRIPTION_CN: str = (
    "向用户提问。只传 query 时收自由输入，添加 questions 可提供结构化选项（最多 4 题）。"
    "自由输入题省略 options，否则给 2–4 个选项，用户也可选「其他」。"
    "单选时可用 Markdown preview 帮助用户比较产物。"
)

# ---------------------------------------------------------------------------
# Structured answer payload
# ---------------------------------------------------------------------------


class StructuredAskUserPayload(BaseModel):
    """Payload for structured user answers."""

    answers: dict[str, str | list[str]] = Field(
        default_factory=dict,
        description=(
            "Mapping of question text to selected option label(s). "
            "Value is a str for single-select, or list[str] for multi-select."
        ),
    )


# ---------------------------------------------------------------------------
# Extended AskUserTool
# ---------------------------------------------------------------------------


class StructuredAskUserTool(Tool):
    """AskUser tool with extended schema supporting structured questions."""

    def __init__(self, language: str = "cn", agent_id: Optional[str] = None):
        input_params = (
            EXTENDED_INPUT_PARAMS_EN if language == "en" else EXTENDED_INPUT_PARAMS_CN
        )
        description = (
            _EXTENDED_DESCRIPTION_EN if language == "en" else _EXTENDED_DESCRIPTION_CN
        )
        final_tool_id = (
            f"ask_user_{agent_id}" if agent_id else f"ask_user_{uuid.uuid4().hex}"
        )
        card = ToolCard(
            id=final_tool_id,
            name="ask_user",
            description=description,
            input_params=input_params,
        )
        super().__init__(card)

    async def invoke(self, query, questions=None, **kwargs):
        return {}

    async def stream(self, query, questions=None, **kwargs):
        yield {}


# ---------------------------------------------------------------------------
# StructuredAskUserRail
# ---------------------------------------------------------------------------


class StructuredAskUserRail(AskUserRail):
    """Extended AskUserRail that supports structured questions with options.

    When the LLM calls `ask_user` with a `questions` parameter, this rail
    injects the structured question data into the interrupt payload so the
    frontend TUI can render clickable options instead of a free-text input.

    The mechanism relies on ToolCallInterruptRequest.tool_args preserving
    the original tool call arguments. interrupt_helpers._extract_questions_from_value()
    checks tool_args for a `questions` field and converts it to frontend format.
    """

    def __init__(
        self,
        tool_names: Optional[Iterable[str]] = None,
        language: Optional[str] = None,
        *,
        strict_continuation_contract: bool = False,
    ):
        super().__init__(tool_names=tool_names)
        self._structured_tools: list[StructuredAskUserTool] = []
        self._language = language
        self.set_strict_continuation_contract(strict_continuation_contract)

    def set_strict_continuation_contract(self, enabled: bool) -> None:
        """Enable the stricter Smart Approval continuation input contract."""
        if not isinstance(enabled, bool):
            raise TypeError("strict continuation contract flag must be bool")
        self._strict_continuation_contract = enabled

    def init(self, agent):
        """Register the extended ask_user tool with structured questions schema."""
        language = self._language or resolve_language()
        agent_id = getattr(getattr(agent, "card", None), "id", None)
        tool = StructuredAskUserTool(language=language, agent_id=agent_id)
        self._structured_tools = [tool]

        # Unified registration: add_ability qualifies the stateful tool id to
        # ``{name}_{owner_id}`` and binds it in the resource manager, so
        # teardown_tools drops it at round-end instead of leaking a bare id that
        # refresh-warns on the next native rebuild.
        for tool in self._structured_tools:
            agent.ability_manager.add_ability(tool.card, tool)

    def uninit(self, agent):
        """Remove the extended ask_user tool."""
        if not hasattr(agent, "ability_manager"):
            self._structured_tools = []
            return
        for tool in self._structured_tools:
            name = getattr(tool.card, "name", None)
            if name:
                # Mirror add_ability: removes the agent-qualified id from both
                # this manager and the shared resource manager.
                agent.ability_manager.remove_ability(name)
        self._structured_tools = []

    def get_structured_tools(self) -> list[StructuredAskUserTool]:
        """Return the list of registered structured tools."""
        return self._structured_tools

    async def before_tool_call(self, ctx: AgentCallbackContext) -> None:
        """Do not reopen a call already rejected by a higher-priority rail."""
        tool_call = getattr(ctx.inputs, "tool_call", None)
        call_id = str(getattr(tool_call, "id", "") or "")
        skipped = ctx.extra.get("_skip_tool_calls")
        if call_id and isinstance(skipped, Mapping):
            if skipped.get(call_id) is True and getattr(ctx.inputs, "tool_msg", None) is not None:
                return
        await super().before_tool_call(ctx)

    async def resolve_interrupt(
        self,
        ctx: AgentCallbackContext,
        tool_call: Optional[ToolCall],
        user_input: Optional[Any],
        auto_confirm_config: Optional[dict] = None,
    ) -> InterruptDecision:
        """Handle interrupt resolution with structured answer support.

        For structured questions: user_input contains a dict with an `answers`
        key mapping question text → selected option label. We convert this to
        a rejection with the answer text.

        For plain query: delegate to parent class behavior (AskUserPayload).

        每条拒绝信息都必须给出应当改成什么，而不只是指出哪里错了。

        Every rejection below states the remedy as well as the fault. A
        rejection from here never reaches a person: it is handed back to the
        model as the tool result, and the model's only move is to call the tool
        again. A message that names what was wrong without naming what to send
        instead gives it nothing new to write, so the retry carries identical
        arguments -- and repeated identical tool calls are what the loop
        detector ends the run over, with its abort text delivered to the user in
        place of an answer. Quoting the shape to send is what breaks that cycle,
        so a rejection added later should quote one too.
        """
        from jiuwenswarm.runtime.client_tools import supports_host_approval
        if not supports_host_approval(ctx, self):
            return self.reject(tool_result="[INTERACTION_UNAVAILABLE] Ask the user in ordinary text on this channel.")
        if _unattended_cron_turn(ctx):
            return self.reject(tool_result=_CRON_ASK_USER_REJECT)
        strict_initial_request = (
            self._strict_continuation_contract
            and user_input is None
            and not _is_saved_pending_tool_call(ctx, tool_call)
        )
        args = self._parse_tool_args(tool_call)
        raw_questions = args.get("questions")
        if "questions" in args and not isinstance(raw_questions, list):
            return self.reject(
                tool_result=(
                    "[INVALID_ARGUMENT] questions must be an array of question "
                    "objects. Send it as a JSON array, e.g. questions: "
                    '[{"question": "Which one?", "options": [{"label": "A"}, '
                    '{"label": "B"}]}]. To ask a single free-text question '
                    "instead, omit questions entirely and send only query."
                )
            )
        questions_data = raw_questions if raw_questions else None
        if (
            questions_data is not None
            and len(questions_data) > MAX_STRUCTURED_QUESTIONS
        ):
            return self.reject(
                tool_result=(
                    "[INVALID_ARGUMENT] ask_user accepts at most "
                    f"{MAX_STRUCTURED_QUESTIONS} questions per call; "
                    f"received {len(questions_data)}. "
                    "Call ask_user again with the first "
                    f"{MAX_STRUCTURED_QUESTIONS} questions, and ask the "
                    "remaining ones in a further call once these are answered."
                )
            )

        for question_index, question in enumerate(questions_data or []):
            if not isinstance(question, Mapping):
                return self.reject(
                    tool_result=(
                        f"[INVALID_ARGUMENT] questions[{question_index}] "
                        "must be an object. Replace it with an object carrying "
                        "the question text, plus 2-4 options when the answer is "
                        'a choice, e.g. {"question": "Which one?", "options": '
                        '[{"label": "A"}, {"label": "B"}]}.'
                    )
                )
            question_text = question.get("question")
            if not isinstance(question_text, str) or not question_text.strip():
                return self.reject(
                    tool_result=(
                        f"[INVALID_ARGUMENT] questions[{question_index}].question "
                        "is required and must be a non-empty string. Add the "
                        'sentence to put to the user, e.g. "question": "Which '
                        'branch should the fix go on?".'
                    )
                )
            if "header" in question and not isinstance(question["header"], str):
                return self.reject(
                    tool_result=(
                        f"[INVALID_ARGUMENT] questions[{question_index}].header "
                        "must be a string when provided. Send a short label of "
                        'a few words, e.g. header: "Deployment", or drop the '
                        "field."
                    )
                )
            if "options" not in question:
                continue
            options = question["options"]
            if not isinstance(options, list):
                return self.reject(
                    tool_result=(
                        f"[INVALID_ARGUMENT] questions[{question_index}].options "
                        "must be an array of option objects. Send it as a JSON "
                        'array, e.g. options: [{"label": "Yes"}, '
                        '{"label": "No"}]. To let the user answer in their own '
                        "words instead, omit options entirely."
                    )
                )
            canonical_labels: set[str] = set()
            for option_index, option in enumerate(options):
                label = option.get("label") if isinstance(option, Mapping) else None
                if not isinstance(label, str) or not label.strip():
                    path = f"questions[{question_index}].options[{option_index}].label"
                    return self.reject(
                        tool_result=(
                            f"[INVALID_ARGUMENT] {path} is required "
                            "and must be a non-empty string. Give the option "
                            "the 1-5 words the user should see, e.g. "
                            '{"label": "Apply update"}.'
                        )
                    )
                if strict_initial_request:
                    canonical_label = label.strip()
                    description = option.get("description", "")
                    preview = option.get("preview", "")
                    if not isinstance(description, str) or not isinstance(preview, str):
                        return self.reject(
                            tool_result=(
                                f"[INVALID_ARGUMENT] questions[{question_index}]."
                                f"options[{option_index}] description and preview must "
                                "be strings when provided."
                            )
                        )
                    if canonical_label == "Other" or canonical_label in canonical_labels:
                        return self.reject(
                            tool_result=(
                                f"[INVALID_ARGUMENT] questions[{question_index}].options "
                                "must use unique labels and must not use the reserved "
                                "label 'Other'."
                            )
                        )
                    canonical_labels.add(canonical_label)
            if options and not 2 <= len(options) <= 4:
                return self.reject(
                    tool_result=(
                        f"[INVALID_ARGUMENT] questions[{question_index}].options "
                        "must contain either 0 or 2-4 items; "
                        f"received {len(options)}. Merge or drop choices until "
                        "at most 4 remain, ask the rest in a further ask_user "
                        "call, or omit options entirely to let the user answer "
                        "in their own words."
                    )
                )

        query = args.get("query")
        has_query = isinstance(query, str) and bool(query.strip())
        if questions_data is None and not has_query:
            return self.reject(
                tool_result=(
                    "[INVALID_ARGUMENT] ask_user needs a non-empty query or "
                    "questions. Send query with the sentence to put to the "
                    'user, e.g. {"query": "Which branch should the fix go '
                    'on?"}. To offer choices, send questions as a JSON array, '
                    'e.g. questions: [{"question": "Which one?", "options": '
                    '[{"label": "A"}, {"label": "B"}]}].'
                )
            )

        if user_input is None:
            return self.interrupt(self._build_ask_request(tool_call))

        # Detect if this was a structured questions call by checking tool_args
        is_structured = questions_data is not None and len(questions_data) > 0

        if is_structured:
            try:
                if isinstance(user_input, StructuredAskUserPayload):
                    payload = user_input
                elif isinstance(user_input, dict):
                    if "answers" in user_input:
                        payload = StructuredAskUserPayload(
                            answers=user_input.get("answers", {}),
                        )
                    else:
                        # Frontend sends answers as {question: selected_option}
                        payload = StructuredAskUserPayload(answers=user_input)
                elif isinstance(user_input, AskUserPayload):
                    # Upstream AskUserPayload changed: answer (str) → answers (dict)
                    free_text = getattr(user_input, "answer", None)
                    if free_text is not None:
                        payload = StructuredAskUserPayload(
                            answers={"__free_text__": free_text},
                        )
                    else:
                        payload = StructuredAskUserPayload(
                            answers=user_input.answers,
                        )
                elif isinstance(user_input, str):
                    payload = StructuredAskUserPayload(
                        answers={"__free_text__": user_input},
                    )
                else:
                    return self.interrupt(self._build_ask_request(tool_call))

                # Format answer as readable text for the LLM
                answer_parts = []
                for q_text, selected in payload.answers.items():
                    if q_text == "__free_text__":
                        answer_parts.append(
                            selected
                            if isinstance(selected, str)
                            else ", ".join(selected)
                        )
                    else:
                        value_text = (
                            selected
                            if isinstance(selected, str)
                            else ", ".join(selected)
                        )
                        answer_parts.append(f"{q_text}: {value_text}")
                answer_text = "\n".join(answer_parts) if answer_parts else ""
                if not answer_text.strip():
                    # Empty resume (e.g. bare Other) must not look like a valid answer (#2330).
                    return self.reject(
                        tool_result=(
                            "[INVALID_ARGUMENT] answers must include at least "
                            "one non-empty response; the user submitted "
                            "nothing. Do not treat this as an answer: either "
                            "call ask_user again with the same question, or "
                            "continue without it and say what you assumed."
                        )
                    )
                logger.info(
                    "[StructuredAskUserRail] Resolved structured answer: %s",
                    answer_text,
                )
                return self.reject(tool_result=answer_text)

            except Exception as exc:
                logger.warning(
                    "[StructuredAskUserRail] Failed to parse structured answer: %s, "
                    "falling back to interrupt",
                    exc,
                )
                return self.interrupt(self._build_ask_request(tool_call))

        # Plain query — delegate to parent which handles AskUserPayload.answers
        if isinstance(user_input, AskUserPayload):
            return await super().resolve_interrupt(
                ctx, tool_call, user_input, auto_confirm_config
            )
        elif isinstance(user_input, str):
            return self.reject(tool_result=user_input)
        return await super().resolve_interrupt(
            ctx, tool_call, user_input, auto_confirm_config
        )

    def _build_ask_request(self, tool_call: Optional[ToolCall]) -> InterruptRequest:
        """Build interrupt request. For structured questions, the questions data
        flows through ToolCallInterruptRequest.tool_args (preserved by the
        interrupt handler). No need to attach questions to InterruptRequest
        itself since from_tool_call() doesn't copy extra fields."""
        request = super()._build_ask_request(tool_call)
        return request

    def extract_questions(self, tool_call: Optional[ToolCall]) -> Optional[list[dict]]:
        """Extract questions data from tool call arguments."""
        if tool_call is None:
            return None

        args = tool_call.arguments
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except (ValueError, TypeError):
                return None

        if isinstance(args, Mapping):
            questions = args.get("questions")
            if questions and isinstance(questions, list) and len(questions) > 0:
                return questions

        return None
