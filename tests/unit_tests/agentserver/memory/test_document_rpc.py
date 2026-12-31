"""Exercise TUI RPC scope, file access and persisted plugin selection."""

import json
from dataclasses import replace
from unittest.mock import AsyncMock, Mock

import pytest
import yaml

from jiuwenswarm.agents.harness.common.memory import document_rpc as rpc
from jiuwenswarm.server.runtime import extension_package_manager as packages
from jiuwenswarm.server.runtime import managed_memory_http as managed


@pytest.mark.parametrize("method", ["memory.status", "memory.list", "memory.edit"])
async def test_disabled_managed_local_never_starts_for_documents(monkeypatch, method):
    from jiuwenswarm.common import config as host_config
    from jiuwenswarm.server.runtime import memory_service

    config = {"memory": {"plugin": {"enabled": False}, "builtin": {"jiuwen": {"mode": "local", "managed": True}}}}
    monkeypatch.setattr(host_config, "get_config_raw", lambda: config)
    monkeypatch.setattr(rpc, "get_config", lambda: config)
    monkeypatch.setattr(rpc, "get_session_metadata", lambda *a, **kw: {"mode": "agent.code.normal"})
    monkeypatch.setattr("jiuwenswarm.enterprise.is_enterprise", lambda: False)
    monkeypatch.setattr(managed, "bundled_memory_http_config", lambda: (config, {}))
    monkeypatch.setattr(managed, "bundled_memory_uses_local", lambda _: True)
    owner = memory_service.BundledMemoryService()
    monkeypatch.setattr(memory_service, "bundled_memory_service", owner)
    start = AsyncMock()
    monkeypatch.setattr(owner, "_start", start)
    request = rpc.handle_document_memory(method, "", {"session_id": "tui"})
    if method == "memory.status":
        assert "disabled" in (await request)["document_error"]
    else:
        with pytest.raises(ValueError, match="disabled"):
            await request
    start.assert_not_awaited()


@pytest.fixture(params=["managed", "local"])
def environment(monkeypatch, tmp_path, request):
    metadata = {"mode": "agent.code.normal", "project_dir": str(tmp_path / "project"), "agent_group_name": "engineering"}
    config = {"memory": {"builtin": {"provider": "jiuwen", "jiuwen": {"agent_id": "main_agent"}}}}
    saved = {"plugin_names": ["other"], "mcp": ["connector"], "agent_template_name": "custom"}
    monkeypatch.setattr(rpc, "get_session_metadata", lambda *args, **kwargs: metadata.copy())
    monkeypatch.setattr(rpc, "update_session_metadata", lambda **kwargs: metadata.update(kwargs))
    monkeypatch.setattr(rpc, "get_config", lambda: config)
    monkeypatch.setattr(managed, "_memory_root", lambda: tmp_path / "managed")
    monkeypatch.setattr(managed, "bundled_memory_http_config", lambda: (config, {}))
    monkeypatch.setattr(managed.managed_memory_http, "collective_owner", lambda: ("local", "", "developer"))
    monkeypatch.setattr(packages, "is_plugin_allowed", lambda name: True)
    monkeypatch.setattr("jiuwenswarm.enterprise.is_enterprise", lambda: False)
    use_local = request.param == "local"
    monkeypatch.setattr(managed, "bundled_memory_uses_local", lambda config: use_local)
    if use_local:
        pytest.importorskip("jiuwen_memory_entry.local.install")
        from jiuwen_memory_entry.local import client, discovery
        from jiuwenswarm.common import config as host_config

        config["memory"]["builtin"]["jiuwen"].update(mode="local", managed=False, install_id="swarm-test")
        monkeypatch.setattr(host_config, "get_config_raw", lambda: config)
        home = tmp_path / "local-home"
        home.mkdir()
        root = tmp_path / "local-documents"
        (home / "service.yaml").write_text(yaml.safe_dump({"memory_api": {
            "markdown_store": {"default": {"target": "local", "params": {"root": str(root)}}},
        }}))
        token = home / "installs" / "swarm-test" / "token"
        token.parent.mkdir(parents=True)
        token.write_text("test-token")
        token.with_name("install.json").write_text(json.dumps({
            "host": "jiuwenswarm", "state": "connected", "connector_id": "swarm-connector",
        }), encoding="utf-8")
        monkeypatch.setenv("JIUWEN_MEMORY_HOME", str(home))
        monkeypatch.setattr(discovery, "ensure_service", Mock(side_effect=AssertionError("Unexpected start")))
        monkeypatch.setattr(discovery, "live_discovery", lambda home: discovery.Discovery(
            port=12345, pid=1, instance_nonce="test", protocol=1, home=home.canonical, started_at=0,
        ))
        monkeypatch.setattr(client.ServiceClient, "status", lambda self: {
            "connector_id": "swarm-connector", "instance_nonce": "test",
            "collective_document": True, "actor": {"agent": ""},
        })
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
        assert environment[0]["agent_memory_enabled"] is enabled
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
    assert (await rpc.handle_document_memory(
        "memory.toggle", "", {"session_id": "tui", "key": "memory_enabled", "value": True},
    ))["new_value"]


