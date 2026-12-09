"""企业版团队直播：补写历史，取消时丢掉还没发出的帧。"""
from __future__ import annotations

import asyncio

import pytest

from jiuwenswarm.enterprise.team import session_live as live


def _records(monkeypatch):
    written: list[dict] = []

    def append_history_record(**kwargs):
        written.append(kwargs)

    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.session.session_history.append_history_record",
        append_history_record,
    )
    return written


def test_live_history_flushes_deltas_on_empty_final(monkeypatch):
    written = _records(monkeypatch)
    history = live._LiveHistory(session_id="web_1", channel_id="web")
    history.observe({"event_type": "chat.delta", "content": "你"})
    history.observe({"event_type": "chat.delta", "content": "好"})
    history.observe({"event_type": "chat.notice", "content": "已有通知"})
    history.observe({"event_type": "team.member", "event": {"type": "team.member.spawned"}})
    history.observe({"event_type": "team.task", "event": {"task_id": "t1"}})
    history.observe({"event_type": "chat.final", "content": ""})

    assert len(written) == 1
    assert written[0]["event_type"] == "chat.final"
    assert written[0]["content"] == "你好"
    assert written[0]["mode"] == "team"
    assert written[0]["role"] == "assistant"


def test_live_history_keeps_final_text_and_file(monkeypatch):
    written = _records(monkeypatch)
    history = live._LiveHistory(session_id="web_1", channel_id="web")
    history.observe({"event_type": "chat.delta", "content": "草稿"})
    history.observe({"event_type": "chat.final", "content": "定稿"})
    history.observe({
        "event_type": "chat.file",
        "content": "",
        "files": [{"name": "a.py"}],
    })
    history.observe({
        "event_type": "chat.tool_call",
        "content": "",
        "tool_call": {"name": "write"},
    })

    assert [item["event_type"] for item in written] == [
        "chat.final",
        "chat.file",
        "chat.tool_call",
    ]
    assert written[0]["content"] == "定稿"
    assert written[1]["extra"]["files"] == [{"name": "a.py"}]
    assert written[2]["extra"]["tool_call"] == {"name": "write"}


def test_live_history_tool_call_flushes_pending_text(monkeypatch):
    written = _records(monkeypatch)
    history = live._LiveHistory(session_id="web_1", channel_id=None)
    history.observe({"event_type": "chat.delta", "content": "先说"})
    history.observe({
        "event_type": "chat.ask_user_question",
        "content": "",
        "questions": [{"question": "继续吗"}],
    })

    assert [item["event_type"] for item in written] == [
        "chat.final",
        "chat.ask_user_question",
    ]
    assert written[0]["content"] == "先说"
    assert written[0]["channel_id"] == "default"


class _HoldQueue(asyncio.Queue):
    def __init__(self) -> None:
        super().__init__()
        self.hold = asyncio.Event()

    async def get(self):
        await self.hold.wait()
        return await super().get()


class _TeamManager:
    def has_stream_task(self, session_id: str) -> bool:
        return True

    def remove_waiter(self, session_id: str, request_id: str) -> None:
        return None


def test_drop_queued_does_not_publish(monkeypatch):
    published: list[object] = []
    monkeypatch.setattr(
        "jiuwenswarm.enterprise.team.push_fanout.publish",
        lambda wire: published.append(wire),
    )

    async def run() -> None:
        queue = _HoldQueue()
        queue.put_nowait({"event_type": "chat.delta", "content": "晚到"})
        task = asyncio.create_task(
            live._forward_session_live(_TeamManager(), "web_1", "web", queue, "rid")
        )
        live._lives["web_1"] = live._SessionLive(queue=queue, task=task)
        await asyncio.sleep(0)
        await live.stop_team_session_live("web_1", drop_queued=True)
        queue.hold.set()
        await task

    try:
        asyncio.run(run())
    finally:
        live._lives.pop("web_1", None)
    assert published == []
    assert "web_1" not in live._lives


def _member_event(kind, member, content="", *, rid=1, segment=""):
    event = {
        "event_type": kind,
        "role": "teammate",
        "member_name": member,
        "team_name": "test-team",
        "rid": rid,
        "content": content,
    }
    if segment:
        event["team_output_segment_id"] = segment
    return event


