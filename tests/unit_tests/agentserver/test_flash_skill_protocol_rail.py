# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""FlashSkillProtocolRail 单元测试。

覆盖（对齐 rail 的守卫改写语义）：
1. ``_rewrite_todo_names`` 纯函数：
   - ``todo_modify(action="update", …)`` 示例 → ``todo(action="modify", modify_action="update", …)``；
   - 裸 ``todo_modify`` / ``todo_create`` → ``todo(action="modify"/"create")``；
   - 无旧工具名 → 返回 None（守卫未命中）。
2. ``before_model_call``：
   - 命中即改写并保留 priority / category / 段名；
   - 同时改写 ``skill_execution_rules``（730，接管路径）与 ``skill_protocol``（回退路径）；
   - 守卫未命中（无旧工具名）→ 保留原段、不重注入；
   - 源段缺失 → no-op；
   - 非 dict content → no-op。
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from jiuwenswarm.agents.harness.common.rails.skill_protocol_prompt_rail import (
    _build_skill_protocol_section_text,
)
from jiuwenswarm.agents.harness.flash.prompt.content.skill_protocol import (
    _BATCH_UPDATE_LINE,
    _fix_todo_status_discipline,
    _rewrite_todo_names,
)
from jiuwenswarm.agents.harness.flash.prompt.registry import (
    PromptRenderContext,
    _render_skill_protocol,
)
from jiuwenswarm.agents.harness.flash.rails.flash_skill_protocol_rail import (
    FlashSkillProtocolRail,
)


class _FakeBuilder:
    """add_section 按名覆盖，get_section 按名取，get_all_sections 返回段列表。"""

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


# ── 1. _rewrite_todo_names 纯函数 ─────────────────────────────────
def test_rewrite_example_modify_update() -> None:
    text = '调用 todo_modify(action="update", task_id=..., status="done") 更新'
    out = _rewrite_todo_names(text)
    assert out == '调用 todo(action="modify", modify_action="update", task_id=..., status="done") 更新'


def test_rewrite_bare_modify_and_create() -> None:
    text = "先 todo_create 建条目，再 todo_modify 改它"
    out = _rewrite_todo_names(text)
    assert out == '先 todo(action="create") 建条目，再 todo(action="modify") 改它'


def test_rewrite_guard_miss_returns_none() -> None:
    assert _rewrite_todo_names("这里没有旧工具名，只有 todo(action=…)") is None


def test_rewrite_preserves_unrelated_text() -> None:
    text = "技能加载走 skill_tool；todo_create 后按 SKILL.md 执行。"
    out = _rewrite_todo_names(text)
    assert "skill_tool" in out
    assert "todo(action=\"create\")" in out
    assert "todo_create" not in out


# ── 2. before_model_call 改写 + 保留 priority ─────────────────────
@pytest.mark.asyncio
async def test_before_model_call_rewrites_and_preserves_priority() -> None:
    agent = _FakeAgent([
        _sec("skill_protocol", 45, {"cn": "先 todo_create，再 todo_modify(action=\"update\", id=1)"}),
    ])
    rail = FlashSkillProtocolRail()
    rail.init(agent)
    await rail.before_model_call(SimpleNamespace(agent=agent))

    section = agent.system_prompt_builder.get_section("skill_protocol")
    assert section.priority == 45
    assert section.category == "cat-x"
    assert section.content["cn"] == '先 todo(action="create")，再 todo(action="modify", modify_action="update", id=1)'


@pytest.mark.asyncio
async def test_before_model_call_rewrites_only_skill_protocol() -> None:
    """730 段（skill_execution_rules）不改写（归 FlashSkillRail），只改 skill_protocol。"""
    agent = _FakeAgent([
        _sec("skill_execution_rules", 730, {"cn": "先 todo_create"}),
        _sec("skill_protocol", 45, {"cn": "再 todo_modify"}),
    ])
    rail = FlashSkillProtocolRail()
    rail.init(agent)
    await rail.before_model_call(SimpleNamespace(agent=agent))

    exec_sec = agent.system_prompt_builder.get_section("skill_execution_rules")
    proto_sec = agent.system_prompt_builder.get_section("skill_protocol")
    assert exec_sec.content["cn"] == '先 todo_create'  # 730 不改写（归 FlashSkillRail）
    assert proto_sec.content["cn"] == '再 todo(action="modify")'


