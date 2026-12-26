# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Receipts must distinguish rejection from a race after SDK submission."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from contextlib import asynccontextmanager, nullcontext

import pytest

from jiuwenswarm.server.runtime.agent_adapter import interface as interface_module
from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter
from jiuwenswarm.server.runtime.agent_adapter.session_input import (
    SessionInputDeliveryUnknown, SessionInputGuard,
)
from jiuwenswarm.runtime.context import reset_runtime_context, set_runtime_context
from jiuwenswarm.runtime.session.model import SessionExecutionState


@pytest.mark.asyncio
async def test_session_input_guard_marks_one_visible_generation_boundary():
    guard = SessionInputGuard(SimpleNamespace())

    await guard.before_steering_drain(
        SimpleNamespace(inputs=SimpleNamespace(pending=1))
    )

    assert guard.consume_generation_boundary() is True
    assert guard.consume_generation_boundary() is False


@pytest.mark.asyncio
async def test_accepted_steer_persists_supplemental_user_history(monkeypatch):
    async def deliver(_request, _inputs):
        yield SimpleNamespace(payload={
            "event_type": "runtime.accepted",
            "request_id": "supplement-request",
        })

    facade = interface_module.JiuWenSwarm()
    facade._adapter = SimpleNamespace(deliver_session_input_impl=deliver)
    facade._session_manager = SimpleNamespace(get_session_id=lambda value: value)
    facade._build_inputs = lambda _request: ({"query": "change to 200 words"}, "disabled", None)
    monkeypatch.setattr(interface_module, "restore_chat_send_equipment_params", AsyncMock())
    history_io = AsyncMock()
    monkeypatch.setattr(interface_module, "_run_history_io", history_io)
    request = SimpleNamespace(
        request_id="supplement-request",
        channel_id="web",
        session_id="session",
        metadata={},
        params={
            "query": "change to 200 words",
            "input_mode": "steer",
            "expected_execution_id": "execution-A",
            "mode": "agent",
        },
    )

    chunks = [chunk async for chunk in facade.deliver_session_input(request)]

    assert chunks[0].payload["event_type"] == "runtime.accepted"
    history_io.assert_awaited_once()
    kwargs = history_io.await_args.kwargs
    assert kwargs["role"] == "user"
    assert kwargs["content"] == "change to 200 words"
    assert kwargs["extra"]["is_supplemental_input"] is True
    assert kwargs["extra"]["supplemental_input"] == {
        "execution_id": "execution-A",
        "stream_offset": 0,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("query", ["", "Compare screenshots"])
async def test_image_receipt_keeps_original_text_and_canonical_media(query):
    from openjiuwen.harness.schema.interaction import InputDispatchMode, SendInputRequest
    from openjiuwen.harness.task_loop.loop_queues import LoopQueues
    from openjiuwen.harness.task_loop.task_loop_controller import TaskLoopController
    from jiuwenswarm.server.runtime.agent_adapter.session_input import enqueue_bound_session_input

    queues = LoopQueues()
    controller = TaskLoopController()
    controller.set_event_handler(SimpleNamespace(interaction_queues=queues))
    instance = SimpleNamespace(active_round=object(), has_output_stream=lambda: True, loop_controller=controller)
    request = SimpleNamespace(request_id="image-only", session_id="session", params={"content": "", "query": query})
    images = [{"type": "image", "path": "/sessions/session/uploads/image.png", "filename": "image.png",
               "mime_type": "image/png", "size_bytes": 108}]
    entry = enqueue_bound_session_input(
        instance, instance.active_round, request,
        SendInputRequest(request_id="image-only", inputs={"query": "internal tool prompt"}, mode=InputDispatchMode.STEER),
        media_items=images,
    )
    guard = SessionInputGuard(instance)
    guard._session = SimpleNamespace(write_stream=AsyncMock())

    await guard.publish_input_received(entry)

    payload = guard._session.write_stream.await_args.args[0].payload
    assert payload["content"] == query
    assert payload["media_items"] == images
    images[0]["path"] = "changed after enqueue"
    assert entry.media_items[0]["path"] == "/sessions/session/uploads/image.png"
    assert queues.drain_steering() == ["internal tool prompt"]


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [False, True])
async def test_receipt_boundary_failure_is_unknown_and_releases_model_wait(failure):
    from jiuwenswarm.server.runtime.agent_adapter.session_input import QueuedSessionInput

    guard = SessionInputGuard(SimpleNamespace())
    guard._session = SimpleNamespace(write_stream=AsyncMock(
        side_effect=RuntimeError("closed output") if failure else None,
    ))
    entry = QueuedSessionInput("same text", "input-1")
    if failure:
        with pytest.raises(SessionInputDeliveryUnknown):
            await guard.publish_input_received(entry)
        assert entry.boundary_error is not None
    else:
        await guard.publish_input_received(entry)
        marker = guard._session.write_stream.await_args.args[0]
        assert marker.type == "session_input_received"
        assert marker.payload["input_request_id"] == "input-1"
    assert entry.boundary_ready.is_set()


