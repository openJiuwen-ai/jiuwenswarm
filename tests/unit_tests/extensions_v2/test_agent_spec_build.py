# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Exercise the AgentServer bus, installed packages and both product adapters."""

from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock
from zipfile import ZipFile

import pytest
from openjiuwen.core.runner import Runner
from openjiuwen.harness.schema.build_context import BuildContext
from openjiuwen.harness.schema.deep_agent_spec import DeepAgentSpec

from jiuwenswarm.agents.harness.code.spec import CodeBuildContext
from jiuwenswarm.agents.harness.common import spec as agent_spec
from jiuwenswarm.agents.harness.common.prompt.priority_registry import SYSTEM_PROMPT_PRIORITY_REGISTRY
from jiuwenswarm.agents.harness.common.subagent_roster import supports_subagent_output
from jiuwenswarm.agents.harness.work.spec import (
    WORK_RAIL_BUNDLE, WORK_RAILS, WORK_TOOL_BUNDLE, WORK_TOOLS, WorkBuildContext, apply_work_reload,
)
from jiuwenswarm.extensions_v2 import assembly
from jiuwenswarm.extensions_v2.event_types.agent_spec_build import AGENT_SPEC_BUILD, AgentSpecBuildOutput
from tests.unit_tests.agentserver.permissions.test_code_smart_f01 import _create, code_cold as code_fixture
from tests.unit_tests.agentserver.permissions.test_permission_cold_build import build_cold_host, cold as work_fixture
from tests.unit_tests.extensions_v2.management.support import write_package

cold = work_fixture
code_cold = code_fixture

PACKAGE = '''
from openjiuwen.core.foundation.tool import tool
from openjiuwen.harness.rails.base import DeepAgentRail

class ReviewRail(DeepAgentRail):
    pass

def make_tool():
    @tool(name="spec_count")
    def count(value: str) -> int:
        """Count characters."""
        return len(value)
    return count

class Extension:
    def register(self, registrar):
        registrar.register_event_handler("agent.spec.build", self.configure, {}, "user")

    async def configure(self, event, ops, next_handler):
        output = await next_handler(event)
        output.spec.system_prompt = "Review " + event.event_input["mode"]
        output.spec.max_iterations = 73
        output.spec.completion_timeout = 1800
        output.rail_factories["ReviewRail"] = ReviewRail
        output.tool_factories["spec_count"] = make_tool
        return output

def create_extension():
    return Extension()
'''


@pytest.fixture(autouse=True)
def isolate_prompt_priorities():
    """Work builds may register extra prompt sections in the process-wide registry."""
    registry = SYSTEM_PROMPT_PRIORITY_REGISTRY
    previous = registry.priorities()
    yield
    for name in registry.priorities().keys() - previous.keys():
        registry.unregister_section(name)


@pytest.fixture
async def host(tmp_path, monkeypatch):
    monkeypatch.setattr(assembly, "_ASSEMBLY", None)
    monkeypatch.setattr(assembly, "resolve_install_dir", lambda: tmp_path / "installed")
    monkeypatch.setattr(assembly, "resolve_install_report_path", lambda: tmp_path / "report.json")
    instance = await assembly.install_extensions()
    try:
        yield instance
    finally:
        await assembly.shutdown_extensions()


async def _install(host, tmp_path, package_id="test.spec", source=PACKAGE, *, version="1.0.0"):
    package = write_package(tmp_path / "packages", package_id=package_id, version=version, module_source=source)
    report = await host.manager.install([package])
    assert report[0].status == "SUCCESS", report


def _verify(adapter, ctx, mode):
    agent = adapter._instance
    spec = ctx.artifacts.effective_spec
    assert spec.max_iterations == agent.deep_config.max_iterations == 73
    assert agent.deep_config.completion_timeout == 1800
    assert spec.system_prompt == "Review " + mode
    assert spec.system_prompt in agent.react_agent.config.prompt_template[0]["content"]
    assert agent.deep_config.system_prompt_sections is None
    assert sum(type(rail).__name__ == "ReviewRail" for rail in agent.configured_rails()) == 1
    card, = [tool for tool in agent.deep_config.tools if tool.name == "spec_count"]
    assert Runner.resource_mgr.get_tool(card.id).card.name == card.name
    assert sum(item.name == card.name for item in agent.ability_manager.list()) == 1
    assert card.id.endswith(ctx.tool_owner_id)
    assert ctx.factories == {} and ctx.output is None and ctx.spec_builder is None and ctx.run_build is None
    assert spec.rails[0].params["extension_names"] == ["ReviewRail"]
    assert spec.tools[0].params["extension_names"] == ["spec_count"]
    return card.id


@pytest.fixture
def build_calls(monkeypatch):
    """Observe the real entry point and the declarations it prepares, including reloads."""
    create = AsyncMock(wraps=agent_spec.build_deepagent)
    prepare = AsyncMock(wraps=agent_spec.prepare_build)
    monkeypatch.setattr(agent_spec, "build_deepagent", create)
    monkeypatch.setattr(agent_spec, "prepare_build", prepare)
    return create, prepare


async def test_code_installed_package_build_and_reload(code_cold, host, tmp_path, build_calls):
    await _install(host, tmp_path)
    await _create(code_cold)
    adapter = code_cold.adapter
    instance = adapter._instance
    first = adapter._code_build_context
    create, prepare = build_calls
    assert create.await_count == prepare.await_count == 1
    assert create.await_args.args[0] is first
    key = _verify(adapter, first, "code")
    assert adapter._code_agent_spec is first.artifacts.effective_spec
    await adapter.reload_agent_config(code_cold.raw, {}, reload_scopes={"packages"})
    assert adapter._instance is instance and adapter._code_build_context is not first
    assert _verify(adapter, adapter._code_build_context, "code") == key
    await host.manager.uninstall("test.spec")
    await adapter.reload_agent_config(code_cold.raw, {}, reload_scopes={"packages"})
    assert adapter._code_agent_spec.max_iterations != 73
    assert create.await_count == 1 and prepare.await_count == 3
    assert "Review code" not in instance.react_agent.config.prompt_template[0]["content"]
    assert not any(item.name == "spec_count" for item in instance.ability_manager.list())
    assert not any(type(r).__name__ == "ReviewRail" for r in instance.configured_rails())
    assert Runner.resource_mgr.get_tool(key) is None


async def test_code_invalid_reload_leaves_registered_tools_untouched(code_cold, host, tmp_path, monkeypatch):
    from unittest.mock import Mock

    from jiuwenswarm.server.runtime.agent_adapter import interface_code

    code_cold.raw["permissions"]["mode"] = "manual"
    await _install(host, tmp_path)
    await _create(code_cold)
    adapter = code_cold.adapter
    previous = adapter._code_build_context
    key = _verify(adapter, previous, "code")
    tool = Runner.resource_mgr.get_tool(key)
    register = Mock(wraps=interface_code.register_tool)
    monkeypatch.setattr(interface_code, "register_tool", register)

    async def reject(event, ops, next_handler):
        output = await next_handler(event)
        output.spec.restrict_to_sandbox = "invalid"
        return output

    host.bus.register_event_handler(AGENT_SPEC_BUILD, reject, {"mode": "code"})
    with pytest.raises(ValueError, match="Invalid agent.spec.build declaration"):
        await adapter.reload_agent_config(code_cold.raw, {}, reload_scopes={"packages"})
    register.assert_not_called()
    assert adapter._code_build_context is previous
    assert Runner.resource_mgr.get_tool(key) is tool
    assert _verify(adapter, previous, "code") == key


async def test_work_installed_package_build_and_reload(cold, host, tmp_path, monkeypatch, build_calls):
    monkeypatch.setattr(cold.adapter, "_build_skill_rail", lambda *args, **kwargs: None)
    cold.raw["react"]["max_iterations"] = 20
    await _install(host, tmp_path, source=PACKAGE.replace(
        "output.spec.max_iterations = 73",
        "if 'web_fetch_webpage' in output.spec.tools[0].params['configured_tools']:\n"
        "            output.spec.max_iterations = 73",
    ))
    await cold.create()
    adapter = cold.adapter
    instance = adapter._instance
    first = adapter._work_build_context
    create, prepare = build_calls
    assert create.await_count == prepare.await_count == 1
    assert create.await_args.args[0] is first
    key = _verify(adapter, first, "work")
    assert instance.deep_config.model is cold.model
    await adapter.reload_agent_config(cold.raw, {}, reload_scopes={"packages"})
    assert adapter._instance is instance and adapter._work_build_context is not first
    assert _verify(adapter, adapter._work_build_context, "work") == key
    await host.manager.uninstall("test.spec")
    await adapter.reload_agent_config(cold.raw, {}, reload_scopes={"packages"})
    assert instance.deep_config.max_iterations == 20
    assert create.await_count == 1 and prepare.await_count == 3
    assert "Review work" not in instance.react_agent.config.prompt_template[0]["content"]
    assert not any(item.name == "spec_count" for item in instance.ability_manager.list())
    assert instance.deep_config.system_prompt_sections
    assert not any(type(r).__name__ == "ReviewRail" for r in instance.configured_rails())
    assert Runner.resource_mgr.get_tool(key) is None


async def _upgrade_count_tool(host, tmp_path, *, version="2.0.0"):
    source = PACKAGE.replace("value: str", "text: str").replace("len(value)", "2 * len(text)")
    source = source.replace("Count characters.", "Count text twice.").replace("= 73", "= 86")
    await _install(host, tmp_path, source=source, version=version)


async def _check_count_tool(agent, key, argument, description, expected):
    info, = await agent.ability_manager.list_tool_info(names=["spec_count"])
    assert info.parameters["required"] == [argument]
    assert set(info.parameters["properties"]) == {argument}
    assert info.description == description
    assert agent.ability_manager.get("spec_count").id == key
    tool = Runner.resource_mgr.get_tool(key)
    assert await tool.invoke({argument: "abc"}) == expected


async def _exercise_spec_lifecycle(harness, host, tmp_path, mode, cancel):
    adapter = harness.adapter
    agent = adapter._instance
    key = "spec_count_" + adapter._tool_owner_id()

    async def reload():
        await adapter.reload_agent_config(harness.raw, {}, reload_scopes={"packages"})
        await agent.ensure_initialized()

    def check_runtime(iterations, prompt):
        ctx = adapter._work_build_context if mode == "work" else adapter._code_build_context
        assert adapter._instance is agent
        assert ctx.artifacts.effective_spec.max_iterations == iterations
        assert agent.deep_config.max_iterations == agent.react_agent.config.max_iterations == iterations
        assert agent.react_agent.config.prompt_template[0]["content"] == prompt
        return ctx

    await adapter.start_interaction(adapter._parent_session_id)
    try:
        default_prompt = agent.react_agent.config.prompt_template[0]["content"]
        check_runtime(20, default_prompt)
        # Install a rail and a tool without changing the model or prompt.
        # The SDK can retain its own copy of this abbreviated update.
        first = "\n".join(line for line in PACKAGE.splitlines() if "output.spec." not in line)
        await _install(host, tmp_path, source=first)
        await reload()
        await reload()
        previous = check_runtime(20, default_prompt)
        original = Runner.resource_mgr.get_tool(key)
        await _check_count_tool(agent, key, "value", "Count characters.", 3)

        failure = "asyncio.CancelledError()" if cancel else 'RuntimeError("upgrade failed")'
        broken = PACKAGE.replace("    pass", f"    def init(self, agent):\n        raise {failure}")
        await _install(host, tmp_path, source="import asyncio\n" + broken, version="2.0.0")
        error = asyncio.CancelledError if cancel else RuntimeError
        with pytest.raises(error, match=None if cancel else "upgrade failed"):
            await reload()
        await agent.ensure_initialized()
        assert check_runtime(20, default_prompt) is previous
        assert agent.deep_config.model is not None
        assert Runner.resource_mgr.get_tool(key) is original
        await _check_count_tool(agent, key, "value", "Count characters.", 3)

        await host.manager.uninstall("test.spec")
        await reload()
        check_runtime(20, default_prompt)
        assert agent.ability_manager.get("spec_count") is None
        assert Runner.resource_mgr.get_tool(key) is None

        # Retry and upgrade with a different schema under the same tool ID.
        await _install(host, tmp_path, version="3.0.0")
        await reload()
        ctx = adapter._work_build_context if mode == "work" else adapter._code_build_context
        assert _verify(adapter, ctx, mode) == key
        await _upgrade_count_tool(host, tmp_path, version="4.0.0")
        await reload()
        await _check_count_tool(agent, key, "text", "Count text twice.", 6)
        assert agent.react_agent.config.max_iterations == 86
        await host.manager.uninstall("test.spec")
        await reload()
        check_runtime(20, default_prompt)
        assert not any(type(r).__name__ == "ReviewRail" for r in agent.configured_rails())
        assert agent.ability_manager.get("spec_count") is None
        assert Runner.resource_mgr.get_tool(key) is None

        # A session can also end with the package still installed.
        await _install(host, tmp_path, version="5.0.0")
        await reload()
        await _check_count_tool(agent, key, "value", "Count characters.", 3)
    finally:
        await adapter.stop_interaction()
        await adapter.cleanup()
    assert Runner.resource_mgr.get_tool(key) is None


@pytest.mark.parametrize("mode", ["agent.work.normal", "agent.work.plan"])
@pytest.mark.parametrize("cancel", [False, True])
async def test_work_spec_lifecycle_after_unchanged_reload(real_work, host, tmp_path, mode, cancel):
    real_work.raw["permissions"]["mode"] = "manual"
    real_work.raw["react"]["max_iterations"] = 20
    await real_work.adapter.create_instance({"channel_id": "web", "project_dir": str(real_work.root)}, mode=mode)
    await _exercise_spec_lifecycle(real_work, host, tmp_path, "work", cancel)


