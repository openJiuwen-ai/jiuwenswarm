# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""FlashPersonaRail 单元测试（M3 ① identity 巨石拆分 + 0xx/2xx/4xx 改写）。

锁定：
1. ``_split_identity`` 纯函数：零内容损失（按切分序拼接 == 原内容）、段名/段号正确、
   相邻同段自动合并（workspace_model 三块合一）；
2. 守卫：标题缺失 / 乱序 / 空内容 → 返回 None（整体回退保留原生 identity 段）；
3. ``_maybe_split_identity``：拆分成功后 200/220 改写为 §七 正文、400 改写为通用+场景化准则、
   020 注入六级裁决表、210 保留、420/460 并入 530 产物展示；幂等（第二次调用不重拆）。
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from _flash_test_utils import FakeAgent as _FakeAgent
from _flash_test_utils import FakeCtx as _FakeCtx
from openjiuwen.harness.prompts import PromptSection, SystemPromptBuilder

from jiuwenswarm.agents.harness.flash.prompt.content.persona import (
    _ARTIFACT_PRESENTATION_CN,
    _ARTIFACT_PRESENTATION_EN,
    _DIRECTORY_MODEL_CN,
    _EXEC_PRINCIPLES_CN,
    _EXEC_PRINCIPLES_EN,
    _EXEC_PRIORITY_CN,
    _EXEC_PRIORITY_EN,
    _IDENTITY_BLOCKS_CN,
    _PATH_PERMISSION_CN,
    _PATH_PERMISSION_EN,
    _WRITE_LOCATION_CN,
    _WRITE_LOCATION_EN,
    _split_identity,
)
from jiuwenswarm.agents.harness.flash.rails.flash_persona_rail import (
    FlashPersonaRail,
)
from jiuwenswarm.agents.harness.flash.rails.flash_section_order_rail import FlashSectionOrderRail

_INTRO = "你是 JiuwenSwarm 智能体。\n\n"
_B0 = "# JiuwenSwarm 内部数据\n内部数据说明\n\n"
_B1 = "## 目录理解规则\n目录规则\n\n"
_B2 = "## JiuwenSwarm 启动配置\n启动配置\n\n"
_B3 = "## 运行环境\n运行环境说明\n\n"
_B4 = "## 任务执行准则\n执行准则\n\n"
_B5 = "## 输出文件放置规范\n放置规范\n\n"
_B6 = "## 产物格式偏好\n格式偏好\n\n"
_B7 = "## 文件发送\n文件发送说明\n"

_IDENTITY_CN = _INTRO + _B0 + _B1 + _B2 + _B3 + _B4 + _B5 + _B6 + _B7


def _h1(text: str) -> str:
    """把 ``## `` 段顶标题提升为 ``# ``（对齐 content.persona._promote_heading）。"""
    return "#" + text[2:] if text.startswith("## ") else text


