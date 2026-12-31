# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""FlashSkillRail 单元测试。

重点覆盖本轮的接管语义修正：原生 ``skills`` 段在无技能命中时提示「用 read_file
读 SKILL.md」，与 skill_protocol「禁止 read_file、只走 skill_tool」直接冲突；故无论
manifest 是否可用，FlashSkillRail 都要撤下原生段并注入 700–740 常驻规则段（730 执行
规范、740 清单）。740 清单优先 manifest 的 default_enabled 条目，缺失/解析失败时
回退到 fallback 已加载技能，并把 manifest 未覆盖的本地技能合并（评审 #3）。
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from jiuwenswarm.agents.harness.flash.rails.flash_skill_rail import (
    FlashSkillRail,
    _catalog_excerpt,
    _load_enabled_skills,
)


class _FakeBuilder:
    """按名覆盖存储段，记录 remove_section 调用。"""

    def __init__(self, language: str = "cn") -> None:
        self.language = language
        self.sections: dict[str, object] = {}
        self.removed: list[str] = []

    def add_section(self, section) -> None:
        self.sections[section.name] = section

    def remove_section(self, name: str) -> None:
        self.removed.append(name)
        self.sections.pop(name, None)

    def get_section(self, name: str):
        return self.sections.get(name)


class _FakeAgent:
    def __init__(self, builder: _FakeBuilder) -> None:
        self.system_prompt_builder = builder


def _priorities(builder: _FakeBuilder) -> dict[str, int]:
    return {name: s.priority for name, s in builder.sections.items()}


@pytest.mark.asyncio
async def test_manifest_missing_still_injects_rules_and_empty_catalog(tmp_path) -> None:
    """manifest 缺失时仍撤下原生 skills、注入 700–740（740 为空清单提示），不回退原生段。"""
    builder = _FakeBuilder("cn")
    agent = _FakeAgent(builder)
    rail = FlashSkillRail(manifest_path=tmp_path / "nope" / "manifest.yaml")
    rail.init(agent)
    await rail.before_model_call(SimpleNamespace(agent=agent))

    # 原生 skills 段被撤下。
    assert "skills" in builder.removed
    assert "skills" not in builder.sections

    # 五个常驻规则段按 700/710/720/730/740 注入（730 执行规范、740 清单）。
    assert _priorities(builder) == {
        "skill_overview": 700,
        "skill_selection_policy": 710,
        "skill_loading": 720,
        "skill_execution_rules": 730,
        "skill_catalog": 740,
    }
    catalog = builder.sections["skill_catalog"].content["cn"]
    assert "manifest.yaml 缺失" in catalog


@pytest.mark.asyncio
@pytest.mark.parametrize("language", ["cn", "en"])
async def test_todo_disabled_neutralizes_rule2_and_rule9_in_730(tmp_path, language) -> None:
    """todo 禁用时，730 硬编码段注入前经 _strip_todo_rules 删规则 2 并中和规则 9 的 todo 指引。"""
    builder = _FakeBuilder(language)
    agent = _FakeAgent(builder)
    rail = FlashSkillRail(
        manifest_path=tmp_path / "nope" / "manifest.yaml",
        disabled_tools_provider=lambda: ["todo"],
    )
    rail.init(agent)
    await rail.before_model_call(SimpleNamespace(agent=agent))

    content = builder.sections["skill_execution_rules"].content[language]
    if language == "cn":
        assert "必须使用 todo" not in content          # 规则 2 删除
        assert "无需维护 todo" in content              # 规则 2 中性替代
        assert "todo(action=" not in content           # 规则 9 的 todo 指引被中和
        assert "直接回应新请求" in content             # 规则 9 中性替代
    else:
        assert "Use todo (mandatory)" not in content
        assert "No todo needed" in content
        assert "todo(action=" not in content
        assert "respond to the new request directly" in content


@pytest.mark.asyncio
async def test_manifest_present_catalog_lists_enabled_skills(tmp_path) -> None:
    """manifest 可用时 740 清单列出 default_enabled 技能名，且仍撤下原生段。"""
    manifest = tmp_path / "manifest.yaml"
    manifest.write_text(
        "skills:\n"
        "  xlsx-craft:\n"
        "    default_enabled: true\n"
        "    description: Excel 制作\n"
        "  ppt-turbo:\n"
        "    default_enabled: false\n"
        "    description: 不启用\n",
        encoding="utf-8",
    )
    builder = _FakeBuilder("cn")
    agent = _FakeAgent(builder)
    rail = FlashSkillRail(manifest_path=manifest)
    rail.init(agent)
    await rail.before_model_call(SimpleNamespace(agent=agent))

    assert "skills" in builder.removed
    catalog = builder.sections["skill_catalog"].content["cn"]
    assert "xlsx-craft" in catalog
    assert "ppt-turbo" not in catalog


