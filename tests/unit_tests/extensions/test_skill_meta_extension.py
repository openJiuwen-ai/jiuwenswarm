# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""SkillMeta SPI：校验、注册表、每轮刷新、装配辅助与装配接线（F_08）。"""

from __future__ import annotations

import logging
import sys
import threading
import time
import types
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

from jiuwenswarm.extensions import registry as registry_module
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


class _FailingSource(_Source):
    """``error`` 不为空时，``fetch_skills()`` 抛出它。"""

    def __init__(self, metas: Any) -> None:
        super().__init__(metas)
        self.error: Exception | None = None

    def fetch_skills(self) -> Any:
        if self.error is not None:
            raise self.error
        return super().fetch_skills()


class _BlockingSource(_Source):
    """Wait for the test to release the background fetch."""

    def __init__(self, metas: Any) -> None:
        super().__init__(metas)
        self.started = threading.Event()
        self.release = threading.Event()
        self.release.set()
        self.fetch_thread: threading.Thread | None = None

    def fetch_skills(self) -> Any:
        if not self.release.is_set():
            self.fetch_thread = threading.current_thread()
            self.started.set()
            self.release.wait()
        return super().fetch_skills()


def _meta(name: str = "csv-summary", **kwargs: Any) -> SkillMeta:
    kwargs.setdefault("description", "汇总 CSV 并输出 Markdown 报告")
    return SkillMeta(name=name, **kwargs)


def _make_registry() -> ExtensionRegistry:
    return ExtensionRegistry(callback_framework=None, config={}, logger=_logger)


def _drain_skill_meta_refresh(registry: ExtensionRegistry, timeout: float = 5.0) -> None:
    """等注册表的后台刷新线程跑完，包括飞行期间落下的补跑轮（测试专用）。

    见到 ``_skill_meta_refresh_running`` 为 False 且没有待补轮为止——中途到达的
    刷新请求会被当前在飞的线程以「补一轮」的方式消化，不会丢失。生产调用方
    从不等待。
    """
    deadline = time.monotonic() + timeout
    while True:
        with registry._skill_meta_lock:
            running = registry._skill_meta_refresh_running
            pending = registry._skill_meta_refresh_pending
        if not running and not pending:
            return
        if time.monotonic() > deadline:
            raise AssertionError("skill meta refresh did not finish in time")
        time.sleep(0.005)


@pytest.fixture
def registry(monkeypatch: pytest.MonkeyPatch) -> ExtensionRegistry:
    instance = _make_registry()
    monkeypatch.setattr(ExtensionRegistry, "_instance", instance)
    yield instance
    monkeypatch.setattr(ExtensionRegistry, "_instance", None)


# ---------- 校验 ----------


@pytest.mark.parametrize(
    "name",
    ["", "a/b", "a\\b", ".hidden", "bad:name"],
)
def test_validate_rejects_invalid_name(name: str) -> None:
    with pytest.raises(ValueError):
        validate_skill_meta(_meta(name))


def test_validate_normalizes_name() -> None:
    meta = validate_skill_meta(_meta("  csv-summary  "))
    assert meta.name == "csv-summary"
    assert meta.description == "汇总 CSV 并输出 Markdown 报告"


def test_validate_rejects_wrong_type() -> None:
    with pytest.raises(ValueError):
        validate_skill_meta({"name": "x"})


# ---------- 注册表 ----------


def test_registry_keeps_validated_snapshot_and_returns_copies(
    registry: ExtensionRegistry,
) -> None:
    registry.register_skill_meta_source(_Source([_meta("a")]))

    listed = registry.list_skill_meta()
    assert [meta.name for meta in listed] == ["a"]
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
        registry.register_skill_meta_source(_Source([_meta("ok"), _meta("bad/name")]))

    assert registry.list_skill_meta() == []


def test_registry_accepts_empty_list(registry: ExtensionRegistry) -> None:
    registry.register_skill_meta_source(_Source([]))
    assert registry.list_skill_meta() == []


# ---------- 注册表：每轮刷新 ----------