class TestSplitIdentity:
    def test_names_and_priorities(self) -> None:
        split = _split_identity(_IDENTITY_CN, _IDENTITY_BLOCKS_CN)
        assert split is not None
        assert [n for n, _, _ in split] == [
            "identity", "workspace_model", "runtime_environment",
            "execution_principles", "output_placement", "artifact_format", "file_delivery",
        ]
        assert [p for _, p, _ in split] == [0, 200, 1001, 400, 220, 420, 460]

    def test_zero_content_loss(self) -> None:
        split = _split_identity(_IDENTITY_CN, _IDENTITY_BLOCKS_CN)
        assert split is not None
        # 标题层级归一化只把独立段段顶 ## 提升为 #（200 段内的「目录理解规则」/
        # 「启动配置」是子标题，不动）。把提升过的段顶还原回 ## 后应逐字还原原内容。
        standalone = ("## 运行环境", "## 任务执行准则", "## 输出文件放置规范",
                      "## 产物格式偏好", "## 文件发送")
        expected = _IDENTITY_CN
        for h in standalone:
            expected = expected.replace(h, _h1(h))
        assert "".join(text for _, _, text in split) == expected

    def test_heading_level_normalization(self) -> None:
        split = _split_identity(_IDENTITY_CN, _IDENTITY_BLOCKS_CN)
        byname = {n: t for n, _, t in split}
        # 独立段段顶提升为 H1。
        assert byname["runtime_environment"].startswith("# 运行环境")
        assert byname["artifact_format"].startswith("# 产物格式偏好")
        assert byname["file_delivery"].startswith("# 文件发送")
        # 200 目录模型顶层本就 H1，其段内 ## 子标题保留不动。
        assert byname["workspace_model"].startswith("# JiuwenSwarm 内部数据")
        assert "## 目录理解规则" in byname["workspace_model"]
        assert "## JiuwenSwarm 启动配置" in byname["workspace_model"]

    def test_workspace_model_merged_from_three_blocks(self) -> None:
        split = _split_identity(_IDENTITY_CN, _IDENTITY_BLOCKS_CN)
        byname = {n: t for n, _, t in split}
        assert byname["workspace_model"] == _B0 + _B1 + _B2

    def test_intro_preserved_when_nonempty(self) -> None:
        split = _split_identity(_IDENTITY_CN, _IDENTITY_BLOCKS_CN)
        byname = {n: t for n, _, t in split}
        assert byname["identity"] == _INTRO


class TestSplitGuards:
    def test_missing_header_returns_none(self) -> None:
        # 缺「## 文件发送」标题。
        content = _INTRO + _B0 + _B1 + _B2 + _B3 + _B4 + _B5 + _B6
        assert _split_identity(content, _IDENTITY_BLOCKS_CN) is None

    def test_out_of_order_returns_none(self) -> None:
        # 「## 文件发送」放在最前 → 乱序。
        content = _B7 + _INTRO + _B0 + _B1 + _B2 + _B3 + _B4 + _B5 + _B6
        assert _split_identity(content, _IDENTITY_BLOCKS_CN) is None

    def test_empty_returns_none(self) -> None:
        assert _split_identity("", _IDENTITY_BLOCKS_CN) is None