@pytest.mark.asyncio
async def test_skill_sections_use_h1_heading(tmp_path) -> None:
    """700–740 五段都是独立顶层段，段顶标题须用 H1（# ），与其余 flash 段一致。"""
    manifest = tmp_path / "manifest.yaml"
    manifest.write_text(
        "skills:\n"
        "  xlsx-craft:\n"
        "    default_enabled: true\n"
        "    description: Excel 制作\n",
        encoding="utf-8",
    )
    builder = _FakeBuilder("cn")
    agent = _FakeAgent(builder)
    rail = FlashSkillRail(manifest_path=manifest)
    rail.init(agent)
    await rail.before_model_call(SimpleNamespace(agent=agent))

    assert builder.sections["skill_overview"].content["cn"].startswith("# 技能总则\n")
    assert builder.sections["skill_loading"].content["cn"].startswith("# 技能加载\n")
    assert builder.sections["skill_selection_policy"].content["cn"].startswith("# 技能选择\n")
    assert builder.sections["skill_execution_rules"].content["cn"].startswith("# 技能执行规范\n")
    assert builder.sections["skill_catalog"].content["cn"].startswith("# 技能清单\n")


@pytest.mark.asyncio
async def test_730_execution_rules_rewrite_todo_tool_names(tmp_path) -> None:
    """730 段改写旧 todo 工具名 + 落地消歧（F1）：批量更新句删除、放弃例外展开。"""
    manifest = tmp_path / "manifest.yaml"
    manifest.write_text(
        "skills:\n  xlsx-craft:\n    default_enabled: true\n    description: Excel 制作\n",
        encoding="utf-8",
    )
    builder = _FakeBuilder("cn")
    agent = _FakeAgent(builder)
    rail = FlashSkillRail(manifest_path=manifest)
    rail.init(agent)
    await rail.before_model_call(SimpleNamespace(agent=agent))

    content = builder.sections["skill_execution_rules"].content["cn"]
    assert "todo_create" not in content
    assert "todo_modify" not in content
    assert "todo(action=" in content
    assert "统一批量更新" not in content
    assert "例外与放弃" in content


@pytest.mark.asyncio
async def test_730_execution_rules_strip_todo_when_disabled() -> None:
    """todo 禁用时 730 段删除「必须使用 todo」整条规则。"""
    builder = _FakeBuilder("cn")
    agent = _FakeAgent(builder)
    rail = FlashSkillRail(disabled_tools_provider=lambda: ["todo"])
    rail.init(agent)
    await rail.before_model_call(SimpleNamespace(agent=agent))

    content = builder.sections["skill_execution_rules"].content["cn"]
    assert "必须使用 todo" not in content
    assert "无需维护 todo" in content
    assert "todo_create" not in content
    assert "todo_modify" not in content
    assert "3. **严格顺序**" in content
    # 规则 9 中和：不再指示调用 todo 标 cancelled。
    assert "标为 `cancelled`" not in content
    assert "todo(action=" not in content
    assert "直接回应新请求" in content


def test_730_acceleration_exception_clarifies_new_deliverable() -> None:
    """P2 回归：730「加速通道例外」明确「另起新交付物仍建 todo」，与 750 的待办更新不再冲突。"""
    from jiuwenswarm.agents.harness.flash.rails.flash_skill_rail import (
        _EXECUTION_RULES_CN,
        _EXECUTION_RULES_EN,
    )

    assert "另起一份新交付物" in _EXECUTION_RULES_CN
    assert "不得沿用旧任务记录" in _EXECUTION_RULES_CN
    assert "already_done" in _EXECUTION_RULES_CN
    assert "new deliverable" in _EXECUTION_RULES_EN
    assert "must not reuse the old task record" in _EXECUTION_RULES_EN
    assert "already_done" in _EXECUTION_RULES_EN


def test_730_and_750_todo_rules_align() -> None:
    """P2 回归：730 与 750 拼装后待办规则不冲突——730 明确新交付物建 todo，750 有待办时更新。"""
    from jiuwenswarm.agents.harness.flash.rails.flash_skill_rail import _EXECUTION_RULES_CN
    from jiuwenswarm.agents.harness.flash.rails.flash_turbo_prompt_rail import FlashTurboPromptRail

    assert "另起一份新交付物" in _EXECUTION_RULES_CN
    assert "already_done" in _EXECUTION_RULES_CN
    turbo = FlashTurboPromptRail()._build_guide_text("cn", ["docx-craft"])
    assert "有待办时" in turbo
    assert "todo" in turbo


def test_load_enabled_skills_returns_none_on_bad_structure(tmp_path) -> None:
    bad = tmp_path / "bad.yaml"
    bad.write_text("skills:\n  - not a dict\n", encoding="utf-8")
    assert _load_enabled_skills(bad) is None


