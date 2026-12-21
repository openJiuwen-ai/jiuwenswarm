# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Regression tests for answering SwarmFlow human gates from CLI and REPL channels."""

from __future__ import annotations

import asyncio
import io
import signal
import sys
from types import SimpleNamespace

import pytest

from jiuwenswarm.channels.cli.chat import _run_interactive_loop
from jiuwenswarm.channels.process_cli import app as process_cli_app
from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.common.swarmflow_reply import (
    SWARMFLOW_HUMAN_SOURCE,
    build_swarmflow_reply_params,
    extract_swarmflow_reply_target,
    is_swarmflow_human_source,
)
from jiuwenswarm.runtime.events import RuntimeEvent


class _FakeGatewayClient:
    """Minimal GatewayClient double capturing sent requests and yielding preset events."""

    def __init__(self, events: list[dict]) -> None:
        self._events = list(events)
        self.sent: list[dict] = []

    async def send_request(self, request: dict) -> None:
        self.sent.append(request)

    async def recv(self) -> dict:
        if self._events:
            return self._events.pop(0)
        return {
            "type": "event",
            "event": "chat.processing_status",
            "payload": {"is_processing": False},
        }


class _StubGatewayRenderer:
    """Minimal renderer double for CLI interactive loop tests."""

    def __init__(self) -> None:
        self.loading = True
        self.streamed_text = ""
        self.deltas: list[str] = []

    def ensure_loading(self) -> None:
        self.loading = True

    def clear_loading(self) -> None:
        self.loading = False

    def reset_streamed_text(self) -> None:
        self.streamed_text = ""

    def tick_spinner(self) -> None:
        pass

    def handle_delta(self, payload: dict) -> None:
        text = str(payload.get("content") or "")
        self.deltas.append(text)
        self.streamed_text += text

    def handle_reasoning(self, payload: dict) -> None:
        _ = payload

    def handle_tool_call(self, payload: dict) -> None:
        _ = payload

    def handle_tool_result(self, payload: dict) -> None:
        _ = payload

    def handle_final(self, payload: dict) -> None:
        _ = payload

    def handle_error(self, payload: dict) -> None:
        _ = payload


class _StubProcessRenderer:
    """Minimal EventRenderer double for process_cli _consume tests."""

    def __init__(self) -> None:
        self.stdout = io.StringIO()
        self.stderr = io.StringIO()
        self.failed = False
        self.rendered: list[RuntimeEvent] = []

    def prepare_interaction(self) -> None:
        pass

    def render(self, event: RuntimeEvent) -> None:
        self.rendered.append(event)
        if not event.ok or event.event_type == "chat.error":
            self.failed = True


def _team_chat_request(session_id: str = "sess-team-1") -> dict:
    return {
        "type": "req",
        "id": "turn-1",
        "method": "chat.send",
        "is_stream": True,
        "params": {
            "session_id": session_id,
            "mode": "team.work.normal",
            "cwd": "",
            "project_dir": "",
            "supports_user_interaction": True,
        },
    }


def _swarmflow_question_payload(
    *,
    run_id: str = "wf_run_42",
    correlation_id: str = "Human Gate:hitl:gate:0",
    with_meta: bool = True,
    options: list[dict] | None = None,
) -> dict:
    request_id = (
        f"swarmflow:{run_id}:{correlation_id}"
        if run_id
        else f"swarmflow:{correlation_id}"
    )
    question: dict = {"question": "Pick an asset direction"}
    if options is not None:
        question["options"] = options
    payload: dict = {
        "event_type": "chat.ask_user_question",
        "request_id": request_id,
        "source": SWARMFLOW_HUMAN_SOURCE,
        "questions": [question],
    }
    if with_meta:
        payload["swarmflow_meta"] = {
            "run_id": run_id,
            "correlation_id": correlation_id,
            "agent_id": "human-1",
            "agent_name": "hitl:gate",
        }
    return payload


def _patch_tty_env(monkeypatch: pytest.MonkeyPatch) -> None:
    loop = asyncio.get_running_loop()

    def _deny(*_args, **_kwargs):
        raise NotImplementedError

    monkeypatch.setattr(loop, "add_signal_handler", _deny)
    monkeypatch.setattr(signal, "signal", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: True))