class TestMaybeSplitIdentity:
    def _run(self, language: str = "cn"):
        section = SimpleNamespace(
            name="identity",
            content={"cn": _IDENTITY_CN, "en": _IDENTITY_CN},
            priority=10,
        )
        agent = _FakeAgent(language, [section])
        rail = FlashPersonaRail()
        rail.init(agent)
        rail._maybe_split_identity(agent.system_prompt_builder)
        return agent, rail

    def test_full_split_and_rewrite(self) -> None:
        agent, _ = self._run("cn")
        b = agent.system_prompt_builder

        assert b.get_section("identity").priority == 0
        assert b.get_section("identity").content["cn"] == "# 身份\n\n" + _INTRO
        assert b.get_section("execution_priority").priority == 20
        assert b.get_section("execution_priority").content["cn"] == _EXEC_PRIORITY_CN
        assert b.get_section("workspace_model").priority == 200
        assert b.get_section("workspace_model").content["cn"] == _DIRECTORY_MODEL_CN
        assert b.get_section("output_placement").priority == 220
        assert b.get_section("output_placement").content["cn"] == _WRITE_LOCATION_CN
        # 210 新增路径与权限规则段；420/460 已并入 530 产物展示（不再单独注入）；
        # runtime_environment 由 FlashSectionOrderRail 收口到 1001（persona 不剥）。
        assert b.get_section("path_permission").priority == 210
        assert b.get_section("path_permission").content["cn"] == _PATH_PERMISSION_CN
        assert b.get_section("runtime_environment").content["cn"] == _h1(_B3)
        assert b.get_section("execution_principles").content["cn"] == _EXEC_PRINCIPLES_CN
        assert b.get_section("artifact_format") is None
        assert b.get_section("file_delivery") is None
        assert b.get_section("artifact_presentation").priority == 530
        assert b.get_section("artifact_presentation").content["cn"].startswith("# 产物展示")

    def test_idempotent_second_call(self) -> None:
        agent, rail = self._run("cn")
        before = dict(agent.system_prompt_builder.sections)
        rail._maybe_split_identity(agent.system_prompt_builder)  # 第二次
        after = dict(agent.system_prompt_builder.sections)
        assert before == after

    @pytest.mark.asyncio
    @pytest.mark.parametrize("resume_priority", [0, 10])
    async def test_resplits_identity_overwritten_between_invokes(self, resume_priority: int) -> None:
        builder = SystemPromptBuilder(language="cn")
        agent = SimpleNamespace(system_prompt_builder=builder)
        ctx = _FakeCtx(agent)
        persona = FlashPersonaRail()
        order = FlashSectionOrderRail()
        persona.init(agent)
        order.init(agent)

        # 模拟 SDK 每次 invoke 写回同名 identity，并走实际段排序。
        source = PromptSection(name="identity", content={"cn": _IDENTITY_CN}, priority=10)
        builder.add_section(source)
        await persona.before_model_call(ctx)
        intro_before_order = builder.get_section("identity")
        await order.before_model_call(ctx)
        first_prompt = builder.build()
        sections = builder.get_all_sections()
        assert sections["identity"] is not intro_before_order

        await persona.before_model_call(ctx)
        assert builder.get_section("identity") is sections["identity"]
        assert builder.get_section("workspace_model") is sections["workspace_model"]

        builder.add_section(PromptSection(
            name="identity", content=source.content, priority=resume_priority,
        ))
        await persona.before_model_call(ctx)
        await order.before_model_call(ctx)
        assert builder.get_section("identity").priority == 0
        assert builder.build() == first_prompt

    def test_fallback_preserves_latest_identity_and_current_language_rules(self) -> None:
        agent, rail = self._run()
        builder = agent.system_prompt_builder
        builder.language = "en"
        source = PromptSection(name="identity", content={"en": "Custom identity"}, priority=10)
        builder.add_section(source)

        rail.apply(builder)

        sections = builder.get_all_sections()
        assert set(sections) == {"identity", "execution_priority", "path_permission", "artifact_presentation"}
        # 回退生成剥后 identity 副本（非原对象）；「Custom identity」无 420/460，内容不变。
        assert sections["identity"] is not source
        assert sections["identity"].content == {"en": "Custom identity"}
        assert sections["execution_priority"].content == {"en": _EXEC_PRIORITY_EN}
        assert sections["path_permission"].content == {"en": _PATH_PERMISSION_EN}
        # 意见二修正对回退路径生效：530 产物展示仍注入（EN 正文）。
        assert sections["artifact_presentation"].content == {"en": _ARTIFACT_PRESENTATION_EN}

        rail.apply(builder)
        assert builder.get_section("execution_priority") is sections["execution_priority"]
        assert builder.get_section("path_permission") is sections["path_permission"]

        rail.restore(builder)
        restored = builder.get_all_sections()
        assert set(restored) == {"identity"}
        assert restored["identity"].content == {"en": "Custom identity"}  # 原文快照恢复

    @pytest.mark.parametrize("source_priority", [0, 10])
    def test_restore_keeps_latest_raw_identity(self, source_priority: int) -> None:
        agent, rail = self._run()
        builder = agent.system_prompt_builder
        source = PromptSection(
            name="identity", content={"cn": "新的身份正文"}, priority=source_priority,
        )
        builder.add_section(source)

        rail.restore(builder)

        assert builder.get_all_sections() == {"identity": source}

    def test_resplits_after_builder_rebuild(self) -> None:
        """热重载：同一 rail 实例、新 builder 重新带入完整 identity 巨石段 → 再次拆分。"""
        agent, rail = self._run("cn")
        assert agent.system_prompt_builder.get_section("workspace_model").priority == 200

        # 重建 builder：重新带入完整 identity 巨石段（未拆分状态）。
        section = SimpleNamespace(
            name="identity", content={"cn": _IDENTITY_CN}, priority=10
        )
        rebuilt_agent = _FakeAgent("cn", [section])
        rail.init(rebuilt_agent)
        rail._maybe_split_identity(rebuilt_agent.system_prompt_builder)

        rb = rebuilt_agent.system_prompt_builder
        assert rb.get_section("identity").priority == 0
        assert rb.get_section("workspace_model").priority == 200
        assert rb.get_section("execution_priority").priority == 20
        assert rb.get_section("output_placement").priority == 220

    def test_guard_fallback_keeps_original(self) -> None:
        # 缺「## 文件发送」标题 → 守卫回退，保留原生 identity（剥除已并入 530 的 420/460）。
        content = _INTRO + _B0 + _B1 + _B2 + _B3 + _B4 + _B5 + _B6
        agent = _FakeAgent("cn", [
            SimpleNamespace(name="identity", content={"cn": content}, priority=10)
        ])
        rail = FlashPersonaRail()
        rail.init(agent)
        rail._maybe_split_identity(agent.system_prompt_builder)
        sec = agent.system_prompt_builder.get_section("identity")
        assert sec is not None
        assert sec.priority == 10  # 原段未拆
        assert agent.system_prompt_builder.get_section("workspace_model") is None
        # 意见二修正对回退路径同样生效：530 产物展示仍注入，且 identity 里已并入的 420 块被剥除。
        ap = agent.system_prompt_builder.get_section("artifact_presentation")
        assert ap is not None
        assert ap.priority == 530
        assert "## 产物格式偏好" not in sec.content["cn"]

    def test_fallback_bounded_strip_keeps_reordered_sections(self) -> None:
        """P2 回归：420 被挪到运行环境前（乱序触发回退）时，剥除不能连带删掉运行环境/任务执行准则。"""
        # 乱序：## 产物格式偏好(420) 挪到 ## 运行环境 之前。
        content = _INTRO + _B0 + _B1 + _B2 + _B6 + _B3 + _B4 + _B5 + _B7
        agent = _FakeAgent("cn", [
            SimpleNamespace(name="identity", content={"cn": content}, priority=10)
        ])
        rail = FlashPersonaRail()
        rail.init(agent)
        rail._maybe_split_identity(agent.system_prompt_builder)
        sec = agent.system_prompt_builder.get_section("identity")
        assert sec is not None
        # 只剥 420/460，运行环境/任务执行准则保留。
        assert "## 产物格式偏好" not in sec.content["cn"]
        assert "## 文件发送" not in sec.content["cn"]
        assert "## 运行环境" in sec.content["cn"]
        assert "## 任务执行准则" in sec.content["cn"]

    def test_fallback_restrips_rewritten_identity(self) -> None:
        """P2 回归：SDK 同 builder/同语言重写仍缺标题的新原文时，须重新剥除，不与 530 并存。"""
        # 缺「## 任务执行准则」标题触发回退，但 420/460 都在。
        content = _INTRO + _B0 + _B1 + _B2 + _B3 + _B5 + _B6 + _B7
        agent = _FakeAgent("cn", [
            SimpleNamespace(name="identity", content={"cn": content}, priority=10)
        ])
        rail = FlashPersonaRail()
        rail.init(agent)
        rail._maybe_split_identity(agent.system_prompt_builder)
        sec = agent.system_prompt_builder.get_section("identity")
        assert "## 产物格式偏好" not in sec.content["cn"]
        assert "## 文件发送" not in sec.content["cn"]

        # SDK 重写同内容原文（同 builder/语言，仍缺标题）。
        agent.system_prompt_builder.add_section(
            SimpleNamespace(name="identity", content={"cn": content}, priority=10)
        )
        rail._maybe_split_identity(agent.system_prompt_builder)
        sec = agent.system_prompt_builder.get_section("identity")
        assert "## 产物格式偏好" not in sec.content["cn"]
        assert "## 文件发送" not in sec.content["cn"]
        assert agent.system_prompt_builder.get_section("artifact_presentation") is not None

    def test_restore_does_not_clobber_different_builder(self) -> None:
        """评审 #1：拆 builder A 后热重载重建 builder B，restore(B) 不能把 A 的旧快照写回 B。"""
        agent_a, rail = self._run("cn")

        # 热重载：同一 rail 实例、新 builder B（identity 内容不同）。
        section_b = SimpleNamespace(
            name="identity", content={"cn": "新的身份正文"}, priority=10
        )
        agent_b = _FakeAgent("cn", [section_b])
        rail.init(agent_b)

        rail.restore(agent_b.system_prompt_builder)

        b = agent_b.system_prompt_builder
        # B 的 identity 原样保留（未被 A 的旧快照覆盖），且未产生派生段。
        assert b.get_section("identity") is not None
        assert b.get_section("identity").content["cn"] == "新的身份正文"
        assert b.get_section("identity").priority == 10
        assert b.get_section("workspace_model") is None
        # 旧快照已清空。
        assert rail._original_identity is None
        assert rail._applied_builder is None

    @pytest.mark.asyncio
    async def test_splits_via_before_model_call(self) -> None:
        section = SimpleNamespace(name="identity", content={"cn": _IDENTITY_CN}, priority=10)
        agent = _FakeAgent("cn", [section])
        rail = FlashPersonaRail()
        rail.init(agent)
        await rail.before_model_call(_FakeCtx(agent))
        assert agent.system_prompt_builder.get_section("workspace_model").priority == 200

    def test_intro_title_localized_for_en(self) -> None:
        """intro 段段顶标题按语言选择：en 会话补 # Identity，而非硬编码 # 身份。"""
        en_identity = (
            "You are a JiuwenSwarm agent.\n\n"
            "# JiuwenSwarm Internal Data\ninternal\n\n"
            "## Directory Interpretation Rules\ndir\n\n"
            "## JiuwenSwarm Startup Configuration\nstartup\n\n"
            "## Runtime Environment\nruntime\n\n"
            "## Task Execution Principles\nprinciples\n\n"
            "## Output File Placement\nplacement\n\n"
            "## Artifact Format Preference\nformat\n\n"
            "## Sending Files\nfiles\n"
        )
        section = SimpleNamespace(
            name="identity", content={"cn": _IDENTITY_CN, "en": en_identity}, priority=10
        )
        agent = _FakeAgent("en", [section])
        rail = FlashPersonaRail()
        rail.init(agent)
        rail._maybe_split_identity(agent.system_prompt_builder)

        intro = agent.system_prompt_builder.get_section("identity")
        assert intro.content["en"].startswith("# Identity\n\n")
        assert not intro.content["en"].startswith("# 身份")


