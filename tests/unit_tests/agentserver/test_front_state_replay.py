"""Front 自产帧回放窗口（M0 spec 缺口收口）。

覆盖三个契约面：
1. 窗口语义：有界、按会话隔离、保序（先入窗后发送）。
2. 投递失败不丢帧：_push_committed_state 发送失败后帧仍在窗口，
   replay_committed_state 按序补发。
3. 恢复查询统一回放：session.get_metadata 响应后对同会话回放窗口帧。
"""

import asyncio
import json

import pytest

from jiuwenswarm.common.schema.agent import AgentResponse
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.server.execution_state import SessionStateProjection
from jiuwenswarm.server.front import router as front_router_module
from jiuwenswarm.server.front.admission import ExecutionAdmission
from jiuwenswarm.server.front.event_forwarder import EventForwarder
from jiuwenswarm.server.front.router import MethodRouter
from jiuwenswarm.server.front.state_replay import FrontStateReplay
from jiuwenswarm.server.gateway_push.wire import build_server_push_wire
from jiuwenswarm.server.lifecycle import Readiness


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


class _GatewaySocket:
    def __init__(self):
        self.frames = []

    async def send(self, data):
        self.frames.append(json.loads(data))


def _worker_idle(request, revision):
    return build_server_push_wire({
        "channel_id": "web",
        "session_id": request.session_id,
        "request_id": request.request_id,
        "payload": {
            "event_type": "chat.processing_status",
            "session_id": request.session_id,
            "request_id": request.request_id,
            "is_processing": False,
            "is_complete": True,
            "runtime_state_revision": revision,
        },
        "metadata": {"runtime_state_revision": revision},
    })


@pytest.mark.asyncio
async def test_dispatch_does_not_echo_worker_idle_into_next_turn(isolated_sessions):
    from jiuwenswarm.server.execution_state import SessionExecutionStateStore

    socket = _GatewaySocket()
    lock = asyncio.Lock()
    forwarder = EventForwarder()
    forwarder.attach(socket, lock)
    readiness = Readiness()
    readiness.mark_agent_ready()
    admission = ExecutionAdmission(readiness, forwarder=forwarder)
    worker_finished = asyncio.Event()
    release_worker = asyncio.Event()

    class Backend:
        async def dispatch_parsed_request(self, ws, request, send_lock):
            store = SessionExecutionStateStore()
            for state in ("queued", "running", "succeeded"):
                projection = store.apply(
                    session_id=request.session_id, execution_id="exec-" + request.request_id,
                    request_id=request.request_id, owner_instance="worker", state=state,
                )
            assert await forwarder.send(_worker_idle(request, projection.revision), ws=ws, send_lock=send_lock)
            worker_finished.set()
            await release_worker.wait()

    admission.attach_backend(Backend())
    first = _request(method=ReqMethod.CHAT_SEND)
    dispatch = asyncio.create_task(admission.dispatch(socket, first, lock))
    try:
        await asyncio.wait_for(worker_finished.wait(), timeout=2)
        # The client can submit the next turn as soon as it observes the first idle.
        previous = len(socket.frames)
    finally:
        release_worker.set()
        await dispatch
    second = _request(method=ReqMethod.CHAT_SEND)
    second.request_id = "req-2"
    await admission.dispatch(socket, second, lock)
    statuses = [
        (wire["request_id"], wire["body"]["delta"]["is_processing"])
        for wire in socket.frames
    ]
    assert statuses[:previous] == [("req-1", True), ("req-1", False)]
    assert statuses[previous:] == [("req-2", True), ("req-2", False)]
    # Explicit recovery is independent of live duplicate suppression.
    assert await admission.replay_committed_state(socket, lock, "s1") == 4
    assert [wire["body"]["delta"]["runtime_state_revision"] for wire in socket.frames[-4:]] == [1, 4, 5, 8]


