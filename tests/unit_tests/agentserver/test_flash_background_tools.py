# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Exercise negotiated WS ownership, out-of-turn controls, and interrupt/replay semantics."""

from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from jiuwenswarm.common.e2a.wire_codec import parse_agent_server_wire_chunk
from jiuwenswarm.common.schema.agent import AgentRequest, AgentResponseChunk
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.server.handlers import _shared
from jiuwenswarm.server.handlers import background_tools as controls
from jiuwenswarm.server.runtime.agent_adapter.background_tools import (
    FlashBackgroundHost,
    bind_background_transport,
)
from jiuwenswarm.server.runtime.agent_adapter.interface import JiuWenSwarm
from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
    JiuWenSwarmDeepAdapter,
)
from jiuwenswarm.server.runtime.agent_adapter.interface_flash import (
    JiuwenSwarmFlashAdapter,
)
from jiuwenswarm.server.runtime.session.session_history import (
    append_history_record,
    load_history_records,
)
from jiuwenswarm.server.transports.push_registry import (
    get_push_registry,
    make_ws_push_subscriber_id,
)


class SDK:
    def __init__(self):
        self.rows = [{"task_id": "bg_" + "a" * 32, "status": "running"}]
        self.leases = []

    def has_background_work(self):
        return bool(self.rows)

    def list_background_tasks(self):
        return self.rows

    async def cancel_background_task(self, task_id):
        if self.rows and task_id == self.rows[0]["task_id"]:
            self.rows.clear()
            return "cancelled"
        return "not_found"

    def set_background_turn_wakeup_callback(self, callback, *, require_request_id=False, require_tool_admission=False):
        self.wake = callback
        self.explicit = require_request_id

    def set_background_task_state_callback(self, callback):
        self.changed = callback

    def set_background_output_dir_resolver(self, callback):
        self.root = callback

    async def attach_output(self, *, background_request_id):
        self.leases.append(background_request_id)
        return object()


@pytest.fixture
async def bound(tmp_path, monkeypatch):
    ws = object()
    sink = SimpleNamespace(
        send_wire=AsyncMock(return_value=True),
        send_chunk=AsyncMock(return_value=True),
        send_unary=AsyncMock(return_value=True),
    )
    reg = get_push_registry()
    key = make_ws_push_subscriber_id(ws)
    request = AgentRequest(
        request_id="A",
        session_id="bg-session",
        thread_id="thread1",
        channel_id="officeclaw",
        agent_id="agent",
        chat_id="chat",
        req_method=ReqMethod.CHAT_SEND,
        is_stream=True,
        params={
            "mode": "flash",
            "query": "human",
            "background_tool_host": str(uuid4()),
            "interactive_ask": True,
            "tool_visibility_profile": "pptx_translation",
        },
    )
    sdk = SDK()
    adapter = SimpleNamespace(
        background_sdk=sdk,
        is_session_active=lambda _: False,
        is_deep_agent_executing_for_session=lambda _: False,
        has_pending_interaction=lambda: False,
    )
    ctx = SimpleNamespace(
        request=request,
        connection_id=str(id(ws)),
        channel_id=request.channel_id,
        sink=sink,
    )
    reg.register(key, sink)
    monkeypatch.setattr(_shared, "_sessions_dir_for_request", lambda _: tmp_path)
    with bind_background_transport(ctx):
        await FlashBackgroundHost.bind(adapter, request)
    host = adapter.background_host
    owner = SimpleNamespace(
        background_host_for_session=lambda s: host if s == request.session_id else None,
        append_session_history_record=lambda request, **kwargs: append_history_record(**kwargs),
        cleanup_session_runtime=AsyncMock(),
    )
    manager = SimpleNamespace(iter_jiuwenswarm_instances=lambda: [owner])
    pool = SimpleNamespace(
        get_cached_agent_manager=AsyncMock(return_value=manager),
        resolve_control_rpc_tenant=lambda r, a, s: (a, s),
    )
    ctx.services = SimpleNamespace(tenant_pool=lambda: pool)
    try:
        yield ctx, host, owner
    finally:
        await host.close()
        reg.unregister(key)