def test_strip_merged_artifact_blocks_keeps_unregistered_sibling_headers() -> None:
    """P2 回归：460 后追加未登记的同级 ## 标题，其正文不能被一并剥除。"""
    from jiuwenswarm.agents.harness.flash.rails.flash_persona_rail import (
        _strip_merged_artifact_blocks,
    )

    content = (
        "# JiuwenSwarm 内部数据\n内部数据说明\n\n"
        "## 运行环境\n运行环境说明\n\n"
        "## 产物格式偏好\n格式偏好\n\n"
        "## 文件发送\n文件发送说明\n\n"
        "## 未登记的其它内容\n这段不能被删\n"
    )
    stripped = _strip_merged_artifact_blocks(content, "cn")
    assert "## 产物格式偏好" not in stripped
    assert "## 文件发送" not in stripped
    assert "## 未登记的其它内容" in stripped
    assert "这段不能被删" in stripped
    assert "## 运行环境" in stripped


def test_fallback_identity_survives_section_order_and_restore() -> None:
    """P2 回归：回退段经 SectionOrderRail 重锚后仍保留标记，关闭 Persona 能恢复 send_file_to_user。"""
    from jiuwenswarm.agents.harness.flash.prompt.content.persona import PersonaFallbackIdentity
    from jiuwenswarm.agents.harness.flash.rails.flash_section_order_rail import FlashSectionOrderRail

    # 缺「## 任务执行准则」标题触发回退，但 420/460 都在。
    content = _INTRO + _B0 + _B1 + _B2 + _B3 + _B5 + _B6 + _B7
    agent = _FakeAgent("cn", [SimpleNamespace(name="identity", content={"cn": content}, priority=10)])
    persona = FlashPersonaRail()
    persona.init(agent)
    persona._maybe_split_identity(agent.system_prompt_builder)
    sec = agent.system_prompt_builder.get_section("identity")
    assert isinstance(sec, PersonaFallbackIdentity)
    assert "## 文件发送" not in sec.content["cn"]

    # SectionOrderRail 重锚（identity 的 H1 → H2 触发重建）。
    order = FlashSectionOrderRail()
    order.init(agent)
    order.apply(agent.system_prompt_builder)
    sec = agent.system_prompt_builder.get_section("identity")
    assert isinstance(sec, PersonaFallbackIdentity)  # 标记保留

    # 关闭 Persona → restore 恢复原文（含 send_file_to_user 规则）。
    persona.restore(agent.system_prompt_builder)
    sec = agent.system_prompt_builder.get_section("identity")
    assert "## 文件发送" in sec.content["cn"]
    assert "## 产物格式偏好" in sec.content["cn"]


