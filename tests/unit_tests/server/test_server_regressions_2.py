# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Consolidated regression tests (merged from 2 small test modules)."""

from jiuwenswarm.enterprise.tenant.tenant_context import TenantContext
from types import SimpleNamespace
from unittest.mock import Mock
import pytest
from jiuwenswarm.server.http_invoke import _request_tenant_scope
from jiuwenswarm.common import paths
from jiuwenswarm.common import projectless_workspace


# --- from test_enterprise_projectless_workspace.py ---

def test_enterprise_task_roots_are_tenant_scoped_and_stable(tmp_path, monkeypatch):
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    monkeypatch.delenv("JIUWENSWARM_TASKS_DIR", raising=False)
    monkeypatch.delenv("JIUWENSWARM_TASK_REGISTRY_DIR", raising=False)
    monkeypatch.setattr(paths, "get_user_workspace_dir", lambda: tmp_path)
    with TenantContext.scoped("group::bot::admin"):
        admin = projectless_workspace.get_projectless_task_workspace("same-session")
        assert admin.root_dir.is_relative_to(paths.get_default_project_workspace_dir())
    with TenantContext.scoped("group::bot::user1"):
        user = projectless_workspace.get_projectless_task_workspace("same-session")
        assert user.root_dir.is_relative_to(paths.get_default_project_workspace_dir())
        assert user == projectless_workspace.get_projectless_task_workspace("same-session")
    with TenantContext.scoped("group::bot::admin"):
        assert admin == projectless_workspace.get_projectless_task_workspace("same-session")
    assert admin.root_dir != user.root_dir

def test_personal_documents_and_explicit_override_are_unchanged(tmp_path, monkeypatch):
    monkeypatch.setenv("JIUWENSWARM_EDITION", "personal")
    monkeypatch.delenv("JIUWENSWARM_TASKS_DIR", raising=False)
    monkeypatch.setattr(projectless_workspace, "_get_documents_dir", lambda: tmp_path)
    assert projectless_workspace.get_projectless_tasks_dir() == tmp_path / "JiuwenSwarm"
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    monkeypatch.setenv("JIUWENSWARM_TASKS_DIR", str(tmp_path / "explicit"))
    assert projectless_workspace.get_projectless_tasks_dir() == tmp_path / "explicit"

# --- from test_hub_catalog_control.py ---

@pytest.mark.asyncio
async def test_missing_http_method_keeps_existing_scope_behavior():
    lookup = Mock(return_value=None)
    ctx = SimpleNamespace(
        request=SimpleNamespace(req_method=None, user_id="", metadata={}),
        services=SimpleNamespace(execution_runtime=lookup),
    )
    async with _request_tenant_scope(ctx):
        pass
    lookup.assert_called_once_with()

