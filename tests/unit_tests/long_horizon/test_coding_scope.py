# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Drive the real NativeHarness clock and model rails without network requests."""

import asyncio
import json
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from openjiuwen.agent_teams.harness.native_harness import NativeHarness
from openjiuwen.core.common.exception.codes import StatusCode
from openjiuwen.core.common.exception.errors import BaseError
from openjiuwen.core.foundation.llm import AssistantMessage, Model, ToolCall
from openjiuwen.core.foundation.llm.schema.config import ModelClientConfig, ModelRequestConfig
from openjiuwen.core.foundation.llm.schema.message import UsageMetadata
from openjiuwen.core.foundation.llm.schema.message_chunk import AssistantMessageChunk
from openjiuwen.core.single_agent.agents.react_agent import ReActAgent
from openjiuwen.core.single_agent.schema.agent_card import AgentCard
from openjiuwen.harness.schema.deep_agent_spec import DeepAgentSpec, ModelSpec
from openjiuwen.harness.task_loop.task_loop_controller import TaskLoopController

from jiuwenswarm.long_horizon.host import scope
from jiuwenswarm.long_horizon.host.coding import CodingBuild, CodingCall
from jiuwenswarm.long_horizon.host.context import LongHorizonConfig
from jiuwenswarm.long_horizon.host.scope_rail import build_stage_scope_rail


def _run(tmp_path, config):
    return SimpleNamespace(run_id="run", epoch=1, artifacts_root=tmp_path, config=config,
                           next_call_id=lambda stage: f"{stage}-1")


def _model():
    return ModelSpec(
        model_client_config=ModelClientConfig(client_provider="OpenAI", api_key="test-only",
                                               api_base="https://example.invalid/v1"),
        model_request_config=ModelRequestConfig(model_name="deepseek-v4-flash"),
    )


@pytest.mark.parametrize("max_tokens", [None, 98304], ids=["default", "explicit"])
@pytest.mark.parametrize("finish", ["length", "max_tokens", "stop"])
@pytest.mark.parametrize("output", ["reasoning_only", "partial_text", "parsed_tool"])
def test_native_output_limit_decision_matrix(max_tokens, finish, output):
    """Exercise the native response gate only. Never dispatch a partial tool call."""
    spec = _model()
    spec.model_request_config.max_tokens = max_tokens
    agent = ReActAgent(AgentCard(id=uuid4().hex, name="response-gate"))
    agent.set_llm(spec.build())
    configured = agent._has_configured_output_limit()
    assert configured is (max_tokens is not None)
    calls = []
    if output == "parsed_tool":
        calls.append(ToolCall(id="partial", type="function", name="write_file", arguments='{"file_path":'))
    message = AssistantMessage(
        finish_reason=finish, reasoning_content="reasoning",
        content="partial" if output == "partial_text" else "", tool_calls=calls,
        usage_metadata=UsageMetadata(output_tokens=65536, reasoning_tokens=65440),
    )
    should_reject = finish != "stop" and (configured or output == "reasoning_only")
    if should_reject:
        with pytest.raises(BaseError) as error:
            agent._raise_for_model_response_error(message, configured_output_limit=configured)
        assert error.value.status == StatusCode.MODEL_CALL_FAILED
        assert error.value.details == {"finish_reason": finish, "output_tokens": 65536}
    else:
        agent._raise_for_model_response_error(message, configured_output_limit=configured)


def _host(model):
    rail = build_stage_scope_rail(None)
    spec = DeepAgentSpec(
        card=AgentCard(id=uuid4().hex, name="coding"), enable_sys_operation=False,
        enable_model_anomaly_detection_rail=False, enable_read_image_multimodal=False,
        language="en", model=model,
    )
    return NativeHarness(spec, extra_rails=[rail] if rail else [])


async def _invoke(run, facade, monkeypatch, *, stage="p0", coding=True, timeout=5, record=None):
    monkeypatch.setattr(scope, "_facade", lambda: SimpleNamespace(agent=facade))
    return await scope.scoped_agent(run, stage=stage, root=run.artifacts_root, prompt="test", coding=coding,
                                    timeout=timeout, policy=scope.POLICY_FULL, record=record)


