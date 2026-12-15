"""Full-duplex titles use native history metadata and native session notifications."""
# pylint: disable=protected-access

from __future__ import annotations

from types import SimpleNamespace

import pytest

from jiuwenswarm.common.e2a.agent_compat import e2a_to_agent_request
from jiuwenswarm.server.handlers.video_conversation import append_video_conversation

from jiuwenswarm.extensions.video_duplex.backend import video_live
from jiuwenswarm.server.runtime.session import session_history, session_metadata


class Channel:
    def __init__(self):
        self.handlers = {}
        self.events = []
        self.records = []

    def register_method(self, method, handler, **_kwargs):
        self.handlers[method] = handler

    async def send_response(self, _ws, _req_id, **response):
        assert response["ok"] is True

    async def send_event(self, _ws, event, payload):
        self.events.append((event, payload))


@pytest.fixture
def channel(tmp_path, monkeypatch):
    session_metadata._METADATA_QUEUE.join()
    monkeypatch.setattr(session_metadata, "get_agent_sessions_dir", lambda: tmp_path)
    monkeypatch.setattr(session_metadata, "_METADATA_CACHE", {})
    channel = Channel()
    records = channel.records
    monkeypatch.setattr(session_history, "get_agent_sessions_dir", lambda: tmp_path)

    def enqueue(_sid, commit, **_kwargs):
        records.append(commit.prepared.record)
        session_history._update_history_record_metadata(commit.prepared)
        commit.receipt.set_result(None)

    monkeypatch.setattr(session_history, "_enqueue_history_item", enqueue)
    monkeypatch.setattr(session_history, "load_history_records", lambda _sid: records)

    async def send_request(envelope):
        payload = append_video_conversation(e2a_to_agent_request(envelope))
        return SimpleNamespace(ok=True, payload=payload)

    video_live.register_video_live_handler(
        channel, agent_client=SimpleNamespace(send_request=send_request),
        normalize_media_attachments=lambda value: value,
    )
    yield channel
    session_metadata._METADATA_QUEUE.join()


async def append(channel, role, content, event_id="first"):
    await channel.handlers["video.conversation.append"](
        object(), "request", {
            "session_id": "title-test", "event_id": event_id, "kind": role,
            "content": content, "timestamp": 1_800_000_000,
        }, "transport-session",
    )


@pytest.mark.parametrize("timestamp", [True, False, None, "1800000000", float("nan"), float("inf"), 0, -1])
def test_invalid_timestamp_never_reaches_history(channel, timestamp):
    session_metadata.init_session_metadata(session_id="title-test", channel_id="web", user_id="alice")
    with pytest.raises(ValueError, match="Invalid Full-duplex conversation event"):
        append_video_conversation(SimpleNamespace(session_id="title-test", user_id="alice", params={
            "event_id": "invalid-time", "role": "user", "content": "hello", "timestamp": timestamp,
        }))
    assert channel.records == []
    session_metadata._METADATA_QUEUE.join()


@pytest.mark.asyncio
@pytest.mark.parametrize("initial_title", ["", "Full-duplex conversation"])
async def test_first_user_turn_generates_and_publishes_native_title(channel, initial_title):
    session_metadata.init_session_metadata(session_id="title-test", channel_id="web", title=initial_title)
    await append(channel, "assistant", "你好，有什么可以帮助你？", "greeting")
    assert channel.events == []
    await append(channel, "user", "<context>内部信息</context>请帮我分析\n这道题")
    assert session_metadata.get_session_metadata("title-test", cache_bust=True)["title"] == "请帮我分析 这道题"
    assert channel.events == [("session.updated", {
        "session_id": "title-test", "title": "请帮我分析 这道题", "display_title": "请帮我分析 这道题",
    })]
    await append(channel, "user", "再查看香港天气", "second")
    assert len(channel.events) == 1
    assert session_metadata.get_session_metadata("title-test")["title"] == "请帮我分析 这道题"


@pytest.mark.asyncio
async def test_native_title_length_limit_is_reused(channel):
    session_metadata.init_session_metadata(session_id="title-test", channel_id="web")
    await append(channel, "user", "研究算法" * 30)
    assert session_metadata.get_session_metadata("title-test")["title"] == ("研究算法" * 30)[:50] + "..."


