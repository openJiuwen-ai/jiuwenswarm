"""Connection checks use saved settings and never request media."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from jiuwenswarm.extensions.video_duplex.backend import connection_check as check


class AsyncContext:
    def __init__(self, value):
        self.value = value
        self.closed = False

    async def __aenter__(self):
        return self.value

    async def __aexit__(self, *args):
        self.closed = True


@pytest.mark.parametrize("event,success", [
    ('{"type":"session.updated"}', True),
    ('{"type":"error","error":{"message":"secret detail"}}', False),
])
async def test_qwen_checks_session_and_closes_socket(monkeypatch, event, success):
    monkeypatch.setenv("VIDEO_LIVE_MODE", "realtime")
    monkeypatch.setenv("VIDEO_REALTIME_PROVIDER", "qwen_omni")
    monkeypatch.setenv("QWEN_OMNI_REALTIME_URL", "wss://example.test/realtime")
    monkeypatch.setenv("QWEN_OMNI_MODEL_NAME", "test-model")
    monkeypatch.setenv("QWEN_OMNI_API_KEY", "test-key")
    connection = AsyncContext(SimpleNamespace(send=AsyncMock(), recv=AsyncMock(return_value=event)))
    calls = []

    def connect(url, **kwargs):
        calls.append((url, kwargs))
        return connection

    monkeypatch.setattr(check.websockets, "connect", connect)
    if success:
        await check.check_saved_connection()
    else:
        with pytest.raises(ValueError, match="provider rejected"):
            await check.check_saved_connection()
    assert connection.closed
    assert calls[0][0] == "wss://example.test/realtime?model=test-model"
    assert calls[0][1]["additional_headers"] == {"Authorization": "Bearer test-key"}


async def test_qwen_created_does_not_hide_later_untyped_access_denied(monkeypatch):
    monkeypatch.setattr(check, "settings_payload", lambda **_: {"values": {"video_live_provider": "qwen_omni"}})
    monkeypatch.setenv("QWEN_OMNI_REALTIME_URL", "wss://example.test/realtime")
    monkeypatch.setenv("QWEN_OMNI_MODEL_NAME", "test-model")
    monkeypatch.setenv("QWEN_OMNI_API_KEY", "test-key")
    socket = SimpleNamespace(send=AsyncMock(), recv=AsyncMock(side_effect=[
        '{"type":"session.created"}',
        '{"code":"AccessDenied.Unpurchased","message":"Model denied test-key"}',
    ]))
    connection = AsyncContext(socket)
    monkeypatch.setattr(check.websockets, "connect", lambda *args, **kwargs: connection)
    with pytest.raises(ValueError, match="AccessDenied.Unpurchased") as error:
        await check.check_saved_connection()
    assert "test-key" not in str(error.value)
    assert connection.closed
