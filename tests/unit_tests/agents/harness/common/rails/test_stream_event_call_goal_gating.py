"""JiuSwarmStreamEventRail._ensure_tool_call_goal_prompt 门控回归。

对应 bugfix 留档 B_10：call_goal 团队条款必须按「该轮送入 LLM 的可见工具集」
门控——ProgressiveToolRail 过滤后为空时不得注入团队条款（幽灵引导：引导模型
调用不可见的 spawn_teammate / send_message / build_team），工具面未知
（ctx / inputs.tools 读不到）时保守注入，但回退也只点名 spawn_teammate：
spawn_member 在两仓均无注册（团队模式真名为 spawn_teammate），回退分支
同样不注入未注册名。

另含 rail 注册序契约回归：ProgressiveToolRail 必须在 StreamEventRail 之前
执行（同 priority=80 + 注册序保序），否则门控读到过滤前全量集、团队场景
注入幽灵引导。该契约由 interface_deep 装配期 _validate_call_goal_rail_contract
显式校验（错序 RuntimeError fail fast），此处锁校验器自身行为。
"""

from types import SimpleNamespace

import pytest


def _make_rail_with_builder():
    from jiuwenswarm.agents.harness.common.rails.stream_event_rail import (
        JiuSwarmStreamEventRail,
    )

    rail = JiuSwarmStreamEventRail()
    sections = []

    class _RecordingBuilder:
        def add_section(self, section):
            sections.append(section)

    rail._deep_agent = SimpleNamespace(system_prompt_builder=_RecordingBuilder())
    return rail, sections


def _make_ctx(tools):
    tool_list = None if tools is None else [SimpleNamespace(name=n) for n in tools]
    return SimpleNamespace(inputs=SimpleNamespace(tools=tool_list))


def _section_texts(sections):
    parts = []
    for section in sections:
        content = getattr(section, "content", None)
        if isinstance(content, dict):
            parts.extend(str(v) for v in content.values())
        elif content is not None:
            parts.append(str(content))
    return "\n".join(parts)


def test_known_empty_tool_face_does_not_inject_team_clauses():
    rail, sections = _make_rail_with_builder()
    rail._ensure_tool_call_goal_prompt(_make_ctx([]))
    text = _section_texts(sections)
    assert "spawn_teammate" not in text
    assert "send_message" not in text
    assert "build_team" not in text


def test_filtered_face_without_team_tools_does_not_inject_team_clauses():
    rail, sections = _make_rail_with_builder()
    rail._ensure_tool_call_goal_prompt(_make_ctx(["bash"]))
    text = _section_texts(sections)
    assert "spawn_teammate" not in text
    assert "send_message" not in text
    assert "build_team" not in text


def test_visible_team_tools_inject_team_clauses():
    rail, sections = _make_rail_with_builder()
    rail._ensure_tool_call_goal_prompt(_make_ctx(["spawn_teammate", "bash"]))
    text = _section_texts(sections)
    assert "spawn_teammate" in text


def test_unknown_tool_face_fallback_names_only_spawn_teammate():
    rail, sections = _make_rail_with_builder()
    rail._ensure_tool_call_goal_prompt(_make_ctx(None))
    text = _section_texts(sections)
    assert "spawn_teammate" in text
    # 保守回退不注入未注册名：spawn_member 在两仓均无注册（团队模式真名为
    # spawn_teammate），工具面未知时也不点名它，与去幽灵目标一致。
    assert "spawn_member" not in text


# ---------------------------------------------------------------------------
# rail 注册序契约：ProgressiveToolRail 须先于 StreamEventRail 执行，否则
# _ensure_tool_call_goal_prompt 门控读到过滤前全量集、团队场景注入幽灵
# 工具引导。契约在 deep adapter 装配期由 _validate_call_goal_rail_contract
# 显式校验（错序 RuntimeError fail fast），以下用例锁校验器自身行为。
# 裸实例用 object.__new__：priority 是类属性，progressive_tool_rail.py 的
# 类注释明确支持测试用该用法。
# ---------------------------------------------------------------------------


def _bare_rail(cls, priority=None):
    rail = object.__new__(cls)
    if priority is not None:
        rail.priority = priority
    return rail


def _validate(rails):
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
        _validate_call_goal_rail_contract,
    )

    _validate_call_goal_rail_contract(rails)


def _progressive_and_stream_rails():
    from jiuwenswarm.agents.harness.common.rails.progressive_tool_rail import (
        ProgressiveToolRail,
    )
    from jiuwenswarm.agents.harness.common.rails.stream_event_rail import (
        JiuSwarmStreamEventRail,
    )

    return (
        _bare_rail(ProgressiveToolRail),
        _bare_rail(JiuSwarmStreamEventRail),
    )


