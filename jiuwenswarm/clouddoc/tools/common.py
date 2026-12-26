"""Names, refusals and helpers shared by every clouddoc tool group."""

from __future__ import annotations

import functools
import logging
import re
from collections.abc import Callable
from typing import Any

from jiuwenswarm.clouddoc.providers.base import (
    PRE_MUTATION_KINDS,
    ProviderError,
)
from jiuwenswarm.clouddoc.tools.cards import (
    LocalFunction,
    Tool,
    ToolCard,
)

logger = logging.getLogger(__name__)


# Timeout for one tool call. The framework defaults to 300s; every clouddoc tool is a
# single API call, so 60s leaves ample room for retries while staying far below
# turn_timeout_seconds (540), and one stuck call cannot eat the whole turn.
_TOOL_TIMEOUT_S = 60

# Tools permitted in an unattended session. **A literal list, never set subtraction**:
# written as a subtraction, a newly added tool would quietly join the allowlist.
#
# The closed set is a **family keyed by watch mode**, not one set. There is exactly
# one mode -- ``apply_scoped``, the only level a watch can be granted at -- so the
# family has one member. The keying matters: an unknown or missing mode must resolve
# to the **strictest** answer, and the strictest answer is an **empty set**, not
# some other family's tools.
#
# There is deliberately no read-and-reply family. Read + reply is what every turn
# already has without any mandate, so as a "safety tier" it would delegate nothing
# but the right to run a turn at all -- and refusing to run the turn is strictly
# safer than running a narrowed one.
UNATTENDED_FAMILIES: dict[str, frozenset[str]] = {
    "apply_scoped": frozenset(
        {
            "clouddoc_read",
            "clouddoc_list_comments",
            "clouddoc_apply_for_comment",  # the bounded direct-apply primitive
            "clouddoc_reply_comment",
        }
    ),
}


def unattended_allowlist_for(mode: str | None) -> frozenset[str]:
    """The closed set for one unattended turn. Missing/unknown mode -> **empty**.

    The empty set is the last line of defence, not the working path: with the
    watch registry binary, the watcher does not dispatch at all without an
    ``apply_scoped`` mandate, so a turn carrying any other mode should not exist.
    If one ever does -- a stale in-flight payload, a ledger from another release,
    a bug -- it gets no tools rather than a narrower toolset, because there is no
    such thing as a safer toolset here: every tool below apply is one the agent
    can already use outside a mandate.

    Inverse operations (``UNATTENDED_FORBIDDEN_PREFIXES``) are stripped here too. A
    family is a hand-written set and a future edit could add one to it by mistake; subtracting them at the one place
    every caller goes through means that mistake cannot reach a turn.
    """
    family = UNATTENDED_FAMILIES.get(mode or "", frozenset())
    return frozenset(
        t for t in family if not t.startswith(UNATTENDED_FORBIDDEN_PREFIXES)
    )


# Every tool this toolkit registers, and the one place the names are written down.
#
# Four things need this list: the toolkit that builds them, the team runtime's
# whitelist, the scene hook's branch, and the permission config. A list copied four
# times drifts, and the drift is silent -- a tool missing from the team whitelist
# simply does not appear, with no error anywhere.
#
# The order is the order a person meets them: read, then discuss, then change, then
# the working-style pair.
#
# **Thirteen.** A count stated in prose drifts the same way a copied list does, so
# the tuple is the source of truth, compared against what the toolkit actually builds.
ALL_TOOL_NAMES: tuple[str, ...] = (
    "clouddoc_read",
    "clouddoc_list_comments",
    "clouddoc_reply_comment",
    "clouddoc_list_documents",
    "clouddoc_create_document",
    "clouddoc_share_document",
    "clouddoc_trash_document",
    "clouddoc_batch_edit",
    "clouddoc_write_region",
    "clouddoc_add_page",
    "clouddoc_apply_for_comment",
    "clouddoc_workmode_get",
    "clouddoc_workmode_edit",
)


# The widest family: registration-time stripping reads it as "everything an
# unattended turn could ever hold", and the per-mode narrowing still applies at
# tool selection.
UNATTENDED_ALLOWLIST = UNATTENDED_FAMILIES["apply_scoped"]

# Named explicitly and refused unconditionally, so no future set operation can drag
# them back in.
UNATTENDED_DENYLIST = frozenset(
    {
        "clouddoc_batch_edit",
        "clouddoc_write_region",
        # A comment authorizes the passage it marks. A new worksheet or slide is by
        # definition outside every passage, so no comment can ever be the warrant
        # for one -- this is a structural refusal, not a caution.
        "clouddoc_add_page",
        "clouddoc_list_documents",
        "clouddoc_create_document",
        # The other two lifecycle acts: a comment must not be able to hand out access
        # or make a document disappear.
        "clouddoc_share_document",
        "clouddoc_trash_document",
        # workmode is deployer configuration: an unattended turn editing its own
        # working style would let a convention rewrite the conventions.
        "clouddoc_workmode_get",
        "clouddoc_workmode_edit",
    }
)

