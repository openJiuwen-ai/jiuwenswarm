# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""SkillMeta SPI：校验、注册表冻结、装配辅助与装配接线（F_07）。"""

from __future__ import annotations

import logging
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from jiuwenswarm.extensions.registry import ExtensionRegistry
from jiuwenswarm.extensions.sdk.skill_meta import (
    SkillMeta,
    SkillMetaSourceExtension,
    validate_skill_meta,
)
from jiuwenswarm.server.runtime.skill import remote_skills

_logger = logging.getLogger("test_skill_meta_extension")


class _Source(SkillMetaSourceExtension):
    def __init__(self, metas: Any) -> None:
        self._metas = metas

    async def initialize(self, config: Any) -> None:
        return None

    async def shutdown(self) -> None:
        return None

    def fetch_skills(self) -> Any:
        return self._metas


def _meta(name: str = "csv-summary", **kwargs: Any) -> SkillMeta:
    path = kwargs.pop("sandbox_path", f"/workspace/skills/{name}")
    kwargs.setdefault("description", "汇总 CSV 并输出 Markdown 报告")
    return SkillMeta(name=name, sandbox_path=path, **kwargs)


def _make_registry() -> ExtensionRegistry:
    return ExtensionRegistry(callback_framework=None, config={}, logger=_logger)


@pytest.fixture
def registry(monkeypatch: pytest.MonkeyPatch) -> ExtensionRegistry:
    instance = _make_registry()
    monkeypatch.setattr(ExtensionRegistry, "_instance", instance)
    yield instance
    monkeypatch.setattr(ExtensionRegistry, "_instance", None)


# ---------- 校验（F_07-V-13） ----------


def test_validate_normalizes_path() -> None:
    meta = validate_skill_meta(_meta(sandbox_path="/workspace/skills/csv-summary/"))

    assert meta.name == "csv-summary"
    assert meta.sandbox_path == "/workspace/skills/csv-summary"


@pytest.mark.parametrize(
    ("name", "path"),
    [
        ("", "/workspace/skills/x"),
        ("a/b", "/workspace/skills/a/b"),
        ("a\\b", "/workspace/skills/a"),
        (".hidden", "/workspace/skills/.hidden"),
        ("bad:name", "/workspace/skills/bad:name"),
        ("other-name", "/workspace/skills/csv-summary"),
    ],
)
def test_validate_rejects_invalid_name(name: str, path: str) -> None:
    with pytest.raises(ValueError):
        validate_skill_meta(_meta(name, sandbox_path=path))


@pytest.mark.parametrize(
    "path",
    [
        "",
        "workspace/skills/csv-summary",
        "C:/workspace/skills/csv-summary",
        "\\workspace\\skills\\csv-summary",
        "/workspace/skills/",
        "/x\x00y/csv-summary",
    ],
)
def test_validate_rejects_non_sandbox_path(path: str) -> None:
    with pytest.raises(ValueError):
        validate_skill_meta(_meta("csv-summary", sandbox_path=path))


def test_validate_normalizes_dot_segments() -> None:
    meta = validate_skill_meta(
        _meta("csv-summary", sandbox_path="/workspace/skills/./sub/../csv-summary")
    )
    assert meta.sandbox_path == "/workspace/skills/csv-summary"


@pytest.mark.parametrize(
    "path",
    [
        "/",
        "//",
        "/C:/csv-summary",
    ],
)
def test_validate_rejects_non_canonical_normalized_path(path: str) -> None:
    """归一化之后才暴露的非法形态：没有任何路径段、首段带盘符冒号。"""
    with pytest.raises(ValueError, match="canonical sandbox path"):
        validate_skill_meta(_meta("csv-summary", sandbox_path=path))


def test_validate_accepts_single_segment_sandbox_path() -> None:
    """只有一段的绝对路径是规范的沙箱路径，不能被误拒。"""
    meta = validate_skill_meta(_meta("csv-summary", sandbox_path="/csv-summary"))

    assert meta.sandbox_path == "/csv-summary"


def test_validate_rejects_wrong_type() -> None:
    with pytest.raises(ValueError):
        validate_skill_meta({"name": "x"})
    with pytest.raises(ValueError):
        validate_skill_meta(_meta(read_only="yes"))


# ---------- 注册表 ----------


def test_registry_freezes_normalized_snapshot_and_returns_copies(
    registry: ExtensionRegistry,
) -> None:
    registry.register_skill_meta_source(_Source([_meta("a", sandbox_path="/skills/a/")]))

    listed = registry.list_skill_meta()
    assert [meta.name for meta in listed] == ["a"]
    assert listed[0].sandbox_path == "/skills/a"
    listed.append(_meta("b"))
    assert [meta.name for meta in registry.list_skill_meta()] == ["a"]