@pytest.mark.asyncio
async def test_guard_install_failure_is_retryable_and_reload_replaces_registration(monkeypatch):
    instance = SimpleNamespace(
        ensure_initialized=AsyncMock(), register_rail=AsyncMock(side_effect=RuntimeError("rail failed")),
        unregister_rail=AsyncMock(),
        react_agent=SimpleNamespace(register_callback=AsyncMock()),
    )
    adapter = JiuWenSwarmDeepAdapter()
    monkeypatch.setattr(adapter, "_instance", instance)
    with pytest.raises(RuntimeError, match="rail failed"):
        await adapter.install_session_input_guard()
    assert adapter._session_input_guard is None
    instance.register_rail.side_effect = None
    await adapter.install_session_input_guard()
    guard = adapter._session_input_guard
    await adapter.install_session_input_guard()
    assert instance.register_rail.await_count == 3
    await adapter.install_session_input_guard(reload=True)
    assert [call.args[0] for call in instance.unregister_rail.await_args_list[-2:]] == [guard, guard.boundary_guard]
    assert instance.register_rail.await_count == 5
    assert instance.react_agent.register_callback.await_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("reload", [False, True])
async def test_resume_callback_install_failure_rolls_back_and_can_retry(monkeypatch, reload):
    instance = SimpleNamespace(
        ensure_initialized=AsyncMock(), register_rail=AsyncMock(), unregister_rail=AsyncMock(),
        react_agent=SimpleNamespace(register_callback=AsyncMock()),
    )
    adapter = JiuWenSwarmDeepAdapter()
    monkeypatch.setattr(adapter, "_instance", instance)
    if reload:
        await adapter.install_session_input_guard()
    instance.react_agent.register_callback.side_effect = RuntimeError("callback failed")
    with pytest.raises(RuntimeError, match="callback failed"):
        await adapter.install_session_input_guard(reload=reload)
    assert adapter._session_input_guard is None
    assert instance.unregister_rail.await_count == (4 if reload else 2)
    instance.react_agent.register_callback.side_effect = None
    await adapter.install_session_input_guard()
    assert adapter._session_input_guard is not None
    assert instance.react_agent.register_callback.await_count == (3 if reload else 2)


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["resume", "ordinary", "outer", "unrelated", "already_bound", "bound_outer", "no_queue"])
async def test_resume_queue_binding_is_scoped_and_preserves_sdk_queue(case):
    import asyncio
    from openjiuwen.core.session import InteractiveInput
    from openjiuwen.core.single_agent.rail.base import AgentCallbackContext, InvokeInputs
    from openjiuwen.harness.task_loop.loop_queues import LoopQueues

    queues = LoopQueues()
    queues.push_steer("supplement")
    instance = SimpleNamespace(react_agent=object(), event_handler=SimpleNamespace(interaction_queues=queues))
    ctx = AgentCallbackContext(
        agent=object() if case == "unrelated" else instance if case in {"outer", "bound_outer"} else instance.react_agent,
        inputs=InvokeInputs(query="ordinary" if case == "ordinary" else InteractiveInput()),
    )
    existing_queue = asyncio.Queue() if case in {"already_bound", "bound_outer"} else None
    if existing_queue is not None:
        ctx.bind_steering_queue(existing_queue)
    if case == "no_queue":
        instance.event_handler.interaction_queues = None
    await SessionInputGuard(instance).before_invoke(ctx)
    assert ctx.steering_queue is (queues.steering if case in {"resume", "outer"} else existing_queue)
    assert queues.steering.qsize() == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("race", ["accepted", "ended", "changed_round", "cancelled", "other_session", "missing_queue"])
