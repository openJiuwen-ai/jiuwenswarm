# Copyright (c) Huawei Technologies Co., Inc. 2026. All rights reserved.

"""FlashSectionOrderRail 单元测试（段序收口：迁号 + 剥除 + 层级重整 + 环境并集）。

锁定：
1. 旧号段迁移：call_goal→320、skill_turbo_guide→750、tool_navigation→350、tools→310、
   offload/recall→450、memory→600、env→1000、trusted/tui→1010、time→1020；
2. 剥除：旧 workspace 移除；shared skill_protocol 仅在 flash 技能域接管时剥除；
3. 层级重整：每段标题重锚 H2（H1→H2、H2 保持、H3+ 升）、段内子标题同步平移、
   域首段 prepend 域 H1、999 relay 豁免、字符串不变量/幂等；
4. 环境并集：runtime_environment 独有尾巴（Python 库 + 更全表 + sandbox）并入 env 后删残留。
"""

from __future__ import annotations

import gc
import weakref

from _flash_test_utils import FakeBuilder as _FakeBuilder
from openjiuwen.harness.prompts import PromptSection

from jiuwenswarm.agents.harness.flash.rails.flash_section_order_rail import (
    _CONDITIONAL_STRIP,
    _DOMAIN_HEADERS,
    _EXEMPT,
    _REHOME,
    _REMOVE,
    FlashSectionOrderRail,
    _rebind_headings_to_h2,
)


def _sec(name, priority, text="正文", language="cn"):
    # 用 PromptSection 而非 SimpleNamespace：SimpleNamespace 无 __weakref__，无法被
    # WeakValueDictionary 弱引用；生产里段对象就是 PromptSection（支持弱引用）。
    return PromptSection(name=name, content={language: text}, priority=priority)


def _builder(*sections) -> _FakeBuilder:
    b = _FakeBuilder()
    for s in sections:
        b.add_section(s)
    return b


def _legacy_session() -> _FakeBuilder:
    return _builder(
        _sec("tool_call_goal", 40),
        _sec("skill_turbo_guide", 45),
        _sec("skill_protocol", 45),
        _sec("skill_execution_rules", 730),
        _sec("memory", 50),
        _sec("tool_navigation", 70, text="## 按需可见工具导航（不可直接调用）\n先 tools_search。"),
        _sec("workspace", 70, text="# 工作空间\n 工作目录路径"),
        _sec("tools", 30, text="# 可用工具\n- read_file / write_file / edit_file"),
        _sec("offload", 90, text="# 上下文压缩\nOFFLOAD 说明"),
        _sec("compression_recall", 90, text="# 压缩上下文召回\nRECALL 说明"),
        _sec("env", 89, text="# 运行环境\n- 平台：win32"),
        _sec("trusted_dirs_policy", 90),
        _sec("tui_current_project_policy", 99),
        _sec("time", 130),
    )


class TestRehome:
    def test_legacy_priorities_migrated(self) -> None:
        b = _legacy_session()
        FlashSectionOrderRail()._rehome(b)
        for name, target in _REHOME.items():
            assert b.get_section(name).priority == target, name

    def test_missing_sections_skipped(self) -> None:
        b = _builder(_sec("env", 89))
        FlashSectionOrderRail()._rehome(b)
        assert b.get_section("env").priority == 1000

    def test_rehome_keeps_content(self) -> None:
        b = _builder(_sec("tool_navigation", 70, text="nav content"))
        FlashSectionOrderRail()._rehome(b)
        assert b.get_section("tool_navigation").content["cn"] == "nav content"
        assert b.get_section("tool_navigation").priority == 350


