# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Shared redaction helpers for AutoReviewer evidence."""

from __future__ import annotations

import json
import os
import re
import unicodedata
from collections.abc import Mapping, Sequence
from math import isfinite
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse, unquote

DEFAULT_MAX_REDACTED_TEXT_LENGTH = 240
DEFAULT_MAX_REDACTED_ITEMS = 5
REVIEWABLE_PAYLOAD_TEXT_LIMIT = 1024
PERMISSION_UI_PAYLOAD_MAX_DEPTH = 6
PERMISSION_UI_PAYLOAD_MAX_ITEMS = 32
PERMISSION_UI_PAYLOAD_MAX_STRING_LENGTH = 1024
PERMISSION_UI_PAYLOAD_MAX_TOTAL_BYTES = 16 * 1024

PERMISSION_UI_REDACTED = "[REDACTED]"
PERMISSION_UI_TRUNCATED = "[TRUNCATED]"
PERMISSION_UI_UNAVAILABLE = "[UNAVAILABLE]"

_REVIEW_LOCATION_LIMIT = 240
_PATH_LIKE_PATTERN = re.compile(
    r"(?:"
    r"(?:/Users/|/private/|/tmp/)[^\s\"']+"
    r"|/home/[^/\s\"']+/[^\s\"']+"
    r"|~(?:[/\\][^\s\"']+)+"
    r"|[A-Za-z]:[\\/](?:Users|Documents and Settings)[\\/]"
    r"(?:(?!\s+[A-Za-z]:[\\/])[^'\";|&<>`,，。；、\r\n])+"
    r")"
)
_FILE_URI_PATTERN = re.compile(r"file://[^\s\"'<>]*", re.IGNORECASE)
_ABSOLUTE_URI_PREFIX_PATTERN = re.compile(
    r"^[A-Za-z][A-Za-z0-9+.-]*://",
)
_REVIEWABLE_POSIX_ABSOLUTE_PATH_PATTERN = re.compile(
    r"(?<![\w:/])/(?!/)(?:"
    r"(?:Applications|Library|System|Users|Volumes|bin|dev|etc|home|media|mnt|opt|"
    r"private|root|run|sbin|srv|tmp|usr|var|workspace)"
    r"(?:/[^'\";|&<>`,，。；、\r\n\s)\]}]+)+"
    r"|[A-Za-z0-9._-]+(?:/[A-Za-z0-9._-]+)+\.[A-Za-z0-9]{1,16}"
    r")"
)
_REVIEWABLE_WINDOWS_ABSOLUTE_PATH_PATTERN = re.compile(
    r"\b[A-Za-z]:[\\/][^'\";|&<>`,，。；、\r\n\s]+"
)
_REVIEWABLE_WINDOWS_UNC_PATH_PATTERN = re.compile(
    r"\\\\[^\\/\s'\";|&<>`,，。；、\r\n]+[\\/][^'\";|&<>`,，。；、\r\n]+"
)
_REVIEWABLE_QUOTED_LOCAL_PATH_PATTERN = re.compile(
    r"(?P<quote>[\"'])(?:"
    r"/Users/|/home/|/private/|/tmp/|/workspace/|~[/\\]|"
    r"[A-Za-z]:[\\/](?:Users|Documents and Settings)[\\/]"
    r")[^\"']+(?P=quote)"
)
_REVIEWABLE_ESCAPED_LOCAL_PATH_PATTERN = re.compile(
    r"(?:/Users/|/home/|/private/|/tmp/|/workspace/|~[/\\])"
    r"(?:\\\s|[^\s\"';|&<>`,，。；、\r\n])+"
)
_REVIEWABLE_RELATIVE_FILE_PATH_PATTERN = re.compile(
    r"(?<![\w:/])(?:\.{1,2}/)?[A-Za-z0-9._-]+"
    r"(?:/[A-Za-z0-9._-]+)+\.[A-Za-z0-9]{1,16}(?![\w./-])"
)
_SECRET_KEY_PATTERN = re.compile(
    r"(?i)^(api[_-]?key|authorization|credential|credentials|password|"
    r"private[_-]?key|secret|token|access[_-]?token|refresh[_-]?token|"
    r"session[_-]?token|client[_-]?secret|aws[_-]?access[_-]?key[_-]?id|"
    r"aws[_-]?secret[_-]?access[_-]?key)$"
)
_SECRET_URL_QUERY_KEY_PATTERN = re.compile(
    r"(?i)^(api[_-]?key|apikey|auth|authorization|code|credential|credentials|"
    r"key|oauth[_-]?token|password|private[_-]?key|refresh[_-]?token|secret|"
    r"session|session[_-]?id|session[_-]?token|sig|signature|token|"
    r"access[_-]?token|client[_-]?secret|aws[_-]?access[_-]?key[_-]?id|"
    r"aws[_-]?secret[_-]?access[_-]?key)$"
)
_SECRET_ASSIGNMENT_PREFIX = (
    r"(?i)([\"']?(?:api[_-]?key|authorization|credential|credentials|password|"
    r"private[_-]?key|secret|token|access[_-]?token|refresh[_-]?token|"
    r"session[_-]?token|client[_-]?secret|aws[_-]?access[_-]?key[_-]?id|"
    r"aws[_-]?secret[_-]?access[_-]?key)[\"']?\s*[:=]\s*)"
)
# Display and audit callers keep their original matching and failure behavior.
_SECRET_ASSIGNMENT_PATTERN = re.compile(
    _SECRET_ASSIGNMENT_PREFIX + r"""(?:"[^"]*"|'[^']*'|[^"'\s,;}&|<>`]+)"""
)
# Path extraction can strip the closing quote. Never treat path text as executable.
_SINGLE_QUOTED = re.compile(r"'(?:\\[\s\S]|[^'\\])*+(?:'|\Z)")
_PATH_ASSIGNMENT_PATTERN = re.compile(
    _SECRET_ASSIGNMENT_PREFIX + rf'''(?:"(?:\\[\s\S]|[^"\\])*+(?:"|\Z)|{_SINGLE_QUOTED.pattern}|[^\s,;}}&|<>]+)'''
)
# Consume simple substitutions as units so spaces, pipes and inner quotes survive.
_SUBSTITUTION = re.compile(r"\$\((?:[^()]|\([^()]*\))*\)|`[^`]*`")
# Stop before an unrecognized $(...) rather than masking its executable prefix.
# On Python 3.11.4, possessive repeats can consume part of a failed alternative.
# Atomic groups keep the same backtracking boundary at the last complete match.
_QUOTED_VALUE = (
    rf'''"(?>(?:{_SUBSTITUTION.pattern}|\\[\s\S]|(?!\$\()[^"\\])*)(?:"|\Z|(?=\$\())|{_SINGLE_QUOTED.pattern}'''
)
_VALUE_PART = (
    rf'''(?:{_SUBSTITUTION.pattern}|\$\{{[^{{}}]*\}}|\\[\s\S]|"[^"\s]*"|'[^'\s]*'|(?!\$\()[^"'\s,;}}&|<>\\])'''
)
_REVIEW_ASSIGNMENT_PATTERN = re.compile(
    _SECRET_ASSIGNMENT_PREFIX + rf"(?:{_QUOTED_VALUE}|[\w.]+\([^()\n;|&]*\)|{_VALUE_PART})(?>{_VALUE_PART}*)"
)
# Only preserve whole references and narrowly recognizable source expressions.
_VARIABLE_REFERENCE = re.compile(r"\$(?:[A-Za-z_]\w*|\{[A-Za-z_]\w*\})")
_SOURCE_REFERENCE = re.compile(
    r"secrets\.token_(?:urlsafe|hex|bytes)\(\d*\)"
    r"|[a-z_]\w*_(?:token|password|secret)\([a-z_][a-z_0-9]*\)"
    r'''|[\w.]+\.get\(["'](?:password|token|secret|api_key)["']\)'''
)
# Mask literal output without consuming a nested operation or a following pipeline.
_SUBSTITUTION_LITERAL = re.compile(
    r"((?:^|[|;&])[ \t]*(?:echo|printf)[ \t]++)[^|;&<>\n`()]++(?=[|;&<>\n]|$)"
)
_AUTH_VALUE_PATTERN = re.compile(r"(?i)\b(Bearer|Basic)\s+[A-Za-z0-9._~+/=-]{8,}")
_COMMON_SECRET_VALUE_PATTERNS = (
    re.compile(r"(?<![A-Za-z0-9_])sk-[A-Za-z0-9_-]{8,}"),
    re.compile(r"gh[pousr]_[A-Za-z0-9_]{20,}"),
    re.compile(r"github_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"(?:AKIA|ASIA)[0-9A-Z]{16}"),
    re.compile(r"xox[baprs]-[A-Za-z0-9-]{10,}"),
    re.compile(
        r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----",
        re.DOTALL,
    ),
)
_WHITESPACE_PATTERN = re.compile(r"\s+")
_CAMEL_CASE_BOUNDARY_PATTERN = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
_NON_ALNUM_KEY_PATTERN = re.compile(r"[^a-z0-9]+")
_PERMISSION_UI_SECRET_KEY_TOKENS = frozenset(
    {
        "auth",
        "authorization",
        "cookie",
        "credential",
        "credentials",
        "password",
        "passwd",
        "pwd",
        "secret",
        "token",
    }
)
_PERMISSION_UI_SECRET_KEY_COMPACT = frozenset(
    {
        "accesskey",
        "accesskeyid",
        "apikey",
        "authheader",
        "authorization",
        "authorizationheader",
        "awsaccesskeyid",
        "awssecretaccesskey",
        "clientsecret",
        "cookie",
        "privatekey",
        "proxyauth",
        "proxyauthorization",
        "setcookie",
        "signingkey",
    }
)
_PERMISSION_UI_SECRET_KEY_SUFFIXES = (
    "accesskey",
    "accesskeyid",
    "apikey",
    "authheader",
    "authorization",
    "authorizationheader",
    "clientsecret",
    "credential",
    "credentials",
    "privatekey",
    "proxyauth",
    "proxyauthorization",
    "password",
    "secret",
    "secretkey",
    "signingkey",
    "token",
)


def redact_text(
    value: Any,
    *,
    max_length: int = DEFAULT_MAX_REDACTED_TEXT_LENGTH,
) -> str:
    """Return a bounded text representation with common secrets redacted."""
    raw_text = _stringify(value)
    text = raw_text.replace("\r", " ").replace("\n", " ")
    text = _FILE_URI_PATTERN.sub("file://[redacted-path]", text)
    text = _PATH_LIKE_PATTERN.sub("[path]", text)
    return redact_secret_values(text, max_length=max_length)


def reviewer_path_location(
    raw_path: str, *, workspace_root: str, platform_trusted_root: str,
) -> tuple[dict[str, str] | None, str]:
    """Project Smart evidence only; never change the underlying access identity."""
    try:
        if any(unicodedata.category(char).startswith("C") for char in raw_path):
            return None, "redacted"
        raw_native = raw_path.replace(os.sep, "/")
        raw_secret_parts = {
            part for part, safe in zip(raw_native.split("/"), _redact_path_values(raw_native).split("/"))
            if part != safe and part not in {"", ".", ".."}
        }
        path = Path(raw_path).expanduser()
        if not path.is_absolute() or raw_path.startswith(("//", "\\\\")):
            return None, "unavailable"
        target = path.resolve(strict=False)
        if any(unicodedata.category(char).startswith("C") for char in target.as_posix()):
            return None, "redacted"
        safe_target = _redact_path_values(target.as_posix())
        # Resolving '..' or a link must not remove a surviving value's context.
        safe_target = "/".join(
            "[redacted]" if part == safe and part in raw_secret_parts else safe
            for part, safe in zip(target.as_posix().split("/"), safe_target.split("/"))
        )
        for base, raw_root in (
            ("workspace", workspace_root),
            ("platform_trusted_root", platform_trusted_root),
        ):
            if not raw_root:
                continue
            root = Path(raw_root).expanduser()
            if not root.is_absolute():
                continue
            try:
                relative = target.relative_to(root.resolve(strict=False))
            except ValueError:
                continue
            break
        else:
            base = target.anchor
            relative = target.relative_to(target.anchor)
        raw_relative = relative.as_posix()
        safe_relative = "/".join(safe_target.split("/")[-len(relative.parts):]) if relative.parts else "."
        if max(len(raw_relative), len(safe_relative)) > _REVIEW_LOCATION_LIMIT:
            return None, "omitted"
        status = "complete" if safe_relative == raw_relative else "redacted"
        return {"base": base, "relative_path": safe_relative}, status
    except (OSError, RuntimeError, TypeError, ValueError):
        pass
    return None, "unavailable"


def _redact_path_values(value: str) -> str:
    """Reuse secret matches without losing path components or cross-root spans."""
    def mask_parts(secret: str) -> str:
        return re.sub(r"[^/]+", "[redacted]", secret)

    def mask_assignment(match: re.Match[str]) -> str:
        prefix = match.group(1)
        secret = match.group(0)[len(prefix):]
        return prefix + mask_parts(secret)

    value = _AUTH_VALUE_PATTERN.sub(
        lambda match: match.group(1) + " " + mask_parts(match.group(0)[len(match.group(1)):].lstrip()),
        value,
    )
    for pattern in _COMMON_SECRET_VALUE_PATTERNS:
        value = pattern.sub(lambda match: mask_parts(match.group(0)), value)
    return _PATH_ASSIGNMENT_PATTERN.sub(mask_assignment, value)


def redact_reviewable_payload_text(
    value: Any,
    *,
    max_length: int = REVIEWABLE_PAYLOAD_TEXT_LIMIT,
    redact_relative_paths: bool = False,
) -> str:
    """Return reviewer-visible payload text with broad path and secret redaction."""
    raw_text = _stringify(value)
    text = raw_text.replace("\r", " ").replace("\n", " ")
    text = _FILE_URI_PATTERN.sub("file://[redacted-path]", text)
    text = _REVIEWABLE_QUOTED_LOCAL_PATH_PATTERN.sub("[path]", text)
    text = _REVIEWABLE_ESCAPED_LOCAL_PATH_PATTERN.sub("[path]", text)
    text = _REVIEWABLE_POSIX_ABSOLUTE_PATH_PATTERN.sub("[path]", text)
    text = _REVIEWABLE_WINDOWS_ABSOLUTE_PATH_PATTERN.sub("[path]", text)
    text = _REVIEWABLE_WINDOWS_UNC_PATH_PATTERN.sub("[path]", text)
    if redact_relative_paths:
        text = _REVIEWABLE_RELATIVE_FILE_PATH_PATTERN.sub("[path]", text)
    return redact_text(text, max_length=max_length)


def redact_secret_values(
    value: Any,
    *,
    max_length: int = DEFAULT_MAX_REDACTED_TEXT_LENGTH,
) -> str:
    """Return bounded text with secret values redacted while preserving paths."""
    text = _stringify(value).replace("\r", " ").replace("\n", " ")
    text = _AUTH_VALUE_PATTERN.sub(lambda match: f"{match.group(1)} [redacted]", text)
    for pattern in _COMMON_SECRET_VALUE_PATTERNS:
        text = pattern.sub("[redacted]", text)
    text = _SECRET_ASSIGNMENT_PATTERN.sub(r"\1[redacted]", text)
    normalized = _WHITESPACE_PATTERN.sub(" ", text).strip()
    if len(normalized) <= max_length:
        return normalized
    if max_length <= 3:
        return normalized[:max_length]
    return f"{normalized[: max_length - 3]}..."


def _mask_reviewer_assignment(match: re.Match[str], *, nested: bool = False) -> str:
    prefix = match.group(1)
    value = match.group(0)[len(prefix):]
    if value == '"':
        return match.group(0)
    literal = _SINGLE_QUOTED.match(value)
    if literal is not None:
        # Single-quoted text is literal. A substitution after the quote can still run.
        value = "[redacted]" + value[literal.end():]
    quoted = value.startswith('"') and value.endswith('"')
    body = value[1:-1] if quoted else value
    if _VARIABLE_REFERENCE.fullmatch(body) or (not quoted and _SOURCE_REFERENCE.fullmatch(body)):
        return match.group(0)

    # Mask the literal parts, keeping the operations in command substitutions visible.
    parts = []
    offset = 0
    for operation in _SUBSTITUTION.finditer(body):
        if operation.start() > offset:
            parts.append("[redacted]")
        token = operation.group(0)
        start = 2 if token.startswith("$(") else 1
        command = token[start:-1]
        if not nested:
            command = _REVIEW_ASSIGNMENT_PATTERN.sub(
                lambda item: _mask_reviewer_assignment(item, nested=True), command,
            )
        else:
            command = _SECRET_ASSIGNMENT_PATTERN.sub(r"\1[redacted]", command)
        command = _SUBSTITUTION_LITERAL.sub(r"\1[redacted]", command)
        parts.append(token[:start] + command + token[-1])
        offset = operation.end()
    if not parts:
        return prefix + "[redacted]"
    if offset < len(body):
        parts.append("[redacted]")
    safe = "".join(parts)
    return prefix + (f'"{safe}"' if quoted else safe)


def redact_secret_values_preserve_format(
    value: Any,
    *,
    max_length: int | None = DEFAULT_MAX_REDACTED_TEXT_LENGTH,
    require_literal_values: bool = False,
) -> str:
    """Redact values without changing paths or executable whitespace."""
    text = _stringify(value)

    def apply_rule(pattern: re.Pattern[str], replacement: Any) -> None:
        nonlocal text
        if not require_literal_values:
            text = pattern.sub(replacement, text)
            return
        try:
            text = pattern.sub(replacement, text)
        except Exception:
            # Keep earlier rules' work and continue best effort reviewer redaction.
            # The display-only caller retains its separate fail-closed boundary.
            pass

    # Only try a scheme once per run. Retrying at every letter is quadratic
    # on long task bodies. Preserve non-letter prefixes outside the URL.
    apply_rule(
        re.compile(r"(?<![A-Za-z0-9+.-])([0-9+.-]*)([A-Za-z][A-Za-z0-9+.-]*://[^\s'\"<>;|`(){}]+)"),
        lambda match: match.group(1) + _redact_url_values(match.group(2)),
    )
    apply_rule(_AUTH_VALUE_PATTERN, lambda match: f"{match.group(1)} [redacted]")
    for pattern in _COMMON_SECRET_VALUE_PATTERNS:
        apply_rule(pattern, "[redacted]")
    if require_literal_values:
        apply_rule(_REVIEW_ASSIGNMENT_PATTERN, _mask_reviewer_assignment)
    else:
        apply_rule(_SECRET_ASSIGNMENT_PATTERN, r"\1[redacted]")
    return text if max_length is None else _truncate_text(text, max_length=max_length)


def _redact_url_values(value: str) -> str:
    """Reuse URL secret-key rules without normalizing the surrounding source."""
    try:
        parsed = urlparse(value)
        if "@" in parsed.netloc:
            safe_netloc = "[redacted]@" + parsed.netloc.rsplit("@", 1)[1]
            value = value.replace(parsed.netloc, safe_netloc, 1)
    except ValueError:
        return "[redacted-url]"
    return re.sub(
        r"([?&#])([^=&#]+)=([^&#]*)",
        lambda item: item.group(1) + item.group(2) + "=[redacted]"
        if _SECRET_URL_QUERY_KEY_PATTERN.fullmatch(unquote(item.group(2))) else item.group(0),
        value,
    )


def redact_reviewer_value(value: Any) -> Any:
    """Redact complete JSON evidence with the existing permission secret-key rules."""
    if isinstance(value, Mapping):
        result = {}
        for key, item in value.items():
            normalized, compact = _normalized_permission_ui_key(key)
            safe_key = redact_secret_values_preserve_format(key, max_length=None, require_literal_values=True)
            result[safe_key] = (
                "[redacted]" if _is_permission_ui_secret_key(normalized, compact)
                else redact_reviewer_value(item)
            )
        return result
    if isinstance(value, list):
        return [redact_reviewer_value(item) for item in value]
    if isinstance(value, str):
        return redact_secret_values_preserve_format(value, max_length=None, require_literal_values=True)
    return value


def redact_json_value(
    value: Any,
    *,
    max_length: int = DEFAULT_MAX_REDACTED_TEXT_LENGTH,
    max_items: int = DEFAULT_MAX_REDACTED_ITEMS,
) -> Any:
    """Return a JSON-safe redacted value while preserving simple structure."""
    if isinstance(value, Mapping):
        return {
            str(key): _redacted_mapping_value(
                key,
                nested_value,
                max_length=max_length,
                max_items=max_items,
            )
            for key, nested_value in value.items()
        }
    if isinstance(value, str):
        if _is_absolute_url(value):
            return redact_url(value, max_length=max_length)
        return redact_text(value, max_length=max_length)
    if isinstance(value, bool | int | float) or value is None:
        return value
    if isinstance(value, Sequence) and not isinstance(value, str | bytes | bytearray):
        return [
            redact_json_value(
                item,
                max_length=max_length,
                max_items=max_items,
            )
            for item in value[:max_items]
        ]
    return redact_text(value, max_length=max_length)


def redact_url(
    value: Any,
    *,
    max_length: int = DEFAULT_MAX_REDACTED_TEXT_LENGTH,
) -> str:
    """Return a bounded URL with credentials and sensitive query values redacted."""
    raw_url = _stringify(value).strip()
    try:
        parsed = urlparse(raw_url)
    except ValueError:
        return redact_text(raw_url, max_length=max_length)
    if parsed.scheme.lower() == "file" and _ABSOLUTE_URI_PREFIX_PATTERN.match(raw_url):
        return "file://[redacted-path]"
    if not parsed.scheme or not parsed.netloc:
        return redact_text(raw_url, max_length=max_length)
    safe_query = []
    for key, nested_value in parse_qsl(parsed.query, keep_blank_values=True):
        if _SECRET_URL_QUERY_KEY_PATTERN.match(key.strip()):
            safe_query.append((key, "[redacted]"))
        else:
            safe_query.append((key, redact_text(nested_value, max_length=max_length)))
    safe_query_text = urlencode(safe_query, doseq=True).replace(
        "%5Bredacted%5D",
        "[redacted]",
    )
    redacted = urlunparse(
        (
            parsed.scheme,
            _safe_url_netloc(parsed),
            redact_text(parsed.path, max_length=max_length),
            "",
            safe_query_text,
            _redact_url_fragment(parsed.fragment, max_length=max_length),
        )
    )
    return _truncate_text(redacted, max_length=max_length)


def sanitize_permission_ui_payload(
    value: Any,
    *,
    max_depth: int = PERMISSION_UI_PAYLOAD_MAX_DEPTH,
    max_items: int = PERMISSION_UI_PAYLOAD_MAX_ITEMS,
    max_string_length: int = PERMISSION_UI_PAYLOAD_MAX_STRING_LENGTH,
    max_total_bytes: int = PERMISSION_UI_PAYLOAD_MAX_TOTAL_BYTES,
) -> Any:
    """Return a bounded, redacted copy suitable only for permission UI display."""
    if min(max_depth, max_items, max_string_length) < 1 or max_total_bytes < 64:
        raise ValueError("permission UI payload limits are too small")
    try:
        sanitized = _sanitize_permission_ui_value(
            value,
            depth=0,
            max_depth=max_depth,
            max_items=max_items,
            max_string_length=max_string_length,
            active_ids=set(),
        )
        return _bound_permission_ui_payload(
            sanitized,
            max_total_bytes=max_total_bytes,
        )
    except Exception:  # noqa: BLE001 - display boundary must fail closed
        # This is a display-only safety boundary. Never fall back to raw values.
        return PERMISSION_UI_UNAVAILABLE


def _sanitize_permission_ui_value(
    value: Any,
    *,
    depth: int,
    max_depth: int,
    max_items: int,
    max_string_length: int,
    active_ids: set[int],
) -> Any:
    if value is None or isinstance(value, bool | int):
        return value
    if isinstance(value, float):
        if isfinite(value):
            return value
        return PERMISSION_UI_UNAVAILABLE
    if isinstance(value, str):
        return _permission_ui_text(value, max_length=max_string_length)
    if isinstance(value, Mapping):
        if depth >= max_depth:
            return PERMISSION_UI_TRUNCATED
        value_id = id(value)
        if value_id in active_ids:
            return PERMISSION_UI_UNAVAILABLE
        active_ids.add(value_id)
        try:
            result: dict[str, Any] = {}
            for index, (raw_key, nested_value) in enumerate(value.items()):
                if index >= max_items:
                    result[_unique_payload_key(result, "[TRUNCATED]")] = (
                        PERMISSION_UI_TRUNCATED
                    )
                    break
                safe_key = _safe_permission_ui_key(raw_key)
                if safe_key is None:
                    result[_unique_payload_key(result, "[UNAVAILABLE]")] = (
                        PERMISSION_UI_UNAVAILABLE
                    )
                    continue
                normalized_key, compact_key = _normalized_permission_ui_key(safe_key)
                if normalized_key == "secret_context" or compact_key == "secretcontext":
                    continue
                if _is_permission_ui_secret_key(normalized_key, compact_key):
                    result[_unique_payload_key(result, safe_key)] = (
                        PERMISSION_UI_REDACTED
                    )
                    continue
                result[_unique_payload_key(result, safe_key)] = (
                    _sanitize_permission_ui_value(
                        nested_value,
                        depth=depth + 1,
                        max_depth=max_depth,
                        max_items=max_items,
                        max_string_length=max_string_length,
                        active_ids=active_ids,
                    )
                )
            return result
        finally:
            active_ids.remove(value_id)
    if isinstance(value, Sequence) and not isinstance(value, str | bytes | bytearray):
        if depth >= max_depth:
            return PERMISSION_UI_TRUNCATED
        value_id = id(value)
        if value_id in active_ids:
            return PERMISSION_UI_UNAVAILABLE
        active_ids.add(value_id)
        try:
            sequence_result = []
            for index, item in enumerate(value):
                if index >= max_items:
                    sequence_result.append(PERMISSION_UI_TRUNCATED)
                    break
                sequence_result.append(
                    _sanitize_permission_ui_value(
                        item,
                        depth=depth + 1,
                        max_depth=max_depth,
                        max_items=max_items,
                        max_string_length=max_string_length,
                        active_ids=active_ids,
                    )
                )
            return sequence_result
        finally:
            active_ids.remove(value_id)
    return PERMISSION_UI_UNAVAILABLE


def _normalized_permission_ui_key(value: str) -> tuple[str, str]:
    separated = _CAMEL_CASE_BOUNDARY_PATTERN.sub("_", value)
    normalized = _NON_ALNUM_KEY_PATTERN.sub("_", separated.lower()).strip("_")
    return normalized, normalized.replace("_", "")


def _is_permission_ui_secret_key(normalized: str, compact: str) -> bool:
    tokens = frozenset(part for part in normalized.split("_") if part)
    return bool(
        tokens & _PERMISSION_UI_SECRET_KEY_TOKENS
        or compact in _PERMISSION_UI_SECRET_KEY_COMPACT
        or compact.endswith(_PERMISSION_UI_SECRET_KEY_SUFFIXES)
    )


def _safe_permission_ui_key(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    return _permission_ui_text(value, max_length=128)


def _unique_payload_key(payload: Mapping[str, Any], preferred: str) -> str:
    candidate = preferred
    suffix = 2
    while candidate in payload:
        candidate = f"{preferred} ({suffix})"
        suffix += 1
    return candidate


def _permission_ui_text(value: str, *, max_length: int) -> str:
    if _is_absolute_url(value):
        redacted = redact_url(value, max_length=max(len(value) + 256, max_length))
    else:
        redacted = redact_secret_values_preserve_format(
            value,
            max_length=max(len(value) + 1, max_length),
        )
    redacted = redacted.replace("[redacted]", PERMISSION_UI_REDACTED)
    marker = f" {PERMISSION_UI_TRUNCATED}"
    if len(redacted) <= max_length:
        return redacted
    return f"{redacted[: max_length - len(marker)]}{marker}"


def _bound_permission_ui_payload(value: Any, *, max_total_bytes: int) -> Any:
    serialized = json.dumps(
        value,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
    )
    if len(serialized.encode("utf-8")) <= max_total_bytes:
        return value
    low = 0
    high = len(serialized)
    best: dict[str, str] = {"preview": PERMISSION_UI_TRUNCATED}
    while low <= high:
        midpoint = (low + high) // 2
        candidate = {"preview": f"{serialized[:midpoint]} {PERMISSION_UI_TRUNCATED}"}
        size = len(
            json.dumps(candidate, ensure_ascii=False, separators=(",", ":")).encode(
                "utf-8"
            )
        )
        if size <= max_total_bytes:
            best = candidate
            low = midpoint + 1
        else:
            high = midpoint - 1
    return best


def _redacted_mapping_value(
    key: object,
    value: Any,
    *,
    max_length: int,
    max_items: int,
) -> Any:
    if _SECRET_KEY_PATTERN.match(str(key or "").strip()):
        return "[redacted]"
    return redact_json_value(value, max_length=max_length, max_items=max_items)


def _is_absolute_url(value: str) -> bool:
    return bool(_ABSOLUTE_URI_PREFIX_PATTERN.match(value.strip()))


def _safe_url_netloc(parsed: Any) -> str:
    try:
        hostname = str(parsed.hostname or "")
    except ValueError:
        hostname = ""
    if ":" in hostname and not hostname.startswith("["):
        hostname = f"[{hostname}]"
    try:
        port = parsed.port
    except ValueError:
        port = None
    if port is None:
        return hostname
    return f"{hostname}:{port}"


def _redact_url_fragment(fragment: str, *, max_length: int) -> str:
    if not fragment:
        return ""
    if "=" not in fragment:
        return redact_text(fragment, max_length=max_length)
    safe_fragment = []
    for key, nested_value in parse_qsl(fragment, keep_blank_values=True):
        if _SECRET_URL_QUERY_KEY_PATTERN.match(key.strip()):
            safe_fragment.append((key, "[redacted]"))
        else:
            safe_fragment.append(
                (key, redact_text(nested_value, max_length=max_length))
            )
    if not safe_fragment:
        return redact_text(fragment, max_length=max_length)
    return urlencode(safe_fragment, doseq=True).replace(
        "%5Bredacted%5D",
        "[redacted]",
    )


def _truncate_text(value: str, *, max_length: int) -> str:
    if len(value) <= max_length:
        return value
    if max_length <= 3:
        return value[:max_length]
    return f"{value[: max_length - 3]}..."


def _stringify(value: Any) -> str:
    if isinstance(value, Mapping):
        try:
            return json.dumps(value, ensure_ascii=False, sort_keys=True)
        except (TypeError, ValueError):
            return str(value)
    return str(value or "")


__all__ = [
    "redact_json_value",
    "redact_reviewable_payload_text",
    "redact_secret_values",
    "redact_text",
    "redact_url",
    "sanitize_permission_ui_payload",
]
