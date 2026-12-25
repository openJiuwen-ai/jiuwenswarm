"""The unattended direct apply: ``clouddoc_apply_for_comment``."""

from __future__ import annotations

import logging
from typing import Any

from jiuwenswarm.clouddoc.providers.base import (
    ProviderError,
)
from jiuwenswarm.clouddoc.tools.base import ToolkitBase
from jiuwenswarm.clouddoc.tools.cards import (
    Tool,
)
from jiuwenswarm.clouddoc.tools.common import (
    _ellipsize,
    _fail,
    _no_quote_detail,
    _outcome_unknown,
    _write_refusal,
    make_tool,
)
from jiuwenswarm.clouddoc.tools.editing import _introduces_structural_markup

logger = logging.getLogger(__name__)


def _region_preview(content: list[list[str]]) -> str:
    """One line of a region's content, for a reply a person reads in a thread."""
    return " / ".join(" ".join(cell for cell in row if cell) for row in content).strip()


def _edit_line(lang: str, old_s: str, new_s: str) -> str:
    """One line of the "what changed" list, showing the change rather than the pair.

    Printed whole, an edit that only **adds** text renders as ``X → X…`` and reads as
    "nothing happened" -- on a platform without highlight, where this list is the only
    place the reader learns what changed. So the common prefix and suffix come off
    first, the same trimming the Google write path does to decide what to paint.
    """
    from jiuwenswarm.clouddoc.providers.formats import _trim_common_affixes
    from jiuwenswarm.clouddoc.wording import tool_msg as msg

    if not new_s:
        return msg("edit_line_deleted", lang, old=old_s)
    pre, old_mid, new_mid = _trim_common_affixes(old_s, new_s)
    if not old_mid and new_mid:
        # A pure addition. Name where it landed, using the tail of what it followed,
        # so the reader can find the place without re-reading the whole passage.
        where = _ellipsize(old_s[max(0, pre - 24):pre].strip() or old_s.strip(), 24)
        return msg("edit_line_added", lang,
                   where=where, n=len(new_mid), added=_ellipsize(new_mid.strip(), 80))
    # A replacement prints the pair whole: the reader's next move is to search for the
    # old text, and a quote shortened at either end is no longer that string.
    return msg("edit_line", lang, old=old_s, new=new_s)


def _turn_instruction(bound: Any, me: str) -> str:
    """The text this turn is answering: the newest person-authored reply that
    mentions this agent and is newer than the agent's first post in the thread,
    or the comment itself when there is none.

    Mirrors the watcher's own anchor (the agent's first post, else the comment's
    time) so the rail judges the same request the trigger fired on. Only a person's
    reply counts, and only one that names this agent: the same two conditions that
    make a reply a follow-up summons.
    """
    from jiuwenswarm.clouddoc.wording import normalize

    content = str(getattr(bound, "content", "") or "")
    me_n = normalize(me or "")
    if not me_n:
        return content
    replies = list(getattr(bound, "replies", ()) or ())
    spoke = [r.created_time for r in replies if r.author_is_self and r.created_time]
    anchor = min(spoke) if spoke else (getattr(bound, "created_time", "") or "")
    newest: Any = None
    for r in replies:
        if not r.created_time or r.created_time <= anchor:
            continue
        if r.author_is_self or r.author_is_service_account:
            continue
        if not any(normalize(a) == me_n for a in (r.mentioned_addresses or ())):
            continue
        if newest is None or r.created_time > newest.created_time:
            newest = r
    return str(newest.content or "") if newest is not None else content


