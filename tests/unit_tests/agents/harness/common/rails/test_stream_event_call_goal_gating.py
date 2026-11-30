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
