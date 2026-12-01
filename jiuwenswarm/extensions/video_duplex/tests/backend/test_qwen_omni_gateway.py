from __future__ import annotations

import asyncio
import json

import pytest
from starlette.websockets import WebSocketState

from jiuwenswarm.extensions.video_duplex.backend import qwen_omni_gateway, doubao_realtime, realtime_gateway


def test_qwen_config_adds_model_query_and_preserves_existing_query(monkeypatch) -> None:
    monkeypatch.setenv(
        "QWEN_OMNI_REALTIME_URL",
        "wss://workspace.example/api-ws/v1/realtime?region=beijing",
    )
    monkeypatch.setenv("QWEN_OMNI_API_KEY", "secret")
    monkeypatch.setenv("QWEN_OMNI_MODEL_NAME", "qwen3.5-omni-flash-realtime")

    config = qwen_omni_gateway.QwenOmniRealtimeConfig.from_environment()

    assert config.upstream_with_model() == (
        "wss://workspace.example/api-ws/v1/realtime"
        "?region=beijing&model=qwen3.5-omni-flash-realtime"
    )


@pytest.mark.parametrize("blank", [None, "", "   "])
def test_qwen_uses_defaults_for_blank_optional_fields(monkeypatch, blank) -> None:
    monkeypatch.setenv("QWEN_OMNI_API_KEY", "secret")
    for name in ("QWEN_OMNI_REALTIME_URL", "QWEN_OMNI_MODEL_NAME", "QWEN_OMNI_VOICE"):
        if blank is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, blank)
    config = qwen_omni_gateway.QwenOmniRealtimeConfig.from_environment()
    defaults = qwen_omni_gateway.FIELD_DEFAULTS
    assert config.upstream_url == defaults["qwen_omni_realtime_url"]
    assert config.model == defaults["qwen_omni_model"]
    assert config.voice == defaults["qwen_omni_voice"]
    config.validate()


class _BrowserSocket:
    def __init__(self) -> None:
        self.client_state = WebSocketState.CONNECTING
        self.sent: list[dict] = []
        self.closed: tuple[int, str] | None = None
        self._receive_count = 0

    async def accept(self) -> None:
        self.client_state = WebSocketState.CONNECTED

    async def receive(self) -> dict:
        if self._receive_count == 0:
            self._receive_count += 1
            return {"type": "websocket.receive", "text": json.dumps({"type": "session.update"})}
        await asyncio.Future()

    async def send_text(self, message: str) -> None:
        self.sent.append(json.loads(message))

    async def send_bytes(self, _message: bytes) -> None:
        raise AssertionError("unexpected binary upstream event")

    async def close(self, code: int = 1000, reason: str = "") -> None:
        self.closed = (code, reason)
        self.client_state = WebSocketState.DISCONNECTED


class _UpstreamSocket:
    def __init__(self) -> None:
        self.close_code = 1000
        self.close_reason = ""
        self.sent: list[str | bytes] = []
        self._sent = asyncio.Event()
        self._yielded = False

    async def send(self, message: str | bytes) -> None:
        self.sent.append(message)
        self._sent.set()

    def __aiter__(self):
        return self

    async def __anext__(self) -> str:
        if self._yielded:
            raise StopAsyncIteration
        await self._sent.wait()
        self._yielded = True
        return json.dumps({"type": "session.created"})


class _UpstreamContext:
    def __init__(self, socket: _UpstreamSocket) -> None:
        self.socket = socket

    async def __aenter__(self) -> _UpstreamSocket:
        return self.socket

    async def __aexit__(self, *_args) -> None:
        return None