def test_extract_swarmflow_reply_target_prefers_meta_and_falls_back_to_request_id() -> None:
    assert is_swarmflow_human_source("swarmflow_human") is True
    assert is_swarmflow_human_source("ask_user_interrupt") is False

    meta_run, meta_corr = extract_swarmflow_reply_target(
        {
            "request_id": "swarmflow:ignored:a:b:0",
            "swarmflow_meta": {
                "run_id": "wf_meta",
                "correlation_id": "Human Gate:hitl:gate:0",
            },
        }
    )
    assert (meta_run, meta_corr) == ("wf_meta", "Human Gate:hitl:gate:0")

    parsed_run, parsed_corr = extract_swarmflow_reply_target(
        {"request_id": "swarmflow:wf_9:review:host:0"}
    )
    assert (parsed_run, parsed_corr) == ("wf_9", "review:host:0")

    simple_run, simple_corr = extract_swarmflow_reply_target(
        {"request_id": "swarmflow:wf_9:turn0"}
    )
    assert (simple_run, simple_corr) == ("wf_9", "turn0")

    legacy_run, legacy_corr = extract_swarmflow_reply_target(
        {"request_id": "swarmflow:review:host:0"}
    )
    assert (legacy_run, legacy_corr) == ("", "review:host:0")


def test_build_swarmflow_reply_params_handles_answer_and_skip_sentinels() -> None:
    payload = _swarmflow_question_payload()

    selected_params = build_swarmflow_reply_params(
        "sess-1",
        payload,
        [{"selected_options": ["palette_b"], "custom_input": "2"}],
    )
    assert selected_params == {
        "session_id": "sess-1",
        "run_id": "wf_run_42",
        "correlation_id": "Human Gate:hitl:gate:0",
        "answer": "palette_b",
    }

    custom_params = build_swarmflow_reply_params(
        "sess-1",
        payload,
        [{"selected_options": [], "custom_input": "Use dark slate theme"}],
    )
    assert custom_params["answer"] == "Use dark slate theme"
    assert "skip" not in custom_params

    for skip_answers in (
        [],
        [{"selected_options": [""], "custom_input": ""}],
        [{"selected_options": [], "custom_input": "", "disposition": "skipped"}],
        [{"selected_options": ["[ASK_USER_CANCELLED]"], "custom_input": "[ASK_USER_CANCELLED]"}],
    ):
        skip_params = build_swarmflow_reply_params("sess-1", payload, skip_answers)
        assert skip_params == {
            "session_id": "sess-1",
            "run_id": "wf_run_42",
            "correlation_id": "Human Gate:hitl:gate:0",
            "skip": True,
        }


@pytest.mark.asyncio
async def test_cli_chat_routes_swarmflow_human_to_swarmflow_reply(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_tty_env(monkeypatch)
    inputs = iter(["1", ""])
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(inputs))

    events = [
        {
            "type": "event",
            "event": "chat.ask_user_question",
            "payload": _swarmflow_question_payload(
                options=[
                    {"label": "Keep Variant A", "value": "variant_a"},
                    {"label": "Switch Theme", "value": "switch_theme"},
                ]
            ),
        },
        {
            "type": "event",
            "event": "chat.delta",
            "payload": {"content": "Workflow resumed to Report."},
        },
        {
            "type": "event",
            "event": "chat.processing_status",
            "payload": {"is_processing": False},
        },
    ]
    client = _FakeGatewayClient(events)
    renderer = _StubGatewayRenderer()

    code = await _run_interactive_loop(client, renderer, _team_chat_request())

    assert code == 0
    assert renderer.deltas == ["Workflow resumed to Report."]
    assert [req["method"] for req in client.sent] == ["chat.send", "chat.swarmflow_reply"]
    reply_req = client.sent[1]
    assert reply_req["is_stream"] is False
    assert reply_req["params"] == {
        "mode": "team.work.normal",
        "session_id": "sess-team-1",
        "run_id": "wf_run_42",
        "correlation_id": "Human Gate:hitl:gate:0",
        "answer": "variant_a",
    }