class ApplyingTools(ToolkitBase):

    def _unknown_outcome_refusal(
        self, doc_id: str, comment_id: str, revision_id: str | None
    ) -> dict | None:
        """Refuse a resend after a write whose outcome the platform did not report.

        The refusal for an unknown outcome tells the model not to resend, and a model
        can still resend. This is the rule as code: the revision the earlier write was
        checked against is remembered, and a later write for the same comment goes
        ahead only if the body is still at that revision -- proof the earlier one did
        not land. A changed or unknown revision means it may have, and a second copy
        of the edit is worse than none.
        """
        key = (doc_id, comment_id)
        if key not in self._unknown_writes:
            return None
        before = self._unknown_writes[key]
        if before and revision_id == before:
            # Kept until a write is applied: a check below may still stop this call.
            return None
        return _fail(
            "上一笔写入结果未知，而正文已经变化（或无法确认版本）：那笔改动可能已经落地。"
            "为避免同一处改两遍，本条评论不再自动重写；请人工核对后处理。",
            status="unknown",
        )

    def _grant_refusal(self, doc_id: str) -> dict | None:
        """The live grant state, or the refusal that replaces the write.

        Revocation, expiry and a tier change intercept an in-flight write.
        The check goes through the injected protocol when one was supplied; the default
        reaches the gateway's cross-process registry with the mode this turn was
        dispatched under, and either way an unverifiable state refuses.
        ``apply_for_comment`` calls it on entry and once more immediately before the
        platform call, so a revocation that lands while the document is being read
        and checked still stops the write.
        """
        try:
            checker = self._grant_checker
            if checker is None:
                try:
                    from functools import partial

                    from jiuwenswarm.clouddoc.authority.watch_registry import (
                        WatchRegistry,
                    )

                    checker = partial(WatchRegistry().is_write_live, mode=self._turn_mode())
                except ImportError:
                    return _fail("授权登记不可用，无法核验授权状态，写入被拒绝。")
            if not checker(doc_id):
                return _fail("授权已撤销、已到期或档位不符，本轮写入被拦截。")
        except Exception as exc:  # noqa: BLE001 - fail-closed: unverifiable = refused
            return _fail(f"无法核验授权状态（{exc}），写入被拒绝。")
        return None

    async def apply_for_comment(self, edits: list[dict] | None = None,
                                doc_id: str | None = None,
                                comment_id: str | None = None,
                                regions: list[dict] | None = None,
                                scope: str = "exact") -> dict:
        """The apply_scoped watch's direct-apply primitive.

        Unattended-only: on the chat path batch_edit already covers bounded writes
        behind an ask, so this tool refuses there -- one write path per surface.
        Both ids are **overridden** by the turn's bindings; the model's values
        never matter. Every rail here is **fail-closed**: a rail that cannot
        run is an authorization that cannot be verified, and the write is refused --
        this is the opposite of the chat path's usability prechecks.

        Two forms, one authorization principle -- the person's selection is the bound:

        * ``edits`` -- text replacements, bounded by the comment's quoted text through
          the range rail. The form for a comment left on selected text.
        * ``regions`` -- ``[{"at": ..., "values": [[...]]}]``, bounded by the shapes
          the comment is anchored to. The form for a comment left on a shape as a
          whole: the platform records which box was clicked, no quote exists, and the
          clicked shape **is** the selection. Every ``at`` must be one of the bound
          comment's anchored regions; anything else refuses the whole batch.
        """
        bound_doc = self._turn_doc_id()
        bound_cid = self._turn_comment_id()
        if bound_doc is None:
            return _fail("本工具是无人值守直改原语；聊天路径请用 clouddoc_batch_edit。")
        if not bound_doc or not bound_cid:
            return _fail("授权缺失：本回合没有绑定的文档或评论。")
        doc_id, comment_id = bound_doc, bound_cid
        await self._progress("progress_applying")

        if regions is not None and not isinstance(regions, list):
            return _fail("regions 必须是数组。")
        if regions and edits:
            return _fail("edits 与 regions 只能用其一：一条批注授权一种边界。")

        region_pairs: list[tuple[str, list[list[str]]]] = []
        for i, item in enumerate(regions or []):
            if not isinstance(item, dict):
                return _fail(f"regions[{i}] 必须是对象。")
            a, v = item.get("at"), item.get("values")
            if not a or not str(a).strip():
                return _fail(f"regions[{i}].at 不能为空。")
            if not isinstance(v, list) or not all(isinstance(r, list) for r in v):
                return _fail(f"regions[{i}].values 必须是二维数组。")
            region_pairs.append(
                (str(a).strip(), [[("" if x is None else str(x)) for x in r] for r in v])
            )

        pairs: list[tuple[str, str]] = []
        if edits is not None and not isinstance(edits, list):
            return _fail("edits 必须是数组：[{\"old_string\": ..., \"new_string\": ...}]。")
        for i, e in enumerate(edits or []):
            if e is not None and not isinstance(e, dict):
                return _fail(f"edits[{i}] 必须是对象。")
            old_s = str((e or {}).get("old_string") or "")
            new_s = str((e or {}).get("new_string") or "")
            if not old_s:
                return _fail(f"edits[{i}].old_string 不能为空。")
            pairs.append((old_s, new_s))
        if not pairs and not region_pairs:
            return _fail("edits 不能为空。")

        # No receipt sink, no write: an untracked write on the path nobody watches.
        if getattr(self._provider, "receipt_sink", None) is None:
            return _fail(
                "回执记录不可用，无人值守直改被拒绝：无法留下这次修改的凭据。"
                "请检查工作区 config 目录是否可写。"
            )

        # The live grant state is checked on entry and again immediately before
        # the platform call (below); see ``_grant_refusal``.
        refused = self._grant_refusal(doc_id)
        if refused:
            return refused

        # The range rail, fail-closed.
        try:
            from jiuwenswarm.clouddoc.edits.range_rail import check_range
        except Exception as exc:  # noqa: BLE001
            return _fail(f"范围轨不可用（{exc}），写入被拒绝。")
        try:
            snap = await self._provider.read(doc_id)
            comments = await self._provider.list_comments(doc_id, include_resolved=True)
        except ProviderError as exc:
            return _fail(f"无法读取文档以校验范围（{exc.kind}）：{exc}")
        bound = next((c for c in comments if c.comment_id == comment_id), None)
        refused = self._unknown_outcome_refusal(doc_id, comment_id, snap.revision_id)
        if refused:
            return refused
        if bound is None:
            return _fail("绑定的评论已不存在（可能已被删除），本轮不再修改。")
        if bound.resolved:
            # Same rule as reply_comment: a resolved thread is closed, and the receipt
            # reply this write ends with would reopen it.
            return _fail("绑定的评论已解决，本轮不再修改；如需继续，请在文档里重新打开或新建评论。")
        quoted = bound.quoted_text or ""
        anchored = tuple(getattr(bound, "anchor_regions", ()) or ())
        if not anchored and quoted and snap.kind == "presentation":
            # Feishu's comment payload carries the quoted text but no anchor field. The
            # quote anchors uniquely in the flattened deck, and the segment containing it
            # is the shape the person pointed at; zero or many matches fail closed.
            from jiuwenswarm.clouddoc.edits.range_rail import (
                anchor_quote,
            )

            hit = anchor_quote(snap, quoted)
            if hit is not None:
                seg = next(
                    (g for g in snap.segments
                     if g.char_start <= hit[0] < g.char_end),
                    None,
                )
                if seg is not None and seg.address:
                    anchored = (seg.address,)

        box_pairs: list[tuple[str, str]] = []
        if region_pairs:
            # The region form's bound is the shapes the comment anchors: no anchor,
            # no region write.
            if not anchored:
                return _fail(
                    "绑定评论没有锚定任何形状，区域形式不可用。"
                    "请用 edits（old_string/new_string），或请协作者点中目标文本框重新评论。"
                )
            outside = [a for a, _ in region_pairs if a not in anchored]
            if outside:
                return _fail(
                    f"这些区域不在批注锚定的形状内：{', '.join(outside[:5])}；"
                    f"本条批注授权的区域是 {', '.join(anchored)}。**整批未做任何修改。**"
                )
            by_address = {g.address: g for g in snap.segments if g.address}
            boxes = []
            for at, content in region_pairs:
                seg = by_address.get(at)
                # A shape's text can end in the paragraph mark its platform keeps
                # (Google does); the write is the text without it, as read shows.
                old_box = (snap.text[seg.char_start:seg.char_end] if seg else "").removesuffix("\n")
                boxes.append((at, old_box, "\n".join("\t".join(row) for row in content)))
            cfg = await self._rail_cfg(doc_id)
            if quoted:
                # The comment selected text inside the shape, so the selection -- not
                # the whole shape -- is the bound. Each region write must leave the
                # shape's text outside the quote as it is; what it puts in the quote's
                # place is then judged as the text edit it amounts to, by the same
                # range rail (and insert cap) the edits form goes through.
                for at, old_box, new_box in boxes:
                    if old_box.count(quoted) != 1:
                        return _fail(
                            f"区域 {at} 里找不到唯一的批注引用文字，无法核对范围。**整批未做任何修改。**"
                        )
                    head, tail = old_box.split(quoted)
                    if (len(new_box) < len(head) + len(tail)
                            or not new_box.startswith(head) or not new_box.endswith(tail)):
                        return _fail(
                            f"区域 {at} 的写入改到了批注圈中文字以外的内容；"
                            f"本条批注只授权改「{_ellipsize(quoted, 40)}」。**整批未做任何修改。**"
                        )
                    box_pairs.append((quoted, new_box[len(head):len(new_box) - len(tail)]))
                check = check_range(snap, quoted, box_pairs, cfg, scope=str(scope or "exact"))
                if not check.ok:
                    return _fail(f"修改超出评论引用范围：{check.detail}。**整批未做任何修改。**")
            else:
                # A comment on the whole shape bounds where, not how much: the per-write
                # caps and the markup check hold here as on every other write.
                grown = sum(max(0, len(new) - len(old)) for _, old, new in boxes)
                marked = await self._text_domain(doc_id) == "plain" and \
                    _introduces_structural_markup([(old, new) for _, old, new in boxes])
                if len(boxes) > cfg.max_edits or grown > cfg.max_insert_chars or marked:
                    return _fail(
                        f"整框改写同样受单次写入上限约束：最多 {cfg.max_edits} 处、净增 "
                        f"{cfg.max_insert_chars} 字符，纯文本里不写 markdown 记号。**整批未做任何修改。**"
                    )
        else:
            if not quoted:
                if anchored:
                    return _fail(
                        "绑定评论没有引用正文，但锚定了形状区域："
                        f"{', '.join(anchored)}。请改用 regions 形式"
                        "（[{\"at\": 区域地址, \"values\": [[\"内容\"]]}]）在锚定形状内直改。"
                    )
                if snap.kind == "spreadsheet":
                    return _fail(_no_quote_detail(snap.kind))
                return _fail("绑定评论没有引用任何正文（锚点已失效），无法有界直改。")
            cfg = await self._rail_cfg(doc_id)
            # The model declares a structural scope from the closed menu; the
            # rail computes the geometry. An unknown value resolves to exact there.
            check = check_range(snap, quoted, pairs, cfg, scope=str(scope or "exact"))
            if not check.ok:
                return _fail(f"修改超出评论引用范围：{check.detail}。**整批未做任何修改。**")
            approved_window = (check.window_lo, check.window_hi)

        # The predicate rail: the range rail bounds where, this bounds which
        # direction; a definite violation refuses the whole batch.
        from jiuwenswarm.clouddoc.edits.result_predicates import (
            check_result_predicates,
        )

        # On a follow-up turn the request is the mentioning reply, not the comment
        # the thread began with: "delete this" answered, then "actually make it
        # twice as long" -- checking the second against the first refuses the very
        # edit that was asked for.
        instruction = _turn_instruction(bound, self._turn_address())
        # For a quoted region write the edit that was checked is the quote and what
        # replaces it, so that is what the predicates judge.
        if pairs:
            rp_pairs = [(old, new) for old, new in pairs]
        elif box_pairs:
            rp_pairs = list(box_pairs)
        else:
            rp_pairs = [(None, "\n".join("\t".join(row) for row in content))
                        for _, content in region_pairs]
        violated = check_result_predicates(instruction, rp_pairs)
        if violated:
            return _fail(f"{violated}。**整批未做任何修改。**")

        declared_scope = str(scope or "exact")
        if declared_scope not in ("exact", "sentence", "line", "paragraph"):
            declared_scope = "exact"
        # The grant again, at the last point before the platform call: the reads and rails above
        # take time, and a revocation in that window must still stop the write.
        refused = self._grant_refusal(doc_id)
        if refused:
            return refused
        # Receipt metadata. Every edit here serves the one bound comment; the map is
        # many-to-many because the chat path can merge several comments on one passage
        # into a single edit, and a revert has to reach every thread it answered.
        self._provider.receipt_meta = {
            # The declared scope rides in the source so the audit view can see a
            # structurally widened grant, not only the thread reader.
            "source": (
                "apply_for_comment" if declared_scope == "exact"
                else f"apply_for_comment:scope={declared_scope}"
            ),
            # `source` names the write path; this names the turn, so a receipt points
            # back at the comment that triggered it.
            "executor": f"comment:{comment_id}",
            "for_comment_ids_by_old": {old_s: [comment_id] for old_s, _ in pairs},
            # The region form's old is computed by the provider, so keying by it is
            # impossible here; the blanket attributes every edit to this comment.
            "for_comment_ids": [comment_id] if region_pairs else [],
        }
        try:
            if region_pairs:
                result = await self._provider.write_regions(
                    doc_id, region_pairs,
                    required_revision_id=snap.revision_id or "",
                )
            else:
                result = await self._provider.edit_batch(
                    doc_id, pairs,
                    required_revision_id=snap.revision_id,
                    # The window the rail approved: the applying layer must judge
                    # uniqueness by the same rule, or a rail-passed edit is refused
                    # at apply time as "not unique in the body".
                    window=approved_window,
                    highlight=True,  # mandatory: visibility is what acceptance reads
                )
        except ProviderError as exc:
            if _outcome_unknown(exc):
                self._unknown_writes[(doc_id, comment_id)] = snap.revision_id or ""
            return _write_refusal(exc)
        finally:
            self._provider.receipt_meta = None
        if result.status == "unknown":
            self._unknown_writes[(doc_id, comment_id)] = snap.revision_id or ""
            return _write_refusal(ProviderError("unknown", result.detail or "no confirmation"))
        if result.status == "conflict":
            return _fail("正文在校验后被他人修改（revision 冲突），本轮未写入；重新触发即可。")
        if result.status != "applied":
            return _fail(f"未能应用：{result.detail}")

        self._unknown_writes.pop((doc_id, comment_id), None)
        # The receipt reply says "highlighted" only where the platform painted, lists
        # the changes elsewhere, and follows the commenter's language.
        from jiuwenswarm.clouddoc.wording import (
            looks_chinese,
        )
        from jiuwenswarm.clouddoc.wording import (
            tool_msg as msg,
        )

        lang = bound.content or ""
        if result.highlighted:
            body = msg("applied_highlighted", lang)
        elif region_pairs:
            listed = "\n".join(
                msg("region_line", lang, text=_ellipsize(_region_preview(content), 80))
                for _, content in region_pairs
            )
            body = msg("applied_regions", lang, listed=listed)
            owner = getattr(self._provider, "owner", None)  # a router answers per document
            platform = getattr(owner(doc_id) if callable(owner) else self._provider, "kind", "")
            if snap.kind == "presentation" and platform == "feishu":
                # Feishu's slide write keeps the shape's styling and drops run-level
                # styling inside it; the reader learns that where the change is seen.
                body = f"{body}\n{msg('region_style_note', lang)}"
        else:
            listed = "\n".join(_edit_line(lang, old_s, new_s) for old_s, new_s in pairs)
            body = msg("applied_listed", lang, listed=listed)
        # Disclosure: a widened window is stated where the change is seen, so the
        # scope the model declared is never a silent fact.
        declared = declared_scope
        if declared in ("sentence", "line", "paragraph") and not region_pairs:
            zh = {"sentence": "整句", "line": "整行", "paragraph": "整段"}[declared]
            body += (
                f"\n授权窗：选区所在{zh}（scope={declared}）。"
                if looks_chinese(lang) else
                f"\nAuthorized window: the enclosing {declared} of the selection (scope={declared})."
            )
        # The write has landed; nothing after this point may turn it into a failure or
        # an exception, or the model would be invited to apply it a second time.
        posted = True
        try:
            await self._provider.reply_comment(
                doc_id,
                comment_id,
                f"{body}\n{msg('revert_hint', lang)}",
            )
        except Exception:
            posted = False
            logger.warning("[clouddoc] receipt reply not posted doc=%s", doc_id, exc_info=True)
        if not posted:
            detail = ("已应用，但回执回帖没有发出去：不要重新应用，"
                      "用 clouddoc_reply_comment 把改了什么告诉评论者。")
        elif result.highlighted:
            detail = "已应用并高亮。"
        else:
            detail = "已应用；本平台不支持高亮，改动已在回帖中逐条列出。"
        return {
            "ok": True,
            "detail": detail,
            "edits": len(pairs) + len(region_pairs),
            "highlighted": bool(result.highlighted),
            "reply_posted": posted,
            "receipt_id": result.receipt_id,
        }

    def _applying_tools(self) -> list[Tool]:
        return [
            make_tool(
                "clouddoc_apply_for_comment",
                "按绑定评论的授权范围**有界直改**正文：多处修改一次原子提交、"
                "自动留回执。仅无人值守回合可用；doc_id/comment_id 由系统绑定，"
                "留空即可。两种形式二选一：评论引用了文字时用 edits——授权窗＝评论选区"
                "按 scope 档位扩到的结构边界，越界整批拒绝；评论**锚定了形状**"
                "（clouddoc_list_comments 的 anchor_regions 非空、quoted_text 为空）时用 "
                "regions——把锚定形状写成指定内容，地址必须取自 anchor_regions，越界整批拒绝。",
                {
                    "type": "object",
                    "properties": {
                        "doc_id": {"type": "string", "description": "系统绑定，留空。"},
                        "comment_id": {"type": "string", "description": "系统绑定，留空。"},
                        "edits": {
                            "type": "array",
                            "description": "文本形式：一到多处替换，构成一个原子单元。",
                            "items": {
                                "type": "object",
                                "properties": {
                                    "old_string": {"type": "string"},
                                    "new_string": {"type": "string"},
                                },
                                "required": ["old_string", "new_string"],
                            },
                        },
                        "scope": {
                            "type": "string",
                            "enum": ["exact", "sentence", "line", "paragraph"],
                            "default": "exact",
                            "description": "授权窗档位。exact＝仅评论选区本身（默认）；"
                            "sentence/line/paragraph＝从选区扩到所在句/行/段的结构边界。"
                            "按**批注者的要求**选择——批注要求改整段就声明 paragraph；"
                            "边界由系统按几何计算，越界整批拒绝，所选档位会在回帖中披露。",
                        },
                        "regions": {
                            "type": "array",
                            "description": "区域形式：每项 {at, values}，at 取自该评论的 "
                            "anchor_regions，values 为二维数组（形状区域即 [[\"整框新内容\"]]）。"
                            "与 edits 互斥。",
                            "items": {
                                "type": "object",
                                "properties": {
                                    "at": {"type": "string"},
                                    "values": {
                                        "type": "array",
                                        "items": {"type": "array", "items": {"type": "string"}},
                                    },
                                },
                                "required": ["at", "values"],
                            },
                        },
                    },
                },
                self.apply_for_comment,
                parallel_safe=False,
            ),
        ]