# Reverting is authorised only from the principal's attended surfaces -- chat and
# the history view -- and never handed to an unattended turn, or a crafted comment could
# talk the agent into undoing the last batch and erase someone's legitimate edit.
#
# Today this holds because reverting is not an agent tool at all: it lives on the panel's
# websocket methods, which a turn cannot reach. That is an accident of where the feature
# landed rather than a rule, so the rule is written down: anything matching this belongs
# in the denylist above the moment it becomes a tool.
UNATTENDED_FORBIDDEN_PREFIXES = ("clouddoc_revert", "clouddoc_unhighlight")


def _normalize_for_match(text: str) -> str:
    """Casefold and strip everything that is not a letter or digit.

    Titles and the way people type them differ in spacing, punctuation and case --
    "My Document 01", "my document 01", "「My Document 01」" are one name. Comparing the
    raw strings would refuse a user who did name the document, and a rail that fires on
    correct input gets switched off.
    """
    return "".join(ch for ch in text.casefold() if ch.isalnum())


# Shorter than this after normalization, a name proves nothing: an emoji-only or
# punctuation-only title normalizes to "", which every text contains, and a one-letter
# title is found inside almost any sentence.
_MIN_NAME_CHARS = 2


def _named_in(name: str | None, said: str) -> bool:
    """Whether the person's raw text ``said`` names ``name``.

    Compared under the normalization above, so spacing, punctuation and case do not
    matter. A name in Latin letters and digits must also stand as a word of its own:
    "Plan" is not named by "planning", nor "AB" by "about". Text in scripts written
    without spaces has no word boundary to check and is matched as it is.
    """
    key = _normalize_for_match(name or "")
    if len(key) < _MIN_NAME_CHARS or key not in _normalize_for_match(said):
        return False
    if not key.isascii():
        return True
    spelled = r"[\W_]*".join(re.escape(ch) for ch in key)
    pattern = rf"(?<![a-z0-9]){spelled}(?![a-z0-9])"
    return re.search(pattern, said.casefold()) is not None


def _named_docs(names: dict[str, list[str]], said: str) -> set[str]:
    """Which candidates the person's text ``said`` names, given each one's names.

    A name that only appears inside a longer name the person said does not count:
    with "Plan" and "Plan B" both managed, "update Plan B" names the second only.
    """
    hits = {
        cand: [_normalize_for_match(n) for n in ns if _named_in(n, said)]
        for cand, ns in names.items()
    }
    found: set[str] = set()
    for cand, keys in hits.items():
        others: list[str] = []
        for other, ks in hits.items():
            if other != cand:
                others.extend(ks)
        if any(not _inside_longer(key, others) for key in keys):
            found.add(cand)
    return found


def _inside_longer(key: str, names: list[str]) -> bool:
    """Whether ``key`` only appears as part of one of the longer ``names``."""
    return any(key in name and key != name for name in names)


def _ok(**payload: Any) -> dict:
    return {"ok": True, "detail": "", **payload}


def _write_refusal(exc: ProviderError) -> dict:
    """A platform failure on a write, in the structured form every other refusal takes.

    A failure the platform reported before acting (``PRE_MUTATION_KINDS``) means nothing
    landed. Any other kind -- ``unknown``, or ``transport`` for a timeout or a dropped
    connection -- means it may have landed, and a blind resend is how one edit becomes
    two, so the refusal forbids it in words the model acts on.
    """
    if _outcome_unknown(exc):
        return _fail(
            f"写入结果未知：平台没有确认这批改动是否落地（{exc}）。"
            "**不要原样重发**——先用 clouddoc_read 回读当前正文核对，"
            "确认没有落地后再决定是否重写；回执账本里这笔写入以实际记录为准。",
            status="unknown",
            kind=exc.kind,
        )
    return _fail(f"写入失败（{exc.kind}）：{exc}。本批未落地。", status=exc.kind)


def _outcome_unknown(exc: ProviderError) -> bool:
    """Whether a failed write may still have landed on the platform."""
    return exc.kind not in PRE_MUTATION_KINDS


def _fail(detail: str, **payload: Any) -> dict:
    """A refusal, in both vocabularies.

    Every guardrail in this toolkit refuses by explaining -- which markdown marker is in
    the way, which document was not read first, why a range cannot be widened -- and those
    sentences are the feature, not decoration: they are how "the rule is code, not prompt"
    reaches the person and the model that has to act on it.

    Without a bridge they reach neither. The refusal travels in ``detail`` while the
    runtime's tool envelope reports ``error``, so a batch edit refused for containing
    ``##`` would arrive at the model as ``success=False error=''`` -- a failure with no
    reason, after which a model tends to narrate that it wrote the document and stop.

    Both keys carry the same sentence. ``detail`` is what this toolkit's own callers and
    the panel read; ``error`` is what the envelope surfaces. An explicit ``error`` in
    ``payload`` still wins, for the few places that distinguish them.
    """
    return {"ok": False, "detail": detail, "error": detail, **payload}