def test_load_enabled_skills_returns_empty_on_no_enabled(tmp_path) -> None:
    empty = tmp_path / "empty.yaml"
    empty.write_text("skills:\n  x:\n    default_enabled: false\n", encoding="utf-8")
    assert _load_enabled_skills(empty) == []


def test_render_catalog_none_emits_note() -> None:
    rail = FlashSkillRail()
    text = rail._render_catalog(None, "cn")
    assert "manifest.yaml 缺失" in text


def test_render_catalog_entries() -> None:
    rail = FlashSkillRail()
    text = rail._render_catalog([("xlsx-craft", "Excel 制作")], "cn")
    assert "xlsx-craft" in text
    assert "Excel 制作" in text


def test_catalog_excerpt_keeps_trigger_and_drops_procedure() -> None:
    """长描述摘录：保留触发词/限制，丢弃加载方式/执行管线与 EN 双语重复。"""
    desc = (
        "【强制·第一步】凡涉及 Excel 表格的任务必须第一步加载本技能。"
        "加载方式（择一）：① skill_tool；② office_claw_load_skill。"
        "加载成功前禁止 read_file 读取源文件、禁止 code/bash 手写 XML。"
        "【触发词】Excel、表格、财务报表、对账、月报、利润表、万元换算等。"
        "产物为表即必须加载，即使未明说 Excel。"
        "【固定财务场景】覆盖财务日报/周报等 10 类场景。"
        "加载后严格按 SKILL.md 环境预检→builder→校验管线→交付执行。"
        " EN: Use for any Excel task."
    )
    excerpt = _catalog_excerpt(desc, 800)
    assert "财务报表" in excerpt
    assert "对账" in excerpt
    assert "月报" in excerpt
    assert "加载方式" not in excerpt
    assert "环境预检" not in excerpt
    assert "EN:" not in excerpt
    assert len(excerpt) <= 800


def test_catalog_excerpt_keeps_restriction_even_with_procedure_words() -> None:
    """限制块（【禁止绕过】）即使提到 builder/校验管线也必须保留，不能当流程句误删。"""
    desc = (
        "【禁止绕过·不得以效率/控制力为由】即使任务复杂，仍必须走本技能的 builder+校验管线交付。"
        "复杂度越高越要用本技能（route→manifest→builder→validation→deliver）。"
        "【触发词】Excel、表格、财务报表。"
        " EN: Use for any Excel task."
    )
    excerpt = _catalog_excerpt(desc, 800)
    assert "禁止绕过" in excerpt
    assert "builder+校验管线" in excerpt  # 限制块内的流程词引用被保留
    assert "Excel" in excerpt  # 触发词保留
    assert "复杂度越高" not in excerpt  # 纯流程句仍丢弃
    assert "EN:" not in excerpt


def test_catalog_excerpt_keeps_short_description_intact() -> None:
    assert _catalog_excerpt("Excel 制作", 800) == "Excel 制作"


def test_catalog_excerpt_empty_returns_empty() -> None:
    assert _catalog_excerpt("", 800) == ""


@pytest.mark.asyncio
async def test_manifest_missing_uses_fallback_skills(tmp_path) -> None:
    """manifest 缺失但有 fallback provider 时，740 列出实际已加载技能（评审 #3）。"""
    builder = _FakeBuilder("cn")
    agent = _FakeAgent(builder)
    rail = FlashSkillRail(
        manifest_path=tmp_path / "nope" / "manifest.yaml",
        fallback_skills_provider=lambda: [("local-skill", "本地技能说明")],
    )
    rail.init(agent)
    await rail.before_model_call(SimpleNamespace(agent=agent))

    catalog = builder.sections["skill_catalog"].content["cn"]
    assert "local-skill" in catalog
    assert "本地技能说明" in catalog
    assert "manifest.yaml 缺失" not in catalog


@pytest.mark.asyncio
async def test_manifest_merges_uncovered_local_skills(tmp_path) -> None:
    """manifest 存在但未覆盖的本地技能合并进目录，避免私有技能消失（评审 #3）。"""
    manifest = tmp_path / "manifest.yaml"
    manifest.write_text(
        "skills:\n"
        "  xlsx-craft:\n"
        "    default_enabled: true\n"
        "    description: Excel 制作\n",
        encoding="utf-8",
    )
    builder = _FakeBuilder("cn")
    agent = _FakeAgent(builder)
    rail = FlashSkillRail(
        manifest_path=manifest,
        fallback_skills_provider=lambda: [
            ("xlsx-craft", "manifest 里也有"),
            ("local-pptx", "本地私有技能"),
        ],
    )
    rail.init(agent)
    await rail.before_model_call(SimpleNamespace(agent=agent))

    catalog = builder.sections["skill_catalog"].content["cn"]
    assert "xlsx-craft" in catalog
    assert "local-pptx" in catalog
    assert "本地私有技能" in catalog