@pytest.mark.asyncio
async def test_rename_from_another_process_is_not_overwritten(channel):
    session_metadata.init_session_metadata(session_id="title-test", channel_id="web", title="Full-duplex conversation")
    stale = session_metadata.get_session_metadata("title-test")
    session_metadata._METADATA_QUEUE.join()
    session_metadata._write_metadata_sync("title-test", {**stale, "title": "我的算法笔记"})
    await append(channel, "user", "这道题怎么做")
    assert session_metadata.get_session_metadata("title-test", cache_bust=True)["title"] == "我的算法笔记"
    assert channel.events == []


@pytest.mark.asyncio
async def test_retry_does_not_append_history_twice(channel):
    session_metadata.init_session_metadata(session_id="title-test", channel_id="web")
    await append(channel, "user", "first turn", "same-event")
    await append(channel, "user", "first turn", "same-event")
    assert len(channel.records) == 1
    assert len(channel.events) == 1


@pytest.mark.asyncio
async def test_runtime_http_append_uses_session_owner_and_deduplicates(channel):
    import httpx

    from e2a.models import E2AEnvelope
    from jiuwenswarm.extensions.runtime_management_extension.pod_rest_map import assemble_rest_request
    from jiuwenswarm.server.agent_http_routes import build_http_app
    from jiuwenswarm.server.app_services import AppServices

    session_metadata.init_session_metadata(session_id="title-test", channel_id="web", user_id="alice")
    params = {
        "event_id": "http-event", "role": "user", "content": "first turn",
        "timestamp": 1_800_000_000,
    }
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=build_http_app(AppServices()))) as client:
        for user in ("bob", "alice", "alice"):
            req = assemble_rest_request(
                E2AEnvelope(
                    method="video.conversation.append", request_id="http-test", session_id="title-test",
                    user_id=user, channel="video_tool", params=params,
                ),
                base_url="http://agent",
            )
            response = await client.request(req.verb, req.url, headers=req.headers, json=req.json_body)
            assert response.json()["ok"] is (user == "alice"), response.text

    assert len(channel.records) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("mode, expected", [("agent", "agent.work.normal"), ("team.design", "team.design")])
async def test_e2a_history_append_preserves_conversation_mode(channel, mode, expected):
    session_metadata.init_session_metadata(
        session_id="title-test", channel_id="web", mode=mode,
    )
    await append(channel, "user", "Keep this conversation mode")
    assert channel.records[-1]["mode"] == expected