async def test_bound_steer_checks_target_at_sdk_enqueue_without_idle_dispatch(race):
    from openjiuwen.harness.task_loop.loop_queues import LoopQueues
    from openjiuwen.harness.task_loop.task_loop_controller import TaskLoopController

    queues = LoopQueues()
    controller = TaskLoopController()
    controller.set_event_handler(SimpleNamespace(interaction_queues=queues))
    instance = SimpleNamespace(
        active_round=object(), has_output_stream=lambda: True,
        loop_controller=controller, send_input=AsyncMock(),
    )
    execution = SimpleNamespace(
        session_id="session", state=SessionExecutionState.RUNNING, cancellation_requested=False,
    )
    guard = SessionInputGuard(instance)
    guard.accepting = True
    guard._session = SimpleNamespace(write_stream=AsyncMock())

    async def prepare(*_args):
        # The task can finish/change during awaited permission preparation.
        if race == "ended":
            execution.state = SessionExecutionState.SUCCEEDED
        elif race == "changed_round":
            instance.active_round = object()
        elif race == "cancelled":
            execution.cancellation_requested = True
        elif race == "other_session":
            execution.session_id = "another-session"
        elif race == "missing_queue":
            controller.event_handler.interaction_queues = None
        return {"query": "supplement"}

    async def permission_send(sdk_request, *, send):
        await send(sdk_request)

    adapter = SimpleNamespace(
        _instance=instance, _session_input_guard=guard,
        _stream_completion_state=lambda **kwargs: "completed",
        _prepare_root_input_dispatch=prepare,
        _inject_extension_config_into_inputs=lambda _prepared: None,
        _permission_inputs_for_dispatch=lambda _req, prepared, _mode: prepared,
        _send_input_with_permission_resume_guard=permission_send,
        _permission_dispatch=SimpleNamespace(finalize=Mock()),
    )
    adapter._get_execution_driver = lambda: JiuWenSwarmDeepAdapter._get_execution_driver(adapter)
    request = SimpleNamespace(
        params={"input_mode": "steer", "expected_execution_id": "execution-A"},
        request_id="supplement-request", session_id="session",
    )
    runtime = SimpleNamespace(get_session_execution=Mock(return_value=execution))
    token = set_runtime_context(runtime, None)
    try:
        if race == "accepted":
            assert await JiuWenSwarmDeepAdapter.deliver_active_session_input(adapter, request, {})
            assert queues.drain_steering() == ["supplement"]
        else:
            with pytest.raises(RuntimeError, match="not sent"):
                await JiuWenSwarmDeepAdapter.deliver_active_session_input(adapter, request, {})
            assert queues.drain_steering() == []
        assert queues.drain_follow_up() == []
        instance.send_input.assert_not_awaited()
        runtime.get_session_execution.assert_called_once_with("execution-A")
        adapter._permission_dispatch.finalize.assert_called_once()
    finally:
        reset_runtime_context(token)