@pytest.mark.asyncio
async def test_native_coding_rounds_share_a_stage_deadline(tmp_path, monkeypatch):
    run = _run(tmp_path, LongHorizonConfig(coding_round_timeout_seconds=.4))
    calls = []
    model = _model()

    async def respond(llm, *args, **kwargs):
        calls.append(llm.model_config)
        await asyncio.sleep(.23)
        yield AssistantMessage(content="worked", finish_reason="stop")

    async def facade(prompt, **kwargs):
        host = _host(model)
        try:
            monkeypatch.setattr(host, "_has_remaining_tasks", lambda session: len(calls) == 1)
            result = await host.run_once(prompt)
            assert result["result_type"] == "answer", result
            return result["output"]
        finally:
            await host.dispose()

    monkeypatch.setattr(Model, "invoke", respond)
    monkeypatch.setattr(Model, "stream", respond)
    result, record = await _invoke(run, facade, monkeypatch)
    assert result == "worked"
    assert len(calls) == 2
    assert record.worker_started and record.worker_stopped
    assert record.attempts[0]["completion_timeout"] == .4
    assert len(record.attempts[0]["requests"]) == 2
    assert [req["iteration"] for req in record.attempts[0]["requests"]] == [1, 2]


async def _one_shot(model, prompt):
    host = _host(model)
    try:
        return await host.run_once(prompt)
    finally:
        await host.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("stage_limit,round_limit", [(7200, None), (7200, 123), (None, None), (None, 123)])
async def test_native_round_uses_stage_budget_or_explicit_tighter_limit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    stage_limit: float | None,
    round_limit: float | None,
) -> None:
    run = _run(tmp_path, LongHorizonConfig.from_mapping({"long_horizon": {
        "coding_round_timeout_seconds": round_limit,
    }}))
    observed: list[float | None] = []
    wait = TaskLoopController.wait_round_completion

    async def observe(controller: TaskLoopController, timeout: float | None = None) -> dict[str, Any]:
        observed.append(timeout)
        return await wait(controller, timeout=timeout)

    async def stream(llm: Model, *args: Any, **kwargs: Any) -> AsyncIterator[AssistantMessage]:
        yield AssistantMessage(content="ok", finish_reason="stop")

    async def facade(prompt: str, **kwargs: Any) -> str:
        result = await _one_shot(_model(), prompt)
        return result["output"]

    monkeypatch.setattr(TaskLoopController, "wait_round_completion", observe)
    monkeypatch.setattr(Model, "stream", stream)
    result, record = await _invoke(run, facade, monkeypatch, timeout=stage_limit)
    assert result == "ok"
    saved = json.loads((tmp_path / "records/coding-calls/p0-1.json").read_text())
    assert saved["stage_timeout_seconds"] == stage_limit
    attempt = saved["attempts"][0]
    assert attempt == record.attempts[0]
    assert attempt["configured_round_seconds"] == round_limit
    remaining = attempt["remaining_seconds"]
    if stage_limit is None:
        assert remaining is None
    else:
        assert 1800 < remaining <= stage_limit
    assert observed == [attempt["completion_timeout"]]
    assert attempt["completion_timeout"] == (round_limit if round_limit is not None else remaining)


@pytest.mark.asyncio
async def test_expired_coding_stage_does_not_start_an_unbounded_round(tmp_path: Path) -> None:
    call = CodingCall(_run(tmp_path, LongHorizonConfig()), scope.CallRecord("p0-1", "p0"), timeout=0)
    build = CodingBuild(call, attempt=1)
    with pytest.raises(TimeoutError, match="stage deadline"):
        build.configure(SimpleNamespace())
    assert build.row["failure_reason"] == "stage_timeout"
    assert build.row["remaining_seconds"] == 0
    assert not build.row["invoke_started"]