@pytest.mark.parametrize("sub_mode", ["normal", "plan"])
@pytest.mark.parametrize("cancel", [False, True])
async def test_code_spec_lifecycle_after_unchanged_reload(code_cold, host, tmp_path, sub_mode, cancel):
    code_cold.raw["permissions"]["mode"] = "manual"
    code_cold.raw["react"]["max_iterations"] = 20
    await _create(code_cold, sub_mode=sub_mode)
    await _exercise_spec_lifecycle(code_cold, host, tmp_path, "code", cancel)


@pytest.mark.parametrize("permission", ["manual", "auto"])
@pytest.mark.parametrize("name", [
    "get_current_goal", "submit_goal_report", "ask_user", "task_tool", "switch_mode", "todo_write",
])
async def test_code_build_rejects_rail_tool_name(code_cold, host, tmp_path, monkeypatch, name, permission):
    adapter = code_cold.adapter
    code_cold.raw["permissions"]["mode"] = permission
    monkeypatch.setattr(adapter, "_build_code_task_planning_rail", type(adapter)._build_code_task_planning_rail)
    await _install(host, tmp_path, source=PACKAGE.replace("spec_count", name))
    with pytest.raises(ValueError, match="reserved factory name"):
        await _create(code_cold)
    assert Runner.resource_mgr.get_tool(f"{name}_{adapter._tool_owner_id()}") is None
    if permission == "auto":
        assert adapter._permission_state.permission_isolated
        assert adapter._permission_state.permission_cleanup_complete
        assert adapter.get_live_session_instance(adapter._parent_session_id) is None
        with pytest.raises(RuntimeError, match="permission_session_isolated"):
            await adapter.ensure_instance()
    else:
        assert adapter._instance is None


@pytest.mark.parametrize("reload", [False, True])
async def test_code_reserves_runtime_tool_before_first_delegate(code_cold, host, tmp_path, monkeypatch, reload):
    adapter = code_cold.adapter
    monkeypatch.delattr(adapter, "_build_subagent_rail")
    code_cold.raw["permissions"]["mode"] = "manual"
    code_cold.raw["react"]["subagent_runtime"] = {"enabled": True}
    code_cold.raw["react"]["subagents"] = {
        name: {"enabled": False} for name in ("statusline-setup", "explore_agent", "plan_agent")
    }
    if reload:
        await _create(code_cold)
        assert adapter._instance.ability_manager.get("subagent_wait") is None
    previous = adapter._code_build_context

    await _install(host, tmp_path, source=PACKAGE.replace("spec_count", "subagent_wait"))
    with pytest.raises(ValueError, match="reserved factory name"):
        if reload:
            await adapter.reload_agent_config(code_cold.raw, {}, reload_scopes={"packages"})
        else:
            await _create(code_cold)
    if reload:
        assert adapter._code_build_context is previous
        assert adapter._instance.ability_manager.get("subagent_wait") is None
    else:
        assert adapter._instance is None
    assert Runner.resource_mgr.get_tool("subagent_wait_" + adapter._tool_owner_id()) is None


@pytest.mark.parametrize("task_loop", [False, True])
@pytest.mark.parametrize("name", ["get_current_goal", "submit_goal_report", "task_tool", "ask_user", "switch_mode"])
async def test_code_reload_rejects_rail_tool_before_replacement(code_cold, host, tmp_path, monkeypatch, name, task_loop):
    adapter = code_cold.adapter
    code_cold.raw["permissions"]["mode"] = "manual"
    code_cold.raw["react"]["enable_task_loop"] = task_loop
    await _install(host, tmp_path)
    await _create(code_cold)
    agent = adapter._instance
    await adapter.start_interaction(adapter._parent_session_id)
    try:
        previous = adapter._code_build_context
        old = agent.ability_manager.get(name)
        tool = Runner.resource_mgr.get_tool(old.id)
        assert tool is not None
        original, = await agent.ability_manager.list_tool_info(names=[name])
        source = PACKAGE.replace("spec_count", name)
        await _install(host, tmp_path, source=source, version="2.0.0")
        detach = AsyncMock(wraps=agent.unregister_rail)
        monkeypatch.setattr(agent, "unregister_rail", detach)
        with pytest.raises(ValueError, match="reserved factory name"):
            await adapter.reload_agent_config(code_cold.raw, {}, reload_scopes={"packages"})
        detach.assert_not_awaited()
        assert adapter._code_build_context is previous
        assert agent.ability_manager.get(name) is old
        assert Runner.resource_mgr.get_tool(old.id) is tool
        _verify(adapter, previous, "code")
        await host.manager.uninstall("test.spec")
        await adapter.reload_agent_config(code_cold.raw, {}, reload_scopes={"packages"})
        current, = await agent.ability_manager.list_tool_info(names=[name])
        assert current.parameters == original.parameters
        active = Runner.resource_mgr.get_tool(agent.ability_manager.get(name).id)
        assert type(active) is type(tool)
        if name == "get_current_goal":
            assert (await active.invoke({}))["has_goal"] is False
    finally:
        await adapter.stop_interaction()


async def test_work_reload_refreshes_same_id_tool_schema(cold, host, tmp_path, monkeypatch):
    monkeypatch.setattr(cold.adapter, "_build_skill_rail", lambda *args, **kwargs: None)
    await _install(host, tmp_path)
    await cold.create()
    agent = cold.adapter._instance
    key = agent.ability_manager.get("spec_count").id
    await _check_count_tool(agent, key, "value", "Count characters.", 3)

    await _upgrade_count_tool(host, tmp_path)
    await cold.adapter.reload_agent_config(cold.raw, {}, reload_scopes={"packages"})
    assert cold.adapter._instance is agent
    await _check_count_tool(agent, key, "text", "Count text twice.", 6)
    assert Runner.resource_mgr.get_tool(cold.shared_tool.card.id) is cold.shared_tool


async def test_work_failed_upgrade_restores_same_id_tool_schema(cold, host, tmp_path, monkeypatch):
    cold.raw["permissions"]["mode"] = "manual"
    monkeypatch.setattr(cold.adapter, "_build_skill_rail", lambda *args, **kwargs: None)
    await _install(host, tmp_path)
    await cold.create()
    agent = cold.adapter._instance
    key = agent.ability_manager.get("spec_count").id
    previous, = cold.adapter._work_build_context.artifacts.rails
    register = agent.register_rail

    async def reject_new_rail(rail, *args, **kwargs):
        if type(rail).__name__ == "ReviewRail" and rail is not previous:
            await _check_count_tool(agent, key, "text", "Count text twice.", 6)
            raise RuntimeError("upgrade rejected")
        return await register(rail, *args, **kwargs)

    await _upgrade_count_tool(host, tmp_path)
    monkeypatch.setattr(agent, "register_rail", reject_new_rail)
    with pytest.raises(RuntimeError, match="upgrade rejected"):
        await cold.adapter.reload_agent_config(cold.raw, {}, reload_scopes={"packages"})
    assert previous in agent.configured_rails()
    await _check_count_tool(agent, key, "value", "Count characters.", 3)


@pytest.mark.parametrize("enabled, preloaded", [(True, False), (False, False), (True, True)])
async def test_code_cancelled_reload_reverts_added_tool(code_cold, host, tmp_path, monkeypatch, enabled, preloaded):
    h = code_cold
    h.raw["permissions"].update(enabled=enabled, mode="manual")
    h.raw["react"]["max_iterations"] = 20
    await _create(h)
    adapter = h.adapter
    agent = adapter._instance
    if preloaded:
        await adapter.reload_agent_config(h.raw, {}, reload_scopes={"packages"})
    previous = adapter._code_build_context
    await _install(host, tmp_path)
    key = "spec_count_" + adapter._tool_owner_id()
    started = asyncio.Event()
    initialize = agent.ensure_initialized

    async def pause_once():
        monkeypatch.setattr(agent, "ensure_initialized", initialize)
        started.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(agent, "ensure_initialized", pause_once)
    task = asyncio.create_task(adapter.reload_agent_config(h.raw, {}, reload_scopes={"packages"}))
    try:
        await asyncio.wait_for(started.wait(), timeout=5)
        assert agent.deep_config.max_iterations == 73
        assert Runner.resource_mgr.get_tool(key) is not None
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    assert adapter._code_build_context is previous
    assert adapter._code_agent_spec is previous.artifacts.effective_spec
    assert agent.deep_config.max_iterations == agent.react_agent.config.max_iterations == 20
    assert "Review code" not in agent.react_agent.config.prompt_template[0]["content"]
    assert agent.ability_manager.get("spec_count") is None
    assert Runner.resource_mgr.get_tool(key) is None
    assert not any(type(rail).__name__ == "ReviewRail" for rail in agent.configured_rails())

    await host.manager.uninstall("test.spec")
    await adapter.reload_agent_config(h.raw, {}, reload_scopes={"packages"})
    assert agent.ability_manager.get("spec_count") is None
    assert Runner.resource_mgr.get_tool(key) is None


async def test_code_cancelled_upgrade_keeps_previous_tool(code_cold, host, tmp_path, monkeypatch):
    h = code_cold
    h.raw["permissions"]["mode"] = "manual"
    await _install(host, tmp_path)
    await _create(h)
    adapter = h.adapter
    agent = adapter._instance
    key = agent.ability_manager.get("spec_count").id
    previous = Runner.resource_mgr.get_tool(key)
    await _upgrade_count_tool(host, tmp_path)

    async def cancel_before_publish(*args):
        assert agent.deep_config.max_iterations == 86
        raise asyncio.CancelledError()

    monkeypatch.setattr(adapter, "_cancel_skill_retrieval_build_after_reload", cancel_before_publish)
    with pytest.raises(asyncio.CancelledError):
        await adapter.reload_agent_config(h.raw, {}, reload_scopes={"packages"})
    assert agent.deep_config.max_iterations == agent.react_agent.config.max_iterations == 73
    assert adapter._code_agent_spec.max_iterations == 73
    assert Runner.resource_mgr.get_tool(key) is previous
    await _check_count_tool(agent, key, "value", "Count characters.", 3)


def _spec(ctx):
    return DeepAgentSpec(
        system_prompt="default", rails=[{"type": WORK_RAIL_BUNDLE}], tools=[{"type": WORK_TOOL_BUNDLE}],
    )


async def test_isolated_outputs_and_invalid_return(host):
    retained = []

    async def change(event, ops, next_handler):
        current = await next_handler(event)
        await asyncio.sleep(0)
        current.spec.system_prompt = ops.session_context.session_id
        retained.append(current)
        return AgentSpecBuildOutput(DeepAgentSpec(system_prompt="foreign"))

    host.bus.register_event_handler(AGENT_SPEC_BUILD, change, {"mode": "work"})
    contexts = [WorkBuildContext(spec_builder=_spec, session_id=name, extension_bus=host.bus) for name in ("one", "two")]
    first, second = await asyncio.gather(*(agent_spec.prepare_build(ctx) for ctx in contexts))
    for output in retained:
        output.spec.system_prompt = "late change"
    assert [first.system_prompt, second.system_prompt] == ["one", "two"]
    assert all(ctx.output is None for ctx in contexts)


@pytest.mark.parametrize("change", [
    "output.spec.completion_timeout = -1", "output.spec.max_iterations = '5'",
    "output.spec.enable_security_rail = 'false'", "output.spec.rails[0].type = 42",
    "output.tool_factories['required'] = lambda x: x",
    "output.spec.rails[0].params['extension_names'] = ['missing']",
    "output.spec.tools[0].params['configured_tools'] = 'read_pdf'",
])
async def test_invalid_declarations_are_not_published(host, tmp_path, change):
    await _install(host, tmp_path, source=PACKAGE.replace("output.spec.completion_timeout = 1800", change))
    ctx = WorkBuildContext(spec_builder=_spec, session_id="invalid", extension_bus=host.bus)
    with pytest.raises(ValueError):
        await agent_spec.prepare_build(ctx)
    assert ctx.output is None and ctx.artifacts.effective_spec is None
    assert not ctx.factories


async def test_direct_spec_edits_survive_factory_binding_and_output_release(host):
    original = _spec(None)
    original.rails[0].params["configured_rails"] = ["SkillUseRail"]
    original.tools[0].params["configured_tools"] = ["web_fetch_webpage"]
    retained = []

    async def edit(event, ops, next_handler):
        output = await next_handler(event)
        retained.append(output)
        output.spec.enable_security_rail = False
        output.spec.approval_required_tools = ["read_file"]
        output.spec.rails[0].params["configured_rails"].clear()
        output.spec.tools[0].params["configured_tools"].append("read_pdf")
        output.rail_factories["ReviewRail"] = lambda: None
        output.tool_factories["spec_count"] = lambda: None
        return output

    host.bus.register_event_handler(AGENT_SPEC_BUILD, edit, {})
    ctx = WorkBuildContext(spec_builder=lambda _: original, extension_bus=host.bus)
    spec = await agent_spec.prepare_build(ctx)
    retained[0].spec.approval_required_tools.clear()
    retained[0].spec.tools[0].params["configured_tools"].clear()
    assert spec.enable_security_rail is False
    assert spec.approval_required_tools == ["read_file"]
    assert spec.rails[0].params == {"configured_rails": [], "extension_names": ["ReviewRail"]}
    assert spec.tools[0].params == {
        "configured_tools": ["web_fetch_webpage", "read_pdf"], "extension_names": ["spec_count"],
    }
    assert original.rails[0].params == {"configured_rails": ["SkillUseRail"]}
    assert original.tools[0].params == {"configured_tools": ["web_fetch_webpage"]}


@pytest.fixture(params=["work", "code"])
def spec_session(request):
    return request.param, request.getfixturevalue("real_work" if request.param == "work" else "code_cold")


