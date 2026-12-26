"""The chat path's write: ``clouddoc_batch_edit`` and the checks around it."""

from __future__ import annotations

import logging
import re
from typing import Any

from jiuwenswarm.clouddoc.providers.base import EditResult, ProviderError
from jiuwenswarm.clouddoc.tools.base import ToolkitBase
from jiuwenswarm.clouddoc.tools.cards import (
    Tool,
)
from jiuwenswarm.clouddoc.tools.common import (
    DOC_ID_PARAM,
    _fail,
    _no_quote_detail,
    _ok,
    _write_refusal,
    make_tool,
)

logger = logging.getLogger(__name__)


# A string that is mostly an A1 address, with or without a sheet prefix and with or
# without something appended after a colon. Deliberately narrow: a cell may legitimately
# contain the text "A1", and refusing that would be worse than the failure this catches.
# What it looks for is a coordinate being used *as* the payload -- "Sheet1!A1:大家好".
_ADDRESS_LIKE = re.compile(
    r"^(?:'[^']+'|[A-Za-z][\w ]*)![A-Z]+\d+(?::.*)?$|^[A-Z]+\d+:[A-Z]+\d+$"
)


def _unescape_literals(s: str) -> str:
    r"""Turn the two-character sequences ``\n`` / ``\t`` / ``\"`` into what they denote.

    Only these three, and only as a repair attempt whose result must still be found in
    the body -- a blanket ``unicode_escape`` would also mangle real backslashes in the
    document's own text.
    """
    return s.replace("\\n", "\n").replace("\\t", "\t").replace('\\"', '"')


def _repair_escapes(
    pairs: list[tuple[str, str]], body: str
) -> tuple[list[tuple[str, str]], bool]:
    r"""Fix anchors that carry a literal ``\n`` where the body has a newline.

    Returns the pairs and whether anything was repaired. A pair is only rewritten when
    the original anchor is absent from the body **and** the unescaped one is present, so
    this can never redirect an edit that was already going to land.
    """
    out: list[tuple[str, str]] = []
    changed = False
    for old, new in pairs:
        if old and old not in body:
            fixed = _unescape_literals(old)
            if fixed != old and fixed in body:
                out.append((fixed, _unescape_literals(new)))
                changed = True
                continue
        out.append((old, new))
    return out, changed


def _first_missing_anchor(
    pairs: list[tuple[str, str]], body: str
) -> tuple[int, str] | None:
    """The first (index, old_string) that is not in the body, or None if all are."""
    for i, (old, _new) in enumerate(pairs):
        if old and old not in body:
            return i, old
    return None


def _declared_scope(edit: Any) -> str:
    """The structural tier one edit declares, from the closed menu.

    Anything unrecognised resolves to ``exact``, the selection itself: a typo or an
    unknown tier must never buy a bigger window than the person marked. Without the
    rails package (the import is guarded so the write tool survives) nothing can
    enforce a widened window, so every tier resolves to ``exact``.
    """
    if not isinstance(edit, dict):
        return "exact"
    raw = str(edit.get("scope") or "").strip().lower()
    if not raw:
        return "exact"
    try:
        from jiuwenswarm.clouddoc.edits.range_rail import SCOPES
    except Exception:  # noqa: BLE001 - no rail, no widening
        return "exact"
    return raw if raw in SCOPES else "exact"


def _declared_comment_ids(edit: Any) -> list[str] | None:
    """The comment ids one edit declares, from either spelling, or None if malformed.

    ``for_comment_ids`` serves several comments on the same passage; the singular
    ``for_comment_id`` means a list of one. Both are read and merged, so neither can
    hide the other. A field that is present but is not a string or a list of strings
    is malformed: dropping it would turn a scoped edit into an unscoped one.
    """
    if not isinstance(edit, dict):
        return []
    out: list[str] = []
    for field in ("for_comment_ids", "for_comment_id"):
        raw = edit.get(field)
        if raw is None:
            continue
        if isinstance(raw, str):
            raw = [raw]
        if not isinstance(raw, (list, tuple)) or not all(isinstance(x, str) for x in raw):
            return None
        for item in raw:
            cid = item.strip()
            # De-duplicated in order: the same id twice is one comment, and letting it
            # through twice would put a duplicate in the receipt's mapping.
            if cid and cid not in out:
                out.append(cid)
    return out