@pytest.mark.asyncio
async def test_active_native_round_is_cancelled_and_next_build_sees_remaining_time(tmp_path, monkeypatch):
    """Force two builds at the rail seam to inspect timing independent of engine retry policy."""
    run = _run(tmp_path, LongHorizonConfig(coding_round_timeout_seconds=.18))
    model = _model()
    cancelled = []
    prompts = []

    async def stream(llm, *args, **kwargs):
        messages = kwargs.get("messages") or args[0]
        prompts.append(str(messages))
        try:
            while True:
                yield AssistantMessageChunk(content="a")
                await asyncio.sleep(.03)
        finally:
            cancelled.append(True)

    async def facade(prompt, **kwargs):
        for _ in range(2):
            result = await _one_shot(model, prompt)
            assert result["error"] == "completion_timeout", result

    monkeypatch.setattr(Model, "stream", stream)
    result, record = await _invoke(run, facade, monkeypatch)
    assert result is None and len(cancelled) == 2
    assert record.failure_reason == "completion_timeout"
    assert record.worker_started and record.worker_stopped
    assert record.attempts[0]["remaining_seconds"] > record.attempts[1]["remaining_seconds"]
    assert "preceding worker round timed out" in prompts[1]


@pytest.mark.asyncio
async def test_whole_stage_deadline_cancels_native_worker_and_writes_record(tmp_path, monkeypatch):
    run = _run(tmp_path, LongHorizonConfig(coding_round_timeout_seconds=1800))
    model = _model()
    call = scope.CallRecord("p1-1", "p1")
    cancelled = asyncio.Event()

    async def stream(llm, *args, **kwargs):
        try:
            await asyncio.sleep(5)
            yield AssistantMessage(content="never")
        finally:
            cancelled.set()

    async def facade(prompt, **kwargs):
        await _one_shot(model, prompt)

    monkeypatch.setattr(Model, "stream", stream)
    with pytest.raises(TimeoutError):
        await _invoke(run, facade, monkeypatch, stage="p1", record=call, timeout=.25)
    assert cancelled.is_set()
    assert call.failure_reason == "stage_timeout"
    assert 0 < call.attempts[0]["completion_timeout"] <= .25
    saved = json.loads((tmp_path / "records/coding-calls/p1-1.json").read_text())
    assert saved["status"] == "stage_timeout" and saved["worker_started"]


