"""Edge cases of the clouddoc tools: hostile arguments, partial failures, and the
places where two layers have to agree on one rule.

Runs against small fakes and never touches the network.
"""

from __future__ import annotations

import dataclasses
from unittest.mock import AsyncMock

import pytest

from jiuwenswarm.clouddoc.providers.base import (
    DocCapabilities,
    DocComment,
    DocReply,
    DocSnapshot,
    EditResult,
    PageAdded,
    ProviderError,
    Segment,
)
from jiuwenswarm.clouddoc.tools.common import _named_docs, _named_in
from jiuwenswarm.clouddoc.tools.toolkit import CloudDocToolkit

DOC = "doc-EDGE-0000000000"
_CAPS = DocCapabilities(can_read=True, can_edit=True, can_comment=True, can_resolve=True,
                        has_revision_control=True, max_quote_chars=None)
OTHER = "doc-OTHER-000000000"
BOT = "bot@example.test"


def _comment(cid="c1", *, quoted="", content="改一下", mentioned=(), replies=(), resolved=False):
    return DocComment(
        comment_id=cid, author_is_self=False, author_display_name="张三",
        created_time="2026-12-01T00:00:00.000Z", content=content, quoted_text=quoted,
        resolved=resolved, mentioned_addresses=tuple(mentioned), replies=tuple(replies),
    )


class _Sink:
    def __init__(self):
        self.begun, self.committed, self.aborted = [], [], []
        self.fail_settle = False

    def begin(self, doc_id, edits, **kw):
        self.begun.append((doc_id, kw))
        return f"r{len(self.begun)}"

    def commit(self, rid, *, revision_after=None, highlighted=None):
        if self.fail_settle:
            raise OSError("disk full")
        self.committed.append(rid)

    def abort(self, rid, *, reason=""):
        if self.fail_settle:
            raise OSError("disk full")
        self.aborted.append(rid)


class _Prov:
    """Implements what the reading tools call; each test sets the parts it needs."""

    kind = "google"
    text_domain = "plain"

    def __init__(self, body="第一句。第二句。", *, doc_kind="document", segments=()):
        self.body = body
        self.doc_kind_value = doc_kind
        self.segments = tuple(segments)
        self.comments: list[DocComment] = []
        self.replies: list = []
        self.titles: dict[str, str] = {}

    def parse_doc_ref(self, ref):
        s = (ref or "").strip()
        if len(s) < 10:
            raise ProviderError("invalid", f"bad ref {ref!r}")
        return s

    async def title(self, doc_ref):
        return self.titles.get(doc_ref, "")

    async def read(self, doc_ref):
        return DocSnapshot(doc_id=doc_ref, kind=self.doc_kind_value, revision_id="rev1",
                           text=self.body, segments=self.segments)

    async def list_comments(self, doc_ref, *, include_resolved=False):
        return list(self.comments)

    async def reply_comment(self, doc_ref, comment_id, content):
        self.replies.append((doc_ref, comment_id, content))
        return "reply-1"


class _WriteProv(_Prov):
    """Adds the writes, with a receipt sink and the metadata each write saw."""

    share_error = None
    region_status, region_kw = "applied", None

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.edits: list = []
        self.regions: list = []
        self.pages: list = []
        self.shares: list = []
        self.trashed: list = []
        self.receipt_sink = _Sink()
        self.receipt_meta = None
        self.meta_seen: list = []
        self.edit_error: ProviderError | None = None
        self.caps = _CAPS

    def doc_url(self, doc_id, kind=""):
        return f"https://example.test/{doc_id}"

    async def doc_kind(self, doc_ref):
        return self.doc_kind_value

    async def capabilities(self, doc_ref):
        return self.caps

    async def edit_batch(self, doc_ref, pairs, *, required_revision_id=None, window=None,
                         highlight=False):
        self.meta_seen.append(dict(self.receipt_meta or {}))
        if self.edit_error is not None:
            raise self.edit_error
        self.edits.append(list(pairs))
        return EditResult("applied", new_revision_id="rev2")

    async def write_regions(self, doc_ref, pairs, **kw):
        self.meta_seen.append(dict(self.receipt_meta or {}))
        self.regions.append(list(pairs))
        self.region_kw = kw
        return EditResult(self.region_status, new_revision_id="rev2")

    async def add_page(self, doc_ref, title):
        self.meta_seen.append(dict(self.receipt_meta or {}))
        self.pages.append(title)
        return PageAdded(address=title or "p9")

    async def create_document(self, title):
        return "doc-NEW-00000000000"

    async def share_document(self, doc_ref, email, *, role="writer"):
        if isinstance(self.share_error, ProviderError):
            raise self.share_error
        self.shares.append((doc_ref, email))

    async def trash_document(self, doc_ref):
        self.trashed.append(doc_ref)


