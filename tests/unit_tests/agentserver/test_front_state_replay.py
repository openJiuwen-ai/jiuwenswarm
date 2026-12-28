"""Front 自产帧回放窗口（M0 spec 缺口收口）。

覆盖三个契约面：
1. 窗口语义：有界、按会话隔离、保序（先入窗后发送）。
2. 投递失败不丢帧：_push_committed_state 发送失败后帧仍在窗口，
   replay_committed_state 按序补发。
3. 恢复查询统一回放：session.get_metadata 响应后对同会话回放窗口帧。
"""

import asyncio

import pytest

from jiuwenswarm.common.schema.agent import AgentResponse
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.server.execution_state import SessionStateProjection
from jiuwenswarm.server.front import router as front_router_module
from jiuwenswarm.server.front.admission import ExecutionAdmission
from jiuwenswarm.server.front.router import MethodRouter
from jiuwenswarm.server.front.state_replay import FrontStateReplay


class RecordingForwarder:
    """可编程失败的 forwarder 替身：捕获全部发送。"""

    def __init__(self, failures: int = 0) -> None:
        self.sent: list[dict] = []
        self._failures = failures

    async def send(self, payload, ws=None, send_lock=None) -> None:
        if self._failures > 0:
            self._failures -= 1
            raise RuntimeError("gateway websocket unavailable")
        self.sent.append(payload)


def _projection(session_id="s1", revision=4):
    return SessionStateProjection(
        session_id=session_id, revision=revision, is_processing=False,
        has_unfinished=False, execution_id="exec-1", state="succeeded", reason="",
    )


def _request(session_id="s1", method=ReqMethod.CHAT_CANCEL):
    return AgentRequest(
        request_id="req-1", channel_id="web", session_id=session_id,
        req_method=method, params={"session_id": session_id},
    )


@pytest.fixture
def isolated_sessions(tmp_path, monkeypatch):
    from jiuwenswarm.server.runtime.session import lifecycle

    sessions = tmp_path / "profile" / "agent" / "sessions"
    monkeypatch.setattr(lifecycle, "get_agent_sessions_dir", lambda: sessions)
    return sessions


def test_window_bounds_order_and_isolation():
    window = FrontStateReplay(window_limit=3)
    for index in range(5):
        window.record("s1", {"seq": index})
    window.record("s2", {"seq": "other"})
    frames = window.replay("s1")
    assert [frame["seq"] for frame in frames] == [2, 3, 4], "老帧淘汰、顺序保留"
    assert window.replay("s2") == [{"seq": "other"}], "会话间隔离"
    window.forget("s1")
    assert window.replay("s1") == []
    assert window.replay("missing") == []


def test_max_sessions_evicts_least_recently_used():
    window = FrontStateReplay(window_limit=3, max_sessions=2)
    window.record("s1", {"seq": 1})
    window.record("s2", {"seq": 2})
    window.record("s3", {"seq": 3})

    assert window.replay("s1") == []
    assert window.replay("s2") == [{"seq": 2}]
    assert window.replay("s3") == [{"seq": 3}]


def test_record_and_replay_refresh_session_recency():
    window = FrontStateReplay(window_limit=3, max_sessions=2)
    window.record("s1", {"seq": 1})
    window.record("s2", {"seq": 2})
    # Recording another frame on s1 refreshes its recency, so s2 is evicted next.
    window.record("s1", {"seq": 3})
    window.record("s3", {"seq": 4})

    assert window.replay("s2") == []
    assert window.replay("s1") == [{"seq": 1}, {"seq": 3}]
    assert window.replay("s3") == [{"seq": 4}]

    # Replaying s1 refreshes its recency, so s3 is evicted next.
    assert window.replay("s1") == [{"seq": 1}, {"seq": 3}]
    window.record("s4", {"seq": 5})

    assert window.replay("s3") == []
    assert window.replay("s1") == [{"seq": 1}, {"seq": 3}]
    assert window.replay("s4") == [{"seq": 5}]