def test_refresh_returns_the_new_list_from_the_extension(
    registry: ExtensionRegistry,
) -> None:
    """刷新在后台进行：当轮立即返回旧清单，新清单从刷新完成后的下一轮可见。"""
    source = _Source([_meta("a"), _meta("b", description="旧描述")])
    registry.register_skill_meta_source(source)

    source._metas = [_meta("b", description="新描述"), _meta("c")]
    # 当轮：立即返回，仍是旧清单（不阻塞事件循环等扩展取数）。
    assert [meta.name for meta in registry.refresh_skill_meta()] == ["a", "b"]
    _drain_skill_meta_refresh(registry)
    assert [(meta.name, meta.description) for meta in registry.list_skill_meta()] == [
        ("b", "新描述"),
        ("c", "汇总 CSV 并输出 Markdown 报告"),
    ]

    source._metas = []
    registry.refresh_skill_meta()
    _drain_skill_meta_refresh(registry)
    assert registry.list_skill_meta() == []
    assert registry.has_skill_meta_source() is True


def test_refresh_returns_entry_snapshot_even_if_worker_finishes_first(registry, monkeypatch):
    source = _Source([_meta("old")])
    registry.register_skill_meta_source(source)
    source._metas = [_meta("new")]

    class FastThread(registry_module.threading.Thread):
        def start(self):
            super().start()
            self.join(timeout=5)
            assert not self.is_alive()

    # Force the worker to publish before start() returns, without changing other modules' threads.
    monkeypatch.setattr(registry_module, "threading", types.SimpleNamespace(Thread=FastThread))
    assert [meta.name for meta in registry.refresh_skill_meta()] == ["old"]
    assert [meta.name for meta in registry.list_skill_meta()] == ["new"]


def test_refresh_keeps_previous_list_when_the_extension_raises(
    registry: ExtensionRegistry, caplog: pytest.LogCaptureFixture
) -> None:
    source = _FailingSource([_meta("a")])
    registry.register_skill_meta_source(source)

    source.error = RuntimeError("boom")
    with caplog.at_level(logging.WARNING, logger="jiuwenswarm.extensions.registry"):
        registry.refresh_skill_meta()
        _drain_skill_meta_refresh(registry)
        assert [meta.name for meta in registry.list_skill_meta()] == ["a"]
    assert any("沿用上一次的清单" in record.getMessage() for record in caplog.records)

    # 扩展恢复后，下一轮刷新重新采用它的清单。
    source.error = None
    source._metas = [_meta("a"), _meta("b")]
    registry.refresh_skill_meta()
    _drain_skill_meta_refresh(registry)
    assert [meta.name for meta in registry.list_skill_meta()] == ["a", "b"]


@pytest.mark.parametrize(
    "bad",
    ["not-a-list", [_meta("ok"), _meta("bad/name")], [_meta("x"), _meta("x")]],
)
def test_refresh_keeps_previous_list_on_invalid_data(
    registry: ExtensionRegistry, bad: Any
) -> None:
    source = _Source([_meta("a")])
    registry.register_skill_meta_source(source)

    source._metas = bad
    registry.refresh_skill_meta()
    _drain_skill_meta_refresh(registry)
    assert [meta.name for meta in registry.list_skill_meta()] == ["a"]


def test_refresh_updates_other_extensions_when_one_fails(
    registry: ExtensionRegistry,
) -> None:
    """一个扩展取数失败，不影响其他扩展在这一轮更新清单。"""
    failing = _FailingSource([_meta("a")])
    healthy = _Source([_meta("b")])
    registry.register_skill_meta_source(failing)
    registry.register_skill_meta_source(healthy)

    failing.error = RuntimeError("boom")
    healthy._metas = [_meta("b"), _meta("c")]
    registry.refresh_skill_meta()
    _drain_skill_meta_refresh(registry)
    assert [meta.name for meta in registry.list_skill_meta()] == ["a", "b", "c"]


