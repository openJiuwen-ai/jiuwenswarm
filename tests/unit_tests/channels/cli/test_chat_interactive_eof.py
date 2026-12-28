# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Ctrl+D at an interactive prompt leaves the CLI loop cleanly (#8856)."""

from __future__ import annotations

import json
from unittest.mock import patch

import pytest

from jiuwenswarm.channels.cli.chat import _run_interactive_loop
from jiuwenswarm.channels.cli.gateway_client import GatewayClient
from jiuwenswarm.channels.cli.render import HumanRenderer


async def _connected_client(messages: list[dict]):
    class FakeWs:
        def __init__(self) -> None:
            self._idx = 0

        async def recv(self) -> str:
            if self._idx < len(messages):
                data = json.dumps(messages[self._idx])
                self._idx += 1
                return data
            return json.dumps({})

        async def send(self, _data) -> None:
            return None

        async def close(self) -> None:
            return None

    client = GatewayClient("ws://127.0.0.1:19001/tui")
    client.set_mock_ws(FakeWs())
    return client


@pytest.mark.asyncio
async def test_eof_at_the_interactive_prompt_returns_zero_without_an_answer_frame() -> None:
    question = {
        "request_id": "call-eof",
        "source": "ask_user_interrupt",
        "questions": [{"question": "Which?", "options": [{"label": "A"}]}],
    }
    client = await _connected_client([
        {"type": "event", "event": "chat.ask_user_question", "payload": question},
        {"type": "event", "event": "chat.final", "payload": {"content": "done"}},
    ])
    sent: list[dict] = []

    async def record(frame: dict) -> None:
        sent.append(frame)

    request = {
        "type": "req", "id": "r1", "method": "chat.send", "is_stream": True,
        "params": {"session_id": "s1", "query": "hi", "mode": "code.normal"},
    }
    with (
        patch.object(client, "send_request", record),
        patch("jiuwenswarm.channels.cli.chat.sys.stdin.isatty", return_value=True),
        patch("builtins.input", side_effect=EOFError),
    ):
        assert await _run_interactive_loop(client, HumanRenderer(), request) == 0

    assert [frame.get("method") for frame in sent if frame.get("id") == "call-eof"] == []