@pytest.mark.asyncio
@pytest.mark.parametrize("protection", ["plan", "goal", "tool_plan"])
@pytest.mark.parametrize("during_prepare", [False, True])
@pytest.mark.parametrize("cross_session", [False, True])
async def test_protected_steer_is_refused_before_sdk_submission(
    protection, during_prepare, cross_session,
):
    from openjiuwen.harness.task_loop.loop_queues import LoopQueues
    from openjiuwen.harness.task_loop.task_loop_controller import TaskLoopController
    from agent_gateway.common.session_message import SESSION_MESSAGE_INTERNAL_KEY
    from jiuwenswarm.runtime.session_input import SessionInputQueueRequiredError

    protected = not during_prepare
    queues = LoopQueues()
    controller = TaskLoopController()
    controller.set_event_handler(SimpleNamespace(interaction_queues=queues))
    session = SimpleNamespace(get_session_id=lambda: "session")
    instance = SimpleNamespace(
        active_round=object(), has_output_stream=lambda: True,
        loop_controller=controller, send_input=AsyncMock(), _interaction_session=session,
        load_state=lambda _: SimpleNamespace(plan_mode=SimpleNamespace(
            mode="plan" if protected and protection == "tool_plan" else "normal",
        )),
    )
    guard = SessionInputGuard(instance)
    guard.accepting = True
    guard._session = SimpleNamespace(write_stream=AsyncMock())

    async def prepare(*_args):
        nonlocal protected
        protected = True
        if protection == "plan":
            adapter._last_mode = "agent.code.plan"
        return {"query": "later task"}

    async def permission_send(sdk_request, *, send):
        await send(sdk_request)

    adapter = SimpleNamespace(
        _instance=instance, _session_input_guard=guard,
        _last_mode="agent.code.plan" if protected and protection == "plan" else "agent.code.normal",
        has_active_goal_interaction=lambda: protected and protection == "goal",
        _stream_completion_state=lambda **_: "completed",
        _prepare_root_input_dispatch=prepare,
        _inject_extension_config_into_inputs=lambda _prepared: None,
        _permission_inputs_for_dispatch=lambda _req, prepared, _mode: prepared,
        _send_input_with_permission_resume_guard=permission_send,
        _permission_dispatch=SimpleNamespace(finalize=Mock()),
    )
    adapter._get_execution_driver = lambda: JiuWenSwarmDeepAdapter._get_execution_driver(adapter)
    adapter._require_cross_session_task_admission = lambda request: (
        JiuWenSwarmDeepAdapter._require_cross_session_task_admission(adapter, request)
    )
    params = {"input_mode": "steer", "query": "later task"}
    if cross_session:
        params[SESSION_MESSAGE_INTERNAL_KEY] = {"message_id": "sm-steer"}
    request = SimpleNamespace(
        params=params, request_id="steer", session_id="session", user_id="user-1",
    )
    if cross_session:
        with pytest.raises(SessionInputQueueRequiredError):
            await JiuWenSwarmDeepAdapter.deliver_active_session_input(adapter, request, {})
        assert queues.drain_steering() == []
        guard._session.write_stream.assert_not_awaited()
    else:
        assert await JiuWenSwarmDeepAdapter.deliver_active_session_input(adapter, request, {})
        assert queues.drain_steering() == ["later task"]
    instance.send_input.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("is_stream", [False, True])
@pytest.mark.parametrize("cross_session", [False, True])
async def test_bound_input_cannot_fall_back_after_sdk_round_ends(monkeypatch, is_stream, cross_session):
    from jiuwenswarm.server.runtime.agent_adapter import interface_deep
    from agent_gateway.common.session_message import SESSION_MESSAGE_INTERNAL_KEY

    @asynccontextmanager
    async def admission(*_args):
        yield

    monkeypatch.setattr(interface_deep, "setup_permission_context", Mock())
    monkeypatch.setattr(interface_deep, "cleanup_permission_context", Mock())
    adapter = SimpleNamespace(
        _is_session_scoped_adapter=True, _parent_session_id="session", _instance=None,
        _session_adapter_key=lambda value: value,
        _register_session_agent_task=Mock(), _unregister_session_agent_task=Mock(),
        _permission_request_admission=admission,
        validate_auto_permission_workspace_request=Mock(),
        _bind_permission_request_context=lambda _request: nullcontext(),
        deliver_active_session_input=AsyncMock(return_value=False),
        process_message_impl=AsyncMock(), process_message_stream_impl=Mock(),
    )
    adapter._get_execution_driver = lambda: JiuWenSwarmDeepAdapter._get_execution_driver(adapter)
    request = SimpleNamespace(
        params={"input_mode": "steer", **(
            {SESSION_MESSAGE_INTERNAL_KEY: {"message_id": "sm-cross"}}
            if cross_session else {"expected_execution_id": "execution-A"}
        )},
        session_id="session", is_stream=is_stream,
    )
    with pytest.raises(RuntimeError, match="queue the message" if cross_session else "targeted execution has ended"):
        async for _chunk in JiuWenSwarmDeepAdapter.deliver_session_input_impl(adapter, request, {}):
            pytest.fail("An ended target must not emit accepted or output")
    adapter.process_message_impl.assert_not_awaited()
    adapter.process_message_stream_impl.assert_not_called()
    adapter._unregister_session_agent_task.assert_called_once_with("session")