def test_max_sessions_boundary_and_invalid_inputs():
    with pytest.raises(ValueError, match="max_sessions"):
        FrontStateReplay(max_sessions=0)
    with pytest.raises(ValueError, match="max_sessions"):
        FrontStateReplay(max_sessions=-1)

    window = FrontStateReplay(window_limit=2, max_sessions=1)
    window.record("s1", {"seq": 1})
    # Invalid session_id or non-dict wire must not evict existing sessions.
    window.record("", {"seq": 2})
    window.record("   ", {"seq": 3})
    window.record("s2", "not-a-dict")  # type: ignore[arg-type]
    assert window.replay("s1") == [{"seq": 1}]

    window.record("s2", {"seq": 4})
    assert window.replay("s1") == []
    assert window.replay("s2") == [{"seq": 4}]


def test_forget_frees_slot_before_eviction():
    window = FrontStateReplay(window_limit=2, max_sessions=2)
    window.record("s1", {"seq": 1})
    window.record("s2", {"seq": 2})
    window.forget("s1")
    window.record("s3", {"seq": 3})

    assert window.replay("s1") == []
    assert window.replay("s2") == [{"seq": 2}]
    assert window.replay("s3") == [{"seq": 3}]


def test_push_failure_keeps_frame_and_replay_delivers(isolated_sessions):
    forwarder = RecordingForwarder(failures=1)
    admission = ExecutionAdmission(readiness=object(), forwarder=forwarder)
    lock = asyncio.Lock()
    ws = object()

    asyncio.run(admission._push_committed_state(
        ws, _request(), lock, _projection(revision=4),
    ))
    assert forwarder.sent == [], "投递失败时客户端未收到帧"

    delivered = asyncio.run(admission.replay_committed_state(ws, lock, "s1"))
    assert delivered == 1
    assert len(forwarder.sent) == 1
    wire = forwarder.sent[0]
    delta = wire["body"]["delta"]
    assert delta["event_type"] == "chat.processing_status"
    assert delta["request_id"] == "req-1"
    assert delta["runtime_state_revision"] == 4
    assert delta["is_processing"] is False
    assert wire["session_id"] == "s1"
    assert wire["request_id"] == "req-1"


def test_successful_push_also_records_for_later_replay(isolated_sessions):
    forwarder = RecordingForwarder()
    admission = ExecutionAdmission(readiness=object(), forwarder=forwarder)
    lock = asyncio.Lock()
    ws = object()
    asyncio.run(admission._push_committed_state(
        ws, _request(), lock, _projection(revision=1),
    ))
    assert len(forwarder.sent) == 1
    # 同一帧仍在窗口内：重连后的恢复查询会再次回放，客户端单调门幂等。
    assert len(admission._state_replay.replay("s1")) == 1


def test_metadata_dispatch_replays_window_after_response(isolated_sessions, monkeypatch):
    # 先落持久终态投影：快照确定（非 recovery_pending）才触发回放。
    from jiuwenswarm.server.execution_state import SessionExecutionStateStore

    store = SessionExecutionStateStore()
    projection = store.apply(
        session_id="s1", execution_id="exec-1", request_id="req-1",
        owner_instance="front", state="succeeded",
    )
    forwarder = RecordingForwarder(failures=1)
    admission = ExecutionAdmission(readiness=object(), forwarder=forwarder)
    lock = asyncio.Lock()
    ws = object()
    # 受理 busy 推送失败（模拟推送期间网关断连）——帧留在窗口。
    asyncio.run(admission._push_committed_state(
        ws, _request(), lock, projection,
    ))

    async def stub_session(request):
        return AgentResponse(
            request_id=request.request_id, channel_id=request.channel_id,
            ok=True, payload={"session_id": request.session_id},
            metadata=request.metadata,
        )

    monkeypatch.setattr(front_router_module, "_HANDLE_SESSION", stub_session)
    # 共享同一 forwarder：响应与回放帧都经过它（failures 已被受理推送耗尽）。
    router = MethodRouter(readiness=object(), admission=admission, forwarder=forwarder)
    lock = asyncio.Lock()
    metadata_request = AgentRequest(
        request_id="req-meta", channel_id="web", session_id="s1",
        req_method=ReqMethod.SESSION_GET_METADATA, params={"session_id": "s1"},
    )

    asyncio.run(router._dispatch_control(ws, metadata_request, lock))

    assert len(forwarder.sent) == 2, "先 metadata 响应，后窗口回放"
    response_wire, replay_wire = forwarder.sent
    assert replay_wire["body"]["event_type"] == "chat.processing_status"
    assert replay_wire["body"]["delta"]["runtime_state_revision"] == projection.revision
    assert replay_wire["session_id"] == "s1"
    # 响应本身不是状态帧（响应 res 与状态推送帧形状不同）
    assert response_wire is not replay_wire


