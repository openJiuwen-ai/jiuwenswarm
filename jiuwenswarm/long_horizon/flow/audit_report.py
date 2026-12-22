# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
# Adapted from the LH research branch (lh/early_acceptance_audit.py
# ``parse_audit_report``, c7a6938): the clean/gap rules are kept; public
# reference receipts (a benchmark helper) are not supported.

"""Parse the executable coverage auditor's report; prose never proves coverage."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

_AUDIT_BLOCK = re.compile(r"<pact-coverage-audit>\s*(.*?)\s*</pact-coverage-audit>", re.DOTALL | re.IGNORECASE)
_FENCED = re.compile(r"```(?:json)?\s*(\{.*?\}|\[.*?\])\s*```", re.DOTALL | re.IGNORECASE)
_GAP_MARKERS = (
    "pact_audit_gaps", "coverage gap", "missing requirement", "remaining gap", "not covered",
    "unverified requirement", "覆盖缺口", "未覆盖", "未验证的需求",
)
_GAP_STATUSES = {"gap", "failed", "missing", "incomplete", "unverified", "broken", "rejected"}
_SELF_TEST = ("self-test-only", "self-test only", "self test only", "仅自测")
_PUBLIC_ONLY = ("public-fixture-only", "public fixture only", "仅公开样例")
_NOVEL = ("novel-input-tested", "novel input tested", "新输入实测")


@dataclass(frozen=True)
class AuditReport:
    """A parsed coverage report."""

    gaps: tuple[str, ...] = ()
    usable: bool = False
    clean: bool = False
    checked: tuple[str, ...] = ()


def _text(value: Any) -> str:
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, dict):
        pieces = [value[key].strip() for key in ("requirement", "expected", "observed", "evidence", "detail", "reason")
                  if isinstance(value.get(key), str) and value[key].strip()]
        return " — ".join(pieces) if pieces else json.dumps(value, ensure_ascii=False, sort_keys=True)
    return str(value).strip()


def _has(value: Any, markers: tuple[str, ...]) -> bool:
    text = " ".join(str(value or "").casefold().replace("_", "-").split())
    return any(marker in text for marker in markers)


def _checked(rows: Any, *, require_official: bool) -> tuple[list[str], list[str]]:
    checked: list[str] = []
    gaps: list[str] = []
    public_only: list[tuple[str, str]] = []
    novel: set[str] = set()
    if not isinstance(rows, list):
        return checked, gaps
    for row in rows:
        text = _text(row)
        if not isinstance(row, dict):
            if text:
                checked.append(text)
            continue
        status = str(row.get("status", "")).strip().casefold()
        if row.get("verified") is False or status in _GAP_STATUSES or row.get("verified") is not True:
            gaps.append(text)
            continue
        requirement = str(row.get("requirement", "")).strip().casefold()
        validation, kind = row.get("validation"), row.get("input")
        if require_official and _has(validation, _SELF_TEST):
            gaps.append(f"{text} — validation is self-test-only; official-client end-to-end validation is required")
        elif _has(kind, _PUBLIC_ONLY):
            public_only.append((text, requirement))
        else:
            checked.append(text)
            if requirement and _has(kind, _NOVEL):
                novel.add(requirement)
    for text, requirement in public_only:
        if requirement and requirement in novel:
            checked.append(text)
        else:
            gaps.append(f"{text} — validation is public-fixture-only; novel inputs outside the public fixtures "
                        "are required")
    return checked, gaps


def _report(value: Any, text: str) -> AuditReport:
    if isinstance(value, list):
        gaps = tuple(item for item in (_text(row) for row in value) if item)
        return AuditReport(gaps=gaps or ("Reviewer returned an unclassified list, not an explicit clean verdict.",))
    if not isinstance(value, dict):
        return AuditReport(gaps=("Reviewer returned no structured coverage report.",))
    verdict = str(value.get("verdict") or "").strip().casefold()
    gaps: list[str] = []
    raw_gaps = value.get("gaps")
    if isinstance(raw_gaps, list):
        gaps.extend(item for item in (_text(row) for row in raw_gaps) if item)
    elif raw_gaps is not None and _text(raw_gaps):
        gaps.append(_text(raw_gaps))
    official = value.get("official_client_available")
    checked, contradicted = _checked(value.get("checked"), require_official=official is not False)
    gaps.extend(contradicted)
    unique = tuple(dict.fromkeys(gaps))
    if verdict not in ("clean", "gaps"):
        return AuditReport(gaps=unique or ("Reviewer did not return an explicit verdict.",), checked=tuple(checked))
    if verdict == "gaps":
        return AuditReport(gaps=unique or ("Reviewer reported coverage gaps without listing them.",), usable=True,
                           checked=tuple(checked))
    if unique or not checked:
        return AuditReport(gaps=unique or ("Reviewer marked coverage clean without a nonempty checked list.",),
                           usable=True, checked=tuple(checked))
    if any(marker in text.casefold() for marker in _GAP_MARKERS):
        return AuditReport(gaps=("Reviewer contradicted its clean verdict with a reported coverage gap.",),
                           usable=True, checked=tuple(checked))
    return AuditReport(usable=True, clean=True, checked=tuple(checked))


def parse_audit_report(text: str) -> AuditReport:
    """Parse the Reviewer's explicit report; do not invent coverage from prose."""
    if not isinstance(text, str) or not text.strip():
        return AuditReport()
    candidates = [match.group(1) for match in _AUDIT_BLOCK.finditer(text)]
    candidates.extend(match.group(1) for match in _FENCED.finditer(text))
    stripped = text.strip()
    if stripped.startswith(("{", "[")):
        candidates.append(stripped)
    for candidate in candidates:
        try:
            value = json.loads(candidate)
        except (TypeError, ValueError):
            continue
        report = _report(value, text)
        if report.usable or report.gaps:
            return report
    if any(marker in text.casefold() for marker in _GAP_MARKERS):
        return AuditReport(gaps=("Reviewer reported unresolved coverage gaps.",), usable=True)
    return AuditReport(gaps=("Reviewer did not return a usable structured coverage report.",))


__all__ = ["AuditReport", "parse_audit_report"]