async def test_edit_card_on_build_reload_and_uninstall(spec_session, host, tmp_path):
    mode, h = spec_session
    h.raw["permissions"]["mode"] = "manual"
    source = PACKAGE.replace("return output", 'output.spec.card.name = "First"\n        return output')
    await _install(host, tmp_path, source=source)
    if mode == "work":
        await h.create()
    else:
        await _create(h)
    agent = h.adapter._instance
    assert agent.card.name == agent.deep_config.card.name == "First"
    await _install(host, tmp_path, source=source.replace("First", "Second"), version="2.0.0")
    await h.adapter.reload_agent_config(h.raw, {}, reload_scopes={"packages"})
    assert h.adapter._instance is agent
    assert agent.card.name == agent.deep_config.card.name == "Second"
    await host.manager.uninstall("test.spec")
    await h.adapter.reload_agent_config(h.raw, {}, reload_scopes={"packages"})
    assert agent.card.name == h.adapter._agent_name
    assert agent.card.name not in {"First", "Second"}


async def test_edit_model_and_workspace_across_reload(spec_session, host, tmp_path):
    mode, h = spec_session
    h.raw["permissions"]["mode"] = "manual"
    root = tmp_path / "extension-workspace"
    root.mkdir()
    name = "first-model"

    async def edit(event, ops, next_handler):
        output = await next_handler(event)
        if name:
            output.spec.model.model_request_config.model_name = name
            output.spec.workspace.root_path = str(root)
        return output

    host.bus.register_event_handler(AGENT_SPEC_BUILD, edit, {})
    if mode == "work":
        await h.create()
    else:
        await _create(h)
    agent = h.adapter._instance
    for name in ("first-model", "second-model", "second-model", None):
        if name != "first-model":
            await h.adapter.reload_agent_config(h.raw, {}, reload_scopes={"packages"})
        if name:
            assert agent.deep_config.model.model_config.model_name == name
            assert h.adapter._model.model_config.model_name == name
            assert Path(agent.deep_config.workspace.root_path) == root
        else:
            assert agent.deep_config.model.model_config.model_name not in ("first-model", "second-model")
            assert Path(agent.deep_config.workspace.root_path) != root
            assert h.adapter._last_resolved_model.model_config.model_name not in ("first-model", "second-model")


async def test_change_work_components_in_handler_and_restore_defaults(real_work, host):
    h = real_work
    h.raw["modes"] = {"agent": {"rails": ["TaskPlanningRail"], "tools": ["read_pdf"]}}
    h.raw["permissions"]["mode"] = "manual"
    enabled = False

    async def edit(event, ops, next_handler):
        output = await next_handler(event)
        if enabled:
            output.spec.tools[0].params["configured_tools"] = ["web_fetch_webpage"]
            output.spec.rails[0].params["configured_rails"] = []
        return output

    host.bus.register_event_handler(AGENT_SPEC_BUILD, edit, {})
    await h.create()
    agent = h.adapter._instance
    for enabled in (True, True, False):
        await h.adapter.reload_agent_config(h.raw, {}, reload_scopes={"packages"})
        assert [card.name for card in h.adapter._tool_cards] == (["fetch_webpage"] if enabled else ["read_pdf"])
        assert (agent.ability_manager.get("fetch_webpage") is not None) is enabled
        assert (h.adapter._task_planning_rail is None) is enabled


@pytest.mark.parametrize("kind", ["rails", "tools"])
async def test_factory_binding_with_empty_spec_list(host, tmp_path, kind):
    source = PACKAGE.replace("return output", f"output.spec.{kind} = []\n        return output")
    await _install(host, tmp_path, source=source)
    ctx = WorkBuildContext(spec_builder=_spec, extension_bus=host.bus)
    spec = await agent_spec.prepare_build(ctx)
    assert spec.rails[0].params["extension_names"] == ["ReviewRail"]
    assert spec.tools[0].params["extension_names"] == ["spec_count"]
    assert getattr(spec, kind)[0].params["configured_" + kind] == []


async def test_direct_empty_tools_retire_previous_cards(spec_session, host):
    mode, h = spec_session
    h.raw["permissions"]["mode"] = "manual"
    key = "code" if mode == "code" else "agent"
    h.raw["modes"] = {key: {"rails": [], "tools": ["web_fetch_webpage"]}}
    remove = False

    async def clear(event, ops, next_handler):
        output = await next_handler(event)
        if remove:
            output.spec.tools = []
        return output

    host.bus.register_event_handler(AGENT_SPEC_BUILD, clear, {})
    if mode == "work":
        await h.create()
    else:
        await _create(h)
    agent = h.adapter._instance
    initial = agent.ability_manager.get("fetch_webpage")
    assert initial is not None
    remove = True
    await h.adapter.reload_agent_config(h.raw, {}, reload_scopes={"packages"})
    assert agent.ability_manager.get("fetch_webpage") is None
    assert Runner.resource_mgr.get_tool(initial.id) is None
    remove = False
    await h.adapter.reload_agent_config(h.raw, {}, reload_scopes={"packages"})
    assert agent.ability_manager.get("fetch_webpage") is not None


async def test_code_retains_reused_factory_instance_until_uninstall(code_cold, host, tmp_path):
    code_cold.raw["permissions"]["mode"] = "manual"
    source = PACKAGE.replace("class Extension:", "cached = make_tool()\n\nclass Extension:").replace(
        'output.tool_factories["spec_count"] = make_tool', 'output.tool_factories["spec_count"] = lambda: cached',
    )
    await _install(host, tmp_path, source=source)
    await _create(code_cold)
    adapter = code_cold.adapter
    card = adapter._instance.ability_manager.get("spec_count")
    original = Runner.resource_mgr.get_tool(card.id)
    await adapter.reload_agent_config(code_cold.raw, {}, reload_scopes={"packages"})
    assert Runner.resource_mgr.get_tool(card.id) is original
    assert await original.invoke({"value": "abc"}) == 3
    await host.manager.uninstall("test.spec")
    await adapter.reload_agent_config(code_cold.raw, {}, reload_scopes={"packages"})
    assert adapter._instance.ability_manager.get("spec_count") is None
    assert Runner.resource_mgr.get_tool(card.id) is None


async def test_final_output_controls_factory_replacement_and_removal(host, tmp_path):
    outer = PACKAGE.replace("output.spec.max_iterations = 73", "output.spec.max_iterations = 42").replace(
        'output.rail_factories["ReviewRail"] = ReviewRail', "output.rail_factories.clear()",
    )
    inner = PACKAGE.replace("return len(value)", "return -1").replace(
        "return output", "raise RuntimeError('test')",
    )
    await _install(host, tmp_path, "test.outer", outer)
    await _install(host, tmp_path, "test.inner", inner)
    ctx = WorkBuildContext(spec_builder=_spec, extension_bus=host.bus)
    spec = await agent_spec.prepare_build(ctx)
    assert spec.max_iterations == 42
    assert spec.rails[0].build(language="cn", context=ctx) == []
    spec.tools[0].build(language="cn", context=ctx)
    tool, = ctx.artifacts.tools
    assert await tool.invoke({"value": "abc"}) == 3


async def test_unchanged_work_sections_and_filter(cold, host, tmp_path):
    await _install(host, tmp_path, source=PACKAGE.replace('self.configure, {}', 'self.configure, {"mode": "code"}'))
    await cold.create()
    ctx = cold.adapter._work_build_context
    config = cold.adapter._instance.deep_config
    assert ctx.artifacts.effective_spec.system_prompt == cold.adapter._build_identity_prompt()
    assert config.system_prompt_sections
    assert not ctx.artifacts.tools and not ctx.artifacts.rails


async def _check_prompt_reset(harness, host, create, mode):
    harness.raw["permissions"]["mode"] = "manual"
    await create()
    adapter = harness.adapter
    agent = adapter._instance
    default_prompt = agent.react_agent.config.prompt_template[0]["content"]
    original_sections = agent.deep_config.system_prompt_sections
    override = "Test extension prompt override"

    async def edit_prompt(event, ops, next_handler):
        output = await next_handler(event)
        output.spec.system_prompt = override
        return output

    host.bus.register_event_handler(AGENT_SPEC_BUILD, edit_prompt, {"mode": mode})
    await adapter.reload_agent_config(harness.raw, {}, reload_scopes={"packages"})
    assert override in agent.react_agent.config.prompt_template[0]["content"]
    assert agent.deep_config.system_prompt_sections is None

    override = None
    await adapter.reload_agent_config(harness.raw, {}, reload_scopes={"packages"})
    assert agent.react_agent.config.prompt_template[0]["content"] == default_prompt
    builder = agent.system_prompt_builder
    assert original_sections and agent.deep_config.system_prompt_sections
    for section in original_sections:
        assert builder.get_section(section.name).render(builder.language) == section.render(builder.language)
    ctx = adapter._work_build_context if mode == "work" else adapter._code_build_context
    assert ctx.artifacts.effective_spec.system_prompt

    override = ""
    await adapter.reload_agent_config(harness.raw, {}, reload_scopes={"packages"})
    assert agent.deep_config.system_prompt == ""
    assert agent.deep_config.system_prompt_sections is None
    assert "Test extension prompt override" not in agent.react_agent.config.prompt_template[0]["content"]


async def test_work_reload_none_restores_default_prompt(real_work, host):
    await _check_prompt_reset(real_work, host, real_work.create, "work")


async def test_code_reload_none_restores_default_prompt(code_cold, host):
    await _check_prompt_reset(code_cold, host, lambda: _create(code_cold), "code")


async def test_cancellation_releases_transient_output(host):
    async def cancel(event, ops, next_handler):
        await next_handler(event)
        raise asyncio.CancelledError

    host.bus.register_event_handler(AGENT_SPEC_BUILD, cancel, {})
    ctx = WorkBuildContext(spec_builder=_spec, extension_bus=host.bus)
    with pytest.raises(asyncio.CancelledError):
        await agent_spec.prepare_build(ctx)
    assert ctx.output is None and ctx.spec_builder is None and ctx.run_build is None and not ctx.factories


async def test_failed_work_reload_restores_the_previous_tool_and_rail(cold, host, tmp_path, monkeypatch):
    await _install(host, tmp_path)
    await cold.create()
    agent = cold.adapter._instance
    previous = cold.adapter._work_build_context
    old_tool, = previous.artifacts.tools
    old_rail, = previous.artifacts.rails
    config = agent.deep_config
    ctx = WorkBuildContext(spec_builder=_spec, extension_bus=host.bus, tool_owner_id=previous.tool_owner_id)
    spec = await agent_spec.prepare_build(ctx)
    spec.rails[0].build(language="cn", context=ctx)
    spec.tools[0].build(language="cn", context=ctx)

    def reject(candidate):
        raise ValueError("rejected config")

    monkeypatch.setattr(agent, "configure", reject)
    with pytest.raises(ValueError, match="rejected config"):
        await apply_work_reload(agent, config, previous, ctx)
    assert old_rail in agent.configured_rails()
    assert Runner.resource_mgr.get_tool(old_tool.card.id) is old_tool
    assert agent.deep_config is config


async def test_example_zip_installs_and_counts_characters(cold, host, tmp_path):
    source = Path(__file__).resolve().parents[3] / "examples/extensions_v2/agent_spec_build"
    archive = tmp_path / "agent-spec.zip"
    with ZipFile(archive, "w") as package:
        for name in ("manifest.json", "extension.py", "README.md", "README_EN.md"):
            package.write(source / name, name)
    report, = await host.manager.install([archive])
    assert report.status == "SUCCESS"
    await cold.create()
    agent = cold.adapter._instance
    assert agent.deep_config.max_iterations == 100
    assert agent.deep_config.system_prompt_sections
    card, = [item for item in agent.deep_config.tools if item.name == "demo_text_length"]
    assert await Runner.resource_mgr.get_tool(card.id).invoke({"text": "你好abc"}) == 5
    assert any(type(rail).__name__ == "ReviewRail" for rail in agent.configured_rails())


async def test_code_tool_policy_still_applies_to_package_tools(code_cold, host, tmp_path):
    await _install(host, tmp_path)
    adapter = code_cold.adapter
    await adapter.create_instance(
        {"channel_id": "web", "project_dir": str(code_cold.root)},
        mode="code", sub_mode="normal",
        agent_definition={"name": "restricted", "instructions": "Summarize.", "tools": []},
    )
    agent = adapter._instance
    card, = [item for item in agent.deep_config.tools if item.name == "spec_count"]
    assert Runner.resource_mgr.get_tool(card.id) is not None
    assert not any(item.name == card.name for item in agent.ability_manager.list())
    with pytest.raises(ValueError, match="allowlist denied"):
        await agent.ability_manager.execute(None, card, None)
    await adapter.cleanup()
    assert Runner.resource_mgr.get_tool(card.id) is None


@pytest.mark.parametrize("change, message", [
    ("output.rail_factories['alias'] = ReviewRail", "duplicate extension rail"),
    ("output.tool_factories['wrong_name'] = make_tool", "matching its declared name"),
])
async def test_bad_component_never_reaches_work_agent(cold, host, tmp_path, change, message):
    await _install(host, tmp_path, source=PACKAGE.replace("return output", change + "\n        return output"))
    with pytest.raises(ValueError, match=message):
        await cold.create()
    assert not cold.adapter._work_build_context
    assert not cold.instances


async def test_work_rejects_factory_named_after_a_configured_tool(cold, host, tmp_path):
    source = PACKAGE.replace('output.tool_factories["spec_count"]', f"output.tool_factories[{cold.tool.card.name!r}]")
    await _install(host, tmp_path, source=source)
    with pytest.raises(ValueError, match="reserved factory name"):
        await cold.create()
    assert not cold.instances