def test_live_history_member_boundary_does_not_split_another_members_path(monkeypatch):
    written = _records(monkeypatch)
    history = live._LiveHistory(session_id="web_1", channel_id="web")
    prefix = "File: `/home/app/.ji"
    suffix = "uwenswarm/profile/team-workspace/artifacts/day/outputs/test_2.txt`"
    history.observe(_member_event("chat.delta", "b", prefix))
    history.observe(_member_event("chat.delta", "a", "I will read the file."))
    history.observe(_member_event("chat.tool_call", "a"))
    history.observe(_member_event("chat.delta", "b", suffix))
    history.observe(_member_event("chat.final", "b"))

    finals = [item for item in written if item["event_type"] == "chat.final"]
    assert [item["content"] for item in finals] == ["I will read the file.", prefix + suffix]
    assert [item["extra"]["member_name"] for item in finals] == ["a", "b"]
    assert all(item["extra"]["role"] == "teammate" for item in finals)


def test_live_history_final_only_replaces_its_own_members_deltas(monkeypatch):
    written = _records(monkeypatch)
    history = live._LiveHistory(session_id="web_1", channel_id="web")
    history.observe(_member_event("chat.delta", "a", "A draft"))
    history.observe(_member_event("chat.delta", "b", "B result"))
    history.observe(_member_event("chat.final", "a", "A result"))
    history.observe(_member_event("chat.final", "b"))

    assert [item["content"] for item in written] == ["A result", "B result"]
    assert [item["extra"]["member_name"] for item in written] == ["a", "b"]


def test_live_history_output_segments_are_independent(monkeypatch):
    written = _records(monkeypatch)
    history = live._LiveHistory(session_id="web_1", channel_id="web")
    history.observe(_member_event("chat.delta", "b", "First result", segment="first"))
    history.observe(_member_event("chat.delta", "b", "Second draft", segment="second"))
    history.observe(_member_event("chat.final", "b", "Second result", segment="second"))
    history.observe(_member_event("chat.final", "b", segment="first"))

    assert [item["content"] for item in written] == ["Second result", "First result"]
    assert [item["extra"]["team_output_segment_id"] for item in written] == ["second", "first"]


def test_live_history_rounds_are_independent(monkeypatch):
    written = _records(monkeypatch)
    history = live._LiveHistory(session_id="web_1", channel_id="web")
    history.observe(_member_event("chat.delta", "b", "Round one", rid=1))
    history.observe(_member_event("chat.delta", "b", "Round two", rid=2))
    history.observe(_member_event("chat.final", "b", rid=2))
    history.observe(_member_event("chat.final", "b", rid=1))

    assert [item["content"] for item in written] == ["Round two", "Round one"]
    assert [item["extra"]["rid"] for item in written] == [2, 1]


def test_live_history_stream_end_flush_keeps_member_identity(monkeypatch):
    written = _records(monkeypatch)
    history = live._LiveHistory(session_id="web_1", channel_id="web")
    history.observe(_member_event("chat.delta", "a", "A result"))
    history.observe(_member_event("chat.delta", "b", "B result"))
    history.flush()
    history.flush()

    assert [item["content"] for item in written] == ["A result", "B result"]
    assert [item["extra"]["member_name"] for item in written] == ["a", "b"]


def test_live_history_untagged_boundary_does_not_flush_member_text(monkeypatch):
    written = _records(monkeypatch)
    history = live._LiveHistory(session_id="web_1", channel_id="web")
    history.observe(_member_event("chat.delta", "b", "B result"))
    history.observe({"event_type": "chat.ask_user_question", "questions": []})
    history.observe(_member_event("chat.final", "b"))

    assert [item["event_type"] for item in written] == ["chat.ask_user_question", "chat.final"]
    assert written[1]["content"] == "B result"


