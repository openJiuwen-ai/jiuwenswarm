# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Keep workspace-file evidence out of the automatic conversation memory view."""

import re
from itertools import chain
from typing import Any

INSTRUCTION_SOURCE = "jiuwenswarm.agents_md"
INSTRUCTION_READ_TOOL = "read_project_instructions"
_MAX_EVIDENCE_TERMS = 512
_FILE_EVIDENCE = re.compile(r"\bAGENTS\.md\b|\bread_project_instructions\b", re.IGNORECASE)
_IDENTIFIER = re.compile(r"(?<![\w-])[A-Za-z0-9]+(?:[_-][A-Za-z0-9]+){1,}(?![\w-])")


def instruction_terms(previous: list[str], text: str) -> list[str]:
    """Remember distinctive literals and complete rule lines for old memory projections."""
    literals = []
    for match in _IDENTIFIER.finditer(text):
        literal = match.group()
        has_distinctive_character = any(char.isupper() or char.isdigit() for char in literal)
        if len(literal) >= 8 and has_distinctive_character:
            literals.append(literal.casefold())
    lines = (line.strip(" \t-*").casefold() for line in text.splitlines())
    phrases = (line for line in lines if 20 <= len(line) <= 180 and len(line.split()) >= 4)
    return list(dict.fromkeys(chain(literals, previous, phrases)))[:_MAX_EVIDENCE_TERMS]


def is_workspace_instruction_evidence(value: Any, terms: list[str] | tuple[str, ...] = ()) -> bool:
    """Match explicit workspace provenance or a distinctive literal from a known revision."""
    if isinstance(value, dict):
        if value.get(INSTRUCTION_SOURCE) or value.get("tool_name") == INSTRUCTION_READ_TOOL:
            return True
        return any(is_workspace_instruction_evidence(item, terms) for item in value.values())
    if isinstance(value, list):
        return any(is_workspace_instruction_evidence(item, terms) for item in value)
    if not isinstance(value, str):
        return False
    lowered = value.casefold()
    return bool(_FILE_EVIDENCE.search(value)) or any(term in lowered for term in terms)


def filter_instruction_snapshot(snapshot: dict, terms: list[str]) -> dict:
    """Keep unrelated remembered facts and the published snapshot shape."""
    return {
        field: [item for item in items if not is_workspace_instruction_evidence(item, terms)]
        if isinstance(items, list) else items
        for field, items in snapshot.items()
    }


def filter_instruction_matches(result: dict | None, terms: list[str]) -> dict | None:
    if result is None:
        return None
    return {
        **result,
        "matches": [
            item for item in result.get("matches") or []
            if not is_workspace_instruction_evidence(item, terms)
        ],
    }
