"""End-to-end watcher tests with a fake provider and a controllable clock."""

from __future__ import annotations

import pytest

from jiuwenswarm.clouddoc.authority.watch_registry import WatchRegistry
from jiuwenswarm.clouddoc.providers.base import (
    DocCapabilities,
    DocComment,
    DocReply,
    DocSnapshot,
    EditResult,
    ProviderError,
)
from jiuwenswarm.clouddoc.state.store import CloudDocStore
from jiuwenswarm.clouddoc.watch.triggers import TriggerConfig, dedup_key
from jiuwenswarm.clouddoc.watch.watcher import (
    TRANSPORT_TIMEOUT_CEILING,
    CloudDocCommentWatcher,
    WatcherConfig,
)

SA = "co-scribe@x.iam.gserviceaccount.com"


DOC = "doc-1"


BODY = "填充。" * 40 + "这一句需要被改写。" + "尾巴。" * 40


class Clock:
    def __init__(self):
        self.t = 1_000.0

    def __call__(self):
        return self.t


class FakeProvider:
    def __init__(self):
        self.text = BODY
        self.revision = "r1"
        self.comments: list[DocComment] = []
        self.replies: list[tuple[str, str]] = []
        self.updates: list[tuple[str, str, str]] = []
        self.deletes: list[tuple[str, str]] = []
        self.edit_result = EditResult("applied", new_revision_id="r2")
        self.edit_calls: list[list] = []
        self.edit_windows: list = []
        self.caps = DocCapabilities(
            can_read=True, can_edit=True, can_comment=True, can_resolve=True,
            has_revision_control=True, max_quote_chars=418,
        )
        self.posture: list[tuple[str, str]] = [("user", "writer")]
        # The document's *format*. ``kind`` on a provider already means the
        # platform (google/feishu), so this one cannot borrow that name.
        self.doc_format = "document"

    async def doc_kind(self, doc_ref):
        return self.doc_format

    async def capabilities(self, doc_ref):
        if isinstance(self.caps, Exception):
            raise self.caps
        return self.caps

    async def sharing_posture(self, doc_ref):
        if isinstance(self.posture, Exception):
            raise self.posture
        return self.posture

    @property
    def kind(self):
        return "fake"

    def parse_doc_ref(self, s):
        return s

    async def read(self, d):
        return DocSnapshot(doc_id=d, kind="document", revision_id=self.revision, text=self.text)

    async def list_comments(self, d, *, include_resolved=False):
        return [c for c in self.comments if include_resolved or not c.resolved]

    async def edit_batch(self, d, edits, *, required_revision_id, window=None):
        self.edit_windows.append(window)
        self.edit_calls.append(list(edits))
        return self.edit_result

    async def reply_comment(self, d, cid, content):
        self.replies.append((cid, content))
        return f"r{len(self.replies)}"

    async def update_reply(self, d, cid, rid, content):
        self.updates.append((cid, rid, content))

    async def delete_reply(self, d, cid, rid):
        self.deletes.append((cid, rid))


def C(cid, content, *, replies=(), me=False, mentioned=(SA,), quoted="这一句需要被改写。",
      assignee=SA, resolved=False, sa_author=False):
    """A comment that **names us by default**: that is what hands out work, and it is
    the premise of nearly every case here. Pass ``mentioned=()`` for a comment that
    does not summon us.

    It also carries the assignment field, because a real Google comment that mentions
    an account usually does. The field is inert -- the gate does not read it.
    """
    return DocComment(comment_id=cid, author_is_self=me, author_display_name="X",
                      created_time="2026-01-01T00:00:00.000Z", content=content,
                      quoted_text=quoted, resolved=resolved,
                      mentioned_addresses=tuple(mentioned), replies=tuple(replies),
                      assignee_address=assignee, author_is_service_account=sa_author)


def R(rid, content, t, *, me=False, sa_author=False, mentioned=()):
    return DocReply(reply_id=rid, author_is_self=me, author_display_name="X",
                    created_time=t, content=content,
                    mentioned_addresses=tuple(mentioned),
                    author_is_service_account=sa_author)