@pytest.mark.asyncio
@pytest.mark.parametrize("doubao", [False, True])
async def test_gateway_injects_authorization_and_relays_both_directions(monkeypatch, doubao) -> None:
    monkeypatch.setenv("QWEN_OMNI_REALTIME_URL", "wss://workspace.example/realtime")
    monkeypatch.setenv("QWEN_OMNI_API_KEY", "private-key")
    monkeypatch.setenv("QWEN_OMNI_MODEL_NAME", "qwen3.5-omni-flash-realtime")
    monkeypatch.setenv("DOUBAO_REALTIME_API_KEY", "private-seed-key")
    browser = _BrowserSocket()
    upstream = _UpstreamSocket()
    connect_call = {}

    def fake_connect(url, **kwargs):
        connect_call.update({"url": url, **kwargs})
        return _UpstreamContext(upstream)

    monkeypatch.setattr(realtime_gateway.websockets, "connect", fake_connect)

    if doubao:
        await doubao_realtime.serve_websocket(browser)
        assert connect_call["url"] == "wss://openspeech.bytedance.com/api/v3/realtime"
        assert connect_call["additional_headers"] == {"X-Api-Key": "private-seed-key"}
    else:
        await qwen_omni_gateway.serve_qwen_omni_websocket(browser)
        assert connect_call["url"].endswith("?model=qwen3.5-omni-flash-realtime")
        assert connect_call["additional_headers"] == {"Authorization": "Bearer private-key"}
    assert json.loads(upstream.sent[0]) == {"type": "session.update"}
    assert browser.sent[0] == {"type": "session.created"}
    provider = "doubao" if doubao else "qwen"
    assert browser.sent[-1]["error"]["code"] == f"{provider}_gateway_upstream_closed"
    assert browser.closed == (1000, "")


@pytest.mark.asyncio
@pytest.mark.parametrize("code,expected", [(1000, 1000), (1006, 1011), (1011, 1011)])
async def test_gateway_preserves_upstream_close_and_redacts_reason(monkeypatch, code, expected):
    monkeypatch.setenv("QWEN_OMNI_REALTIME_URL", "wss://workspace.example/realtime")
    monkeypatch.setenv("QWEN_OMNI_API_KEY", "private-key")
    monkeypatch.setenv("QWEN_OMNI_MODEL_NAME", "test-model")
    browser = _BrowserSocket()
    upstream = _UpstreamSocket()
    upstream.close_code = code
    upstream.close_reason = "upstream private-key ended " + "关闭" * 100
    monkeypatch.setattr(realtime_gateway.websockets, "connect", lambda *_a, **_k: _UpstreamContext(upstream))
    await qwen_omni_gateway.serve_qwen_omni_websocket(browser)
    assert browser.closed[0] == expected
    assert "private-key" not in browser.closed[1]
    assert "upstream" in browser.closed[1]
    assert len(browser.closed[1].encode("utf-8")) <= 123


@pytest.mark.asyncio
@pytest.mark.parametrize("code,reason", [(1000, "quota exhausted"), (1011, "quota exhausted private-key")])
async def test_gateway_preserves_remote_close_reason_without_credentials(monkeypatch, code, reason):
    from websockets.exceptions import ConnectionClosedError
    from websockets.frames import Close

    monkeypatch.setenv("QWEN_OMNI_REALTIME_URL", "wss://workspace.example/realtime")
    monkeypatch.setenv("QWEN_OMNI_API_KEY", "private-key")
    monkeypatch.setenv("QWEN_OMNI_MODEL_NAME", "test-model")

    class ClosingUpstream(_UpstreamSocket):
        def __init__(self):
            super().__init__()
            self.close_code = code
            self.close_reason = reason

        async def __anext__(self):
            if code != 1000:
                raise ConnectionClosedError(Close(code, reason), None)
            raise StopAsyncIteration

    browser = _BrowserSocket()
    monkeypatch.setattr(realtime_gateway.websockets, "connect",
                        lambda *args, **kwargs: _UpstreamContext(ClosingUpstream()))
    await qwen_omni_gateway.serve_qwen_omni_websocket(browser)
    message = browser.sent[-1]["error"]["message"]
    assert "quota exhausted" in message
    assert "private-key" not in message