@pytest.mark.asyncio
async def test_disabled_restores_native_skills(tmp_path) -> None:
    """禁用 skill_catalog 后不再撤下原生 skills 段、也不注入 700–740（评审 #1）。"""
    manifest = tmp_path / "manifest.yaml"
    manifest.write_text(
        "skills:\n  xlsx-craft:\n    default_enabled: true\n    description: Excel\n",
        encoding="utf-8",
    )
    builder = _FakeBuilder("cn")
    agent = _FakeAgent(builder)
    rail = FlashSkillRail(
        manifest_path=manifest,
        config_provider=lambda: {"enabled": False},
    )
    rail.init(agent)
    await rail.before_model_call(SimpleNamespace(agent=agent))

    assert "skills" not in builder.removed
    assert builder.sections == {}


@pytest.mark.asyncio
async def test_hot_reload_toggles_catalog(tmp_path) -> None:
    """config_provider 每轮现读：enabled 翻 false 后恢复原生 skills、撤下 700–740。"""
    manifest = tmp_path / "manifest.yaml"
    manifest.write_text(
        "skills:\n  xlsx-craft:\n    default_enabled: true\n    description: Excel\n",
        encoding="utf-8",
    )
    state = {"enabled": True}
    rail = FlashSkillRail(manifest_path=manifest, config_provider=lambda: state)

    builder = _FakeBuilder("cn")
    agent = _FakeAgent(builder)
    rail.init(agent)
    await rail.before_model_call(SimpleNamespace(agent=agent))
    assert "skills" in builder.removed
    assert "skill_catalog" in builder.sections

    # reload 后新 builder + enabled 翻 false：不再删原生段、也不注入 700–740。
    state["enabled"] = False
    builder2 = _FakeBuilder("cn")
    agent2 = _FakeAgent(builder2)
    await rail.before_model_call(SimpleNamespace(agent=agent2))
    assert "skills" not in builder2.removed
    assert builder2.sections == {}


# ── search_skill 可见性门控（评审：按 search_skill 工具实际可见性 react.disabled_tools，
#    而非 flash.skill_selection.enabled）──


def _manifest(tmp_path):
    manifest = tmp_path / "manifest.yaml"
    manifest.write_text(
        "skills:\n  xlsx-craft:\n    default_enabled: true\n    description: Excel\n",
        encoding="utf-8",
    )
    return manifest


@pytest.mark.asyncio
async def test_search_skill_gating_default_hides_guidance(tmp_path) -> None:
    """缺省（无 disabled_tools_provider）→ search_skill 视为不可见，总则不含引导。"""
    builder = _FakeBuilder("cn")
    agent = _FakeAgent(builder)
    rail = FlashSkillRail(manifest_path=_manifest(tmp_path))
    rail.init(agent)
    await rail.before_model_call(SimpleNamespace(agent=agent))

    overview = builder.sections["skill_overview"].content["cn"]
    assert "search_skill" not in overview


@pytest.mark.asyncio
async def test_search_skill_gating_visible_includes_guidance(tmp_path) -> None:
    """search_skill 不在 disabled_tools → 可见，总则含 search_skill 引导。"""
    builder = _FakeBuilder("cn")
    agent = _FakeAgent(builder)
    rail = FlashSkillRail(manifest_path=_manifest(tmp_path), disabled_tools_provider=lambda: [])
    rail.init(agent)
    await rail.before_model_call(SimpleNamespace(agent=agent))

    overview = builder.sections["skill_overview"].content["cn"]
    assert "search_skill" in overview
    assert "暂不可检索" not in overview


@pytest.mark.asyncio
async def test_search_skill_gating_provider_error_falls_back_hidden(tmp_path) -> None:
    """disabled_tools_provider 抛异常 → 回退视为不可见。"""

    def _boom():
        raise RuntimeError("boom")

    builder = _FakeBuilder("cn")
    agent = _FakeAgent(builder)
    rail = FlashSkillRail(manifest_path=_manifest(tmp_path), disabled_tools_provider=_boom)
    rail.init(agent)
    await rail.before_model_call(SimpleNamespace(agent=agent))

    overview = builder.sections["skill_overview"].content["cn"]
    assert "search_skill" not in overview


@pytest.mark.asyncio
async def test_search_skill_gating_hot_reload(tmp_path) -> None:
    """search_skill 可见性每轮现读：翻禁用后总则不再引导。"""
    state = {"disabled": []}
    rail = FlashSkillRail(manifest_path=_manifest(tmp_path), disabled_tools_provider=lambda: state["disabled"])

    b1 = _FakeBuilder("cn")
    a1 = _FakeAgent(b1)
    rail.init(a1)
    await rail.before_model_call(SimpleNamespace(agent=a1))
    assert "search_skill" in b1.sections["skill_overview"].content["cn"]

    state["disabled"] = ["search_skill"]
    b2 = _FakeBuilder("cn")
    a2 = _FakeAgent(b2)
    await rail.before_model_call(SimpleNamespace(agent=a2))
    assert "search_skill" not in b2.sections["skill_overview"].content["cn"]