def test_slow_extension_times_out_and_never_blocks_the_caller(
    registry: ExtensionRegistry, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """扩展取数卡住：调用方（事件循环线程）立即返回，绝不同步等待；清单沿用上一份。

    刷新完全在后台线程进行，超时只约束后台线程（防一个卡死的扩展把刷新线程永远
    占住）；上一次取数没返回时，下一轮刷新跳过该扩展，只告警一次。
    """
    monkeypatch.setattr(registry_module, "_SKILL_META_FETCH_TIMEOUT_SECONDS", 0.05)
    source = _BlockingSource([_meta("a")])
    registry.register_skill_meta_source(source)
    source._metas = [_meta("b")]
    source.release.clear()

    refresh_threads: list[int] = []
    fetch_bounded = registry._fetch_skill_meta_bounded

    def record_fetch_thread(*args):
        refresh_threads.append(threading.get_ident())
        return fetch_bounded(*args)

    monkeypatch.setattr(registry, "_fetch_skill_meta_bounded", record_fetch_thread)

    with ThreadPoolExecutor(max_workers=1) as caller:
        try:
            caller_thread = caller.submit(threading.get_ident).result(timeout=5)
            with caplog.at_level(logging.WARNING, logger="jiuwenswarm.extensions.registry"):
                # Both calls must return while the fetch is still blocked.
                current = caller.submit(registry.refresh_skill_meta).result(timeout=5)
                assert [meta.name for meta in current] == ["a"]
                _drain_skill_meta_refresh(registry)
                assert [meta.name for meta in registry.list_skill_meta()] == ["a"]
                assert source.started.wait(timeout=5)
                fetch_thread = source.fetch_thread
                assert fetch_thread is not None and fetch_thread.is_alive()

                current = caller.submit(registry.refresh_skill_meta).result(timeout=5)
                assert [meta.name for meta in current] == ["a"]
                _drain_skill_meta_refresh(registry)
                assert [meta.name for meta in registry.list_skill_meta()] == ["a"]
                assert source.fetch_thread is fetch_thread and fetch_thread.is_alive()
                assert len(refresh_threads) == 2 and caller_thread not in refresh_threads
                assert sum("取数超时" in record.getMessage() for record in caplog.records) == 1
        finally:
            source.release.set()

    # The timed-out fetch must finish before the registry can fetch again.
    fetch_thread.join(timeout=5)
    assert not fetch_thread.is_alive()
    monkeypatch.setattr(registry_module, "_SKILL_META_FETCH_TIMEOUT_SECONDS", 5.0)
    registry.refresh_skill_meta()
    _drain_skill_meta_refresh(registry)
    assert [meta.name for meta in registry.list_skill_meta()] == ["b"]


def test_refresh_keeps_previous_list_on_name_clash_with_other_extensions(
    registry: ExtensionRegistry,
) -> None:
    first = _Source([_meta("a")])
    second = _Source([_meta("b")])
    registry.register_skill_meta_source(first)
    registry.register_skill_meta_source(second)

    # 与另一个扩展的技能重名：second 沿用上一份清单。
    second._metas = [_meta("a")]
    registry.refresh_skill_meta()
    _drain_skill_meta_refresh(registry)
    assert [meta.name for meta in registry.list_skill_meta()] == ["a", "b"]

    # 名字让出来之后，下一轮刷新可以接管。
    first._metas = []
    registry.refresh_skill_meta()
    _drain_skill_meta_refresh(registry)
    assert [meta.name for meta in registry.list_skill_meta()] == ["a"]


def test_has_skill_meta_source_follows_registration(registry: ExtensionRegistry) -> None:
    assert registry.has_skill_meta_source() is False
    registry.register_skill_meta_source(_Source([]))
    assert registry.has_skill_meta_source() is True


# ---------- 装配辅助：provider ----------


def test_provider_is_none_without_registered_meta(
    registry: ExtensionRegistry, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(remote_skills, "core_supports_skill_meta_provider", lambda: True)
    assert remote_skills.build_skill_meta_provider("/workspace/skills") is None


def test_provider_is_none_and_warns_once_when_core_unsupported(
    registry: ExtensionRegistry, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    registry.register_skill_meta_source(_Source([_meta("csv-summary")]))
    monkeypatch.setattr(remote_skills, "core_supports_skill_meta_provider", lambda: False)
    monkeypatch.setattr(remote_skills, "_unsupported_warned", False)

    with caplog.at_level(logging.WARNING, logger="jiuwenswarm.server.runtime.skill.remote_skills"):
        assert remote_skills.build_skill_meta_provider("/workspace/skills") is None
        assert remote_skills.build_skill_meta_provider("/workspace/skills") is None

    warnings = [
        r for r in caplog.records if "cannot read sandbox skills by root directory" in r.getMessage()
    ]
    assert len(warnings) == 1


@pytest.mark.parametrize("has_provider_param", [True, False])
def test_core_support_depends_only_on_the_provider_param(
    monkeypatch: pytest.MonkeyPatch, has_provider_param: bool
) -> None:
    """能力探测只看 ``SkillUseRail`` 是否接受 provider，不按 ``Skill`` 模型有没有 ``remote``
    字段门控：agent-core dev-stable 仍保留该字段，并由 rail 把 provider 条目统一标记为沙箱技能，
    按它门控会让沙箱技能注入在目标依赖上整体失效（装机版本上的行为见下一个用例）。"""
    import inspect

    def _init(self, *args, **kwargs):
        pass

    params = [inspect.Parameter("self", inspect.Parameter.POSITIONAL_OR_KEYWORD)]
    if has_provider_param:
        params.append(inspect.Parameter("skill_meta_provider", inspect.Parameter.KEYWORD_ONLY))
    _init.__signature__ = inspect.Signature(params)
    monkeypatch.setitem(
        sys.modules,
        "openjiuwen.harness.rails.skills.skill_use_rail",
        types.SimpleNamespace(SkillUseRail=type("SkillUseRail", (), {"__init__": _init})),
    )
    # ``Skill`` 仍带 ``remote`` 字段（agent-core dev-stable 的形态）：探测结果不受它影响。
    import pydantic

    monkeypatch.setitem(
        sys.modules,
        "openjiuwen.core.single_agent.skills.skill_manager",
        types.SimpleNamespace(
            Skill=pydantic.create_model("Skill", name=str, directory=Path, remote=bool)
        ),
    )

    assert remote_skills.core_supports_skill_meta_provider() is has_provider_param


def test_installed_core_reads_provider_entries_from_the_sandbox() -> None:
    """不替换 agent-core：装机版本必须支持 provider，并且把 provider 条目当作沙箱技能读取。

    各用例都替换了探测函数，测试全绿却暴露不出「探测在目标依赖上恒为 False」这类回退，
    所以这里直接对已安装的 agent-core 验证本模块依赖的两条契约。
    """
    from openjiuwen.core.single_agent.skills.skill_manager import Skill
    from openjiuwen.harness.rails.skills.skill_use_rail import SkillUseRail

    assert remote_skills.core_supports_skill_meta_provider() is True

    entry = Skill(name="csv-summary", description="d", directory=Path("/workspace/skills/csv-summary"))
    if "remote" in Skill.model_fields:
        # 仍带 remote 字段的 agent-core：rail 在合并时把 provider 条目复制为沙箱技能。
        merge = getattr(SkillUseRail, "_merge_remote_skills", None)
        assert callable(merge), (
            "agent-core 仍带 Skill.remote，但 SkillUseRail 不再把 provider 条目标记为沙箱技能；"
            "需重新确认 provider 条目的读取路由"
        )
        rail = types.SimpleNamespace(skill_meta_provider=lambda: [entry])
        merged = merge(rail, [])
        assert [skill.name for skill in merged] == ["csv-summary"]
        assert merged[0].remote is True
        assert entry.remote is False  # rail 复制条目，不改写 provider 返回的对象
    else:
        # 已去掉 remote 字段的 agent-core：所有技能统一经 sys_operation 读取，无需标记。
        assert not hasattr(SkillUseRail, "_merge_remote_skills")


def test_provider_builds_skill_with_derived_directory(
    registry: ExtensionRegistry, monkeypatch: pytest.MonkeyPatch
) -> None:
    from openjiuwen.core.single_agent.skills.skill_manager import Skill

    registry.register_skill_meta_source(_Source([_meta("csv-summary")]))
    monkeypatch.setattr(remote_skills, "core_supports_skill_meta_provider", lambda: True)

    provider = remote_skills.build_skill_meta_provider("/workspace/skills")
    assert provider is not None
    first = provider()
    second = provider()

    assert len(first) == 1
    skill = first[0]
    assert isinstance(skill, Skill)
    assert skill.name == "csv-summary"
    assert skill.description == "汇总 CSV 并输出 Markdown 报告"
    assert not hasattr(skill, "remote") or getattr(skill, "remote", False) is False
    assert str(skill.directory).replace("\\", "/") == "/workspace/skills/csv-summary"
    assert second[0] is not skill


def test_provider_returns_the_fresh_list_on_every_call(
    registry: ExtensionRegistry, monkeypatch: pytest.MonkeyPatch
) -> None:
    """provider 每次被取条目都触发一次后台刷新；新清单从下一轮取条目起可见。"""
    source = _Source([_meta("a")])
    registry.register_skill_meta_source(source)
    monkeypatch.setattr(remote_skills, "core_supports_skill_meta_provider", lambda: True)
    provider = remote_skills.build_skill_meta_provider("/workspace/skills")
    assert provider is not None

    assert [skill.name for skill in provider()] == ["a"]

    source._metas = [_meta("a"), _meta("b")]
    remote_skills.refresh_registered_skill_meta()
    _drain_skill_meta_refresh(registry)
    assert [skill.name for skill in provider()] == ["a", "b"]

    source._metas = [_meta("a", description="改过的描述")]
    remote_skills.refresh_registered_skill_meta()
    _drain_skill_meta_refresh(registry)
    assert [(skill.name, skill.description) for skill in provider()] == [("a", "改过的描述")]

    source._metas = []
    remote_skills.refresh_registered_skill_meta()
    _drain_skill_meta_refresh(registry)
    assert provider() == []


def test_provider_is_built_for_a_registered_source_whose_list_is_empty(
    registry: ExtensionRegistry, monkeypatch: pytest.MonkeyPatch
) -> None:
    """启动时清单为空的扩展，之后提供了技能也要能进入技能列表。"""
    source = _Source([])
    registry.register_skill_meta_source(source)
    monkeypatch.setattr(remote_skills, "core_supports_skill_meta_provider", lambda: True)

    provider = remote_skills.build_skill_meta_provider("/workspace/skills")
    assert provider is not None
    assert provider() == []

    source._metas = [_meta("a")]
    remote_skills.refresh_registered_skill_meta()
    _drain_skill_meta_refresh(registry)
    assert [skill.name for skill in provider()] == ["a"]


def test_provider_survives_extension_failure_during_refresh(
    registry: ExtensionRegistry, monkeypatch: pytest.MonkeyPatch
) -> None:
    """刷新时扩展抛错：沿用它的上一份清单，provider 不抛错，技能列表不会因此变空。"""
    source = _FailingSource([_meta("a")])
    registry.register_skill_meta_source(source)
    monkeypatch.setattr(remote_skills, "core_supports_skill_meta_provider", lambda: True)
    provider = remote_skills.build_skill_meta_provider("/workspace/skills")
    assert provider is not None

    source.error = RuntimeError("boom")
    assert [skill.name for skill in provider()] == ["a"]
    _drain_skill_meta_refresh(registry)
    assert [skill.name for skill in provider()] == ["a"]


def test_refresh_registered_skill_meta_is_empty_without_registry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(ExtensionRegistry, "_instance", None)
    assert remote_skills.refresh_registered_skill_meta() == []
    assert remote_skills.has_skill_meta_source() is False


def test_list_read_only_skill_meta_follows_the_round_refresh(
    registry: ExtensionRegistry, monkeypatch: pytest.MonkeyPatch
) -> None:
    """只读提示词读取本轮已经刷新过的清单，不在每次模型调用时再向扩展取数。"""
    source = _Source([_meta("a")])
    registry.register_skill_meta_source(source)
    monkeypatch.setattr(remote_skills, "core_supports_skill_meta_provider", lambda: True)

    source._metas = [_meta("b")]
    assert [meta.name for meta in remote_skills.list_read_only_skill_meta()] == ["a"]

    remote_skills.refresh_registered_skill_meta()
    _drain_skill_meta_refresh(registry)
    assert [meta.name for meta in remote_skills.list_read_only_skill_meta()] == ["b"]


class _RecordingSession:
    """最小的会话替身：记录技能 rail 保存的会话基线。"""

    def __init__(self) -> None:
        self._state: dict[str, Any] = {}

    def get_state(self, key: str) -> Any:
        return self._state.get(key)

    def update_state(self, patch: dict[str, Any]) -> None:
        self._state.update(patch)


@pytest.mark.asyncio
async def test_session_sees_skills_added_or_removed_between_rounds(
    registry: ExtensionRegistry, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """用真实装配的 SkillUseRail 验证：扩展的清单变了，同一会话下一轮的技能视图跟着变。

    每轮对话开始时 agent-core 调用 ``SkillUseRail.before_invoke``，经 provider 取条目并
    刷新技能列表；``skill_tool`` 加载时经 ``get_skills_for_session`` 解析技能。
    """
    # 生产装配经 apply_skill_refresh_env_defaults 写入 TTL=30；本用例验证同会话下一轮
    # 立即可见扩展清单变化，必须关闭进程级 TTL，避免被同 worker 先前用例的默认值污染。
    monkeypatch.setenv("SKILL_REFRESH_TTL_SECONDS", "0")
    from openjiuwen.harness.rails.skills.skill_use_rail import SkillUseRail

    # 本用例验证逐轮刷新，隔离宿主初始化时写入的技能缓存窗口。
    monkeypatch.setenv("SKILL_REFRESH_TTL_SECONDS", "0")
    source = _Source([_meta("a")])
    registry.register_skill_meta_source(source)
    monkeypatch.setattr(remote_skills, "core_supports_skill_meta_provider", lambda: True)
    provider = remote_skills.build_skill_meta_provider("/workspace/skills")
    assert provider is not None
    rail = SkillUseRail(
        skills_dir=[str(tmp_path)],
        skill_mode="all",
        include_tools=False,
        skill_meta_provider=provider,
    )
    session = _RecordingSession()
    ctx = types.SimpleNamespace(session=session)

    async def run_round() -> list[str]:
        await rail.before_invoke(ctx)
        return [skill.name for skill in rail.get_skills_for_session(session)]

    assert await run_round() == ["a"]

    source._metas = [_meta("a"), _meta("b")]
    remote_skills.refresh_registered_skill_meta()
    _drain_skill_meta_refresh(registry)
    assert await run_round() == ["a", "b"]

    source._metas = [_meta("b")]
    remote_skills.refresh_registered_skill_meta()
    _drain_skill_meta_refresh(registry)
    assert await run_round() == ["b"]


def test_list_registered_skill_meta_is_empty_without_registry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(ExtensionRegistry, "_instance", None)
    assert remote_skills.list_registered_skill_meta() == []


def test_list_read_only_skill_meta_returns_all_and_gates_on_core_support(
    registry: ExtensionRegistry, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry.register_skill_meta_source(_Source([_meta("a"), _meta("b")]))

    monkeypatch.setattr(remote_skills, "core_supports_skill_meta_provider", lambda: False)
    assert remote_skills.list_read_only_skill_meta() == []

    monkeypatch.setattr(remote_skills, "core_supports_skill_meta_provider", lambda: True)
    assert [meta.name for meta in remote_skills.list_read_only_skill_meta()] == ["a", "b"]


# ---------- 装配接线 ----------


class _CapturingRail:
    last_kwargs: dict[str, Any] | None = None

    def __init__(self, **kwargs: Any) -> None:
        _CapturingRail.last_kwargs = dict(kwargs)


def _stub_adapter(
    monkeypatch: pytest.MonkeyPatch,
    skills_dir: str,
    adapter_cls: Any | None = None,
    remote_workspace: str | None = None,
) -> Any:
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter

    adapter = object.__new__(adapter_cls or JiuWenSwarmDeepAdapter)
    adapter._skill_manager = None
    adapter._enabled_skills = None
    adapter._agent_id = "agent-1"
    adapter._service_id = "service-1"
    adapter._resolve_skill_mode = lambda _config: "all"
    adapter._resolve_skill_dirs = lambda _extra=None: [skills_dir]
    # 载体内工作区直接给定，不读本机 config.yaml（测试机可能配置了插件 launcher）。
    adapter._remote_workspace = lambda: remote_workspace
    return adapter


def _patch_skill_rail_construction(monkeypatch: pytest.MonkeyPatch) -> None:
    from jiuwenswarm.server.runtime.agent_adapter import interface_deep
    from jiuwenswarm.server.runtime.skill import skill_manager

    monkeypatch.setattr(interface_deep, "SkillUseRail", _CapturingRail)
    monkeypatch.setattr(interface_deep, "is_skill_prebuilt_tenant", lambda *_args: False)
    monkeypatch.setattr(skill_manager, "enabled_skills_from_environ", lambda: None)


def test_skill_rail_gets_provider_only_when_meta_is_registered(
    registry: ExtensionRegistry, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _patch_skill_rail_construction(monkeypatch)
    monkeypatch.setattr(remote_skills, "core_supports_skill_meta_provider", lambda: True)
    adapter = _stub_adapter(monkeypatch, str(tmp_path))

    assert adapter._build_skill_rail({}) is not None
    assert "skill_meta_provider" not in (_CapturingRail.last_kwargs or {})

    registry.register_skill_meta_source(_Source([_meta("csv-summary")]))
    assert adapter._build_skill_rail({}) is not None
    provider = (_CapturingRail.last_kwargs or {}).get("skill_meta_provider")
    assert callable(provider)
    assert [skill.name for skill in provider()] == ["csv-summary"]


def test_skill_rail_stays_on_local_scan_when_core_unsupported(
    registry: ExtensionRegistry, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    registry.register_skill_meta_source(_Source([_meta("csv-summary")]))
    monkeypatch.setattr(remote_skills, "core_supports_skill_meta_provider", lambda: False)
    monkeypatch.setattr(remote_skills, "_unsupported_warned", False)
    _patch_skill_rail_construction(monkeypatch)
    adapter = _stub_adapter(monkeypatch, str(tmp_path))

    assert adapter._build_skill_rail({}) is not None
    assert "skill_meta_provider" not in (_CapturingRail.last_kwargs or {})


def test_skill_rail_build_survives_provider_failure(
    registry: ExtensionRegistry, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _patch_skill_rail_construction(monkeypatch)

    def boom(*_args: Any) -> None:
        raise RuntimeError("registry exploded")

    monkeypatch.setattr(remote_skills, "build_skill_meta_provider", boom)
    adapter = _stub_adapter(monkeypatch, str(tmp_path))

    assert adapter._build_skill_rail({}) is not None
    assert "skill_meta_provider" not in (_CapturingRail.last_kwargs or {})


def test_skill_rail_uses_brain_skills_dir_without_remote_workspace(
    registry: ExtensionRegistry, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """载体没有声明远端工作区时，技能目录在宿主上，技能根 = 脑侧技能目录。"""
    registry.register_skill_meta_source(_Source([_meta("csv-summary")]))
    monkeypatch.setattr(remote_skills, "core_supports_skill_meta_provider", lambda: True)
    _patch_skill_rail_construction(monkeypatch)
    adapter = _stub_adapter(monkeypatch, str(tmp_path))  # 数据留在宿主上的后端

    assert adapter._build_skill_rail({}) is not None
    provider = (_CapturingRail.last_kwargs or {})["skill_meta_provider"]
    # 表达式里的反斜杠先提到变量里：f-string 表达式内不能含反斜杠（Python 3.11）。
    tmp_posix = str(tmp_path).replace("\\", "/")
    directory = str(provider()[0].directory).replace("\\", "/")
    assert directory == f"{tmp_posix}/csv-summary"


def test_skill_rail_uses_workspace_skills_for_remote_workspace(
    registry: ExtensionRegistry, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """远端工作区下技能根目录是载体内工作区里的 skills，不依赖脑侧路径。"""
    registry.register_skill_meta_source(_Source([_meta("csv-summary")]))
    monkeypatch.setattr(remote_skills, "core_supports_skill_meta_provider", lambda: True)
    _patch_skill_rail_construction(monkeypatch)
    adapter = _stub_adapter(monkeypatch, str(tmp_path), remote_workspace="/workspace")

    assert adapter._build_skill_rail({}) is not None
    provider = (_CapturingRail.last_kwargs or {})["skill_meta_provider"]
    assert str(provider()[0].directory).replace("\\", "/") == "/workspace/skills/csv-summary"


@pytest.mark.parametrize(
    ("adapter_name", "expected"),
    [
        ("interface_deep.JiuWenSwarmDeepAdapter", True),
        ("interface_code.JiuwenSwarmCodeAdapter", True),
        ("interface_flash.JiuwenSwarmFlashAdapter", False),
    ],
)
def test_skill_meta_provider_is_injected_per_profile(
    registry: ExtensionRegistry,
    monkeypatch: pytest.MonkeyPatch,
    adapter_name: str,
    expected: bool,
    tmp_path: Path,
) -> None:
    """flash 复用同一个 _build_skill_rail，但按设计不注入沙箱技能元数据 provider。"""
    import importlib

    module_name, class_name = adapter_name.split(".")
    adapter_cls = getattr(
        importlib.import_module(f"jiuwenswarm.server.runtime.agent_adapter.{module_name}"),
        class_name,
    )
    registry.register_skill_meta_source(_Source([_meta("csv-summary")]))
    monkeypatch.setattr(remote_skills, "core_supports_skill_meta_provider", lambda: True)
    _patch_skill_rail_construction(monkeypatch)
    adapter = _stub_adapter(monkeypatch, str(tmp_path), adapter_cls)

    assert adapter._build_skill_rail({}) is not None

    assert ("skill_meta_provider" in (_CapturingRail.last_kwargs or {})) is expected


# ---------- 只读提示词 ----------

_RO_SECTION = "remote_skill_read_only"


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
async def test_read_only_notice_lists_names_after_skill_protocol(language: str) -> None:
    from openjiuwen.harness.prompts.builder import SystemPromptBuilder
    from jiuwenswarm.agents.harness.common.rails.skill_protocol_prompt_rail import (
        SkillProtocolPromptRail,
    )

    builder = SystemPromptBuilder(language=language)
    agent, ctx = _prompt_ctx(builder)
    await SkillProtocolPromptRail().before_model_call(ctx)

    rail = _notice_rail([_meta("csv-summary"), _meta("pdf-report-writer")])
    await rail.before_model_call(ctx)
    prompt = builder.build()

    heading = "只读的技能目录" if language == "cn" else "Read-only skill directories"
    assert heading in prompt
    assert "csv-summary" in prompt
    assert "pdf-report-writer" in prompt
    assert prompt.index("技能执行规范" if language == "cn" else "Skill Execution Protocol") < prompt.index(heading)
    section = builder.get_section(_RO_SECTION)
    assert section is not None
    assert section.priority == 46


def test_rail_factory_wires_read_only_entries_from_registry() -> None:
    from jiuwenswarm.server.runtime.agent_adapter.deep import rail_factory
    from jiuwenswarm.agents.harness.common.rails.skill_read_only_prompt_rail import (
        RemoteSkillReadOnlyPromptRail,
    )

    rail = rail_factory._build_remote_skill_read_only_prompt_rail()

    assert isinstance(rail, RemoteSkillReadOnlyPromptRail)
    assert rail._read_only_entries_provider is remote_skills.list_read_only_skill_meta
    assert getattr(RemoteSkillReadOnlyPromptRail, "inherit_to_subagents", True) is not False


# ---------- trust：沙箱技能判内置 ----------


def test_trusted_skill_dirs_add_the_sandbox_skills_root(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """脑手分离下沙箱技能根算可信目录，沙箱技能因此判 BUILTIN 而不是「外部」。

    沙箱技能的目录在载体内（``<workspace>/skills/<name>``），永远落不进宿主的
    内置 / 预置目录；不把技能根交给 trust 判定，沙箱技能就拿不到「会话内允许」
    与批准复用，与本地内置技能行为不一致。
    """
    from jiuwenswarm.common.utils import get_builtin_skills_dir

    adapter = _stub_adapter(monkeypatch, str(tmp_path), remote_workspace="/workspace")

    dirs = adapter._trusted_skill_dirs()

    assert str(get_builtin_skills_dir()) in dirs
    assert "/workspace/skills" in dirs


def test_trusted_skill_dirs_keep_builtin_only_without_remote_workspace(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """宿主挂载的载体没有远端工作区：技能目录在宿主上，不加额外可信根。"""
    from jiuwenswarm.common.utils import get_builtin_skills_dir

    adapter = _stub_adapter(monkeypatch, str(tmp_path), remote_workspace=None)

    assert adapter._trusted_skill_dirs() == [str(get_builtin_skills_dir())]


def test_trusted_dirs_make_a_sandbox_skill_builtin(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """端到端语义：沙箱技能目录落进可信根后判 BUILTIN。"""
    from pathlib import Path as _Path

    from openjiuwen.harness.rails.skills.skill_authorization_rail import (
        build_default_trust_resolver,
    )
    from openjiuwen.harness.security.skill_authorization import SkillTrustLevel

    adapter = _stub_adapter(monkeypatch, str(tmp_path), remote_workspace="/workspace")
    resolve = build_default_trust_resolver(builtin_dirs_provider=adapter._trusted_skill_dirs)

    assert resolve(_Path("/workspace/skills/csv-summary")) is SkillTrustLevel.BUILTIN
