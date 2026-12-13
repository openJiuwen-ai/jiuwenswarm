"""Offline tests for the clouddoc toolkit.

Runs against a fake provider and never touches the network.
"""

from __future__ import annotations

import pytest

from jiuwenswarm.clouddoc.providers.base import (
    DocComment,
    DocSnapshot,
    EditResult,
    ProviderError,
)
from jiuwenswarm.clouddoc.tools.toolkit import (
    CloudDocToolkit as _UnreadCloudDocToolkit,
)

DOCID = "1AAAABBBBCCCCDDDDEEEEFFFFGGGGHHHH"


class CloudDocToolkit(_UnreadCloudDocToolkit):
    """Test shim: the legacy suite stipulates the read-before-write ledger is
    satisfied, so it can keep exercising the behaviours downstream of the gate.
    The gate's own tests use ``_UnreadCloudDocToolkit`` and earn their entry.
    """

    class _EveryDoc(set):
        def __contains__(self, item):
            return True

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._read_docs = self._EveryDoc()


DOC = "1AAAAAAAAAAAAAAAAAAAAA"


OTHER = "1BBBBBBBBBBBBBBBBBBBBB"


class FakeProvider:
    """Implements only the parts the toolkit uses."""

    def doc_url(self, doc_id, kind=""):
        # The link handed to a person comes from the provider; the toolkit used to
        # build a Google-document URL whatever the platform and format were.
        return f"https://example.test/{kind or 'doc'}/{doc_id}"

    def __init__(self) -> None:
        self.replies: list[tuple[str, str, str]] = []
        self.raise_on_reply: ProviderError | None = None
        self.edits: list = []

    @property
    def kind(self) -> str:
        return "fake"

    async def list_accessible_documents(self):
        return list(getattr(self, "accessible", []))

    def parse_doc_ref(self, url_or_id: str) -> str:
        s = (url_or_id or "").strip()
        if "/document/d/" in s:
            return s.split("/document/d/")[1].split("/")[0]
        if len(s) >= 10 and " " not in s:
            return s
        raise ProviderError("invalid", f"无法解析 {url_or_id!r}")

    async def read(self, doc_ref):
        return DocSnapshot(doc_id=doc_ref, kind="document", revision_id="rev1", text="hello world")

    async def list_comments(self, doc_ref, *, include_resolved=False):
        return []

    async def edit(self, doc_ref, old_string, new_string, *, revision_id=None):
        return EditResult("applied", new_revision_id="rev2")

    async def reply_comment(self, doc_ref, comment_id, content):
        if self.raise_on_reply:
            raise self.raise_on_reply
        self.replies.append((doc_ref, comment_id, content))
        return "reply-1"

    async def resolve_comment(self, doc_ref, comment_id, content=None):
        return None

    async def title(self, doc_ref):
        return {DOC: "Rollout Plan", OTHER: "Q3 Launch Note"}.get(doc_ref, "")

    async def create_document(self, title):
        if getattr(self, "raise_on_create", None):
            raise self.raise_on_create
        self.created = getattr(self, "created", []) + [title]
        return "doc-CREATED-000000000000"

    async def share_document(self, doc_ref, email, *, role="writer"):
        if email in getattr(self, "share_fails", ()):
            raise ProviderError("invalid", f"bad address {email}")
        self.shares = getattr(self, "shares", []) + [(doc_ref, email, role)]

    async def edit_batch(self, doc_ref, pairs, *, required_revision_id=None, window=None, highlight=False):
        self.edits.append((doc_ref, list(pairs)))
        self.highlights = getattr(self, "highlights", []) + [highlight]
        return EditResult("applied", new_revision_id="rev2")


@pytest.fixture
def fake():
    return FakeProvider()