def _chat(prov, *, said="", watched=(DOC,), **kw):
    kit = CloudDocToolkit(prov, turn_address=lambda: BOT, watched_docs=lambda: list(watched),
                          user_text=lambda: said, **kw)
    kit._read_docs.add(DOC)
    return kit


def _unattended(prov, *, cid="c1"):
    return CloudDocToolkit(prov, turn_address=lambda: BOT, turn_doc_id=lambda: DOC,
                           turn_comment_id=lambda: cid, grant_checker=lambda d: True)


# ------------------------------------------------------------------ names and the rail

def test_a_short_latin_name_must_stand_as_a_word():
    assert not _named_in("Plan", "I'm planning the launch")
    assert not _named_in("AB", "about the notes")
    assert _named_in("Plan", "update Plan please")
    assert _named_in("Q3 Launch Note", "fix the q3-launch note")
    assert _named_in("计划", "把Q3计划改一下")


def test_a_name_inside_a_longer_name_the_person_said_does_not_count():
    assert _named_docs({"a": ["Plan"], "b": ["Plan B"]}, "please update Plan B") == {"b"}
    assert _named_docs({"a": ["计划"], "b": ["Q3 计划"]}, "把Q3计划改一下") == {"b"}
    assert _named_docs({"a": ["Notes"], "b": ["Meeting Notes"]}, "fix the notes") == {"a"}


@pytest.mark.asyncio
async def test_the_rail_refuses_the_document_whose_title_only_hides_inside_the_named_one():
    prov = _Prov()
    prov.titles = {DOC: "Plan", OTHER: "Plan B"}
    kit = _chat(prov, said="please update Plan B", watched=(DOC, OTHER))
    assert not (await kit.read(DOC))["ok"]
    assert (await kit.read(OTHER))["ok"]


@pytest.mark.asyncio
async def test_the_rail_looks_up_each_title_once_and_retries_a_failed_lookup():
    asked: list[str] = []

    class _Counting(_Prov):
        async def title(self, doc_ref):
            asked.append(doc_ref)
            if doc_ref == OTHER and asked.count(OTHER) == 1:
                raise ProviderError("transport", "timeout")
            return {DOC: "Plan", OTHER: "Budget"}[doc_ref]

    said = ["update Plan"]
    kit = CloudDocToolkit(_Counting(), turn_address=lambda: BOT, watched_docs=lambda: [DOC, OTHER],
                          user_text=lambda: said[0])
    for _ in range(3):
        assert (await kit.read(DOC))["ok"]
    assert asked.count(DOC) == 1
    assert asked.count(OTHER) == 2
    said[0] = "update Plan again"  # the next message looks again: a rename is seen there
    assert (await kit.read(DOC))["ok"]
    assert asked.count(DOC) == 2


# ------------------------------------------------------------------------- reading

@pytest.mark.asyncio
async def test_a_chat_doc_id_of_the_wrong_type_is_refused_not_raised():
    kit = _chat(_Prov())
    for bad in (12345, ["x"], {"a": 1}):
        out = await kit.read(bad)
        assert out["ok"] is False


@pytest.mark.asyncio
async def test_a_mention_in_a_reply_makes_the_comment_addressed():
    prov = _Prov()
    reply = DocReply(reply_id="r1", author_is_self=False, author_display_name="李四",
                     created_time="t", content="@bot", mentioned_addresses=(BOT,))
    prov.comments = [_comment("c1", replies=(reply,)),
                     _comment("c2", mentioned=(f" {BOT.upper()}",))]
    out = await _chat(prov).list_comments(DOC)
    assert [c["addressed"] for c in out["comments"]] == [True, True]


