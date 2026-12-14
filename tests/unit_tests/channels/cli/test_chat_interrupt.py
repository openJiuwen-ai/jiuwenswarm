# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Regression tests for CLI interactive-loop interruption handling."""

from __future__ import annotations

import asyncio
import signal
import sys
from types import SimpleNamespace

import pytest

from jiuwenswarm.channels.cli.chat import _run_interactive_loop

pytestmark = pytest.mark.asyncio


class _FakeClient:
    def __init__(self, events, on_recv=None):
        self._events = list(events)
        self._on_recv = on_recv
        self.sent: list[dict] = []

    async def send_request(self, request):
        self.sent.append(request)

    async def recv(self):
        if self._on_recv is not None:
            self._on_recv()
        if self._events:
            return self._events.pop(0)
        return _status_done()


class _StubRenderer:
    def __init__(self) -> None:
        self.loading = True
        self.streamed_text = ""

    def ensure_loading(self) -> None:
        self.loading = True

    def clear_loading(self) -> None:
        self.loading = False

    def reset_streamed_text(self) -> None:
        self.streamed_text = ""

    def tick_spinner(self) -> None:
        pass

    def handle_delta(self, payload) -> None:
        pass

    def handle_reasoning(self, payload) -> None:
        pass

    def handle_tool_call(self, payload) -> None:
        pass

    def handle_tool_result(self, payload) -> None:
        pass

    def handle_final(self, payload) -> None:
        pass

    def handle_error(self, payload) -> None:
        pass


def _status_done():
    return {
        "type": "event",
        "event": "chat.processing_status",
        "payload": {"is_processing": False},
    }


def _request():
    return {
        "type": "req",
        "id": "t1",
        "method": "chat.send",
        "is_stream": True,
        "params": {"session_id": "s1", "mode": "team", "cwd": "", "project_dir": ""},
    }


@pytest.fixture
async def interactive_env(monkeypatch):
    """Force the portable signal.signal fallback and fake TTY prompts."""
    loop = asyncio.get_running_loop()

    def _deny(*args, **kwargs):
        raise NotImplementedError

    monkeypatch.setattr(loop, "add_signal_handler", _deny)
    captured: dict = {}

    def _fake_signal(num, handler):
        captured["handler"] = handler
        return None

    monkeypatch.setattr(signal, "signal", _fake_signal)
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: True))
    return captured


def _patch_input(monkeypatch, lines):
    answers = iter(lines)
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))


async def test_ctrl_c_before_prompt_does_not_cancel_the_submitted_message(
    monkeypatch, interactive_env
):
    # Ctrl+C while the CLI is waiting around the next-message prompt only
    # sets the flag; the message the user then submits must be sent, not
    # instantly cancelled by a stale interrupted flag and an exit code 130.
    lines = iter(["next message", ""])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(lines))
    calls = {"n": 0}

    def fire_ctrl_c_once():
        calls["n"] += 1
        if calls["n"] == 1:
            interactive_env["handler"](signal.SIGINT, None)

    client = _FakeClient([_status_done(), _status_done()], on_recv=fire_ctrl_c_once)
    renderer = _StubRenderer()

    code = await _run_interactive_loop(client, renderer, _request())

    assert code == 0
    methods = [m.get("method") for m in client.sent]
    assert "chat.interrupt" not in methods
    queries = [
        r["params"].get("query")
        for r in client.sent
        if r.get("method") == "chat.send"
    ]
    assert "next message" in queries


async def test_ctrl_c_during_stream_still_cancels_and_exits_130(
    monkeypatch, interactive_env
):
    # A Ctrl+C pressed while the stream is active keeps the documented
    # behaviour: send chat.interrupt and exit with 130.
    def fire_ctrl_c():
        interactive_env["handler"](signal.SIGINT, None)

    monkeypatch.setattr("builtins.input", lambda prompt="": (_ for _ in ()).throw(AssertionError("no prompt expected")))
    delta = {"type": "event", "event": "chat.delta", "payload": {"text": "hi"}}
    client = _FakeClient([delta], on_recv=fire_ctrl_c)
    renderer = _StubRenderer()

    code = await _run_interactive_loop(client, renderer, _request())

    assert code == 130
    assert "chat.interrupt" in [m.get("method") for m in client.sent]


async def test_posix_handler_is_rearmed_after_message_reset(monkeypatch, interactive_env):
    # On POSIX the first Ctrl+C upgrades the handler to _on_second_sigint
    # (SIGTERM). Submitting a fresh message must re-arm the graceful
    # first-press handler, or the next Ctrl+C would kill the process without
    # the chat.interrupt path.
    loop = asyncio.get_running_loop()
    armed: list = []
    monkeypatch.setattr(loop, "add_signal_handler", lambda sig, handler: armed.append(handler))
    lines = iter(["next message", ""])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(lines))

    def fire_ctrl_c_once():
        if len(armed) == 1:
            armed[0]()

    client = _FakeClient([_status_done(), _status_done()], on_recv=fire_ctrl_c_once)
    renderer = _StubRenderer()

    code = await _run_interactive_loop(client, renderer, _request())

    assert code == 0
    assert [handler.__name__ for handler in armed] == [
        "_on_first_sigint",
        "_on_second_sigint",
        "_on_first_sigint",
    ]