def test_session_live_forwarding_persists_interleaved_members_without_path_fragments(monkeypatch):
    written = _records(monkeypatch)
    published: list[dict] = []
    monkeypatch.setattr(
        "jiuwenswarm.enterprise.team.push_fanout.publish",
        lambda wire: published.append(wire),
    )
    prefix = "File: `/home/app/.ji"
    suffix = "uwenswarm/profile/team-workspace/artifacts/day/outputs/test_2.txt`"
    events = [
        _member_event("chat.delta", "b", prefix),
        _member_event("chat.delta", "a", "Reading the file."),
        _member_event("chat.tool_call", "a"),
        _member_event("chat.delta", "b", suffix),
        _member_event("chat.final", "b", prefix + suffix),
    ]

    async def run() -> None:
        queue = asyncio.Queue()
        for event in events:
            queue.put_nowait(event)
        queue.put_nowait(None)
        await live._forward_session_live(_TeamManager(), "web_1", "web", queue, "rid")

    asyncio.run(run())

    finals = [item for item in written if item["event_type"] == "chat.final"]
    assert [item["content"] for item in finals] == ["Reading the file.", prefix + suffix]
    assert [item["extra"]["member_name"] for item in finals] == ["a", "b"]
    assert len(published) == len(events)
    for wire, event in zip(published, events):
        assert wire["session_id"] == "web_1"
        assert wire["metadata"]["delivery_scope"] == "session_live"
        assert wire["metadata"]["fan_out_targets"] == [
            {"intent": "godview"},
            {"intent": "private", "member_names": [event["member_name"]], "speaker": event["member_name"]},
        ]


@pytest.mark.parametrize("role,member", [(" Teammate ", " b "), ("TEAMMATE", "b")])
def test_live_history_normalizes_speaker_identity_before_matching_final(monkeypatch, role, member):
    written = _records(monkeypatch)
    history = live._LiveHistory(session_id="web_1", channel_id="web")
    history.observe(_member_event("chat.delta", "b", "draft"))
    final = _member_event("chat.final", member, "complete")
    final["role"] = role
    history.observe(final)
    history.flush()
    assert [item["content"] for item in written] == ["complete"]


def test_live_history_normalizes_leader_role_before_ignoring_member_alias(monkeypatch):
    written = _records(monkeypatch)
    history = live._LiveHistory(session_id="web_1", channel_id="web")
    history.observe({"event_type": "chat.delta", "role": " Leader ", "member_name": "leader-alias", "rid": 1, "content": "draft"})
    history.observe({"event_type": "chat.final", "role": "leader", "rid": 1, "content": "complete"})
    history.flush()
    assert [item["content"] for item in written] == ["complete"]


def test_live_history_preserves_case_sensitive_member_names(monkeypatch):
    written = _records(monkeypatch)
    history = live._LiveHistory(session_id="web_1", channel_id="web")
    history.observe(_member_event("chat.delta", "b", "lowercase member"))
    history.observe(_member_event("chat.delta", "B", "uppercase member"))
    history.observe(_member_event("chat.final", "B"))
    history.observe(_member_event("chat.final", "b"))
    assert [item["content"] for item in written] == ["uppercase member", "lowercase member"]


@pytest.mark.parametrize("delta_fields,final_fields", [
    ({"output_phase_id": "team-leader-segment-first"}, {"team_output_segment_id": "first"}),
    ({"team_output_segment_id": "first"}, {"segment_id": "team-leader-segment-first"}),
    ({"output_phase_id": "first"}, {"segment_id": "first"}),
    ({"segment_id": "team-leader-segment-first"}, {"output_phase_id": "team-leader-segment-first"}),
    ({"team_output_segment_id": "first", "output_phase_id": "team-leader-segment-first"}, {"team_output_segment_id": "first", "segment_id": "team-leader-segment-first"}),
])
def test_live_history_matches_leader_segment_fields_without_consuming_another_segment(monkeypatch, delta_fields, final_fields):
    written = _records(monkeypatch)
    history = live._LiveHistory(session_id="web_1", channel_id="web")
    event = {"role": "leader", "rid": 1}
    history.observe({**event, "event_type": "chat.delta", "content": "first draft", **delta_fields})
    history.observe({**event, "event_type": "chat.delta", "content": "second result", "team_output_segment_id": "second"})
    history.observe({**event, "event_type": "chat.final", "content": "first complete", **final_fields})
    history.flush()
    assert [item["content"] for item in written] == ["first complete", "second result"]