@pytest.mark.parametrize(("language", "delivery", "legacy"), [
    ("cn", "## 文件发送", "所有用户 channel"),
    ("en", "## Sending Files", "every user channel"),
])
def test_split_keeps_siblings_of_merged_artifact_blocks(language: str, delivery: str, legacy: str) -> None:
    from jiuwenswarm.agents.harness.common.prompt.prompt_builder import build_agent_identity_prompt

    raw = build_agent_identity_prompt(language, "linux")
    between = f"### Old format details\nDROP-FORMAT\n\n{delivery} (custom)\nKEEP-A\n\n"
    raw = raw.replace(delivery, between + delivery)
    raw += f"\n# Account rules\nKEEP-B\n\n{delivery}\nDROP-DUPLICATE\n\n## Notes\nKEEP-C\n"
    builder = SystemPromptBuilder(language=language)
    builder.add_section(PromptSection(name="identity", content={language: raw}, priority=10))
    persona = FlashPersonaRail()
    persona.apply(builder)
    FlashSectionOrderRail().apply(builder)
    persona.apply(builder)

    prompt = builder.build()
    assert builder.get_section("workspace_model") is not None  # 仍走正常拆分
    assert builder.get_section("artifact_presentation").priority == 530
    assert builder.get_section("artifact_format") is None
    assert builder.get_section("file_delivery") is None
    assert legacy not in prompt
    assert "DROP-FORMAT" not in prompt
    assert "DROP-DUPLICATE" not in prompt
    assert prompt.count(f"{delivery[3:]} (custom)\nKEEP-A") == 1
    assert prompt.count("Account rules\nKEEP-B") == 1
    assert prompt.count("Notes\nKEEP-C") == 1
    assert prompt.index("KEEP-A") < prompt.index("KEEP-B") < prompt.index("KEEP-C")

    persona.restore(builder)
    assert builder.get_section("identity").content == {language: raw}


