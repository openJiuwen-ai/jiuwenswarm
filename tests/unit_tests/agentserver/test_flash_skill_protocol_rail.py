# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""FlashSkillProtocolRail 单元测试（终态化后：45 段 fallback 用 flash 自有正文）。

锁定：
1. ``_strip_todo_rules`` 在终态化正文（content.skill）上删「必须使用 todo」整条 +
   规则 9 引用改中性；锚点缺失返回 None；
2. ``_render_skill_protocol`` 产出 ``_LOADING_* + _EXECUTION_RULES_*``（不再依赖 deep 源文）；
   todo 禁用时对执行规范做 strip；无源文时返回空；
3. ``before_model_call`` 用 flash 自有正文替换 ``skill_protocol`` 段，保留 priority/category。
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from jiuwenswarm.agents.harness.flash.prompt.content.skill import (
    _EXECUTION_RULES_CN,
    _EXECUTION_RULES_EN,
    _LOADING_CN,
    _LOADING_EN,
)
from jiuwenswarm.agents.harness.flash.prompt.content.skill_protocol import (
    _REFERENCE_ON_DEMAND_CN,
    _REFERENCE_ON_DEMAND_EN,
    _strip_todo_rules,
)
from jiuwenswarm.agents.harness.flash.prompt.registry import (
    PromptRenderContext,
    _render_skill_protocol,
)
from jiuwenswarm.agents.harness.flash.rails.flash_skill_protocol_rail import (
    FlashSkillProtocolRail,
)


class _FakeBuilder:
    def __init__(self) -> None:
        self.sections: list = []

    def add_section(self, section) -> None:
        self.sections = [s for s in self.sections if s.name != section.name]
        self.sections.append(section)

    def get_section(self, name):
        for s in self.sections:
            if s.name == name:
                return s
        return None

    def get_all_sections(self) -> list:
        return list(self.sections)


class _FakeAgent:
    def __init__(self, sections=None) -> None:
        self.system_prompt_builder = _FakeBuilder()
        for s in sections or []:
            self.system_prompt_builder.add_section(s)


def _sec(name, priority, content) -> SimpleNamespace:
    return SimpleNamespace(name=name, content=content, priority=priority, category="cat-x")


# ── 1. _strip_todo_rules 在终态化正文上 ─────────────────────────────
def test_strip_todo_rules_removes_mandatory_todo() -> None:
    cn = _strip_todo_rules(_EXECUTION_RULES_CN, "cn")
    en = _strip_todo_rules(_EXECUTION_RULES_EN, "en")
    assert "必须使用 todo" not in cn
    assert "无需维护 todo" in cn
    assert "3. **严格顺序**" in cn
    assert "Use todo (mandatory)" not in en
    assert "No todo needed" in en


def test_strip_todo_rules_neutralizes_rule9_reference() -> None:
    cn = _strip_todo_rules(_EXECUTION_RULES_CN, "cn")
    assert "先用 `todo(action=\"modify\")` 把所有" not in cn
    assert "直接回应新请求" in cn
    assert "不要沿用旧任务步骤" in cn


def test_strip_todo_rules_guard_miss_returns_none() -> None:
    assert _strip_todo_rules("只有一段正文", "cn") is None
    assert _strip_todo_rules("", "cn") is None


# ── 2. 终态化正文无旧 todo 名（bake 到位）────────────────────────────
def test_baked_execution_rules_have_no_legacy_todo_names() -> None:
    assert "todo_create" not in _EXECUTION_RULES_CN
    assert "todo_modify" not in _EXECUTION_RULES_CN
    assert "todo(action=" in _EXECUTION_RULES_CN
    assert "todo_create" not in _EXECUTION_RULES_EN
    assert "todo_modify" not in _EXECUTION_RULES_EN
    assert "todo(action=" in _EXECUTION_RULES_EN


# ── 3. _render_skill_protocol（45 段 fallback 用 flash 自有正文）────
def _ctx(todo_disabled: bool) -> PromptRenderContext:
    return PromptRenderContext(
        lang="cn",
        todo_disabled=todo_disabled,
        source_texts={"skill_protocol": "任意源文（终态化后不再使用）"},
    )


def test_render_skill_protocol_uses_baked_content() -> None:
    sections = _render_skill_protocol(_ctx(False))
    assert len(sections) == 1
    assert sections[0].name == "skill_protocol"
    text = next(iter(sections[0].content.values()))
    assert text == _LOADING_CN + "\n\n" + _EXECUTION_RULES_CN + _REFERENCE_ON_DEMAND_CN


def test_render_skill_protocol_no_source_returns_empty() -> None:
    ctx = PromptRenderContext(lang="cn", todo_disabled=False, source_texts={})
    assert _render_skill_protocol(ctx) == ()


def test_render_skill_protocol_strips_when_todo_disabled() -> None:
    sections = _render_skill_protocol(_ctx(True))
    text = next(iter(sections[0].content.values()))
    assert text.startswith(_LOADING_CN)
    assert "必须使用 todo" not in text
    assert "无需维护 todo" in text


def test_render_skill_protocol_en() -> None:
    ctx = PromptRenderContext(lang="en", todo_disabled=False, source_texts={"skill_protocol": "src"})
    sections = _render_skill_protocol(ctx)
    text = next(iter(sections[0].content.values()))
    assert text == _LOADING_EN + "\n\n" + _EXECUTION_RULES_EN + _REFERENCE_ON_DEMAND_EN


# ── 4. before_model_call 用 flash 自有正文替换 skill_protocol 段 ──────
@pytest.mark.asyncio
async def test_before_model_call_replaces_with_baked_content() -> None:
    agent = _FakeAgent([_sec("skill_protocol", 45, {"cn": "旧源文 todo_create"})])
    rail = FlashSkillProtocolRail()
    rail.init(agent)
    await rail.before_model_call(SimpleNamespace(agent=agent))

    section = agent.system_prompt_builder.get_section("skill_protocol")
    assert section.priority == 45
    assert section.category == "cat-x"
    assert section.content["cn"] == _LOADING_CN + "\n\n" + _EXECUTION_RULES_CN + _REFERENCE_ON_DEMAND_CN


@pytest.mark.asyncio
async def test_before_model_call_strips_todo_when_disabled() -> None:
    agent = _FakeAgent([_sec("skill_protocol", 45, {"cn": "旧源文"})])
    rail = FlashSkillProtocolRail(disabled_tools_provider=lambda: ["todo"])
    rail.init(agent)
    await rail.before_model_call(SimpleNamespace(agent=agent))

    section = agent.system_prompt_builder.get_section("skill_protocol")
    assert "必须使用 todo" not in section.content["cn"]
    assert "无需维护 todo" in section.content["cn"]


@pytest.mark.asyncio
async def test_before_model_call_missing_section_noop() -> None:
    agent = _FakeAgent([])
    rail = FlashSkillProtocolRail()
    rail.init(agent)
    await rail.before_model_call(SimpleNamespace(agent=agent))
    assert agent.system_prompt_builder.get_all_sections() == []


@pytest.mark.asyncio
async def test_before_model_call_non_dict_content_noop() -> None:
    agent = _FakeAgent([_sec("skill_protocol", 45, "not-a-dict")])
    rail = FlashSkillProtocolRail()
    rail.init(agent)
    await rail.before_model_call(SimpleNamespace(agent=agent))
    section = agent.system_prompt_builder.get_section("skill_protocol")
    assert section.content == "not-a-dict"