def test_metadata_recovery_pending_skips_replay(isolated_sessions, monkeypatch):
    # recovery_pending 快照语义是「当前状态不可信」：此时不得回放旧状态帧。
    forwarder = RecordingForwarder()
    admission = ExecutionAdmission(readiness=object(), forwarder=forwarder)
    admission._state_replay.record("pending-session", {"stale": "frame"})

    async def stub_session(request):
        return AgentResponse(
            request_id=request.request_id, channel_id=request.channel_id,
            ok=True, payload={"session_id": request.session_id},
            metadata=request.metadata,
        )

    monkeypatch.setattr(front_router_module, "_HANDLE_SESSION", stub_session)
    router = MethodRouter(readiness=object(), admission=admission, forwarder=forwarder)
    lock = asyncio.Lock()
    metadata_request = AgentRequest(
        request_id="req-meta", channel_id="web", session_id="pending-session",
        req_method=ReqMethod.SESSION_GET_METADATA, params={"session_id": "pending-session"},
    )

    asyncio.run(router._dispatch_control(object(), metadata_request, lock))
    assert len(forwarder.sent) == 1, "恢复未决期只发快照响应，不回放窗口帧"
    assert forwarder.sent[0] == {"stale": "frame"} or "body" in forwarder.sent[0]


def test_metadata_dispatch_without_window_sends_response_only(isolated_sessions, monkeypatch):
    forwarder = RecordingForwarder()
    admission = ExecutionAdmission(readiness=object(), forwarder=forwarder)

    async def stub_session(request):
        return AgentResponse(
            request_id=request.request_id, channel_id=request.channel_id,
            ok=True, payload={"session_id": request.session_id},
            metadata=request.metadata,
        )

    monkeypatch.setattr(front_router_module, "_HANDLE_SESSION", stub_session)
    router = MethodRouter(readiness=object(), admission=admission, forwarder=forwarder)
    lock = asyncio.Lock()
    metadata_request = AgentRequest(
        request_id="req-meta", channel_id="web", session_id="empty-session",
        req_method=ReqMethod.SESSION_GET_METADATA, params={"session_id": "empty-session"},
    )

    asyncio.run(router._dispatch_control(ws := object(), metadata_request, lock))
    assert len(forwarder.sent) == 1, "空窗口只发响应本身，不追加回放帧"


def test_metadata_from_internal_channel_does_not_replay(isolated_sessions, monkeypatch):
    """Gateway 侧例行读取会话元数据不是恢复查询，不得触发窗口回放。

    非 web 入站轮次每轮都会读一次会话模型（登录提示判定），channel_id 为
    ``gateway``。若这类读取也回放，该会话窗口内已结束 request 的状态帧会被
    反复重推给渠道，追加型 IM 渠道每个状态帧渲染成一条消息，表现为重复气泡。
    """
    forwarder = RecordingForwarder()
    admission = ExecutionAdmission(readiness=object(), forwarder=forwarder)
    admission._state_replay.record("s1", {"body": {"event_type": "chat.processing_status"}})

    async def stub_session(request):
        return AgentResponse(
            request_id=request.request_id, channel_id=request.channel_id,
            ok=True, payload={"session_id": request.session_id},
            metadata=request.metadata,
        )

    monkeypatch.setattr(front_router_module, "_HANDLE_SESSION", stub_session)
    router = MethodRouter(readiness=object(), admission=admission, forwarder=forwarder)
    lock = asyncio.Lock()

    for channel_id in ("gateway", "video_tool", "tui"):
        forwarder.sent.clear()
        metadata_request = AgentRequest(
            request_id=f"req-meta-{channel_id}", channel_id=channel_id, session_id="s1",
            req_method=ReqMethod.SESSION_GET_METADATA, params={"session_id": "s1"},
        )
        asyncio.run(router._dispatch_control(object(), metadata_request, lock))
        assert len(forwarder.sent) == 1, f"{channel_id} 只应收到响应，不回放窗口帧"

    # 窗口本身不受影响：web 的恢复查询仍能取到同一帧。
    assert admission._state_replay.replay("s1")


