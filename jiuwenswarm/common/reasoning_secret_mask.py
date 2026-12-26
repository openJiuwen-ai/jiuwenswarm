# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Mask secrets inside model reasoning before it reaches a display surface.

Only display copies are rewritten: live ``chat.reasoning`` frames and the
``reasoning_content`` of history records sent back to a client. Durable history
and the text handed back to the model are left untouched, because the model has
to keep reading what it actually reasoned.

One matcher serves three rule families:

* Fixed-format credentials and PII: API keys, JWTs and e-mail, mainland phone and
  ID numbers. Each is one unbroken run of characters.
* Assignment-style secrets: a key, a separator and a value (``password: x``,
  ``密码是x``, ``Bearer x``). The value is what gets hidden.
* Structured secrets: URL credentials (``scheme://user:pwd@host``) and PEM
  private key blocks.

``mask_reasoning_text`` handles text that has arrived in full. Streaming callers
use ``ReasoningSecretStreamMasker``: every chunk re-matches the text that has not
been released yet and releases only the part later text can no longer change.
A secret split across arbitrarily small chunks is therefore masked the same way
as it is in the complete text.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, NamedTuple

logger = logging.getLogger(__name__)

MASK_STARS = "＊＊＊＊"

# ---------------------------------------------------------------------------
# Rule vocabulary
# ---------------------------------------------------------------------------

# An unquoted secret value ends at whitespace, at a quote, at a bracket, or at a
# separator that prose and config formats put after a value. Braces stay inside
# so that a reference such as ``${DB_PASSWORD}`` is seen as one value.
_VALUE_TERMINATORS = r"\s\"'`<>（）()\[\]【】,;，；、。"
_UNQUOTED_VALUE = "[^" + _VALUE_TERMINATORS + "]+"
# A quoted value keeps its quotes in the match, so a value with spaces is hidden
# as a whole.
_VALUE = "\"[^\"\n]+\"|'[^'\n]+'|" + _UNQUOTED_VALUE
# Left boundary that does not depend on the Unicode word class, so a secret
# glued to a CJK character is still recognized.
_NOT_WORD_CHAR = "(?<![A-Za-z0-9])"

_KV_KEYWORD = (
    "password|passwd|pwd|secret|token|api[_-]?key|authorization|credentials?|private[_-]?key"
)
# The match starts at the key itself. Characters in front of it (``db_``,
# ``--``, a quote) are not secret and stay as they are, which also keeps the
# pattern linear: it never scans backwards for a prefix.
_KV_PATTERN = re.compile(
    r"(?i)(?P<prefix>(?P<key>" + _KV_KEYWORD + r")(?![A-Za-z0-9_])[\"'`]?[ \t]*[:=：][ \t]*)"
    r"(?P<value>" + _VALUE + r")"
)
_ZH_KV_PATTERN = re.compile(
    r"(?P<prefix>(?:密码|口令|密钥|私钥|通行码|鉴权码)(?P<sep>是|为|[:：=＝])[ \t]*)"
    r"(?P<value>" + _VALUE + r")"
)
_BEARER_PATTERN = re.compile(
    r"(?i)(?P<prefix>" + _NOT_WORD_CHAR + r"(?:bearer|basic|token|apikey|api-key)[ \t]+)"
    r"(?P<value>[A-Za-z0-9._~+/=-]{8,})"
)
# ``user:pwd@`` keeps the user and the ``@``; only the password is hidden.
_URL_PASSWORD_PATTERN = re.compile(
    r"(?<=://)(?P<prefix>[^@/\s:]{0,64}:)(?P<value>[^\s@/\"'`<>]+)(?=@)"
)
# Some services put a bare token in the userinfo (``https://<token>@host``).
_URL_TOKEN_PATTERN = re.compile(r"(?<=://)[^@/\s:]{8,}(?=@)")
_PRIVATE_KEY_PATTERN = re.compile(
    r"-----BEGIN [A-Z0-9 ]{0,40}PRIVATE KEY-----"
    r"(?:[\s\S]*?-----END [A-Z0-9 ]{0,40}PRIVATE KEY-----|[\s\S]*)"
)

# Credentials whose shape is fixed by their issuer.
_TOKEN_PATTERNS = (
    re.compile(_NOT_WORD_CHAR + r"eyJ[A-Za-z0-9_-]{10,}(?:\.[A-Za-z0-9_-]{2,}){0,2}"),
    re.compile(_NOT_WORD_CHAR + r"(?:sk|rk|pk|ak)[-_][A-Za-z0-9][A-Za-z0-9_-]{7,}"),
    re.compile(_NOT_WORD_CHAR + r"(?:AKIA|ASIA)[0-9A-Z]{16}(?![A-Z0-9])"),
    re.compile(_NOT_WORD_CHAR + r"LTAI[0-9A-Za-z]{12,20}(?![0-9A-Za-z])"),
    re.compile(_NOT_WORD_CHAR + r"(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{22,})"),
    re.compile(_NOT_WORD_CHAR + r"xox[baprs]-[A-Za-z0-9-]{10,}"),
    re.compile(_NOT_WORD_CHAR + r"AIza[0-9A-Za-z_-]{35}(?![0-9A-Za-z_-])"),
)

# Values that name or stand for a secret without being one.
_PLACEHOLDER_VALUE = re.compile(
    r"^(?:\$\{[^}]*\}|\{\{[^}]*\}\}|<[^<>]*>|\*{3,}|＊{3,}|[xX~]{3,}|"
    r"null|none|nil|true|false|undefined|redacted|masked|"
    r"os\.environ\S*|process\.env\S*|getenv\(|env\[.*\]|config\[.*\]|settings\.)",
    re.IGNORECASE,
)
_ENV_NAME_VALUE = re.compile(r"^[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+$")
# ``pwd: /home/user`` reports a working directory; ``password = getpass()`` is a
# call, not a value.
_PATH_VALUE = re.compile(r"^(?:[/~\\]|[A-Za-z]:[\\/])")
_DIGIT = re.compile(r"\d")
_WS = re.compile(r"\s")

# Prose forms (``密码是x``) only hide values that look like a secret. Without
# this gate a sentence such as ``密码是用于登录的`` would lose its object.
_PROSE_VALUE_MIN_LENGTH = 4


def _has_digit(text: str) -> bool:
    return _DIGIT.search(text) is not None


def _is_word_char(char: str) -> bool:
    """Return whether ``char`` continues a word for a ``\\b`` or look-behind."""
    return char == "_" or char.isalnum()


def _unquote(value: str) -> str:
    """Return a matched value without the pair of quotes that may wrap it."""
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        return value[1:-1]
    return value


def _is_placeholder_value(value: str) -> bool:
    return bool(_PLACEHOLDER_VALUE.match(value) or _ENV_NAME_VALUE.match(value))


def _accept_kv(match: re.Match[str]) -> bool:
    value = _unquote(match.group("value"))
    if match.string[match.end():match.end() + 1] == "(":
        return False
    if match.group("key").lower() == "pwd" and _PATH_VALUE.match(value):
        return False
    return not _is_placeholder_value(value)


def _accept_zh_kv(match: re.Match[str]) -> bool:
    value = _unquote(match.group("value"))
    if _is_placeholder_value(value):
        return False
    if match.group("sep") in {"是", "为"}:
        return len(value) >= _PROSE_VALUE_MIN_LENGTH and _has_digit(value)
    return True


def _accept_bearer(match: re.Match[str]) -> bool:
    # ``basic authentication`` or ``token generation`` is prose, not a credential.
    value = match.group("value")
    return _has_digit(value) or len(value) >= 20


@dataclass(frozen=True)
class _Rule:
    """One masking rule and how a hit is displayed."""

    rule_id: str
    pattern: re.Pattern[str]
    priority: int
    # Named group holding the secret. ``None`` hides the whole match.
    secret_group: str | None = None
    # Named group placed right before the secret that stays visible.
    prefix_group: str | None = None
    # True keeps a short head and tail, as the upstream web mask does for PII.
    reveal: bool = False
    accept: Callable[[re.Match[str]], bool] | None = None
    # Characters after a match that ``accept`` is allowed to look at.
    lookahead: int = 0


_SECRET_PRIORITY = 0
_TOKEN_PRIORITY = 1
_PII_PRIORITY = 2

_RULES: tuple[_Rule, ...] = (
    _Rule("private_key", _PRIVATE_KEY_PATTERN, _SECRET_PRIORITY),
    _Rule("url_password", _URL_PASSWORD_PATTERN, _SECRET_PRIORITY, "value", "prefix"),
    _Rule("url_token", _URL_TOKEN_PATTERN, _SECRET_PRIORITY),
    _Rule("bearer", _BEARER_PATTERN, _SECRET_PRIORITY, "value", "prefix", accept=_accept_bearer),
    _Rule("kv_secret", _KV_PATTERN, _SECRET_PRIORITY, "value", "prefix", accept=_accept_kv, lookahead=1),
    _Rule("kv_secret_zh", _ZH_KV_PATTERN, _SECRET_PRIORITY, "value", "prefix", accept=_accept_zh_kv),
    _Rule("jwt", _TOKEN_PATTERNS[0], _TOKEN_PRIORITY, reveal=True),
    _Rule("api_key", _TOKEN_PATTERNS[1], _TOKEN_PRIORITY, reveal=True),
    _Rule("aws_access_key", _TOKEN_PATTERNS[2], _TOKEN_PRIORITY, reveal=True),
    _Rule("aliyun_access_key", _TOKEN_PATTERNS[3], _TOKEN_PRIORITY, reveal=True),
    _Rule("github_token", _TOKEN_PATTERNS[4], _TOKEN_PRIORITY, reveal=True),
    _Rule("slack_token", _TOKEN_PATTERNS[5], _TOKEN_PRIORITY, reveal=True),
    _Rule("google_api_key", _TOKEN_PATTERNS[6], _TOKEN_PRIORITY, reveal=True),
    _Rule(
        "email",
        re.compile(r"\b[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[A-Za-z]{2,}\b"),
        _PII_PRIORITY,
        reveal=True,
    ),
    _Rule("cn_mobile", re.compile(r"(?<!\d)(?:\+?86[-\s]?)?1[3-9]\d{9}(?!\d)"), _PII_PRIORITY, reveal=True),
    _Rule("cn_id_card", re.compile(r"(?<![0-9A-Za-z])\d{17}[\dXx](?![0-9A-Za-z])"), _PII_PRIORITY, reveal=True),
)

# A secret that is still arriving and cannot be recognized yet. These never mask
# anything; they only hold back text until the secret is complete or turns out
# to be something else (for example ``host:port`` in a URL). A key without its
# value yet is held too, however much whitespace follows it.
_HOLD_PATTERNS = (
    re.compile(r"://[^@/\s:]{0,64}:[^@/\s]*\Z"),
    re.compile(r"://[^@/\s:]{8,}\Z"),
    re.compile(r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]*\Z"),
    re.compile(r"-----BEGIN [A-Z0-9 ]*\Z"),
    re.compile(
        r"(?i)(?:" + _KV_KEYWORD + r"|bearer|basic)[\"'`]?[ \t]*(?:[:=：][\"'` \t]*)?\Z"
    ),
    re.compile(r"(?:密码|口令|密钥|私钥|通行码|鉴权码)[ \t]*(?:是|为|[:：=＝][\"'` \t]*)?\Z"),
)

_REVEAL_HEAD = 3
_REVEAL_TAIL = 4
# Short secrets are hidden completely so that at least four characters stay
# covered, matching the display rule of the upstream web mask.
_REVEAL_MIN_LENGTH = 11

# ---------------------------------------------------------------------------
# Complete-text masking
# ---------------------------------------------------------------------------


class _Span(NamedTuple):
    start: int
    end: int
    rule: _Rule
    match: re.Match[str]


def _iter_spans(text: str, *, include_rejected: bool = False) -> list[_Span]:
    """Return every rule hit in ``text``.

    Args:
        text: Text to search.
        include_rejected: Also return hits whose rule rejected them. The stream
            masker needs them: cut inside such a hit would turn the shorter
            remainder into an accepted one.
    """
    spans: list[_Span] = []
    for rule in _RULES:
        for match in rule.pattern.finditer(text):
            if match.end() <= match.start():
                continue
            if not include_rejected and rule.accept is not None and not rule.accept(match):
                continue
            spans.append(_Span(match.start(), match.end(), rule, match))
    return spans


def _select_spans(spans: list[_Span]) -> list[_Span]:
    """Resolve overlaps: the more specific rule wins, then the longer span."""
    ordered = sorted(
        spans,
        key=lambda span: (span.rule.priority, span.start - span.end, span.start),
    )
    chosen: list[_Span] = []
    for span in ordered:
        if all(span.end <= kept.start or span.start >= kept.end for kept in chosen):
            chosen.append(span)
    chosen.sort(key=lambda span: span.start)
    return chosen


def _display_secret(secret: str, reveal: bool) -> str:
    if not reveal or len(secret) < _REVEAL_MIN_LENGTH:
        return MASK_STARS
    return secret[:_REVEAL_HEAD] + MASK_STARS + secret[-_REVEAL_TAIL:]


def _render(rule: _Rule, match: re.Match[str]) -> str:
    if rule.secret_group is None:
        return _display_secret(match.group(0), rule.reveal)
    prefix = match.group(rule.prefix_group) if rule.prefix_group else ""
    value = match.group(rule.secret_group)
    quote = value[0] if _unquote(value) != value else ""
    return prefix + quote + _display_secret(_unquote(value), rule.reveal) + quote


def mask_reasoning_text(text: str) -> str:
    """Mask secrets in reasoning text that has arrived in full.

    Args:
        text: Complete reasoning text.

    Returns:
        The text with every secret replaced. Input that is not a non-empty
        string is returned unchanged.
    """
    if not isinstance(text, str) or not text:
        return text
    pieces: list[str] = []
    cursor = 0
    for span in _select_spans(_iter_spans(text)):
        pieces.append(text[cursor:span.start])
        pieces.append(_render(span.rule, span.match))
        cursor = span.end
    if not pieces:
        return text
    pieces.append(text[cursor:])
    return "".join(pieces)


# ---------------------------------------------------------------------------
# Stream masking
# ---------------------------------------------------------------------------

# Text this close to the end of the buffer may still complete into a secret.
# It must cover the longest prefix a rule needs before its match becomes
# visible: 40 characters for a GitHub token. Rules that need more (a URL
# password, an e-mail domain, a private key header) also have a hold pattern.
_TAIL_HOLD = 48
# Text kept before the released offset so that look-around keeps its context.
_CONTEXT = 32
# How much further back the context may reach to start at a word boundary.
_MAX_CONTEXT_GROWTH = 256
# A secret without whitespace that grows past this length is closed by force.
_MAX_OPEN_SECRET = 2048


class ReasoningSecretStreamMasker:
    """Mask one reasoning stream that arrives in arbitrary chunks.

    ``push`` returns the part of the text that is safe to display now; it may be
    shorter than the chunk, or empty. ``finish`` returns what was held back and
    resets the masker. The concatenation of every ``push`` result and the
    ``finish`` result equals ``mask_reasoning_text`` of the whole text, except
    that a whitespace-free secret longer than ``_MAX_OPEN_SECRET`` is hidden
    completely instead of keeping a head and a tail.
    """

    def __init__(self) -> None:
        self._buffer = ""
        self._released_raw = 0
        self._released_masked = ""
        self._swallowing = False

    def push(self, chunk: str) -> str:
        """Feed one chunk and return the text that can be displayed now."""
        if not isinstance(chunk, str) or not chunk:
            return ""
        if self._swallowing:
            boundary = _WS.search(chunk)
            if boundary is None:
                return ""
            self._swallowing = False
            chunk = chunk[boundary.start():]
        self._buffer += chunk
        cut = self._stable_cut()
        if cut > self._released_raw:
            return self._release(cut)
        return self._force_close()

    def finish(self) -> str:
        """Return the text still held back and reset the masker."""
        if self._swallowing:
            released = ""
        else:
            whole = mask_reasoning_text(self._buffer)
            if whole.startswith(self._released_masked):
                released = whole[len(self._released_masked):]
            else:
                released = mask_reasoning_text(self._buffer[self._released_raw:])
        self._buffer = ""
        self._released_raw = 0
        self._released_masked = ""
        self._swallowing = False
        return released

    def _stable_cut(self) -> int:
        """Return the buffer offset up to which no later text can change the mask."""
        limit = len(self._buffer) - _TAIL_HOLD
        cut = limit
        for span in _iter_spans(self._buffer, include_rejected=True):
            if span.end + span.rule.lookahead > limit:
                cut = min(cut, span.start)
        for pattern in _HOLD_PATTERNS:
            for match in pattern.finditer(self._buffer):
                cut = min(cut, match.start())
        return max(cut, self._released_raw)

    def _release(self, cut: int) -> str:
        piece = mask_reasoning_text(self._buffer[:cut])
        if not piece.startswith(self._released_masked):
            # Later text changed a part that was already released. Hold
            # everything until ``finish`` rather than repeat or drop text.
            logger.debug("[reasoning_mask] released prefix changed; holding text until finish")
            return ""
        released = piece[len(self._released_masked):]
        self._released_raw = cut
        self._released_masked = piece
        self._trim()
        return released

    def _trim(self) -> None:
        """Drop released text, keeping a little context for look-around.

        The buffer keeps starting at a word boundary, so a rule that rejects a
        match glued to a letter or digit (``xeyJ...``) keeps rejecting it after
        the text in front has been dropped.
        """
        keep_from = max(0, self._released_raw - _CONTEXT)
        floor = max(0, keep_from - _MAX_CONTEXT_GROWTH)
        while keep_from > floor and _is_word_char(self._buffer[keep_from - 1]):
            keep_from -= 1
        if keep_from == 0:
            return
        context = self._buffer[keep_from:self._released_raw]
        prefix_masked = mask_reasoning_text(self._buffer[:keep_from])
        context_masked = mask_reasoning_text(context)
        if self._released_masked != prefix_masked + context_masked:
            # Cutting here would let a rule match differently without its
            # left context, so the buffer is kept whole for now.
            return
        self._buffer = self._buffer[keep_from:]
        self._released_raw -= keep_from
        self._released_masked = context_masked

    def _force_close(self) -> str:
        """Close a whitespace-free secret that has grown past ``_MAX_OPEN_SECRET``."""
        length = len(self._buffer)
        for span in _select_spans(_iter_spans(self._buffer)):
            if span.end != length or span.start < self._released_raw:
                continue
            value = span.match.group(span.rule.secret_group) if span.rule.secret_group else None
            if value is None:
                value = self._buffer[span.start:]
            if len(value) < _MAX_OPEN_SECRET or _WS.search(value):
                continue
            # The key in front of an assignment stays visible.
            prefix = span.match.group(span.rule.prefix_group) if span.rule.prefix_group else ""
            head = mask_reasoning_text(self._buffer[:span.start])
            if not head.startswith(self._released_masked):
                return ""
            released = head[len(self._released_masked):] + prefix + MASK_STARS
            self._buffer = self._buffer[:span.start] + prefix + MASK_STARS
            self._released_raw = len(self._buffer)
            self._released_masked = head + prefix + MASK_STARS
            self._swallowing = True
            self._trim()
            return released
        return ""


# ---------------------------------------------------------------------------
# History records and the config switch
# ---------------------------------------------------------------------------

REASONING_EVENT_TYPE = "chat.reasoning"
# A history page holds dozens of records; the switch is read once per window.
_SWITCH_CACHE_SECONDS = 5.0
_switch_cache: tuple[float, bool] | None = None
_switch_cache_lock = threading.Lock()


def reasoning_secret_mask_enabled() -> bool:
    """Return whether reasoning is masked, from the environment or ``config.yaml``.

    The environment variable is checked first and needs no config file. A
    missing config block, or a config that cannot be read, keeps masking off.
    """
    global _switch_cache
    now = time.monotonic()
    with _switch_cache_lock:
        cached = _switch_cache
    if cached is not None and now - cached[0] < _SWITCH_CACHE_SECONDS:
        return cached[1]
    enabled = False
    try:
        from jiuwenswarm.common.config import get_reasoning_secret_mask_enabled

        enabled = get_reasoning_secret_mask_enabled()
    except Exception:  # noqa: BLE001 - an unreadable config must not change the switch
        logger.debug("[reasoning_mask] config unavailable, masking stays off", exc_info=True)
    with _switch_cache_lock:
        _switch_cache = (now, enabled)
    return enabled


def reset_reasoning_secret_mask_cache() -> None:
    """Forget the cached switch so that the next call reads the config again."""
    global _switch_cache
    with _switch_cache_lock:
        _switch_cache = None


def mask_reasoning_record(record: dict) -> dict:
    """Return a history record whose reasoning text is masked.

    Args:
        record: A history record about to be sent to a client. It is not
            modified; a copy is returned when masking changes something.

    Returns:
        The original record when nothing was masked, otherwise the copy.
    """
    if not reasoning_secret_mask_enabled() or not isinstance(record, dict):
        return record
    if record.get("role") == "user":
        return record
    changes: dict[str, object] = {}
    if record.get("event_type") == REASONING_EVENT_TYPE:
        content = record.get("content")
        if isinstance(content, str) and content:
            changes["content"] = mask_reasoning_text(content)
    reasoning = record.get("reasoning_content")
    if isinstance(reasoning, str) and reasoning:
        changes["reasoning_content"] = mask_reasoning_text(reasoning)
    if not changes or all(record.get(key) == value for key, value in changes.items()):
        return record
    return {**record, **changes}


__all__ = [
    "MASK_STARS",
    "REASONING_EVENT_TYPE",
    "ReasoningSecretStreamMasker",
    "mask_reasoning_record",
    "mask_reasoning_text",
    "reset_reasoning_secret_mask_cache",
]
