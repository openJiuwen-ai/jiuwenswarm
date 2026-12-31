"""Regressions for the first message in a managed AgentOS workspace."""

import os
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from jiuwenswarm.server.runtime.agent_adapter import interface_deep as deep, mounted_workspace


def _operation(root, sandbox, fs, *, mounts=None):
    from openjiuwen.core.sys_operation import SandboxGatewayConfig, SysOperation, SysOperationCard
    from openjiuwen.core.sys_operation.config import PreDeployLauncherConfig

    launcher = PreDeployLauncherConfig(
        base_url="http://localhost", sandbox_type=sandbox,
        extra_params={"mounts": [{"target": str(root)}] if mounts is None else mounts},
    )
    operation = SysOperation(SysOperationCard(
        mode=deep.OperationMode.SANDBOX, gateway_config=SandboxGatewayConfig(launcher_config=launcher),
    ))
    operation.fs = lambda: fs
    return operation


def _rail(monkeypatch, root, *, agentos=True, sandbox="adx-environment", mounts=None):
    monkeypatch.setenv("JIUWENSWARM_RUNTIME_PROFILE", "agentos" if agentos else "standalone")
    monkeypatch.setattr(mounted_workspace, "get_agent_workspace_dir", lambda: root.parent)
    monkeypatch.setattr(mounted_workspace, "get_agent_skills_dir", lambda: root)
    monkeypatch.setattr(mounted_workspace, "is_eval_mode", lambda: False)
    adapter = object.__new__(deep.JiuWenSwarmDeepAdapter)
    adapter._skill_manager = None
    adapter._skill_scan_dirs = lambda: [str(root)]
    adapter._skill_retrieval_config_snapshot = lambda: {}
    adapter._skill_retrieval_tools_enabled_for_runtime = lambda config: False
    rail = adapter._build_skill_rail({})
    assert rail is not None
    read = AsyncMock(return_value=SimpleNamespace(
        code=0, data=SimpleNamespace(content="---\ndescription: from-sandbox\n---\n"),
    ))
    rail.set_sys_operation(_operation(root.parent, sandbox, SimpleNamespace(read_file=read), mounts=mounts))
    return rail, read


@pytest.mark.asyncio
async def test_local_descriptions_refresh_without_waking_adx(monkeypatch, tmp_path):
    path = tmp_path / "group" / "example" / "SKILL.md"
    path.parent.mkdir(parents=True)
    path.write_text("---\ndescription: before\ndescription_en: English\n---\nbody", encoding="utf-8")
    rail, read = _rail(monkeypatch, tmp_path)
    rail.system_prompt_builder = SimpleNamespace(language="en")
    await rail.reload_skills()
    assert [skill.description for skill in rail.skills_meta] == ["English"]
    path.write_text("---\ndescription: after\n---\n", encoding="utf-8")
    os.utime(path, (path.stat().st_mtime + 2,) * 2)
    await rail.reload_skills()
    assert [skill.description for skill in rail.skills_meta] == ["after"]
    path.unlink()
    await rail.reload_skills()
    assert not rail.skills_meta
    read.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["outside", "link", "linked_directory", "hardlink", "missing",
                                  "oversize", "standalone", "other_provider", "no_mount", "overlay", "duplicate",
                                  "invalid_mounts", "invalid_entry", "eval", "path_error"])