async def control(ctx, method, **params):
    request = replace(ctx.request, req_method=method, params={**ctx.request.params, **params})
    call = SimpleNamespace(**{**vars(ctx), "request": request, "params": request.params})
    await controls.handle_background_tools(call)
    return ctx.sink.send_unary.await_args.args[0]


@pytest.mark.asyncio
async def test_scoped_control_sender_and_pinning(bound):
    ctx, host, _ = bound
    sdk = host.sdk
    assert sdk.explicit and host.pinned
    wire = ctx.sink.send_wire.await_args.args[0]
    assert parse_agent_server_wire_chunk(wire).payload["status"] == "bound"
    assert wire["session_id"] == ctx.request.session_id
    assert (await control(ctx, ReqMethod.BACKGROUND_TASK_LIST)).payload["tasks"] == sdk.rows
    assert not (await control(ctx, ReqMethod.BACKGROUND_TASK_LIST, background_tool_host=str(uuid4()))).ok
    assert not (await control(ctx, ReqMethod.BACKGROUND_TASK_LIST, session_id="foreign")).ok
    assert not (
        await control(
            ctx,
            ReqMethod.BACKGROUND_TASK_CANCEL,
            host_id="stale",
            task_id=sdk.rows[0]["task_id"],
        )
    ).ok
    assert not host.matches(replace(ctx.request, thread_id="other"))
    manager = object.__new__(JiuWenSwarm)
    root = object.__new__(JiuwenSwarmFlashAdapter)
    child = object.__new__(JiuwenSwarmFlashAdapter)
    child._is_session_scoped_adapter, child.background_host = True, host
    root._is_session_scoped_adapter, root._session_adapters = False, {"session": child}
    manager._adapter, manager._session_manager = (
        root,
        SimpleNamespace(has_active_tasks=lambda: False),
    )
    assert manager.is_working()
    assert (
        await control(
            ctx,
            ReqMethod.BACKGROUND_TASK_CANCEL,
            host_id=host.epoch,
            task_id=sdk.rows[0]["task_id"],
        )
    ).payload["status"] == "cancelled"
    assert not manager.is_working()

    host.remember_in_turn("B", {"background_task_ids": ["first"], "notifications": [{"task_id": "first"}]})
    assert manager.is_working()
    assert (await control(ctx, ReqMethod.BACKGROUND_TASK_LIST)).payload["committed_notices"][0]["request_id"] == "B"
    assert not host.acknowledge_in_turn("A", ["first"])
    reply = await control(
        ctx, ReqMethod.BACKGROUND_TURN_ACK, host_id=host.epoch, turn_request_id="B", background_task_ids=["first"]
    )
    assert reply.payload["acknowledged"] and not manager.is_working()


@pytest.mark.asyncio
async def test_only_absent_host_allows_idempotent_cleanup(bound):
    ctx, host, owner = bound
    wrong = str(uuid4())
    mismatch = await control(ctx, ReqMethod.BACKGROUND_TASK_LIST, background_tool_host=wrong)
    assert mismatch.payload == {"code": "background_host_unavailable"}
    assert not (await control(ctx, ReqMethod.BACKGROUND_SESSION_END, host_id="stale")).ok
    assert host.pinned
    owner.background_host_for_session = lambda sid: None
    assert (await control(ctx, ReqMethod.BACKGROUND_TASK_LIST)).payload["absent"] is True
    assert (await control(ctx, ReqMethod.BACKGROUND_SESSION_END)).payload == {"terminated": True}
    assert not (await control(ctx, ReqMethod.BACKGROUND_SESSION_END, background_tool_host="invalid")).ok
    owner.cleanup_session_runtime.assert_not_awaited()