async def test_unavailable_documents_do_not_block_plugin_selection(environment, monkeypatch):
    from jiuwenswarm.agents.harness.common.memory import local_documents

    monkeypatch.setattr(managed, "bundled_memory_uses_local", lambda config: True)
    def unavailable(config):
        raise OSError("Local Memory is unavailable")
    monkeypatch.setattr(local_documents, "local_document_binding", unavailable)
    params = {"session_id": "tui"}
    for enabled in (True, False):
        result = await rpc.handle_document_memory("memory.toggle", "", {
            **params, "key": "memory_enabled", "value": enabled,
        })
        assert result["new_value"] is enabled
        status = await rpc.handle_document_memory("memory.status", "", params)
        assert status["enabled"] is enabled
        assert "unavailable" in status["document_error"]
        assert "document_root" not in status
        status = await rpc.handle_document_memory("memory.status", "", {**params, "selection_only": True})
        assert status["enabled"] is enabled and "document_error" not in status
    for method in ("memory.list", "memory.open", "memory.edit"):
        with pytest.raises(OSError, match="unavailable"):
            await rpc.handle_document_memory(method, "", params)


@pytest.mark.parametrize("environment", ["local"], indirect=True)
@pytest.mark.parametrize("case", ["host", "disconnected", "connector", "nonce", "offline", "invalid_id", "empty_token"])
async def test_local_documents_require_live_swarm_identity(environment, tmp_path, monkeypatch, case):
    from jiuwen_memory_entry.local import discovery

    directory = tmp_path / "local-home/installs/swarm-test"
    record = directory / "install.json"
    if case in {"host", "disconnected", "connector"}:
        changes = {"host": {"host": "other"}, "disconnected": {"state": "disconnected"},
                   "connector": {"connector_id": "another-connector"}}
        data = json.loads(record.read_text(encoding="utf-8"))
        record.write_text(json.dumps({**data, **changes[case]}), encoding="utf-8")
    elif case == "nonce":
        instance = discovery.live_discovery
        monkeypatch.setattr(discovery, "live_discovery", lambda home: replace(instance(home), instance_nonce="stale"))
    elif case == "offline":
        monkeypatch.setattr(discovery, "live_discovery", lambda home: None)
    elif case == "invalid_id":
        rpc.get_config()["memory"]["builtin"]["jiuwen"]["install_id"] = 123
    else:
        (directory / "token").write_text("", encoding="utf-8")
    params = {"session_id": "tui"}
    status = await rpc.handle_document_memory("memory.status", "", params)
    assert "document_error" in status and "document_root" not in status
    for method in ("memory.list", "memory.edit"):
        with pytest.raises(ValueError):
            await rpc.handle_document_memory(method, "", params)
    discovery.ensure_service.assert_not_called()


@pytest.mark.parametrize("environment", ["local"], indirect=True)
def test_local_identity_and_scope_follow_the_configured_install(environment, monkeypatch, tmp_path):
    from jiuwen_memory_entry.local import client
    from jiuwenswarm.agents.harness.common.memory import local_documents

    metadata, _ = environment
    metadata["mode"] = "team.code.normal"
    monkeypatch.setattr(client.ServiceClient, "status", lambda self: {
        "connector_id": "swarm-connector", "instance_nonce": "test",
        "collective_document": True, "actor": {"agent": "fixed-agent"},
    })
    scope = rpc.resolve_document_scope({"session_id": "tui", "project": "untrusted", "team": "untrusted"})
    assert scope.root == tmp_path / "local-documents"
    assert any("/agents/fixed-agent/" in path.as_posix() for path, _ in scope.documents)
    assert scope.project != "untrusted" and scope.team != "untrusted"
    home = tmp_path / "local-home"
    (home / "installs/swarm-test/token").unlink()
    with pytest.raises(FileNotFoundError):
        local_documents.local_document_binding(rpc.get_config())


@pytest.mark.parametrize("root", ["", "relative/path"])
@pytest.mark.parametrize("environment", ["local"], indirect=True)
def test_local_invalid_root_never_falls_back_to_managed(environment, tmp_path, root):
    from jiuwenswarm.agents.harness.common.memory import local_documents

    config = tmp_path / "local-home/service.yaml"
    config.write_text(yaml.safe_dump({"memory_api": {
        "markdown_store": {"default": {"target": "local", "params": {"root": root}}},
    }}))
    with pytest.raises(ValueError, match="root"):
        local_documents.local_document_binding(rpc.get_config())


@pytest.mark.parametrize("environment", ["local"], indirect=True)
def test_local_rejects_non_document_service(environment, monkeypatch):
    from jiuwen_memory_entry.local import client
    from jiuwenswarm.agents.harness.common.memory import local_documents

    monkeypatch.setattr(client.ServiceClient, "status", lambda self: {
        "connector_id": "swarm-connector", "instance_nonce": "test", "collective_document": False,
    })
    with pytest.raises(ValueError, match="document scenes"):
        local_documents.local_document_binding(rpc.get_config())