async def test_other_reads_still_use_operation(monkeypatch, tmp_path, case):
    root = tmp_path / "skills"
    root.mkdir()
    outside = tmp_path / "SKILL.md"
    outside.write_text("---\ndescription: private\n---\n", encoding="utf-8")
    path = root / "SKILL.md"
    if case == "outside":
        path = outside
    elif case == "link":
        path.symlink_to(outside)
    elif case == "linked_directory":
        (root / "link").symlink_to(tmp_path, target_is_directory=True)
        path = root / "link" / "SKILL.md"
    elif case == "hardlink":
        path.hardlink_to(outside)
    elif case == "oversize":
        path.write_text("---\ndescription: " + "a" * 80000 + "\n---\n", encoding="utf-8")
    elif case != "missing":
        path.write_bytes(outside.read_bytes())
    mounts = [] if case == "no_mount" else [{"target": str(root.parent)}]
    if case in ("overlay", "duplicate"):
        mounts.append({"target": str(root if case == "overlay" else root.parent)})
    elif case == "invalid_mounts":
        mounts = 1
    elif case == "invalid_entry":
        mounts.append({})
    rail, read = _rail(monkeypatch, root, mounts=mounts, agentos=case != "standalone",
                       sandbox="other" if case == "other_provider" else "adx-environment")
    if case == "path_error":
        monkeypatch.setattr(mounted_workspace, "get_agent_skills_dir", Mock(side_effect=OSError))
    elif case == "eval":
        monkeypatch.setattr(mounted_workspace, "is_eval_mode", lambda: True)
    assert await rail._load_description(path) == "from-sandbox"
    read.assert_awaited_once()


@pytest.mark.asyncio
async def test_disabled_and_full_skill_reads(monkeypatch, tmp_path):
    path = tmp_path / "demo" / "SKILL.md"
    path.parent.mkdir()
    path.write_text("---\ndescription: visible\n---\nbody", encoding="utf-8")
    rail, read = _rail(monkeypatch, tmp_path)
    rail.disabled_skills = {"demo"}
    await rail.reload_skills()
    assert not rail.skills_meta
    read.assert_not_awaited()
    await rail._load_yaml(path)
    read.assert_awaited_once()


def _prompt_rails(monkeypatch, root, sandbox="adx-environment"):
    monkeypatch.setenv("JIUWENSWARM_RUNTIME_PROFILE", "agentos")
    monkeypatch.setattr(mounted_workspace, "get_agent_workspace_dir", lambda: root)
    monkeypatch.setattr(mounted_workspace, "is_eval_mode", lambda: False)
    fs = SimpleNamespace(read_file=AsyncMock(return_value=SimpleNamespace(
        code=0, data=SimpleNamespace(content="[]"),
    )), supports_conditional_write=True, list_files=AsyncMock(return_value=SimpleNamespace(
        code=0, data=SimpleNamespace(list_items=[SimpleNamespace(name="todo.json")]),
    )))
    operation = _operation(root, sandbox, fs)
    context = deep._build_context_assemble_rail()
    planning = deep.JiuWenSwarmDeepAdapter._build_task_planning_rail()
    workspace = deep.Workspace(root_path=str(root))
    context.set_workspace(workspace)
    context.set_sys_operation(operation)
    planning.set_sys_operation(operation)
    planning.set_workspace(workspace)
    planning.tools = [deep.TodoWriteTool(workspace=root / "todo", operation=operation)]
    return context, planning, operation


@pytest.mark.asyncio
async def test_missing_and_empty_context_match_core_after_rebind(monkeypatch, tmp_path):
    from openjiuwen.harness.prompts.sections.context import build_context_file_sections

    context, _, operation = _prompt_rails(monkeypatch, tmp_path)
    context.set_workspace(context.workspace)
    context.set_sys_operation(operation)
    assert context.sys_operation.operation is operation
    read = operation.fs().read_file
    path = tmp_path / "USER.md"
    for missing in (True, False):
        if not missing:
            path.write_text("")
        read.return_value = SimpleNamespace(code=1, data=None) if missing else SimpleNamespace(
            code=0, data=SimpleNamespace(content=""),
        )
        expected = await build_context_file_sections(operation, context.workspace, "en", ("USER.md",))
        assert expected == {}
        read.assert_awaited_once()
        read.reset_mock()
        actual = await build_context_file_sections(context.sys_operation, context.workspace, "en", ("USER.md",))
        assert actual == expected
        read.assert_not_awaited()
    path.write_text("new preference")
    sections = await build_context_file_sections(context.sys_operation, context.workspace, "en", ("USER.md",))
    assert "new preference" in sections["context.user"].content["en"]
    read.assert_not_awaited()


