"""Edge cases of the clouddoc tools: hostile arguments, partial failures, and the
places where two layers have to agree on one rule.

Runs against small fakes and never touches the network.
"""

from __future__ import annotations

import pytest

from jiuwenswarm.clouddoc.providers.base import (
    DocComment,
    DocReply,
    DocSnapshot,
    ProviderError,
    Segment,
)
from jiuwenswarm.clouddoc.tools.common import _named_docs, _named_in
from jiuwenswarm.clouddoc.tools.toolkit import CloudDocToolkit

DOC = "doc-EDGE-0000000000"
OTHER = "doc-OTHER-000000000"
BOT = "bot@example.test"


def _comment(cid="c1", *, quoted="", content="改一下", mentioned=(), replies=(), resolved=False):
    return DocComment(
        comment_id=cid, author_is_self=False, author_display_name="张三",
        created_time="2026-12-01T00:00:00.000Z", content=content, quoted_text=quoted,
        resolved=resolved, mentioned_addresses=tuple(mentioned), replies=tuple(replies),
    )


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


def _chat(prov, *, said="", watched=(DOC,), **kw):
    kit = CloudDocToolkit(prov, turn_address=lambda: BOT, watched_docs=lambda: list(watched),
                          user_text=lambda: said, **kw)
    kit._read_docs.add(DOC)
    return kit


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