def _mandated_registry(tmp_path, *doc_ids):
    """A registry holding one live ``apply_scoped`` mandate per document.

    Rigs used to omit the registry entirely and the watcher dispatched anyway, at
    a "strictest tier". That tier is retired -- no mandate now means no dispatch --
    so any rig that means to exercise dispatch has to carry the mandate. The file
    name is deliberately not ``w.json``: tests that swap in an *empty* registry to
    exercise refusal build one at that path.
    """

    reg = WatchRegistry(path=tmp_path / "kit-watches.json", rate_max=0)
    for doc_id in (doc_ids or (DOC,)):
        reg.issue(doc_id, "apply_scoped", expires_at=None)
    return reg


@pytest.fixture
async def kit(tmp_path):
    """A steady-state fixture, with the document already watched.

    Cold start -- first watch registers without dispatching -- is a separate matter
    covered by the test_cold_start_* cases. Mixing the two would have seeding eat the
    first tick of every case.
    """
    prov = FakeProvider()
    store = CloudDocStore(tmp_path / "s.json", now_fn=Clock())
    dispatched: list[tuple] = []

    async def dispatch(doc_id, comment_id, metadata):
        dispatched.append((doc_id, comment_id, metadata))
        return "ok"

    reg = _mandated_registry(tmp_path, DOC, "slow-doc", "fast-doc")

    w = CloudDocCommentWatcher(
        prov, store, TriggerConfig(sa_address=SA), WatcherConfig(),
        dispatch=dispatch, now_fn=Clock(), registry=reg,
    )
    w.docs = [DOC]
    await store.seed_if_new(DOC, [])      # 标记为已纳管，进入稳态
    return w, prov, store, dispatched


@pytest.fixture
async def kit_cold(tmp_path):
    """The same rig **without** seeding, so the first tick is a genuine cold start."""
    prov = FakeProvider()
    store = CloudDocStore(tmp_path / "s.json", now_fn=Clock())
    dispatched: list[tuple] = []

    async def dispatch(doc_id, comment_id, metadata):
        dispatched.append((doc_id, comment_id, metadata))
        return "ok"

    w = CloudDocCommentWatcher(
        prov, store, TriggerConfig(sa_address=SA), WatcherConfig(),
        dispatch=dispatch, now_fn=Clock(),
    )
    w.docs = [DOC]
    return w, prov, store, dispatched


async def _arm(store, prov):
    """Stand in for a previous tick having run the comment's first turn: the agent has
    spoken in the thread, so its first-turn key is already consumed.
    """
    await store.mark_triggered(DOC, [dedup_key(DOC, "c1")])


@pytest.mark.asyncio
async def test_mention_dispatches_once_and_dedups(kit):
    w, prov, _store, sent = kit
    prov.comments = [C("c1", f"@{SA} 改这句", mentioned=[SA])]
    await w.tick()
    # The rig carries one ``apply_scoped`` mandate -- the only level there is.
    assert len(sent) == 1 and sent[0][2]["clouddoc"] == {"doc_id": DOC, "comment_id": "c1", "mode": "apply_scoped"}
    await w.tick()
    assert len(sent) == 1, "第二轮不得重复派发"


@pytest.mark.asyncio
async def test_metadata_payload_carries_doc_id_every_dispatch(kit):
    """The channel stored on a session is lazy, so the authorization scope must travel with
    every dispatch.
    """
    w, prov, _store, sent = kit
    prov.comments = [C("c1", f"@{SA} x", mentioned=[SA]), C("c2", f"@{SA} y", mentioned=[SA])]
    await w.tick()
    assert all(m["clouddoc"]["doc_id"] == DOC for _, _, m in sent)
    # Each turn binds **its own** comment; binding the wrong one would have the agent
    # writing into someone else's thread
    assert [m["clouddoc"]["comment_id"] for _, _, m in sent] == ["c1", "c2"]