@pytest.mark.asyncio
async def test_accepted_history_is_visible_once_before_and_after_storage(tmp_path, monkeypatch):
    import asyncio
    import threading
    from openjiuwen.core.foundation.llm import UserMessage
    from jiuwenswarm.server.runtime.session import conversation_context

    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(session_metadata, "_METADATA_CACHE", {})
    sid = "pending-voice"
    session_metadata.init_session_metadata(session_id=sid, channel_id="web", user_id="alice")
    session_metadata.init_session_metadata(session_id="other", channel_id="web", user_id="alice")
    entered, release = threading.Event(), threading.Event()
    original = session_history.commit_history_record

    def commit(prepared, **kwargs):
        if prepared.session_id == "other":
            entered.set()
            if not release.wait(10):
                raise RuntimeError("Test writer was not released")
        return original(prepared, **kwargs)

    monkeypatch.setattr(session_history, "commit_history_record", commit)
    monkeypatch.setattr(session_history, "flush_pending_writes",
                        lambda **_: pytest.fail("No global flush is allowed"))
    prepared = session_history.prepare_history_record(
        session_id="other", request_id="blocker", channel_id="web", role="user", content="Other", timestamp=1,
    )
    blocker = session_history.enqueue_history_commit(prepared, append_key="blocker", fingerprint="one")
    request = SimpleNamespace(session_id=sid, user_id="alice", params={
        "event_id": "voice-one", "role": "user", "content": "Remember Cedar", "timestamp": 1,
    })
    receipts = []
    try:
        assert await asyncio.to_thread(entered.wait, 2)
        response = await asyncio.to_thread(append_video_conversation, request)
        assert response == {"accepted": True, "persisted": False}
        assert [row["content"] for row in session_history.load_session_history_snapshot(sid)] == ["Remember Cedar"]
        assert await asyncio.to_thread(append_video_conversation, request) == response
        changed = SimpleNamespace(**{**vars(request), "params": {**request.params, "content": "Changed"}})
        with pytest.raises(session_history.HistoryAppendConflict):
            await asyncio.to_thread(append_video_conversation, changed)

        messages = [UserMessage(content="Stable prefix")]

        async def add(message):
            messages.append(message)

        from unittest.mock import AsyncMock
        agent = SimpleNamespace(react_agent=SimpleNamespace(context_engine=SimpleNamespace(
            get_context=lambda **_: context, save_contexts=AsyncMock())),
            _interaction_session=SimpleNamespace(get_session_id=lambda: sid))
        context = SimpleNamespace(get_messages=lambda: messages, add_messages=add)
        await conversation_context.sync_conversation_context(agent, sid)
        assert [item.content for item in messages] == ["Stable prefix", "Remember Cedar"]
        with session_history._ACCEPTED_HISTORY_LOCK:
            receipts = [item.receipt for item in session_history._ACCEPTED_HISTORY.values()
                        if item.prepared.session_id == sid]
        release.set()
        await asyncio.wait_for(asyncio.wrap_future(blocker), 5)
        for receipt in receipts:
            await asyncio.wait_for(asyncio.wrap_future(receipt), 5)
        prefix = list(messages)
        await conversation_context.sync_conversation_context(agent, sid)
        assert messages == prefix
        assert len(session_history.load_history_records(sid)) == 1
        # A fresh process has no accepted cache; the on-disk marker still deduplicates.
        with session_history._ACCEPTED_HISTORY_LOCK:
            for key in list(session_history._ACCEPTED_HISTORY):
                if session_history._ACCEPTED_HISTORY[key].prepared.session_id == sid:
                    del session_history._ACCEPTED_HISTORY[key]
        request.params["wait_for_persistence"] = True
        from jiuwenswarm.server.handlers.video_conversation import append_video_conversation_request
        assert (await append_video_conversation_request(request))["persisted"]
        assert len(session_history.load_history_records(sid)) == 1
    finally:
        release.set()
        await asyncio.wait_for(asyncio.wrap_future(blocker), 5)
        for receipt in receipts:
            await asyncio.wait_for(asyncio.wrap_future(receipt), 5)


@pytest.mark.asyncio
async def test_failed_write_keeps_session_order_when_retried(tmp_path, monkeypatch):
    import asyncio

    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(session_metadata, "_METADATA_CACHE", {})
    from uuid import uuid4

    sid = "retry-voice-" + uuid4().hex
    session_metadata.init_session_metadata(session_id=sid, channel_id="web", user_id="alice")
    original = session_history.commit_history_record
    fail = True

    def commit(prepared, **kwargs):
        if prepared.session_id == sid and fail:
            raise OSError("Storage unavailable")
        return original(prepared, **kwargs)

    monkeypatch.setattr(session_history, "commit_history_record", commit)

    def submit(event):
        append_video_conversation(SimpleNamespace(session_id=sid, user_id="alice", params={
            "event_id": event, "role": "user", "content": event, "timestamp": 1,
        }))
        return session_history.history_commit_receipt(sid, "video-duplex-" + event)

    first, second = submit("first"), submit("second")
    failures = await asyncio.gather(asyncio.wrap_future(first), asyncio.wrap_future(second), return_exceptions=True)
    assert all(isinstance(error, OSError) for error in failures)
    assert session_history.load_history_records(sid) == []
    assert [row["content"] for row in session_history.load_session_history_snapshot(sid)] == ["first", "second"]
    fail = False
    first, second = submit("first"), submit("second")
    await asyncio.gather(asyncio.wrap_future(first), asyncio.wrap_future(second))
    assert [row["content"] for row in session_history.load_history_records(sid)] == ["first", "second"]
