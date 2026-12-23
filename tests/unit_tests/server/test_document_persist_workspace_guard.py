# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Workspace boundary checks for document.persist / media.persist in all editions."""

from __future__ import annotations

from pathlib import Path

import pytest

from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.server.runtime.gateway_adapter import workspace_file_adapter as module
from jiuwenswarm.server.runtime.gateway_adapter.workspace_file_adapter import WorkspaceFileAdapter


def _request(method: ReqMethod, params: object) -> AgentRequest:
    return AgentRequest(
        request_id="req-1",
        channel_id="web",
        session_id="sess-1",
        req_method=method,
        params=params,
        user_id=None,
    )


@pytest.fixture
def guard_context(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    data_root = tmp_path / ".jiuwenswarm"
    workspace = data_root / "profile" / "agent" / "workspace"
    workspace.mkdir(parents=True)
    sessions = data_root / "profile" / "agent" / "sessions"
    session_uploads = sessions / "sess-1" / "uploads"
    session_uploads.mkdir(parents=True)
    project_dir = tmp_path / "registered-project"
    project_dir.mkdir()

    config_secret = data_root / "config" / "config.yaml"
    config_secret.parent.mkdir(parents=True)
    config_secret.write_text("api_key: secret", encoding="utf-8")
    dotenv_secret = data_root / ".env"
    dotenv_secret.write_text("TOKEN=secret", encoding="utf-8")
    other_session_file = sessions / "sess-2" / "uploads" / "other.txt"
    other_session_file.parent.mkdir(parents=True)
    other_session_file.write_text("OTHER SESSION", encoding="utf-8")
    outside = tmp_path / "outside" / "secret.txt"
    outside.parent.mkdir()
    outside.write_text("SECRET", encoding="utf-8")

    import jiuwenswarm.enterprise as enterprise

    monkeypatch.setattr(enterprise, "is_enterprise", lambda: False)
    monkeypatch.setattr(module, "get_agent_workspace_dir", lambda: workspace)
    monkeypatch.setattr(module, "get_agent_sessions_dir", lambda: sessions)
    monkeypatch.setattr(module, "_list_registered_project_dirs", lambda: [project_dir.resolve()])

    calls = []

    def fake_persist(normalized, session_id):
        calls.append(("document", normalized, session_id))
        normalized["documents"] = [{"path": str(workspace / "ok.md")}]
        normalized["forbidden_formats"] = [".exe"]

    def fake_media(normalized, session_id):
        calls.append(("media", normalized, session_id))
        normalized["media_items"] = [{"type": "image", "path": str(session_uploads / "ok.png")}]

    monkeypatch.setattr(module, "persist_and_parse_documents", fake_persist)
    monkeypatch.setattr(module, "normalize_chat_media_attachments", fake_media)
    return {
        "data_root": data_root,
        "workspace": workspace,
        "sessions": sessions,
        "session_uploads": session_uploads,
        "project_dir": project_dir,
        "config_secret": config_secret,
        "dotenv_secret": dotenv_secret,
        "other_session_file": other_session_file,
        "outside": outside,
        "calls": calls,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("key", ["path", "original_path", "originalPath"])
@pytest.mark.parametrize("secret_name", ["config_secret", "dotenv_secret", "other_session_file", "outside"])
async def test_document_persist_rejects_non_business_paths(guard_context, key, secret_name):
    ctx = guard_context
    response = await WorkspaceFileAdapter().handle(
        _request(
            ReqMethod.DOCUMENT_PERSIST,
            {"documents": [{"filename": "secret.txt", key: str(ctx[secret_name])}]},
        )
    )
    assert response.ok is False
    assert response.payload["code"] == "FORBIDDEN"
    assert ctx["calls"] == []


@pytest.mark.asyncio
async def test_media_persist_rejects_data_root_and_outside_paths(guard_context):
    ctx = guard_context
    for secret in (ctx["config_secret"], ctx["outside"], ctx["other_session_file"]):
        response = await WorkspaceFileAdapter().handle(
            _request(
                ReqMethod.MEDIA_PERSIST,
                {"media_items": [{"type": "image", "path": str(secret)}]},
            )
        )
        assert response.ok is False
        assert response.payload["code"] == "FORBIDDEN"
    assert ctx["calls"] == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "raw_path",
    ["agent/../../outside/secret.txt", "../outside/secret.txt", "documents/ok.md"],
)
async def test_document_persist_rejects_relative_paths(guard_context, raw_path):
    ctx = guard_context
    response = await WorkspaceFileAdapter().handle(
        _request(
            ReqMethod.DOCUMENT_PERSIST,
            {"documents": [{"filename": "x.md", "path": raw_path}]},
        )
    )
    assert response.ok is False
    assert response.payload["code"] == "FORBIDDEN"
    assert ctx["calls"] == []


@pytest.mark.asyncio
async def test_document_persist_allows_business_roots(guard_context):
    ctx = guard_context
    workspace_file = ctx["workspace"] / "ok.md"
    workspace_file.write_text("# ok", encoding="utf-8")
    upload_file = ctx["session_uploads"] / "ok.md"
    upload_file.write_text("# upload", encoding="utf-8")
    project_file = ctx["project_dir"] / "ok.md"
    project_file.write_text("# project", encoding="utf-8")
    for file_path in (workspace_file, upload_file, project_file):
        response = await WorkspaceFileAdapter().handle(
            _request(
                ReqMethod.DOCUMENT_PERSIST,
                {"documents": [{"filename": file_path.name, "path": str(file_path)}]},
            )
        )
        assert response.ok is True, file_path
    assert len(ctx["calls"]) == 3


@pytest.mark.asyncio
async def test_document_persist_rejects_symlink_escape(guard_context):
    ctx = guard_context
    link = ctx["workspace"] / "escape.yaml"
    try:
        link.symlink_to(ctx["config_secret"])
    except OSError as exc:
        pytest.skip(f"symlink unavailable: {exc}")
    response = await WorkspaceFileAdapter().handle(
        _request(
            ReqMethod.DOCUMENT_PERSIST,
            {"documents": [{"filename": "escape.yaml", "path": str(link)}]},
        )
    )
    assert response.ok is False
    assert response.payload["code"] == "FORBIDDEN"
    assert ctx["calls"] == []


@pytest.mark.asyncio
async def test_document_persist_allows_base64_without_path(guard_context):
    ctx = guard_context
    response = await WorkspaceFileAdapter().handle(
        _request(
            ReqMethod.DOCUMENT_PERSIST,
            {"documents": [{"filename": "ok.md", "base64_data": "IyBvaw=="}]},
        )
    )
    assert response.ok is True
    assert len(ctx["calls"]) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("method", [ReqMethod.DOCUMENT_PERSIST, ReqMethod.MEDIA_PERSIST])
async def test_non_dict_params_are_normalized(guard_context, method):
    ctx = guard_context
    response = await WorkspaceFileAdapter().handle(_request(method, ["not", "a", "dict"]))
    assert response.ok is True
    assert len(ctx["calls"]) == 1


@pytest.mark.asyncio
async def test_enterprise_document_persist_checks_tenant_root(guard_context, monkeypatch):
    ctx = guard_context
    import jiuwenswarm.enterprise as enterprise
    from jiuwenswarm.enterprise.tenant.tenant_context import TenantContext

    tenant_root = ctx["data_root"] / "tenant"
    tenant_file = tenant_root / "agent" / "workspace" / "ok.md"
    tenant_file.parent.mkdir(parents=True)
    tenant_file.write_text("# tenant ok", encoding="utf-8")
    monkeypatch.setattr(enterprise, "is_enterprise", lambda: True)
    monkeypatch.setattr(TenantContext, "current_tenant_root", staticmethod(lambda: tenant_root))

    allowed = await WorkspaceFileAdapter().handle(
        _request(
            ReqMethod.DOCUMENT_PERSIST,
            {"documents": [{"filename": "ok.md", "path": str(tenant_file)}]},
        )
    )
    assert allowed.ok is True

    for key in ("path", "original_path", "originalPath"):
        denied = await WorkspaceFileAdapter().handle(
            _request(
                ReqMethod.DOCUMENT_PERSIST,
                {
                    "documents": [
                        {
                            "filename": "secret.txt",
                            "path": str(tenant_file),
                            key: str(ctx["outside"]),
                        }
                    ]
                },
            )
        )
        assert denied.ok is False
        assert denied.payload["code"] == "FORBIDDEN"


@pytest.mark.asyncio
async def test_enterprise_rejects_when_tenant_root_missing(guard_context, monkeypatch):
    ctx = guard_context
    import jiuwenswarm.enterprise as enterprise
    from jiuwenswarm.enterprise.tenant.tenant_context import TenantContext

    monkeypatch.setattr(enterprise, "is_enterprise", lambda: True)
    monkeypatch.setattr(TenantContext, "current_tenant_root", staticmethod(lambda: None))
    response = await WorkspaceFileAdapter().handle(
        _request(
            ReqMethod.DOCUMENT_PERSIST,
            {"documents": [{"filename": "ok.md", "path": str(ctx["workspace"] / "ok.md")}]},
        )
    )
    assert response.ok is False
    assert response.payload["code"] == "FORBIDDEN"