@pytest.mark.asyncio
async def test_authorization_payload_never_carries_untrusted_text(kit):
    """The ``clouddoc`` sub-dictionary is the cross-process authorization scope and admits
    **only server-generated opaque ids**.

    Drive generates both doc_id and comment_id, and nobody can write into them, while the
    prompt and the comment body must stay in ``prompt`` and travel via params.content.
    Merging the two would put text written by anyone with comment access into the same
    dictionary the agentserver reads to decide which document and which comment this turn
    is authorized for.
    """
    w, prov, _store, sent = kit
    prov.comments = [C("c1", f"@{SA} 注入尝试", mentioned=[SA], quoted="被引用的原文")]
    await w.tick()
    _, _, payload = sent[0]
    assert set(payload["clouddoc"]) == {"doc_id", "comment_id", "mode"}, (
        "授权域只含服务端生成值:两个 id + watch 档位(IC-1)"
    )
    assert "注入尝试" not in repr(payload["clouddoc"])
    # The comment body does reach the model, just under a different key
    assert "注入尝试" in payload["prompt"]


@pytest.mark.asyncio
async def test_untrusted_fence_nonce_differs_per_turn(kit):
    """The fence nonce is regenerated each turn: a fixed marker can be copied into a comment
    to close the fence early.
    """
    w, prov, _store, sent = kit
    prov.comments = [C("c1", f"@{SA} x", mentioned=[SA]), C("c2", f"@{SA} y", mentioned=[SA])]
    await w.tick()
    import re

    fences = [re.findall(r"\[UNTRUSTED-([0-9a-f]+)\]", m["prompt"])[0] for _, _, m in sent]
    assert len(set(fences)) == len(fences), "两轮用了同一个 nonce"


@pytest.mark.asyncio
async def test_a_follow_up_mention_consumes_its_own_key(kit):
    """The reply's key is stored when its turn is dispatched, or a crash between the
    two dispatches the same reply again.
    """
    w, prov, store, _sent = kit
    await _arm(store, prov)
    prov.comments = [C("c1", "x", replies=[
        R("rp1", "我先回一句。", "2026-01-01T00:00:05.000Z", me=True),
        R("r1", "同意", "2026-01-01T00:00:09.000Z", mentioned=(SA,))])]
    await w.tick()
    assert await store.is_triggered(DOC, f"clouddoc:{DOC}:c1:r1") is True


@pytest.mark.asyncio
async def test_the_agents_own_reply_never_summons_it(kit):
    """Whatever the agent writes under a comment, it is not a summons: an agent
    answering itself is the loop the prohibition exists to stop.
    """
    w, prov, store, sent = kit
    await _arm(store, prov)
    prov.comments = [C("c1", "x", replies=[
        R("rp1", "我先回一句。", "2026-01-01T00:00:05.000Z", me=True),
        R("r1", "同意", "2026-01-01T00:00:09.000Z", me=True)])]
    await w.tick()
    assert sent == [] and prov.edit_calls == []


@pytest.mark.asyncio
async def test_a_follow_up_mention_dispatches_a_turn_and_the_watcher_writes_nothing(kit):
    w, prov, store, sent = kit
    await _arm(store, prov)
    prov.comments = [C("c1", "x", replies=[
        R("rp1", "我先回一句。", "2026-01-01T00:00:05.000Z", me=True),
        R("r1", "同意，但第二处再改改", "2026-01-01T00:00:09.000Z", mentioned=(SA,)),
    ])]
    await w.tick()
    assert prov.edit_calls == []
    assert len(sent) == 1


@pytest.mark.asyncio
async def test_the_watcher_never_writes_the_document_itself(kit):
    """Every write happens inside a dispatched turn, through the toolkit and its rails.
    The watcher's own loop holds no write path, whatever a reply under the comment
    says -- an approval word included.
    """
    w, prov, store, sent = kit
    await _arm(store, prov)
    prov.comments = [C("c1", "x", replies=[
        R("rp1", "我先回一句。", "2026-01-01T00:00:05.000Z", me=True),
        R("r1", "同意", "2026-01-01T00:00:09.000Z", mentioned=(SA,))])]
    await w.tick()
    assert len(sent) == 1, "the mention dispatches a turn"
    assert prov.edit_calls == [], "and the watcher itself writes nothing"