def test_render_catalog_hidden_tail_respects_gate() -> None:
    """截断尾注：search_skill 可见时提示检索，不可见时提示仅展示前 N 条。"""
    skills = [("a", "A"), ("b", "B")]
    on = FlashSkillRail(catalog_max_entries=1, disabled_tools_provider=lambda: [])
    assert "search_skill" in on._render_catalog(skills, "cn")

    off = FlashSkillRail(catalog_max_entries=1, disabled_tools_provider=lambda: ["search_skill"])
    text_off = off._render_catalog(skills, "cn")
    assert "search_skill" not in text_off
    assert "仅展示前 1 条" in text_off


def test_render_catalog_fallback_branches_respect_gate() -> None:
    """兜底分支（清单缺失 / 无启用技能）：search_skill 不可见时不再引导。"""
    on = FlashSkillRail(disabled_tools_provider=lambda: [])
    assert "search_skill" in on._render_catalog(None, "cn")
    assert "search_skill" in on._render_catalog([], "cn")

    off = FlashSkillRail(disabled_tools_provider=lambda: ["search_skill"])
    assert "search_skill" not in off._render_catalog(None, "cn")
    assert "search_skill" not in off._render_catalog([], "cn")


# ---------------------------------------------------------------------------
# 合并过滤 / 预算 / 可观测性（manifest 全量名集修复的回归测试）
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_manifest_present_filters_disabled_backflow(tmp_path) -> None:
    """manifest 命中时禁用技能不得经 fallback 回流（合并过滤回归测试）。

    过滤集合必须是 manifest **全量名集**：``default_enabled: false`` 的技能、
    meta 非法条目的有效名字都算「已覆盖」；只有 manifest 完全未收录的本地
    私有技能才允许合并（评审 #3 本意）。旧实现误用启用名集合，导致 manifest
    禁用技能盘上存在即回流、被当「已启用」展示。
    """
    manifest = tmp_path / "manifest.yaml"
    manifest.write_text(
        "skills:\n"
        "  xlsx-craft:\n"
        "    default_enabled: true\n"
        "    description: Excel 制作\n"
        "  ppt-turbo:\n"
        "    default_enabled: false\n"
        "    description: 不启用\n"
        "  broken-meta: not-a-dict\n",
        encoding="utf-8",
    )
    builder = _FakeBuilder("cn")
    agent = _FakeAgent(builder)
    rail = FlashSkillRail(
        manifest_path=manifest,
        fallback_skills_provider=lambda: [
            ("ppt-turbo", "manifest 禁用但盘上存在"),
            ("broken-meta", "meta 非法但盘上存在"),
            ("local-private", "本地私有技能"),
        ],
    )
    rail.init(agent)
    await rail.before_model_call(SimpleNamespace(agent=agent))

    catalog = builder.sections["skill_catalog"].content["cn"]
    assert "xlsx-craft" in catalog
    assert "local-private" in catalog
    assert "ppt-turbo" not in catalog
    assert "broken-meta" not in catalog


@pytest.mark.asyncio
async def test_manifest_budget_protects_enabled(tmp_path) -> None:
    """预算只切私有补充：2 常开 + 3 私有、上限 3 → 2 常开 + 1 私有，常开不丢。"""
    manifest = tmp_path / "manifest.yaml"
    manifest.write_text(
        "skills:\n"
        "  enabled-a:\n"
        "    default_enabled: true\n"
        "    description: 常开甲\n"
        "  enabled-b:\n"
        "    default_enabled: true\n"
        "    description: 常开乙\n",
        encoding="utf-8",
    )
    builder = _FakeBuilder("cn")
    agent = _FakeAgent(builder)
    rail = FlashSkillRail(
        manifest_path=manifest,
        catalog_max_entries=3,
        fallback_skills_provider=lambda: [
            ("private-1", "私有一"),
            ("private-2", "私有二"),
            ("private-3", "私有三"),
        ],
    )
    rail.init(agent)
    await rail.before_model_call(SimpleNamespace(agent=agent))

    catalog = builder.sections["skill_catalog"].content["cn"]
    # 常开集永远完整
    assert "enabled-a" in catalog and "enabled-b" in catalog
    # 私有补充只占剩余预算 1 格
    assert "private-1" in catalog
    assert "private-2" not in catalog
    assert "private-3" not in catalog
    # 预算语义尾注（默认 search_skill 不可见 → 无检索变体）
    assert "本地补充技能超出清单预算" in catalog
    assert "其余 2 个未列出" in catalog


