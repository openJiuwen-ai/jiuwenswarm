# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Zero-dependency query language detection.

The heuristic is deliberately conservative: it cleans code / URLs / error text
before counting, and abstains (returns ``None``) whenever the remaining prose is
too short or lacks clear English evidence. Callers treat ``None`` as "fall back
to the preference chain".
"""

from __future__ import annotations

import re

_HAN_START = "\u4e00"
_HAN_END = "\u9fff"
_KANA_RE = re.compile(r"[\u3040-\u30ff]")

_FENCED_CODE_RE = re.compile(r"```.*?```|~~~.*?~~~", re.S)
_INLINE_CODE_RE = re.compile(r"`[^`\n]*`")
# Stop at whitespace, quotes and CJK so a URL glued to Chinese text does not
# swallow the surrounding sentence.
_URL_RE = re.compile(r"(?:https?://|www\.)[^\s<>\"'`\u4e00-\u9fff]+", re.I)

# Raw token candidates; leading/trailing separators are trimmed before use.
_RAW_TOKEN_RE = re.compile(r"[A-Za-z0-9_./\\-]+")
_CODE_SHAPE_RE = re.compile(r"[0-9_/\\.]|[a-z][A-Z]")

_STACK_START_RE = re.compile(
    r"^[ \t]*(?:Traceback\b|File \"|at\s+\S+[.(]|Caused by:|"
    r"raise\s+[A-Za-z_]\w*\s*\(|\.\.\. \d+ more)"
)
# A real exception line ends with a colon; "Error handling is broken" is prose.
_ERROR_LINE_RE = re.compile(
    r"^[ \t]*[A-Za-z_][\w.]*(?:Error|Exception|Warning)\s*:"
)
_CODE_LINE_RE = re.compile(
    r"^[ \t]*(?:def\s|class\s|async\s+def\s|import\s|from\s+\S+\s+import\s|"
    r"lambda\b|if\s+__name__|@\w|#|"
    r"[A-Za-z_]\w*\s*=[^=]|(?:print|console\.log)\s*\()"
)
_INDENTED_CODE_RE = re.compile(r"^[ \t]+(?:return|await|yield|raise)\b")
_CALL_LINE_RE = re.compile(r"^[ \t]*[A-Za-z_][\w.]*\s*\(.*\)\s*;?[ \t]*$")

_ERROR_INLINE_RE = re.compile(
    r"Traceback \(most recent call last\):?|\b[A-Za-z]+(?:Error|Exception|Warning)\b"
)
_FILE_INLINE_RE = re.compile(r'File "[^"]*", line \d+(?:, in .*)?')

# Unambiguous programming keywords. Ambiguous English words such as "in", "is",
# "for", "from", "try" are intentionally excluded.
_CODE_KEYWORDS = frozenset(
    {
        "def",
        "async",
        "await",
        "return",
        "import",
        "class",
        "lambda",
        "yield",
        "self",
        "none",
        "true",
        "false",
        "elif",
        "except",
        "finally",
        "print",
    }
)

# Grammatical English words used as evidence that the prose is actually English.
_FUNCTION_WORDS = frozenset(
    {
        "the",
        "a",
        "an",
        "is",
        "are",
        "was",
        "were",
        "be",
        "been",
        "being",
        "am",
        "do",
        "does",
        "did",
        "to",
        "of",
        "in",
        "on",
        "at",
        "and",
        "or",
        "for",
        "with",
        "from",
        "by",
        "as",
        "this",
        "that",
        "these",
        "those",
        "how",
        "why",
        "what",
        "when",
        "where",
        "who",
        "which",
        "please",
        "could",
        "would",
        "should",
        "can",
        "will",
        "my",
        "your",
        "our",
        "their",
        "it",
        "its",
        "we",
        "you",
        "they",
        "he",
        "she",
        "i",
        "me",
        "us",
        "them",
        "here",
        "there",
        "not",
        "no",
    }
)

CJK_RATIO_THRESHOLD = 0.25
_MIN_LANGUAGE_EVIDENCE = 4
_MIN_ENGLISH_LETTERS = 8


def _is_code_token(token: str) -> bool:
    lowered = token.lower()
    if lowered in _CODE_KEYWORDS:
        return True
    return bool(_CODE_SHAPE_RE.search(token))


def _iter_natural_words(text: str):
    for match in _RAW_TOKEN_RE.finditer(text):
        token = match.group(0).strip("._/\\-")
        if not token or not token[0].isalpha():
            continue
        if _is_code_token(token):
            continue
        yield token


def _has_cjk_prose(text: str) -> bool:
    return any(_HAN_START <= ch <= _HAN_END for ch in text) or bool(
        _KANA_RE.search(text)
    )


def clean_query_text(text: object) -> str:
    """Strip code, URLs and error stacks, keeping the user's own prose."""
    if not isinstance(text, str):
        return ""
    cleaned = text.strip()
    if not cleaned:
        return ""
    cleaned = _FENCED_CODE_RE.sub(" ", cleaned)
    cleaned = _INLINE_CODE_RE.sub(" ", cleaned)
    cleaned = _URL_RE.sub(" ", cleaned)
    # Unbalanced fence: drop the remainder, which is almost always code.
    for fence in ("```", "~~~"):
        if fence in cleaned:
            cleaned = cleaned.split(fence, 1)[0]

    kept: list[str] = []
    in_stack = False
    for line in cleaned.splitlines():
        if _has_cjk_prose(line):
            in_stack = False
            line = _ERROR_INLINE_RE.sub(" ", line)
            line = _FILE_INLINE_RE.sub(" ", line)
            kept.append(line)
            continue
        if _STACK_START_RE.match(line) or _ERROR_LINE_RE.match(line):
            in_stack = True
            continue
        if (
            _CODE_LINE_RE.match(line)
            or _INDENTED_CODE_RE.match(line)
            or _CALL_LINE_RE.match(line)
        ):
            continue
        if in_stack:
            continue
        kept.append(line)
    return " ".join(kept)


def has_english_evidence(text: object) -> bool:
    """Return True when cleaned text contains enough natural English prose."""
    if not isinstance(text, str):
        return False
    words = list(_iter_natural_words(text))
    letters = sum(len(word) for word in words)
    if letters < _MIN_ENGLISH_LETTERS:
        return False
    return any(word.lower() in _FUNCTION_WORDS for word in words)


class HeuristicQueryLanguageDetector:
    """Zero-dependency detector used when lingua is unavailable or disabled."""

    name = "heuristic"

    def detect(self, text: object) -> str | None:
        if not isinstance(text, str):
            return None
        cleaned = clean_query_text(text)
        if not cleaned.strip():
            return None
        cjk = sum(_HAN_START <= ch <= _HAN_END for ch in cleaned)
        kana = len(_KANA_RE.findall(cleaned))
        # Kana is not Han: a kana-heavy turn is not Chinese. The product only
        # ships zh/en, so let the caller fall back to the preference chain.
        if kana and kana >= cjk:
            return None
        words = list(_iter_natural_words(cleaned))
        latin = sum(len(word) for word in words)
        total = cjk + latin
        if cjk > 0 and latin == 0:
            return "zh"
        if total < _MIN_LANGUAGE_EVIDENCE:
            return None
        if cjk / total >= CJK_RATIO_THRESHOLD:
            return "zh"
        if has_english_evidence(cleaned):
            return "en"
        return None

    def warmup(self) -> None:
        """Nothing to preload for the heuristic detector."""
