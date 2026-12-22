# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""A2UI response parsing helpers."""

from __future__ import annotations

import copy
import json
import re
from typing import Any

from a2ui.parser.parser import parse_response as parse_tagged_response
from a2ui.schema.constants import A2UI_CLOSE_TAG, A2UI_OPEN_TAG

from jiuwenswarm.server.runtime.a2ui.types import A2UIResponsePart


_A2UI_MESSAGE_KEYS = frozenset(
    {"beginRendering", "surfaceUpdate", "dataModelUpdate", "deleteSurface"}
)
_FENCE_LINE_RE = re.compile(r"^[ \t]*```([^\r\n]*)$", re.MULTILINE)
_FENCED_A2UI_LANGUAGES = frozenset({"", "json", "a2ui", "a2ui-json"})


def is_a2ui_message(value: Any) -> bool:
    return isinstance(value, dict) and len(_A2UI_MESSAGE_KEYS.intersection(value)) == 1


def coerce_message_list(value: Any) -> list[dict[str, Any]] | None:
    if isinstance(value, list) and all(is_a2ui_message(item) for item in value):
        return [copy.deepcopy(item) for item in value]
    if is_a2ui_message(value):
        return [copy.deepcopy(value)]
    return None


def iter_tagged_block_bodies(text: str) -> list[tuple[int, str]]:
    blocks: list[tuple[int, str]] = []
    cursor = 0
    while True:
        start = text.find(A2UI_OPEN_TAG, cursor)
        if start < 0:
            return blocks
        body_start = start + len(A2UI_OPEN_TAG)
        end = text.find(A2UI_CLOSE_TAG, body_start)
        if end < 0:
            blocks.append((len(blocks), text[body_start:]))
            return blocks
        blocks.append((len(blocks), text[body_start:end]))
        cursor = end + len(A2UI_CLOSE_TAG)


def strip_tagged_a2ui_blocks(text: str) -> str:
    output: list[str] = []
    cursor = 0
    while True:
        start = text.find(A2UI_OPEN_TAG, cursor)
        if start < 0:
            output.append(text[cursor:])
            break
        output.append(text[cursor:start])
        end = text.find(A2UI_CLOSE_TAG, start + len(A2UI_OPEN_TAG))
        if end < 0:
            break
        cursor = end + len(A2UI_CLOSE_TAG)
    return "".join(output).strip()


def parse_raw_json(text: str) -> list[dict[str, Any]] | None:
    stripped = text.strip()
    if not stripped.startswith(("[", "{")):
        return None
    try:
        return coerce_message_list(json.loads(stripped))
    except json.JSONDecodeError:
        return None


def parse_jsonl(text: str) -> list[dict[str, Any]] | None:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines or not all(line.startswith("{") and line.endswith("}") for line in lines):
        return None
    messages: list[dict[str, Any]] = []
    try:
        for line in lines:
            parsed = json.loads(line)
            if not is_a2ui_message(parsed):
                return None
            messages.append(parsed)
    except json.JSONDecodeError:
        return None
    return messages


def parse_fenced_blocks(text: str) -> list[A2UIResponsePart] | None:
    """Parse markdown fenced A2UI blocks (e.g. ```a2ui-json ... ```) when present."""
    if "```" not in text:
        return None
    parts: list[A2UIResponsePart] = []
    pos = 0
    found_a2ui = False
    open_match: re.Match[str] | None = None
    open_lang = ""

    for match in _FENCE_LINE_RE.finditer(text):
        info = match.group(1).strip().lower()
        if open_match is None:
            open_match = match
            open_lang = info
            continue
        # Only a fence line with no info string closes an open code fence.
        if info:
            continue
        body_start = open_match.end()
        if body_start < len(text) and text[body_start:body_start + 2] == "\r\n":
            body_start += 2
        elif body_start < len(text) and text[body_start] == "\n":
            body_start += 1
        body = text[body_start:match.start()]
        if open_lang in _FENCED_A2UI_LANGUAGES:
            messages = parse_jsonl(body) or parse_raw_json(body)
            if messages:
                found_a2ui = True
                prefix = text[pos:open_match.start()].strip()
                if prefix:
                    parts.append(A2UIResponsePart(kind="text", text=prefix))
                parts.append(A2UIResponsePart(kind="a2ui", messages=messages))
                pos = match.end()
        open_match = None
        open_lang = ""

    if not found_a2ui:
        return None
    suffix = text[pos:].strip()
    if suffix:
        parts.append(A2UIResponsePart(kind="text", text=suffix))
    return parts


def parse_a2ui_response(content: str) -> list[A2UIResponsePart]:
    text = content or ""
    if not text.strip():
        return []

    jsonl_messages = parse_jsonl(text)
    if jsonl_messages is not None:
        return [A2UIResponsePart(kind="a2ui", messages=jsonl_messages)]

    raw_json_messages = parse_raw_json(text)
    if raw_json_messages is not None:
        return [A2UIResponsePart(kind="a2ui", messages=raw_json_messages)]

    if A2UI_OPEN_TAG not in text:
        fenced_parts = parse_fenced_blocks(text)
        if fenced_parts is not None:
            return fenced_parts

    parts: list[A2UIResponsePart] = []
    for part in parse_tagged_response(text):
        part_text = (part.text or "").strip()
        if part_text:
            parts.append(A2UIResponsePart(kind="text", text=part_text))
        messages = coerce_message_list(part.a2ui_json)
        if messages is not None:
            parts.append(A2UIResponsePart(kind="a2ui", messages=messages))
    return parts or [A2UIResponsePart(kind="text", text=text)]


def may_contain_a2ui_content(content: str) -> bool:
    text = content or ""
    return (
        A2UI_OPEN_TAG in text
        or parse_jsonl(text) is not None
        or parse_raw_json(text) is not None
        or parse_fenced_blocks(text) is not None
    )


__all__ = [
    "coerce_message_list",
    "iter_tagged_block_bodies",
    "may_contain_a2ui_content",
    "parse_a2ui_response",
    "parse_fenced_blocks",
    "parse_jsonl",
    "parse_raw_json",
    "strip_tagged_a2ui_blocks",
]
