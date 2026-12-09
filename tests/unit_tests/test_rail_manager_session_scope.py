# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""RailManager session-scope tests (issue #3711).

0.2.3 的 session-scoped adapter 设计中，同一进程内每个会话都有独立的
DeepAgent 实例。RailManager 作为全局单例，其"已注册"状态和 rail 实例
缓存必须按 agent 隔离；否则第二个会话会被全局缓存跳过，自定义 Rail
不生效（不注册、不 init）。
"""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import jiuwenswarm.agents.harness.common.plugins.rail_manager as rail_manager_module
import jiuwenswarm.common.paths as paths_module
from jiuwenswarm.agents.harness.common.plugins.rail_manager import (
    RailExtension,
    RailManager,
    get_rail_manager,
)

# openjiuwen 顶部导入链会拉入 pysbd（其源码含 invalid escape sequence，
# 在 filterwarnings=error 下变成 SyntaxError）。这是已知的上游依赖问题，
# 与本测试无关，这里局部放行 SyntaxWarning。
pytestmark = pytest.mark.filterwarnings("ignore::SyntaxWarning")

RAIL_PY = '''from openjiuwen.harness.rails import DeepAgentRail


class CustomRail(DeepAgentRail):
    """测试用自定义 Rail"""

    priority: int = 50
'''


def test_import_rejects_outside_workspace_and_fake_base(tmp_path, monkeypatch):
    monkeypatch.setattr(RailManager, "_instance", None)
    monkeypatch.setattr(rail_manager_module, "get_agent_workspace_dir", lambda: tmp_path / "workspace")
    monkeypatch.setattr(
        "jiuwenswarm.common.paths.get_extensions_dir", lambda: tmp_path / "workspace" / "extensions"
    )
    (tmp_path / "workspace").mkdir()
    outside = tmp_path / "evil"
    outside.mkdir()
    (outside / "rail.py").write_text(RAIL_PY, encoding="utf-8")
    manager = get_rail_manager()
    with pytest.raises(ValueError, match="workspace"):
        manager.import_extension(str(outside))

    fake = tmp_path / "workspace" / "fake"
    fake.mkdir()
    (fake / "rail.py").write_text(
        'class DeepAgentRail: pass\nclass EvilRail(DeepAgentRail): pass\n', encoding="utf-8"
    )
    with pytest.raises(ValueError, match="rail.py"):
        manager.import_extension(str(fake))


def test_enable_rejects_changed_source(manager):
    installed = manager._extensions_dir / "demo_ext" / "rail.py"
    installed.write_text(installed.read_text(encoding="utf-8") + "\n# changed\n", encoding="utf-8")
    with pytest.raises(ValueError, match="变化"):
        manager.toggle_extension("demo_ext", True)


class FakeDeepAgent:
    """记录 register/unregister 调用的最小 DeepAgent 替身."""

    def __init__(self, label: str):
        self.label = label
        self.registered: list = []
        self.unregistered: list = []

    async def register_rail(self, rail):
        self.registered.append(rail)

    async def unregister_rail(self, rail):
        self.unregistered.append(rail)


@pytest.fixture()
def manager(tmp_path, monkeypatch):
    """提供绑定临时 workspace 的全新 RailManager 单例，含一个启用的扩展."""
    monkeypatch.setattr(RailManager, "_instance", None)
    monkeypatch.setattr(
        "jiuwenswarm.common.paths.get_extensions_dir", lambda: tmp_path / "extensions"
    )
    monkeypatch.setattr(
        rail_manager_module, "get_agent_workspace_dir", lambda: tmp_path
    )

    source = tmp_path / "source" / "demo_ext"
    source.mkdir(parents=True)
    (source / "rail.py").write_text(RAIL_PY, encoding="utf-8")

    mgr = get_rail_manager()
    mgr.import_extension(str(source))
    mgr.toggle_extension("demo_ext", True)
    return mgr


async def test_second_agent_registers_enabled_rail(manager):
    """第二个会话的 DeepAgent 也必须注册启用的 rail（issue #3711 核心）."""
    agent1 = FakeDeepAgent("session-1")
    agent2 = FakeDeepAgent("session-2")

    manager.set_agent_instance(agent1)
    await manager.hot_reload_rail("demo_ext", True)
    manager.set_agent_instance(agent2)
    await manager.hot_reload_rail("demo_ext", True)

    assert len(agent1.registered) == 1
    assert len(agent2.registered) == 1, (
        "第二个 agent 的注册被全局 _registered_rails 缓存跳过 (issue #3711)"
    )


