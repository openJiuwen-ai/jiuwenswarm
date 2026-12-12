"""Exercise TUI RPC scope, file access and persisted plugin selection."""

import pytest

from jiuwenswarm.agents.harness.common.memory import document_rpc as rpc
from jiuwenswarm.agents.harness.common.memory.plugin import MEMORY_PLUGIN_ID
from jiuwenswarm.server.runtime import extension_package_manager as packages
from jiuwenswarm.server.runtime import managed_memory_http as managed


@pytest.fixture
def environment(monkeypatch, tmp_path):
    metadata = {"mode": "agent.code.normal", "project_dir": str(tmp_path / "project"), "agent_group_name": "engineering"}
    config = {"memory": {"builtin": {"provider": "jiuwen", "jiuwen": {"agent_id": "main_agent"}}}}
    saved = {"plugin_names": ["other"], "mcp": ["connector"], "agent_template_name": "custom"}
    monkeypatch.setattr(rpc, "get_session_metadata", lambda *args, **kwargs: metadata.copy())
    monkeypatch.setattr(rpc, "get_session_equipment", lambda *args, **kwargs: saved.copy())
    monkeypatch.setattr(rpc, "save_session_equipment", lambda session_id, **kwargs: saved.update(kwargs))
    monkeypatch.setattr(rpc, "get_config", lambda: config)
    monkeypatch.setattr(managed, "_memory_root", lambda: tmp_path / "managed")
    monkeypatch.setattr(managed, "bundled_memory_http_config", lambda: (config, {}))
    monkeypatch.setattr(managed.managed_memory_http, "collective_owner", lambda: ("local", "", "developer"))
    monkeypatch.setattr(packages, "is_plugin_allowed", lambda name: True)
    monkeypatch.setattr("jiuwenswarm.enterprise.is_enterprise", lambda: False)
    return metadata, saved


@pytest.mark.parametrize("mode", ["agent.work.normal", "agent.code.plan", "team.work.plan", "team.code.normal"])
async def test_document_scope_and_five_management_operations(environment, mode, tmp_path):
    metadata, saved = environment
    metadata["mode"] = mode
    params = {"session_id": "tui-one", "project_dir": "/untrusted", "mode": "agent.work.normal"}
    scope = rpc.resolve_document_scope(params)
    assert scope.mode == mode and scope.project_dir == metadata["project_dir"]
    assert bool(scope.team) == mode.startswith("team.")
    projects = [path for path, kind in scope.documents if kind == "document_project"]
    assert len(projects) == 2
    assert scope.root / "memory" / scope.project / "MEMORY.md" in projects
    profile = scope.root / "USER.md"
    profile.parent.mkdir(parents=True)
    profile.write_text("偏好清晰的文档", encoding="utf-8")
    project = next(path for path, kind in scope.documents if kind == "document_project")
    daily = project.parent / "daily_memory" / "2026-12-07.md"
    daily.parent.mkdir(parents=True)
    daily.write_text("Daily fact", encoding="utf-8")
    listed = await rpc.handle_document_memory("memory.list", str(tmp_path), params)
    assert {str(profile), str(project), str(daily)} <= {item["path"] for item in listed["files"]}
    status = await rpc.handle_document_memory("memory.status", str(tmp_path), params)
    assert status["project_memory"]["total_chars"] == len("偏好清晰的文档Daily fact")
    assert status["project"] == scope.project and status["team"] == scope.team
    edited = await rpc.handle_document_memory("memory.edit", str(tmp_path), {**params, "path": str(project)})
    assert edited["editable"] and not edited["exists"]
    opened = await rpc.handle_document_memory("memory.open", str(tmp_path), params)
    assert str(project.parent) in {item["path"] for item in opened["directories"]}
    for enabled in (True, False, True):
        await rpc.handle_document_memory("memory.toggle", str(tmp_path), {**params, "key": "memory_enabled", "value": enabled})
        assert (MEMORY_PLUGIN_ID in saved["plugin_names"]) is enabled
        assert "other" in saved["plugin_names"] and saved["mcp"] == ["connector"]
        assert saved["agent_template_name"] == "custom"


async def test_edit_cannot_escape_scope_or_follow_symlink(environment, tmp_path):
    scope = rpc.resolve_document_scope({"session_id": "tui"})
    scope.root.mkdir()
    outside = tmp_path / "private.md"
    outside.write_text("private")
    (scope.root / "USER.md").symlink_to(outside)
    for path in (str(outside), "../private.md", "USER.md"):
        result = await rpc.handle_document_memory("memory.edit", "", {"session_id": "tui", "path": path})
        assert not result["editable"] and not result["content_preview"]
    assert outside.read_text() == "private"
    project = next(path for path, kind in scope.documents if kind == "document_project")
    project.parent.parent.mkdir(parents=True)
    project.parent.symlink_to(tmp_path, target_is_directory=True)
    opened = await rpc.handle_document_memory("memory.open", "", {"session_id": "tui"})
    assert str(project.parent) not in {item["path"] for item in opened["directories"]}


def test_context_change_preserves_profile_but_changes_project_and_team(environment):
    metadata, _ = environment
    metadata["mode"] = "team.code.normal"
    first = rpc.resolve_document_scope({"session_id": "one"})
    metadata.update(project_dir="/another/project", agent_group_name="another-team")
    second = rpc.resolve_document_scope({"session_id": "two"})
    assert first.documents[0] == second.documents[0]
    assert first.project != second.project and first.team != second.team


async def test_missing_session_and_unavailable_plugin_fail(environment, monkeypatch):
    for value in ("true", 1, None):
        with pytest.raises(TypeError, match="boolean"):
            await rpc.handle_document_memory(
                "memory.toggle", "", {"session_id": "tui", "key": "memory_enabled", "value": value},
            )
    with pytest.raises(ValueError, match="session"):
        await rpc.handle_document_memory("memory.list", "", {})
    monkeypatch.setattr(packages, "is_plugin_allowed", lambda name: False)
    with pytest.raises(ValueError, match="disabled"):
        await rpc.handle_document_memory("memory.toggle", "", {"session_id": "tui", "key": "memory_enabled", "value": True})


@pytest.mark.parametrize("method", ["memory.list", "memory.edit", "memory.status", "memory.toggle", "memory.open"])
async def test_local_connection_does_not_manage_legacy_documents(environment, monkeypatch, method):
    _, saved = environment
    before = saved.copy()
    monkeypatch.setattr(managed, "bundled_memory_uses_local", lambda config: True)
    with pytest.raises(ValueError, match="Local document management"):
        await rpc.handle_document_memory(method, "", {"session_id": "tui"})
    assert saved == before