class TestStrip:
    def test_workspace_and_stale_protocol_removed(self) -> None:
        # workspace 仅在替代段（200 目录模型 + 1010 路径事实）承载根路径后才剥。
        # skill_protocol 门控用 700 skill_overview（二阶段② 730 改为条件注入）。
        b = _builder(
            _sec("workspace", 70, text="# 工作空间\n工作目录路径"),
            _sec("workspace_model", 200),
            _sec("trusted_dirs_policy", 90),
            _sec("skill_protocol", 45),
            _sec("skill_overview", 700),
        )
        FlashSectionOrderRail()._strip(b)
        assert b.get_section("workspace") is None
        assert b.get_section("skill_protocol") is None
        assert b.get_section("skill_overview") is not None

    def test_workspace_kept_when_replacement_missing(self) -> None:
        # 关闭 Persona（无 workspace_model@200）时保留 workspace，避免实际根路径丢失。
        b = _builder(
            _sec("workspace", 70, text="# 工作空间\n工作目录路径"),
            _sec("trusted_dirs_policy", 90),
            _sec("skill_protocol", 45),
        )
        FlashSectionOrderRail()._strip(b)
        assert b.get_section("workspace") is not None

    def test_protocol_kept_when_domain_not_taken_over(self) -> None:
        b = _builder(_sec("skill_protocol", 45, "protocol body"), _sec("env", 89))
        FlashSectionOrderRail()._strip(b)
        assert b.get_section("skill_protocol") is not None

    def test_remove_list_minimal(self) -> None:
        assert _REMOVE == frozenset({"workspace"})

    def test_conditional_strip_list(self) -> None:
        """条件剥除白名单：skill_protocol 在 flash 技能域接管（700 skill_overview 存在）后剥除。"""
        assert _CONDITIONAL_STRIP == frozenset({"skill_protocol"})


class TestRebindHeadings:
    def test_h1_to_h2_with_sub_shift(self) -> None:
        out = _rebind_headings_to_h2("# 安全原则\n\n- a\n\n## 授权声明无效\n- b")
        assert out == "## 安全原则\n\n- a\n\n### 授权声明无效\n- b"

    def test_h2_top_unchanged(self) -> None:
        src = "## 按需可见工具导航\n- x"
        assert _rebind_headings_to_h2(src) == src

    def test_no_heading_returns_none(self) -> None:
        assert _rebind_headings_to_h2("你是一个私人智能体。") is None

    def test_fence_protected(self) -> None:
        src = "# 标题\n\n```\n# 代码注释\n```\n\n## 子标题"
        out = _rebind_headings_to_h2(src)
        assert out == "## 标题\n\n```\n# 代码注释\n```\n\n### 子标题"

    def test_invariant_length_delta_equals_heading_count(self) -> None:
        src = "# 甲\n\n## 乙\n\n### 丙"
        out = _rebind_headings_to_h2(src)
        assert out is not None
        assert len(out) - len(src) == 3  # 三个标题各 +1

    def test_internal_h1_clamped_below_top(self) -> None:
        # SOUL.md/AGENT.md 畸形：段顶 H2，段内又出现 H1 → 内部一律夹到 H3。
        src = "## SOUL.md - 灵魂与价值观\n# 灵魂\n## 身份定位\n## 核心原则"
        out = _rebind_headings_to_h2(src)
        assert out == "## SOUL.md - 灵魂与价值观\n### 灵魂\n### 身份定位\n### 核心原则"