@pytest.mark.asyncio
@pytest.mark.parametrize("tokens,level", [(98304, None), (None, "low"), (None, "max"), (None, None)])
async def test_native_wire_request_is_coding_local(tmp_path, monkeypatch, tokens, level):
    import httpx

    run = _run(tmp_path, LongHorizonConfig(coding_max_tokens=tokens, coding_reasoning_level=level))
    model = _model()
    if level == "max":
        model.model_request_config.model_name = "deepseek-v4-1-flash-standard"
    model.model_client_config.endpoint_profile = "deepseek"
    requests = []

    async def respond(client, request, **kwargs):
        requests.append(json.loads(request.content))
        chunk = {"id": "test", "object": "chat.completion.chunk", "created": 0, "model": "deepseek-v4-flash",
                 "choices": [{"index": 0, "delta": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"}]}
        return httpx.Response(200, headers={"content-type": "text/event-stream"},
                              text=f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n", request=request)

    async def facade(prompt, **kwargs):
        result = await _one_shot(model, prompt)
        assert result["result_type"] == "answer", result
        return result["output"]

    monkeypatch.setattr(httpx.AsyncClient, "send", respond)
    value, record = await _invoke(run, facade, monkeypatch)
    assert value == "ok"
    await _invoke(run, facade, monkeypatch, stage="review", coding=False)
    plain = _host(model)
    try:
        await plain.run_once("ordinary")
        assert plain.deep_config.completion_timeout == 600
    finally:
        await plain.dispose()
    assert len(requests) == 3
    coding, review, ordinary = requests
    assert coding.get("max_tokens") == tokens
    assert coding.get("reasoning_effort") == level
    if level:
        assert coding["thinking"] == {"type": "enabled"}
    for baseline in (review, ordinary):
        assert baseline.get("max_tokens") is None and "reasoning_effort" not in baseline
    assert model.model_request_config.max_tokens is None
    assert model.model_request_config.reasoning is None
    request = record.attempts[0]["requests"][0]
    assert (request["max_tokens"], request["reasoning_effort"]) == (tokens, level)


@pytest.mark.asyncio
async def test_incremental_recovery_reaches_the_native_wire_only_after_a_truncation(tmp_path, monkeypatch):
    """Drive the real request serializer, ReAct response gate and two distinct NativeHarness workers."""
    import time

    import httpx

    from jiuwenswarm.long_horizon.flow import implement
    from jiuwenswarm.long_horizon.flow.run import LHRun

    ctx = _run(tmp_path / "artifacts", LongHorizonConfig(coding_reasoning_level="low"))
    ctx.project_dir = tmp_path / "project"
    ctx.project_dir.mkdir()
    (ctx.project_dir / "app.py").write_text("original")
    ctx.bound_at = time.time()
    ctx.deadline_unix = ctx.bound_at + 1000
    ctx.language = "en"
    ctx.args = SimpleNamespace(task="Update app.py", notes="")
    run = LHRun.from_context(ctx)
    s0 = await run.ws.freeze_s0()
    model = _model()
    model.model_client_config.endpoint_profile = "deepseek"
    requests = []

    async def respond(client, request, **kwargs):
        requests.append(json.loads(request.content))
        first = len(requests) == 1
        delta = {"reasoning_content": "private-thought"} if first else {"content": "done"}
        chunk = {"id": "test", "object": "chat.completion.chunk", "created": 0, "model": "deepseek-v4-flash",
                 "choices": [{"index": 0, "delta": {"role": "assistant", **delta},
                              "finish_reason": "length" if first else "stop"}]}
        return httpx.Response(200, headers={"content-type": "text/event-stream"},
                              text=f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n", request=request)

    async def agent(prompt, **kwargs):
        result = await _one_shot(model, prompt)
        return result["output"] if result.get("result_type") == "answer" else None

    monkeypatch.setattr(httpx.AsyncClient, "send", respond)
    monkeypatch.setattr(scope, "_facade", lambda: SimpleNamespace(agent=agent))
    monkeypatch.setattr(implement, "facade", lambda: SimpleNamespace(budget=SimpleNamespace(remaining=lambda: None)))
    result = await implement.implement_p0(run, s0)
    assert result.stage == "p0-retry" and result.status == "completed"
    assert len(requests) == 2
    first, second = [json.dumps(request["messages"]) for request in requests]
    assert "[OUTPUT_LIMIT_RECOVERY]" not in first and second.count("[OUTPUT_LIMIT_RECOVERY]") == 1
    assert "private-thought" not in second and "small change" in second
    assert all(r.get("reasoning_effort") == "low" and r.get("max_tokens") is None for r in requests)


@pytest.mark.asyncio
async def test_retry_uses_only_the_last_failure_and_never_logs_request_or_reasoning(tmp_path, monkeypatch):
    """Force consecutive builds to exercise diagnostic redaction, bypassing the run's retry guard."""
    run = _run(tmp_path, LongHorizonConfig(coding_max_tokens=98304))
    model = _model()
    prompts = []

    async def stream(llm, *args, **kwargs):
        prompts.append(str(kwargs.get("messages") or args[0]))
        if len(prompts) == 1:
            yield AssistantMessageChunk(
                content="incomplete-private-text", reasoning_content="private-thought",
                finish_reason="length", usage_metadata=UsageMetadata(output_tokens=65536, reasoning_tokens=65400),
            )
        elif len(prompts) == 2:
            raise RuntimeError("private-upstream-error")
        else:
            yield AssistantMessageChunk(content="ok", finish_reason="stop", usage_metadata=UsageMetadata(output_tokens=2))

    async def facade(prompt, **kwargs):
        assert prompt == "test"
        for _ in range(3):
            result = await _one_shot(model, prompt)
            if result.get("result_type") == "answer":
                return result["output"]
        return None

    monkeypatch.setattr(Model, "stream", stream)
    value, record = await _invoke(run, facade, monkeypatch)
    assert value == "ok" and record.failure_reason == ""
    assert record.worker_stopped and record.builds == 3
    assert [row["failure_reason"] for row in record.attempts] == ["length", "unknown", None]
    assert "was truncated" in prompts[1]
    assert "was truncated" not in prompts[2] and "Inspect the current project state" in prompts[2]
    text = (tmp_path / "records/coding-calls/p0-1.json").read_text()
    assert not any(secret in text for secret in ("test-only", "private-upstream-error", "private-thought",
                                                   "incomplete-private-text", "example.invalid"))
    saved = json.loads(text)
    request = saved["attempts"][0]["requests"][0]
    assert request["error_code"] and request["finish_reason"] == "length"
    assert request["reasoning_tokens"] == 65400 and request["output_tokens"] == 65536
    assert saved["attempts"][-1]["requests"][0]["reasoning_tokens"] is None


@pytest.mark.asyncio
async def test_no_worker_and_unfinished_tools_cannot_authorize_recovery(tmp_path, monkeypatch):
    run = _run(tmp_path, LongHorizonConfig())

    async def no_admission(prompt, **kwargs):
        return None

    async def unfinished(prompt, **kwargs):
        rail = build_stage_scope_rail(None)
        await rail.before_invoke(None)
        await rail.before_tool_call(SimpleNamespace(inputs=SimpleNamespace(
            tool_call=SimpleNamespace(id="job", name="bash", arguments={}),
        )))
        await rail.after_invoke(SimpleNamespace(inputs=SimpleNamespace(result={})))

    _, record = await _invoke(run, no_admission, monkeypatch)
    assert not record.worker_started and not record.worker_stopped
    assert record.failure_reason == "unknown"

    _, record = await _invoke(run, unfinished, monkeypatch, stage="r1")
    assert record.worker_started and not record.worker_stopped
    assert record.attempts[0]["pending_tools"] == 1


@pytest.mark.asyncio
async def test_configuration_only_enables_one_model_experiment(tmp_path, monkeypatch):
    default = LongHorizonConfig.from_mapping({"long_horizon": {"coding_round_timeout_seconds": 0}})
    assert default.coding_round_timeout_seconds is None
    assert default.coding_max_tokens is default.coding_reasoning_level is None
    assert not default.process_evidence_enabled and not default.protect_acceptance_reserve
    configured = LongHorizonConfig.from_mapping({"long_horizon": {
        "coding_max_tokens": 98304, "coding_reasoning_level": "low", "coding_round_timeout_seconds": 123,
        "process_evidence_enabled": True, "protect_acceptance_reserve": True,
    }})
    assert configured.coding_round_timeout_seconds == 123
    assert configured.process_evidence_enabled and configured.protect_acceptance_reserve
    with pytest.raises(ValueError, match="mutually exclusive"):
        await _invoke(_run(tmp_path, configured), None, monkeypatch)


@pytest.mark.asyncio
async def test_build_progress_and_action_timing_exclude_tool_content(tmp_path, monkeypatch):
    run = _run(tmp_path, LongHorizonConfig())
    path = tmp_path / "records/coding-calls/p0-1.json"

    async def facade(prompt, **kwargs):
        rail = build_stage_scope_rail(None)
        await rail.before_invoke(None)
        assert json.loads(path.read_text())["attempts"][0]["completion_timeout"] is None
        for index, (tool, args) in enumerate((
            ("edit_file", {"new_string": "private-code"}),
            ("bash", {"command": "python3 tests/submission_tests.py --private-option"}),
            ("bash", {"command": "(cd tests && python3 -m unittest submission_tests -v)"}),
            ("bash", {"command": "echo pytest"}),
        )):
            call = SimpleNamespace(id=str(index), name=tool, arguments=args)
            inputs = SimpleNamespace(tool_call=call, tool_name=tool, tool_args=args, tool_msg=None,
                                     tool_result=SimpleNamespace(success=True, data={"content": "private-result"}))
            ctx = SimpleNamespace(inputs=inputs, exception=None)
            await rail.before_tool_call(ctx)
            await rail.after_tool_call(ctx)
        await rail.after_invoke(SimpleNamespace(inputs=SimpleNamespace(result={"error": "completion_timeout"})))
        intermediate = json.loads(path.read_text())
        assert intermediate["status"] == "running" and intermediate["ended_unix"] is None
        build = intermediate["attempts"][0]
        assert build["failure_reason"] == "completion_timeout" and build["ended_unix"]
        assert build["last_confirmed_action"]["kind"] == "test"
        return None

    _, record = await _invoke(run, facade, monkeypatch)
    events = record.events()
    assert events[3]["payload"]["tool_result"]["success"] is True
    assert "exit_code" not in events[3]["payload"]["tool_result"]
    saved = json.loads(path.read_text())
    assert saved["status"] == "missing_output" and "private-" not in path.read_text()
    actions = saved["attempts"][0]["actions"]
    assert [action["kind"] for action in actions] == ["write", "test", "test", "shell"]
    assert all(saved["started_unix"] <= action["started_unix"] <= action["ended_unix"] <= saved["ended_unix"]
               for action in actions)