@pytest.mark.asyncio
async def test_pause_resume_and_offline_replay_keep_original_turn(bound):
    ctx, host, owner = bound
    host.wakeup(ctx.request.session_id)
    rid = host.candidate
    request = replace(ctx.request, req_method=ReqMethod.BACKGROUND_TURN_ATTACH, request_id=rid)
    events = []

    async def send(payload, complete):
        events.append((payload.copy(), complete))
        return False  # the facade must still drain after losing its WS

    def chunk(req, event, **data):
        return AgentResponseChunk(req.request_id, req.channel_id, {"event_type": event, **data})

    async def paused(req):
        assert await host.claim_reader(req.request_id)
        assert req.params["interactive_ask"] and req.params["tool_visibility_profile"] == "pptx_translation"
        assert req.params["log_as_user"] is False and "query" not in req.params
        yield chunk(
            req,
            "chat.background_tool_notification",
            id="source-A",
            content="background job completed",
            notifications=[{"task_id": "job-A"}],
        )
        yield chunk(
            req,
            "chat.ask_user_question",
            source="ask_user_interrupt",
            request_id="approval-card",
        )
        assert host.owns_resume(resume)
        yield chunk(req, "chat.invocation_paused", awaiting_user_input=True)

    owner.process_message_stream = paused
    resume = replace(
        ctx.request,
        request_id="wire-answer",
        params={
            **ctx.request.params,
            "invocation_id": rid,
            "source": "ask_user_interrupt",
            "request_id": "approval-card",
            "answers": [{"answer": "yes"}],
        },
    )
    await host.attach(owner, request, send)
    assert host.paused and not host.acknowledge(rid) and host.completed is None
    await host.attach(owner, request, send)
    assert [item[0]["event_type"] for item in events[-2:]] == ["chat.ask_user_question", "background_turn.paused"]
    assert host.sdk.leases == [rid]
    assert host.owns_resume(resume) and not host.owns_resume(replace(resume, session_id="other"))

    async def resumed():
        yield chunk(
            resume,
            "chat.background_tool_notification",
            notifications=[{"task_id": "job-A"}, {"task_id": "job-B"}],
        )
        yield chunk(resume, "chat.final", content="foreign", stream_source_id="sub")
        yield chunk(resume, "chat.final", content="after approval")

    assert len([item async for item in host.observe_resume(resume, resumed())]) == 3
    assert host.completed["content"] == "after approval"
    write = owner.append_session_history_record

    def unavailable(**kwargs):
        raise OSError("isolated store outage")

    owner.append_session_history_record = unavailable
    await host.attach(owner, request, send)
    assert events[-1][0]["event_type"] == "background_turn.deferred" and not host.acknowledge(rid)
    owner.append_session_history_record = write
    await host.attach(owner, request, send)
    assert events[-1][0]["notifications"] == [{"task_id": "job-A"}, {"task_id": "job-B"}] and events[-1][1]
    assert host.sdk.leases == [rid] and host.acknowledge(rid) and not host.acknowledge(rid)
    rows = load_history_records(ctx.request.session_id, str(host.history_root))
    assert [(row["id"], row["background_turn_id"]) for row in rows] == [
        ("source-A", rid),
        ("wire-answer:assistant", rid),
    ]


@pytest.mark.asyncio
async def test_output_path_and_legacy_sdk(bound, tmp_path):
    ctx, host, _ = bound
    root = host.output_root(ctx.request.session_id)
    logical = ".outputs/bg_tasks/bg_" + "a" * 32 + ".output"
    target = root / logical
    target.parent.mkdir(parents=True)
    target.write_text("only here")
    assert host.resolve_read(logical, ctx.request.session_id) == str(target)
    for value, sid in [
        (logical, "foreign"),
        ("x/../" + logical, ctx.request.session_id),
        (str(target).upper(), ctx.request.session_id),
    ]:
        with pytest.raises(ValueError):
            host.resolve_read(value, sid)
    symlink = target.with_name("bg_" + "b" * 32 + ".output")
    symlink.symlink_to(target)
    with pytest.raises(ValueError):
        host.resolve_read(str(symlink.relative_to(root)), ctx.request.session_id)
    legacy = SimpleNamespace(background_sdk=SimpleNamespace())
    with bind_background_transport(ctx):
        await FlashBackgroundHost.bind(legacy, ctx.request)
    assert not hasattr(legacy, "background_host")
    from jiuwenswarm.agents.harness.flash.tools.flash_bash_tool import FlashBashTool

    bash = object.__new__(FlashBashTool)
    bash.background_unsupported = lambda: legacy.background_sdk.flash_background_unsupported
    command = {"command": "echo example", "run_in_background": True, "environment": {"TEST": "1"}}
    assert not (await bash.invoke(command)).success
    assert [out.success async for out in bash.stream(command)] == [False]