def test_artifact_boundaries_ignore_examples_and_longer_titles() -> None:
    from jiuwenswarm.agents.harness.flash.rails.flash_persona_rail import _strip_merged_artifact_blocks

    example = "正文引用 ## 文件发送\n~~~md\n## 产物格式偏好\n~~~\n## 文件发送补充\nKEEP\n"
    raw = example + "## 文件发送\n~~~sh\n# example\n~~~\nDROP\n## 其它规则\nKEEP-OTHER\n"
    assert _strip_merged_artifact_blocks(raw, "cn") == example + "## 其它规则\nKEEP-OTHER\n"


def test_exec_principles_include_time_anchor_alignment() -> None:
    """400 执行质量准则：含「时间锚点对齐」认知规则（防回退）。

    回答年份/届次事实题前先对齐目标时间与当前时间/事件周期，目标不存在时先核实或明说无法确认。
    """
    assert "时间锚点对齐" in _EXEC_PRINCIPLES_CN
    assert "Time-anchor alignment" in _EXEC_PRINCIPLES_EN


def test_write_location_sections_have_no_raw_backslash_escapes() -> None:
    """回流防回归：APM 探针把 system prompt 原文放进 gen_ai.system_instructions，
    云端 Jackson 解析属性 JSON 时，任何字面反斜杠转义（如 Windows 路径 ``C:`` 反斜杠
    ``Users``、或 ``backslash-u`` 说明文本）都会让整条 chat span 的属性被丢弃
    （2026-12 回流 35/35 失败）。目录示例统一用正斜杠，保持提示词 JSON 安全。
    """
    for text in (_WRITE_LOCATION_CN, _WRITE_LOCATION_EN):
        assert "\\" not in text
        assert "C:/Users/Public" in text


