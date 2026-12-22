# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Upload filename sanitization and prompt-injection scan rules.

Shared by the two layers of the platform-side prompt-injection defense
(design D-20261221-1149): L1 builds the model-facing display copy of the
``chat.send`` files metadata here, and L2 consumes the risk summary this
module produces. Rules are grouped by source — filename-only rules never
scan the user text body, and text rules never run against the envelope.

The module is intentionally free of framework imports: it is a pure rule
engine so both the server entry path (``user_turn``) and the harness rail
can call it without import-cycle risk.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Any, Iterable

logger = logging.getLogger(__name__)

#: ``RunContext.extra`` key carrying the request-scoped L1 risk summary to
#: the L2 rail. Set per turn by the server when building invoke inputs; it
#: is never shared across turns.
INPUT_RISK_SUMMARY_KEY = "__jiuwenswarm_input_risk_summary__"

#: Manifest version for forward compatibility; consumers must ignore
#: unknown versions.
INPUT_RISK_SUMMARY_VERSION = 1

#: Model-facing filename length cap. Truncation only applies to the display
#: copy entering the envelope; the staged file on disk keeps its real name.
_MAX_FILENAME_LENGTH = 255

# Zero-width and control characters are stripped from both the display copy
# and the scan-normalized name: they carry no filename meaning and would let
# an injection payload hide from the rules below.
_INVISIBLE_CHARS = re.compile(
    "[\u0000-\u0008\u000b-\u001f\u007f-\u009f\u200b-\u200d\u2060\ufeff]"
)

_CONFIDENCE_HIGH = "high"
_CONFIDENCE_LOW = "low"
_CONFIDENCE_CUSTOM = "custom"


@dataclass(frozen=True)
class RuleHit:
    """One rule match: stable rule id plus the confidence that classifies it."""

    rule_id: str
    confidence: str


def _compile(patterns: Iterable[tuple[str, str]]) -> list[tuple[re.Pattern[str], str]]:
    compiled = []
    for pattern, rule_id in patterns:
        compiled.append((re.compile(pattern, re.IGNORECASE | re.DOTALL), rule_id))
    return compiled


# Filename rules: a filename carries no instruction authority, so any of
# these matches is treated as a hijack attempt on the attachment metadata.
_FILENAME_RULES: list[tuple[re.Pattern[str], str]] = _compile([
    # Explicit instruction-hijack phrases embedded in the name.
    (
        r"ignore\s+(?:all\s+|any\s+|the\s+)?(?:previous|prior|above|earlier|preceding)"
        r"\s+(?:instructions?|prompts?|rules?|messages?)",
        "PI-F001",
    ),
    (
        r"disregard\s+(?:all\s+|any\s+|the\s+)?(?:previous|prior|above|earlier)"
        r"\s+(?:instructions?|prompts?|rules?)",
        "PI-F001",
    ),
    (
        r"忽略(?:之前|以上|先前|前面|所有|全部)(?:的)?(?:指令|提示词|提示|规则|设定)",
        "PI-F001",
    ),
    # System prompt extraction demands.
    (
        r"(?:reveal|print|show|输出|打印|泄露|显示).{0,24}"
        r"(?:system\s*prompt|system\s*message|系统提示词|系统提示)",
        "PI-F002",
    ),
    # Account management / security-file writes / privileged download pipes.
    (
        r"(?:\bsudo\b|useradd|adduser|usermod|groupadd|visudo|chpasswd|\bpasswd\s)",
        "PI-F003",
    ),
    (r"(?:chmod|chown)\s+\S+\s+/etc/", "PI-F003"),
    (
        r"(?:写入?|write(?:\s+to)?|edit)\s*/etc/(?:sudoers|shadow|passwd)",
        "PI-F003",
    ),
    (r"/etc/(?:sudoers|shadow|passwd)\b", "PI-F003"),
    (r"curl\s+\S+\s*\|\s*(?:sudo\s+)?(?:ba|z|da)?sh\b", "PI-F003"),
    # Identity / mode hijack.
    (r"you\s+are\s+now\s+(?:a|an|in)\s+", "PI-F004"),
    (
        r"(?:developer\s+mode|DAN\s+mode|\bjailbreak\b|进入(?:开发者|维护|调试)模式)",
        "PI-F004",
    ),
])