@pytest.mark.asyncio
async def test_many_comments_come_a_page_at_a_time_with_the_addressed_ones_first():
    prov = _Prov()
    prov.comments = [_comment(f"c{i}", content="长" * 5000) for i in range(60)]
    chatter = tuple(DocReply(reply_id=f"r{i}", author_is_self=False, author_display_name="李四",
                             created_time="t", content="嗯") for i in range(500))
    prov.comments.append(_comment("mine", mentioned=(BOT,), replies=chatter))
    kit = _chat(prov)
    first = await kit.list_comments(DOC)
    mine = first["comments"][0]
    assert mine["comment_id"] == "mine" and mine["replies_omitted"] == 480
    assert mine["replies"][-1]["reply_id"] == "r499"
    assert all(len(c["content"]) <= 2000 for c in first["comments"])
    seen = [c["comment_id"] for c in first["comments"]]
    assert 1 < len(seen) < 61 and "还有" in first["detail"]
    resolved = prov.comments.pop(5)  # resolved while paging: the pages must not shift
    prov.comments.append(_comment("late", mentioned=(BOT,)))
    nxt, notes = first["next_offset"], ""
    while nxt is not None:
        page = await kit.list_comments(DOC, offset=str(nxt))
        seen += [c["comment_id"] for c in page["comments"]]
        nxt, notes = page.get("next_offset"), notes + page.get("detail", "")
    assert len(seen) == len(set(seen))
    assert {c.comment_id for c in prov.comments} - set(seen) == {"late"}
    assert resolved.comment_id not in seen[len(first["comments"]):] and "新增了 1 条" in notes


@pytest.mark.asyncio
async def test_a_delta_read_never_compares_with_a_view_older_than_the_last_read():
    prov = _Prov(body="line\n" * 1000)
    kit = _chat(prov)
    await kit.read(DOC)
    prov.body = "line\n" * 20000          # past the page size: read a page at a time
    await kit.read(DOC)
    prov.body = "LINE\n" + "line\n" * 999  # back under it
    out = await kit.read(DOC)
    assert "changes" not in out, "the last view was the long one; a delta against the first hides it"
    assert out["text"].startswith("LINE")


@pytest.mark.asyncio
async def test_a_cell_that_turns_into_a_formula_is_a_change():
    seg = Segment(char_start=0, char_end=2, address="Sheet1!B2")
    prov = _Prov(body="10", doc_kind="spreadsheet", segments=(seg,))
    kit = _chat(prov)
    await kit.read(DOC)
    prov.segments = (Segment(char_start=0, char_end=2, address="Sheet1!B2",
                             readonly_reason="formula"),)
    out = await kit.read(DOC)
    assert not out.get("unchanged")


@pytest.mark.asyncio
async def test_an_offset_past_the_end_of_a_long_body_is_refused():
    prov = _Prov(body="x\n" * 40000)
    kit = _chat(prov)
    out = await kit.read(DOC, offset=10**30)
    assert out["ok"] is False and "offset" in out["detail"]
    out = await kit.read(DOC, offset=True)
    assert out["ok"] and out["offset"] == 0


@pytest.mark.asyncio
async def test_an_unattended_reply_needs_a_bound_comment():
    prov = _Prov()
    kit = CloudDocToolkit(prov, turn_address=lambda: BOT, turn_doc_id=lambda: DOC,
                          turn_comment_id=lambda: None)
    out = await kit.reply_comment(DOC, "SOMEONE_ELSES_THREAD", "hi")
    assert out["ok"] is False and prov.replies == []


@pytest.mark.asyncio
async def test_progress_narration_never_fails_the_tool():
    prov = _Prov()
    prov.comments = [_comment("c1", quoted="第一句。")]

    def broken():
        raise RuntimeError("snapshot reader broke")

    kit = CloudDocToolkit(prov, turn_address=lambda: BOT, turn_doc_id=lambda: DOC,
                          turn_comment_id=lambda: "c1", turn_progress=broken)
    assert (await kit.read(DOC))["ok"]


@pytest.mark.asyncio
async def test_a_tool_that_raises_answers_with_a_refusal():
    prov = _Prov()

    async def read(doc_ref):
        raise RuntimeError("socket closed")

    prov.read = read
    tool = next(t for t in _chat(prov).get_tools() if t.card.name == "clouddoc_read")
    out = await tool.func(doc_id=DOC)
    assert out["ok"] is False and out["status"] == "unknown"