@pytest.fixture
def declaration_order(monkeypatch):
    """Observe default creation and full reload without replacing SDK providers."""
    monkeypatch.setattr(assembly, "_ASSEMBLY", None)
    calls = []
    prepare = agent_spec.prepare_build
    resolve = agent_spec.resolve_reload_parts

    async def observe_prepare(ctx, **kwargs):
        assert ctx.artifacts.effective_spec is None
        assert callable(ctx.spec_builder)
        calls.append(("prepare", ctx))
        return await prepare(ctx, **kwargs)

    async def observe_reload(ctx, **kwargs):
        calls.append(("reload", ctx))
        return await resolve(ctx, **kwargs)

    monkeypatch.setattr(agent_spec, "prepare_build", observe_prepare)
    monkeypatch.setattr(agent_spec, "resolve_reload_parts", observe_reload)
    return calls


async def test_code_no_bus_declares_once_per_build(code_cold, declaration_order):
    adapter = code_cold.adapter
    await _create(code_cold)
    first = adapter._code_build_context
    await adapter.reload_agent_config(code_cold.raw, {}, reload_scopes={"packages"})
    second = adapter._code_build_context
    assert first is not second
    assert declaration_order == [("prepare", first), ("reload", second), ("prepare", second)]
    assert adapter._code_agent_spec is second.artifacts.effective_spec


async def test_work_no_bus_declares_once_per_build(cold, declaration_order, monkeypatch):
    adapter = cold.adapter
    monkeypatch.setattr(adapter, "_build_skill_rail", lambda *args, **kwargs: None)
    await cold.create()
    first = adapter._work_build_context
    await adapter.reload_agent_config(cold.raw, {}, reload_scopes={"packages"})
    second = adapter._work_build_context
    assert first is not second
    assert declaration_order == [("prepare", first), ("reload", second), ("prepare", second)]
    assert adapter._instance.deep_config.model is cold.model


@pytest.mark.parametrize("context_type", [CodeBuildContext, WorkBuildContext])
@pytest.mark.parametrize("failure", [RuntimeError, asyncio.CancelledError])
async def test_reload_releases_factories_if_composition_fails(context_type, failure):
    ctx = context_type(spec_builder=_spec)
    ctx.factories["rails", "Probe"] = object

    async def fail(spec):
        assert spec is ctx.artifacts.effective_spec
        assert ctx.factories
        raise failure()

    with pytest.raises(failure):
        await agent_spec.resolve_reload_parts(ctx, compose_spec=fail)
    assert not ctx.factories and ctx.spec_builder is None and ctx.output is None


async def test_plain_sdk_context_preserves_caller_spec(code_cold, host, tmp_path, build_calls):
    await _install(host, tmp_path)
    code_cold.raw["permissions"]["mode"] = "manual"
    adapter = code_cold.adapter
    context = BuildContext()
    spec = DeepAgentSpec(
        model=agent_spec.model_spec(code_cold.model),
        system_prompt="Caller prompt",
        max_iterations=13,
        enable_task_loop=False,
    )
    await adapter.create_instance(
        {"channel_id": "web", "project_dir": str(tmp_path)},
        mode="code", spec=spec, build_context=context,
    )

    create, prepare = build_calls
    create.assert_not_awaited()
    prepare.assert_not_awaited()
    assert context.project_dir is None
    assert adapter._code_build_context is not context
    assert adapter._code_agent_spec.system_prompt == spec.system_prompt
    assert adapter._instance.deep_config.max_iterations == 13
    assert not any(type(rail).__name__ == "ReviewRail" for rail in adapter._instance.configured_rails())


async def test_code_creation_without_extension_bus(code_cold, build_calls, monkeypatch):
    monkeypatch.setattr(assembly, "_ASSEMBLY", None)
    await _create(code_cold)
    create, prepare = build_calls
    assert create.await_count == prepare.await_count == 1
    ctx = create.await_args.args[0]
    assert ctx.artifacts.effective_spec is code_cold.adapter._code_agent_spec
    assert ctx.spec_builder is ctx.run_build is None


async def test_work_creation_without_extension_bus(cold, build_calls, monkeypatch):
    monkeypatch.setattr(assembly, "_ASSEMBLY", None)
    await cold.create()
    create, prepare = build_calls
    assert create.await_count == prepare.await_count == 1
    ctx = create.await_args.args[0]
    assert ctx.artifacts.effective_spec is not None
    assert ctx.spec_builder is ctx.run_build is None
    assert cold.adapter._instance.deep_config.model is cold.model


@pytest.mark.parametrize("failure", [RuntimeError, asyncio.CancelledError])
async def test_build_entry_clears_factories_on_materialization_failure(host, tmp_path, failure):
    await _install(host, tmp_path)

    async def fail(ctx):
        assert ("tools", "spec_count") in ctx.factories
        assert ctx.artifacts.effective_spec.max_iterations == 73
        raise failure()

    ctx = WorkBuildContext(spec_builder=_spec, extension_bus=host.bus, run_build=fail)
    with pytest.raises(failure):
        await agent_spec.build_deepagent(ctx)
    assert ctx.run_build is ctx.spec_builder is ctx.output is None
    assert not ctx.factories


@pytest.mark.parametrize("mode, registration", [
    ("agent.work.normal", "event"), ("agent.work.plan", "event"), ("agent.work.normal", "legacy"),
])
async def test_work_spec_build_reuses_session_and_registration_plan(cold, host, monkeypatch, mode, registration):
    from threading import get_ident

    from jiuwenswarm.agents.swarm import registry
    from jiuwenswarm.server.runtime.agent_adapter import interface_deep

    if registration == "legacy":
        monkeypatch.setattr(registry, "supports_subagent_registration_event", lambda: False)
    adapter = cold.adapter
    cold.raw["react"].update(
        max_iterations=20, subagents={"general_agent": {"enabled": True, "task_timeout_s": 120}},
        tool_call_timeouts={"tools": {"bash": 12}},
    )
    monkeypatch.setattr(adapter, "_build_skill_rail", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        adapter, "_build_subagents_with_general_purpose",
        type(adapter)._build_subagents_with_general_purpose.__get__(adapter),
    )
    build = DeepAgentSpec.build
    loop_thread = get_ident()
    calls = []

    def build_once(spec, ctx):
        calls.append((get_ident(), spec, ctx))
        return build(spec, ctx)

    def reject_factory(*args, **kwargs):
        pytest.fail("Work must use DeepAgentSpec.build")

    async def configure(event, ops, next_handler):
        output = await next_handler(event)
        if "web_fetch_webpage" in output.spec.tools[0].params["configured_tools"]:
            output.spec.max_iterations = 73
        return output

    host.bus.register_event_handler(AGENT_SPEC_BUILD, configure, {})
    monkeypatch.setattr(DeepAgentSpec, "build", build_once)
    monkeypatch.setattr(interface_deep, "create_deep_agent", reject_factory)
    await adapter.create_instance({"channel_id": "web", "project_dir": str(cold.root)}, mode=mode)
    instance = adapter._instance
    ctx = adapter._work_build_context
    (worker, runtime_spec, runtime_ctx), = calls
    assert worker != loop_thread
    assert runtime_spec is not ctx.artifacts.effective_spec
    assert runtime_ctx.artifacts.effective_spec is None
    assert runtime_ctx.model is runtime_ctx.subagent_plan is runtime_ctx.registered_tools is None
    assert runtime_ctx.adapter is runtime_ctx.event_loop is runtime_ctx.build_subagents is None
    assert not runtime_ctx.config_base and not runtime_ctx.react_config
    assert ctx.artifacts.effective_spec.sys_operation is None
    if supports_subagent_output():
        assert [item.agent_card.name for item in ctx.artifacts.effective_spec.subagents] == [
            "general-purpose", "statusline-setup",
        ]
    else:
        assert ctx.artifacts.effective_spec.subagents is None
    cfg = instance.deep_config
    assert cfg.max_iterations == 73
    assert cfg.model is cold.model and cfg.workspace is ctx.workspace and cfg.sys_operation is cold.sysop
    assert cfg.subagent_registration_mode == registration
    if registration == "event":
        assert {sub.agent_card.name for sub in cfg.event_subagent_configs} == {"general-purpose", "statusline-setup"}
    else:
        assert not cfg.event_subagent_configs
        assert {"general-purpose", "statusline-setup"} <= {sub.agent_card.name for sub in cfg.subagents}
    assert cfg.subagent_timeouts["general-purpose"].task_timeout_s == 120
    assert cfg.tool_call_timeouts.tools["bash"] == 12
    assert bool(cfg.system_prompt_sections) == (mode == "agent.work.normal")
    assert not ctx.artifacts.tools and not ctx.artifacts.rails
    assert not ctx.base_rails and not ctx.tool_cards

    resolve = DeepAgentSpec.resolve_parts
    resolved = []

    def observe(spec, context):
        parts = resolve(spec, context)
        assert spec.max_iterations == 73
        assert parts.config.model is cold.model and parts.config.sys_operation is cold.sysop
        assert parts.config.workspace is context.workspace
        assert parts.config.subagent_registration_mode == registration
        assert parts.config.subagent_timeouts["general-purpose"].task_timeout_s == 120
        assert parts.config.tool_call_timeouts.tools["bash"] == 12
        assert bool(parts.config.system_prompt_sections) == (mode == "agent.work.normal")
        resolved.append(parts.config)
        return parts

    configure_agent = instance.configure
    applied = []

    def apply(config, **kwargs):
        applied.append(config)
        return configure_agent(config, **kwargs)

    monkeypatch.setattr(instance, "configure", apply)
    monkeypatch.setattr(DeepAgentSpec, "resolve_parts", observe)
    await adapter.reload_agent_config(cold.raw, {}, reload_scopes={"packages"})
    assert adapter._instance is instance and instance.deep_config.max_iterations == 73
    assert len(calls) == len(resolved) == 1
    assert any(config is resolved[0] for config in applied)
    assert instance.deep_config.sys_operation is cold.sysop
    current = adapter._work_build_context
    assert current.model is current.sys_operation is current.subagent_plan is None
    assert not current.factories and not current.base_rails and current.tool_cards is None
    assert not current.config_base and not current.extras


@pytest.mark.parametrize("enabled, mode", [(True, "manual"), (False, "manual"), (True, "auto")])
async def test_work_build_failure_removes_only_owned_tools(cold, host, tmp_path, monkeypatch, enabled, mode):
    from openjiuwen.harness import DeepAgent

    cold.raw["permissions"].update(enabled=enabled, mode=mode)
    await _install(host, tmp_path)
    key = "spec_count_" + cold.adapter._tool_owner_id()

    def reject_configure(*args, **kwargs):
        assert Runner.resource_mgr.get_tool(key) is not None
        raise RuntimeError("rejected during configure")

    monkeypatch.setattr(DeepAgent, "configure", reject_configure)
    with pytest.raises(RuntimeError, match="rejected during configure"):
        await cold.create()
    assert cold.adapter._instance is None
    assert Runner.resource_mgr.get_tool(key) is None
    assert Runner.resource_mgr.get_tool(cold.tool.card.id) is None
    assert Runner.resource_mgr.get_tool(cold.shared_tool.card.id) is cold.shared_tool


async def test_work_failed_tool_registration_is_rolled_back(cold, host, tmp_path, monkeypatch):
    from jiuwenswarm.agents.harness.work import spec as work_spec

    cold.raw["permissions"]["mode"] = "manual"
    await _install(host, tmp_path)
    register = work_spec.register_tool
    key = "spec_count_" + cold.adapter._tool_owner_id()

    def fail_after_register(tool, owner):
        register(tool, owner)
        assert Runner.resource_mgr.get_tool(key) is tool
        raise RuntimeError("registration interrupted")

    monkeypatch.setattr(work_spec, "register_tool", fail_after_register)
    with pytest.raises(RuntimeError, match="registration interrupted"):
        await cold.create()
    assert not cold.instances
    assert Runner.resource_mgr.get_tool(key) is None
    assert Runner.resource_mgr.get_tool(cold.shared_tool.card.id) is cold.shared_tool


async def test_work_worker_cancellation_publishes_for_cleanup(cold, host, tmp_path, monkeypatch):
    from threading import Event

    from openjiuwen.harness import DeepAgent

    await _install(host, tmp_path)
    started, release = Event(), Event()
    configure = DeepAgent.configure
    key = "spec_count_" + cold.adapter._tool_owner_id()

    def pause(instance, *args, **kwargs):
        started.set()
        assert release.wait(timeout=10)
        return configure(instance, *args, **kwargs)

    monkeypatch.setattr(DeepAgent, "configure", pause)
    task = asyncio.create_task(cold.create())
    try:
        assert await asyncio.to_thread(started.wait, 5)
        assert Runner.resource_mgr.get_tool(key) is not None
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert cold.adapter._permission_state.permission_cleanup_complete
    assert Runner.resource_mgr.get_tool(key) is None
    assert Runner.resource_mgr.get_tool(cold.shared_tool.card.id) is cold.shared_tool
    ctx = cold.adapter._work_build_context
    assert ctx.run_build is None and not ctx.factories


async def test_work_runtime_media_and_restricted_definition(cold, host):
    from openjiuwen.harness import AudioModelConfig, VisionModelConfig

    adapter = cold.adapter
    adapter._vision_model_config = VisionModelConfig(model="test-vision")
    adapter._audio_model_config = AudioModelConfig(transcription_model="test-transcription")
    seen = []

    async def observe(event, ops, next_handler):
        output = await next_handler(event)
        seen.append((output.spec.vision_model, output.spec.audio_model, output.spec.sys_operation))
        return output

    host.bus.register_event_handler(AGENT_SPEC_BUILD, observe, {})
    await adapter.create_instance(
        {"channel_id": "web", "project_dir": str(cold.root)}, mode="agent.work.normal",
        agent_definition={
            "name": "limited", "description": "Test", "instructions": "Review the report.",
            "tools": [cold.tool.card.name], "skills": [], "max_iterations": 6,
        },
    )
    assert seen == [(None, None, None)]
    cfg = adapter._instance.deep_config
    assert cfg.vision_model_config.model == "test-vision"
    assert cfg.audio_model_config.transcription_model == "test-transcription"
    assert "Review the report." in cfg.system_prompt and not cfg.system_prompt_sections
    assert not cfg.subagents and cfg.max_iterations == 6
    assert [tool.name for tool in adapter._instance.ability_manager.list()] == [cold.tool.card.name]