@pytest.mark.asyncio
async def test_unattended_path_uses_the_bound_document_whatever_was_passed(fake):
    """The bound document wins outright; a mismatched argument is overridden, not refused.

    Refusing was the earlier rule and it killed the turns it was meant to protect. The id
    is 44 opaque characters the model cannot know, the generated schema marks the
    parameter required, and a model with nothing to put there invents one -- measured:
    two consecutive turns sent fabricated ids while the gateway had bound the real one,
    each was refused, each refusal said only that something was unauthorized, and both
    turns ended having written nothing.

    Overriding is **stricter** than refusing: the operation reaches OTHER under neither
    rule, and under this one being wrong is no longer fatal.
    """
    kit = CloudDocToolkit(fake, turn_doc_id=lambda: DOC)
    assert (await kit.read(DOC))["ok"] is True
    out = await kit.read(OTHER)
    assert out["ok"] is True
    assert out["doc_id"] == DOC, "必须读绑定的那篇，而不是模型点名的那篇"


@pytest.mark.asyncio
async def test_refusal_returns_never_raises(fake):
    """A refusal has to be a return value.

    Raising becomes a Tool execution error and trips ToolCallResilienceRail, dressing up
    a deterministic safety refusal as a transient fault and getting it retried.
    """
    # A clouddoc session whose authorization payload never arrived: bound is the empty
    # string, which means "no authorization" rather than "no constraint", and this is the
    # case that must still fail closed.
    kit = CloudDocToolkit(fake, turn_doc_id=lambda: "")
    out = await kit.read(OTHER)  # 不应抛
    assert out["ok"] is False


@pytest.mark.asyncio
async def test_provider_error_becomes_structured_failure(fake):
    fake.raise_on_reply = ProviderError("not_found", "Comment not found: x")
    kit = CloudDocToolkit(fake, turn_doc_id=lambda: DOC, turn_comment_id=lambda: "c1")
    out = await kit.reply_comment(DOC, "c1", "hi")
    assert out["ok"] is False and "not_found" in out["detail"]


@pytest.mark.asyncio
async def test_missing_doc_id_falls_back_to_the_bound_document():
    tk = CloudDocToolkit(FakeProvider(), turn_doc_id=lambda: "doc-AAAAAAAAAA")
    out = await tk.read(doc_id=None)
    assert out["ok"] and out["doc_id"] == "doc-AAAAAAAAAA"


@pytest.mark.asyncio
async def test_a_wrong_explicit_doc_id_is_overridden_not_obeyed():
    """The one thing that must never happen is reading the document that was named."""
    tk = CloudDocToolkit(FakeProvider(), turn_doc_id=lambda: "doc-AAAAAAAAAA")
    out = await tk.read(doc_id="doc-BBBBBBBBBB")
    assert out["ok"] and out["doc_id"] == "doc-AAAAAAAAAA"


@pytest.mark.asyncio
async def test_posting_is_confined_to_the_triggering_comment():
    """Without binding comment_id, an unattended agent could post a proposal under any
    comment in the document.
    """
    prov = FakeProvider()
    tk = CloudDocToolkit(prov, turn_doc_id=lambda: "doc-AAAAAAAAAA", turn_comment_id=lambda: "c1")
    out = await tk.reply_comment(comment_id="c999", content="混进别人的线程")
    assert out["ok"]
    assert prov.replies and prov.replies[0][1] == "c1", "必须落在触发本轮的那条评论下"


@pytest.mark.asyncio
async def test_missing_comment_id_falls_back_to_the_bound_comment():
    prov = FakeProvider()
    tk = CloudDocToolkit(prov, turn_doc_id=lambda: "doc-AAAAAAAAAA", turn_comment_id=lambda: "c1")
    out = await tk.reply_comment(content="正常回复")
    assert out["ok"]
    assert prov.replies and prov.replies[0][1] == "c1"