@pytest.mark.asyncio
async def test_flash_stream_entry_negotiates_before_its_first_tool(bound, monkeypatch):
    ctx, _, _ = bound
    child = JiuwenSwarmFlashAdapter()
    child._is_session_scoped_adapter = True
    child._instance = SDK()

    async def first_turn(self, request, inputs):
        assert self.background_host.sdk is self._instance and self._instance.explicit
        yield AgentResponseChunk(request.request_id, request.channel_id)

    monkeypatch.setattr(JiuWenSwarmDeepAdapter, "process_message_stream_impl", first_turn)
    with bind_background_transport(ctx):
        assert len([c async for c in child.process_message_stream_impl(ctx.request, {})]) == 1
    await child.background_host.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("root_final", [False, True])
async def test_only_root_termination_can_ack_background_delivery(bound, root_final):
    ctx, host, owner = bound
    rid = "bgturn_" + "b" * 32
    host.candidate = host.attached_id = rid
    request = replace(ctx.request, request_id=rid)
    frames = []

    async def stream(req):
        for payload in [
            {"event_type": "chat.background_tool_notification", "id": "job", "content": "completed",
             "notifications": [{"task_id": "job"}]},
            {"event_type": "chat.error", "stream_source_id": "child", "error": "child failed"},
        ]:
            yield AgentResponseChunk(req.request_id, req.channel_id, payload)
        if root_final:
            yield AgentResponseChunk(req.request_id, req.channel_id, {"event_type": "chat.final", "content": "root"})

    async def send(frame, complete):
        frames.append(frame)
        return True

    owner.process_message_stream = stream
    await host._drain(owner, request, send)
    assert host.acknowledge(rid) is root_final
    if root_final:
        assert frames[-1]["content"] == "root" and frames[-1]["error"] is None
    else:
        assert frames[-1]["started"] and host.pinned


@pytest.mark.asyncio
async def test_target_session_cleanup_is_independent_of_callers_channel(bound, tmp_path):
    ctx, host, owner = bound
    ctx.channel_id = "web"
    host.adapter.stop_interaction = AsyncMock()
    await controls.terminate_background_owner(ctx, host.session_id, tmp_path / "other-tenant")
    host.adapter.stop_interaction.assert_not_awaited()
    await controls.terminate_background_owner(ctx, host.session_id, host.sessions_root)
    host.adapter.stop_interaction.assert_awaited_once()
    owner.cleanup_session_runtime.assert_awaited_once_with(host.session_id)


@pytest.mark.asyncio
async def test_partial_notice_does_not_break_resume_sources(bound):
    _, host, _ = bound
    host.notices = [{"task_id": "old"}, {"task_id": "new", "origin_request_id": "A", "tool_call_id": "bash"}]
    assert host.resume_sources()[2] == (("new", "A", "bash", None),)


@pytest.mark.asyncio
async def test_shutdown_skips_missing_manager_and_continues_after_enumeration_error():
    from jiuwenswarm.server.agent_ws_server import AgentWebSocketServer

    class BrokenManager:
        def iter_jiuwenswarm_instances(self):
            raise RuntimeError("shutting down")

    stop = AsyncMock()
    valid = SimpleNamespace(iter_jiuwenswarm_instances=lambda: [SimpleNamespace(stop_background_sessions=stop)])
    server = SimpleNamespace(_agent_manager=None, _tenant_pool=lambda: SimpleNamespace(
        iter_agent_managers_nowait=lambda: [BrokenManager(), valid]
    ))
    await AgentWebSocketServer._stop_background_sessions(server)
    stop.assert_awaited_once()


