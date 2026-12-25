"""The reading tools: list, read, comments and replies."""

from __future__ import annotations

import json
import logging

from jiuwenswarm.clouddoc.providers.base import (
    ProviderError,
    summons,
)
from jiuwenswarm.clouddoc.tools.base import ToolkitBase
from jiuwenswarm.clouddoc.tools.cards import (
    Tool,
)
from jiuwenswarm.clouddoc.tools.common import (
    DOC_ID_PARAM,
    _ellipsize,
    _fail,
    _ok,
    make_tool,
)

logger = logging.getLogger(__name__)


# How many addressed runs a read reports. A grid can be thousands of cells, and a
# whole sheet in one tool result crowds out the document itself; the count of what was
# dropped is reported, because a silently shortened list reads as the whole sheet.
_MAX_CELLS_REPORTED = 200

# The most body one read returns. The host cuts a single tool result to its first and
# last 2,000 characters once it passes about a tenth of the context window (roughly
# 78,000 characters), which leaves the middle of a long document out of
# reach and makes "unchanged" refer to text the model no longer holds. A document
# longer than this is returned a page at a time instead, each page whole.
_READ_PAGE_CHARS = 50_000
# A delta is worth sending only while it is much smaller than the body it replaces.
_DELTA_MAX_HUNKS = 20
_DELTA_MAX_RATIO = 0.5
# The same ceiling for one page of comments, and the longest text any one comment or
# reply contributes to it.
_COMMENTS_PAGE_CHARS = _READ_PAGE_CHARS
_COMMENT_TEXT_CHARS = 2_000
_COMMENT_REPLIES_SHOWN = 20


def _line_delta(before: str, after: str) -> list[dict] | None:
    """The lines that differ between two bodies, or None when a full read is better.

    Lines, because a document's paragraphs are its lines and the write tools quote
    text by line or less. ``line`` is the 1-based position in the new body, and
    ``after_line`` quotes the unchanged line just above, so an insertion can be placed
    without counting.
    """
    import difflib

    a, b = before.split("\n"), after.split("\n")
    hunks: list[dict] = []
    changed = 0
    matcher = difflib.SequenceMatcher(None, a, b, autojunk=False)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            continue
        old, new = "\n".join(a[i1:i2]), "\n".join(b[j1:j2])
        changed += len(old) + len(new)
        hunk: dict = {"line": j1 + 1, "before": old, "after": new}
        if j1 > 0:
            hunk["after_line"] = _ellipsize(b[j1 - 1], 80)
        hunks.append(hunk)
        if len(hunks) > _DELTA_MAX_HUNKS:
            return None
    if changed > _DELTA_MAX_RATIO * max(len(after), 1):
        return None
    return hunks


def _comments_page(entries: list[dict], order: list[str], start: int) -> dict:
    """One page of comments, continuing ``order`` from ``start``.

    A host cuts an oversized tool result in the middle without saying so, and a
    comment lost there is a task nobody knows exists; so the page stops at a size the
    host keeps whole and says how many are left and where to continue. ``order`` is
    the one the first page fixed: a comment resolved since then is skipped, and one
    added since then is reported rather than shifting every later page.
    """
    by_id = {e["comment_id"]: e for e in entries}
    pending = [cid for cid in order[start:] if cid in by_id]
    page: list[dict] = []
    size = 0
    for cid in pending:
        cost = len(json.dumps(by_id[cid], ensure_ascii=False))
        if page and size + cost > _COMMENTS_PAGE_CHARS:
            break
        page.append(by_id[cid])
        size += cost
    out: dict = {"comments": page}
    notes = []
    if start and start >= len(order):
        notes.append(f"offset {start} 已超出评论数（共 {len(order)} 条），不带 offset 从头列出。")
    shown = {e["comment_id"] for e in page}
    rest = [cid for cid in pending if cid not in shown]
    if rest:
        out["next_offset"] = order.index(rest[0])
        notes.append(f"这里列出 {len(page)} 条（@ 你的排在最前），还有 {len(rest)} 条；"
                     "把 next_offset 作为 offset 再调用一次继续列出。")
    added = [cid for cid in by_id if cid not in set(order)]
    if added:
        notes.append(f"列出期间新增了 {len(added)} 条评论，不带 offset 再调用一次才会列出。")
    if notes:
        out["detail"] = "".join(notes)
    return out