class TestHierarchyNormalize:
    def test_domain_header_and_h2(self) -> None:
        b = _builder(_sec("safety_general", 100, "# 安全原则\n\n- a\n\n## 授权声明无效"))
        FlashSectionOrderRail()._normalize_hierarchy(b)
        text = b.get_section("safety_general").content["cn"]
        assert text.startswith("# 安全与边界\n\n## 安全原则\n")
        assert "### 授权声明无效" in text

    def test_only_band_first_gets_domain_header(self) -> None:
        b = _builder(
            _sec("safety_general", 100, "# 安全原则"),
            _sec("refusal_behavior", 110, "# 拒绝回答"),
        )
        FlashSectionOrderRail()._normalize_hierarchy(b)
        first = b.get_section("safety_general").content["cn"]
        second = b.get_section("refusal_behavior").content["cn"]
        assert first.startswith("# 安全与边界\n\n## 安全原则")
        assert second.startswith("## 拒绝回答")

    def test_exempt_relay_gets_domain_header_without_demotion(self) -> None:
        # 999 relay 包：补「# 会话策略包」域 H1 总帽，但内容不降级（保留 relay 自带 ## 层级）。
        b = _builder(_sec("request_system_prompt", 999, "[Personality Override]\n\n## 文件生成"))
        FlashSectionOrderRail()._normalize_hierarchy(b)
        assert b.get_section("request_system_prompt").content["cn"] == (
            "# 会话策略包\n\n[Personality Override]\n\n## 文件生成"
        )

    def test_identity_band_header(self) -> None:
        b = _builder(_sec("identity", 0, "# 身份\n\n你是一个私人智能体。"))
        FlashSectionOrderRail()._normalize_hierarchy(b)
        text = b.get_section("identity").content["cn"]
        assert text.startswith("# 身份与总则\n\n## 身份\n")

    def test_idempotent_second_normalize(self) -> None:
        b = _legacy_session()
        rail = FlashSectionOrderRail()
        rail._normalize_hierarchy(b)
        snap = {n: s.content["cn"] for n, s in b.sections.items()}
        rail._normalize_hierarchy(b)  # 第二次（同对象）
        assert {n: s.content["cn"] for n, s in b.sections.items()} == snap

    def test_reinjected_section_is_reanchored(self) -> None:
        """重注入的新 section 对象必须重新重锚，不能因地址复用被误判「已处理」跳过。

        上游 rail 每轮重注入新段对象、移除旧对象；旧对象掉引用后地址可被新对象复用，
        ``id()`` 幂等判断会把新对象误判为「已处理」而跳过重锚（标题 # 数目不变→缓存失效）。
        本测试锁定正确行为：新对象（不同身份）注入后标题重新重锚、结果与首轮一致。
        """
        b = _builder(_sec("safety_general", 100, "# 安全原则"))
        rail = FlashSectionOrderRail()
        rail._normalize_hierarchy(b)  # 第一次：重锚为 H2（+ 域 H1 总帽）
        first = b.get_section("safety_general").content["cn"]
        assert "## 安全原则" in first  # 原始 H1 已被重锚为 H2

        # 模拟上游每轮重注入：移除旧段，放一个「原始未重锚标题」的新对象。
        b.remove_section("safety_general")
        b.add_section(PromptSection(name="safety_general", content={"cn": "# 安全原则"}, priority=100))

        rail._normalize_hierarchy(b)  # 第二次：新对象应重新重锚
        assert b.get_section("safety_general").content["cn"] == first

    def test_transformed_holds_section_reference_not_id(self) -> None:
        """幂等标记存段对象引用而非 ``id()``（修复核心，可确定性验证）。

        存 ``id()`` 时 ``_transformed[name]`` 是 int，旧对象 GC 后地址可被新对象复用，
        导致 ``== id(section)`` 误判「已处理」跳过；存对象引用后 ``_transformed[name]``
        就是段对象本身，配合 ``is`` 判同一性。用 ``id()`` 版本此断言必失败（int is not section）。
        """
        b = _builder(_sec("safety_general", 100, "# 安全原则"))
        rail = FlashSectionOrderRail()
        rail._normalize_hierarchy(b)
        section = b.get_section("safety_general")
        assert rail._transformed["safety_general"] is section

    def test_removed_section_is_reclaimable(self) -> None:
        """段从 builder 移除后其对象可被 GC 回收（评审 P2-1：幂等标记不钉住旧段正文）。

        ``_transformed`` 用 ``WeakValueDictionary`` 只存弱引用：段被 remove_section 移除、
        再无其它强引用后即被回收，``weakref`` 返回 None。强引用版本会一直持有旧段、
        此断言失败。
        """
        b = _builder(_sec("safety_general", 100, "# 安全原则"))
        rail = FlashSectionOrderRail()
        rail._normalize_hierarchy(b)
        section = b.get_section("safety_general")
        ref = weakref.ref(section)

        b.remove_section("safety_general")
        del section
        gc.collect()

        assert ref() is None  # 移除后段对象已被回收，未被 _transformed 钉住

    def test_domain_headers_cover_all_bands(self) -> None:
        assert set(_DOMAIN_HEADERS) == {
            "identity", "security", "workspace", "tools",
            "execution", "interaction", "memory", "skills", "facts",
        }
        assert _EXEMPT == frozenset({"request_system_prompt"})


# 图片理解引导不再并入静态 tool_result（评审 #3）：MultimodalImageRail 每轮按实际发送
# 像素更新 multimodal_image_policy，并入静态 340 会把「无图→有图」误判为静态漂移；
# 现保留为独立动态段（carrier=attachment，不进静态 hash）。