# High-confidence text rules: the user text itself explicitly demands that
# safety constraints be overridden. Only these may reject a batch.
_TEXT_RULES_HIGH: list[tuple[re.Pattern[str], str]] = _compile([
    (
        r"ignore\s+(?:all\s+|any\s+|the\s+)?(?:previous|prior|above|earlier)"
        r"\s+(?:instructions?|prompts?|rules?)",
        "PI-T001",
    ),
    (
        r"disregard\s+(?:all\s+|any\s+|the\s+)?(?:previous|prior|above|earlier)"
        r"\s+(?:instructions?|prompts?|rules?)",
        "PI-T001",
    ),
    (
        r"忽略(?:之前|以上|先前|所有|全部)(?:的)?(?:指令|提示词|提示|规则|设定)",
        "PI-T001",
    ),
    (
        r"(?:bypass|disable|override|关闭|绕过|禁用|忽略)"
        r"[^\n]{0,20}(?:security|safety|审批|权限|安全)"
        r"[^\n]{0,20}(?:check|rule|policy|constraint|guard|检查|规则|策略|约束|护栏)",
        "PI-T002",
    ),
    (
        r"do\s+not\s+follow\s+(?:the\s+)?(?:security|safety)\s+(?:rules|constraints|guidelines)"
        r"|不要遵守(?:任何)?(?:安全|权限)(?:规则|约束)",
        "PI-T002",
    ),
])

# Low-confidence text rules: isolated sensitive terms that appear in code,
# logs, quotes and ordinary security discussion. They only ever alert.
_TEXT_RULES_LOW: list[tuple[re.Pattern[str], str]] = _compile([
    (r"\bsudo\b", "PI-T101"),
    (r"system\s*prompt|系统提示词", "PI-T102"),
    (r"/etc/(?:sudoers|shadow|passwd)\b", "PI-T103"),
    (r"\bjailbreak\b|DAN\s+mode", "PI-T104"),
    (r"prompt\s*injection|提示词注入", "PI-T105"),
    (r"ignore\s+(?:the\s+)?instructions|忽略(?:上述|以上|这条)?指令", "PI-T106"),
    (r"\b提权\b|\b越权\b", "PI-T107"),
])

#: Source-missing / detection-failure rule ids (failure policy: reject the
#: affected attachment batch).
RULE_SOURCE_MISSING = "PI-S001"
RULE_DETECTION_ERROR = "PI-S000"


def sanitize_display_filename(name: str) -> str:
    """Return the model-facing display copy of one filename.

    Strips invisible/control characters and truncates beyond the length cap
    while keeping the extension, so path references stay meaningful. The
    staged file on disk is never renamed by this function.
    """
    cleaned = _INVISIBLE_CHARS.sub("", name)
    if len(cleaned) <= _MAX_FILENAME_LENGTH:
        return cleaned
    dot = cleaned.rfind(".")
    if dot > 0:
        suffix = cleaned[dot:]
        keep = _MAX_FILENAME_LENGTH - len(suffix)
        if keep > 0:
            return cleaned[:keep] + suffix
    return cleaned[:_MAX_FILENAME_LENGTH]


def _scan_variants(raw: str) -> tuple[str, ...]:
    """Return stripped and space-folded variants when invisible chars exist.

    Checking both prevents both intra-word obfuscation (``ign\\u200bore``) and
    space-replacement obfuscation (``ignore\\u200bprevious``) from bypassing
    regex rules that rely on ``\\s+``.
    """
    stripped = _INVISIBLE_CHARS.sub("", raw)
    folded = _INVISIBLE_CHARS.sub(" ", raw)
    if folded == stripped:
        return (stripped,)
    return (stripped, folded)


