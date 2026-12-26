# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Mask secrets inside model reasoning before it reaches a display surface.

Only display copies are rewritten: live ``chat.reasoning`` frames and the
``reasoning_content`` of history records sent back to a client. Durable history
and the text handed back to the model keep the original text.

Masking reuses :func:`jiuwenswarm.common.utils.mask_sensitive`, the sanitizer
shared by logging and config display. The rules below run first and cover what
it does not: credentials inside a URL, an opaque token after ``Bearer``, a key
followed by a full-width separator, a Chinese assignment (``密码是x``), an
e-mail address glued to Chinese text, and the body of a PEM private key.
"""

from __future__ import annotations

import logging
import re
from typing import Any

from jiuwenswarm.common.config import get_reasoning_secret_mask_enabled
from jiuwenswarm.common.utils import mask_sensitive

logger = logging.getLogger(__name__)

MASK = "＊＊＊＊"
REASONING_EVENT_TYPE = "chat.reasoning"

_URL_USERINFO = re.compile(
    r"(?<=://)(?:(?P<user>[^@/\s:]{0,64}:)(?P<password>[^@/\s\"'<>]+)|(?P<token>[^@/\s:]{20,}))(?=@)"
)
_AUTH_SCHEME = re.compile(r"(?i)\b(?P<scheme>bearer|basic)[ \t]+(?P<token>[A-Za-z0-9\-._~+/=]{8,})")
_FULL_WIDTH_KEY_VALUE = re.compile(
    r"(?i)(?<![A-Za-z0-9])(?P<key>[\w.-]{0,40}(?:password|passwd|pwd|secret|token|api[_-]?key|authorization"
    r"|credentials?|private[_-]?key)[\"']?[ \t]*[：＝][ \t]*[\"']?)[^\s\"'<>，。]+"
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
    # ``basic authentication`` is prose, not a credential.
    token = match.group("token")
    if not any(char.isdigit() for char in token) and len(token) < 20:
        return match.group(0)
    return match.group("scheme") + " " + MASK


def _zh_replacement(match: re.Match[str]) -> str:
    # ``密码是`` is also ordinary prose; only a value with a digit is a secret.
    value = match.group("value")
    if match.group("sep") in "是为" and not any(char.isdigit() for char in value):
        return match.group(0)
    return match.group("key") + match.group("sep") + MASK


# A cut right after such a run keeps every secret made of one unbroken run.
_BOUNDARY = re.compile(r"[\s，。；、！？,;]+")
# A private key header whose block has not been closed yet, or a header that
# is still arriving (``-----BEGIN OPENSSH PRI``).
_OPEN_PRIVATE_KEY = re.compile(
    r"-----BEGIN (?:[A-Z0-9 -]*\Z"
    r"|[A-Z0-9 ]*PRIVATE KEY-----(?:(?!-----END [A-Z0-9 ]*PRIVATE KEY-----)[\s\S])*\Z)"
)
_KEY_BEFORE_VALUE = re.compile(r"(?:[:=：＝]|(?:密码|口令|密钥|私钥)(?:是|为))$")
_SEPARATORS = ":=：＝"
# A command-line flag or an authentication scheme takes its value after a space.
_VALUE_AFTER_SPACE = re.compile(r"(?:--?[\w-]+|bearer|basic)$", re.IGNORECASE)


def _safe_cut(text: str) -> int:
    """Return the offset just past the last boundary that cannot split a secret."""
    limit = len(text)
    block = _OPEN_PRIVATE_KEY.search(text)
    if block is not None:
        limit = block.start()
    cut = 0
    for match in _BOUNDARY.finditer(text, 0, limit):
        end = match.start()
        following = text[match.end():match.end() + 1]
        # A boundary at the very end waits for the character after it. A boundary
        # between a key and its value, between a flag or scheme word and its
        # value, or inside quotes on its line is never a safe place to cut.
        if not following or following in _SEPARATORS:
            continue
        if _KEY_BEFORE_VALUE.search(text[max(0, end - 12):end]):
            continue
        if _VALUE_AFTER_SPACE.search(text[max(0, end - 80):end]):
            continue
        if text[text.rfind("\n", 0, end) + 1:end].count('"') % 2:
            continue
        cut = match.end()
    return cut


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
    if not _enabled() or not isinstance(record, dict) or record.get("role") == "user":
        return record
    changes: dict[str, Any] = {}
    if record.get("event_type") == REASONING_EVENT_TYPE:
        changes["content"] = mask_reasoning_text(record.get("content"))
    if "reasoning_content" in record:
        changes["reasoning_content"] = mask_reasoning_text(record.get("reasoning_content"))
    if all(record.get(key) == value for key, value in changes.items()):
        return record
    return {**record, **changes}


def _enabled() -> bool:
    try:
        return get_reasoning_secret_mask_enabled()
    except Exception:  # noqa: BLE001 - a config that cannot be read keeps masking off
        logger.warning("[reasoning_mask] switch unavailable, masking stays off", exc_info=True)
        return False


__all__ = [
    "MASK",
    "REASONING_EVENT_TYPE",
    "ReasoningSecretStreamMasker",
    "mask_reasoning_record",
    "mask_reasoning_text",
]