@pytest.mark.asyncio
async def test_before_model_call_guard_miss_keeps_original() -> None:
    original = {"cn": "全新文案，没有旧工具名"}
    agent = _FakeAgent([_sec("skill_protocol", 45, original)])
    rail = FlashSkillProtocolRail()
    rail.init(agent)
    await rail.before_model_call(SimpleNamespace(agent=agent))

    # 未改写：content 仍指向原 dict，且未重注入（段列表仍只有一段，且是原对象）。
    section = agent.system_prompt_builder.get_section("skill_protocol")
    assert section.content is original
    assert len(agent.system_prompt_builder.get_all_sections()) == 1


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


# ── 3. todo 禁用时删掉「必须使用 todo」整条（评审 #2） ─────────────────────
def test_strip_todo_rules_removes_mandatory_todo() -> None:
    """flash 本地 _strip_todo_rules 去掉 todo 强制规则（评审 #2）。"""
    from jiuwenswarm.agents.harness.common.rails.skill_protocol_prompt_rail import (
        _build_skill_protocol_section_text,
    )
    from jiuwenswarm.agents.harness.flash.prompt.content.skill_protocol import (
        _strip_todo_rules,
    )

    cn = _strip_todo_rules(_build_skill_protocol_section_text("cn"), "cn")
    en = _strip_todo_rules(_build_skill_protocol_section_text("en"), "en")
    assert "必须使用 todo" not in cn
    assert "todo_create" not in cn and "todo_modify" not in cn
    assert "Use todo (mandatory)" not in en
    assert "todo_create" not in en and "todo_modify" not in en
    # 未剥离时保留规则 2。
    assert "必须使用 todo" in _build_skill_protocol_section_text("cn")
    assert "Use todo (mandatory)" in _build_skill_protocol_section_text("en")


def test_strip_todo_rules_neutralizes_rule9_in_hardcoded_730() -> None:
    """规则 9 中和：硬编码 730 正文用终态拼写 todo(action="modify")，禁用时须一并中和。

    回归背景：730 改为硬编码终态正文后，旧锚点（todo_modify）无法命中终态拼写，
    导致规则 9 残留「先用 todo(action="modify") 把所有 in_progress/pending 项标为
    cancelled」。本测试对硬编码正文直接调 _strip_todo_rules，覆盖 CN/EN 两侧。
    """
    from jiuwenswarm.agents.harness.flash.prompt.content.skill_protocol import (
        _strip_todo_rules,
    )
    from jiuwenswarm.agents.harness.flash.rails.flash_skill_rail import (
        _EXECUTION_RULES_CN,
        _EXECUTION_RULES_EN,
    )

    cn = _strip_todo_rules(_EXECUTION_RULES_CN, "cn")
    en = _strip_todo_rules(_EXECUTION_RULES_EN, "en")

    # 规则 2 删除 + 中性句注入。
    assert "必须使用 todo" not in cn
    assert "无需维护 todo" in cn
    assert "Use todo (mandatory)" not in en
    assert "No todo needed" in en
    # 规则 9 的 todo 指导被中和：不再指示调用 todo 标 cancelled。
    assert "标为 `cancelled`" not in cn
    assert "todo(action=" not in cn
    assert "`cancelled` via `todo(action=" not in en
    assert "todo(action=" not in en
    # 中性替代句存在。
    assert "直接回应新请求" in cn
    assert "respond to the new request directly" in en