class ReadingTools(ToolkitBase):

    async def read(self, doc_id: str | None = None, full: bool | None = None,
                   offset: int | None = None) -> dict:
        canonical, err = await self._resolve(doc_id)
        if err:
            return err
        await self._progress("progress_reading")
        try:
            snap = await self._provider.read(canonical)
        except ProviderError as exc:
            return _fail(f"读取失败（{exc.kind}）：{exc}")

        self._read_docs.add(canonical)
        # **A body the model already holds is not sent twice.** Every read appends the
        # whole document to the conversation, and that text is new to the model's
        # cache each time, so every read costs prompt tokens and seconds, on a path
        # whose contract asks for a read every turn. The comparison is on the content itself rather than the
        # revision id: a revision moves for reasons the body does not show (a
        # highlight, a comment), and where it does not exist at all -- spreadsheets --
        # there would be nothing to compare.
        #
        # The platform is still asked every time; what is saved is the model's side.
        # ``full`` is the way back for a context that no longer holds the earlier
        # read (compressed, or cut by the host).
        #
        # **A long document comes a page at a time.** Each page is cut on a line
        # boundary and small enough for the host to carry whole; the answer says where
        # the next one starts. Only documents: a grid or a deck is addressed by cell
        # or shape, and a page cut through its flat text would separate the two.
        body, page = snap.text, None
        if snap.kind == "document" and len(snap.text) > _READ_PAGE_CHARS:
            try:
                lo = 0 if isinstance(offset, bool) else max(0, int(offset or 0))
            except (TypeError, ValueError, OverflowError):
                lo = 0
            if lo >= len(snap.text):
                return _fail(
                    f"offset {lo} 超出正文长度（共 {len(snap.text)} 字）。"
                    "从 0 开始读，或用上一次结果里的 next_offset。"
                )
            hi = min(len(snap.text), lo + _READ_PAGE_CHARS)
            if hi < len(snap.text):
                cut = snap.text.rfind("\n", lo + _READ_PAGE_CHARS * 4 // 5, hi)
                if cut > lo:
                    hi = cut + 1
            body = snap.text[lo:hi]
            page = {"offset": lo, "next_offset": hi if hi < len(snap.text) else None,
                    "total_chars": len(snap.text)}
        key = f"{canonical}@{page['offset']}" if page else canonical
        # A region's role and whether it is read-only belong to what was shown: a cell
        # that turns into a formula keeps its displayed value, and must still count
        # as a change.
        shown = (body, tuple(
            (seg.address, seg.char_start, seg.char_end, seg.role, seg.readonly_reason)
            for seg in snap.segments if seg.address
        ))
        earlier = self._shown.get(key)
        # A document that crosses the page size switches between the whole-body key
        # and the per-page keys. A view left under the other kind would be older than
        # what the model read last, and a delta against it would hide what changed in
        # between, so switching kinds forgets it.
        prefix = f"{canonical}@"
        stale = [k for k in self._shown if k.startswith(prefix)] if not page else (
            [canonical] if canonical in self._shown else [])
        for k in stale:
            del self._shown[k]
        self._shown[key] = shown
        if earlier is not None and not full and len(body) <= _READ_PAGE_CHARS:
            scope = "这一页" if page else "正文"
            if earlier == shown:
                return _ok(
                    doc_id=canonical, revision_id=snap.revision_id, unchanged=True,
                    detail=f"{scope}与你上次读到的完全相同，这里不再重复返回。"
                           "如果上次读到的内容已不在你的上下文里，传 full=true 重新取。",
                    **(page or {}),
                )
            # Addressed formats change by cell or text box, and their addresses are
            # half of what a read is for; a line delta would drop them.
            if snap.kind not in ("spreadsheet", "presentation"):
                changes = _line_delta(earlier[0], body)
                if changes:
                    return _ok(
                        doc_id=canonical, revision_id=snap.revision_id, unchanged=False,
                        changes=changes,
                        detail=f"{scope}自你上次读取后有 {len(changes)} 处变化，逐处列在 changes 里"
                               f"（line 是{'本页' if page else '新正文'}中的行号，before 为空表示新增，"
                               "after 为空表示删除）；其余部分与你上次读到的完全相同。"
                               "需要原文时传 full=true。",
                        **(page or {}),
                    )
        out = _ok(text=body, revision_id=snap.revision_id, doc_id=canonical)
        if page:
            out.update(page)
            end = page["offset"] + len(body)
            nxt = ("继续往后读：把 next_offset 作为 offset 再调用一次。" if page["next_offset"]
                   else "这是最后一页。")
            out["detail"] = (
                f"正文共 {page['total_chars']} 字，这里是第 {page['offset'] + 1}–{end} 字。{nxt}"
            )
        # **What the body is made of, said where it is about to matter.** The write tool's
        # description already warns that a plain-text body takes markdown markers
        # literally, but a description competes with the person's own phrasing: asked for
        # "four sections", a model reaches for ``##`` headings and the write is refused
        # after the whole document has been composed. Reading comes
        # first by rule, so the constraint is attached to what was read -- it arrives with
        # the evidence rather than as advice given earlier and further away.
        domain = await self._text_domain(canonical)
        out["body_format"] = domain
        if domain == "plain":
            out["body_format_note"] = (
                "这篇文档的正文是纯文本：markdown 记号（行首 #、列表的 - 或 *、**加粗**）"
                "会原样出现在文档里，写入时会被拒绝。章节标题请写成单独一行的普通文字。"
            )
        # **A spreadsheet needs its coordinates.** The flat text is what the range rail
        # anchors on, and for a document it is the whole story; for a grid it is not.
        # Without the addresses, a sheet can read back as ``'\n\n\n\n\n\n\t大家好'``
        # and leave an agent asked to "move this to A1" reasoning in circles about
        # which cell that is, while the answer sits unused in ``Segment.address``.
        #
        # Only for the formats that are addressed by something other than position: a
        # document would gain a long list of runs that say nothing a person or a model
        # can use.
        if snap.kind in ("spreadsheet", "presentation"):
            cells = [
                ({"at": seg.address, "text": snap.text[seg.char_start: seg.char_end], "role": seg.role}
                 if getattr(seg, "role", "") else
                 {"at": seg.address, "text": snap.text[seg.char_start: seg.char_end]})
                for seg in snap.segments
                if seg.address
            ]
            # The format is reported whether or not anything was found: otherwise an
            # empty deck reads back indistinguishable from an empty document, and an
            # agent asked to write a title cannot tell what it is looking at.
            out["kind"] = snap.kind
            # **How many pages or worksheets there are, said rather than left to be
            # inferred from the addresses.** A deck's addresses are ``<page>/<object>``
            # and a grid's are ``<sheet>!<cell>``, so the structure is in there -- but
            # only to a reader who parses it. Asked for a three-page deck, a model that
            # reads a one-page deck holding three empty text boxes sees three writable
            # addresses and writes the three pages into them; it has
            # ``clouddoc_add_page`` available and no reason to reach for it unless what
            # it read says "this deck has one page".
            container = "page" if snap.kind == "presentation" else "sheet"
            sep = "/" if container == "page" else "!"
            names = list(dict.fromkeys(
                seg.address.split(sep, 1)[0]
                for seg in snap.segments if seg.address and sep in seg.address
            ))
            if names:
                out["pages" if container == "page" else "sheets"] = names
                deck = container == "page"
                unit = "页" if deck else "个工作表"
                listed = "、".join(names[:12])
                more = "…" if len(names) > 12 else ""
                inside = "页上的多个文本框" if deck else "个工作表里的多个格子"
                notes = (
                    "带 role=notes 的地址是**演讲者备注**，不是页面内容；一页若没有文本框，"
                    "用 clouddoc_add_page 新建一页（自带标题框和正文框），不要把内容写进备注。"
                    if deck else ""
                )
                out["structure_note"] = (
                    f"这份文档有 {len(names)} {'页幻灯片' if deck else '个工作表'}：{listed}{more}。"
                    f"**一个地址前缀就是一{unit}**，同一前缀下的多个地址是同一{inside}。"
                    f"要新增请用 clouddoc_add_page，不要把它们当成多{unit}用。{notes}"
                )
            if cells:
                out["cells"] = cells[:_MAX_CELLS_REPORTED]
                if len(cells) > _MAX_CELLS_REPORTED:
                    out["cells_truncated"] = len(cells) - _MAX_CELLS_REPORTED
                # The formula cells, named rather than merely refused later: an agent
                # that knows which cells it must not touch can say so up front instead
                # of proposing an edit the rail then rejects.
                readonly = [
                    seg.address for seg in snap.segments if seg.readonly_reason
                ][:_MAX_CELLS_REPORTED]
                if readonly:
                    out["formula_cells"] = readonly
        return out

    async def list_comments(
        self, doc_id: str | None = None, include_resolved: bool | None = None,
        offset: int | None = None,
    ) -> dict:
        canonical, err = await self._resolve(doc_id)
        if err:
            return err
        try:
            comments = await self._provider.list_comments(
                canonical, include_resolved=bool(include_resolved)
            )
        except ProviderError as exc:
            return _fail(f"读取评论失败（{exc.kind}）：{exc}")
        entries = [
                {
                    "comment_id": c.comment_id,
                    "author": c.author_display_name,
                    "is_self": c.author_is_self,
                    "created_time": c.created_time,
                    "content": _ellipsize(c.content or "", _COMMENT_TEXT_CHARS),
                    "quoted_text": _ellipsize(c.quoted_text or "", _COMMENT_TEXT_CHARS),
                    # A comment left on a shape as a whole quotes nothing but names the
                    # shape; those addresses are the regions apply_for_comment's
                    # ``regions`` form may write into. Empty means the quote is the
                    # only bound.
                    "anchor_regions": list(c.anchor_regions),
                    "resolved": c.resolved,
                    # Which of these is a task and which is only a marker. Without it the
                    # model has to guess, and guessing is how a marker becomes work.
                    "assignee": c.assignee_address,
                    # The same rule the watcher uses to start a turn, so a mention in
                    # a reply counts here exactly as it does there.
                    "addressed": summons(c, self._address_for(canonical) or ""),
                    "replies": [
                        {
                            "reply_id": r.reply_id,
                            "author": r.author_display_name,
                            "is_self": r.author_is_self,
                            "content": _ellipsize(r.content or "", _COMMENT_TEXT_CHARS),
                        }
                        for r in c.replies[-_COMMENT_REPLIES_SHOWN:]
                    ],
                    # The latest replies are the ones a reply would follow.
                    "replies_omitted": max(0, len(c.replies) - _COMMENT_REPLIES_SHOWN),
                }
                for c in comments
        ]
        try:
            start = 0 if isinstance(offset, bool) else max(0, int(offset or 0))
        except (TypeError, ValueError, OverflowError):
            start = 0
        if not start or canonical not in self._comment_order:
            ranked = [e for e in entries if e["addressed"]] + [e for e in entries if not e["addressed"]]
            self._comment_order[canonical] = [e["comment_id"] for e in ranked]
        return _ok(**_comments_page(entries, self._comment_order[canonical], start))


    async def reply_comment(
        self,
        doc_id: str | None = None,
        comment_id: str | None = None,
        content: str | None = None,
    ) -> dict:
        canonical, err = await self._resolve(doc_id)
        if err:
            return err
        comment_id, cerr = self._resolve_comment(comment_id)
        if cerr:
            return cerr
        if not content:
            return _fail("缺少 content")
        await self._progress("progress_replying")
        # Replying to a resolved comment **reopens it** (Drive stamps the reply with
        # action=reopen). Someone closed that thread on purpose, so resurrecting it
        # as a side effect of answering is not ours to do.
        resolved = await self._resolution_state(canonical, comment_id)
        if resolved is None:
            # Unknown is refused, not waved through: the guard exists to keep a
            # closed thread closed, and "could not tell" answered as "open" would
            # reopen one on exactly the transient it was supposed to survive.
            return _fail(
                "暂时无法确认这条评论是否已解决（平台读取评论列表失败）。"
                "回复一条已解决的评论会把它重新打开，所以本轮不回复；请稍后再试。"
            )
        if resolved:
            return _fail(
                "这条评论已解决；回复它会把它重新打开。如果确实要继续这条线程，"
                "请让文档里的人先重新打开它。"
            )
        try:
            reply_id = await self._provider.reply_comment(canonical, comment_id, content)
        except ProviderError as exc:
            return _fail(f"回复失败（{exc.kind}）：{exc}")
        return _ok(reply_id=reply_id)

    async def _resolution_state(self, doc_id: str, comment_id: str) -> bool | None:
        """Whether the thread is resolved: True, False, or None when it cannot be told.

        Three answers, because the caller acts differently on each. A provider that
        fails to list is ``None``; collapsing it into ``False`` would let the reply go
        ahead on exactly the transient the guard is meant to survive. A comment
        the full listing does not contain is not a resolved one: the platform refuses
        a reply to a comment that does not exist, with its own message.
        """
        try:
            for c in await self._provider.list_comments(doc_id, include_resolved=True):
                if c.comment_id == comment_id:
                    return bool(c.resolved)
        except ProviderError:
            return None
        return False

    def _reading_tools(self) -> list[Tool]:
        return [
            make_tool(
                "clouddoc_read",
                "读取云文档正文，返回纯文本与 revision。"
                "同一篇文档在本会话里再次读取时：正文没变只返回 unchanged=true；"
                "有少量变化只返回 changes（逐处 before→after）。这两种情况下，"
                "正文以你之前读到的为准；确实需要全文时传 full=true。"
                "正文很长时分页返回：结果带 total_chars 和 next_offset，"
                "要读后面的内容，把 next_offset 作为 offset 再调用。"
                "**用户提到的标题哪怕像文件名（带 .md、.pdf、「幻灯片」「表格」字样）也是云文档**："
                "先用 clouddoc_list_documents 找到它，不要去本地文件系统里搜。"
                "表格与幻灯片另返回 cells：每项 {at, text}，at 是单元格地址（如 "
                "'Sheet1'!B7）或幻灯片元素地址；formula_cells 列出不可写入的公式格。"
                "改表格前先看 cells 确定坐标——纯文本里的制表符与换行不表示行列。",
                {"type": "object", "properties": {
                    "doc_id": DOC_ID_PARAM,
                    "full": {"type": "boolean",
                             "description": "true 时总是返回全文，即使正文自上次读取后没有变化。"},
                    "offset": {"type": "integer",
                               "description": "长文档分页读取的起始位置；填上一次结果里的 next_offset。"},
                 },
                 "required": ["doc_id"]},
                self.read,
            ),
            make_tool(
                "clouddoc_list_comments",
                "列出文档评论（默认只列未解决的），含 comment_id、作者、引用文本、回复，"
                "以及 addressed（是否 @ 了你）。"
                "**在批注或其回复里 @ 你，是让你处理的唯一方式**；平台的「指派」字段不读——"
                "飞书没有这个字段，Google 的也不构成授权。没被 @ 的批注不是你的任务。",
                {
                    "type": "object",
                    "properties": {
                        "doc_id": DOC_ID_PARAM,
                        "include_resolved": {
                            "type": "boolean",
                            "description": "是否包含已解决的评论。",
                            "default": False,
                        },
                        "offset": {
                            "type": "integer",
                            "description": "评论很多时分页列出；填上一次结果里的 next_offset。",
                        },
                    },
                    "required": ["doc_id"],
                },
                self.list_comments,
            ),
            make_tool(
                "clouddoc_reply_comment",
                "在指定评论下回复。用于非提议性的说明与答复。已解决的评论不要回复——"
                "回复会把它重新打开。",
                {
                    "type": "object",
                    "properties": {
                        "doc_id": DOC_ID_PARAM,
                        "comment_id": {"type": "string"},
                        "content": {"type": "string"},
                    },
                    "required": ["doc_id", "comment_id", "content"],
                },
                self.reply_comment,
                parallel_safe=False,
            ),
        ]