class _BatchProvider(FakeProvider):
    """Enough of a document to drive batch_edit: a body, comments, and a record of what
    was submitted.
    """

    def __init__(self, body="正文第一句。正文第二句。", comments=()):
        super().__init__()
        self.body = body
        self._comments = list(comments)
        self.submitted: list = []
        self.result = EditResult("applied", new_revision_id="r2")

    async def read(self, doc_ref):
        return DocSnapshot(doc_id=doc_ref, kind="document", revision_id="r1",
                           text=self.body)

    async def list_comments(self, doc_ref, *, include_resolved=False):
        return [c for c in self._comments if include_resolved or not c.resolved]

    async def edit_batch(self, doc_ref, edits, *, required_revision_id, window=None, highlight=False):
        self.submitted.append((list(edits), required_revision_id))
        return self.result


def _kit(provider, address="co-scribe@x.iam.gserviceaccount.com", *, read=True):
    cls = CloudDocToolkit if read else _UnreadCloudDocToolkit
    return cls(provider, turn_address=lambda: address)


@pytest.mark.asyncio
async def test_replying_to_a_resolved_comment_is_refused():
    """Measured: Drive stamps such a reply with action=reopen and the thread comes back.
    Someone closed it on purpose.
    """
    done = DocComment(
        comment_id="c1", author_is_self=False, author_display_name="X",
        created_time="t", content="旧线程", quoted_text="q", resolved=True,
    )
    prov = _BatchProvider(comments=[done])
    out = await _kit(prov).reply_comment(doc_id=DOCID, comment_id="c1", content="补一句")
    assert not out["ok"]
    assert "重新打开" in out["detail"]


@pytest.mark.asyncio
async def test_the_rail_sits_at_the_chokepoint_so_new_tools_inherit_it(fake):
    """Every document-taking tool resolves through _resolve, so the rail cannot be
    bypassed by adding a tool and forgetting to guard it.
    """
    tk = CloudDocToolkit(fake, watched_docs=lambda: [DOC, OTHER], user_text=lambda: "那篇文档")

    canonical, err = await tk._resolve(DOC)
    assert canonical is None and err["reason"] == "ambiguous_document"


@pytest.mark.asyncio
async def test_replying_is_refused_when_resolution_state_cannot_be_read():
    """A provider that fails to list is not "open": answering it as open would reopen
    a closed thread on exactly the transient the guard was meant to survive.
    """
    prov = _BatchProvider()

    async def failing(doc_ref, *, include_resolved=False):
        raise ProviderError("rate_limited", "quota")

    prov.list_comments = failing
    replies: list = []

    async def reply(doc_ref, comment_id, content):
        replies.append(content)
        return "r1"

    prov.reply_comment = reply
    out = await _kit(prov).reply_comment(doc_id=DOCID, comment_id="c1", content="补一句")
    assert not out["ok"] and "无法确认" in out["detail"]
    assert replies == [], "状态未知时不得回复"


@pytest.mark.asyncio
async def test_replying_to_an_open_comment_proceeds():
    open_c = DocComment(
        comment_id="c1", author_is_self=False, author_display_name="X",
        created_time="t", content="线程", quoted_text="q", resolved=False,
    )
    prov = _BatchProvider(comments=[open_c])
    replies: list = []

    async def reply(doc_ref, comment_id, content):
        replies.append(content)
        return "r1"

    prov.reply_comment = reply
    out = await _kit(prov).reply_comment(doc_id=DOCID, comment_id="c1", content="补一句")
    assert out["ok"] and replies == ["补一句"]


class _BodyProvider(FakeProvider):
    """A document whose body the test changes between reads."""

    def __init__(self, text: str, *, kind: str = "document", segments=()) -> None:
        super().__init__()
        self.text = text
        self.doc_kind_ = kind
        self.segments = tuple(segments)
        self.reads = 0

    async def read(self, doc_ref):
        self.reads += 1
        return DocSnapshot(
            doc_id=doc_ref, kind=self.doc_kind_, revision_id=f"rev{self.reads}",
            text=self.text, segments=self.segments,
        )


_BODY = "\n".join(f"第{i}段 本季度的推广计划分为三个阶段。" for i in range(1, 41))