def test_730_tracks_shared_key_rules_drift() -> None:
    """730 硬编码与 shared skill_protocol 脱钩后的漂移告警：关键规则锚点须两边一致。

    上游（shared）更新规则（如 PR 11000 消歧）不会自动传导到 flash 730 硬编码正文；
    本用例锁定几条稳定锚点（不依赖 todo_modify / todo(action=…) 拼写差异），任一侧
    改动即红，提示人工同步。
    """
    from jiuwenswarm.agents.harness.common.rails.skill_protocol_prompt_rail import (
        _build_skill_protocol_section_text,
    )
    from jiuwenswarm.agents.harness.flash.rails.flash_skill_rail import (
        _EXECUTION_RULES_CN,
    )

    shared_cn = _build_skill_protocol_section_text("cn")
    anchors = (
        "禁止跳过、合并或重排步骤",          # 规则 3 严格顺序
        "按用户**原话**判定意图",            # 规则 9 用户打断
        "继续当前技能流程",                  # 规则 9 继续判定
        "禁止自行决定跳过该步骤或后续步骤",   # 规则 7 错误处理
    )
    for anchor in anchors:
        assert anchor in shared_cn, f"shared skill_protocol 缺失锚点: {anchor}"
        assert anchor in _EXECUTION_RULES_CN, f"flash 730 缺失锚点: {anchor}"


@pytest.mark.asyncio
async def test_before_model_call_strips_todo_rules_when_disabled() -> None:
    """disabled_tools_provider 报告 todo 被禁时，整段删掉 todo 规则而非只改工具名。"""
    from jiuwenswarm.agents.harness.common.rails.skill_protocol_prompt_rail import (
        _build_skill_protocol_section_text,
    )

    content = _build_skill_protocol_section_text("cn")  # 完整正文（含规则 2）
    agent = _FakeAgent([_sec("skill_protocol", 45, {"cn": content})])
    rail = FlashSkillProtocolRail(disabled_tools_provider=lambda: ["todo"])
    rail.init(agent)
    await rail.before_model_call(SimpleNamespace(agent=agent))

    section = agent.system_prompt_builder.get_section("skill_protocol")
    assert "必须使用 todo" not in section.content["cn"]
    assert "todo_create" not in section.content["cn"]
    assert "todo_modify" not in section.content["cn"]
    assert "3. **严格顺序**" in section.content["cn"]


# ── 4. todo 状态纪律消歧（冲突清单 4/5，PR 11000）─────────────────────────────
def _protocol_text(language: str) -> str:
    return _build_skill_protocol_section_text(language)


def test_fix_discipline_removes_batch_update_line() -> None:
    """4：删掉「可批量统一更新」——与 430「立即更新、不积攒」及工具描述对齐。"""
    cn, cn_complete = _fix_todo_status_discipline(_protocol_text("cn"), "cn")
    en, en_complete = _fix_todo_status_discipline(_protocol_text("en"), "en")

    assert cn_complete and en_complete
    assert "统一批量更新" not in cn
    assert "back-to-back and update statuses" not in en
    # 其余状态纪律保留。
    assert "判定粒度" in cn
    assert "Judge each step on its own" in en


def test_fix_discipline_expands_sole_round_exception() -> None:
    """5：例外清单补「放弃/跳过/取消且本轮无可搭便车工作工具」。"""
    cn, _ = _fix_todo_status_discipline(_protocol_text("cn"), "cn")
    en, _ = _fix_todo_status_discipline(_protocol_text("en"), "en")

    assert "唯一例外" not in cn
    assert "放弃、跳过或取消任务" in cn
    assert "状态正确性优先" in cn
    assert "纯文本最终回复的前一轮" in cn
    assert "第 9 条的用户打断" in cn

    assert "The ONLY exception" not in en
    assert "abandoning, skipping or cancelling work" in en
    assert "the turn immediately before the plain-text final reply" in en


def test_fix_discipline_best_effort_on_missing_anchors() -> None:
    """锚点缺失时原样返回、不阻断后续工具名改写。"""
    text = "先 todo_create，再 todo_modify 改它"
    fixed, complete = _fix_todo_status_discipline(text, "cn")
    assert fixed == text
    assert complete is False


# ── 4b. 打卡纪律收紧（B_15：开始执行显式置 in_progress + 批量空窗禁止）──────
def test_base_protocol_requires_explicit_in_progress() -> None:
    """底座：开始执行某项任务的当轮必须显式置 in_progress，不再依赖自动推进。"""
    cn = _protocol_text("cn")
    en = _protocol_text("en")

    assert "显式置为 in_progress" in cn
    assert "不得依赖系统自动推进" in cn
    assert "禁止出现没有任何 in_progress 项的空窗" in cn
    assert "系统会在工作工具被调用时自动将 pending 推进为 in_progress" not in cn

    assert "explicitly set it to `in_progress`" in en
    assert "never rely on automatic advancement" in en
    assert "never leave a window where no item is `in_progress`" in en