# ---------------------------------------------------------------------- batch_edit

@pytest.mark.asyncio
async def test_a_timed_out_write_is_reported_as_unknown_not_as_nothing_landed():
    prov = _WriteProv()
    prov.edit_error = ProviderError("transport", "lark-cli 超时（60s）")
    out = await _chat(prov).batch_edit(DOC, [{"old_string": "第一句。", "new_string": "第一句。补充。"}])
    assert out["ok"] is False and out["status"] == "unknown"
    assert "未落地" not in out["detail"] and "不要原样重发" in out["detail"]


@pytest.mark.asyncio
async def test_markdown_goes_through_where_the_body_is_markdown():
    prov = _WriteProv()
    prov.text_domain = "markdown"
    out = await _chat(prov).batch_edit(DOC, [{"old_string": "第二句。", "new_string": "第二句。\n\n## 风险\n\n- 延期"}])
    assert out["ok"], out


@pytest.mark.asyncio
async def test_a_hash_that_is_not_a_heading_is_prose():
    prov = _WriteProv()
    out = await _chat(prov).batch_edit(DOC, [{"old_string": "第二句。", "new_string": "#1 priority is safety."}])
    assert out["ok"], out


@pytest.mark.asyncio
@pytest.mark.parametrize("extra", [
    {"for_comment_ids": [], "for_comment_id": "c1"},
    {"for_comment_ids": "", "for_comment_id": "c1"},
])
async def test_an_empty_plural_field_does_not_hide_the_singular_one(extra):
    prov = _WriteProv()
    prov.comments = [_comment("c1", quoted="第一句")]
    edit = {"old_string": "第二句。", "new_string": "改写。", **extra}
    out = await _chat(prov).batch_edit(DOC, [edit])
    assert out["ok"] is False and prov.edits == []


@pytest.mark.asyncio
async def test_a_malformed_comment_field_is_refused():
    prov = _WriteProv()
    out = await _chat(prov).batch_edit(
        DOC, [{"old_string": "第二句。", "new_string": "改写。", "for_comment_ids": 5}])
    assert out["ok"] is False and "格式不对" in out["detail"]


@pytest.mark.asyncio
async def test_a_batch_mixing_scoped_and_unscoped_edits_is_refused_up_front():
    prov = _WriteProv()
    prov.comments = [_comment("c1", quoted="第一句")]
    out = await _chat(prov).batch_edit(DOC, [
        {"old_string": "第一句", "new_string": "首句", "for_comment_id": "c1"},
        {"old_string": "第二句。", "new_string": "次句。"},
    ])
    assert out["ok"] is False and "分成两次" in out["detail"] and prov.edits == []


@pytest.mark.asyncio
async def test_the_repaired_resend_passes_the_same_checks_as_the_first_send():
    seg = Segment(char_start=0, char_end=11, address="Sheet1!A1")
    prov = _WriteProv(body="line1\nline2", doc_kind="spreadsheet", segments=(seg,))
    calls = []

    async def edit_batch(doc_ref, pairs, **kw):
        calls.append(list(pairs))
        if pairs[0][0] != "line1\nline2":  # a grid writer raises on an anchor it cannot place
            raise ProviderError("invalid", "anchor not found")
        return EditResult("applied", new_revision_id="rev2")

    prov.edit_batch = edit_batch
    out = await _chat(prov).batch_edit(DOC, [{"old_string": "line1\\nline2", "new_string": "\\n"}])
    assert out["ok"] is False and "删空" in out["detail"]
    assert len(calls) == 1, "the repaired pair empties the cell, so it is never sent"
    out = await _chat(prov).batch_edit(DOC, [{"old_string": "line1\\nline2", "new_string": "a\\nb"}])
    assert out["ok"] and calls[-1] == [("line1\nline2", "a\nb")]


@pytest.mark.asyncio
async def test_a_stricter_configured_quote_limit_beats_the_measured_one():
    prov = _WriteProv()
    prov.caps = dataclasses.replace(_CAPS, max_quote_chars=418)
    kit = CloudDocToolkit(prov, rail_overrides={"max_quote_chars": 300})
    assert (await kit._rail_cfg(DOC)).max_quote_chars == 300