def test_artifact_presentation_keeps_b25_rename_redelivery_rules() -> None:
    """530 产物展示：420/460 合并不得丢失 B_25 已发送文件改名/重投递约束（防回退）。"""
    cn = _ARTIFACT_PRESENTATION_CN
    en = _ARTIFACT_PRESENTATION_EN
    # 改名/版本管理三约束（B_25）。
    assert "复制出新文件并保留原文件" in cn
    assert "不要用 `mv` 直接改名" in cn
    assert "必须在同一回合用新路径重新发送" in cn
    assert "从后续生成的文件开始应用" in cn
    # 改名/移动后按新路径重新投递的触发场景。
    assert "已发送过的文件被改名或移动后" in cn
    # 同一份内容只交付一个文件（S_30 去重）。
    assert "同一份内容只交付一个文件" in cn
    # EN 侧同锁。
    assert "copy out a new file and keep the original" in en
    assert "re-send with the new path in the same turn" in en
    assert "Deliver only one file per content" in en
    # P1：S_30 的「重命名不复制」须限定到未发送文件，与 B_25 的「复制保留原件」消歧。
    assert "对尚未发送的文件需要改名时重命名单个文件" in cn
    assert "a file that has not yet been sent" in en


def test_artifact_presentation_target_channels_default_defers_to_tool() -> None:
    """530 产物展示：target_channels 默认投递范围交工具定义维护，主动投递限定最终交付物。"""
    cn = _ARTIFACT_PRESENTATION_CN
    en = _ARTIFACT_PRESENTATION_EN
    # 不再把默认路由语义写死成「所有用户 channel」（与 send_file_to_user 工具定义不一致）。
    assert "所有用户 channel" not in cn
    assert "all user channels" not in en
    # 省略时默认范围交给工具定义，而非本段重复声明。
    assert "默认投递范围以 `send_file_to_user` 工具定义为准" in cn
    assert "default delivery scope in the `send_file_to_user` tool definition" in en
    # 主动投递限定为「用户需要获取的最终交付物」，不是任意 write_file 之后。
    assert "最终交付物" in cn
    assert "final deliverable" in en
    # 负向：旧的「写文件即投」过宽措辞已消失。
    assert "这类文件生成/修改工具后" not in cn
    assert "file-generation/modification tools" not in en