@pytest.mark.asyncio
async def test_manifest_enabled_overrun_all_shown_with_warning(
    tmp_path, caplog, monkeypatch
) -> None:
    """启用集自身超预算：全部展示不截断，且必须打 WARNING（可观测）。"""
    import logging

    # 导入链会把 jiuwenswarm 根 logger 的 propagate 关掉（自带 QueueHandler），
    # 记录传不到 pytest 的捕获 handler——测试期间临时恢复传播。
    monkeypatch.setattr(logging.getLogger("jiuwenswarm"), "propagate", True)
    caplog.set_level(logging.WARNING)
    manifest = tmp_path / "manifest.yaml"
    manifest.write_text(
        "skills:\n"
        "  enabled-a:\n"
        "    default_enabled: true\n"
        "    description: 甲\n"
        "  enabled-b:\n"
        "    default_enabled: true\n"
        "    description: 乙\n"
        "  enabled-c:\n"
        "    default_enabled: true\n"
        "    description: 丙\n",
        encoding="utf-8",
    )
    builder = _FakeBuilder("cn")
    agent = _FakeAgent(builder)
    rail = FlashSkillRail(manifest_path=manifest, catalog_max_entries=2)
    rail.init(agent)
    await rail.before_model_call(SimpleNamespace(agent=agent))

    catalog = builder.sections["skill_catalog"].content["cn"]
    # 三条常开全部展示，_render_catalog 不得把启用集切回 2 条
    assert "enabled-a" in catalog
    assert "enabled-b" in catalog
    assert "enabled-c" in catalog
    joined = "\n".join(r.getMessage() for r in caplog.records)
    assert "已超清单预算" in joined


@pytest.mark.asyncio
async def test_manifest_missing_logs_error_with_candidates(
    tmp_path, caplog, monkeypatch
) -> None:
    """manifest 缺失：ERROR 留痕并列出搜索过的候选路径；fallback 仍兜底。"""
    import logging

    monkeypatch.setattr(logging.getLogger("jiuwenswarm"), "propagate", True)
    caplog.set_level(logging.ERROR)
    builder = _FakeBuilder("cn")
    agent = _FakeAgent(builder)
    rail = FlashSkillRail(
        manifest_path=tmp_path / "nope" / "manifest.yaml",
        skills_dirs=[str(tmp_path / "skills")],
        fallback_skills_provider=lambda: [("local-skill", "本地技能说明")],
    )
    rail.init(agent)
    await rail.before_model_call(SimpleNamespace(agent=agent))

    joined = "\n".join(r.getMessage() for r in caplog.records)
    assert "未找到 manifest.yaml" in joined
    assert str(tmp_path / "nope" / "manifest.yaml") in joined
    assert str(tmp_path / "skills" / "manifest.yaml") in joined
    catalog = builder.sections["skill_catalog"].content["cn"]
    assert "local-skill" in catalog


def test_render_catalog_fallback_truncation_logs_warning(caplog, monkeypatch) -> None:
    """fallback 路径全局截断：WARNING 含展示数/隐藏数/前 10 个隐藏名。"""
    import logging

    monkeypatch.setattr(logging.getLogger("jiuwenswarm"), "propagate", True)
    caplog.set_level(logging.WARNING)
    # disabled_tools_provider 缺省 → search_skill 不可见 → 无检索尾注
    rail = FlashSkillRail(catalog_max_entries=2)
    entries = [
        ("a", "甲"),
        ("b", "乙"),
        ("c", "丙"),
        ("d", "丁"),
    ]
    text = rail._render_catalog(entries, "cn")
    assert "- a:" in text and "- b:" in text
    assert "- c:" not in text
    assert "以下仅展示前 2 条" in text
    assert "其余 2 个未列出" in text

    joined = "\n".join(r.getMessage() for r in caplog.records)
    assert "全局截断" in joined
    assert "隐藏 2" in joined
    assert "c" in joined


@pytest.mark.asyncio
async def test_manifest_cache_invalidates_on_file_change(tmp_path) -> None:
    """manifest (mtime, size) 变化 → 重新解析，名集与启用集同步更新。"""
    manifest = tmp_path / "manifest.yaml"
    manifest.write_text(
        "skills:\n"
        "  skill-a:\n"
        "    default_enabled: true\n"
        "    description: 甲\n",
        encoding="utf-8",
    )
    builder = _FakeBuilder("cn")
    agent = _FakeAgent(builder)
    rail = FlashSkillRail(
        manifest_path=manifest,
        fallback_skills_provider=lambda: [("skill-a", "本地同名")],
    )
    rail.init(agent)
    await rail.before_model_call(SimpleNamespace(agent=agent))
    catalog = builder.sections["skill_catalog"].content["cn"]
    assert "skill-a" in catalog
    assert "skill-b" not in catalog

    # 部署侧更新 manifest（size 变化 → 缓存键失效）
    manifest.write_text(
        "skills:\n"
        "  skill-a:\n"
        "    default_enabled: true\n"
        "    description: 甲\n"
        "  skill-b:\n"
        "    default_enabled: true\n"
        "    description: 乙\n",
        encoding="utf-8",
    )
    await rail.before_model_call(SimpleNamespace(agent=agent))
    catalog = builder.sections["skill_catalog"].content["cn"]
    assert "skill-a" in catalog
    assert "skill-b" in catalog