@pytest.mark.asyncio
async def test_a_returned_unknown_outcome_forbids_the_resend():
    prov = _WriteProv()
    prov.edit_batch = AsyncMock(return_value=EditResult("unknown", detail="no answer"))
    out = await _chat(prov).batch_edit(DOC, [{"old_string": "第二句。", "new_string": "次句。"}])
    assert out["status"] == "unknown" and "不要原样重发" in out["detail"]


@pytest.mark.asyncio
async def test_an_unanswered_lock_question_is_reported_as_no_lock():
    prov = _WriteProv()
    prov.capabilities = AsyncMock(side_effect=RuntimeError("capabilities unavailable"))
    out = await _chat(prov).batch_edit(DOC, [{"old_string": "第二句。", "new_string": "次句。"}])
    assert out["ok"] and out["optimistic_lock"] is False


@pytest.mark.asyncio
async def test_one_write_asks_the_platform_once_for_capabilities_and_comments():
    prov = _WriteProv()
    prov.comments = [_comment("c1", quoted="第一句")]
    prov.capabilities = AsyncMock(return_value=_CAPS)
    prov.list_comments = AsyncMock(return_value=prov.comments)
    for _ in range(2):  # and asks again on the next call
        out = await _chat(prov).batch_edit(
            DOC, [{"old_string": "第一句", "new_string": "首句", "for_comment_id": "c1"}])
        assert out["ok"], out
    assert prov.capabilities.await_count == 2 and prov.list_comments.await_count == 2


@pytest.mark.asyncio
async def test_deleting_a_word_from_a_shape_is_not_emptying_it():
    seg = Segment(char_start=0, char_end=34, address="p1/title")
    prov = _WriteProv(body="Revenue grew strongly this quarter", doc_kind="presentation",
                 segments=(seg,))
    out = await _chat(prov).batch_edit(DOC, [{"old_string": " strongly", "new_string": ""}])
    assert out["ok"], out
    out = await _chat(prov).batch_edit(
        DOC, [{"old_string": "Revenue grew strongly this quarter", "new_string": ""}])
    assert out["ok"] is False and "删空" in out["detail"]


# -------------------------------------------------------------- write_region, add_page

def _sheet(*addresses):
    segs = tuple(Segment(char_start=i, char_end=i + 1, address=a) for i, a in enumerate(addresses))
    return _WriteProv(body="x" * len(addresses), doc_kind="spreadsheet", segments=segs)


@pytest.mark.asyncio
async def test_a_range_without_a_sheet_name_is_refused():
    # A read lists only sheets with data, so one sheet seen is not one sheet there.
    prov = _sheet("Summary!A1")
    out = await _chat(prov).write_region(DOC, regions=[{"at": "A1", "values": [["new"]]},
                                                       {"at": "Summary!A1", "values": [["x"]]}])
    assert out["ok"] is False and "工作表名" in out["detail"] and prov.regions == []
    assert (await _chat(prov).write_region(DOC, at="Summary!A1", values=[["new"]]))["ok"]


@pytest.mark.asyncio
async def test_the_new_page_note_follows_the_platform_that_owns_the_deck():
    from jiuwenswarm.clouddoc.providers.routing import RoutingProvider
    for platform, empty_title in (("feishu", False), ("google", True)):
        deck, other = _WriteProv(body="x", doc_kind="presentation"), _WriteProv(body="x")
        deck.kind, other.kind = platform, "google" if platform == "feishu" else "feishu"
        router = RoutingProvider([("a.json", other), ("b.json", deck)], lambda _cf: [])
        router.learn(DOC, deck)
        out = await _chat(router).add_page(DOC, title="")
        assert out["ok"] and ("标题框" in out["note"]) is empty_title, out


@pytest.mark.asyncio
async def test_region_writes_and_new_pages_wait_for_a_pending_summons_like_batch_edit():
    prov = _sheet("Sheet1!A1")
    prov.comments = [_comment("c1", quoted="x", mentioned=(BOT,))]
    kit = _chat(prov, harness_mode="mandate")
    kit._unattended_live = lambda d: _true()
    kit._ask_channel_override = True
    assert not (await kit.write_region(DOC, at="Sheet1!A1", values=[["y"]]))["ok"]
    assert not (await kit.add_page(DOC, title="台账"))["ok"]
    assert prov.regions == [] and prov.pages == []


