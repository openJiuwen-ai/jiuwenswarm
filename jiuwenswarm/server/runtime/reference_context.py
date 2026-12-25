# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Build a bounded, chronological reference view from a frozen Core snapshot."""

from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass
import hashlib
import json
import math
from typing import Any

from openjiuwen.core.context_engine.token.base import TokenMeasurement
from openjiuwen.core.context_engine.token.tokenizer_manager import TokenizerArtifactManager
from openjiuwen.core.context_engine.token.tokenizer_registry import TokenizerRegistry
from openjiuwen.core.context_engine.token.tokenizer_selector import TokenizerSelector
from openjiuwen.core.foundation.llm import SystemMessage, UserMessage
from openjiuwen.harness.moa import ReferenceContextBuildResult, ReferenceContextError
from openjiuwen.harness.prompts.moa import REFERENCE_SYSTEM_PROMPT

from jiuwenswarm.common.moa_config import (
    DEFAULT_REFERENCE_CONTEXT_BUDGET_RATIO,
    DEFAULT_REFERENCE_CONTEXT_WINDOW,
    DEFAULT_REFERENCE_MAX_TOKENS,
    REFERENCE_CONTEXT_POLICY_VERSION,
    validate_reference_context_budget_ratio,
    validate_reference_context_window,
    validate_reference_max_tokens,
)

_CONSULT_TOOL = "consult_reference_models"
_REFERENCE_METADATA = "_moa_reference_proposals"
_TOOL_PREVIEW_EDGE = 2_000


@dataclass(frozen=True)
class _Evidence:
    text: str
    role: str
    calls: tuple[tuple[str | None, str, str], ...]
    result_id: str | None
    omitted_chars: int = 0
    non_text_parts: int = 0


class _CounterUnavailable(Exception):
    """Restart fitting with one consistent local estimate if counting fails."""


def _visible_text(content: Any) -> tuple[str, int]:
    if isinstance(content, str):
        return content, 0
    if content is None:
        return "", 0
    if not isinstance(content, list):
        return "[Non-text content omitted]", 1
    parts = []
    omitted = 0
    for part in content:
        if isinstance(part, str):
            parts.append(part)
        elif isinstance(part, Mapping) and part.get("type", "text") == "text" and isinstance(part.get("text"), str):
            parts.append(part["text"])
        else:
            parts.append("[Non-text content omitted]")
            omitted += 1
    return "\n".join(parts), omitted


def _tool_arguments(arguments: Any) -> str:
    if isinstance(arguments, str):
        return arguments
    return json.dumps(arguments, ensure_ascii=False, sort_keys=True)


def _evidence(snapshot: Any) -> list[_Evidence]:
    consultation_ids = set()
    for message in snapshot.messages:
        for call in (getattr(message, "tool_calls", None) or []):
            if call.name == _CONSULT_TOOL:
                consultation_ids.add(call.id)
    result = []
    for message in snapshot.messages:
        metadata = getattr(message, "metadata", None) or {}
        if message.role not in {"user", "assistant", "tool"}:
            continue
        if metadata.get("transient") or metadata.get(_REFERENCE_METADATA):
            continue
        result_id = getattr(message, "tool_call_id", None)
        if message.role == "tool" and (message.name == _CONSULT_TOOL or result_id in consultation_ids):
            continue
        text, non_text = _visible_text(message.content)
        is_original = (
            snapshot.input_message_id is not None
            and metadata.get("context_message_id") == snapshot.input_message_id
        )
        if is_original and text == snapshot.user_input and non_text == 0:
            continue
        calls = tuple(
            (call.id, call.name, _tool_arguments(call.arguments))
            for call in (getattr(message, "tool_calls", None) or []) if call.name != _CONSULT_TOOL
        )
        if message.role == "assistant" and not text and not calls:
            continue
        omitted_chars = 0
        if message.role == "tool" and len(text) > _TOOL_PREVIEW_EDGE * 2:
            omitted_chars = len(text) - _TOOL_PREVIEW_EDGE * 2
            marker = f"\n[Tool result preview: {omitted_chars} characters omitted]\n"
            text = text[:_TOOL_PREVIEW_EDGE] + marker + text[-_TOOL_PREVIEW_EDGE:]
        result.append(_Evidence(text, message.role, calls, result_id, omitted_chars, non_text))
    return result