@pytest.mark.asyncio
async def test_prompt_refresh_and_new_todo_do_not_activate_tools(monkeypatch, tmp_path):
    from openjiuwen.harness.prompts.sections.context import build_context_file_sections

    context, planning, operation = _prompt_rails(monkeypatch, tmp_path)
    heartbeat = tmp_path / "HEARTBEAT.md"
    for content in ("schedule one", "schedule two"):
        heartbeat.write_text(content, encoding="utf-8")
        sections = await build_context_file_sections(context.sys_operation, context.workspace, "en")
        assert content in sections["context.heartbeat"].content["en"]
    manager = SimpleNamespace(clear_section=AsyncMock(), add_section=AsyncMock())
    ctx = SimpleNamespace(agent=SimpleNamespace(prompt_attachment_manager=manager),
                          session=SimpleNamespace(get_session_id=lambda: "fresh"))
    await planning.before_model_call(ctx)
    manager.clear_section.assert_awaited_once_with(session_id="fresh", section="todo_snapshot")
    operation.fs().read_file.assert_not_awaited()
    operation.fs().list_files.assert_not_awaited()
    ctx.session = SimpleNamespace(get_session_id=lambda: "existing")
    path = tmp_path / "todo" / "existing" / "todo.json"
    path.parent.mkdir(parents=True)
    path.write_text("[]")
    await planning.before_model_call(ctx)
    operation.fs().read_file.assert_awaited_once_with(str(path), mode="bytes")
    manager.add_section.assert_awaited_once()
    assert planning.tools[0].operation is operation
    ctx.session = SimpleNamespace(get_session_id=lambda: "persisted",
                                  get_state=lambda key: {"cached": True, "snapshot": {"todos": []}})
    await planning.before_model_call(ctx)
    assert manager.add_section.await_count == 2
    assert operation.fs().read_file.await_count == 1

    # Core must still restore a snapshot on resume even if the file is absent.
    ctx.session = SimpleNamespace(get_session_id=lambda: "resumed")
    ctx.inputs = SimpleNamespace(messages=[{"role": "assistant"}])
    await planning.before_model_call(ctx)
    assert operation.fs().read_file.await_count == 2
    assert manager.add_section.await_count == 3


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["link", "hardlink", "project", "other_provider", "unknown", "body"])
async def test_context_reader_cannot_serve_other_files(monkeypatch, tmp_path, case):
    root = tmp_path / "internal"
    root.mkdir()
    context, _, operation = _prompt_rails(monkeypatch, root, "other" if case == "other_provider" else "adx-environment")
    outside = tmp_path / "private"
    outside.write_text("private")
    target = root / ("other.md" if case == "unknown" else "USER.md")
    if case == "project":
        context.set_workspace(deep.Workspace(root_path=tmp_path))
        target = tmp_path / "USER.md"
    if case == "link":
        target.symlink_to(outside)
    elif case == "hardlink":
        target.hardlink_to(outside)
    else:
        target.write_text("test")
    opts = {"mode": "bytes"} if case == "body" else {}
    await context.sys_operation.fs().read_file(str(target), **opts)
    operation.fs().read_file.assert_awaited_once_with(str(target), **opts)


@pytest.mark.parametrize("profile", ["agentos", "standalone"])
def test_hot_reload_keeps_swarm_workspace_ownership(monkeypatch, tmp_path, profile):
    from unittest.mock import MagicMock

    from openjiuwen.harness.deep_agent import DeepAgent

    monkeypatch.setenv("JIUWENSWARM_RUNTIME_PROFILE", profile)
    adapter = deep.JiuWenSwarmDeepAdapter()
    adapter._workspace_dir = str(tmp_path)
    adapter._sys_operation = MagicMock()
    monkeypatch.setattr(adapter, "_build_subagents_with_general_purpose", lambda **kwargs: [])
    cfg = adapter._prepare_reload_candidate(
        model=MagicMock(), config={}, config_base={"react": {}},
        agent_card=deep.AgentCard(name="root"), tool_cards=[], rails=[],
    )
    assert cfg.sys_operation is adapter._sys_operation
    assert cfg.workspace is not None
    assert not DeepAgent._needs_workspace_init(SimpleNamespace(_deep_config=cfg))