async def test_forbidden_toggle_does_not_resolve_documents(environment, monkeypatch):
    from jiuwenswarm.agents.harness.common import memory_rpc as legacy

    async def toggle(workspace, mode, params):
        return {"mode_affected": mode, "new_value": params["value"]}
    def unexpected(session):
        raise AssertionError("A filter toggle must not connect to Memory")
    monkeypatch.setattr(legacy, "handle_memory_toggle", toggle)
    monkeypatch.setattr(rpc, "_document_scope", unexpected)
    result = await rpc.handle_document_memory("memory.toggle", "", {
        "session_id": "tui", "key": "memory_forbidden_enabled", "value": False,
        "mode": "team.design.normal",
    })
    assert result == {"mode_affected": "agent.code.normal", "new_value": False}


def test_default_project_and_design_session_boundaries(environment):
    metadata, _ = environment
    metadata.update(project_dir="", mode="agent.work.normal")
    assert rpc.resolve_document_scope({"session_id": "tui"}).project == "default"
    metadata["mode"] = "team.design.normal"
    with pytest.raises(ValueError, match="Design"):
        rpc.resolve_document_scope({"session_id": "tui"})


@pytest.mark.parametrize("environment", ["local"], indirect=True)
def test_bad_local_configuration_does_not_echo_secrets(environment, tmp_path):
    from jiuwenswarm.agents.harness.common.memory import local_documents

    (tmp_path / "local-home/service.yaml").write_text('api_key: [test-secret, {')
    with pytest.raises(ValueError, match="check service.yaml") as error:
        local_documents.local_document_binding(rpc.get_config())
    assert "test-secret" not in str(error.value)


@pytest.mark.parametrize("mode", ["team.work.normal", "team.work.plan", "team.code.normal", "team.code.plan"])
async def test_team_document_management_uses_022_layout(environment, mode, tmp_path):
    metadata, _ = environment
    metadata.update(mode=mode, project_dir=str(tmp_path / "project") if ".code." in mode else "")
    params = {"session_id": "tui-team"}
    scope = rpc.resolve_document_scope(params)
    path = scope.root / "memory/team_memory/teams" / scope.team / "MEMORY.md"
    path.parent.mkdir(parents=True)
    content = "本团队评审前须完成回归验证。"
    path.write_text(content, encoding="utf-8")
    flat = scope.root / "memory/team_memory/projects" / scope.project / "teams" / scope.team / "MEMORY.md"

    listed = await rpc.handle_document_memory("memory.list", "", params)
    team_files = [item for item in listed["files"] if item["kind"] == "document_team"]
    assert len(team_files) == 1
    assert team_files[0]["path"] == str(path) and team_files[0]["exists"]
    status = await rpc.handle_document_memory("memory.status", "", params)
    assert status["project_memory"]["files_count"] == 1
    assert status["project_memory"]["total_chars"] == len(content)
    edited = await rpc.handle_document_memory("memory.edit", "", {**params, "path": str(path)})
    assert edited["editable"] and edited["content_preview"] == content
    opened = await rpc.handle_document_memory("memory.open", "", params)
    directories = {item["path"] for item in opened["directories"]}
    assert str(path.parent) in directories and str(flat.parent) not in directories
    rejected = await rpc.handle_document_memory("memory.edit", "", {**params, "path": str(flat)})
    assert not rejected["editable"]


@pytest.mark.parametrize("change", ["project", "team"])
async def test_team_document_scope_changes_with_session_binding(environment, change, tmp_path):
    metadata, _ = environment
    metadata["mode"] = "team.code.normal"
    params = {"session_id": "tui-team"}
    before = rpc.resolve_document_scope(params)
    old = before.root / "memory/team_memory/teams" / before.team / "MEMORY.md"
    old.parent.mkdir(parents=True)
    old.write_text("Original team rule", encoding="utf-8")
    if change == "project":
        metadata["project_dir"] = str(tmp_path / "another-project")
    else:
        metadata["agent_group_name"] = "another-team"
    after = rpc.resolve_document_scope(params)
    current = after.root / "memory/team_memory/teams" / after.team / "MEMORY.md"
    current.parent.mkdir(parents=True, exist_ok=True)
    current.write_text("Current team rule", encoding="utf-8")
    listed = await rpc.handle_document_memory("memory.list", "", params)
    paths = {item["path"] for item in listed["files"]}
    assert str(current) in paths
    if change == "project":
        # JiuwenMemory 0.2.2 stores a team document independently of project.
        assert current == old
        return
    assert str(old) not in paths
    rejected = await rpc.handle_document_memory("memory.edit", "", {**params, "path": str(old)})
    assert not rejected["editable"] and not rejected["content_preview"]
    selected = await rpc.handle_document_memory("memory.edit", "", {**params, "path": str(current)})
    assert selected["editable"] and selected["content_preview"] == "Current team rule"