def _groups(evidence: list[_Evidence]) -> tuple[list[tuple[str, int]], int, int]:
    """Merge overlapping call/result intervals without reordering any evidence."""
    positions = {}
    group_ends = {}
    matched = set()
    orphan_results = set()
    for index, item in enumerate(evidence):
        for call_id, _name, _arguments in item.calls:
            if call_id is not None:
                positions[call_id] = index
        if item.role == "tool":
            start = positions.get(item.result_id)
            if start is None:
                orphan_results.add(index)
            else:
                group_ends[start] = index
                matched.add((start, item.result_id))
    rendered = []
    orphan_calls = 0
    for index, item in enumerate(evidence):
        parts = [f"[{item.role}]", item.text]
        if index in orphan_results:
            parts.insert(1, "[Original tool call is not present in this snapshot]")
        for call_id, name, arguments in item.calls:
            parts.append(f"Tool call {name} (id={call_id or 'unavailable'}):\n{arguments}")
            if (index, call_id) not in matched:
                parts.append("[Tool result is not present in this snapshot]")
                orphan_calls += 1
        rendered.append("\n".join(parts))
    groups = []
    index = 0
    while index < len(evidence):
        end = group_ends.get(index, index)
        cursor = index + 1
        while cursor <= end:
            end = max(end, group_ends.get(cursor, cursor))
            cursor += 1
        groups.append(("\n\n".join(rendered[index:end + 1]), end - index + 1))
        index = end + 1
    return groups, orphan_calls, len(orphan_results)


def _messages(
    user_input: str, question: str | None, groups: list[tuple[str, int]],
    dropped_groups: int = 0, dropped_messages: int = 0,
) -> tuple[Any, ...]:
    parts = ["<original_user_input>", user_input, "</original_user_input>"]
    if question is not None:
        parts.extend(["<consultation_question>", question, "</consultation_question>"])
    if dropped_groups:
        parts.append(f"[Earlier conversation omitted: {dropped_groups} evidence groups, {dropped_messages} messages]")
    parts.extend(["<conversation>", "\n\n".join(group[0] for group in groups), "</conversation>"])
    return (
        SystemMessage(content=REFERENCE_SYSTEM_PROMPT),
        UserMessage(content="\n".join(parts)),
    )


def _estimated_text_count(text: str) -> int:
    """Estimate ASCII, CJK and other UTF-8 text without loading a tokenizer."""
    ascii_count = 0
    cjk_count = 0
    other_bytes = 0
    for character in text:
        point = ord(character)
        if point < 128:
            ascii_count += 1
        elif 0x3400 <= point <= 0x9FFF or 0xF900 <= point <= 0xFAFF or 0x20000 <= point <= 0x323AF:
            cjk_count += 1
        else:
            other_bytes += len(character.encode("utf-8", errors="replace"))
    return math.ceil(ascii_count / 4 + cjk_count * 1.5 + other_bytes / 2)


def _measure(messages: tuple[Any, ...], model_name: str, counter: Any) -> TokenMeasurement:
    if counter is not None:
        try:
            measured = counter.measure_messages(list(messages), model=model_name)
            if isinstance(measured.tokens, bool) or not isinstance(measured.tokens, int) or measured.tokens < 0:
                raise ValueError("invalid local token measurement")
            return measured
        except Exception as exc:
            raise _CounterUnavailable() from exc
    text = "\n".join(f"<|start|>{message.role}\n{message.content}<|end|>" for message in messages)
    return TokenMeasurement(
        tokens=_estimated_text_count(text) + 3,
        source="reference_ascii_cjk_utf8_estimate_v1", estimated=True,
        tokenizer="ascii/4+cjk*1.5+other_utf8_bytes/2", model=model_name or None,
    )


def _fit(
    snapshot: Any, groups: list[tuple[str, int]], budget: int, model_name: str, counter: Any,
) -> tuple[tuple[Any, ...], dict[str, Any]]:
    pinned = _measure(_messages(snapshot.user_input, snapshot.question, []), model_name, counter)
    if pinned.tokens > budget:
        raise ReferenceContextError("pinned_exceeds_input_budget", metadata={
            "pinned_count": pinned.tokens, "pinned_retained": False,
            "count_source": pinned.source, "count_estimated": pinned.estimated,
            "count_scope": "local_serialized_messages",
        })
    before = _measure(_messages(snapshot.user_input, snapshot.question, groups), model_name, counter)
    prefix_messages = [0]
    for group in groups:
        prefix_messages.append(prefix_messages[-1] + group[1])

    def request_after(prefix: int) -> tuple[Any, ...]:
        return _messages(snapshot.user_input, snapshot.question, groups[prefix:], prefix, prefix_messages[prefix])

    dropped = 0
    if before.tokens > budget:
        # Search only chronological prefixes; every chosen suffix is remeasured.
        low, high = 0, len(groups)
        if _measure(request_after(high), model_name, counter).tokens > budget:
            raise ReferenceContextError("input_budget_exceeded")
        while high - low > 1:
            middle = (low + high) // 2
            if _measure(request_after(middle), model_name, counter).tokens <= budget:
                high = middle
            else:
                low = middle
        dropped = high
    messages = request_after(dropped)
    after = _measure(messages, model_name, counter)
    if after.tokens > budget:
        raise ReferenceContextError("input_budget_exceeded")
    return messages, {
        "input_count_before": before.tokens, "input_count_after": after.tokens,
        "dropped_groups": dropped, "dropped_messages": prefix_messages[dropped],
        "pinned_count": pinned.tokens, "pinned_retained": True,
        "count_source": after.source, "count_estimated": after.estimated,
        "count_scope": "local_serialized_messages",
    }