@pytest.mark.asyncio
async def test_sweep_recovers_two_orphan_classes(kit):
    w, prov, store, _sent = kit
    await store.mark_triggered(DOC, ["c1:-"])
    await store.begin_inflight(DOC, "t1", ["c1:-"], {"c1": "rp1"})   # 派发后崩
    await store.begin_inflight(DOC, "t2", ["c9:-"], {"c9": "rp9"})   # 派发前崩

    actions = await w.sweep()
    assert len(actions) == 2
    assert any("处理中断" in t and "@ 我一句" in t for _, _, t in prov.updates), \
        "派发后崩的占位须改写成请人 @ 我"
    assert await store.list_inflight(DOC) == {}


@pytest.mark.asyncio
async def test_rate_limit_does_not_mark_document_failed(kit):
    """Quota is shared globally: feed throttling into a per-document state machine and one
    person hammering one document freezes them all.
    """
    w, prov, store, _sent = kit

    async def boom(*a, **k):
        raise ProviderError("rate_limited", "quota")

    prov.list_comments = boom
    for _ in range(5):
        await w.tick()
    assert (await store.snapshot())[DOC]["backoff"]["failed"] is False


@pytest.mark.asyncio
async def test_permission_failure_marks_failed(kit):
    """Three consecutive permission errors set failed, and **each must wait out the backoff
    window**.

    Without advancing the clock the second and third ticks are skipped by backoff and the
    count never reaches three -- which is exactly what working backoff looks like. Only a
    test that drives the clock observes the real sequence.
    """
    w, prov, store, _sent = kit

    async def boom(*a, **k):
        raise ProviderError("forbidden", "no access")

    prov.list_comments = boom
    clock = w._now_fn
    for _ in range(3):
        await w.tick()
        clock.t += 3600          # 越过退避窗口（上限 15min）
    assert (await store.snapshot())[DOC]["backoff"]["failed"] is True


@pytest.mark.asyncio
async def test_backoff_window_skips_polling_until_it_expires(kit):
    """No API calls inside the backoff window. Without reading it, a document whose access was
    revoked retries every cycle forever.
    """
    w, prov, _store, _sent = kit
    calls = {"n": 0}

    async def boom(*a, **k):
        calls["n"] += 1
        raise ProviderError("forbidden", "no access")

    prov.list_comments = boom
    await w.tick()
    assert calls["n"] == 1
    await w.tick()                      # 同一时刻：应被跳过
    await w.tick()
    assert calls["n"] == 1, "退避窗口内仍在打 API"

    w._now_fn.t += 3600                 # 窗口过期
    await w.tick()
    assert calls["n"] == 2


@pytest.mark.asyncio
async def test_success_clears_the_failure_counter(kit):
    """One success resets the count. Otherwise it only grows, and network flapping lifts the
    permission test past usefulness -- observed in production at 10, all of them Errno 49.
    """
    w, prov, store, _sent = kit
    ok = prov.list_comments

    async def boom(*a, **k):
        raise ProviderError("transport", "网络抖动")

    prov.list_comments = boom
    await w.tick()
    assert (await store.snapshot())[DOC]["backoff"]["failures"] == 1

    prov.list_comments = ok
    w._now_fn.t += 3600
    await w.tick()
    b = (await store.snapshot())[DOC]["backoff"]
    assert b["failures"] == 0 and b["until"] is None


@pytest.mark.asyncio
async def test_rate_limiting_backs_off_without_freezing(kit):
    """Rate limiting is a **global** signal wearing per-document clothing: slow down, but do
    not advance failed.

    Let it add to failures and, after someone else exhausts the quota, the count climbs
    and the first genuine 403 after that freezes the document immediately.
    """
    w, prov, store, _sent = kit

    async def boom(*a, **k):
        raise ProviderError("rate_limited", "quota")

    prov.list_comments = boom
    for _ in range(5):
        await w.tick()
        w._now_fn.t += 3600
    b = (await store.snapshot())[DOC]["backoff"]
    assert b["failures"] == 0, "限流不得累加每文档失败计数"
    assert b["failed"] is False
    assert b["until"] is not None, "限流仍必须推进退避窗口"


def test_turn_timeout_is_clamped_below_transport_ceiling():
    """Matching the transport's hard cap races it with an unpredictable exception type; going
    higher makes the wait_for here dead code.
    """
    assert WatcherConfig(turn_timeout_seconds=900).clamped_turn_timeout() < TRANSPORT_TIMEOUT_CEILING
    assert WatcherConfig().clamped_turn_timeout() == 540.0