# ---------------------------------------------------------------- edit normalisation

_STRUCTURAL_MD = (
    ("行首的 #", lambda ln: re.match(r"#{1,6}(\s|$)", ln.lstrip()) is not None),
    ("行首的列表记号", lambda ln: ln.lstrip()[:2] in ("- ", "* ", "+ ")),
)


def _count_structural(text: str) -> dict[str, int]:
    counts = {name: 0 for name, _ in _STRUCTURAL_MD}
    for line in text.split("\n"):
        for name, test in _STRUCTURAL_MD:
            if test(line):
                counts[name] += 1
    counts["成对的 **"] = text.count("**") // 2
    return counts


def _introduces_structural_markup(pairs: list[tuple[str, str]]) -> str | None:
    """Structural markdown only, and only what the edit **adds**.

    A stray asterisk is ordinary prose (``*args``), while ``## Heading``, ``- item`` at
    a line start and paired ``**bold**`` land as those characters. Only an increase
    counts, so a rewrite that keeps markup the document already has is allowed.
    """
    for old, new in pairs:
        before, after = _count_structural(old), _count_structural(new)
        for name in after:
            if after[name] > before[name]:
                return name
    return None


def _normalize_edits(
    edits: Any, *, allow_empty_old: bool = False
) -> tuple[list[tuple[str, str]], str | None]:
    if not edits:
        return [], "缺少 edits"
    if not isinstance(edits, list):
        return [], "edits 必须是数组"
    pairs: list[tuple[str, str]] = []
    for i, item in enumerate(edits):
        if not isinstance(item, dict):
            return [], f"edits[{i}] 必须是对象"
        old = item.get("old_string")
        new = item.get("new_string")
        if old is None and allow_empty_old:
            old = ""
        if not isinstance(old, str) or (not old and not allow_empty_old):
            return [], f"edits[{i}].old_string 缺失或为空"
        if not isinstance(new, str):
            return [], f"edits[{i}].new_string 缺失"
        pairs.append((old, new))
    return pairs, None