# ---------------------------------------------------------------------------
# 降级白名单（fallback_skills）+ search_skill 不可见时的截断升级
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_fallback_whitelist_orders_and_filters(tmp_path) -> None:
    """manifest 缺失 + 白名单非空：只展示白名单内技能，按配置序（优先级）。

    白名单外已加载技能（乱序盲列表）不再进入清单；白名单里未加载的名字跳过。
    """
    builder = _FakeBuilder("cn")
    agent = _FakeAgent(builder)
    rail = FlashSkillRail(
        manifest_path=tmp_path / "nope" / "manifest.yaml",
        fallback_skills=["skill-b", "skill-a", "ghost-skill"],
        fallback_skills_provider=lambda: [
            ("skill-a", "说明甲"),
            ("skill-b", "说明乙"),
            ("random-c", "乱序盲列表里的杂牌"),
        ],
    )
    rail.init(agent)
    await rail.before_model_call(SimpleNamespace(agent=agent))

    catalog = builder.sections["skill_catalog"].content["cn"]
    assert "skill-b" in catalog and "skill-a" in catalog
    assert "random-c" not in catalog
    assert "ghost-skill" not in catalog
    # 配置序 = 展示顺序（skill-b 在 skill-a 之前）
    assert catalog.index("skill-b") < catalog.index("skill-a")


@pytest.mark.asyncio
async def test_fallback_whitelist_no_match_renders_unavailable(tmp_path) -> None:
    """白名单命中为空（核心技能都没加载）→ 渲染「清单不可用」。"""
    builder = _FakeBuilder("cn")
    agent = _FakeAgent(builder)
    rail = FlashSkillRail(
        manifest_path=tmp_path / "nope" / "manifest.yaml",
        fallback_skills=["docx-craft"],
        fallback_skills_provider=lambda: [("other-skill", "别的技能")],
    )
    rail.init(agent)
    await rail.before_model_call(SimpleNamespace(agent=agent))

    catalog = builder.sections["skill_catalog"].content["cn"]
    assert "清单不可用" in catalog
    assert "other-skill" not in catalog


@pytest.mark.asyncio
async def test_fallback_whitelist_empty_keeps_legacy_behavior(tmp_path) -> None:
    """白名单为空（默认）：保持旧行为——全部已加载技能、扫描序、全局截断。"""
    builder = _FakeBuilder("cn")
    agent = _FakeAgent(builder)
    rail = FlashSkillRail(
        manifest_path=tmp_path / "nope" / "manifest.yaml",
        catalog_max_entries=1,
        fallback_skills_provider=lambda: [
            ("skill-a", "说明甲"),
            ("skill-b", "说明乙"),
        ],
    )
    rail.init(agent)
    await rail.before_model_call(SimpleNamespace(agent=agent))

    catalog = builder.sections["skill_catalog"].content["cn"]
    assert "skill-a" in catalog
    assert "skill-b" not in catalog  # 旧行为：cap=1 全局截断
    assert "仅展示前 1 条" in catalog


def test_render_catalog_truncation_escalates_to_error_without_search(caplog, monkeypatch) -> None:
    """search_skill 不可见时截断升级 ERROR（唯一发现入口被切 = 硬故障）。"""
    import logging

    monkeypatch.setattr(logging.getLogger("jiuwenswarm"), "propagate", True)
    caplog.set_level(logging.WARNING)
    entries = [("a", "甲"), ("b", "乙"), ("c", "丙")]

    off = FlashSkillRail(catalog_max_entries=2)  # provider 缺省 → search 不可见
    off._render_catalog(entries, "cn")
    levels = [r.levelname for r in caplog.records if "全局截断" in r.getMessage()]
    assert "ERROR" in levels

    caplog.clear()
    on = FlashSkillRail(catalog_max_entries=2, disabled_tools_provider=lambda: [])
    on._render_catalog(entries, "cn")
    levels_on = [r.levelname for r in caplog.records if "全局截断" in r.getMessage()]
    assert levels_on == ["WARNING"]