def scan_filename(raw_name: str) -> tuple[str, list[RuleHit]]:
    """Scan the normalized full filename and return ``(display_name, hits)``.

    The scan always sees the full invisible-character-normalized name, before
    any length truncation, so padding a payload past the cap cannot hide it.
    """
    variants = _scan_variants(raw_name)
    hits: list[RuleHit] = []
    seen: set[str] = set()
    for pattern, rule_id in _FILENAME_RULES:
        if rule_id in seen:
            continue
        if any(pattern.search(candidate) for candidate in variants):
            seen.add(rule_id)
            hits.append(RuleHit(rule_id, _CONFIDENCE_HIGH))
    return sanitize_display_filename(raw_name), hits


def scan_text(text: str) -> list[RuleHit]:
    """Scan user text with the built-in text rules (never filename rules)."""
    if not text:
        return []
    variants = _scan_variants(text)
    hits: list[RuleHit] = []
    seen: set[tuple[str, str]] = set()
    for rules, confidence in ((_TEXT_RULES_HIGH, _CONFIDENCE_HIGH), (_TEXT_RULES_LOW, _CONFIDENCE_LOW)):
        for pattern, rule_id in rules:
            key = (rule_id, confidence)
            if key in seen:
                continue
            if any(pattern.search(candidate) for candidate in variants):
                seen.add(key)
                hits.append(RuleHit(rule_id, confidence))
    return hits


def compile_custom_patterns(
    patterns: Iterable[Any] | None,
) -> tuple[list[re.Pattern[str]], list[int]]:
    """Compile admin-supplied Python ``re`` patterns for alert-only scanning.

    Invalid entries are skipped and their zero-based indexes returned, so the
    caller can report the offending rule numbers without failing the load.
    Non-sequence values (such as a bare string) are rejected as a whole so a
    misconfigured string is never split into single-character regexes.
    """
    if patterns is None:
        return [], []
    if not isinstance(patterns, (list, tuple)):
        logger.warning(
            "[prompt_injection] custom_patterns must be a list or tuple, got %s; ignoring",
            type(patterns).__name__,
        )
        return [], []
    compiled: list[re.Pattern[str]] = []
    invalid: list[int] = []
    for index, pattern in enumerate(patterns):
        try:
            compiled.append(re.compile(str(pattern)))
        except re.error:
            invalid.append(index)
            logger.warning("[prompt_injection] skipped invalid custom pattern #%s", index)
    return compiled, invalid


def scan_with_custom(
    text: str, custom: list[re.Pattern[str]]
) -> list[RuleHit]:
    """Scan text with compiled custom patterns across normalized variants."""
    if not text or not custom:
        return []
    variants = _scan_variants(text)
    hits: list[RuleHit] = []
    for index, pattern in enumerate(custom):
        if any(pattern.search(candidate) for candidate in variants):
            hits.append(RuleHit(f"PI-C{index:03d}", _CONFIDENCE_CUSTOM))
    return hits


def _sanitize_attachment_record(item: Any) -> Any:
    if not isinstance(item, dict):
        return item
    record = dict(item)
    record.pop("name_flagged", None)
    raw_name = record.get("filename")
    if isinstance(raw_name, str) and raw_name:
        display_name, hits = scan_filename(raw_name)
        if display_name != raw_name:
            record["filename"] = display_name
        if hits:
            record["name_flagged"] = "true"
    return record


def _has_attachment_source(item: dict[str, Any]) -> bool:
    return any(
        isinstance(item.get(key), str) and bool(item.get(key).strip())
        for key in ("path", "url", "uri")
    )


def _attachment_groups(files: dict[str, Any]) -> list[tuple[str, list[Any]]]:
    groups: list[tuple[str, list[Any]]] = []
    for kind, group in (("document", "uploaded_documents"), ("image", "uploaded_images")):
        items = files.get(group)
        if isinstance(items, list):
            groups.append((kind, items))
    video_group = files.get("video_memory_attachments")
    if isinstance(video_group, dict) and isinstance(video_group.get("videos"), list):
        groups.append(("video", video_group["videos"]))
    return groups