class ConversationReferenceContextBuilder:
    """Apply one stable product policy separately to each reference model.

    Treat configuration attributes as read-only after construction. Build a new
    instance when settings change so cache identity and policy remain aligned.
    """

    def __init__(
        self, *, max_output_tokens: int = DEFAULT_REFERENCE_MAX_TOKENS,
        fallback_window: int = DEFAULT_REFERENCE_CONTEXT_WINDOW,
        budget_ratio: float = DEFAULT_REFERENCE_CONTEXT_BUDGET_RATIO,
        tokenizer_config: Mapping[str, Any] | None = None,
    ) -> None:
        self.max_output_tokens = validate_reference_max_tokens(max_output_tokens)
        self.fallback_window = validate_reference_context_window(fallback_window)
        self.budget_ratio = validate_reference_context_budget_ratio(budget_ratio)
        settings = tokenizer_config or {}
        self.tokenizer_config = deepcopy({
            key: settings[key] for key in ("tokenizer_registry", "tokenizer_cache_dir") if key in settings
        })
        canonical = json.dumps({
            "policy": "conversation", "version": REFERENCE_CONTEXT_POLICY_VERSION,
            "output_reserve": self.max_output_tokens, "fallback_window": self.fallback_window,
            "budget_ratio": self.budget_ratio, "tokenizer_config": self.tokenizer_config,
        }, sort_keys=True, separators=(",", ":"))
        self.cache_key = hashlib.sha256(canonical.encode()).hexdigest()

    def __eq__(self, other: object) -> bool:
        if type(other) is not type(self):
            return NotImplemented
        return self.cache_key == other.cache_key

    def _counter_for(self, model: Any) -> Any:
        try:
            client = model.model_client_config
            request = model.model_config
            counter = TokenizerSelector(
                provider=getattr(client.client_provider, "value", client.client_provider),
                model=request.model_name,
                registry=TokenizerRegistry(self.tokenizer_config.get("tokenizer_registry")),
                manager=TokenizerArtifactManager(
                    cache_dir=self.tokenizer_config.get("tokenizer_cache_dir"),
                    enable_download=False, offline=True,
                ),
                allow_tiktoken_fallback=False,
            ).select()
            return None if counter.measurement_source == "string_length_fallback" else counter
        except Exception:
            return None

    async def build(self, snapshot: Any, model: Any) -> ReferenceContextBuildResult:
        window = getattr(getattr(model, "model_config", None), "context_window", None)
        if window is not None:
            invalid_window = isinstance(window, bool) or not isinstance(window, int) or window <= 0
            if invalid_window:
                raise ReferenceContextError("invalid_reference_context_window", metadata={
                    "policy": "conversation", "policy_version": REFERENCE_CONTEXT_POLICY_VERSION,
                    "pinned_retained": False,
                })
        configured = window is not None
        context_window = window if configured else self.fallback_window
        budget = math.floor(context_window * self.budget_ratio) - self.max_output_tokens
        metadata = {
            "policy": "conversation", "policy_version": REFERENCE_CONTEXT_POLICY_VERSION,
            "context_window": context_window,
            "window_source": "reference_model_config" if configured else "configured_fallback",
            "output_reserve": self.max_output_tokens, "input_budget": budget,
        }
        if budget <= 0:
            metadata["pinned_retained"] = False
            raise ReferenceContextError("nonpositive_input_budget", metadata=metadata)
        evidence = _evidence(snapshot)
        groups, orphan_calls, orphan_results = _groups(evidence)
        metadata.update({
            "orphan_calls": orphan_calls, "orphan_results": orphan_results,
            "previewed_tool_results": sum(item.omitted_chars > 0 for item in evidence),
            "omitted_tool_chars": sum(item.omitted_chars for item in evidence),
            "non_text_parts": sum(item.non_text_parts for item in evidence),
        })
        name = getattr(getattr(model, "model_config", None), "model_name", "")
        counter = self._counter_for(model)
        try:
            try:
                messages, counts = _fit(snapshot, groups, budget, name, counter)
            except _CounterUnavailable:
                messages, counts = _fit(snapshot, groups, budget, name, None)
        except ReferenceContextError as exc:
            raise ReferenceContextError(exc.reason, metadata={**metadata, **exc.metadata}) from exc
        metadata.update(counts)
        return ReferenceContextBuildResult(messages=messages, metadata=metadata)
