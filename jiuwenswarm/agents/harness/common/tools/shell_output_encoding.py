# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Decode Windows shell output with byte-level UTF-16 and GBK detection.

The upstream ``output_encoding`` heuristic prefers UTF-8 whenever the
bytes decode cleanly, which misreads GBK byte pairs that also form valid
UTF-8 (for example GBK ``目录`` decodes to ``Ŀ¼``).  This module keeps
the shell code page only as a hint, recognises UTF-16 with or without a
BOM before any hint is applied, and handles truncated or invalid bytes.
"""

from __future__ import annotations

import codecs
from typing import Any, Optional

_LOCK_AFTER_BYTES = 256
_GB_FALLBACKS = ("gb18030", "gbk", "cp936")
_UTF16_LE_BOM = codecs.BOM_UTF16_LE
_UTF16_BE_BOM = codecs.BOM_UTF16_BE
_REPLACEMENT = "\ufffd"


def _suspicious_count(text: str) -> int:
    """Count characters typical of GBK bytes misread as UTF-8.

    Latin letters, combining marks, control characters and replacement
    characters rarely appear in Chinese Windows shell output, while GBK
    byte pairs that form valid UTF-8 decode into those ranges.

    Args:
        text: Decoded text to inspect.

    Returns:
        Number of suspicious characters.
    """
    count = 0
    for char in text:
        codepoint = ord(char)
        if codepoint == 0xFFFD:
            count += 1
        elif codepoint < 0x20:
            if char not in "\t\n\r":
                count += 1
        elif 0x80 <= codepoint <= 0x9F:
            count += 1
        elif 0x00C0 <= codepoint <= 0x024F:
            if codepoint not in (0x00D7, 0x00F7):
                count += 1
        elif 0x0250 <= codepoint <= 0x036F:
            count += 1
        elif 0x0370 <= codepoint <= 0x04FF:
            count += 1
        elif 0x0590 <= codepoint <= 0x06FF:
            count += 1
        elif 0x1E00 <= codepoint <= 0x1EFF:
            count += 1
    return count


def detect_utf16(data: bytes) -> Optional[str]:
    """Detect UTF-16 byte order, preferring BOMs to NUL patterns.

    Args:
        data: Raw output bytes.

    Returns:
        ``"utf-16-le"``, ``"utf-16-be"`` or ``None`` when the bytes do not
        look like UTF-16.
    """
    if not data:
        return None
    if data.startswith(_UTF16_LE_BOM):
        return "utf-16-le"
    if data.startswith(_UTF16_BE_BOM):
        return "utf-16-be"
    sample = data[:512]
    pairs = len(sample) // 2
    if pairs < 2:
        return None
    even_nuls = sum(
        1 for index in range(0, pairs * 2, 2) if sample[index] == 0
    )
    odd_nuls = sum(
        1 for index in range(1, pairs * 2, 2) if sample[index] == 0
    )
    even_ratio = even_nuls / pairs
    odd_ratio = odd_nuls / pairs
    if odd_ratio >= 0.3 and even_ratio <= 0.05:
        return "utf-16-le"
    if even_ratio >= 0.3 and odd_ratio <= 0.05:
        return "utf-16-be"
    return None


def _strict_decode(data: bytes, encoding: str) -> Optional[str]:
    """Decode *data* strictly, returning ``None`` on any failure.

    Args:
        data: Raw bytes to decode.
        encoding: Python codec name.

    Returns:
        Decoded text, or ``None`` when decoding or lookup failed.
    """
    try:
        return data.decode(encoding)
    except (UnicodeDecodeError, LookupError):
        return None


def _decode_as(data: bytes, encoding: str) -> str:
    """Decode *data* with replacement and strip a leading BOM if matching.

    Args:
        data: Raw bytes to decode.
        encoding: Python codec name.

    Returns:
        Decoded text.
    """
    if encoding == "utf-16-le" and data.startswith(_UTF16_LE_BOM):
        data = data[len(_UTF16_LE_BOM):]
    elif encoding == "utf-16-be" and data.startswith(_UTF16_BE_BOM):
        data = data[len(_UTF16_BE_BOM):]
    return data.decode(encoding, errors="replace")


def _utf8_fails_only_at_tail(data: bytes) -> bool:
    """Return True when strict UTF-8 fails only on an incomplete tail.

    Mirrors the upstream guard for ``head -c`` style truncation so a
    valid UTF-8 buffer cut mid-character is not treated as GBK.

    Args:
        data: Raw bytes that are not strict UTF-8.

    Returns:
        ``True`` if everything before the final incomplete sequence is
        strict UTF-8.
    """
    try:
        data.decode("utf-8")
    except UnicodeDecodeError as exc:
        if exc.start < max(0, len(data) - 3):
            return False
        try:
            data[:exc.start].decode("utf-8")
        except UnicodeDecodeError:
            return False
        return True
    return False


def _normalize_hint(encoding: Optional[str]) -> Optional[str]:
    """Normalize a caller-supplied codec hint.

    Args:
        encoding: Hint from the shell operation options.

    Returns:
        A usable non-UTF-8 codec name, or ``None`` when the hint is empty,
        UTF-8 (UTF-8 is always detected directly) or unknown.
    """
    if not encoding:
        return None
    name = str(encoding).strip().lower()
    if not name or name in {
        "utf-8", "utf8", "utf_8", "utf-8-sig", "utf_8_sig",
    }:
        return None
    try:
        codecs.lookup(name)
    except LookupError:
        return None
    return name


def _choose_encoding(data: bytes, encoding: Optional[str] = None) -> str:
    """Choose the codec for one shell output buffer.

    Args:
        data: Raw output bytes.
        encoding: Optional code page hint from the shell type.

    Returns:
        Python codec name to decode *data* with.
    """
    if not data:
        return "utf-8"
    utf16 = detect_utf16(data)
    if utf16 is not None:
        return utf16
    if data.startswith(codecs.BOM_UTF8):
        return "utf-8-sig"

    best_encoding: Optional[str] = None
    best_score: Optional[int] = None
    utf8_text = _strict_decode(data, "utf-8")
    if utf8_text is not None:
        suspicious = _suspicious_count(utf8_text)
        if suspicious == 0:
            return "utf-8"
        best_encoding, best_score = "utf-8", suspicious
    elif _utf8_fails_only_at_tail(data):
        return "utf-8"

    candidates: list[str] = []
    hint = _normalize_hint(encoding)
    if hint:
        candidates.append(hint)
    for name in _GB_FALLBACKS:
        if name not in candidates:
            candidates.append(name)

    for name in candidates:
        text = _strict_decode(data, name)
        if text is None:
            continue
        suspicious = _suspicious_count(text)
        if best_score is None or suspicious < best_score:
            best_encoding, best_score = name, suspicious
    if best_encoding is not None:
        return best_encoding

    best_encoding = "gb18030"
    best_replacements: Optional[int] = None
    for name in candidates:
        try:
            text = data.decode(name, errors="replace")
        except LookupError:
            continue
        replacements = text.count(_REPLACEMENT)
        if best_replacements is None or replacements < best_replacements:
            best_encoding, best_replacements = name, replacements
    return best_encoding


def decode_shell_output(
        data: bytes, encoding: Optional[str] = None,
) -> str:
    """Decode one complete buffer of Windows shell output.

    Args:
        data: Raw stdout or stderr bytes.
        encoding: Optional code page hint from the shell type.

    Returns:
        Decoded text.
    """
    if not data:
        return ""
    chosen = _choose_encoding(data, encoding)
    return _decode_as(data, chosen)


class ShellIncrementalDecoder:
    """Incremental decoder that follows :func:`decode_shell_output`.

    Buffers until 256 bytes or end of stream before locking the codec,
    except for UTF-16 and UTF-8 BOMs detected in the first bytes.  Once
    locked, the codec's incremental decoder handles multibyte characters
    and odd UTF-16 boundaries split across chunks.
    """

    def __init__(self, encoding: Optional[str] = None) -> None:
        """Create a streaming decoder.

        Args:
            encoding: Optional code page hint from the shell type.
        """
        self._hint = encoding
        self._pending = bytearray()
        self._decoder: Any = None

    def feed(self, chunk: bytes, *, final: bool = False) -> str:
        """Feed one chunk and return decoded text available so far.

        Args:
            chunk: New raw bytes, which may be empty.
            final: Whether this call marks the end of the stream.

        Returns:
            Decoded text; empty when more bytes are needed to lock a codec.
        """
        if chunk:
            self._pending.extend(chunk)
        if self._decoder is None:
            self._try_lock_bom()
            if self._decoder is None:
                if not final and len(self._pending) < _LOCK_AFTER_BYTES:
                    return ""
                data = bytes(self._pending)
                self._pending.clear()
                chosen = _choose_encoding(data, self._hint)
                self._decoder = codecs.getincrementaldecoder(chosen)(
                    errors="replace",
                )
                return self._decoder.decode(data, final=final)
        data = bytes(self._pending)
        self._pending.clear()
        if not data and not final:
            return ""
        return self._decoder.decode(data, final=final)

    def _try_lock_bom(self) -> None:
        """Lock a known BOM as soon as enough bytes are buffered."""
        data = bytes(self._pending)
        if len(data) >= len(_UTF16_LE_BOM) and data.startswith(
            _UTF16_LE_BOM,
        ):
            self._pending = bytearray(data[len(_UTF16_LE_BOM):])
            self._decoder = codecs.getincrementaldecoder("utf-16-le")(
                errors="replace",
            )
        elif len(data) >= len(_UTF16_BE_BOM) and data.startswith(
            _UTF16_BE_BOM,
        ):
            self._pending = bytearray(data[len(_UTF16_BE_BOM):])
            self._decoder = codecs.getincrementaldecoder("utf-16-be")(
                errors="replace",
            )
        elif len(data) >= len(codecs.BOM_UTF8) and data.startswith(
            codecs.BOM_UTF8,
        ):
            self._pending = bytearray(data[len(codecs.BOM_UTF8):])
            self._decoder = codecs.getincrementaldecoder("utf-8")(
                errors="replace",
            )