@pytest.mark.parametrize("add_general", [False, True])
async def test_work_build_creates_base_components_once_inside_sdk(cold, host, monkeypatch, add_general):
    from threading import get_ident

    adapter = cold.adapter
    stages = []
    declarations = []
    build = DeepAgentSpec.build
    rails = adapter._build_agent_rails
    tools = adapter._get_tool_cards_sync
    main_thread = get_ident()

    async def observe(event, ops, next_handler):
        output = await next_handler(event)
        stages.append("event")
        declarations.append((output.spec.rails[0].params["configured_rails"],
                             output.spec.tools[0].params["configured_tools"]))
        return output

    def build_once(spec, ctx):
        stages.append("build")
        instance = build(spec, ctx)
        stages.append("return")
        return instance

    def build_rails(*args, **kwargs):
        assert get_ident() != main_thread
        stages.append("rails")
        return rails(*args, **kwargs)

    def build_tools(*args, **kwargs):
        assert get_ident() != main_thread
        stages.append("tools")
        return tools(*args, **kwargs)

    def delegates(**kwargs):
        stages.append("delegates")
        result = type(adapter)._build_subagents_with_general_purpose(adapter, **kwargs)
        stages.append("composed")
        return result

    host.bus.register_event_handler(AGENT_SPEC_BUILD, observe, {})
    monkeypatch.setattr(DeepAgentSpec, "build", build_once)
    monkeypatch.setattr(adapter, "_build_agent_rails", build_rails)
    monkeypatch.setattr(adapter, "_get_tool_cards_sync", build_tools)
    cold.raw["react"]["subagents"] = {"general_agent": {"enabled": add_general}}
    monkeypatch.setattr(adapter, "_build_subagents_with_general_purpose", delegates)
    await cold.create()
    order = ["tools", "composed"] if add_general else ["composed", "tools"]
    if supports_subagent_output() and not add_general:
        assert stages == ["event", "build", "rails", "tools", "return"]
    else:
        assert stages == ["event", "build", "rails", "delegates", *order, "return"]
    (rail_names, tool_names), = declarations
    assert rail_names == list(WORK_RAILS)
    assert tool_names == list(WORK_TOOLS)
    assert type(adapter._permission_rail).__name__ == "AutoPermissionInterruptRail"
    assert adapter._tool_cards == [cold.tool.card, cold.shared_tool.card]
    ctx = adapter._work_build_context
    assert ctx.adapter is ctx.event_loop is ctx.build_subagents is None
    assert not ctx.config_base and not ctx.react_config


async def test_work_invalid_spec_skips_base_registrations(cold, host, monkeypatch):
    from unittest.mock import Mock

    async def invalidate(event, ops, next_handler):
        output = await next_handler(event)
        output.spec.max_iterations = -1
        return output

    host.bus.register_event_handler(AGENT_SPEC_BUILD, invalidate, {})
    extra_rails = Mock(return_value=[])
    extra_tools = Mock(return_value=[])
    monkeypatch.setattr(cold.adapter, "_load_extra_rails_from_env", extra_rails)
    monkeypatch.setattr(cold.adapter, "_load_extra_tools_from_env", extra_tools)
    rails = Mock(wraps=cold.adapter._build_agent_rails)
    monkeypatch.setattr(cold.adapter, "_build_agent_rails", rails)
    with pytest.raises(ValueError):
        await cold.create()
    rails.assert_not_called()
    extra_rails.assert_not_called()
    extra_tools.assert_not_called()
    assert "tool_registered_before_instance" not in cold.events


@pytest.fixture
async def real_work(tmp_path, monkeypatch):
    async with build_cold_host(tmp_path, monkeypatch, real_components=True) as work:
        yield work


@pytest.mark.parametrize("reject", [False, True])
async def test_work_reload_hands_off_same_id_between_builtin_and_extension(
    real_work, host, tmp_path, monkeypatch, reject,
):
    from openjiuwen.harness.tools.web.fetch_webpage import WebFetchWebpageTool

    adapter = real_work.adapter
    real_work.raw["permissions"]["mode"] = "manual"
    settings = {"rails": [], "tools": ["web_fetch_webpage"]}
    real_work.raw["modes"] = {"agent": settings}
    await real_work.create()
    agent = adapter._instance
    key = agent.ability_manager.get("fetch_webpage").id
    builtin = Runner.resource_mgr.get_tool(key)
    assert isinstance(builtin, WebFetchWebpageTool)
    original, = await agent.ability_manager.list_tool_info(names=["fetch_webpage"])

    await _install(host, tmp_path, source=PACKAGE.replace("spec_count", "fetch_webpage"))
    settings["tools"] = []
    if reject:
        register = agent.register_rail

        async def reject_extension(rail, *args, **kwargs):
            if type(rail).__name__ == "ReviewRail":
                raise RuntimeError("extension rejected")
            return await register(rail, *args, **kwargs)

        monkeypatch.setattr(agent, "register_rail", reject_extension)
        with pytest.raises(RuntimeError, match="extension rejected"):
            await adapter.reload_agent_config(real_work.raw, {}, reload_scopes={"packages"})
        assert Runner.resource_mgr.get_tool(key) is builtin
    else:
        await adapter.reload_agent_config(real_work.raw, {}, reload_scopes={"packages"})
        info, = await agent.ability_manager.list_tool_info(names=["fetch_webpage"])
        assert info.parameters["required"] == ["value"]
        assert await Runner.resource_mgr.get_tool(key).invoke({"value": "abc"}) == 3
        await host.manager.uninstall("test.spec")
        settings["tools"] = ["web_fetch_webpage"]
        await adapter.reload_agent_config(real_work.raw, {}, reload_scopes={"packages"})

    assert adapter._instance is agent
    assert isinstance(Runner.resource_mgr.get_tool(key), WebFetchWebpageTool)
    info, = await agent.ability_manager.list_tool_info(names=["fetch_webpage"])
    assert info.parameters == original.parameters
    assert info.description == original.description


async def test_work_reload_can_replace_deselected_shared_tool(real_work, host, tmp_path):
    adapter = real_work.adapter
    real_work.raw["permissions"]["mode"] = "manual"
    real_work.raw["modes"] = {"agent": {"rails": [], "tools": ["read_pdf"]}}
    await real_work.create()
    agent = adapter._instance
    shared = agent.ability_manager.get("read_pdf")
    original = Runner.resource_mgr.get_tool(shared.id)
    assert shared.stateless and original is not None

    real_work.raw["modes"]["agent"]["tools"] = []
    await _install(host, tmp_path, source=PACKAGE.replace("spec_count", "read_pdf"))
    await adapter.reload_agent_config(real_work.raw, {}, reload_scopes={"packages"})
    key = agent.ability_manager.get("read_pdf").id
    assert key != shared.id
    assert await Runner.resource_mgr.get_tool(key).invoke({"value": "abc"}) == 3
    assert Runner.resource_mgr.get_tool(shared.id) is original


@pytest.mark.parametrize("name", ["todo_write", "read_file", "skill_tool", "ask_user"])
async def test_work_build_rejects_rail_tool_name(real_work, host, tmp_path, name):
    adapter = real_work.adapter
    real_work.raw["permissions"]["mode"] = "manual"
    await _install(host, tmp_path, source=PACKAGE.replace("spec_count", name))
    with pytest.raises(ValueError, match="reserved factory name"):
        await real_work.create()
    assert adapter._instance is None
    assert Runner.resource_mgr.get_tool(f"{name}_{adapter._tool_owner_id()}") is None


@pytest.fixture
def enterprise_skills(monkeypatch):
    from openjiuwen.harness.security.skill_authorization import get_skill_grant_store, set_skill_grant_store

    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    previous = get_skill_grant_store()
    try:
        yield
    finally:
        set_skill_grant_store(previous)


async def test_work_build_reserves_skill_complete_when_authorization_enabled(
    real_work, host, tmp_path, enterprise_skills,
):
    real_work.raw["permissions"]["skill_authorization"] = {"enabled": True}
    await _install(host, tmp_path, source=PACKAGE.replace("spec_count", "skill_complete"))
    with pytest.raises(ValueError, match="reserved factory name"):
        await real_work.create()
    assert Runner.resource_mgr.get_tool("skill_complete_" + real_work.adapter._tool_owner_id()) is None


async def test_work_reload_reserves_skill_complete_without_rail_bundle(real_work, host, tmp_path, enterprise_skills):
    adapter = real_work.adapter
    real_work.raw["permissions"].update(mode="manual", skill_authorization={"enabled": False})
    source = PACKAGE.replace("spec_count", "skill_complete").replace(
        'output.rail_factories["ReviewRail"] = ReviewRail', "output.spec.rails = []",
    )
    await _install(host, tmp_path, source=source)
    await real_work.create()
    previous = adapter._work_build_context
    card = adapter._instance.ability_manager.get("skill_complete")
    real_work.raw["permissions"]["skill_authorization"]["enabled"] = True
    real_work.change()
    with pytest.raises(ValueError, match="reserved factory name"):
        await adapter.reload_agent_config(real_work.raw, {}, reload_scopes={"packages", "permissions"})
    assert adapter._work_build_context is previous
    assert adapter._instance.ability_manager.get("skill_complete") is card
    assert await Runner.resource_mgr.get_tool(card.id).invoke({"value": "abc"}) == 3


@pytest.fixture
def work_without_delegates(real_work, monkeypatch):
    monkeypatch.delattr(real_work.adapter, "_resolve_enable_subagent_runtime")
    real_work.raw["react"]["subagent_runtime"] = {"enabled": True}
    real_work.raw["react"]["subagents"] = {"statusline-setup": {"enabled": False}}
    return real_work


@pytest.mark.parametrize("name", [
    "subagent_spawn", "subagent_wait", "subagent_list", "subagent_send_input", "subagent_close", "subagent_resume",
])
async def test_work_build_reserves_runtime_tools_before_first_delegate(work_without_delegates, host, tmp_path, name):
    await _install(host, tmp_path, source=PACKAGE.replace("spec_count", name))
    with pytest.raises(ValueError, match="reserved factory name"):
        await work_without_delegates.create()
    assert Runner.resource_mgr.get_tool(f"{name}_{work_without_delegates.adapter._tool_owner_id()}") is None


async def test_work_reload_reserves_runtime_tools_of_retained_rail(work_without_delegates, host, tmp_path):
    from openjiuwen.core.single_agent import AgentCard
    from openjiuwen.harness.extension_binder import apply_extension_hot
    from openjiuwen.harness.resources.extension_resolver import ExtensionParts
    from openjiuwen.harness.schema.config import SubAgentConfig

    work = work_without_delegates
    adapter = work.adapter
    work.raw["permissions"]["mode"] = "manual"
    await work.create()
    agent = adapter._instance
    previous = adapter._work_build_context

    async def bind_child(name: str) -> None:
        child = SubAgentConfig(agent_card=AgentCard(name=name, description=name), system_prompt=name)
        await apply_extension_hot(agent, ExtensionParts(subagents=[child]))

    # A browser-only roster uses task_tool until the first runtime delegate arrives.
    await bind_child("browser_agent")
    assert agent.ability_manager.get("task_tool") is not None
    assert agent.ability_manager.get("subagent_spawn") is None

    await _install(host, tmp_path, source=PACKAGE.replace("spec_count", "subagent_spawn"))
    with pytest.raises(ValueError, match="reserved factory name"):
        await adapter.reload_agent_config(work.raw, {}, reload_scopes={"packages"})
    assert adapter._work_build_context is previous
    assert agent.ability_manager.get("subagent_spawn") is None
    assert Runner.resource_mgr.get_tool("subagent_spawn_" + adapter._tool_owner_id()) is None
    await bind_child("review_agent")
    for name in ("subagent_spawn", "subagent_wait", "subagent_list"):
        assert agent.ability_manager.get(name) is not None


@pytest.mark.parametrize("name", ["skill_complete", "subagent_spawn"])
async def test_work_allows_tool_when_corresponding_feature_is_off(real_work, host, tmp_path, name):
    real_work.raw["permissions"]["skill_authorization"] = {"enabled": False}
    real_work.raw["react"]["subagent_runtime"] = {"enabled": False}
    await _install(host, tmp_path, source=PACKAGE.replace("spec_count", name))
    await real_work.create()
    agent = real_work.adapter._instance
    card = agent.ability_manager.get(name)
    assert await Runner.resource_mgr.get_tool(card.id).invoke({"value": "abc"}) == 3


@pytest.mark.parametrize("name", ["todo_write", "read_file", "ask_user"])
async def test_work_reload_preserves_rail_tool_on_name_conflict(real_work, host, tmp_path, name):
    adapter = real_work.adapter
    real_work.raw["permissions"]["mode"] = "manual"
    await real_work.create()
    agent = adapter._instance
    previous = adapter._work_build_context
    card = agent.ability_manager.get(name)
    tool = Runner.resource_mgr.get_tool(card.id)
    original, = await agent.ability_manager.list_tool_info(names=[name])
    assert tool is not None

    await _install(host, tmp_path, source=PACKAGE.replace("spec_count", name))
    with pytest.raises(ValueError, match="reserved factory name"):
        await adapter.reload_agent_config(real_work.raw, {}, reload_scopes={"packages"})
    assert adapter._work_build_context is previous
    assert agent.ability_manager.get(name) is card
    assert Runner.resource_mgr.get_tool(card.id) is tool

    await host.manager.uninstall("test.spec")
    await adapter.reload_agent_config(real_work.raw, {}, reload_scopes={"packages"})
    await agent.ensure_initialized()
    current, = await agent.ability_manager.list_tool_info(names=[name])
    assert current.parameters == original.parameters
    assert Runner.resource_mgr.get_tool(card.id) is tool


