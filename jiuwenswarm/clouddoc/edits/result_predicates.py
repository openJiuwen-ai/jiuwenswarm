"""D19 tier 3a: the predicate rail.

The mandate machinery verifies the boundary of an action, never its result: an
instruction saying "剪短" (shorten) is satisfied by machinery-standards the moment
the edit lands inside the quoted range -- even if the rewrite came out *longer*.
The full result belongs to ring ⑥, a person; but a family of explicit instructions
implies a predicate that is mechanically decidable over the edit pair itself, and
for those the data is already in hand before the write: old and new are both known.

So this rail is a pure function over the edits, evaluated **before** the write, in
the same posture as the range rail: the range rail bounds *where*, this bounds
*which direction*. A definite violation refuses the whole batch; anything the
lexicon does not confidently recognise passes untouched -- a predicate rail that
guesses would manufacture refusals out of its own misreadings.

The honest boundary, stated once and pinned by tests: this verifies the
**mechanizable projection** of an instruction, not the instruction. "剪短但保留三个
要点" has a checkable half (length) and a semantic half (the three points), and the
second half stays with the person. Claiming more than the projection would be the
capability-facade failure in reverse -- delivering a sliver and declaring the whole.
"""

from __future__ import annotations

import re
from collections.abc import Callable

# An edit pair as the rail sees it: (old, new). ``old`` is None on the region form,
# where the before-image is computed by the provider and not available here; the
# predicates that need it skip rather than guess.
Pair = tuple[str | None, str]

# The ASCII apostrophe is not a quote mark here: it is the one in "don't" and "Bob's".
_QUOTE = r"[「\"“『]([^」\"”』]{1,120})[」\"”』]"


def _shorter(pairs: list[Pair]) -> str | None:
    if not pairs:
        return None  # nothing written, so no result to compare
    olds = [old for old, _ in pairs]
    if any(old is None for old in olds):
        return None  # region form carries no before-image here; nothing to compare
    total_old = sum(len(old) for old in olds if old is not None)
    total_new = sum(len(n) for _, n in pairs)
    if total_new >= total_old:
        return f"结果 {total_new} 字符，不短于原文 {total_old} 字符"
    return None


def _emptied(pairs: list[Pair]) -> str | None:
    kept = [n for _, n in pairs if n.strip()]
    if kept:
        return f"仍写入了非空内容（{len(kept)} 处）"
    return None


def _removed(target: str) -> Callable[[list[Pair]], str | None]:
    def check(pairs: list[Pair]) -> str | None:
        olds = [old for old, _ in pairs]
        # The region form has no before-image here and is not judged.
        if not pairs or any(old is None for old in olds):
            return None
        before = sum(old.count(target) for old in olds if old is not None)
        after = sum(new.count(target) for _, new in pairs)
        # A removal must replace text that holds the target, and leave fewer of it:
        # "去掉「的」" on "我的的书" keeps the one 的 it was not about.
        if before == 0:
            return f"被改写的原文里没有「{target}」，它仍留在文档中"
        if after >= before:
            return f"「{target}」在改写前后都出现 {before}→{after} 次，没有减少"
        return None

    return check


def _became(target: str) -> Callable[[list[Pair]], str | None]:
    def check(pairs: list[Pair]) -> str | None:
        if not any(target in n for _, n in pairs):
            return f"写入内容中找不到「{target}」"
        return None

    return check


# A verb whose clause holds one of these, before or after it, is not an instruction to
# do it: "不要剪短", "别再把这段剪短了", "剪短就不用了", "扩写而不是缩短". The clause runs
# between punctuation marks, however long the words in between. 「别」 counts only
# outside the words that merely contain it (特别, 区别, 别的 ...); 「能不能」 and
# 「可不可以」 ask politely and negate nothing.
_NEGATION = re.compile(
    r"(?<!能)不能|(?<!可)不可|[不未毋](?:需要|需|必|用|要|应|该)|不是"
    r"|不\s*(?:再\s*)?(?=剪短|缩短|精简|清空|删|去掉|改|换|替换)"
    r"|没必要|没有必要|用不着|无需|无须|勿|禁止"
    r"|(?<![特个区类分辨性告离差级识鉴派判])别(?![的处人])"
    r"|\b(?:don['’]t|do not|not|never|no|no need to|rather than|instead of)\b",
    re.IGNORECASE,
)
_CLAUSE_BREAK = re.compile(r"[，。；！？：,.;!?:\n]")

