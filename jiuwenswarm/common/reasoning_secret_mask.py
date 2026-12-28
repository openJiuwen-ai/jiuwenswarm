# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Mask secrets inside model reasoning before it reaches a display surface.

Only display copies are rewritten: live ``chat.reasoning`` frames and the
``reasoning_content`` of history records sent back to a client. Durable history
and the text handed back to the model keep the original text.

Masking reuses :func:`jiuwenswarm.common.utils.mask_sensitive`, the sanitizer
shared by logging and config display. The rules below run first and cover what
it does not: a password inside a URL, a token after ``Bearer`` or ``Basic``, a
quoted value with spaces, a key followed by a full-width separator, a Chinese
assignment (``密码是x``), an e-mail address glued to Chinese text, and the body
of a PEM private key.
"""

from __future__ import annotations

import logging
import re
import time
from typing import Any

from jiuwenswarm.common.config import get_reasoning_secret_mask_enabled
from jiuwenswarm.common.utils import mask_sensitive

logger = logging.getLogger(__name__)

MASK = "＊＊＊＊"
REASONING_EVENT_TYPE = "chat.reasoning"

_SECRET_KEY = "password|passwd|pwd|secret|token|api[_-]?key|authorization|credentials?|private[_-]?key"
# A quoted value may contain spaces. ``mask_sensitive`` hides only its first
# word unless the key itself is quoted.
_QUOTED_KEY_VALUE = re.compile(
    r"(?i)(?<![A-Za-z0-9])(?P<key>[\w.-]{0,40}(?:" + _SECRET_KEY + r")[\"']?[ \t]*[:=：＝][ \t]*)"
    r"(?P<quote>[\"'])(?:(?!(?P=quote))[^\n])*(?P=quote)"
)
# ``mask_sensitive`` only knows the ASCII separators ``:`` and ``=``.
_FULL_WIDTH_KEY_VALUE = re.compile(
    r"(?i)(?<![A-Za-z0-9])(?P<key>[\w.-]{0,40}(?:" + _SECRET_KEY + r")[\"']?[ \t]*[：＝][ \t]*[\"']?)"
    r"[^\s\"'<>，。]+"
)
# What a password inside a URL may contain. It excludes the punctuation that
# also ends a released piece of a stream, so a URL password is never split.
_URL_PASSWORD_CHARS = r"[^@/\s\"'<>，。；、！？]"
_URL_USERINFO = re.compile(
    r"(?<=://)(?:(?P<user>[^@/\s:]{0,64}:)(?P<password>" + _URL_PASSWORD_CHARS + r"+)"
    r"|(?P<token>[^@/\s:]{20,}))(?=@)"
)
_AUTH_SCHEME = re.compile(
    r"(?i)(?P<context>\bauthorization[\"']?[ \t]*[:=：][ \t]*)?(?P<scheme>bearer|basic)[ \t]+"
    r"(?P<token>[A-Za-z0-9\-._~+/=]{8,})"
)
_ZH_KEY_VALUE = re.compile(
    r"(?P<key>密码|口令|密钥|私钥)(?P<sep>是|为|[:：=＝])[ \t]*"
    r"(?P<value>\"[^\"\n]+\"|'[^'\n]+'|[^\s\"'<>（）()\[\]【】,;，；、。]+)"
)
# The right side is left open so that an address glued to Chinese text is found.
_EMAIL = re.compile(r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
# A header followed by its Base64 body lines. Text that is not a body line,
# such as prose quoting a header, stays visible.
_PRIVATE_KEY_BODY = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----(?:[ \t]*\r?\n[A-Za-z0-9+/=]{16,})*"
)
# ``mask_sensitive`` writes ASCII asterisks. Full-width ones do not collide with
# the Markdown emphasis a model may write around a secret.
_ASCII_MASK = re.compile(r"\*{6}(?:\(fp:[0-9a-f]{8}\))?")


def mask_reasoning_text(text: str) -> str:
    """Mask secrets in reasoning text that has arrived in full.

    Args:
        text: Complete reasoning text.

    Returns:
        The masked text. Input that is not a non-empty string is returned
        unchanged; text that could not be checked is replaced by ``MASK``.
    """
    if not isinstance(text, str) or not text:
        return text
    try:
        text = _URL_USERINFO.sub(_url_replacement, text)
        text = _AUTH_SCHEME.sub(_auth_replacement, text)
        text = _QUOTED_KEY_VALUE.sub(_quoted_replacement, text)
        text = _FULL_WIDTH_KEY_VALUE.sub(lambda match: match.group("key") + MASK, text)
        text = _ZH_KEY_VALUE.sub(_zh_replacement, text)
        text = _EMAIL.sub(MASK, text)
        text = _PRIVATE_KEY_BODY.sub(MASK, text)
        return _ASCII_MASK.sub(MASK, mask_sensitive(text))
    except Exception:  # noqa: BLE001 - text that could not be checked is not shown
        logger.warning("[reasoning_mask] masking failed; reasoning text withheld", exc_info=True)
        return MASK


def _url_replacement(match: re.Match[str]) -> str:
    if match.group("token") is not None:
        return MASK
    return match.group("user") + MASK


def _auth_replacement(match: re.Match[str]) -> str:
    # ``basic authentication`` is prose. Only a lowercase word without an
    # ``Authorization`` key in front is read as prose; anything else is a token.
    token = match.group("token")
    if match.group("context") is None and token.isalpha() and token.islower():
        return match.group(0)
    return (match.group("context") or "") + match.group("scheme") + " " + MASK


def _quoted_replacement(match: re.Match[str]) -> str:
    quote = match.group("quote")
    return match.group("key") + quote + MASK + quote


def _zh_replacement(match: re.Match[str]) -> str:
    # ``密码是`` is also ordinary prose; only a value with a digit is a secret.
    value = match.group("value")
    if match.group("sep") in "是为" and not any(char.isdigit() for char in value):
        return match.group(0)
    return match.group("key") + match.group("sep") + MASK


# A cut right after such a run keeps every secret made of one unbroken run.
_BOUNDARY_CHARS = frozenset(" \t\r\n\f\v，。；、！？,;")
# A private key header whose block has not been closed yet, or a header that is
# still arriving (``-----BEGIN OPENSSH PRI``).
_OPEN_PRIVATE_KEY = re.compile(
    r"-----BEGIN (?:[A-Z0-9 -]*\Z"
    r"|[A-Z0-9 ]*PRIVATE KEY-----(?:(?!-----END [A-Z0-9 ]*PRIVATE KEY-----)[\s\S])*\Z)"
)
_KEY_BEFORE_VALUE = re.compile(r"(?:[:=：＝]|(?:密码|口令|密钥|私钥)(?:是|为))$")
_SEPARATORS = ":=：＝"
_INSIDE_URL_USERINFO = re.compile(r"://[^@/\s]*\Z")
# A command-line flag or an authentication scheme takes its value after a space.
_VALUE_AFTER_SPACE = re.compile(r"(?:--?[\w-]+|bearer|basic)$", re.IGNORECASE)
# At most this much text is walked back to find a boundary. A safe boundary
# further back is only found later, when one nearer to the end appears.
_SCAN_WINDOW = 512


def _safe_cut(text: str) -> int:
    """Return the offset just past the newest boundary that cannot split a secret."""
    limit = len(text)
    held = _OPEN_PRIVATE_KEY.search(text)
    if held is not None:
        limit = held.start()
    # Nothing after an opening quote is safe while the value is still arriving.
    for quote in "\"'":
        opening = text.rfind(quote, 0, limit)
        if _opens_quoted_value(text, opening):
            limit = opening
    end = limit
    while end > max(0, limit - _SCAN_WINDOW):
        if text[end - 1] not in _BOUNDARY_CHARS:
            end -= 1
            continue
        start = end - 1
        while start and text[start - 1] in _BOUNDARY_CHARS:
            start -= 1
        if end < len(text) and _is_safe_cut(text, start, text[end]):
            return end
        end = start
    return 0


def _is_safe_cut(text: str, start: int, following: str) -> bool:
    """Return whether text may be cut right before ``following``, after the boundary run."""
    # Never between a key and its value, between a flag or scheme word and its
    # value, inside the userinfo of a URL, or inside a quoted value.
    if following in _SEPARATORS:
        return False
    if _KEY_BEFORE_VALUE.search(text[max(0, start - 12):start]):
        return False
    if _VALUE_AFTER_SPACE.search(text[max(0, start - 80):start]):
        return False
    if _INSIDE_URL_USERINFO.search(text[max(0, start - 256):start]):
        return False
    return not any(_opens_quoted_value(text, text.rfind(quote, 0, start)) for quote in "\"'")


def _opens_quoted_value(text: str, opening: int) -> bool:
    """Return whether the quote at ``opening`` follows a separator, so it opens a value."""
    if opening < 0:
        return False
    return _KEY_BEFORE_VALUE.search(text[max(0, opening - 16):opening].rstrip(" \t")) is not None


class ReasoningSecretStreamMasker:
    """Mask one reasoning stream that arrives in arbitrary chunks.

    ``push`` returns the text that can be displayed now, which may be empty.
    Text is released only behind a boundary that cannot split a secret, so a
    secret split across chunks is masked the same way as in the complete text.
    ``finish`` returns what was held back and resets the masker.
    """

    def __init__(self) -> None:
        self._pending = ""

    def push(self, chunk: str) -> str:
        """Feed one chunk and return the text that can be displayed now."""
        if isinstance(chunk, str) and chunk:
            self._pending += chunk
            cut = _safe_cut(self._pending)
            if cut:
                text, self._pending = self._pending[:cut], self._pending[cut:]
                return mask_reasoning_text(text)
        return ""

    def finish(self) -> str:
        """Return the text still held back and reset the masker."""
        text, self._pending = self._pending, ""
        return mask_reasoning_text(text)


def mask_reasoning_record(record: dict[str, Any]) -> dict[str, Any]:
    """Return a history record whose reasoning text is masked.

    Args:
        record: A history record about to be sent to a client. It is not
            modified; a copy is returned when masking changes something.

    Returns:
        The original record when nothing was masked, otherwise the copy.
    """
    if not reasoning_mask_enabled() or not isinstance(record, dict) or record.get("role") == "user":
        return record
    changes: dict[str, Any] = {}
    if record.get("event_type") == REASONING_EVENT_TYPE:
        changes["content"] = mask_reasoning_text(record.get("content"))
    if "reasoning_content" in record:
        changes["reasoning_content"] = mask_reasoning_text(record.get("reasoning_content"))
    if all(record.get(key) == value for key, value in changes.items()):
        return record
    return {**record, **changes}


_SWITCH_CACHE_SECONDS = 5.0
_switch_checked_at = float("-inf")
_switch_value = False


def reasoning_mask_enabled() -> bool:
    """Return whether reasoning is masked, from the environment or ``config.yaml``.

    The switch is read again at most every ``_SWITCH_CACHE_SECONDS``: a history
    page masks dozens of records, and reading the configuration costs more than
    masking one record. A configuration that cannot be read keeps masking off.
    """
    global _switch_checked_at, _switch_value
    now = time.monotonic()
    if now - _switch_checked_at >= _SWITCH_CACHE_SECONDS:
        _switch_checked_at = now
        try:
            _switch_value = get_reasoning_secret_mask_enabled()
        except Exception:  # noqa: BLE001 - a config that cannot be read keeps masking off
            logger.warning("[reasoning_mask] switch unavailable, masking stays off", exc_info=True)
            _switch_value = False
    return _switch_value


def reset_reasoning_mask_cache() -> None:
    """Forget the cached switch so that the next call reads it again."""
    global _switch_checked_at
    _switch_checked_at = float("-inf")


__all__ = [
    "MASK",
    "REASONING_EVENT_TYPE",
    "ReasoningSecretStreamMasker",
    "mask_reasoning_record",
    "mask_reasoning_text",
    "reasoning_mask_enabled",
    "reset_reasoning_mask_cache",
]