def test_rail_contract_passes_when_progressive_registered_first():
    progressive, stream = _progressive_and_stream_rails()
    _validate([progressive, stream])


def test_rail_contract_raises_when_stream_registered_first():
    progressive, stream = _progressive_and_stream_rails()
    with pytest.raises(RuntimeError):
        _validate([stream, progressive])


def test_rail_contract_raises_when_stream_priority_bumps_to_81():
    # stream priority 抬到 81（与 deepresearch_execution_rail 同级）会先于
    # progressive 执行——门控读到过滤前全量集，契约同样拒绝。
    progressive, stream = _progressive_and_stream_rails()
    stream.priority = 81
    with pytest.raises(RuntimeError):
        _validate([progressive, stream])


def test_rail_contract_noop_when_one_side_missing():
    progressive, stream = _progressive_and_stream_rails()
    # 单侧缺席（如 progressive 构建失败被跳过）无从谈错序，放行不报错。
    _validate([progressive])
    _validate([stream])
    _validate([])


# ---------------------------------------------------------------------------
# 校验调用归属：_validate_call_goal_rail_contract 挂在 deep._build_agent_rails
# 末尾，不进共用的 _instantiate_rails——code 适配器重写 _build_agent_rails
# 自建 rail_infos（_stream_event_rail 固定前段注册、_progressive_tool_rail 仅
# normal/plan 末尾追加），注册序与 deep 契约相反；但 code 模式工具面无团队工具
# （spawn_teammate / build_team 仅团队装配注册），门控 team_tools_present 恒
# False、不受 progressive 执行序影响，不得被校验误伤——否则 code normal/plan
# 装配直接 RuntimeError（评审 2026-11-30 Must Fix 回归锁）。
# ---------------------------------------------------------------------------


def test_rail_contract_skipped_by_code_adapter_build(monkeypatch):
    """code 链路装配不得触发契约校验（其注册序与 deep 契约相反，属豁免设计）。"""
    from jiuwenswarm.server.runtime.agent_adapter import interface_code as _code_mod
    from jiuwenswarm.server.runtime.agent_adapter import interface_deep as _deep_mod

    calls: list = []
    monkeypatch.setattr(
        _deep_mod, "_validate_call_goal_rail_contract", lambda rails: calls.append(rails)
    )
    adapter = _code_mod.JiuwenSwarmCodeAdapter()
    object.__setattr__(
        adapter, "_instantiate_rails", lambda rail_infos, config_base: list(rail_infos)
    )
    adapter._build_agent_rails({}, {}, mode="code", sub_mode="normal")
    assert calls == []


def test_rail_contract_enforced_by_deep_adapter_build(monkeypatch):
    """deep 链路装配在 _build_agent_rails 末尾必须过一次契约校验（保护不丢）。"""
    from jiuwenswarm.server.runtime.agent_adapter import interface_deep as _deep_mod

    calls: list = []
    monkeypatch.setattr(
        _deep_mod, "_validate_call_goal_rail_contract", lambda rails: calls.append(rails)
    )
    adapter = object.__new__(_deep_mod.JiuWenSwarmDeepAdapter)
    adapter._model = None
    adapter._config_cache = {}
    adapter._filesystem_rail_enabled_for_profile = lambda: False
    adapter._skill_include_tools_for_profile = lambda: True
    adapter._task_execution_rail_enabled = lambda: False
    object.__setattr__(
        adapter, "_instantiate_rails", lambda rail_infos, config_base: list(rail_infos)
    )
    adapter._build_agent_rails({}, {})
    assert len(calls) == 1


def test_rail_contract_call_site_not_in_shared_instantiate():
    """校验调用不得回到共用的 _instantiate_rails——code 适配器以
    self._instantiate_rails 装配自建 rail_infos，校验一旦挪回共用层，
    code normal/plan（stream 前段、progressive 末尾追加）装配即被误伤，
    且 code 适配器测试普遍桩掉 _instantiate_rails，CI 未必能拦住。"""
    import inspect

    from jiuwenswarm.server.runtime.agent_adapter import interface_deep as _deep_mod

    instantiate_src = inspect.getsource(
        _deep_mod.JiuWenSwarmDeepAdapter._instantiate_rails
    )
    build_src = inspect.getsource(_deep_mod.JiuWenSwarmDeepAdapter._build_agent_rails)
    assert "_validate_call_goal_rail_contract" not in instantiate_src
    assert "_validate_call_goal_rail_contract" in build_src