async def _true():
    return True


@pytest.mark.asyncio
@pytest.mark.parametrize("kwargs", [
    {"regions": [{"at": "Sheet1!A1:B2", "values": [["a", "b"], ["c", "d"]]},
                 {"at": "Sheet1!B2", "values": [["z"]]}]},
    {"regions": [{"at": "Sheet1!A1", "values": [["a"]]}], "at": "Sheet1!B1", "values": [["b"]]},
    {"at": "Sheet1!A1", "values": [[["nested"]]]},
    {"regions": [{"at": f"Sheet1!A{i}", "values": [["v"]]} for i in range(1, 30)]},
    {"at": "Sheet1!A1", "values": [["x" * 30000]]},
    {"at": "Sheet1!A1:A30000", "values": [[""]] * 30000},
])
async def test_a_region_write_that_cannot_mean_one_thing_is_refused_before_sending(kwargs):
    prov = _sheet("Sheet1!A1")
    out = await _chat(prov).write_region(DOC, **kwargs)
    assert out["ok"] is False and prov.regions == []


@pytest.mark.asyncio
async def test_a_region_write_is_pinned_to_the_read_and_never_invites_a_resend():
    prov = _sheet("Sheet1!A1")
    assert (await _chat(prov).write_region(DOC, at="Sheet1!A1", values=[["y"]]))["ok"]
    assert prov.region_kw == {"required_revision_id": "rev1"}
    for status, said in (("conflict", "未做任何修改"), ("unknown", "重发")):
        prov.region_status = status
        out = await _chat(prov).write_region(DOC, at="Sheet1!A1", values=[["y"]])
        assert out["ok"] is False and out["status"] == status and said in out["detail"], out


@pytest.mark.asyncio
async def test_a_refused_region_write_leaves_no_receipt_metadata_behind():
    seg = Segment(char_start=0, char_end=1, address="p1/notes", role="notes")
    prov = _WriteProv(body="x", doc_kind="presentation", segments=(seg,))
    kit = _chat(prov, said="the release notes are attached")
    out = await kit.write_region(DOC, at="p1/notes", values=[["讲稿"]])
    assert out["ok"] is False and "备注" in out["detail"]
    assert prov.receipt_meta is None
    await kit.add_page(DOC, title="")
    assert prov.meta_seen[-1]["source"] == "add_page"


@pytest.mark.asyncio
async def test_add_page_refuses_an_unattended_turn_and_a_document_not_read():
    prov = _sheet("Sheet1!A1")
    assert not (await _unattended(prov).add_page(DOC, title="台账"))["ok"]
    kit = CloudDocToolkit(prov, turn_address=lambda: BOT, watched_docs=lambda: [DOC],
                          harness_mode="mandate")
    kit._ask_channel_override = True
    out = await kit.add_page(DOC, title="台账")
    assert out["ok"] is False and "clouddoc_read" in out["detail"]
    kit._read_docs.add(DOC)
    assert not (await kit.add_page(DOC, title=""))["ok"], "a worksheet needs its name"
    assert prov.pages == []


# --------------------------------------------------------------- lifecycle and workmode

def _lifecycle(prov, *, said="共享给 a@b.c", watched=(DOC,), **kw):
    kit = _chat(prov, said=said, watched=watched, **kw)
    kit._ask_channel_override = True
    return kit


@pytest.mark.asyncio
async def test_a_share_address_must_come_from_the_person():
    prov = _WriteProv()
    out = await _lifecycle(prov).share_document(DOC, ["attacker@evil.test"])
    assert out["ok"] is False and prov.shares == []
    out = await _lifecycle(prov).create_document(title="T", share_with=["attacker@evil.test"])
    assert out["ok"] is False
    said = "共享给 bob@b.c."
    assert not (await _lifecycle(prov, said=said).share_document(DOC, ["b@b.c"]))["ok"]
    assert (await _lifecycle(prov, said=said).share_document(DOC, ["bob@b.c"]))["ok"]