@pytest.mark.asyncio
async def test_session_only_flush_waits_for_write_queued_before_report(tmp_path):
    import asyncio
    import threading
    from jiuwenswarm.server.runtime.session import session_history as history

    sid = "target"
    entered = threading.Event()

    def flush():
        entered.set()
        history.flush_session_history(sid, str(tmp_path), session_only=True)

    with history._FILE_LOCK:
        history._batch_write_items(" target ", [{"id": "row", "content": "done"}], tmp_path)
        waiter = asyncio.create_task(asyncio.to_thread(flush))
        assert await asyncio.to_thread(entered.wait, 2)
        assert not waiter.done()
        await asyncio.wait_for(asyncio.to_thread(history.flush_session_history, "other", tmp_path,
                                                session_only=True), 2)
    await asyncio.wait_for(waiter, 3)
    assert any(row["id"] == "row" for row in history.load_history_records(sid, str(tmp_path)))


@pytest.mark.asyncio
async def test_failed_sdk_stop_preserves_host_until_success(bound):
    _, host, _ = bound
    adapter = object.__new__(JiuwenSwarmFlashAdapter)
    adapter.background_host = host
    adapter._instance = SimpleNamespace(stop=AsyncMock(side_effect=[OSError("busy"), None]))
    with pytest.raises(OSError, match="busy"):
        await adapter.stop_interaction()
    assert adapter.background_host is host and not host.closed
    await adapter.stop_interaction()
    assert adapter.background_host is None and host.closed


@pytest.mark.asyncio
async def test_deferred_sdk_round_can_reattach_same_candidate(bound):
    from jiuwenswarm.server.runtime.agent_adapter.deep.stream_parse import _parse_stream_chunk

    ctx, host, owner = bound
    host.wakeup(host.session_id)
    rid = host.candidate
    request = replace(ctx.request, request_id=rid, req_method=ReqMethod.BACKGROUND_TURN_ATTACH)

    async def stream(req):
        assert await host.claim_reader(req.request_id)
        payload = _parse_stream_chunk(SimpleNamespace(type="background_turn_deferred", payload={"request_id": rid}))
        yield AgentResponseChunk(req.request_id, req.channel_id, payload)
        yield AgentResponseChunk(req.request_id, req.channel_id, {"event_type": "chat.final", "content": ""})

    owner.process_message_stream = stream
    for _ in range(2):
        send = AsyncMock(return_value=True)
        await host.attach(owner, request, send)
        assert send.await_args.args == ({"event_type": "background_turn.deferred"}, True)
        assert host.candidate == rid and host.attached_id is None and host.completed is None
    assert host.sdk.leases == [rid, rid]


@pytest.mark.asyncio
@pytest.mark.parametrize("data,pending", [({}, False), ({"background_task_id": " "}, False),
                                        ({"background_task_id": "job"}, True)])
async def test_incomplete_receipt_still_emits_paired_tool_result(data, pending):
    from openjiuwen.harness.tools.base_tool import ToolOutput
    from jiuwenswarm.agents.harness.common.rails.stream_event_rail import JiuSwarmStreamEventRail
    try:
        from openjiuwen.core.foundation.tool.tool_runtime import BackgroundReceipt
    except ImportError:
        BackgroundReceipt = None

    session = SimpleNamespace(write_stream=AsyncMock())
    # Older SDKs can only produce ordinary tool results, even if their data contains a task ID.
    result_class = BackgroundReceipt or ToolOutput
    await JiuSwarmStreamEventRail()._emit_tool_result(
        session, SimpleNamespace(id="call", name="bash"), result_class(success=True, data=data)
    )
    result = session.write_stream.await_args.args[0].payload["tool_result"]
    assert result["tool_call_id"] == "call" and isinstance(result["result"], str)
    assert result.get("background_pending", False) is (pending and BackgroundReceipt is not None)