@pytest.mark.asyncio
async def test_cli_chat_swarmflow_human_empty_input_sends_skip_and_fallback_target(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_tty_env(monkeypatch)
    inputs = iter(["", ""])
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(inputs))

    events = [
        {
            "type": "event",
            "event": "chat.ask_user_question",
            "payload": _swarmflow_question_payload(
                run_id="wf_fallback",
                correlation_id="review:host:0",
                with_meta=False,
            ),
        },
        {
            "type": "event",
            "event": "chat.processing_status",
            "payload": {"is_processing": False},
        },
    ]
    client = _FakeGatewayClient(events)
    renderer = _StubGatewayRenderer()

    code = await _run_interactive_loop(client, renderer, _team_chat_request())

    assert code == 0
    assert [req["method"] for req in client.sent] == ["chat.send", "chat.swarmflow_reply"]
    assert client.sent[1]["is_stream"] is False
    assert client.sent[1]["params"] == {
        "mode": "team.work.normal",
        "session_id": "sess-team-1",
        "run_id": "wf_fallback",
        "correlation_id": "review:host:0",
        "skip": True,
    }


@pytest.mark.asyncio
async def test_process_cli_answer_request_and_consume_dispatch_swarmflow_reply(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original = AgentRequest(
        request_id="req-team-1",
        channel_id="process_cli",
        session_id="sess-repl-1",
        req_method=ReqMethod.CHAT_SEND,
        is_stream=True,
        params={
            "mode": "team.work.normal",
            "work_mode": "work",
            "project_dir": "/tmp/project",
            "cwd": "/tmp/project",
            "trusted_dirs": ["/tmp/project"],
            "supports_user_interaction": True,
            "supports_permission_approval": False,
        },
    )
    interaction = RuntimeEvent(
        request_id="req-team-1",
        channel_id="process_cli",
        session_id="sess-repl-1",
        payload=_swarmflow_question_payload(),
    )

    answer_req, resumes_stream = process_cli_app._answer_request(
        original,
        interaction,
        [{"selected_options": ["approve_v2"], "custom_input": "approve_v2"}],
    )
    assert resumes_stream is False
    assert answer_req.req_method == ReqMethod.CHAT_SWARMFLOW_REPLY
    assert answer_req.is_stream is False
    expected_params = {
        "mode": "team.work.normal",
        "work_mode": "work",
        "project_dir": "/tmp/project",
        "cwd": "/tmp/project",
        "trusted_dirs": ["/tmp/project"],
        "supports_user_interaction": True,
        "supports_permission_approval": False,
        "session_id": "sess-repl-1",
        "run_id": "wf_run_42",
        "correlation_id": "Human Gate:hitl:gate:0",
        "answer": "approve_v2",
    }
    assert answer_req.params == expected_params

    monkeypatch.setattr(
        process_cli_app,
        "_interaction_answer",
        lambda _payload, _stream: (
            "approve_v2",
            [{"selected_options": ["approve_v2"], "custom_input": "approve_v2"}],
        ),
    )

    class _FakeRuntimeClient:
        def __init__(self) -> None:
            self.invoked: list[AgentRequest] = []
            self.answered: list[AgentRequest] = []

        async def stream(self, _request: AgentRequest):
            yield interaction
            yield RuntimeEvent(
                request_id="req-team-1",
                channel_id="process_cli",
                session_id="sess-repl-1",
                payload={"event_type": "chat.delta", "content": "Report ready"},
            )
            yield RuntimeEvent(
                request_id="req-team-1",
                channel_id="process_cli",
                session_id="sess-repl-1",
                payload={
                    "event_type": "chat.processing_status",
                    "is_processing": False,
                    "is_complete": True,
                },
                is_complete=True,
            )

        async def invoke(self, request: AgentRequest) -> list[RuntimeEvent]:
            self.invoked.append(request)
            return [
                RuntimeEvent(
                    request_id=request.request_id,
                    channel_id=request.channel_id,
                    session_id=request.session_id,
                    payload={"ok": True, "interaction_id": "swarmflow:wf_run_42:Human Gate:hitl:gate:0"},
                    is_complete=True,
                    ok=True,
                )
            ]

        async def answer_interaction(self, request: AgentRequest) -> list[RuntimeEvent]:
            self.answered.append(request)
            raise AssertionError("swarmflow_human must dispatch via invoke(CHAT_SWARMFLOW_REPLY)")

    client = _FakeRuntimeClient()
    renderer = _StubProcessRenderer()

    code = await process_cli_app._consume(
        client,
        original,
        renderer,
        interactive=True,
    )

    assert code == 0
    assert client.answered == []
    assert len(client.invoked) == 1
    assert client.invoked[0].req_method == ReqMethod.CHAT_SWARMFLOW_REPLY
    assert client.invoked[0].params == expected_params
    assert any(ev.event_type == "chat.delta" for ev in renderer.rendered)


@pytest.mark.asyncio
async def test_process_cli_consume_surfaces_failed_swarmflow_reply_and_preserves_other_sources(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original = AgentRequest(
        request_id="req-team-2",
        channel_id="process_cli",
        session_id="sess-repl-2",
        req_method=ReqMethod.CHAT_SEND,
        is_stream=True,
        params={"mode": "team.work.normal", "supports_user_interaction": True},
    )
    interrupt_ev = RuntimeEvent(
        request_id="req-team-2",
        channel_id="process_cli",
        session_id="sess-repl-2",
        payload={
            "event_type": "chat.ask_user_question",
            "request_id": "call-1",
            "source": "ask_user_interrupt",
        },
    )
    resume_req, resumes_stream = process_cli_app._answer_request(
        original,
        interrupt_ev,
        [{"selected_options": ["yes"], "custom_input": "yes"}],
    )
    assert resumes_stream is True
    assert resume_req.req_method == ReqMethod.CHAT_SEND

    plain_ev = RuntimeEvent(
        request_id="req-team-2",
        channel_id="process_cli",
        session_id="sess-repl-2",
        payload={
            "event_type": "chat.ask_user_question",
            "request_id": "plain-1",
            "source": "ask_user",
        },
    )
    plain_req, plain_resumes = process_cli_app._answer_request(
        original,
        plain_ev,
        [{"selected_options": ["ok"], "custom_input": "ok"}],
    )
    assert plain_resumes is False
    assert plain_req.req_method == ReqMethod.CHAT_ANSWER

    sf_ev = RuntimeEvent(
        request_id="req-team-2",
        channel_id="process_cli",
        session_id="sess-repl-2",
        payload=_swarmflow_question_payload(),
    )
    monkeypatch.setattr(
        process_cli_app,
        "_interaction_answer",
        lambda _payload, _stream: ("", [{"selected_options": [""], "custom_input": ""}]),
    )

    class _FailingRuntimeClient:
        def __init__(self) -> None:
            self.invoked: list[AgentRequest] = []

        async def stream(self, _request: AgentRequest):
            yield sf_ev

        async def invoke(self, request: AgentRequest) -> list[RuntimeEvent]:
            self.invoked.append(request)
            return [
                RuntimeEvent(
                    request_id=request.request_id,
                    channel_id=request.channel_id,
                    session_id=request.session_id,
                    payload={"ok": False, "error": "not_active"},
                    is_complete=True,
                    ok=False,
                )
            ]

        async def answer_interaction(self, _request: AgentRequest) -> list[RuntimeEvent]:
            raise AssertionError("swarmflow_human must not call answer_interaction")

    client = _FailingRuntimeClient()
    renderer = _StubProcessRenderer()
    code = await process_cli_app._consume(client, original, renderer, interactive=True)
    assert code == 1
    assert renderer.failed is True
    assert len(client.invoked) == 1
    assert client.invoked[0].params["skip"] is True


@pytest.mark.asyncio
async def test_cli_chat_warns_instead_of_sending_when_correlation_id_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_tty_env(monkeypatch)
    inputs = iter(["approve", ""])
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(inputs))

    events = [
        {
            "type": "event",
            "event": "chat.ask_user_question",
            "payload": {
                "event_type": "chat.ask_user_question",
                "request_id": "",
                "source": SWARMFLOW_HUMAN_SOURCE,
                "questions": [{"question": "Continue?"}],
            },
        },
        {
            "type": "event",
            "event": "chat.processing_status",
            "payload": {"is_processing": False},
        },
    ]
    client = _FakeGatewayClient(events)
    renderer = _StubGatewayRenderer()

    code = await _run_interactive_loop(client, renderer, _team_chat_request())

    assert code == 0
    assert [req["method"] for req in client.sent] == ["chat.send"]