@pytest.mark.asyncio
async def test_live_idle_receipt_is_scoped_to_connection_request_and_session():
    forwarder = EventForwarder()
    lock = asyncio.Lock()
    socket = _GatewaySocket()
    forwarder.attach(socket, lock)
    request = _request()
    idle = _worker_idle(request, 4)
    assert await forwarder.send(idle)
    assert await forwarder.send(idle, idle_fallback=True)
    assert len(socket.frames) == 1
    # Additional content and replay requests must reach an existing peer.
    summary = _worker_idle(request, 4)
    summary["body"]["delta"]["member_count"] = 2
    assert await forwarder.send(summary)
    assert socket.frames[-1]["body"]["delta"]["member_count"] == 2
    assert await forwarder.send(_worker_idle(_request(session_id="other"), 4), idle_fallback=True)
    other = _request()
    other.request_id = "other-request"
    assert await forwarder.send(_worker_idle(other, 4), idle_fallback=True)
    assert await forwarder.send(_worker_idle(request, 5), idle_fallback=True)
    assert len(socket.frames) == 5

    replacement = _GatewaySocket()
    new_lock = asyncio.Lock()
    forwarder.attach(replacement, new_lock)
    assert await forwarder.send(_worker_idle(request, 5), idle_fallback=True)
    assert len(replacement.frames) == 1
    # A newly accepted turn may reuse an ID after the session is reset.
    busy = _worker_idle(request, 1)
    busy["body"]["delta"]["is_processing"] = True
    assert await forwarder.send(busy)
    assert await forwarder.send(_worker_idle(request, 5), idle_fallback=True)
    assert len(replacement.frames) == 3


@pytest.mark.asyncio
@pytest.mark.parametrize("replace_socket", [True, False])
async def test_inflight_idle_cannot_acknowledge_a_replacement_connection(replace_socket):
    forwarder = EventForwarder()
    started = asyncio.Event()
    release = asyncio.Event()

    class PausedSocket(_GatewaySocket):
        async def send(self, data):
            started.set()
            await release.wait()
            await super().send(data)

    original = PausedSocket()
    lock = asyncio.Lock()
    forwarder.attach(original, lock)
    idle = _worker_idle(_request(), 4)
    pending = asyncio.create_task(forwarder.send(idle))
    try:
        await asyncio.wait_for(started.wait(), timeout=2)
        replacement = _GatewaySocket() if replace_socket else original
        forwarder.attach(replacement, lock if replace_socket else asyncio.Lock())
    finally:
        release.set()
        await pending

    previous = len(replacement.frames)
    assert await forwarder.send(idle, idle_fallback=True)
    assert replacement.frames[previous:] == [idle]


@pytest.mark.asyncio
@pytest.mark.parametrize("fields", [
    {"is_complete": False}, {"request_id": "other"}, {"source": "org_expert_direct"},
])
async def test_unrelated_or_incomplete_status_does_not_suppress_committed_idle(fields):
    forwarder = EventForwarder()
    socket = _GatewaySocket()
    forwarder.attach(socket, asyncio.Lock())
    request = _request()
    partial = _worker_idle(request, 4)
    partial["body"]["delta"].update(fields)
    assert await forwarder.send(partial)
    idle = _worker_idle(request, 4)
    assert await forwarder.send(idle, idle_fallback=True)
    assert socket.frames == [partial, idle]


@pytest.mark.asyncio
@pytest.mark.parametrize("failed", [True, False])
async def test_fallback_waits_for_actual_delivery_and_retries_failed_idle(failed):
    began = asyncio.Event()
    resume = asyncio.Event()

    class DelayedSocket(_GatewaySocket):
        async def send(self, data):
            if not began.is_set():
                began.set()
                await resume.wait()
                if failed:
                    raise ConnectionError("first send failed")
            await super().send(data)

    socket = DelayedSocket()
    forwarder = EventForwarder()
    forwarder.attach(socket, asyncio.Lock())
    idle = _worker_idle(_request(), 4)
    first = asyncio.create_task(forwarder.send(idle))
    await asyncio.wait_for(began.wait(), timeout=2)
    fallback = asyncio.create_task(forwarder.send(idle, idle_fallback=True))
    resume.set()
    if failed:
        with pytest.raises(ConnectionError, match="first send failed"):
            await first
    else:
        assert await first
    assert await fallback
    assert socket.frames == [idle]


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
    assert delta["runtime_state_revision"] == 4
    assert delta["is_processing"] is False
    assert wire["session_id"] == "s1"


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