# --------------------------------------------------------------------- effect classes
#
# What kind of thing each tool does, on the two axes that matter for a permission
# mode: blast radius and reversibility. A mode decides where the ask line sits; it
# never decides what a tool *is*. Two classes sit below a floor no mode can lift:
# ``grant`` changes authorization itself (what Full Access hands out is the power to
# act, never the power to grant further), and
# ``irreversible_write`` is a write whose misjudgment cannot be absorbed afterwards.
#
# ``revertible_write`` is a mechanical fact, not a label: it holds only while the
# write path produces content-complete receipts. The writers re-check that at call
# time and demote themselves -- a broken receipt chain must tighten the gate, not
# loosen the bookkeeping: a capability lost means a tier lowered.
EFFECT_CLASSES: dict[str, str] = {
    "clouddoc_read": "read",
    "clouddoc_list_comments": "read",
    "clouddoc_list_documents": "read",
    "clouddoc_workmode_get": "read",
    "clouddoc_reply_comment": "communicate",
    "clouddoc_batch_edit": "revertible_write",
    "clouddoc_write_region": "revertible_write",
    "clouddoc_add_page": "revertible_write",
    "clouddoc_apply_for_comment": "revertible_write",
    # A workmode edit's inverse is the same edit reversed, and the file is local
    # deployment style, not a shared document.
    "clouddoc_workmode_edit": "revertible_write",
    # Creation *and sharing* in one act: the addresses gain access they did not have.
    # That is a change to authorization, not to content.
    "clouddoc_create_document": "grant",
    "clouddoc_share_document": "grant",
    # Trashing keeps the document (Google restores it; Feishu keeps it in the recycle
    # bin for a person to restore), but it takes the document away from everyone who
    # had it, and on Feishu no call brings it back: floor-class, always asked.
    "clouddoc_trash_document": "irreversible_write",
}


def _ellipsize(text: str, limit: int) -> str:
    return text if len(text) <= limit else f"{text[: limit - 1]}…"


def _no_quote_detail(kind: str) -> str:
    """Why a comment carries no quoted text, diagnosed per format.

    On Google a comment on a **cell range** stores no ``quotedFileContent`` at all, and
    its anchor's range id resolves through no public Sheets surface; a comment on a
    **single cell** carries that cell's value. So on a spreadsheet an absent quote is
    the platform's ordinary answer to a multi-cell selection, not an expired anchor,
    and the detail points at what works: select one cell, or say which cells in chat,
    where ``clouddoc_write_region`` addresses cells directly.
    """
    if kind == "spreadsheet":
        return (
            "这条批注没有可用的修改边界：Google 对表格的**多格选区**不保存引用文本，"
            "区域锚点也无法解析成格子地址。请选中**单个格子**重新评论，"
            "或到 Jiuwen chat 里说明要改哪些格子（chat 路径可逐格直改）。"
        )
    return "没有引用任何正文（锚点已失效）"


DOC_ID_PARAM = {
    "type": "string",
    "description": "文档分享链接或文档 id。",
}


def make_tool(
    name: str,
    description: str,
    input_params: dict,
    func: Callable[..., Any],
    *,
    parallel_safe: bool = True,
) -> Tool:
    card = ToolCard(
        id=name,
        name=name,
        description=description,
        input_params=input_params,
        parallel_safe=parallel_safe,
        properties={
            "resilience": {"timeout_s": _TOOL_TIMEOUT_S},
            # What kind of thing this tool does, on the axes a
            # permission mode reasons about. Looked up, never defaulted -- a
            # tool without a class is a registration error, not a read.
            "effect_class": EFFECT_CLASSES[name],
        },
    )
    return LocalFunction(card=card, func=_never_raises(name, func))


def _never_raises(name: str, func: Callable[..., Any]) -> Callable[..., Any]:
    """Turn an exception escaping a tool into a refusal the model can read.

    The tools answer ``{"ok": False, ...}`` for every failure they anticipate. An
    exception they did not anticipate may come after the platform acted, so the
    refusal says the outcome is unknown and asks for a read before any retry.
    """

    @functools.wraps(func)
    async def guarded(*args: Any, **kwargs: Any) -> Any:
        try:
            return await func(*args, **kwargs)
        except Exception as exc:
            logger.exception("[clouddoc] tool %s raised", name)
            return _fail(
                f"工具内部错误（{type(exc).__name__}）。这次操作的结果未知："
                "不要直接重试，先读一遍文档核实是否已生效，再告诉用户。",
                status="unknown",
            )

    return guarded