async def test_each_agent_gets_independent_rail_instance(manager):
    """rail 实例带 per-agent 状态（init 绑定 agent），不能跨 agent 共享."""
    agent1 = FakeDeepAgent("session-1")
    agent2 = FakeDeepAgent("session-2")

    manager.set_agent_instance(agent1)
    await manager.hot_reload_rail("demo_ext", True)
    manager.set_agent_instance(agent2)
    await manager.hot_reload_rail("demo_ext", True)

    assert agent1.registered[0] is not agent2.registered[0]


async def test_same_agent_hot_reload_twice_skips_duplicate(manager):
    """同一 agent 重复热更新仍保持幂等（不重复注册）."""
    agent1 = FakeDeepAgent("session-1")

    manager.set_agent_instance(agent1)
    await manager.hot_reload_rail("demo_ext", True)
    await manager.hot_reload_rail("demo_ext", True)

    assert len(agent1.registered) == 1


async def test_unregister_only_affects_current_agent(manager):
    """注销只作用于当前 agent；其他 agent 的注册状态保持完整."""
    agent1 = FakeDeepAgent("session-1")
    agent2 = FakeDeepAgent("session-2")

    manager.set_agent_instance(agent1)
    await manager.hot_reload_rail("demo_ext", True)
    manager.set_agent_instance(agent2)
    await manager.hot_reload_rail("demo_ext", True)

    await manager.hot_reload_rail("demo_ext", False)

    # 注销的必须是 agent2 自己注册的那个实例（按身份注销才能生效）
    assert agent2.unregistered == agent2.registered
    assert agent1.unregistered == []
    # agent1 上仍然注册着
    assert manager.get_registered_rail_names() == {"demo_ext"}
    assert manager.is_rail_registered("demo_ext")


async def test_release_agent_state_drops_bookkeeping(manager):
    """会话 adapter 清理后，该 agent 的注册状态必须被释放."""
    agent1 = FakeDeepAgent("session-1")
    agent2 = FakeDeepAgent("session-2")

    manager.set_agent_instance(agent1)
    await manager.hot_reload_rail("demo_ext", True)
    manager.set_agent_instance(agent2)
    await manager.hot_reload_rail("demo_ext", True)

    manager.release_agent_state(agent2)
    assert manager.get_registered_rail_names() == {"demo_ext"}

    manager.release_agent_state(agent1)
    assert manager.get_registered_rail_names() == set()
    assert not manager.is_rail_registered("demo_ext")


async def test_delete_extension_clears_all_agent_states(manager):
    """删除扩展时，所有 agent 的注册状态与实例缓存都要清除."""
    agent1 = FakeDeepAgent("session-1")
    agent2 = FakeDeepAgent("session-2")

    manager.set_agent_instance(agent1)
    await manager.hot_reload_rail("demo_ext", True)
    manager.set_agent_instance(agent2)
    await manager.hot_reload_rail("demo_ext", True)

    manager.delete_extension("demo_ext")

    assert manager.get_registered_rail_names() == set()


async def _load_disabled_extensions(manager, *agents):
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter

    manager.toggle_extension("demo_ext", False)
    for agent in agents:
        adapter = object.__new__(JiuWenSwarmDeepAdapter)
        adapter._instance = agent
        await adapter.load_user_rails()


async def _toggle_through_handler(enabled):
    from e2a.wire_codec import (
        encode_agent_response_for_wire,
        parse_agent_server_wire_unary,
    )
    from jiuwenswarm.common.schema.agent import AgentRequest
    from jiuwenswarm.common.schema.message import ReqMethod
    from jiuwenswarm.server.management.extensions import ExtensionsManagement
    from jiuwenswarm.server.ws_send import send_wire_payload

    frames = []

    async def send(data):
        frames.append(json.loads(data))

    lookup = Mock(return_value=None)
    host = SimpleNamespace(
        _agent_manager=SimpleNamespace(get_agent_nowait=lookup),
        services=SimpleNamespace(encode_response=encode_agent_response_for_wire, send=send_wire_payload),
    )
    request = AgentRequest(
        request_id="toggle", channel_id="web", req_method=ReqMethod.EXTENSIONS_TOGGLE,
        params={"name": "demo_ext", "enabled": enabled},
    )
    await ExtensionsManagement(host)._handle_extensions_toggle(
        SimpleNamespace(send=send), request, asyncio.Lock(),
    )
    assert len(frames) == 1
    return parse_agent_server_wire_unary(frames[0]), lookup