@pytest.mark.asyncio
async def test_model_phase_waits_for_input_boundary_under_backpressure():
    import asyncio
    from openjiuwen.core.single_agent.rail.base import AgentCallbackContext, ModelCallInputs
    from jiuwenswarm.server.runtime.agent_adapter.session_input import QueuedSessionInput

    entered, release = asyncio.Event(), asyncio.Event()
    written = []

    async def write(chunk):
        if chunk.type == 'session_input_received':
            entered.set()
            await release.wait()
        written.append(chunk)

    owner = SimpleNamespace()
    guard = SessionInputGuard(owner)
    session = SimpleNamespace(write_stream=write)
    guard._session = session
    entry = QueuedSessionInput('same body', 'input-id')
    ctx = AgentCallbackContext(agent=SimpleNamespace(config=SimpleNamespace(max_iterations=5)),
                               inputs=ModelCallInputs(react_iteration=2), session=session)
    ctx.inputs = SimpleNamespace(parts=[entry], source="steering")
    publish = asyncio.create_task(guard.publish_input_received(entry))
    await entered.wait()
    async def admit_and_call():
        await guard.boundary_guard.on_user_message(ctx)
        await guard.on_user_message(ctx)
        ctx.inputs = ModelCallInputs(react_iteration=2)
        await guard.before_model_call(ctx)

    model = asyncio.create_task(admit_and_call())
    assert not entry.boundary_ready.is_set()
    assert not model.done()
    release.set()
    await asyncio.gather(publish, model)
    assert [chunk.type for chunk in written] == ['session_input_received', 'session_output_phase']
    assert written[1].payload['applied_input_ids'] == ['input-id']


@pytest.mark.asyncio
async def test_cancelled_input_boundary_drops_input_without_failing_original_task():
    import asyncio
    from openjiuwen.core.single_agent.rail.base import AgentCallbackContext, ModelCallInputs
    from jiuwenswarm.server.runtime.agent_adapter.session_input import QueuedSessionInput

    guard = SessionInputGuard(SimpleNamespace())
    guard._session = SimpleNamespace(write_stream=AsyncMock(side_effect=asyncio.CancelledError))
    entry = QueuedSessionInput("cancelled body", "cancelled-input")
    with pytest.raises(asyncio.CancelledError):
        await guard.publish_input_received(entry)
    assert entry.boundary_ready.is_set()
    assert isinstance(entry.boundary_error, asyncio.CancelledError)
    ctx = AgentCallbackContext(
        agent=SimpleNamespace(config=SimpleNamespace(max_iterations=5)),
        inputs=ModelCallInputs(react_iteration=2),
        session=guard._session,
    )
    ctx.extra["session_output_phase"] = "original-phase"
    ctx.inputs = SimpleNamespace(parts=[entry], source="steering")
    await guard.boundary_guard.on_user_message(ctx)
    await guard.on_user_message(ctx)
    assert ctx.inputs.parts == []
    ctx.inputs = ModelCallInputs(react_iteration=2)
    await guard.before_model_call(ctx)
    assert guard.accepting
    assert guard._session.write_stream.await_count == 1


def _steer_ctx(max_iterations: int | None, iteration: int) -> SimpleNamespace:
    return SimpleNamespace(
        agent=SimpleNamespace(config=SimpleNamespace(max_iterations=max_iterations)),
        inputs=SimpleNamespace(react_iteration=iteration),
        session=SimpleNamespace(write_stream=AsyncMock()),
        context=None,
        extra={"session_output_phase": "phase"},
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("iteration", [0, 1, 99])
async def test_unconfigured_max_iterations_always_allows_steer(iteration: int) -> None:
    guard = SessionInputGuard(object())

    await guard.before_model_call(_steer_ctx(None, iteration))

    assert guard._model_allows_steer is True
    assert guard.accepting is True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("iteration", "allowed"),
    [(0, False), (1, True), (2, True), (3, False)],
)
async def test_configured_max_iterations_keeps_original_steer_window(
    iteration: int, allowed: bool
) -> None:
    guard = SessionInputGuard(object())

    await guard.before_model_call(_steer_ctx(3, iteration))

    assert guard._model_allows_steer is allowed
    assert guard.accepting is allowed