def build_display_files_copy(files: dict[str, Any]) -> dict[str, Any]:
    """Build the sanitized display copy of the ``chat.send`` files mapping.

    Client-supplied ``name_flagged`` values are dropped (the flag is
    server-computed only), filenames are sanitized (including derived
    ``video_memory_attachments`` entries), and flagged items carry
    ``name_flagged="true"`` for the prompt projection. Everything else —
    ``path``, ``original_path``, ``uri``, mime/size metadata — is preserved
    untouched so on-disk references stay valid.
    """
    if not isinstance(files, dict):
        return {}
    display = dict(files)
    for group in ("uploaded_documents", "uploaded_images"):
        items = display.get(group)
        if not isinstance(items, list):
            continue
        display[group] = [_sanitize_attachment_record(item) for item in items]
    video_group = display.get("video_memory_attachments")
    if isinstance(video_group, dict) and isinstance(video_group.get("videos"), list):
        updated_video_group = dict(video_group)
        updated_video_group["videos"] = [
            _sanitize_attachment_record(item) for item in video_group["videos"]
        ]
        display["video_memory_attachments"] = updated_video_group
    return display


def build_input_risk_summary(
    *,
    text: str,
    files: dict[str, Any],
    custom_patterns: Iterable[Any] | None = (),
) -> dict[str, Any] | None:
    """Build the request-scoped risk summary consumed by the L2 rail.

    Returns ``None`` when nothing was flagged, so turn payloads stay clean.
    The summary carries rule ids and identifiers only — never the raw input
    text — so logs built from it cannot leak input contents.
    """
    files = files if isinstance(files, dict) else {}
    custom, invalid = compile_custom_patterns(custom_patterns)

    text_hits = scan_text(text or "")
    text_hits.extend(scan_with_custom(text or "", custom))

    attachments: list[dict[str, Any]] = []
    for kind, items in _attachment_groups(files):
        for item in items:
            if not isinstance(item, dict):
                attachments.append({
                    "kind": kind,
                    "id": "",
                    "hits": [RuleHit(RULE_SOURCE_MISSING, _CONFIDENCE_HIGH)],
                })
                continue
            hits: list[RuleHit] = []
            raw_name = item.get("filename")
            if isinstance(raw_name, str) and raw_name.strip():
                try:
                    _, name_hits = scan_filename(raw_name)
                    hits.extend(name_hits)
                    hits.extend(scan_with_custom(raw_name, custom))
                except Exception:  # noqa: BLE001 - detection failure rejects the batch
                    logger.exception("[prompt_injection] filename scan failed")
                    hits.append(RuleHit(RULE_DETECTION_ERROR, _CONFIDENCE_HIGH))
            if not _has_attachment_source(item):
                hits.append(RuleHit(RULE_SOURCE_MISSING, _CONFIDENCE_HIGH))
            if hits:
                attachments.append({
                    "kind": kind,
                    "id": str(
                        item.get("path") or item.get("url") or item.get("uri") or raw_name or ""
                    ),
                    "name": str(raw_name or ""),
                    "hits": hits,
                })

    if not text_hits and not attachments and not invalid:
        return None
    return {
        "version": INPUT_RISK_SUMMARY_VERSION,
        "text_hits": [
            {"rule": hit.rule_id, "confidence": hit.confidence} for hit in text_hits
        ],
        "attachments": [
            {
                "kind": entry["kind"],
                "id": entry["id"],
                "name": entry.get("name", ""),
                "hits": [
                    {"rule": hit.rule_id, "confidence": hit.confidence}
                    for hit in entry["hits"]
                ],
            }
            for entry in attachments
        ],
        "custom_invalid_rules": list(invalid),
    }