def test_metadata_response_includes_team_recovery_snapshot(isolated_sessions, monkeypatch):
    """session.get_metadata 应在 runtime 中透传持久化团队恢复态，普通会话则不附带。"""
    from jiuwenswarm.server.runtime import team_recovery

    forwarder = RecordingForwarder()
    admission = ExecutionAdmission(readiness=object(), forwarder=forwarder)

    async def stub_session(request):
        return AgentResponse(
            request_id=request.request_id, channel_id=request.channel_id,
            ok=True, payload={"session_id": request.session_id},
            metadata=request.metadata,
        )

    monkeypatch.setattr(front_router_module, "_HANDLE_SESSION", stub_session)
    router = MethodRouter(readiness=object(), admission=admission, forwarder=forwarder)
    lock = asyncio.Lock()

    # 普通会话没有 team_recovery 记录，不增加冗余字段。
    plain_req = AgentRequest(
        request_id="req-plain", channel_id="web", session_id="plain-session",
        req_method=ReqMethod.SESSION_GET_METADATA, params={"session_id": "plain-session"},
    )
    asyncio.run(router._dispatch_control(object(), plain_req, lock))
    assert "team_recovery" not in forwarder.sent[-1]["body"]["result"]["runtime"]

    # 团队会话存在持久化恢复记录时，runtime.team_recovery 原样透出。
    monkeypatch.setattr(
        team_recovery,
        "snapshot",
        lambda sid: {"state": "running", "attempts": 1} if sid == "team-session" else {},
    )
    team_req = AgentRequest(
        request_id="req-team", channel_id="web", session_id="team-session",
        req_method=ReqMethod.SESSION_GET_METADATA, params={"session_id": "team-session"},
    )
    asyncio.run(router._dispatch_control(object(), team_req, lock))
    assert forwarder.sent[-1]["body"]["result"]["runtime"]["team_recovery"] == {
        "state": "running",
        "attempts": 1,
    }


def test_metadata_response_tolerates_team_recovery_read_failure(isolated_sessions, monkeypatch):
    """读取团队恢复态失败时不得影响 session.get_metadata 正常返回。"""
    from jiuwenswarm.server.runtime import team_recovery

    forwarder = RecordingForwarder()
    admission = ExecutionAdmission(readiness=object(), forwarder=forwarder)

    async def stub_session(request):
        return AgentResponse(
            request_id=request.request_id, channel_id=request.channel_id,
            ok=True, payload={"session_id": request.session_id},
            metadata=request.metadata,
        )

    def broken_snapshot(_session_id):
        raise OSError("disk unavailable")

    monkeypatch.setattr(front_router_module, "_HANDLE_SESSION", stub_session)
    monkeypatch.setattr(team_recovery, "snapshot", broken_snapshot)
    router = MethodRouter(readiness=object(), admission=admission, forwarder=forwarder)
    lock = asyncio.Lock()

    req = AgentRequest(
        request_id="req-err", channel_id="web", session_id="team-err-session",
        req_method=ReqMethod.SESSION_GET_METADATA, params={"session_id": "team-err-session"},
    )
    asyncio.run(router._dispatch_control(object(), req, lock))
    assert forwarder.sent[-1]["status"] == "succeeded"
    assert "team_recovery" not in forwarder.sent[-1]["body"]["result"]["runtime"]