@pytest.mark.asyncio
async def test_parse_failure_error_logged_once_and_resets_on_recovery(
    tmp_path, caplog, monkeypatch
) -> None:
    """manifest 存在但解析失败：ERROR 只打一次（防逐轮刷屏），恢复后复位。"""
    import logging

    monkeypatch.setattr(logging.getLogger("jiuwenswarm"), "propagate", True)
    caplog.set_level(logging.ERROR)
    manifest = tmp_path / "manifest.yaml"
    manifest.write_text("skills: [broken", encoding="utf-8")  # 非法 YAML

    builder = _FakeBuilder("cn")
    agent = _FakeAgent(builder)
    rail = FlashSkillRail(
        manifest_path=manifest,
        fallback_skills_provider=lambda: [("local-skill", "本地")],
    )
    rail.init(agent)
    for _ in range(3):
        await rail.before_model_call(SimpleNamespace(agent=agent))
    parse_errors = [r for r in caplog.records if "解析失败" in r.getMessage()]
    assert len(parse_errors) == 1, "解析失败 ERROR 应只打一次"

    # 修复 manifest → 解析恢复（None 不进缓存，每轮重试）、标记复位
    manifest.write_text(
        "skills:\n"
        "  good-skill:\n"
        "    default_enabled: true\n"
        "    description: 好\n",
        encoding="utf-8",
    )
    await rail.before_model_call(SimpleNamespace(agent=agent))
    catalog = builder.sections["skill_catalog"].content["cn"]
    assert "good-skill" in catalog

    # 再次损坏 → ERROR 重新留痕（标记已复位）
    caplog.clear()
    manifest.write_text("skills: [broken-again", encoding="utf-8")
    await rail.before_model_call(SimpleNamespace(agent=agent))
    assert any("解析失败" in r.getMessage() for r in caplog.records)


@pytest.mark.asyncio
async def test_truncation_flags_independent_between_paths(
    tmp_path, caplog, monkeypatch
) -> None:
    """manifest 路径的补充截断与 fallback 路径的全局截断不得共用 once 标记。

    旧实现共用一个标记：先触发补充截断、后 manifest 损坏走 fallback 时，
    fallback 的截断日志会被吞。拆分后两类各自独立留痕。
    """
    import logging

    monkeypatch.setattr(logging.getLogger("jiuwenswarm"), "propagate", True)
    caplog.set_level(logging.WARNING)
    manifest = tmp_path / "manifest.yaml"
    manifest.write_text(
        "skills:\n"
        "  enabled-a:\n"
        "    default_enabled: true\n"
        "    description: 常开甲\n",
        encoding="utf-8",
    )
    builder = _FakeBuilder("cn")
    agent = _FakeAgent(builder)
    # 预算 1：1 常开 + 3 私有 → 补充截断（WARNING，manifest 路径）
    rail = FlashSkillRail(
        manifest_path=manifest,
        catalog_max_entries=1,
        fallback_skills_provider=lambda: [
            ("private-1", "一"),
            ("private-2", "二"),
            ("private-3", "三"),
        ],
    )
    rail.init(agent)
    await rail.before_model_call(SimpleNamespace(agent=agent))
    assert any("超预算截断" in r.getMessage() for r in caplog.records)

    # 同一 rail 上模拟 manifest 后来损坏走 fallback 渲染：全局截断必须仍能留痕
    caplog.clear()
    rail._render_catalog(
        [("x1", "一"), ("x2", "二"), ("x3", "三")], "cn"
    )
    assert any("全局截断" in r.getMessage() for r in caplog.records)


@pytest.mark.asyncio
async def test_manifest_missing_ambient_logs_warning_not_error(
    tmp_path, caplog, monkeypatch
) -> None:
    """未配置 manifest_path 且环境本无 manifest（云端常态）：WARNING 而非 ERROR。

    无 manifest 是受支持的部署形态（清单 = 全部已加载技能，无策展），刷
    ERROR 会让运维误判故障；只有「配置了 manifest_path 却找不到」才是硬故障。
    """
    import logging

    monkeypatch.setattr(logging.getLogger("jiuwenswarm"), "propagate", True)
    caplog.set_level(logging.WARNING)
    builder = _FakeBuilder("cn")
    agent = _FakeAgent(builder)
    # 无 manifest_path；skills_dir 存在但没有 manifest.yaml
    rail = FlashSkillRail(
        skills_dirs=[str(tmp_path / "skills")],
        fallback_skills_provider=lambda: [("cloud-skill", "云端已加载技能")],
    )
    rail.init(agent)
    await rail.before_model_call(SimpleNamespace(agent=agent))

    missing_logs = [r for r in caplog.records if "未找到 manifest.yaml" in r.getMessage()]
    assert missing_logs, "应留痕（WARNING）"
    assert all(r.levelname == "WARNING" for r in missing_logs), "常态缺 manifest 不得打 ERROR"
    catalog = builder.sections["skill_catalog"].content["cn"]
    assert "cloud-skill" in catalog  # 清单 = 全部已加载技能（白名单默认空）