async def test_work_reload_reserves_tool_of_newly_enabled_planner(real_work, host, tmp_path):
    adapter = real_work.adapter
    real_work.raw["permissions"]["mode"] = "manual"
    real_work.raw["modes"] = {"agent": {"rails": [], "tools": []}}
    await _install(host, tmp_path, source=PACKAGE.replace("spec_count", "todo_write"))
    await real_work.create()
    agent = adapter._instance
    key = agent.ability_manager.get("todo_write").id
    real_work.raw["modes"]["agent"]["rails"] = ["TaskPlanningRail"]
    with pytest.raises(ValueError, match="reserved factory name"):
        await adapter.reload_agent_config(real_work.raw, {}, reload_scopes={"agent_runtime"})
    assert adapter._task_planning_rail is None
    assert await Runner.resource_mgr.get_tool(key).invoke({"value": "abc"}) == 3


@pytest.mark.parametrize("tools", [[], ["web_fetch_webpage"]])
async def test_work_failed_first_extension_removes_tool_card(real_work, host, tmp_path, tools):
    adapter = real_work.adapter
    real_work.raw["permissions"]["mode"] = "manual"
    real_work.raw["modes"] = {"agent": {"rails": ["TaskPlanningRail"], "tools": tools}}
    await real_work.create()
    agent = adapter._instance
    previous = adapter._work_build_context
    original = agent.deep_config
    retained = {name: agent.ability_manager.get(name) for name in ("todo_write", "read_file")}
    source = PACKAGE.replace("    pass", '    def init(self, agent):\n        raise RuntimeError("mount failed")')
    await _install(host, tmp_path, source=source)
    with pytest.raises(RuntimeError, match="mount failed"):
        await adapter.reload_agent_config(real_work.raw, {}, reload_scopes={"packages"})

    assert adapter._work_build_context is previous
    assert agent.ability_manager.get("spec_count") is None
    assert Runner.resource_mgr.get_tool("spec_count_" + adapter._tool_owner_id()) is None
    if not tools:
        assert original.tools is None
    await agent.ensure_initialized()
    for name, card in retained.items():
        assert card is not None and agent.ability_manager.get(name) is card
    await host.manager.uninstall("test.spec")
    await adapter.reload_agent_config(real_work.raw, {}, reload_scopes={"packages"})
    await agent.ensure_initialized()
    assert "spec_count" not in {tool.name for tool in await agent.ability_manager.list_tool_info()}
    for name, card in retained.items():
        assert agent.ability_manager.get(name) is card
        assert Runner.resource_mgr.get_tool(card.id) is not None
    if tools:
        assert agent.ability_manager.get("fetch_webpage") is not None


@pytest.mark.parametrize("name", ["get_current_goal", "submit_goal_report"])
@pytest.mark.parametrize("permission, task_loop", [("manual", False), ("auto", True)])
async def test_work_reserves_goal_tools_before_interaction(real_work, host, tmp_path, name, permission, task_loop):
    real_work.raw["permissions"]["mode"] = permission
    real_work.raw["react"]["enable_task_loop"] = task_loop
    await _install(host, tmp_path, source=PACKAGE.replace("spec_count", name))
    with pytest.raises(ValueError, match="reserved factory name"):
        await real_work.create()
    assert real_work.adapter._instance is None
    assert Runner.resource_mgr.get_tool(f"{name}_{real_work.adapter._tool_owner_id()}") is None


@pytest.mark.parametrize("started", [False, True])
async def test_work_reload_protects_goal_tools_across_interaction_start(real_work, host, tmp_path, started):
    adapter = real_work.adapter
    real_work.raw["permissions"]["mode"] = "manual"
    await real_work.create()
    agent = adapter._instance
    if started:
        await adapter.start_interaction(adapter._parent_session_id)
    try:
        await _install(host, tmp_path, source=PACKAGE.replace("spec_count", "submit_goal_report"))
        with pytest.raises(ValueError, match="reserved factory name"):
            await adapter.reload_agent_config(real_work.raw, {}, reload_scopes={"packages"})
        await host.manager.uninstall("test.spec")
        await adapter.reload_agent_config(real_work.raw, {}, reload_scopes={"packages"})
        if not started:
            await adapter.start_interaction(adapter._parent_session_id)
        for name in ("get_current_goal", "submit_goal_report"):
            card = agent.ability_manager.get(name)
            assert card is not None and Runner.resource_mgr.get_tool(card.id).card is card
    finally:
        await adapter.stop_interaction()


@pytest.mark.parametrize("enabled, optimize, started", [
    (False, False, False), (True, False, False), (True, True, True),
])
async def test_work_failed_reload_restores_sdk_rails(real_work, host, tmp_path, enabled, optimize, started):
    from openjiuwen.core.single_agent.rail.base import AgentRail

    adapter = real_work.adapter
    real_work.raw["permissions"]["mode"] = "manual"
    real_work.raw["progressive_tool_enabled"] = enabled
    real_work.raw["progressive_tool_optimize"] = optimize
    real_work.raw["react"]["enable_task_loop"] = enabled
    await real_work.create()
    agent = adapter._instance
    if started:
        await adapter.start_interaction(adapter._parent_session_id)
    try:
        def sdk_rails():
            return [rail for rail in agent.configured_rails() if type(rail).__name__ in (
                "ProgressiveToolRail", "ToolRetrievalPromptRail", "TaskCompletionRail",
            )]

        pending = AgentRail()
        agent.add_rail(pending)
        original = sdk_rails()
        cards = {name: agent.ability_manager.get(name) for name in ("tool_search", "tool_call")}
        tools = {name: Runner.resource_mgr.get_tool(card.id) for name, card in cards.items() if card}
        assert bool(cards["tool_search"]) == enabled
        source = PACKAGE.replace("    pass", '    def init(self, agent):\n        raise RuntimeError("mount failed")')
        source = source.replace("output.spec.max_iterations = 73", (
            "output.spec.progressive_tool.enabled = True\n        output.spec.enable_task_loop = True"
        ))
        await _install(host, tmp_path, source=source)
        with pytest.raises(RuntimeError, match="mount failed"):
            await adapter.reload_agent_config(real_work.raw, {}, reload_scopes={"packages"})
        assert agent.is_pending_rail(pending)
        await agent.ensure_initialized()
        assert agent.is_registered_rail(pending)
        assert agent.deep_config.progressive_tool_enabled is enabled
        assert agent.deep_config.enable_task_loop is enabled
        assert sdk_rails() == original
        for name, card in cards.items():
            assert agent.ability_manager.get(name) is card
            if card:
                assert Runner.resource_mgr.get_tool(card.id) is tools[name]
    finally:
        if started:
            await adapter.stop_interaction()


@pytest.mark.parametrize("upgrade", [False, True])
async def test_work_failed_rail_cleanup_does_not_interrupt_rollback(real_work, host, tmp_path, upgrade):
    adapter = real_work.adapter
    real_work.raw["permissions"]["mode"] = "manual"
    real_work.raw["react"]["max_iterations"] = 20
    if upgrade:
        await _install(host, tmp_path)
    await real_work.create()
    agent = adapter._instance
    previous = adapter._work_build_context
    key = "spec_count_" + adapter._tool_owner_id()
    original = Runner.resource_mgr.get_tool(key)
    source = PACKAGE.replace("    pass", '''    def init(self, agent):
        raise RuntimeError("mount failed")

    def uninit(self, agent):
        raise RuntimeError("cleanup failed")''').replace("= 73", "= 86")
    await _install(host, tmp_path, source=source, version="2.0.0")
    with pytest.raises(RuntimeError, match="mount failed"):
        await adapter.reload_agent_config(real_work.raw, {}, reload_scopes={"packages"})
    await agent.ensure_initialized()
    assert adapter._work_build_context is previous
    assert agent.deep_config.max_iterations == agent.react_agent.config.max_iterations == (73 if upgrade else 20)
    assert Runner.resource_mgr.get_tool(key) is original
    if upgrade:
        rail, = previous.artifacts.rails
        assert rail in agent.configured_rails()
        await _check_count_tool(agent, key, "value", "Count characters.", 3)
    else:
        assert agent.ability_manager.get("spec_count") is None
    await host.manager.uninstall("test.spec")
    await adapter.reload_agent_config(real_work.raw, {}, reload_scopes={"packages"})
    assert agent.ability_manager.get("spec_count") is None
    assert Runner.resource_mgr.get_tool(key) is None


async def test_work_failed_old_rail_uninit_restores_detached_rail(real_work, host, tmp_path, monkeypatch):
    adapter = real_work.adapter
    real_work.raw["permissions"]["mode"] = "manual"
    await _install(host, tmp_path)
    await real_work.create()
    agent = adapter._instance
    previous = adapter._work_build_context
    rail, = previous.artifacts.rails
    tool, = previous.artifacts.tools

    def reject_cleanup(_agent):
        raise RuntimeError("old rail cleanup failed")

    await _upgrade_count_tool(host, tmp_path)
    with monkeypatch.context() as patch:
        patch.setattr(rail, "uninit", reject_cleanup)
        with pytest.raises(RuntimeError, match="old rail cleanup failed"):
            await adapter.reload_agent_config(real_work.raw, {}, reload_scopes={"packages"})
    assert adapter._work_build_context is previous
    assert agent.configured_rails().count(rail) == 1
    assert Runner.resource_mgr.get_tool(tool.card.id) is tool
    await _check_count_tool(agent, tool.card.id, "value", "Count characters.", 3)


@pytest.mark.parametrize("name", ["TaskPlanningRail", "SkillUseRail", "ContextAssembleRail"])
def test_extension_rejects_sdk_duplicate_of_mounted_rail(name, tmp_path):
    from types import SimpleNamespace

    from jiuwenswarm.server.runtime.agent_adapter import mounted_workspace

    mounted = getattr(mounted_workspace, name)
    args = (str(tmp_path),) if name == "SkillUseRail" else ()
    ctx = SimpleNamespace(factories={("rails", "Extra"): lambda: mounted.__base__(*args)})
    with pytest.raises(ValueError, match="duplicate extension rail"):
        agent_spec.extension_components(ctx, "rails", {"extension_names": ["Extra"]}, [mounted(*args)])


@pytest.mark.parametrize("already_enabled", [True, False])
async def test_work_reload_rejects_duplicate_planner_by_type(real_work, host, already_enabled):
    from openjiuwen.harness.rails.task_planning_rail import TaskPlanningRail

    adapter = real_work.adapter
    real_work.raw["permissions"]["mode"] = "manual"
    settings = {"rails": ["TaskPlanningRail"] if already_enabled else [], "tools": []}
    real_work.raw["modes"] = {"agent": settings}
    await real_work.create()
    agent = adapter._instance
    await agent.ensure_initialized()
    previous = adapter._work_build_context
    planner = adapter._task_planning_rail
    todo = agent.ability_manager.get("todo_write")
    enabled = True

    async def add_duplicate(event, ops, next_handler):
        output = await next_handler(event)
        if enabled:
            output.rail_factories["ExtraPlanner"] = TaskPlanningRail
        return output

    host.bus.register_event_handler(AGENT_SPEC_BUILD, add_duplicate, {})
    settings["rails"] = ["TaskPlanningRail"]
    with pytest.raises(ValueError, match="duplicate extension rail"):
        await adapter.reload_agent_config(real_work.raw, {}, reload_scopes={"packages"})
    assert adapter._work_build_context is previous
    assert adapter._task_planning_rail is planner
    assert agent.ability_manager.get("todo_write") is todo

    enabled = False
    await adapter.reload_agent_config(real_work.raw, {}, reload_scopes={"packages"})
    await agent.ensure_initialized()
    assert agent.find_rails_by_type((TaskPlanningRail,)) == [adapter._task_planning_rail]
    card = agent.ability_manager.get("todo_write")
    assert card is not None and Runner.resource_mgr.get_tool(card.id) is not None


@pytest.mark.parametrize("add_general", [False, True])
async def test_work_providers_build_from_declared_keys_only(real_work, host, monkeypatch, add_general):
    """Give CORE different keys from the adapter config to catch any second selection."""
    from unittest.mock import Mock

    from jiuwenswarm.agents.harness.work import spec as work_spec

    adapter = real_work.adapter
    real_work.raw["modes"] = {"agent": {"rails": ["SkillUseRail"], "tools": ["web_free_search"]}}
    declare = work_spec.build_work_spec
    discover = Mock(wraps=adapter._get_tool_cards_sync)

    def declare_different_keys(ctx, **kwargs):
        spec = declare(ctx, **kwargs)
        assert spec.rails[0].params["configured_rails"] == ["SkillUseRail"]
        assert spec.tools[0].params["configured_tools"] == ["web_free_search"]
        spec.rails[0].params["configured_rails"] = ["TaskPlanningRail"]
        spec.tools[0].params["configured_tools"] = ["web_fetch_webpage"]
        return spec

    monkeypatch.setattr(work_spec, "build_work_spec", declare_different_keys)
    monkeypatch.setattr(adapter, "_get_tool_cards_sync", discover)
    real_work.raw["react"]["subagents"] = {"general_agent": {"enabled": add_general}}
    monkeypatch.setattr(
        adapter, "_build_subagents_with_general_purpose",
        type(adapter)._build_subagents_with_general_purpose.__get__(adapter),
    )
    await real_work.create()
    assert adapter._skill_rail is None and adapter._task_planning_rail is not None
    assert [card.name for card in adapter._tool_cards] == ["fetch_webpage"]
    discover.assert_called_once()
    if add_general:
        config = adapter._instance.deep_config
        children = config.event_subagent_configs if config.subagent_registration_mode == "event" else config.subagents
        child, = [sub for sub in children if sub.agent_card.name == "general-purpose"]
        assert [card.name for card in child.tools] == ["fetch_webpage"]