# Quoted spans name the text to change ("把「不需要审批」改成..."): their words are not
# the instruction's own. They are masked before verbs, negations and clause breaks are
# looked for, keeping every position in place.
_QUOTED_SPAN = re.compile(r"[「『“\"][^」』”\"]*[」』”\"]")
_MASK = "\0"

# A quote followed by one of these is a pattern or one of several choices, not the
# literal text the result must hold or lose: "改成「YYYY-MM-DD」格式", "「我们」或「咱们」".
_NOT_LITERAL = re.compile(r"\s*(?:格式|样式|形式|之类|这样|那样|或者?|\bor\b)", re.IGNORECASE)
# 清空 followed by these is about formatting, and a clear followed by a rewrite ends
# with text in place.
_CLEAR = r"清空(?!格式|样式)"
_REWRITE = re.compile(r"重写|重新写|改写|写成|写一版|换成|改成|替换|填")


def _clause(masked: str, at: int) -> str:
    """The clause of the masked instruction holding position ``at``."""
    lo = max((m.end() for m in _CLAUSE_BREAK.finditer(masked, 0, at)), default=0)
    nxt = _CLAUSE_BREAK.search(masked, at)
    return masked[lo:nxt.start() if nxt else len(masked)]


def implied_predicates(instruction: str) -> list[tuple[str, Callable[[list[Pair]], str | None]]]:
    """The predicates an instruction confidently implies, as (label, check) pairs.

    Conservative on purpose: a verb the lexicon does not match yields nothing, a
    negated verb ("不要剪短", "don't shorten") yields nothing, a verb inside a quote
    yields nothing, and an instruction matching several verbs yields all of them --
    "删掉X，其余剪短" should be held to both.
    """
    text = instruction or ""
    masked = _QUOTED_SPAN.sub(lambda m: _MASK * len(m.group()), text)
    out: list[tuple[str, Callable[[list[Pair]], str | None]]] = []

    def asked(pattern: str) -> list[re.Match[str]]:
        return [
            m
            for m in re.finditer(pattern, text, re.IGNORECASE)
            if masked[m.start()] != _MASK and not _NEGATION.search(_clause(masked, m.start()))
        ]

    def literal(m: re.Match[str], group: int) -> str | None:
        """The quoted target, or None when the quote is not a literal text."""
        if _NOT_LITERAL.match(text, m.end(group) + 1):
            return None
        return m.group(group).strip() or None

    if asked(r"剪短|缩短|精简|shorten|make it shorter"):
        out.append(("剪短：结果应比原文短", _shorter))
    if asked(_CLEAR) and not _REWRITE.search(masked):
        out.append(("清空：结果应为空", _emptied))
    removal = rf"(?:删掉|删除|去掉)\s*(?:所有的?|全部的?)?\s*{_QUOTE}|把\s*{_QUOTE}\s*(?:删掉|删除|去掉)"
    for m in asked(removal):
        t = literal(m, 1 if m.group(1) is not None else 2)
        if t:
            out.append((f"删掉「{t}」：改写应去掉它", _removed(t)))
    # The new text follows 改成/改为/换成/替换为, or is the second quote of
    # "替换「X」为「Y」". "用「Y」替换「X」" puts the new text first; it is not judged
    # rather than misread.
    replaced = rf"(?:改成|改为|换成|替换[为成])\s*{_QUOTE}|替换\s*{_QUOTE}\s*[为成]\s*{_QUOTE}"
    for m in asked(replaced):
        t = literal(m, 1 if m.group(1) is not None else 3)
        if t:
            out.append((f"改成「{t}」：结果应含它", _became(t)))
    return out


def check_result_predicates(instruction: str, pairs: list[Pair]) -> str | None:
    """None when every implied predicate holds (or none is implied); otherwise the
    first violation, worded for the refusal that carries it.
    """
    for label, check in implied_predicates(instruction):
        detail = check(pairs)
        if detail:
            return f"指令蕴含的结果条件不满足——{label}；实际：{detail}"
    return None
