"""JiuSwarmStreamEventRail._ensure_tool_call_goal_prompt 门控回归。

对应 bugfix 留档 B_10：call_goal 团队条款必须按「该轮送入 LLM 的可见工具集」
门控——ProgressiveToolRail 过滤后为空时不得注入团队条款（幽灵引导：引导模型
调用不可见的 spawn_teammate / send_message / build_team），工具面未知
（ctx / inputs.tools 读不到）时保守注入维持旧行为。
"""

from types import SimpleNamespace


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


def test_unknown_tool_face_keeps_legacy_conservative_injection():
    rail, sections = _make_rail_with_builder()
    rail._ensure_tool_call_goal_prompt(_make_ctx(None))
    text = _section_texts(sections)
    assert "spawn_teammate" in text