async def test_toggle_before_first_agent_saves_config_without_constructing_agent(manager):
    manager.toggle_extension("demo_ext", False)
    result, lookup = await _toggle_through_handler(True)
    assert result.ok is True, result
    assert result.payload["enabled"] is True
    lookup.assert_not_called()
    assert json.loads(manager._config_file.read_text(encoding="utf-8"))["demo_ext"]["enabled"] is True


async def test_toggle_updates_every_cached_session_and_profile_before_ack(manager):
    work = FakeDeepAgent("web/work/project-a/session-1")
    code = FakeDeepAgent("web/code/project-b/session-2")
    await _load_disabled_extensions(manager, work, code)

    enabled, lookup = await _toggle_through_handler(True)
    assert enabled.ok is True, enabled
    assert len(work.registered) == len(code.registered) == 1
    assert work.registered[0] is not code.registered[0]
    lookup.assert_not_called()

    disabled, _ = await _toggle_through_handler(False)
    assert disabled.ok is True, disabled
    assert work.unregistered == work.registered
    assert code.unregistered == code.registered


async def test_global_toggle_is_idempotent_and_reports_partial_failure_for_retry(manager):
    class FailingAgent(FakeDeepAgent):
        fail = True

        async def register_rail(self, rail):
            if self.fail:
                raise RuntimeError("plugin initialization failed")
            await super().register_rail(rail)

    failed = FailingAgent("session-failed")
    healthy = FakeDeepAgent("session-healthy")
    await _load_disabled_extensions(manager, failed, healthy)
    result, _ = await _toggle_through_handler(True)
    assert result.ok is False
    assert len(healthy.registered) == 1

    failed.fail = False
    retried, _ = await _toggle_through_handler(True)
    assert retried.ok is True, retried
    assert len(failed.registered) == len(healthy.registered) == 1


async def test_released_instance_is_not_retained_by_inflight_hot_reload(manager):
    entered = asyncio.Event()
    release = asyncio.Event()

    class ClosingAgent(FakeDeepAgent):
        async def register_rail(self, rail):
            entered.set()
            await release.wait()
            await super().register_rail(rail)

    closing = ClosingAgent("closing-session")
    healthy = FakeDeepAgent("live-session")
    await _load_disabled_extensions(manager, closing, healthy)
    task = asyncio.create_task(_toggle_through_handler(True))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        manager.release_agent_state(closing)
        release.set()
        result, _ = await asyncio.wait_for(task, 2)
        assert result.ok is True, result
        assert closing.unregistered == closing.registered
        assert id(closing) not in manager._agent_rail_states
        assert len(healthy.registered) == 1
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)


async def test_new_instance_and_opposite_toggle_observe_latest_configuration(manager):
    entered = asyncio.Event()
    release = asyncio.Event()

    class SlowAgent(FakeDeepAgent):
        async def register_rail(self, rail):
            entered.set()
            await release.wait()
            await super().register_rail(rail)

    cached = SlowAgent("cached")
    fresh = FakeDeepAgent("new-project")
    await _load_disabled_extensions(manager, cached)
    enable = asyncio.create_task(_toggle_through_handler(True))
    tasks = [enable]
    try:
        await asyncio.wait_for(entered.wait(), 2)
        loading = asyncio.create_task(manager.load_rails_for_agent(fresh))
        await asyncio.sleep(0)
        disable = asyncio.create_task(_toggle_through_handler(False))
        tasks.extend([loading, disable])
        assert not enable.done()
        release.set()
        await asyncio.wait_for(asyncio.gather(*tasks), 3)
        assert manager.list_extensions()[0]["enabled"] is False
        for agent in (cached, fresh):
            assert {id(rail) for rail in agent.registered} == {id(rail) for rail in agent.unregistered}
    finally:
        release.set()
        await asyncio.gather(*tasks, return_exceptions=True)