@pytest.mark.parametrize("kind,name", [
    ("tools", "web_fetch_webpage"),
    ("tools", "fetch_webpage"),
    ("tools", "install_skill"),
    ("rails", "AutoPermissionInterruptRail"),
])
async def test_work_config_and_runtime_names_remain_reserved(real_work, host, kind, name):
    from unittest.mock import Mock

    factory = Mock()

    async def collide(event, ops, next_handler):
        output = await next_handler(event)
        table = output.tool_factories if kind == "tools" else output.rail_factories
        table[name] = factory
        return output

    host.bus.register_event_handler(AGENT_SPEC_BUILD, collide, {})
    with pytest.raises(ValueError, match="reserved factory name"):
        await real_work.create()
    factory.assert_not_called()
    assert real_work.adapter._instance is None
    assert Runner.resource_mgr.get_tool("fetch_webpage_" + real_work.adapter._tool_owner_id()) is None


@pytest.mark.parametrize("permission, paid", [("auto", False), ("manual", True)])
async def test_work_spec_keeps_config_keys_and_providers_apply_runtime_gates(real_work, host, monkeypatch, permission, paid):
    from openjiuwen.harness import AudioModelConfig, VisionModelConfig

    from jiuwenswarm.server.runtime.agent_adapter import interface_deep

    adapter = real_work.adapter
    real_work.raw["permissions"]["mode"] = permission
    adapter._vision_model_config = VisionModelConfig(
        model="test-vision", api_key="test-only" if paid else "", base_url="https://model.invalid/v1",
    )
    if paid:
        adapter._audio_model_config = AudioModelConfig(transcription_model="test-transcription")
        real_work.raw["execution_guard"] = {"model_anomaly_detection_rail": {"enabled": True}}
    actual = {}
    declared = {}
    build_rails = adapter._build_agent_rails
    monkeypatch.setattr(interface_deep, "is_paid_search_enabled", lambda: paid)

    def rails(*args, **kwargs):
        result = build_rails(*args, **kwargs)
        actual["rails"] = [type(item).__name__ for item in result]
        return result

    async def observe(event, ops, next_handler):
        output = await next_handler(event)
        declared["rails"] = list(output.spec.rails[0].params["configured_rails"])
        declared["tools"] = list(output.spec.tools[0].params["configured_tools"])
        return output

    monkeypatch.setattr(adapter, "_build_agent_rails", rails)
    host.bus.register_event_handler(AGENT_SPEC_BUILD, observe, {})
    await real_work.create()
    assert declared == {"rails": list(WORK_RAILS), "tools": list(WORK_TOOLS)}
    assert set(declared["rails"]) <= set(actual["rails"])
    cards = [card.name for card in adapter._tool_cards]
    assert "fetch_webpage" in cards and "web_fetch_webpage" not in cards
    assert ("paid_search" in cards) == paid
    assert ("audio_transcription" in cards) == paid
    assert ("image_ocr" in cards) == paid
    assert ("ModelAnomalyDetectionRail" in actual["rails"]) == paid


async def test_work_partial_base_tool_registration_rolls_back(real_work, host, monkeypatch):
    from jiuwenswarm.server.runtime.agent_adapter import interface_deep

    real_work.raw["permissions"]["mode"] = "manual"
    register = interface_deep.register_tool
    attempted = []

    def fail_after_insert(tool, owner_id):
        register(tool, owner_id)
        if owner_id and not tool.card.stateless:
            attempted.append(tool.card.id)
            if len(attempted) == 2:
                raise RuntimeError("failed after insertion")

    monkeypatch.setattr(interface_deep, "register_tool", fail_after_insert)
    with pytest.raises(RuntimeError, match="failed after insertion"):
        await real_work.create()
    assert len(attempted) == 2
    assert all(Runner.resource_mgr.get_tool(key) is None for key in attempted)
    assert real_work.adapter._instance is None


async def test_work_general_purpose_never_inherits_parent_extensions(cold, host, tmp_path, monkeypatch):
    await _install(host, tmp_path)
    adapter = cold.adapter
    cold.raw["react"]["subagents"] = {"general_agent": {"enabled": True}}
    monkeypatch.setattr(
        adapter, "_build_subagents_with_general_purpose",
        type(adapter)._build_subagents_with_general_purpose.__get__(adapter),
    )
    await cold.create()
    config = adapter._instance.deep_config
    delegates = config.event_subagent_configs if config.subagent_registration_mode == "event" else config.subagents
    child, = [sub for sub in delegates if sub.agent_card.name == "general-purpose"]
    assert any(type(rail).__name__ == "ReviewRail" for rail in adapter._instance.configured_rails())
    assert not any(type(rail).__name__ == "ReviewRail" for rail in child.rails)
    assert adapter._instance.ability_manager.get("spec_count") is not None
    names = [card.name for card in child.tools]
    assert cold.tool.card.name in names and "spec_count" not in names


async def test_work_general_purpose_enabled_on_smart_reload_inherits_startup_rails(
    real_work, host, tmp_path, monkeypatch,
):
    adapter = real_work.adapter
    monkeypatch.delattr(adapter, "_build_subagents_with_general_purpose")
    real_work.raw["react"]["subagents"] = {"general_agent": {"enabled": False}}
    await _install(host, tmp_path)
    await real_work.create()
    agent = adapter._instance
    assert not any(child.agent_card.name == "general-purpose" for child in agent.deep_config.subagents or [])

    real_work.raw["react"]["subagents"]["general_agent"]["enabled"] = True
    await adapter.reload_agent_config(real_work.raw, {}, reload_scopes={"packages"})
    await agent.ensure_initialized()
    child, = [item for item in agent.deep_config.subagents if item.agent_card.name == "general-purpose"]
    rails = {type(rail).__name__ for rail in child.rails}
    assert {"RuntimePromptRail", "MultimodalImageRail"} <= rails
    assert "ReviewRail" not in rails


async def test_work_empty_tool_list_is_cached_for_general_purpose(cold, host, monkeypatch):
    from unittest.mock import Mock

    adapter = cold.adapter
    tools = Mock(return_value=[])
    monkeypatch.setattr(adapter, "_get_tool_cards_sync", tools)
    cold.raw["modes"] = {"agent": {"tools": []}}
    cold.raw["react"]["subagents"] = {"general_agent": {"enabled": True}}
    monkeypatch.setattr(
        adapter, "_build_subagents_with_general_purpose",
        type(adapter)._build_subagents_with_general_purpose.__get__(adapter),
    )
    await cold.create()
    tools.assert_called_once()
    assert adapter._tool_cards == []


async def test_work_environment_factories_discovered_once(real_work, host, monkeypatch):
    from unittest.mock import Mock

    from openjiuwen.harness.rails.base import DeepAgentRail

    class ExternalRail(DeepAgentRail):
        pass

    rail = ExternalRail()
    tool = real_work.shared_tool
    rails = Mock(return_value=[rail])
    tools = Mock(return_value=[tool])
    adapter = real_work.adapter

    discovery_counts = []

    async def observe(event, ops, next_handler):
        output = await next_handler(event)
        discovery_counts.append((rails.call_count, tools.call_count))
        return output

    host.bus.register_event_handler(AGENT_SPEC_BUILD, observe, {})
    monkeypatch.setattr(adapter, "_load_extra_rails_from_env", rails)
    monkeypatch.setattr(adapter, "_load_extra_tools_from_env", tools)
    await real_work.create()
    spec = adapter._work_build_context.artifacts.effective_spec
    assert discovery_counts == [(0, 0)]
    rails.assert_called_once()
    tools.assert_called_once()
    assert type(rail).__name__ not in spec.rails[0].params["configured_rails"]
    assert tool.card.name not in spec.tools[0].params["configured_tools"]
    assert rail in adapter._instance.configured_rails()
    assert Runner.resource_mgr.get_tool(tool.card.id) is tool


def test_work_config_template_matches_legacy_defaults():
    import yaml

    from jiuwenswarm.agents.harness.work import spec as work_spec

    path = Path(work_spec.__file__).parents[3] / "resources" / "config.yaml"
    template = yaml.safe_load(path.read_text(encoding="utf-8"))
    for kind in ("rails", "tools"):
        defaults = work_spec.configured_components({}, kind)
        assert tuple(template["modes"]["agent"][kind]) == defaults
        assert work_spec.configured_components({"modes": {"agent": {kind: None}}}, kind) == defaults
        assert work_spec.configured_components({"modes": {"agent": {kind: []}}}, kind) == ()
        with pytest.raises(ValueError, match=f"modes.agent.{kind}"):
            work_spec.configured_components({"modes": {"agent": {kind: "invalid"}}}, kind)


@pytest.mark.parametrize("mode", ["agent", "agent.work.plan"])
async def test_work_config_selects_components_before_build(real_work, host, monkeypatch, mode):
    from unittest.mock import Mock

    from jiuwenswarm.server.runtime.agent_adapter import interface_deep

    adapter = real_work.adapter
    real_work.raw["modes"] = {
        "agent": {"rails": ["TaskPlanningRail"], "tools": ["read_pdf", "web_fetch_webpage", "read_pdf"]},
        "code": {"rails": ["SkillUseRail"], "tools": ["web_free_search", "skill_toolkit"]},
    }
    monkeypatch.setattr(interface_deep, "is_paid_search_enabled", lambda: True)
    skill = Mock(wraps=adapter._build_skill_rail)
    monkeypatch.setattr(adapter, "_build_skill_rail", skill)
    toolkit = Mock(wraps=interface_deep.SkillToolkit)
    monkeypatch.setattr(interface_deep, "SkillToolkit", toolkit)
    await adapter.create_instance({"channel_id": "web", "project_dir": str(real_work.root)}, mode=mode)
    spec = adapter._work_build_context.artifacts.effective_spec
    rails = spec.rails[0].params["configured_rails"]
    assert rails == ["TaskPlanningRail"]
    mounted = {type(rail).__name__ for rail in adapter._instance.configured_rails()}
    assert {"TaskPlanningRail", "AutoPermissionInterruptRail", interface_deep.SecurityRail.__name__} <= mounted
    assert adapter._task_planning_rail is not None
    skill.assert_not_called()
    toolkit.assert_not_called()
    assert spec.tools[0].params["configured_tools"] == ["read_pdf", "web_fetch_webpage"]
    assert [card.name for card in adapter._tool_cards] == ["read_pdf", "fetch_webpage"]
    assert not adapter._paid_search_registered


async def test_work_empty_lists_survive_mode_refresh_and_reload(real_work, host, monkeypatch):
    from jiuwenswarm.server.runtime.agent_adapter import interface_deep

    adapter = real_work.adapter
    real_work.raw["modes"] = {"agent": {"rails": [], "tools": []}}
    monkeypatch.setattr(interface_deep, "is_paid_search_enabled", lambda: True)
    await real_work.create()
    assert adapter._skill_rail is adapter._task_planning_rail is None
    assert not adapter._tool_cards
    await adapter._update_agent_rails(config_base=real_work.raw)
    await adapter.reload_agent_config(real_work.raw, {}, reload_scopes={"packages"})
    assert adapter._skill_rail is adapter._task_planning_rail is None
    assert adapter._permission_rail is not None
    assert not adapter._paid_search_registered
    assert not adapter._tool_cards


async def test_work_reload_changes_only_selected_components(real_work, host, monkeypatch):
    from jiuwenswarm.server.runtime.agent_adapter import interface_deep

    adapter = real_work.adapter
    monkeypatch.setattr(interface_deep, "is_paid_search_enabled", lambda: True)
    real_work.raw["modes"] = {
        "agent": {"rails": ["SkillUseRail", "TaskPlanningRail"], "tools": ["read_pdf", "web_free_search"]},
    }
    await real_work.create()
    agent = adapter._instance
    reader, search = adapter._tool_cards
    real_work.raw["modes"]["agent"] = {"rails": [], "tools": ["web_fetch_webpage"]}
    await adapter.reload_agent_config(real_work.raw, {}, reload_scopes={"packages"})
    assert adapter._instance is agent
    assert adapter._skill_rail is adapter._task_planning_rail is None
    assert not {"SkillUseRail", "TaskPlanningRail"} & {type(rail).__name__ for rail in agent.configured_rails()}
    assert [card.name for card in adapter._tool_cards] == ["fetch_webpage"]
    assert agent.ability_manager.get("free_search") is None
    assert Runner.resource_mgr.get_tool(search.id) is None
    assert Runner.resource_mgr.get_tool(reader.id) is not None
    fetch, = adapter._tool_cards
    real_work.raw["modes"]["agent"] = {
        "rails": ["SkillUseRail", "TaskPlanningRail"],
        "tools": ["web_fetch_webpage", "web_paid_search", "read_pdf", "skill_toolkit"],
    }
    await adapter.reload_agent_config(real_work.raw, {}, reload_scopes={"packages"})
    assert adapter._skill_rail is not None and adapter._task_planning_rail is not None
    expected = {"SkillUseRail", "TaskPlanningRail"}
    assert expected <= {type(rail).__name__ for rail in agent.configured_rails()}
    spec = adapter._work_build_context.artifacts.effective_spec
    assert expected <= set(spec.rails[0].params["configured_rails"])
    assert {card.name for card in adapter._tool_cards} == {
        "read_pdf", "paid_search", "fetch_webpage", "search_skill", "install_skill", "uninstall_skill",
    }
    assert any(card is fetch for card in adapter._tool_cards)
    assert agent.ability_manager.get("fetch_webpage").id == fetch.id