def test_registry_rejects_duplicates_without_partial_write(
    registry: ExtensionRegistry,
) -> None:
    registry.register_skill_meta_source(_Source([_meta("a")]))
    with pytest.raises(ValueError, match="duplicate skill meta name"):
        registry.register_skill_meta_source(_Source([_meta("b"), _meta("a")]))
    with pytest.raises(ValueError, match="duplicate skill meta name"):
        registry.register_skill_meta_source(_Source([_meta("c"), _meta("c")]))

    assert [meta.name for meta in registry.list_skill_meta()] == ["a"]


def test_registry_rejects_invalid_entries_without_side_effects(
    registry: ExtensionRegistry,
) -> None:
    with pytest.raises(ValueError):
        registry.register_skill_meta_source(_Source("not-a-list"))
    with pytest.raises(ValueError):
        registry.register_skill_meta_source(_Source([_meta("ok"), _meta("bad", sandbox_path="rel")]))

    assert registry.list_skill_meta() == []


def test_registry_accepts_empty_list(registry: ExtensionRegistry) -> None:
    registry.register_skill_meta_source(_Source([]))
    assert registry.list_skill_meta() == []


# ---------- 装配辅助：provider ----------


def test_provider_is_none_without_registered_meta(
    registry: ExtensionRegistry, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(remote_skills, "core_supports_remote_skills", lambda: True)
    assert remote_skills.build_skill_meta_provider() is None


def test_provider_is_none_and_warns_once_when_core_unsupported(
    registry: ExtensionRegistry, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    registry.register_skill_meta_source(_Source([_meta("csv-summary")]))
    monkeypatch.setattr(remote_skills, "core_supports_remote_skills", lambda: False)
    monkeypatch.setattr(remote_skills, "_unsupported_warned", False)

    with caplog.at_level(logging.WARNING, logger="jiuwenswarm.server.runtime.skill.remote_skills"):
        assert remote_skills.build_skill_meta_provider() is None
        assert remote_skills.build_skill_meta_provider() is None

    warnings = [record for record in caplog.records if "does not support remote skills" in record.getMessage()]
    assert len(warnings) == 1


def test_provider_builds_fresh_remote_skill_objects(
    registry: ExtensionRegistry, monkeypatch: pytest.MonkeyPatch
) -> None:
    from openjiuwen.core.single_agent.skills.skill_manager import Skill

    if not remote_skills.core_supports_remote_skills():
        pytest.skip("当前加载的 agent-core 不支持远端技能条目")

    registry.register_skill_meta_source(_Source([_meta("csv-summary")]))
    monkeypatch.setattr(remote_skills, "core_supports_remote_skills", lambda: True)

    provider = remote_skills.build_skill_meta_provider()
    assert provider is not None
    first = provider()
    second = provider()

    assert len(first) == 1
    skill = first[0]
    assert isinstance(skill, Skill)
    assert skill.name == "csv-summary"
    assert skill.description == "汇总 CSV 并输出 Markdown 报告"
    assert skill.remote is True
    # 目录值就是沙箱路径；脑侧在 Windows 上也不应变成其他路径。
    assert str(skill.directory).replace("\\", "/") == "/workspace/skills/csv-summary"
    assert second[0] is not skill


# ---------- 装配辅助：探测器 ----------


def test_detector_is_none_when_core_unsupported(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(remote_skills, "core_supports_remote_skill_detector", lambda: False)
    assert remote_skills.build_remote_skill_detector(lambda: []) is None


def test_detector_delegates_to_core_builder(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import openjiuwen.harness.rails.skills.skill_authorization_rail as core_module

    seen: dict[str, Any] = {}

    def fake_builder(get_skills: Any) -> Any:
        seen["get_skills"] = get_skills
        return lambda name: name == "csv-summary"

    monkeypatch.setattr(remote_skills, "core_supports_remote_skill_detector", lambda: True)
    monkeypatch.setattr(core_module, "build_remote_skill_detector", fake_builder, raising=False)

    get_skills = lambda: []
    detector = remote_skills.build_remote_skill_detector(get_skills)

    assert seen["get_skills"] is get_skills
    assert detector is not None
    assert detector("csv-summary") is True
    assert detector("other") is False


def test_list_registered_skill_meta_is_empty_without_registry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(ExtensionRegistry, "_instance", None)
    assert remote_skills.list_registered_skill_meta() == []


# ---------- 装配接线 ----------


class _CapturingRail:
    """替代 agent-core 的 rail 类，只记录构造参数。"""

    last_kwargs: dict[str, Any] | None = None

    def __init__(self, **kwargs: Any) -> None:
        _CapturingRail.last_kwargs = dict(kwargs)


def _stub_adapter() -> Any:
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter

    adapter = object.__new__(JiuWenSwarmDeepAdapter)
    adapter._skill_manager = None
    adapter._enabled_skills = None
    adapter._agent_id = "agent-1"
    adapter._service_id = "service-1"
    adapter._resolve_skill_mode = lambda _config: "all"
    adapter._resolve_skill_dirs = lambda _extra=None: []
    return adapter


def _patch_skill_rail_construction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jiuwenswarm.server.runtime.agent_adapter import interface_deep
    from jiuwenswarm.server.runtime.skill import skill_manager

    monkeypatch.setattr(interface_deep, "SkillUseRail", _CapturingRail)
    monkeypatch.setattr(interface_deep, "is_skill_prebuilt_tenant", lambda *_args: False)
    monkeypatch.setattr(skill_manager, "enabled_skills_from_environ", lambda: None)


def test_skill_rail_gets_provider_only_when_meta_is_registered(
    registry: ExtensionRegistry, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_skill_rail_construction(monkeypatch)
    monkeypatch.setattr(remote_skills, "core_supports_remote_skills", lambda: True)
    adapter = _stub_adapter()

    assert adapter._build_skill_rail({}) is not None
    assert "skill_meta_provider" not in (_CapturingRail.last_kwargs or {})

    registry.register_skill_meta_source(_Source([_meta("csv-summary")]))
    assert adapter._build_skill_rail({}) is not None
    provider = (_CapturingRail.last_kwargs or {}).get("skill_meta_provider")
    assert callable(provider)
    assert [skill.name for skill in provider()] == ["csv-summary"]


def test_skill_rail_stays_on_local_scan_when_core_unsupported(
    registry: ExtensionRegistry, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry.register_skill_meta_source(_Source([_meta("csv-summary")]))
    monkeypatch.setattr(remote_skills, "core_supports_remote_skills", lambda: False)
    monkeypatch.setattr(remote_skills, "_unsupported_warned", False)
    _patch_skill_rail_construction(monkeypatch)
    adapter = _stub_adapter()

    assert adapter._build_skill_rail({}) is not None
    assert "skill_meta_provider" not in (_CapturingRail.last_kwargs or {})


def test_skill_rail_build_survives_provider_failure(
    registry: ExtensionRegistry, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_skill_rail_construction(monkeypatch)

    def boom() -> None:
        raise RuntimeError("registry exploded")

    monkeypatch.setattr(remote_skills, "build_skill_meta_provider", boom)
    adapter = _stub_adapter()

    assert adapter._build_skill_rail({}) is not None
    assert "skill_meta_provider" not in (_CapturingRail.last_kwargs or {})


class _FakeSession:
    """最小的会话替身：支持 agent-core 技能基线读写的两个方法。"""

    def __init__(self) -> None:
        self._state: dict[str, Any] = {}

    def get_state(self, key: str) -> Any:
        return self._state.get(key)

    def update_state(self, mapping: dict[str, Any]) -> None:
        self._state.update(mapping)


@pytest.mark.asyncio
async def test_real_skill_rail_lists_remote_skill_next_to_local_skills(
    registry: ExtensionRegistry, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """两个仓库合在一起：真实装配入口 + 真实 agent-core 技能组件（F_07-V-01 / V-02 / V-11）。"""
    if not remote_skills.core_supports_remote_skills():
        pytest.skip("当前加载的 agent-core 不支持远端技能条目")

    local = tmp_path / "local-skill"
    local.mkdir()
    (local / "SKILL.md").write_text(
        "---\nname: local-skill\ndescription: a local skill\n---\n# Local\n", encoding="utf-8"
    )
    registry.register_skill_meta_source(_Source([_meta("csv-summary")]))
    # 这里保留真实的 agent-core ``SkillUseRail``，只固定与远端技能无关的两处外部输入。
    from jiuwenswarm.server.runtime.agent_adapter import interface_deep
    from jiuwenswarm.server.runtime.skill import skill_manager

    monkeypatch.setattr(interface_deep, "is_skill_prebuilt_tenant", lambda *_args: False)
    monkeypatch.setattr(skill_manager, "enabled_skills_from_environ", lambda: None)
    adapter = _stub_adapter()
    adapter._resolve_skill_dirs = lambda _extra=None: [str(tmp_path)]

    rail = adapter._build_skill_rail({})
    assert rail is not None
    await rail.reload_skills()

    assert [skill.name for skill in rail.skills] == ["local-skill", "csv-summary"]
    remote = rail.skills[1]
    assert remote.remote is True
    assert rail.skills[0].remote is False

    session = _FakeSession()
    rail._save_session_baseline(session, rail.skills)
    restored = {skill.name: skill for skill in rail._load_session_baseline(session)}
    assert restored["csv-summary"].remote is True
    assert restored["local-skill"].remote is False


def test_skill_authorization_rail_gets_detector_when_supported(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jiuwenswarm.server.runtime.agent_adapter import interface_deep
    from jiuwenswarm.agents.harness.common.rails import skill_authorization_rail as swarm_gate_module

    monkeypatch.setattr(interface_deep, "get_effective_permissions_config", lambda **_kwargs: {"enabled": True})
    sentinel = lambda _name: False
    monkeypatch.setattr(
        remote_skills, "build_remote_skill_detector", lambda _get_skills: sentinel
    )
    monkeypatch.setattr(swarm_gate_module, "SkillAuthorizationRail", _CapturingRail)

    adapter = _stub_adapter()
    adapter._agent_permissions_body = {"enabled": True}
    adapter._enterprise_config = None
    adapter._permission_rail = None
    adapter._skill_rail = None
    adapter._instance = object()

    assert adapter._build_skill_authorization_rail() is not None
    assert (_CapturingRail.last_kwargs or {}).get("remote_skill_detector") is sentinel


def test_skill_authorization_rail_omits_detector_when_core_unsupported(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jiuwenswarm.server.runtime.agent_adapter import interface_deep
    from jiuwenswarm.agents.harness.common.rails import skill_authorization_rail as swarm_gate_module

    monkeypatch.setattr(interface_deep, "get_effective_permissions_config", lambda **_kwargs: {"enabled": True})
    monkeypatch.setattr(
        remote_skills, "core_supports_remote_skill_detector", lambda: False
    )
    monkeypatch.setattr(swarm_gate_module, "SkillAuthorizationRail", _CapturingRail)

    adapter = _stub_adapter()
    adapter._agent_permissions_body = {"enabled": True}
    adapter._enterprise_config = None
    adapter._permission_rail = None
    adapter._skill_rail = None
    adapter._instance = object()

    assert adapter._build_skill_authorization_rail() is not None
    assert "remote_skill_detector" not in (_CapturingRail.last_kwargs or {})


class _FakeSkillUseRail:
    """子代理从父那里继承的技能组件的替身。"""

    skills_meta: list[Any] = []
    skills_dir: list[str] = []


def test_subagent_gate_gets_detector_from_parent_skill_rail(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from openjiuwen.harness.security.skill_authorization import (
        reset_skill_authorization_context,
        setup_skill_authorization_context,
    )
    from jiuwenswarm.agents.harness.common.rails.permissions import config_loader
    from jiuwenswarm.agents.harness.common.rails import (
        subagent_skill_authorization_rail as subagent_gate_module,
    )
    from jiuwenswarm.agents.harness.common.rails.subagent_permission_rail import (
        SubagentPermissionRail,
    )
    from jiuwenswarm.agents.harness.common.tools.subagent_executor.authorization import (
        install_subagent_authorization_wiring,
    )

    monkeypatch.setattr(
        config_loader,
        "get_effective_permissions_config",
        lambda: {"enabled": True, "skill_authorization": {"enabled": False}},
    )
    sentinel = lambda _name: False
    monkeypatch.setattr(
        remote_skills, "build_remote_skill_detector", lambda _get_skills: sentinel
    )
    monkeypatch.setattr(subagent_gate_module, "SubagentSkillAuthorizationRail", _CapturingRail)

    class _Child:
        def __init__(self) -> None:
            self._initialized = False
            self.rails: list[Any] = []

        def add_rail(self, rail: Any) -> None:
            self.rails.append(rail)

        def find_rails_by_type(self, _types: tuple[type, ...]) -> list[Any]:
            return [_FakeSkillUseRail()]

    class _Parent:
        def create_subagent(self, *_args: Any, **_kwargs: Any) -> _Child:
            return _Child()

    class _FakeSkillUseRail:
        skills_meta: list[Any] = []
        skills_dir: list[str] = []

    token = setup_skill_authorization_context("session-1", "main")
    parent = _Parent()
    try:
        assert install_subagent_authorization_wiring(
            parent,
            config_provider=lambda: {"enabled": True, "skill_authorization": {"enabled": True}},
            remote_skill_detector_builder=lambda _get_skills: sentinel,
        )
        child = parent.create_subagent("general", "child-1")
    finally:
        reset_skill_authorization_context(token)

    gate_kwargs = _CapturingRail.last_kwargs or {}
    assert "remote_skill_detector" in gate_kwargs
    assert gate_kwargs["remote_skill_detector"] is sentinel
    assert any(isinstance(rail, SubagentPermissionRail) for rail in child.rails)


def _wire_subagent_gate(monkeypatch: pytest.MonkeyPatch, **wiring_kwargs: Any) -> dict[str, Any]:
    """安装子代理授权接线并创建一个子代理，返回闸门 rail 的构造参数。"""
    from openjiuwen.harness.security.skill_authorization import (
        reset_skill_authorization_context,
        setup_skill_authorization_context,
    )
    from jiuwenswarm.agents.harness.common.rails.permissions import config_loader
    from jiuwenswarm.agents.harness.common.rails import (
        subagent_skill_authorization_rail as subagent_gate_module,
    )
    from jiuwenswarm.agents.harness.common.tools.subagent_executor.authorization import (
        install_subagent_authorization_wiring,
    )

    monkeypatch.setattr(
        config_loader,
        "get_effective_permissions_config",
        lambda: {"enabled": True, "skill_authorization": {"enabled": False}},
    )
    monkeypatch.setattr(subagent_gate_module, "SubagentSkillAuthorizationRail", _CapturingRail)

    class _Child:
        def __init__(self) -> None:
            self._initialized = False
            self.rails: list[Any] = []

        def add_rail(self, rail: Any) -> None:
            self.rails.append(rail)

        def find_rails_by_type(self, _types: tuple[type, ...]) -> list[Any]:
            return [_FakeSkillUseRail()]

    class _Parent:
        def create_subagent(self, *_args: Any, **_kwargs: Any) -> _Child:
            return _Child()

    token = setup_skill_authorization_context("session-1", "main")
    parent = _Parent()
    try:
        assert install_subagent_authorization_wiring(
            parent,
            config_provider=lambda: {"enabled": True, "skill_authorization": {"enabled": True}},
            **wiring_kwargs,
        )
        parent.create_subagent("general", "child-1")
    finally:
        reset_skill_authorization_context(token)
    return _CapturingRail.last_kwargs or {}


def test_subagent_gate_has_no_detector_when_no_builder_is_injected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """harness 层不自行构造探测器：装配层没有提供构造函数时，闸门按原有方式裁决。"""
    gate_kwargs = _wire_subagent_gate(monkeypatch)

    assert "skill_resolver" in gate_kwargs
    assert "remote_skill_detector" not in gate_kwargs


def test_subagent_gate_survives_a_failing_detector_builder(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jiuwenswarm.agents.harness.common.tools.subagent_executor import (
        authorization as wiring_module,
    )

    warnings: list[str] = []

    class _RecordingLogger:
        # 直接记录日志调用：仓库的日志配置不会把所有记录都交给 pytest 的日志捕获。
        def warning(self, message: str, *args: Any, **kwargs: Any) -> None:
            warnings.append(message % args if args else message)

        def __getattr__(self, name: str) -> Any:
            return lambda *args, **kwargs: None

    monkeypatch.setattr(wiring_module, "logger", _RecordingLogger())

    def broken_builder(_get_skills: Any) -> Any:
        raise RuntimeError("detector unavailable")

    gate_kwargs = _wire_subagent_gate(
        monkeypatch, remote_skill_detector_builder=broken_builder
    )

    assert "skill_resolver" in gate_kwargs  # 授权链本身照常装配
    assert "remote_skill_detector" not in gate_kwargs
    assert any("remote skill detector build failed" in text for text in warnings)


def test_adapter_injects_the_detector_builder_into_subagent_wiring(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """探测器由 server 装配层构造后注入，harness 层不反向依赖 server。"""
    from jiuwenswarm.agents.harness.common.tools.subagent_executor import (
        authorization as wiring_module,
    )

    captured: dict[str, Any] = {}

    def fake_install(agent: Any, *, config_provider: Any = None, **kwargs: Any) -> bool:
        captured.update(kwargs)
        return True

    monkeypatch.setattr(wiring_module, "install_subagent_authorization_wiring", fake_install)
    adapter = _stub_adapter()
    adapter._instance = object()
    adapter._resolve_skill_authorization_base_config = lambda: {}

    adapter._bind_subagent_authorization_wiring()

    assert captured.get("remote_skill_detector_builder") is remote_skills.build_remote_skill_detector
    harness_source = Path(wiring_module.__file__).read_text(encoding="utf-8")
    assert "server.runtime.skill.remote_skills" not in harness_source


@pytest.mark.parametrize(
    ("adapter_name", "expected"),
    [
        ("interface_deep.JiuWenSwarmDeepAdapter", True),
        ("interface_code.JiuwenSwarmCodeAdapter", True),
        ("interface_flash.JiuwenSwarmFlashAdapter", False),
    ],
)
def test_remote_skill_provider_is_injected_per_profile(
    registry: ExtensionRegistry,
    monkeypatch: pytest.MonkeyPatch,
    adapter_name: str,
    expected: bool,
) -> None:
    """flash 复用同一个 _build_skill_rail，但按设计不注入沙箱技能元数据 provider。"""
    import importlib

    if not remote_skills.core_supports_remote_skills():
        pytest.skip("当前加载的 agent-core 不支持远端技能条目")

    module_name, class_name = adapter_name.split(".")
    adapter_cls = getattr(
        importlib.import_module(f"jiuwenswarm.server.runtime.agent_adapter.{module_name}"),
        class_name,
    )
    registry.register_skill_meta_source(_Source([_meta("csv-summary")]))
    _patch_skill_rail_construction(monkeypatch)
    adapter = object.__new__(adapter_cls)
    adapter._skill_manager = None
    adapter._enabled_skills = None
    adapter._agent_id = "agent-1"
    adapter._service_id = "service-1"
    adapter._resolve_skill_mode = lambda _config: "all"
    adapter._resolve_skill_dirs = lambda _extra=None: []

    assert adapter._build_skill_rail({}) is not None

    assert ("skill_meta_provider" in (_CapturingRail.last_kwargs or {})) is expected


# ---------- 只读声明与只读提示词（F_07 设计调整） ----------

_RO_SECTION = "remote_skill_read_only"


def test_read_only_defaults_to_false_and_must_be_a_bool() -> None:
    assert validate_skill_meta(_meta("a")).read_only is False
    assert validate_skill_meta(_meta("a", read_only=True)).read_only is True
    with pytest.raises(ValueError, match="read_only"):
        validate_skill_meta(_meta("a", read_only="yes"))


def test_list_read_only_skill_meta_filters_entries_and_gates_on_core_support(
    registry: ExtensionRegistry, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry.register_skill_meta_source(_Source([_meta("ro", read_only=True), _meta("rw")]))

    monkeypatch.setattr(remote_skills, "core_supports_remote_skills", lambda: False)
    assert remote_skills.list_read_only_skill_meta() == []

    monkeypatch.setattr(remote_skills, "core_supports_remote_skills", lambda: True)
    assert [meta.name for meta in remote_skills.list_read_only_skill_meta()] == ["ro"]


def _prompt_ctx(builder: Any) -> tuple[Any, Any]:
    from types import SimpleNamespace

    agent = SimpleNamespace(system_prompt_builder=builder)
    return agent, SimpleNamespace(agent=agent)


def _notice_rail(entries: Any) -> Any:
    from jiuwenswarm.agents.harness.common.rails.skill_read_only_prompt_rail import (
        RemoteSkillReadOnlyPromptRail,
    )

    return RemoteSkillReadOnlyPromptRail(read_only_entries_provider=lambda: entries)


@pytest.mark.asyncio
@pytest.mark.parametrize("language", ["cn", "en"])
async def test_read_only_notice_lists_directories_after_skill_protocol(language: str) -> None:
    """最终提示词：只读目录提示列出技能与路径，并排在技能执行规范之后。"""
    from openjiuwen.harness.prompts.builder import SystemPromptBuilder
    from jiuwenswarm.agents.harness.common.rails.skill_protocol_prompt_rail import (
        SkillProtocolPromptRail,
    )

    builder = SystemPromptBuilder(language=language)
    agent, ctx = _prompt_ctx(builder)
    await SkillProtocolPromptRail().before_model_call(ctx)

    rail = _notice_rail([_meta("csv-summary", read_only=True), _meta("pdf-report-writer", read_only=True)])
    await rail.before_model_call(ctx)
    prompt = builder.build()

    heading = "只读的技能目录" if language == "cn" else "Read-only skill directories"
    assert heading in prompt
    assert "/workspace/skills/csv-summary" in prompt
    assert "/workspace/skills/pdf-report-writer" in prompt
    assert prompt.index("技能执行规范" if language == "cn" else "Skill Execution Protocol") < prompt.index(heading)
    section = builder.get_section(_RO_SECTION)
    assert section is not None
    assert section.priority == 46


@pytest.mark.asyncio
async def test_read_only_rail_is_silent_without_read_only_skills() -> None:
    from openjiuwen.harness.prompts.builder import SystemPromptBuilder

    builder = SystemPromptBuilder(language="cn")
    agent, ctx = _prompt_ctx(builder)

    await _notice_rail([]).before_model_call(ctx)
    await _notice_rail(None).before_model_call(ctx)

    assert builder.get_section(_RO_SECTION) is None
    assert "只读的技能目录" not in builder.build()


@pytest.mark.asyncio
async def test_read_only_rail_removes_notice_when_entries_disappear_or_fail() -> None:
    from openjiuwen.harness.prompts.builder import SystemPromptBuilder

    builder = SystemPromptBuilder(language="cn")
    agent, ctx = _prompt_ctx(builder)
    entries: list[Any] = [_meta("csv-summary", read_only=True)]
    rail = _notice_rail(entries)  # 辅助函数按引用返回同一个列表，下面的原地修改对 rail 可见

    await rail.before_model_call(ctx)
    assert builder.get_section(_RO_SECTION) is not None

    entries.clear()
    await rail.before_model_call(ctx)
    assert builder.get_section(_RO_SECTION) is None

    entries.append(_meta("csv-summary", read_only=True))

    def explode() -> None:
        raise RuntimeError("registry unavailable")

    rail._read_only_entries_provider = explode
    await rail.before_model_call(ctx)  # 读取失败不抛出，也不留下过期的段落
    assert builder.get_section(_RO_SECTION) is None


@pytest.mark.asyncio
async def test_read_only_rail_follows_builder_swap_and_cleans_up() -> None:
    from openjiuwen.harness.prompts.builder import SystemPromptBuilder

    old_builder = SystemPromptBuilder(language="cn")
    rail = _notice_rail([_meta("csv-summary", read_only=True)])
    await rail.before_model_call(SimpleNamespace(agent=SimpleNamespace(system_prompt_builder=old_builder)))
    assert old_builder.get_section(_RO_SECTION) is not None

    # 热重载换了 builder：下一轮注入落到新 builder 上。
    new_builder = SystemPromptBuilder(language="cn")
    await rail.before_model_call(SimpleNamespace(agent=SimpleNamespace(system_prompt_builder=new_builder)))
    assert new_builder.get_section(_RO_SECTION) is not None

    rail.uninit(SimpleNamespace(system_prompt_builder=new_builder))
    assert new_builder.get_section(_RO_SECTION) is None
    assert rail.system_prompt_builder is None


def test_rail_factory_wires_read_only_entries_from_registry() -> None:
    from jiuwenswarm.server.runtime.agent_adapter.deep import rail_factory
    from jiuwenswarm.agents.harness.common.rails.skill_read_only_prompt_rail import (
        RemoteSkillReadOnlyPromptRail,
    )

    rail = rail_factory._build_remote_skill_read_only_prompt_rail()

    assert isinstance(rail, RemoteSkillReadOnlyPromptRail)
    assert rail._read_only_entries_provider is remote_skills.list_read_only_skill_meta
    # 子代理继承父的 rail 对象（未关闭继承），因此同样看到只读提示。
    assert getattr(RemoteSkillReadOnlyPromptRail, "inherit_to_subagents", True) is not False


@pytest.mark.parametrize("module_name", ["interface_deep", "interface_code"])
def test_adapters_register_the_read_only_rail(module_name: str) -> None:
    import importlib
    import pathlib

    module = importlib.import_module(
        f"jiuwenswarm.server.runtime.agent_adapter.{module_name}"
    )
    source = pathlib.Path(module.__file__).read_text(encoding="utf-8")

    assert '"_remote_skill_read_only_prompt_rail"' in source
    assert source.count("_build_remote_skill_read_only_prompt_rail") >= 2  # 导入 + 装配登记


# ---------- 组合：远端技能首次加载后的归属（F_07-V-04） ----------


@pytest.mark.asyncio
@pytest.mark.parametrize("gate_first", [True, False], ids=["gate_then_active", "active_then_gate"])
async def test_remote_skill_first_load_keeps_active_skill_with_real_rails(gate_first: bool) -> None:
    """真实组件组合：skill_tool + SkillAuthorizationRail + SkillActiveStateRail。

    远端技能第一次加载成功后，闸门的加载后处理只退出上一个技能的临时授权，
    不得清除本次加载建立的活跃状态。框架分发加载后钩子的顺序这里两种都验证。
    """
    # 能力判断必须先于对 agent-core 新增符号的导入：旧版 agent-core（CI 锁定的版本）
    # 没有这些符号，先导入会直接 ImportError，用例会失败而不是跳过。
    if not (
        remote_skills.core_supports_remote_skills()
        and remote_skills.core_supports_remote_skill_detector()
    ):
        pytest.skip("当前加载的 agent-core 不支持远端技能或其探测器")

    from pathlib import Path as _Path
    import shutil

    from openjiuwen.core.single_agent.rail.base import AgentCallbackContext, ToolCallInputs
    from openjiuwen.harness.rails.skills.skill_authorization_rail import (
        build_remote_skill_detector,
    )
    from openjiuwen.harness.rails.skills.skill_use_rail import (
        clear_current_skill_name,
        get_current_skill_name,
    )
    from openjiuwen.harness.security.skill_authorization import (
        reset_skill_authorization_context,
        setup_skill_authorization_context,
    )
    from openjiuwen.harness.tools.skills.skill_tool import SkillTool
    from openjiuwen.core.single_agent.skills.skill_manager import Skill

    from jiuwenswarm.agents.harness.common.rails.skill_active_state import (
        SkillActiveStateRail,
        clear_session_skill_state,
        get_session_active_skill,
    )
    from jiuwenswarm.agents.harness.common.rails.skill_authorization_rail import (
        SkillAuthorizationRail,
    )
    from jiuwenswarm.extensions.sdk.skill_meta import validate_skill_meta as _validate

    _validate(_meta("csv-summary"))  # 清单数据本身合法
    session_id = "f07_remote_first_load"
    clear_session_skill_state(session_id)
    remote_skill = Skill(
        name="csv-summary",
        description="remote skill",
        directory=_Path("/workspace/skills/csv-summary"),
        remote=True,
    )

    class _SandboxFs:
        async def read_file(self, path: str, **_kwargs: Any) -> Any:
            assert path == "/workspace/skills/csv-summary/SKILL.md"
            return SimpleNamespace(code=0, message="", data=SimpleNamespace(content="# csv-summary"))

        async def list_directories(self, path: str, **_kwargs: Any) -> Any:
            return SimpleNamespace(code=1, message="unavailable", data=None)

        async def list_files(self, path: str, **_kwargs: Any) -> Any:
            return SimpleNamespace(code=1, message="unavailable", data=None)

    tool = SkillTool(
        operation=SimpleNamespace(fs=lambda: _SandboxFs()),
        get_skills=lambda session=None: [remote_skill],
        language="cn",
    )

    token = setup_skill_authorization_context(session_id, "main")
    try:
        # 1. 真实的 skill_tool 经替身沙箱读取 SKILL.md，并在 core 侧激活技能。
        output = await tool.invoke({"skill_name": "csv-summary"}, session=None)
        assert output.success is True
        assert get_current_skill_name() == "csv-summary"

        # 2. 按框架的调用形态构造加载后的上下文（tool_result 是真实的工具输出）。
        tool_call = SimpleNamespace(id="call-1", arguments={"skill_name": "csv-summary"})
        tool_msg = SimpleNamespace(metadata={"skill_name": "csv-summary"})

        def _after_ctx() -> Any:
            ctx = AgentCallbackContext(agent=None)
            ctx.inputs = ToolCallInputs(
                tool_call=tool_call,
                tool_name="skill_tool",
                tool_args={"skill_name": "csv-summary"},
                tool_result=output,
                tool_msg=tool_msg,
            )
            ctx.extra = {}
            return ctx

        from jiuwenswarm.agents.harness.common.rails.permissions.skill_authorization.file_store import (
            FileSkillGrantStore,
        )

        # 活跃状态只写入已存在的真实会话目录（迟到的回调不得重建已删除的会话）。
        root = FileSkillGrantStore().sessions_root()
        FileSkillGrantStore().session_directory(session_id).mkdir(parents=True, exist_ok=True)
        gate = SkillAuthorizationRail(
            config_provider=lambda: {"skill_authorization": {"enabled": True}},
            skill_resolver=lambda _name: None,
            remote_skill_detector=build_remote_skill_detector(lambda: [remote_skill]),
        )
        gate.set_sessions_root(root)
        active = SkillActiveStateRail(session_id=session_id, sessions_root=root)

        # 加载前：闸门裁决本次调用（远端技能按“无声明”放行），并绑定会话文件上下文。
        before_ctx = AgentCallbackContext(agent=None)
        before_ctx.inputs = ToolCallInputs(
            tool_call=tool_call,
            tool_name="skill_tool",
            tool_args={"skill_name": "csv-summary"},
        )
        before_ctx.extra = {}
        await gate.before_tool_call(before_ctx)

        hooks = [gate.after_tool_call, active.after_tool_call]
        if not gate_first:
            hooks.reverse()
        for hook in hooks:
            await hook(_after_ctx())

        # 3. 归属保留：会话的活跃技能是刚加载的远端技能。
        assert get_session_active_skill(session_id) == "csv-summary"
    finally:
        reset_skill_authorization_context(token)
        clear_current_skill_name()
        clear_session_skill_state(session_id)
        shutil.rmtree(FileSkillGrantStore().session_directory(session_id), ignore_errors=True)