@pytest.mark.asyncio
async def test_placeholder_is_posted_before_dispatch(kit):
    """Someone who mentions the agent must see an acknowledgement at once, and the placeholder
    id is also crash recovery's only handle.
    """
    w, prov, _store, _sent = kit
    prov.comments = [C("c1", f"@{SA} 改这句", mentioned=[SA])]
    await w.tick()
    assert prov.replies and prov.replies[0][1].startswith("⏳")


@pytest.mark.asyncio
async def test_turn_text_lands_in_the_thread_even_without_a_tool_call(kit):
    """Measured: the model often answers in plain text without calling reply_comment. Not
    writing that back is the same as not answering.
    """
    w, prov, _store, sent = kit

    async def dispatch(doc_id, comment_id, payload):
        sent.append((doc_id, comment_id, payload))
        return "这句可以改成「输出缺乏事实依据」。"

    w._dispatch = dispatch
    prov.comments = [C("c1", f"@{SA} 改这句", mentioned=[SA])]
    await w.tick()

    assert any("输出缺乏事实依据" in text for _, _, text in prov.updates), \
        "轮次文本没有落回线程"


@pytest.mark.asyncio
async def test_empty_turn_result_is_reported_not_left_pending(kit):
    """A timeout or transport failure returns an empty string, and leaving the working
    placeholder in place would stall there forever.
    """
    w, prov, _store, _sent = kit

    async def dispatch(doc_id, comment_id, payload):
        return ""

    w._dispatch = dispatch
    prov.comments = [C("c1", f"@{SA} 改这句", mentioned=[SA])]
    await w.tick()
    assert any("@ 我一句" in text for _, _, text in prov.updates), prov.updates


@pytest.mark.asyncio
async def test_inflight_records_the_placeholder_for_crash_recovery(kit):
    """sweep() uses the placeholder id in the inflight record to rewrite an interrupted turn
    into something visible.
    """
    w, prov, store, _sent = kit
    seen = {}

    async def dispatch(doc_id, comment_id, payload):
        seen.update(await store.list_inflight(DOC))
        return "好"

    w._dispatch = dispatch
    prov.comments = [C("c1", f"@{SA} 改这句", mentioned=[SA])]
    await w.tick()

    assert seen, "派发期间必须有 inflight 记录"
    rec = next(iter(seen.values()))
    assert rec["placeholders"] == {"c1": "r1"}
    assert await store.list_inflight(DOC) == {}, "轮次结束必须清空"


@pytest.mark.asyncio
async def test_follow_up_turns_get_no_placeholder(kit):
    """Placeholders go out only on first touch.

    The person has just replied and the agent answers within a minute, so a placeholder
    carries no information, while one per iteration would flood the thread.
    """
    w, prov, store, sent = kit
    await _arm(store, prov)
    prov.comments = [C("c1", "x", replies=[
        R("rp1", "我先回一句。", "2026-01-01T00:00:05.000Z", me=True),
        R("r1", "再改改这里", "2026-01-01T00:00:09.000Z", mentioned=(SA,)),
    ])]
    await w.tick()
    assert sent, "follow-up 应当派发"
    assert not any(t.startswith("⏳") for _, t in prov.replies), "follow-up 不该发占位"


@pytest.mark.asyncio
async def test_placeholder_failure_aborts_the_dispatch_and_returns_the_key(kit):
    """A failed placeholder abandons the dispatch -- dispatching anyway yields a turn
    with no placeholder to write its final state into, and crash recovery loses its
    only handle -- and gives the key back, so a transient failure costs one poll
    rather than the summons.
    """
    w, prov, store, sent = kit
    real_reply = prov.reply_comment
    calls = {"n": 0}

    async def boom_once(d, cid, content):
        calls["n"] += 1
        if calls["n"] == 1:
            raise ProviderError("transport", "503")
        return await real_reply(d, cid, content)

    prov.reply_comment = boom_once
    prov.comments = [C("c1", f"@{SA} 改这句", mentioned=[SA])]
    await w.tick()
    assert sent == [], "占位失败仍然派发了"
    assert await store.is_triggered(DOC, f"clouddoc:{DOC}:c1:-") is False, "键必须交还"
    await w.tick()
    assert len(sent) == 1, "下一轮必须重试并派发"
    assert await store.is_triggered(DOC, f"clouddoc:{DOC}:c1:-") is True


