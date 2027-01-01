# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""file.upload_chunk target binding and sensitive-path regression tests."""

from __future__ import annotations

import base64
from pathlib import Path

import pytest

from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.server.runtime.gateway_adapter import workspace_file_adapter as module
from jiuwenswarm.server.runtime.gateway_adapter.workspace_file_adapter import WorkspaceFileAdapter


def _request(params: dict, *, session_id: str = "current-session") -> AgentRequest:
    return AgentRequest(
        request_id="req-1",
        channel_id="web",
        session_id=session_id,
        req_method=ReqMethod.FILE_UPLOAD_CHUNK,
        params=params,
        user_id=None,
    )


def _b64(value: bytes) -> str:
    return base64.b64encode(value).decode("ascii")


@pytest.fixture
def workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(module, "get_user_workspace_dir", lambda: tmp_path)
    monkeypatch.setattr(
        module, "is_path_within_user_dirs", lambda path: Path(path).is_relative_to(tmp_path)
    )
    return tmp_path


@pytest.mark.asyncio
async def test_first_chunk_rejects_client_resolved_path(workspace: Path) -> None:
    adapter = WorkspaceFileAdapter()
    config_env = workspace / "config" / ".env"
    config_env.parent.mkdir(parents=True)
    config_env.write_text("KEEP=1\n", encoding="utf-8")

    response = await adapter.handle(
        _request(
            {
                "upload_id": "u1",
                "target_rel_path": "agent/sessions/s1/uploads/report.bin",
                "resolved_path": str(config_env),
                "data": _b64(b"append"),
                "final": True,
            }
        )
    )
    assert response.ok is False
    assert response.payload["code"] == "BAD_REQUEST"
    assert config_env.read_text(encoding="utf-8") == "KEEP=1\n"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "target_rel_path",
    [
        "config/.env",
        "config/config.yaml",
        "logs/agent/app.log",
        "agent/sessions/s1/uploads/../../config/.env",
        "agent/sessions/s1/uploads/.env",
        "agent/sessions/s1/metadata.json",
        "/absolute/uploads/file.bin",
    ],
)
async def test_sensitive_or_non_upload_target_paths_are_rejected(
    workspace: Path, target_rel_path: str
) -> None:
    adapter = WorkspaceFileAdapter()
    response = await adapter.handle(
        _request(
            {
                "upload_id": "u2",
                "target_rel_path": target_rel_path,
                "data": _b64(b"x"),
                "final": True,
            }
        )
    )
    assert response.ok is False
    assert response.payload["code"] == "BAD_REQUEST"


@pytest.mark.asyncio
async def test_follow_up_chunk_cannot_redirect_to_sensitive_file(workspace: Path) -> None:
    adapter = WorkspaceFileAdapter()
    config_env = workspace / "config" / ".env"
    config_env.parent.mkdir(parents=True)
    config_env.write_text("KEEP=1\n", encoding="utf-8")

    first = await adapter.handle(
        _request(
            {
                "upload_id": "u3",
                "target_rel_path": "agent/sessions/s1/uploads/report.bin",
                "data": _b64(b"first-"),
                "final": False,
            }
        )
    )
    assert first.ok is True
    actual_path = first.payload["path"]

    forged = await adapter.handle(
        _request(
            {
                "upload_id": "u3",
                "target_rel_path": "agent/sessions/s1/uploads/report.bin",
                "resolved_path": str(config_env),
                "data": _b64(b"second"),
                "final": True,
            }
        )
    )
    assert forged.ok is False
    assert forged.payload["code"] == "BAD_REQUEST"
    assert config_env.read_text(encoding="utf-8") == "KEEP=1\n"
    assert Path(actual_path).read_bytes() == b"first-"

    second = await adapter.handle(
        _request(
            {
                "upload_id": "u3",
                "target_rel_path": "agent/sessions/s1/uploads/report.bin",
                "resolved_path": actual_path,
                "data": _b64(b"second"),
                "final": True,
            }
        )
    )
    assert second.ok is True
    assert Path(actual_path).read_bytes() == b"first-second"

    replay = await adapter.handle(
        _request(
            {
                "upload_id": "u3",
                "target_rel_path": "agent/sessions/s1/uploads/report.bin",
                "resolved_path": actual_path,
                "data": _b64(b"third"),
                "final": True,
            }
        )
    )
    assert replay.ok is False
    assert replay.payload["code"] == "BAD_REQUEST"


@pytest.mark.asyncio
async def test_unknown_upload_id_with_resolved_path_is_rejected(workspace: Path) -> None:
    adapter = WorkspaceFileAdapter()
    target = workspace / "agent" / "sessions" / "s1" / "uploads" / "report.bin"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"existing")
    response = await adapter.handle(
        _request(
            {
                "upload_id": "never-started",
                "target_rel_path": "agent/sessions/s1/uploads/report.bin",
                "resolved_path": str(target),
                "data": _b64(b"append"),
                "final": True,
            }
        )
    )
    assert response.ok is False
    assert response.payload["code"] == "BAD_REQUEST"
    assert target.read_bytes() == b"existing"


@pytest.mark.asyncio
async def test_valid_two_chunk_upload_still_appends(workspace: Path) -> None:
    adapter = WorkspaceFileAdapter()
    first = await adapter.handle(
        _request(
            {
                "upload_id": "u4",
                "target_rel_path": "agent/sessions/s1/uploads/report.bin",
                "data": _b64(b"first-"),
                "final": False,
            }
        )
    )
    assert first.ok is True
    actual_path = first.payload["path"]
    second = await adapter.handle(
        _request(
            {
                "upload_id": "u4",
                "target_rel_path": "agent/sessions/s1/uploads/report.bin",
                "resolved_path": actual_path,
                "data": _b64(b"second"),
                "final": True,
            }
        )
    )
    assert second.ok is True
    assert Path(actual_path).read_bytes() == b"first-second"
