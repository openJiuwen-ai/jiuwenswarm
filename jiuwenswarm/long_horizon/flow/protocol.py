# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Parsing of the role output protocol (markers and tagged blocks).

Workers may end with ``PACT_REVIEW_READY`` / ``PACT_MILESTONE_READY`` on a line
of their own, an optional ``<pact-handoff>`` block (observations and
assumptions) and an optional ``<pact-checks>`` proposal. Reviewers add a
``<pact-gaps>`` array. All of it is advisory input to the controller; nothing
parsed here grants acceptance.
"""

from __future__ import annotations

import json
import re
from typing import Any, Sequence

from jiuwenswarm.long_horizon.pact.handoff import parse_handoff_observations

_READY = re.compile(r"(?im)^\s*PACT_REVIEW_READY\s*$")
_MILESTONE = re.compile(r"(?im)^\s*PACT_MILESTONE_READY\s*$")
_CHECKS_BLOCK = re.compile(r"<pact-checks>\s*(.*?)\s*</pact-checks>", re.DOTALL | re.IGNORECASE)
_MARKER_LINES = re.compile(r"(?im)^\s*PACT_(?:REVIEW_READY|MILESTONE_READY|COMPLETE|FAILED|CONTINUE)\s*$")
_CHECK_KEYS = frozenset({"name", "command", "requirement", "files", "version"})


def review_ready(text: str | None) -> bool:
    """Whether the worker flagged the full task as ready for acceptance."""
    return bool(text) and _READY.search(text) is not None


def milestone_ready(text: str | None) -> bool:
    """Whether the worker flagged an intermediate milestone for feedback."""
    return bool(text) and _MILESTONE.search(text) is not None


def parse_handoff(text: str | None, requirement_ids: Sequence[str]) -> dict[str, Any]:
    """Parse the optional ``<pact-handoff>`` block (diagnostics never raise)."""
    return parse_handoff_observations(text or "", requirement_ids=list(requirement_ids))


def parse_check_proposals(text: str | None) -> tuple[list[dict], str, list[str]]:
    """Parse ``<pact-checks>`` proposals.

    Returns:
        ``(checks, reason, diagnostics)``: well-formed proposals (``name``,
        ``command``, ``requirement`` non-empty; optional ``files`` and expected ``version``), the
        explanation outside the blocks (first 2000 characters) and parse
        diagnostics. Malformed proposals are dropped, never repaired.
    """
    raw = text or ""
    explanation = _CHECKS_BLOCK.sub("", raw)
    explanation = _MARKER_LINES.sub("", explanation).strip()
    reason = explanation[:2000] or "A role proposed executable evidence for the requirement."
    checks: list[dict] = []
    diagnostics: list[str] = []
    for block in _CHECKS_BLOCK.findall(raw):
        try:
            payload = json.loads(block)
        except ValueError as exc:
            diagnostics.append(f"Ignored malformed check proposal: {exc}")
            continue
        if not isinstance(payload, list):
            diagnostics.append("Ignored malformed check proposal: expected an array")
            continue
        for item in payload:
            if not isinstance(item, dict) or set(item) - _CHECK_KEYS:
                diagnostics.append("Ignored check proposal: item must be an object with supported fields")
                continue
            if "version" in item and (type(item["version"]) is not int or item["version"] <= 0):
                diagnostics.append("Ignored check proposal: version must be a positive integer")
                continue
            fields = [item.get(key) for key in ("name", "command", "requirement")]
            if not all(isinstance(value, str) and value.strip() for value in fields):
                diagnostics.append("Ignored check proposal: name, command and requirement are required")
                continue
            files = item.get("files", [])
            if not isinstance(files, list) or not all(isinstance(path, str) and path for path in files):
                diagnostics.append("Ignored check proposal: files must be a list of paths")
                continue
            proposal = {"name": item["name"].strip(), "command": item["command"],
                        "requirement": item["requirement"].strip(), "files": list(files)}
            if "version" in item:
                proposal["version"] = item["version"]
            checks.append(proposal)
    if re.search(r"<pact-checks>", raw, re.IGNORECASE) and not re.search(r"</pact-checks>", raw, re.IGNORECASE):
        diagnostics.append("Ignored incomplete check proposal; no format-repair call was made.")
    return checks, reason, diagnostics


def strip_protocol(text: str | None, limit: int = 4000) -> str:
    """Human-readable part of a role reply (blocks and markers removed)."""
    raw = text or ""
    raw = re.sub(r"<pact-(?:handoff|checks|gaps|check-decisions)>.*?</pact-(?:handoff|checks|gaps|check-decisions)>",
                 "", raw, flags=re.DOTALL | re.IGNORECASE)
    raw = _MARKER_LINES.sub("", raw).strip()
    return raw if len(raw) <= limit else raw[: limit - 15].rstrip() + "\n...[truncated]"


__all__ = [
    "milestone_ready",
    "parse_check_proposals",
    "parse_handoff",
    "review_ready",
    "strip_protocol",
]