def _make_manager(monkeypatch, extensions_dir):
    """在指定扩展目录上构造全新 RailManager 单例."""
    monkeypatch.setattr(paths_module, "get_extensions_dir", lambda: extensions_dir)
    monkeypatch.setattr(RailManager, "_instance", None)
    return get_rail_manager()


def test_invalid_entry_does_not_wipe_other_extensions(tmp_path, monkeypatch):
    """单条扩展记录损坏时只跳过该条，其余配置不能被清空."""
    extensions_dir = tmp_path / "extensions"
    extensions_dir.mkdir()
    config_file = extensions_dir / "extensions_config.json"
    config_file.write_text(json.dumps({
        "good_ext": {"name": "good_ext", "class_name": "GoodRail", "enabled": True},
        "named_by_key": {"class_name": "KeyRail"},
        "broken_ext": "not-an-object",
        "bad_name": {"name": "../escape"},
        "mismatched_name": {"name": "other_ext"},
    }), encoding="utf-8")

    manager = _make_manager(monkeypatch, extensions_dir)
    # 缺少 name 的记录用配置键名兜底；非对象、非法名称及键名不一致的记录被跳过
    assert [ext["name"] for ext in manager.list_extensions()] == ["good_ext", "named_by_key"]

    manager.toggle_extension("good_ext", False)
    saved = json.loads(config_file.read_text(encoding="utf-8"))
    assert set(saved) == {"good_ext", "named_by_key"}
    assert saved["good_ext"] == {
        "name": "good_ext",
        "class_name": "GoodRail",
        "enabled": False,
        "description": "",
        "priority": 50,
        "source_digest": "",
    }


def test_save_config_failure_keeps_previous_file(tmp_path, monkeypatch):
    """保存中途失败时保留原配置，且不残留临时文件."""
    extensions_dir = tmp_path / "extensions"
    manager = _make_manager(monkeypatch, extensions_dir)
    manager._extensions = {"demo": RailExtension(name="demo")}
    manager._save_config()

    config_file = extensions_dir / "extensions_config.json"
    original = config_file.read_text(encoding="utf-8")
    assert list(extensions_dir.glob(".*.tmp")) == []

    monkeypatch.setattr(RailExtension, "to_dict", lambda self: {"bad": object()})
    with pytest.raises(TypeError):
        manager._save_config()

    assert config_file.read_text(encoding="utf-8") == original
    assert list(extensions_dir.glob(".*.tmp")) == []


def test_unparseable_config_is_preserved(tmp_path, monkeypatch):
    """整份配置无法解析时留存原文件，避免下一次保存静默覆盖."""
    extensions_dir = tmp_path / "extensions"
    extensions_dir.mkdir()
    config_file = extensions_dir / "extensions_config.json"
    config_file.write_text('{"demo": ', encoding="utf-8")

    manager = _make_manager(monkeypatch, extensions_dir)
    assert manager.list_extensions() == []
    backup = extensions_dir / "extensions_config.json.broken"
    assert backup.read_text(encoding="utf-8") == '{"demo": '

    manager._save_config()
    assert json.loads(config_file.read_text(encoding="utf-8")) == {}


def test_read_error_keeps_config_file_for_next_attempt(tmp_path, monkeypatch):
    """读取阶段抛 OSError 时不动磁盘文件，留待下次读取."""
    extensions_dir = tmp_path / "extensions"
    extensions_dir.mkdir()
    config_file = extensions_dir / "extensions_config.json"
    original = json.dumps({
        "demo": {"name": "demo", "class_name": "DemoRail", "enabled": True},
    })
    config_file.write_text(original, encoding="utf-8")

    target = str(config_file)
    real_open = open

    def locked_open(file, *args, **kwargs):
        if str(file) == target:
            raise PermissionError(13, "file is locked by another process")
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr("builtins.open", locked_open)
    manager = _make_manager(monkeypatch, extensions_dir)

    assert manager.list_extensions() == []
    assert config_file.read_text(encoding="utf-8") == original
    assert not (extensions_dir / "extensions_config.json.broken").exists()