@pytest.mark.asyncio
async def test_a_second_read_of_the_same_body_does_not_repeat_it():
    """The revision moved (a highlight, a comment); the body did not."""
    prov = _BodyProvider(_BODY)
    kit = _kit(prov)
    first = await kit.read(DOCID)
    assert first["text"] == _BODY

    again = await kit.read(DOCID)
    assert again["ok"] and again["unchanged"] is True
    assert "text" not in again
    assert again["revision_id"] == "rev2", "the platform is still asked every time"
    assert prov.reads == 2


@pytest.mark.asyncio
async def test_a_small_change_comes_back_as_the_lines_that_changed():
    prov = _BodyProvider(_BODY)
    kit = _kit(prov)
    await kit.read(DOCID)

    lines = _BODY.split("\n")
    lines[4] = "第5段 本季度推广计划分三个阶段。"
    lines.insert(10, "新增的一段。")
    prov.text = "\n".join(lines)

    out = await kit.read(DOCID)
    assert out["ok"] and out["unchanged"] is False and "text" not in out
    assert [c["line"] for c in out["changes"]] == [5, 11]
    assert out["changes"][0]["before"].startswith("第5段 本季度的推广计划")
    assert out["changes"][0]["after"] == "第5段 本季度推广计划分三个阶段。"
    assert out["changes"][1] == {
        "line": 11, "before": "", "after": "新增的一段。",
        "after_line": "第10段 本季度的推广计划分为三个阶段。",
    }

    # The delta is now what the model holds: the same body again is unchanged.
    assert (await kit.read(DOCID))["unchanged"] is True


_LONG = "\n".join(f"第{i}行 " + "甲" * 195 for i in range(1, 601))  # about 120k characters


@pytest.mark.asyncio
async def test_a_long_document_comes_a_page_at_a_time_and_every_page_is_whole():
    """Past the size where the host trims a tool result to its head and tail, the
    middle of the document would be out of reach. Pages keep all of it readable.
    """
    prov = _BodyProvider(_LONG)
    kit = _kit(prov)

    pages, offset = [], 0
    while offset is not None:
        out = await kit.read(DOCID, offset=offset)
        assert out["ok"] and out["total_chars"] == len(_LONG)
        assert len(out["text"]) <= 50_000
        pages.append(out["text"])
        offset = out["next_offset"]

    assert len(pages) == 3
    assert "".join(pages) == _LONG, "nothing dropped, nothing repeated"
    assert all(page.endswith("\n") for page in pages[:-1]), "cut on a line boundary"


@pytest.mark.asyncio
async def test_a_page_already_shown_is_not_sent_again_and_a_changed_one_is_a_delta():
    prov = _BodyProvider(_LONG)
    kit = _kit(prov)
    first = await kit.read(DOCID)

    again = await kit.read(DOCID)
    assert again["unchanged"] is True and "text" not in again
    assert again["next_offset"] == first["next_offset"]

    # The second page was never shown: it comes whole.
    second = await kit.read(DOCID, offset=first["next_offset"])
    assert "text" in second and second["offset"] == first["next_offset"]

    prov.text = _LONG.replace("第3行 ", "第3行（已改） ", 1)
    changed = await kit.read(DOCID)
    assert [c["line"] for c in changed["changes"]] == [3] and "text" not in changed


@pytest.mark.asyncio
async def test_a_short_document_is_not_paged():
    out = await _kit(_BodyProvider(_BODY)).read(DOCID)
    assert out["text"] == _BODY and "next_offset" not in out


@pytest.mark.parametrize("passed", [12345, ["x"], {"a": 1}])
@pytest.mark.asyncio
async def test_an_unattended_turn_survives_a_doc_id_of_the_wrong_type(fake, passed):
    tk = CloudDocToolkit(fake, turn_doc_id=lambda: DOC)
    out = await tk.read(doc_id=passed)
    assert out["ok"] is True, out