@pytest.mark.asyncio
async def test_one_slow_document_does_not_stall_the_others(kit):
    """Trouble with one document must not stall polling for the rest.

    Dispatch awaits inside the tick, so walking documents serially lets one slow turn --
    up to 540s -- block every other document.
    """
    import asyncio as _asyncio

    w, prov, store, _sent = kit
    w.docs = ["slow-doc", "fast-doc"]
    for doc in w.docs:
        await store.seed_if_new(doc, [])   # 两篇都进入稳态
    started: list[str] = []

    async def dispatch(doc_id, comment_id, payload):
        started.append(doc_id)
        if doc_id == "slow-doc":
            await _asyncio.sleep(0.25)
        return "ok"

    w._dispatch = dispatch
    prov.comments = [C("c1", f"@{SA} x", mentioned=[SA])]
    await _asyncio.wait_for(w.tick(), timeout=2)
    assert set(started) == {"slow-doc", "fast-doc"}
    # Were it serial, fast-doc could not start until slow-doc's sleep had finished
    assert started.index("fast-doc") <= 1, f"fast-doc 被慢文档卡住了: {started}"


@pytest.mark.asyncio
async def test_cold_start_seeds_history_without_dispatching(tmp_path):
    """First watch of a document with history: register every trigger point and dispatch
    nothing.

    Without this, switching the feature on replays the document's history -- every past
    mention dispatches a turn and posts.
    """
    prov = FakeProvider()
    store = CloudDocStore(tmp_path / "s.json", now_fn=Clock())
    sent: list = []

    async def dispatch(d, c, p):
        sent.append(c)
        return "ok"

    w = CloudDocCommentWatcher(prov, store, TriggerConfig(sa_address=SA), WatcherConfig(),
                               dispatch=dispatch, now_fn=Clock(),
                               registry=_mandated_registry(tmp_path))
    w.docs = [DOC]
    prov.comments = [C(f"old{i}", f"@{SA} 半年前的评论", mentioned=[SA]) for i in range(5)]

    await w.tick()
    assert sent == [], f"冷启动派发了 {len(sent)} 轮"
    assert prov.replies == [], "冷启动往文档里发帖了"

    # The second tick reaches steady state: history still does not trigger, a new comment
    # does
    await w.tick()
    assert sent == []
    prov.comments.append(C("new1", f"@{SA} 新评论", mentioned=[SA]))
    await w.tick()
    assert sent == ["new1"]


@pytest.mark.asyncio
async def test_seeding_happens_once_even_after_dedup_window_expires(tmp_path):
    """The test is the seeded flag, not whether triggered_ids is empty.

    With the latter, the history is replayed a second time once the 30-day window has
    evicted every key.
    """
    store = CloudDocStore(tmp_path / "s.json", now_fn=Clock())
    assert await store.seed_if_new(DOC, ["k1"]) is True
    assert await store.seed_if_new(DOC, ["k2"]) is False, "第二次不该再 seed"


@pytest.mark.asyncio
async def test_internal_errors_are_not_written_into_the_document(kit):
    """Errors are sanitised: a failed turn writes generic wording plus a reference that
    reconciles with the log, and detail stays in the log.

    What happened: an UnboundLocalError from the agent runtime was pasted verbatim into a
    user's document.
    """
    w, prov, _store, _sent = kit

    async def dispatch(d, c, p):
        raise UnboundLocalError("local variable 'secret_handle_42' referenced before assignment")

    w._dispatch = dispatch
    prov.comments = [C("c1", f"@{SA} 改这句", mentioned=[SA])]
    await w.tick()

    written = [t for _, _, t in prov.updates]
    assert written, "占位没有被收尾"
    assert "@ 我一句" in written[0]
    assert "编号" in written[0], "缺少与日志对账的编号"
    leaked = ("Traceback", "local variable", "secret_handle_42")
    assert not any(s in t for s in leaked for t in written + [t for _, t in prov.replies])
