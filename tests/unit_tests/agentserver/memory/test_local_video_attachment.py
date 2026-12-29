# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Only transfer verified Web uploads through the Local installation's session."""

import json
from importlib.metadata import version
from importlib.util import find_spec
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from jiuwenswarm.server.runtime.attachments import memory_video, video_attachments


@pytest.fixture
def attachment(tmp_path, monkeypatch):
    monkeypatch.setattr(video_attachments, "get_agent_sessions_dir", lambda: tmp_path)
    path = tmp_path / "web_one" / "uploads" / "片段 1.mp4"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"video bytes")
    return path


@pytest.mark.asyncio
async def test_only_current_session_files_can_be_forwarded(attachment):
    client = SimpleNamespace(open_portal=AsyncMock())
    for session, uri in (
        ("web_two", attachment.as_uri()),
        (None, attachment.as_uri()),
        ("web_one", attachment.as_uri() + "?alias"),
        ("web_one", attachment.parent.parent.as_uri() + "/other.mp4"),
    ):
        assert await memory_video.submit_chat_video(client, None, session, {"uri": uri}) is None
    alias = attachment.with_name("alias.mp4")
    alias.hardlink_to(attachment)
    assert await memory_video.submit_chat_video(client, None, "web_one", {"uri": alias.as_uri()}) is None
    client.open_portal.assert_not_called()


@pytest.mark.asyncio
async def test_installed_local_video_discovery(attachment, tmp_path, caplog):
    """Exercise the installed discovery imports even with the text-only pin."""
    client = SimpleNamespace(open_portal=AsyncMock())
    result = await memory_video.submit_chat_video(
        client, None, "web_one", {"uri": attachment.as_uri()}, local_home=str(tmp_path / "empty"),
    )
    if find_spec("jiuwen_memory_entry.local") is None:
        assert version("JiuwenMemory") == "0.2.2"
        expected = "JiuwenMemory Local discovery is unavailable"
    else:
        expected = "Local Memory service unavailable"
    response = json.loads(result)
    assert response["success"] is False
    assert expected in response["error"] and expected in caplog.text
    assert str(tmp_path) not in result + caplog.text
    client.open_portal.assert_not_called()


@pytest.fixture
def local_listener(tmp_path, monkeypatch):
    origin = "http://127.0.0.1:50001"
    if find_spec("jiuwen_memory_entry.local") is None:
        # Exercise the upload protocol separately on the text-only release.
        monkeypatch.setattr(memory_video, "_local_origin", lambda home: origin)
        return origin

    from jiuwen_memory_entry.local import discovery
    from jiuwen_memory_entry.local.home import resolve_home

    monkeypatch.setenv("JIUWEN_MEMORY_HOME", str(tmp_path / "memory"))
    home = resolve_home()
    listener = discovery.Discovery(
        pid=1, port=50001, protocol=1, instance_nonce="test", home=str(home.root), started_at=0.0,
    )
    discovery.write_discovery(home, listener)
    monkeypatch.setattr(discovery, "probe", lambda entry: entry == listener)
    return origin


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["success", "disabled", "wrong_origin", "failure"])
async def test_local_video_transfer(attachment, local_listener, monkeypatch, caplog, stage):
    origin = local_listener
    target = "http://127.0.0.1:50002" if stage == "wrong_origin" else origin
    client = SimpleNamespace(open_portal=AsyncMock(return_value=target + "/#access=private"))
    scope = object()
    actions = []

    def respond(request):
        action = request.url.path.split("/")[-1]
        actions.append(action)
        assert request.headers["Origin"] == origin
        if action == "bootstrap":
            assert json.loads(request.content)["token"] == "private"
            return httpx.Response(200, json={"session_token": "browser"})
        assert request.headers["X-Memory-Portal-Session"] == "browser"
        if action == "capabilities":
            return httpx.Response(200, json={
                "parse_enabled": stage != "disabled", "upload_enabled": True, "max_bytes": 1000,
            })
        if action == "resources":
            assert json.loads(request.content) == {"name": attachment.name, "size": 11, "project": "default"}
            return httpx.Response(200, json={"id": "a" * 32})
        if action == "content":
            assert request.method == "PUT" and request.read() == attachment.read_bytes()
            return httpx.Response(503 if stage == "failure" else 200, text="private")
        assert action == "ingest"
        return httpx.Response(200, json={"job_id": "job", "parse_state": "pending", "reused": False})

    real_client = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **kw: real_client(transport=httpx.MockTransport(respond), **kw))
    result = await memory_video.submit_chat_video(
        client, scope, "web_one", {"uri": attachment.as_uri(), "project": "default"},
    )
    client.open_portal.assert_awaited_once_with(scope)
    expected = ["bootstrap", "capabilities", "resources", "content", "ingest"]
    assert actions == expected[:{"success": 5, "failure": 4, "wrong_origin": 0, "disabled": 2}[stage]]
    if stage == "success":
        assert json.loads(result) == {"job_id": "job", "status": "pending", "reused": False}
    else:
        assert json.loads(result)["success"] is False
    assert "private" not in result + caplog.text