class EditingTools(ToolkitBase):


    async def _check_comment_scopes(
        self,
        doc_id: str,
        snapshot: Any,
        pairs: list[tuple[str, str]],
        scoped: list[tuple[int, tuple[str, ...], str]],
    ) -> dict | None:
        """Validate edits that declare ``for_comment_id`` against that comment's range.

        The rail is imported lazily so a deployment without it keeps its write tool. Then a
        single-comment scope (a usability precheck here: a person is present and the write
        is behind an ask) goes through with a warning, but a scope naming **several**
        comments is refused: whether they overlap is decided by the same import, and
        unchecked, two comments at opposite ends of a document would become one range
        covering everything.

        Unknown comment ids are refused rather than skipped, so a fabricated id cannot buy
        an unscoped edit that looks scoped.
        """
        self._scoped_window = None
        # The ids are checked first, with or without the rail: checking that a comment
        # exists needs only the comment list.
        try:
            comments = await self._once("comments", doc_id)
        except ProviderError as exc:
            return _fail(f"无法读取评论以校验修改范围（{exc.kind}）：{exc}")
        quoted_by_id = {c.comment_id: (c.quoted_text or "") for c in comments}
        for idx, cids, _tier in scoped:
            for cid in cids:
                if cid not in quoted_by_id:
                    return _fail(
                        f"edits[{idx}] 声明的评论不存在：{cid!r}。"
                        "请用 clouddoc_list_comments 取回真实的 comment_id。"
                    )
                if not quoted_by_id[cid]:
                    kind = getattr(snapshot, "kind", "") or ""
                    if kind == "spreadsheet":
                        return _fail(
                            f"评论 {cid} 无法作为修改范围。{_no_quote_detail(kind)}"
                        )
                    return _fail(
                        f"评论 {cid} 没有引用任何正文（锚点已失效），无法作为修改范围。"
                        "请让用户确认要改哪一句，改用普通编辑。"
                    )
        try:
            from jiuwenswarm.clouddoc.edits.range_rail import (
                check_range,
                union_window,
            )
        except Exception:  # noqa: BLE001
            merged = [cids for _, cids, _sc in scoped if len(cids) > 1]
            if merged:
                return _fail(
                    "范围轨不可用，无法校验多条批注是否引用同一处正文，"
                    "因此拒绝合并修改。请为每条批注分别提交一处修改。"
                )
            logger.warning("[clouddoc] range rail unavailable, comment scopes unchecked")
            return None
        cfg = await self._rail_cfg(doc_id)
        # Keyed by the comments **and** the declared tier: two edits serving one comment
        # at different tiers are two different authorizations, not one group. The ids
        # are sorted so the order they were listed in does not split a group.
        by_scope: dict[tuple[tuple[str, ...], str], list[tuple[str, str]]] = {}
        for idx, cids, tier in scoped:
            by_scope.setdefault((tuple(sorted(cids)), tier), []).append(pairs[idx])

        approved: list[tuple[int, int]] = []
        for (cids, tier), group in by_scope.items():
            quotes = [quoted_by_id[c] for c in cids]
            # One declared comment keeps the single-quote path, so its diagnostics stay
            # the ones a model has been answering to. Several go through the merge,
            # which refuses ids whose text does not actually overlap.
            if len(quotes) == 1:
                check = check_range(snapshot, quotes[0], group, cfg, scope=tier)
            else:
                # A merged window is already a claim that several selections describe one
                # place. Widening it structurally on top would compound two widenings, and
                # the unattended path does not offer that either -- merged stays exact.
                if tier != "exact":
                    return _fail(
                        f"为多条评论（{', '.join(cids)}）声明的合并修改不能同时声明 "
                        f"scope={tier!r}。合并窗只支持 exact；要按结构放宽，请对每条评论"
                        "分别提交一处修改。"
                    )
                merged, failure = union_window(snapshot, quotes, cfg)
                if failure is not None:
                    return _fail(
                        f"为评论 {', '.join(cids)} 声明的合并修改无法成立：{failure.detail}。"
                        "**整批未做任何修改。**",
                        verdict=failure.verdict.value,
                    )
                check = check_range(snapshot, quotes[0], group, cfg, window=merged)
            if not check.ok:
                return _fail(
                    f"为评论 {', '.join(cids)} 声明的修改超出了引用范围：{check.detail}。"
                    "**整批未做任何修改。**请把这一处收窄到评论锚定的句子附近再试。",
                    verdict=check.verdict.value,
                )
            approved.append((check.window_lo, check.window_hi))
        # One scope group means one approved window, and the provider must judge
        # uniqueness by the same rule the rail did -- the rail window can be as small
        # as the exact quote, so re-judging across the whole body would refuse edits
        # the rail passed (a quote of "42" is unique in its cell but not everywhere in
        # a sheet). Several groups have no single window; those keep whole-body
        # locating, which only ever errs stricter.
        self._scoped_window = approved[0] if len(approved) == 1 else None
        return None


    async def _refuse_non_atomic_batch(self, doc_id: str, count: int) -> dict | None:
        """Refuse a multi-edit batch on a provider that cannot make it one write.

        A provider that does not answer is treated as capable: the flag lets a platform
        decline, and failing closed would take the write tool away for reasons unrelated
        to the write.
        """
        try:
            caps = await self._once("caps", doc_id)
        except Exception:  # noqa: BLE001 - see the docstring: silence means capable
            return None
        if getattr(caps, "atomic_batch", True):
            return None
        return _fail(
            f"本平台不支持一次提交多处修改（本次 {count} 处）。"
            "请逐条处理——分多次调用，每次只改一处。"
        )

    async def _content_refusal(
        self, canonical: str, snap: Any, pairs: list[tuple[str, str]], cfg: Any,
    ) -> dict | None:
        """Every check on what a batch would write, for the first send and the resend.

        * **Structural markdown, on a plain-text body**, where ``## Heading`` lands as
          those characters. A markdown body (Feishu documents) renders it.
        * **Emptying a cell or a shape, on a grid or a deck.** Once a cell is empty no
          ``old_string`` can find it again, so a delete followed by a write-back loses the
          content. Clearing is a region write of empty content.
        * **An address written as content, on a grid or a deck**: a model with no "move"
          writes ``Sheet1!A1:...`` into the cell; the refusal names the tool that moves it.
        * **The per-write caps**, as on the unattended path: eleven edits or a page of new
          text is not what "change a few things" approved.
        """
        if await self._text_domain(canonical) == "plain":
            marker = _introduces_structural_markup(pairs)
            if marker:
                return _fail(
                    f"这段内容含 markdown 记号 {marker!r}，而本文档正文是纯文本——"
                    "记号会原样出现在文档里。请写成不带记号的散文，章节标题用单独一行普通文字。"
                )
        if snap.kind in ("spreadsheet", "presentation"):
            whole = {
                snap.text[g.char_start:g.char_end].strip()
                for g in (getattr(snap, "segments", None) or ()) if g.address
            }
            emptied = next(
                (old for old, new in pairs
                 if old and not new.strip() and (not whole or old.strip() in whole)),
                "",
            )
            if emptied:
                return _fail(
                    f"把 {emptied[:20]!r} 删空之后，这个格子就再也写不回去了——"
                    "文本替换要靠被替换的文字定位，空格子没有可定位的东西。"
                    "要清空或移动，请用 clouddoc_write_region 一次写完整个区域，"
                    "例如 at='Sheet1!A7:B7'、values=[['大家好','']]。"
                )
            looks_addressed = next(
                (new for _old, new in pairs if _ADDRESS_LIKE.match(new.strip())), ""
            )
            if looks_addressed:
                return _fail(
                    f"{looks_addressed!r} 看起来是一个单元格地址，而这里写入的是格子的**内容**——"
                    "把地址写进格子只会让它显示成那串文字。"
                    "要移动或重排，请用 clouddoc_write_region 声明整个区域应当变成什么，"
                    "例如 at='Sheet1!A7:B7'、values=[['大家好','']]。"
                )
        if cfg is not None and len(pairs) > cfg.max_edits:
            return _fail(
                f"一次最多 {cfg.max_edits} 处改动（本次 {len(pairs)} 处，max_edits）。"
                "请分成几批，或先和用户确认范围。"
            )
        grown = sum(max(0, len(new) - len(old)) for old, new in pairs)
        if cfg is not None and grown > cfg.max_insert_chars:
            return _fail(
                f"一次新增正文最多 {cfg.max_insert_chars} 字符（本次净增 {grown}，"
                "max_insert_chars）。请缩短，或分几次写入并逐次确认。"
            )
        return None

    async def _retry_with_repaired_anchors(
        self, canonical: str, pairs: list, snap: Any, result: Any, *, highlight: bool,
        cfg: Any,
    ) -> Any:
        """One repaired resend when the anchors could not be located, or a refusal.

        A missing anchor is almost always a double-escaped newline: the model sends the
        two characters backslash and n where the body holds a real newline, and left
        alone it resends the same payload, since "未应用" says nothing about why.

        Keyed on the anchor being absent from the body, not on the status word, which
        differs by provider. A conflict, or an outcome that is unknown, is never resent.
        The repair unescapes the new text too (a model that escaped one half escaped
        both), so the resend is new content and goes through every check again.

        Returns the ``EditResult`` to continue with, or a refusal dict.
        """
        if result.ok or result.status in ("conflict", "unknown"):
            return result
        repaired, changed = _repair_escapes(pairs, snap.text)
        if changed:
            refused = await self._content_refusal(canonical, snap, repaired, cfg)
            if refused:
                return refused
            meta = getattr(self._provider, "receipt_meta", None)
            if isinstance(meta, dict) and meta.get("for_comment_ids_by_old"):
                # The receipt attributes edits by their old text, which the repair
                # just changed.
                renamed = {old: new_old for (old, _), (new_old, _) in zip(pairs, repaired)}
                meta["for_comment_ids_by_old"] = {
                    renamed.get(k, k): v for k, v in meta["for_comment_ids_by_old"].items()
                }
            logger.info("[clouddoc] anchors carried a literal \\n; resending them repaired")
            try:
                result = await self._provider.edit_batch(
                    canonical, repaired, required_revision_id=snap.revision_id or "",
                    window=self._scoped_window,
                    highlight=highlight,
                )
            except ProviderError as exc:
                if exc.kind != "invalid":
                    return _write_refusal(exc)
                result = EditResult("invalid", detail=str(exc))
        if not result.ok:
            missing = _first_missing_anchor(repaired if changed else pairs, snap.text)
            if missing is not None:
                return _fail(
                    f"第 {missing[0] + 1} 处的 old_string 在正文里找不到，未做任何修改。"
                    f"给的是 {missing[1][:60]!r}。"
                    "**原样重发不会成功**：请先 clouddoc_read 取回当前正文，"
                    "把 old_string 逐字复制过去——换行要用真正的换行符，不要写成 \\n。",
                    status=result.status,
                )
        return result

    async def batch_edit(
        self,
        doc_id: str | None = None,
        edits: list[dict] | None = None,
        highlight: bool | None = None,
    ) -> dict:
        """Write the body directly: several edits, one atomic submission.

        This is the chat path's only write primitive. Edits come as one batch because
        one call per edit is neither atomic nor cheap to confirm: ten changes would mean
        ten confirmations and, on the fifth failure, four changes already in the document.

        Besides what ``_content_refusal`` checks, it refuses:

        * **while the document agent has assigned work**, because two writers on one
          document produce work that is thrown away. (Anchors would not break: an edit
          invalidating a proposal is defined behaviour, re-checked before applying.) The
          check is racy: an assignment changes no revision, so the revision pin does not
          cover one that appears right after it passes.
        * **an empty old_string in a document that is not empty.** That is how a first
          draft is written; allowed anywhere, it would turn a replace-what-you-can-locate
          tool into write-anywhere.
        """
        # The approved window and the fetch memo belong to this call alone.
        self._scoped_window, self._memo = None, {}
        try:
            return await self._batch_edit(doc_id, edits, highlight)
        finally:
            self._scoped_window, self._memo = None, None

    async def _batch_edit(self, doc_id: str | None, edits: list[dict] | None,
                          highlight: bool | None) -> dict:
        if self._turn_doc_id() is not None:
            # Defence in depth: the tool is on UNATTENDED_DENYLIST, and refuses here
            # too, so a host that forgets to filter the tool list still cannot reach it.
            return _fail("无人值守回合不提供本工具：批注只授权它圈中的那段内容。")
        canonical, err = await self._resolve(doc_id)
        if err:
            return err
        # Demotion: "revertible" is a mechanical fact, and it just stopped being
        # one -- with no receipt sink this write cannot be undone by receipt, which
        # makes it an irreversible write, and irreversible writes sit under the floor:
        # they need a confirmation, and Full Access has no channel to ask through.
        if self._mandate and getattr(self._provider, "receipt_sink", None) is None and not self._ask_channel():
            return _fail(
                "回执通道不可用，这次写入将没有回执记录（降为不可逆写），而当前会话是 "
                "Full Access——没有确认通道，按底线拒绝。请修复工作区 config 目录的"
                "回执存储，或把会话权限切回逐项确认（default）。"
            )
        pairs, perr = _normalize_edits(edits, allow_empty_old=True)
        if perr:
            return _fail(perr)

        # A platform that cannot commit several edits as one write says so, and the
        # batch is refused rather than half-applied. Editing and undoing is not an
        # option here -- the document is shared, so a partial write is visible to
        # everyone reading it, and the undo would race whoever else is typing.
        if len(pairs) > 1:
            deny = await self._refuse_non_atomic_batch(canonical, len(pairs))
            if deny:
                return deny

        try:
            snap = await self._provider.read(canonical)
        except ProviderError as exc:
            return _fail(f"读取失败（{exc.kind}）：{exc}")
        try:
            cfg = await self._rail_cfg(canonical)
        except ImportError:
            # No rail package on this deployment: the caps are the rail's, and the
            # chat write still stands behind a person's approval. Nothing to compare
            # against, so nothing is refused for size.
            cfg = None
        refused = await self._content_refusal(canonical, snap, pairs, cfg)
        if refused:
            return refused

        # Read-before-write (mandate): a write into a document this surface has
        # never read is a write from memory, and shared documents change under
        # other hands. The unattended apply path is exempt -- its anchor window
        # re-reads by construction.
        if self._mandate and canonical not in self._read_docs:
            return _fail(
                "本会话尚未读过这篇文档。共享文档随时可能被他人修改，"
                "请先 clouddoc_read 拿到当前内容再写入。"
            )
        refused = await self._pending_summons_refusal(canonical)
        if refused:
            return refused

        creating = not snap.text.strip()
        # Edits that declare which comment they serve are validated against that
        # comment's anchor window -- the same rule, the same code, as the unattended
        # path. Without this the scoping instruction is a prompt-level hope, and a model
        # answering several comments rewrites a whole paragraph for each. Edits without
        # the field are not range-checked.
        # The declared structural scope applies here too, as on the unattended tool.
        # With only the bare selection, a person who selects a sentence short of its
        # full stop and writes 「这句要解释清楚」 gets every rewrite refused by one
        # character, because ``exact`` cannot reach the stop.
        scoped = []
        for i, item in enumerate(edits):
            cids = _declared_comment_ids(item)
            if cids is None:
                return _fail(
                    f"edits[{i}] 的 for_comment_id / for_comment_ids 格式不对："
                    "应为一个 comment_id 字符串，或字符串数组。"
                )
            if cids:
                scoped.append((i, cids, _declared_scope(item)))
        if scoped:
            if creating:
                return _fail("空文档没有评论可作为修改范围，for_comment_id 无效。")
            if len(scoped) != len(pairs):
                # The approved window is one per call, and the provider locates every
                # pair inside it; an unscoped edit elsewhere would be refused as not
                # found. Saying so up front is clearer than that.
                return _fail(
                    "同一批里有的改动声明了 for_comment_id、有的没有。"
                    "请把为批注做的改动和其他改动分成两次提交。"
                )
            err = await self._check_comment_scopes(canonical, snap, pairs, scoped)
            if err:
                return err
        anchorless = [i for i, (old, _) in enumerate(pairs) if not old]
        if anchorless and not creating:
            return _fail("只有空文档才能不给 old_string 直接写入；请给出要替换的原文。")
        if creating and len(anchorless) != len(pairs):
            # Silently dropping the anchors and writing the new strings anyway would be
            # the worst of both: the caller asked to replace something that is not there.
            return _fail("文档是空的，没有可替换的原文；请把内容放进一条 new_string。")

        # Which comments each edit answered, so a revert can notify every thread the
        # batch served -- including the several a merged edit answered at once.
        by_old: dict[str, list[str]] = {}
        tiers: list[str] = []
        for i, cids, tier in scoped:
            if cids:
                by_old.setdefault(pairs[i][0], []).extend(
                    c for c in cids if c not in by_old.get(pairs[i][0], [])
                )
                if tier != "exact" and tier not in tiers:
                    tiers.append(tier)
        self._provider.receipt_meta = {
            # A widened window is a thing the owner audits, so the tier rides in the
            # source the same way it does on the unattended path: "batch_edit" alone
            # would hide that this edit reached past the selection someone marked.
            "source": f"batch_edit({'+'.join(tiers)})" if tiers else "batch_edit",
            # A chat write is commissioned by the principal in person; naming the turn
            # that way separates it from a comment-triggered one when the history is
            # read back.
            "executor": self._executor_label,
            "for_comment_ids_by_old": by_old,
        }
        # The receipt metadata stays set across the repaired retry below: that retry
        # is the same commissioned write, and a receipt written without its source
        # and executor is a receipt the history view cannot attribute.
        try:
            try:
                if creating:
                    body = "\n".join(new for _, new in pairs)
                    result = await self._provider.edit_batch(
                        canonical, [("", body)], required_revision_id=snap.revision_id or "",
                        highlight=bool(highlight),
                    )
                else:
                    result = await self._provider.edit_batch(
                        canonical, pairs, required_revision_id=snap.revision_id or "",
                        # The window the rail approved for a single scope group (None
                        # otherwise): both layers must judge uniqueness by one rule.
                        window=self._scoped_window,
                        highlight=bool(highlight),
                    )
            except ProviderError as exc:
                # A grid writer raises on an anchor it cannot place, before sending.
                if exc.kind != "invalid" or _first_missing_anchor(pairs, snap.text) is None:
                    return _write_refusal(exc)
                result = EditResult("invalid", detail=str(exc))
            repaired_result = await self._retry_with_repaired_anchors(
                canonical, pairs, snap, result, highlight=bool(highlight), cfg=cfg,
            )
        finally:
            self._provider.receipt_meta = None
        if isinstance(repaired_result, dict):
            return repaired_result
        result = repaired_result

        if result.status == "conflict":
            return _fail(
                "文档在这次改动准备期间被人编辑过，**本批未做任何修改**。"
                "请重新读取当前正文后再试。",
                status=result.status,
            )
        if result.status == "unknown":
            return _write_refusal(ProviderError("unknown", result.detail or "no confirmation"))
        if not result.ok:
            return _fail(f"未应用（{result.status}）：{result.detail}", status=result.status)
        # Whether the platform pinned the write to the revision that was read. A model
        # left to guess claims it for a spreadsheet, whose format has no lock; the
        # fact comes from the capability declaration, and where
        # it is false the result says what protected the write instead.
        try:
            locked = bool((await self._once("caps", canonical)).has_revision_control)
        except Exception:  # noqa: BLE001 - unknown is reported as no lock, never as one
            locked = False
        out = _ok(status=result.status, revision_id=result.new_revision_id,
                  edit_count=len(pairs), receipt_id=result.receipt_id,
                  optimistic_lock=locked)
        if not locked:
            out["detail"] = (
                "该格式没有乐观锁：写入前重取比对，但不能保证不覆盖并发编辑。"
                "用户问起时照实说。"
            )
        return out

    def _editing_tools(self) -> list[Tool]:
        return [
            make_tool(
                "clouddoc_batch_edit",
                "直接修改正文：多处改动一次原子提交，全成或全不成。"
                "空文档可用它写入首版内容（old_string 留空）。"
                "**要在某处后面追加内容**，就把该处原文作为 old_string、"
                "new_string 写成「原文 + 新内容」——本工具只有替换，没有插入原语。"
                "**纯文本正文**里不要写 markdown 标题、列表记号或 **加粗**，"
                "那些符号会原样出现在文档里；章节标题写成单独一行普通文字即可。",
                {
                    "type": "object",
                    "properties": {
                        "doc_id": DOC_ID_PARAM,
                        "edits": {
                            "type": "array",
                            "description": "多处改动，一次提交。写入空文档时给一条、"
                            "old_string 留空、new_string 为全文。",
                            "items": {
                                "type": "object",
                                "properties": {
                                    "old_string": {"type": "string"},
                                    "new_string": {"type": "string"},
                                    "for_comment_id": {
                                        "type": "string",
                                        "description": "这处修改所服务的评论 id。"
                                        "**应用批注时必须填**：修改会被限制在该评论"
                                        "引用的句子附近，超出即整批拒绝。",
                                    },
                                    "for_comment_ids": {
                                        "type": "array",
                                        "items": {"type": "string"},
                                        "description": "同一处正文上有多条批注时，"
                                        "用这个字段一次列出它们，一处修改同时回应各条。"
                                        "**这些批注必须引用彼此重叠的正文**：不重叠时"
                                        "整批拒绝，请拆成各自独立的修改。"
                                        "只服务一条批注时用 for_comment_id 即可。",
                                    },
                                    "scope": {
                                        "type": "string",
                                        "enum": ["exact", "sentence", "line", "paragraph"],
                                        "description": "这处修改的授权档位，只在填了 "
                                        "for_comment_id 时有意义，默认 exact。"
                                        "**你不画区间，只从这个菜单里选一档**，"
                                        "范围由代码从批注选区算出。"
                                        "选哪一档看批注者自己的话："
                                        "说「这句」选 sentence，说「这行」选 line，"
                                        "说「这段」「这条」选 paragraph，没这么说就用 exact。"
                                        "**正文自己写了什么不作数**——只看批注者的话。"
                                        "exact 是选区本身，常常不含句末的句号；"
                                        "改写整句时用 sentence，否则会差那一个字符。"
                                        "档位会写进回执，主人事后看得见。"
                                        "多条批注合并的修改只支持 exact。",
                                    },
                                },
                                "required": ["new_string"],
                            },
                        },
                        "highlight": {
                            "type": "boolean",
                            "description": "为 true 时给本次写入的文字加黄色背景，"
                            "让读者一眼看出改了哪里。仅当用户要求标出改动时使用。",
                            "default": False,
                        },
                    },
                    "required": ["doc_id", "edits"],
                },
                self.batch_edit,
                parallel_safe=False,
            ),
        ]