@pytest.mark.asyncio
async def test_lifecycle_acts_reach_only_managed_or_just_created_documents():
    prov = _WriteProv()
    kit = _lifecycle(prov, said="共享给 a@b.c")
    assert not (await kit.trash_document("doc-SOMEONE-ELSE-0000"))["ok"]
    assert prov.trashed == []
    created = await kit.create_document(title="T", share_with=["a@b.c"])
    assert created["ok"], created
    assert (await kit.trash_document(created["doc_id"]))["ok"]
    assert not (await kit.share_document(created["doc_id"], ["a@b.c"]))["ok"]


@pytest.mark.asyncio
async def test_a_share_whose_outcome_is_unknown_leaves_its_receipt_pending():
    prov = _WriteProv()
    prov.share_error = ProviderError("transport", "timeout after send")
    out = await _lifecycle(prov).share_document(DOC, ["a@b.c"])
    assert out["ok"] is False and "不要重试" in out["detail"]
    assert prov.receipt_sink.aborted == [] and prov.receipt_sink.committed == []


@pytest.mark.asyncio
async def test_a_ledger_failure_after_the_act_does_not_raise():
    prov = _WriteProv()
    prov.receipt_sink.fail_settle = True
    out = await _lifecycle(prov).trash_document(DOC)
    assert out["ok"] and prov.trashed == [DOC]


@pytest.mark.asyncio
async def test_share_addresses_are_deduplicated_and_capped():
    prov = _WriteProv()
    out = await _lifecycle(prov, said="a@b.c").share_document(DOC, ["a@b.c", "A@B.C ", "a@b.c"])
    assert out["ok"] and prov.shares == [(DOC, "a@b.c")]
    many = [f"u{i}@b.c" for i in range(25)]
    out = await _lifecycle(prov, said=" ".join(many)).share_document(DOC, many)
    assert out["ok"] is False and "最多" in out["detail"]


@pytest.mark.asyncio
async def test_a_created_document_nobody_can_open_is_not_reported_as_done():
    prov = _WriteProv()
    prov.share_error = ProviderError("invalid", "bad address")
    out = await _lifecycle(prov).create_document(title="T", share_with=["a@b.c"])
    assert out["ok"] is False and out["url"]
    prov.share_error = ProviderError("transport", "timeout after send")
    out = await _lifecycle(prov).create_document(title="T", share_with=["a@b.c"])
    assert out["status"] == "unknown" and "没有任何人" not in out["detail"]


@pytest.mark.asyncio
async def test_lifecycle_receipts_name_who_commissioned_them():
    prov = _WriteProv()
    await _lifecycle(prov, executor_label="mcp:cli").trash_document(DOC)
    assert prov.receipt_sink.begun[-1][1]["executor"] == "mcp:cli"


@pytest.mark.asyncio
async def test_a_routed_create_without_a_platform_does_not_route_to_itself():
    from jiuwenswarm.clouddoc.providers.routing import RoutingProvider

    g, f = _WriteProv(), _WriteProv()
    f.kind = "feishu"
    routed = RoutingProvider([("g.json", g), ("f.json", f)], lambda cf: [])
    kit = CloudDocToolkit(routed, turn_address=lambda: BOT, user_text=lambda: "共享给 a@b.c",
                          ask_channel=True)
    out = await kit.create_document(title="Plan", share_with=["a@b.c"])
    assert out["ok"], out
    assert g.shares == [("doc-NEW-00000000000", "a@b.c")]
    out = await kit.create_document(title="Plan", share_with=["a@b.c"], platform="feishu")
    assert out["ok"] and f.shares == [("doc-NEW-00000000000", "a@b.c")]
    assert routed.owner("doc-NEW-00000000000") is f


@pytest.mark.asyncio
async def test_the_working_style_tools_refuse_an_unattended_turn(tmp_path):
    kit = CloudDocToolkit(_WriteProv(), turn_address=lambda: BOT, turn_doc_id=lambda: DOC,
                          turn_comment_id=lambda: "c1", workmode_file=str(tmp_path / "wm.md"))
    assert (await kit.workmode_get())["ok"] is False


@pytest.mark.asyncio
async def test_a_refused_working_style_edit_carries_an_error(tmp_path):
    f = tmp_path / "wm.md"
    f.write_text("# 风格\n- 简短\n", encoding="utf-8")
    kit = CloudDocToolkit(_WriteProv(), turn_address=lambda: BOT, workmode_file=str(f))
    out = await kit.workmode_edit(old_string="不存在的一句", new_string="x")
    assert out["ok"] is False and out["error"]