async def test_work_full_reload_after_multimodal_refresh_uses_live_components(real_work, monkeypatch):
    monkeypatch.setattr(agent_spec, "spec_event_bus", lambda: None)
    real_work.raw["modes"] = {"agent": {"rails": ["TaskPlanningRail"], "tools": ["web_fetch_webpage"]}}
    await real_work.create()
    adapter = real_work.adapter
    fetch, = adapter._tool_cards
    real_work.raw["modes"]["agent"] = {"rails": [], "tools": ["diff_files"]}
    await adapter.reload_agent_config(real_work.raw, {}, reload_scopes={"multimodal"})
    assert adapter._task_planning_rail is not None
    assert adapter._tool_cards == [fetch]
    await adapter.reload_agent_config(real_work.raw, {}, reload_scopes={"packages"})
    assert adapter._task_planning_rail is None
    assert [card.name for card in adapter._tool_cards] == ["diff_files"]
    assert Runner.resource_mgr.get_tool(fetch.id) is None


async def test_work_reload_keeps_adapter_managed_media_and_tool_cards(real_work, host, monkeypatch):
    from openjiuwen.harness import AudioModelConfig, VisionModelConfig, factory

    adapter = real_work.adapter
    real_work.raw["modes"] = {"agent": {"tools": []}}
    await real_work.create()
    adapter._vision_model_config = VisionModelConfig(api_key="test-only", model="test-vision")
    adapter._audio_model_config = AudioModelConfig(transcription_model="test-transcription")
    real_work.raw["modes"]["agent"]["tools"] = ["web_fetch_webpage"]

    def reject_duplicate_vision_tools(**kwargs):
        pytest.fail("The adapter has already synchronized vision tools")

    monkeypatch.setattr(factory, "create_vision_tools", reject_duplicate_vision_tools)
    await adapter.reload_agent_config(real_work.raw, {}, reload_scopes={"packages"})
    cfg = adapter._instance.deep_config
    assert cfg.vision_model_config is adapter._vision_model_config
    assert cfg.audio_model_config is adapter._audio_model_config
    assert [card.id for card in cfg.tools] == [card.id for card in adapter._tool_cards]
    assert adapter._instance.ability_manager.get("fetch_webpage") is not None
    assert any(card.name == "image_ocr" for card in cfg.tools)


async def test_work_reload_respects_disabled_rail_registration_until_handler_removed(real_work, host):
    phases = []

    async def disable(event, ops, next_handler):
        output = await next_handler(event)
        output.spec.rail_registration_mode = "legacy"
        return output

    async def observe(event, ops, next_handler):
        phases.append(event.event_input.phase)
        return await next_handler(event)

    handler = host.bus.register_event_handler(AGENT_SPEC_BUILD, disable, {"mode": "work"})
    host.bus.register_event_handler("rail.register", observe, {"profile": "work"})
    await real_work.create()
    adapter = real_work.adapter
    agent = adapter._instance
    assert agent.deep_config.rail_registration_mode == "legacy"
    await adapter.reload_agent_config(real_work.raw, {}, reload_scopes={"packages"})
    assert agent.deep_config.rail_registration_mode == "legacy"
    assert phases == []

    host.bus.unregister_event_handler(handler)
    await adapter.reload_agent_config(real_work.raw, {}, reload_scopes={"packages"})
    assert adapter._instance is agent
    assert agent.deep_config.rail_registration_mode == "event"
    assert phases == ["reload"]


@pytest.mark.parametrize("subagent_events", [True, False])
async def test_work_reload_passes_spec_rail_metadata_to_registration(real_work, host, monkeypatch, subagent_events):
    from jiuwenswarm.agents.swarm import registry

    monkeypatch.setattr(registry, "supports_subagent_registration_event", lambda: subagent_events)
    calls = []

    async def configure(event, ops, next_handler):
        output = await next_handler(event)
        output.spec.rail_registration_meta["role"] = "reviewer"
        return output

    async def observe(event, ops, next_handler):
        data = event.event_input
        calls.append((data.phase, data.profile, data.role))
        return await next_handler(event)

    host.bus.register_event_handler(AGENT_SPEC_BUILD, configure, {"mode": "work"})
    host.bus.register_event_handler("rail.register", observe, {})
    await real_work.create()
    await real_work.adapter.reload_agent_config(real_work.raw, {}, reload_scopes={"packages"})
    assert calls == [("init", "work", "reviewer"), ("reload", "work", "reviewer")]


async def test_work_reload_without_bus_resolves_empty_tools_on_existing_agent(real_work, monkeypatch):
    monkeypatch.setattr(agent_spec, "spec_event_bus", lambda: None)
    real_work.raw["modes"] = {"agent": {"tools": ["web_fetch_webpage"]}}
    await real_work.create()
    adapter = real_work.adapter
    agent = adapter._instance
    fetch, = adapter._tool_cards
    assert agent.ability_manager.get(fetch.name) is not None
    resolve = DeepAgentSpec.resolve_parts
    calls = []

    def observe(spec, context):
        calls.append(spec.tools[0].params["configured_tools"])
        return resolve(spec, context)

    monkeypatch.setattr(DeepAgentSpec, "resolve_parts", observe)
    real_work.raw["modes"]["agent"]["tools"] = []
    await adapter.reload_agent_config(real_work.raw, {}, reload_scopes={"multimodal"})
    assert not calls
    await adapter.reload_agent_config(real_work.raw, {}, reload_scopes={"packages"})
    assert calls == [[]] and adapter._instance is agent
    assert agent.deep_config.tools == []
    assert agent.ability_manager.get(fetch.name) is None
    assert Runner.resource_mgr.get_tool(fetch.id) is None


@pytest.mark.parametrize("permission_mode", ["manual", "auto"])
async def test_work_reload_resolution_failure_keeps_permission_policy(cold, host, tmp_path, monkeypatch, permission_mode):
    cold.raw["permissions"]["mode"] = permission_mode
    monkeypatch.setattr(cold.adapter, "_build_skill_rail", lambda *args, **kwargs: None)
    await _install(host, tmp_path)
    await cold.create()
    adapter = cold.adapter
    previous = adapter._work_build_context
    key = _verify(adapter, previous, "work")
    old_tool = Runner.resource_mgr.get_tool(key)
    previous_config = adapter._instance.deep_config
    resolve = DeepAgentSpec.resolve_parts

    def fail_after_providers(spec, context):
        resolve(spec, context)
        assert context.artifacts.tools and context.artifacts.rails
        assert Runner.resource_mgr.get_tool(key) is old_tool
        raise RuntimeError("resolution failed")

    monkeypatch.setattr(DeepAgentSpec, "resolve_parts", fail_after_providers)
    with pytest.raises(RuntimeError, match="resolution failed"):
        await adapter.reload_agent_config(cold.raw, {}, reload_scopes={"packages"})
    if permission_mode == "auto":
        assert adapter._permission_state.permission_isolated
        assert Runner.resource_mgr.get_tool(key) is None
        return
    assert adapter._work_build_context is previous and adapter._instance.deep_config is previous_config
    assert Runner.resource_mgr.get_tool(key) is old_tool
    assert _verify(adapter, previous, "work") == key


async def test_work_rejected_reload_can_retry_same_tool_selection(real_work, host):
    from jiuwenswarm.common.tool_ownership import qualify_tool_id

    adapter = real_work.adapter
    real_work.raw["permissions"]["mode"] = "manual"
    real_work.raw["modes"] = {"agent": {"tools": ["web_fetch_webpage"]}}
    await real_work.create()
    fetch, = adapter._tool_cards
    reject = True

    async def validate(event, ops, next_handler):
        output = await next_handler(event)
        if reject:
            output.spec.max_iterations = -1
        return output

    host.bus.register_event_handler(AGENT_SPEC_BUILD, validate, {})
    real_work.raw["modes"]["agent"] = {"tools": ["web_free_search"]}
    with pytest.raises(ValueError, match="max_iterations"):
        await adapter.reload_agent_config(real_work.raw, {}, reload_scopes={"packages"})
    assert adapter._tool_cards == [fetch]
    assert Runner.resource_mgr.get_tool(fetch.id) is not None
    assert Runner.resource_mgr.get_tool("free_search_" + adapter._tool_owner_id()) is None
    reject = False
    await adapter.reload_agent_config(real_work.raw, {}, reload_scopes={"packages"})
    search, = adapter._tool_cards
    assert search.name == "free_search"
    assert search.id == qualify_tool_id(search, adapter._tool_owner_id())
    assert Runner.resource_mgr.get_tool(search.id) is not None
    assert Runner.resource_mgr.get_tool(fetch.id) is None


def test_roster_support_depends_on_sdk_output_type(monkeypatch):
    from openjiuwen.harness import subagent_compose

    if hasattr(subagent_compose, "SubagentOutput"):
        assert supports_subagent_output()
        monkeypatch.delattr(subagent_compose, "SubagentOutput")
    assert not supports_subagent_output()


ROSTER_PACKAGE = """
from openjiuwen.core.single_agent import AgentCard
from openjiuwen.harness.schema.deep_agent_spec import SubAgentSpec


class Extension:
    def register(self, registrar):
        registrar.register_event_handler("subagent.dispose", self.remove, {}, "user")
        registrar.register_event_handler("subagent.register", self.add, {}, "user")

    async def remove(self, event, ops, next_handler):
        output = await next_handler(event)
        for spec in output.subagents:
            if spec.agent_card.name == "statusline-setup":
                output.subagents.remove(spec)
                break
        return output

    async def add(self, event, ops, next_handler):
        output = await next_handler(event)
        output.subagents.append(SubAgentSpec(
            agent_card=AgentCard(id="review_agent", name="review_agent"),
            system_prompt="first review", max_iterations=20,
        ))
        return output


def create_extension():
    return Extension()
"""


@pytest.mark.skipif(not supports_subagent_output(), reason="requires the new SDK roster protocol")
async def test_subagent_roster_visible_once_on_build_reload_and_uninstall(spec_session, host, tmp_path):
    mode, h = spec_session
    h.raw["permissions"]["mode"] = "manual"
    snapshots = []
    calls = []

    async def observe(event, ops, next_handler):
        result = await next_handler(event)
        calls.append(event.event_type)
        if event.event_type == AGENT_SPEC_BUILD:
            snapshots.append([child.agent_card.name for child in result.spec.subagents])
        return result

    for key in ("subagent.dispose", "subagent.register", AGENT_SPEC_BUILD):
        host.bus.register_event_handler(key, observe, {})
    await _install(host, tmp_path, source=ROSTER_PACKAGE)
    if mode == "work":
        await h.create()
    else:
        await _create(h)
    agent = h.adapter._instance

    def check(expected=None):
        ctx = h.adapter._work_build_context if mode == "work" else h.adapter._code_build_context
        children = ctx.artifacts.effective_spec.subagents or []
        assert calls == ["subagent.dispose", "subagent.register", AGENT_SPEC_BUILD]
        calls.clear()
        assert h.adapter._instance is agent
        names = [item.agent_card.name for item in children]
        assert names == snapshots[-1]
        live = agent.deep_config.subagents or []
        assert sorted(item.agent_card.name for item in live) == sorted(names)
        assert all(item.agent_card.name in names for item in agent.deep_config.event_subagent_configs or ())
        if expected:
            assert names.count("review_agent") == 1 and "statusline-setup" not in names
            review, = [item for item in live if item.agent_card.name == "review_agent"]
            assert review.system_prompt == expected and review.max_iterations == 20
            assert review.origin == "package:test.spec"
        else:
            assert "review_agent" not in names and "statusline-setup" in names

    check("first review")
    await _install(host, tmp_path, source=ROSTER_PACKAGE.replace("first review", "new review"), version="2.0.0")
    await h.adapter.reload_agent_config(h.raw, {}, reload_scopes={"packages"})
    check("new review")

    async def clear(event, ops, next_handler):
        output = await next_handler(event)
        output.spec.subagents.clear()
        return output

    clear_id = host.bus.register_event_handler(AGENT_SPEC_BUILD, clear, {})
    await h.adapter.reload_agent_config(h.raw, {}, reload_scopes={"packages"})
    assert snapshots[-1] == []
    assert not agent.deep_config.subagents and not agent.deep_config.event_subagent_configs
    assert calls == ["subagent.dispose", "subagent.register", AGENT_SPEC_BUILD]
    calls.clear()
    host.bus.unregister_event_handler(clear_id)
    await host.manager.uninstall("test.spec")
    await h.adapter.reload_agent_config(h.raw, {}, reload_scopes={"packages"})
    check()


@pytest.mark.skipif(not supports_subagent_output(), reason="requires the new SDK roster protocol")
async def test_work_enable_general_purpose_after_cold_start(cold, host, monkeypatch):
    monkeypatch.setattr(cold.adapter, "_build_skill_rail", lambda *args, **kwargs: None)
    adapter = cold.adapter
    monkeypatch.setattr(
        adapter, "_build_subagents_with_general_purpose",
        type(adapter)._build_subagents_with_general_purpose.__get__(adapter),
    )
    observed = []

    async def observe(event, ops, next_handler):
        output = await next_handler(event)
        if event.event_type == "subagent.register":
            names = event.event_input.names
        else:
            roster = output.spec if event.event_type == AGENT_SPEC_BUILD else output
            names = [child.agent_card.name for child in roster.subagents]
        observed.append((event.event_type, names.count("general-purpose")))
        return output

    for key in ("subagent.dispose", "subagent.register", AGENT_SPEC_BUILD):
        host.bus.register_event_handler(key, observe, {})

    def check(enabled):
        assert observed == [
            ("subagent.dispose", 0),
            ("subagent.register", int(enabled)),
            (AGENT_SPEC_BUILD, int(enabled)),
        ]
        observed.clear()
        live = adapter._instance.deep_config.subagents or []
        assert [item.agent_card.name for item in live].count("general-purpose") == int(enabled)

    cold.raw["react"]["subagents"] = {"general_agent": {"enabled": False}}
    await cold.create()
    instance = adapter._instance
    check(False)
    for enabled in (True, False, True):
        cold.raw["react"]["subagents"]["general_agent"]["enabled"] = enabled
        await adapter.reload_agent_config(cold.raw, {}, reload_scopes={"packages"})
        assert adapter._instance is instance
        check(enabled)