def test_correct_example_carries_next_in_progress() -> None:
    """「✅ 正确」示例必须与严格规则一致：同轮 todo_modify 同时带下一项 in_progress。"""
    for text in (_protocol_text("cn"), _protocol_text("en")):
        example_lines = [ln for ln in text.splitlines() if "✅" in ln and "todo_modify" in ln]
        assert example_lines, "找不到 ✅ todo_modify 示例行"
        assert all('"status":"in_progress"' in ln for ln in example_lines)


def test_fix_discipline_removes_restricted_batch_line() -> None:
    """flash 消歧仍整体删除收紧后的批量句；显式 in_progress 纪律保留不删。"""
    cn, cn_complete = _fix_todo_status_discipline(_protocol_text("cn"), "cn")
    en, en_complete = _fix_todo_status_discipline(_protocol_text("en"), "en")

    assert cn_complete and en_complete
    assert "批量更新仅限补标已完成项" not in cn
    assert "Batched updates may only backfill" not in en
    assert "显式置为 in_progress" in cn
    assert "explicitly set it to `in_progress`" in en


# ── 5. CR-11000-02：改写守卫未命中时保留消歧结果 ─────────────────────────
def test_render_skill_protocol_keeps_disambiguation_on_rewrite_guard_miss() -> None:
    """改写守卫未命中（消歧后无旧 todo 名）时仍保留消歧结果（elif fixed_text != source）。"""
    source = _BATCH_UPDATE_LINE["cn"] + "其它执行纪律不涉及 todo 工具名。\n"
    ctx = PromptRenderContext(lang="cn", todo_disabled=False, source_texts={"skill_protocol": source})
    sections = _render_skill_protocol(ctx)
    assert sections, "消歧有改动时应保留结果，不应整体回退"
    text = next(iter(sections[0].content.values()))
    assert "统一批量更新" not in text
    assert "todo_modify" not in text
    assert "其它执行纪律不涉及 todo 工具名" in text


@pytest.mark.asyncio
async def test_warns_once_on_discipline_anchor_miss(monkeypatch) -> None:
    """P3b：消歧锚点失配时打一次 warning，第二次不打。"""
    import jiuwenswarm.agents.harness.flash.rails.flash_skill_protocol_rail as mod

    calls = []
    monkeypatch.setattr(mod.logger, "warning", lambda *a, **k: calls.append(a[0] if a else ""))
    agent = _FakeAgent([_sec("skill_protocol", 45, {"cn": "先 todo_create，再 todo_modify 改它"})])
    rail = FlashSkillProtocolRail()
    rail.init(agent)
    await rail.before_model_call(SimpleNamespace(agent=agent))
    await rail.before_model_call(SimpleNamespace(agent=agent))
    assert sum("todo 消歧锚点缺失" in c for c in calls) == 1


# ── 6. 规则 1 声明带序号（S_05 N22 步骤声明守卫的输入格式）──────────────────
def test_rule1_declares_indexed_format_with_no_todo_fallback() -> None:
    """有 todo 列表时声明带序号，无列表时保留原格式；中英一致。"""
    cn = _protocol_text("cn")
    en = _protocol_text("en")

    assert "`[当前步骤: <序号> <步骤名称>]`" in cn
    assert "`[当前步骤: <步骤名称>]`" in cn
    assert "`[Current Step: <index> <step name>]`" in en
    assert "`[Current Step: <step name>]`" in en


def test_flash_execution_rules_keep_indexed_declaration() -> None:
    """flash 730 段硬编码正文，规则 1 的序号声明格式已并入。"""
    from jiuwenswarm.agents.harness.flash.rails.flash_skill_rail import (
        _EXECUTION_RULES_CN,
    )

    assert "`[当前步骤: <序号> <步骤名称>]`" in _EXECUTION_RULES_CN
