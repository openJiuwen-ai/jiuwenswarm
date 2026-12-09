# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""FlashSkillRail —— 7xx 技能域常驻重组（点 5 技能检索翻牌）。

把 flash 原生 ``SkillUseRail`` 钉死 ALL 模式产出的全量 ``skills`` 段（约 10,772 字符）
换成五段常驻规则 + 精简清单：

- 700 技能总则（存在方式 / 发现路径 / 触发语义）
- 710 技能选择与互斥（互斥组 / 不误替换条款）
- 720 技能加载规则（入口统一 skill_tool + 强约束前置 + 经验查询/加载正文块）
- 730 技能执行规范（执行纪律 9 条；取自 skill_protocol 段抽取，⚠️ 并入第 9 条）
- 740 技能清单（manifest.yaml 启用集：名称 + 一句话描述，~5k）

740 数据源 = manifest.yaml 的 ``default_enabled: true`` 条目（部署侧 relay 技能仓，
只读、不改 relay）。manifest 缺失/解析失败时回退到实际已加载且允许执行的技能
（``fallback_skills_provider``），并把 manifest 未覆盖的本地技能合并进清单，避免私有
技能随接管消失；两者皆空时按 ``search_skill`` 工具的实际可见性（``react.disabled_tools``）
决定是否提示走 ``search_skill`` 检索（不可见时提示改用基础工具完成，避免引导到不在工具面的工具）。

750 加速通道（skill_turbo_guide）由 FlashTurboPromptRail 注入、FlashSectionOrderRail
收口到 750；shared ``skill_protocol`` 段在 flash 技能域接管成功后被收口器剥除
（710 已并入其加载块、730 已承载其执行规范）。
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any, Optional

import yaml

from openjiuwen.core.single_agent.rail.base import AgentCallbackContext
from openjiuwen.harness.prompts import PromptSection
from openjiuwen.harness.prompts.sections import SectionName
from openjiuwen.harness.rails import SkillUseRail
from openjiuwen.harness.rails.base import DeepAgentRail

from jiuwenswarm.agents.harness.flash.prompt.content.skill import (
    _CHOICE_CN,
    _CHOICE_EN,
    _EXECUTION_RULES_CN,
    _EXECUTION_RULES_EN,
    _LOADING_CN,
    _LOADING_EN,
    _OVERVIEW_CN,
    _OVERVIEW_CN_NO_SEARCH,
    _OVERVIEW_EN,
    _OVERVIEW_EN_NO_SEARCH,
)
from jiuwenswarm.agents.harness.flash.prompt.content.skill_protocol import (
    _strip_todo_rules,
)

logger = logging.getLogger(__name__)

# 段号即 priority（sections.py 7xx 带）。
_SECTION_OVERVIEW = "skill_overview"
_SECTION_LOADING = "skill_loading"
_SECTION_CHOICE = "skill_selection_policy"
_SECTION_EXECUTION = "skill_execution_rules"
_SECTION_CATALOG = "skill_catalog"

_PRIORITY_OVERVIEW = 700
_PRIORITY_CHOICE = 710   # 技能选择（先选）
_PRIORITY_LOADING = 720  # 技能加载（后加载）
_PRIORITY_EXECUTION = 730
_PRIORITY_CATALOG = 740

_MANIFEST_FILENAME = "manifest.yaml"

_DEFAULT_DESCRIPTION_MAX_LENGTH = 800
_DEFAULT_MAX_ENTRIES = 50


def _load_enabled_skills(manifest_path: Path) -> list[tuple[str, str]] | None:
    """读取 manifest.yaml，返回 ``default_enabled: true`` 的 ``(name, description)`` 列表。

    只读、不抛。返回 ``None`` 表示**解析失败/结构异常**（上层据此回退到原生
    skills 段）；返回 ``[]`` 表示**解析成功但没有启用技能**（上层照常接管，
    注入空清单）。二者必须区分，不能像旧版那样都用空列表表示失败——否则上层
    无法判断该回退还是接管。
    """
    try:
        text = manifest_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError:
        return None

    if not isinstance(data, dict):
        return None
    skills = data.get("skills")
    if not isinstance(skills, dict):
        return None

    enabled: list[tuple[str, str]] = []
    for name, meta in skills.items():
        if not isinstance(name, str) or not name.strip():
            continue
        if not isinstance(meta, dict) or not meta.get("default_enabled"):
            continue
        description = meta.get("description")
        if not isinstance(description, str):
            description = ""
        enabled.append((name.strip(), _one_line(description)))
    return enabled


def _one_line(text: str) -> str:
    """折叠换行/缩进为单行空格（YAML 折叠/块标量都压成一行描述）。"""
    return " ".join(text.split())


def _truncate(text: str, cap: int) -> str:
    if len(text) <= cap:
        return text
    return f"{text[:cap]}…"


_EN_SPLIT_RE = re.compile(r"\s+EN\s*:\s*")
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[。！？!?；;])\s*")
# 流程句：属于 SKILL.md 执行细节，不应占用清单里的「能力 + 触发词 + 限制」预算。
_PROCEDURE_RE = re.compile(
    r"加载方式|加载后|环境预检|source\s+manifest|scenario_router|builder|校验管线|"
    r"交付执行|route\s*→|→\s*manifest|输出模板|安装依赖|逐字照抄|"
    r"office_claw_load_skill|relative_file_path",
    re.IGNORECASE,
)
# 保留标记：限制/触发词/场景/首句能力块——即使句内提到流程词（如「禁止绕过」块里的
# builder/校验管线）也必须保留，否则会把「反绕过」护栏误删。
_KEEP_MARKER_RE = re.compile(r"【(?:强制·第一步|禁止|触发词|固定)")


def _catalog_excerpt(description: str, max_chars: int) -> str:
    """把 manifest 描述压成「能力 + 触发词 + 限制」的清单摘录。

    与 ``_truncate`` 的差异：不按字符硬切。先剥掉末尾 ``EN`` 双语重复，再丢弃
    「加载方式 / 执行管线」等流程句（它们属于 SKILL.md，模型加载后自会看到），
    只保留能力句、触发词与限制；仍超预算时才退回 ``_truncate`` 兜底。这样像
    xlsx-craft 这类「触发词落在描述尾部」的技能，触发信号不会被截掉。
    """
    if not description:
        return ""
    text = _EN_SPLIT_RE.split(description, maxsplit=1)[0].strip()
    sentences = [s.strip() for s in _SENTENCE_SPLIT_RE.split(text) if s.strip()]
    kept = [
        s for s in sentences
        if _KEEP_MARKER_RE.search(s) or not _PROCEDURE_RE.search(s)
    ]
    result = " ".join(kept).strip()
    if not result:
        return _truncate(text, max_chars)
    return result if len(result) <= max_chars else _truncate(result, max_chars)

class FlashSkillRail(DeepAgentRail):
    """把原生全量 skills 段翻牌为 700/710/720/730(执行规范)/740(清单)。"""

    # 必须在 SkillUseRail 之后执行：SkillUseRail 每次模型调用重建原生 skills 段，
    # 本 rail 要在其后把它撤下并换成 700–730，否则模型同时看到两份技能提示。
    priority = SkillUseRail.priority - 1
    inherit_to_subagents = False

    def __init__(
        self,
        *,
        manifest_path: Optional[str | Path] = None,
        skills_dirs: Optional[list[str]] = None,
        catalog_description_max_length: int = _DEFAULT_DESCRIPTION_MAX_LENGTH,
        catalog_max_entries: int = _DEFAULT_MAX_ENTRIES,
        fallback_skills_provider: Any = None,
        config_provider: Any = None,
        disabled_tools_provider: Any = None,
    ) -> None:
        super().__init__()
        self._manifest_path = Path(manifest_path) if manifest_path else None
        self._skills_dirs: list[Path] = [Path(p) for p in (skills_dirs or [])]
        if catalog_description_max_length < 1:
            raise ValueError("skill-catalog: catalog_description_max_length 必须 >= 1")
        if catalog_max_entries < 1:
            raise ValueError("skill-catalog: catalog_max_entries 必须 >= 1")
        self._description_max_length = catalog_description_max_length
        self._max_entries = catalog_max_entries
        self._fallback_skills_provider = fallback_skills_provider
        self._config_provider = config_provider
        self._disabled_tools_provider = disabled_tools_provider

        self._system_prompt_builder: Any = None
        # 缓存清单路径与解析结果；manifest 属于部署配置，会话内不变。解析结果按
        # (mtime_ns, size) 缓存，避免每次 before_model_call 同步重读/重解析大文件。
        self._resolved_manifest: Optional[Path] = None
        self._manifest_missing: bool = False
        self._enabled_cache: Optional[tuple[tuple[int, int], list[tuple[str, str]]]] = None

    def _search_skill_visible(self) -> bool:
        """search_skill 是否对模型可见（未在 react.disabled_tools 黑名单）。

        提示词里的 search_skill 引导应跟随 search_skill 工具的实际可见性，而不是
        flash.skill_selection.enabled——那个开关管的是 search_installed_skills
        本地检索，与 search_skill 是两个不同的工具。
        """
        provider = self._disabled_tools_provider
        if provider is None:
            return False
        try:
            disabled = set(provider() or [])
            return "search_skill" not in disabled
        except Exception as exc:
            logger.warning("[FlashSkillRail] disabled_tools provider failed: %s", exc)
            return False

    def _enabled_by_config(self) -> bool:
        """每轮现读 flash.skill_catalog.enabled（热重载同步）。provider 缺省时默认启用。"""
        provider = self._config_provider
        if provider is None:
            return True
        try:
            config = provider()
        except Exception:
            return True
        return bool(config.get("enabled", True)) if isinstance(config, dict) else True

    def _todo_disabled(self) -> bool:
        """每轮现读禁用工具集，判断 todo 是否被禁（provider 缺省时 false，保持旧行为）。"""
        provider = self._disabled_tools_provider
        if provider is None:
            return False
        try:
            return "todo" in set(provider() or ())
        except Exception:
            return False

    def init(self, agent: Any) -> None:
        self._system_prompt_builder = getattr(agent, "system_prompt_builder", None)

    def uninit(self, agent: Any) -> None:
        self._system_prompt_builder = None

    async def before_model_call(self, ctx: AgentCallbackContext) -> None:
        builder = getattr(ctx.agent, "system_prompt_builder", None) or self._system_prompt_builder
        if builder is None:
            return
        self._system_prompt_builder = builder

        if not self._enabled_by_config():
            # 禁用：撤下本 rail 注入的 700–740 五段、不再删原生 skills 段。
            for name in (
                _SECTION_OVERVIEW,
                _SECTION_LOADING,
                _SECTION_CHOICE,
                _SECTION_EXECUTION,
                _SECTION_CATALOG,
            ):
                builder.remove_section(name)
            return

        language = self._resolve_language()
        manifest = self._resolve_manifest()
        manifest_entries: list[tuple[str, str]] | None = None
        if manifest is not None:
            manifest_entries = self._load_enabled_skills_cached(manifest)
            if manifest_entries is None:
                logger.warning(
                    "FlashSkillRail: manifest 解析失败（%s），回退本地已加载技能生成清单",
                    manifest,
                )

        # 评审 #3：manifest 缺失/解析失败时用实际已加载技能兜底；manifest 存在但
        # 未覆盖的本地技能合并进清单，避免私有技能随接管消失。
        fallback = self._fallback_skills()
        if manifest_entries is None:
            enabled = fallback if fallback else None
        else:
            names = {n for n, _ in manifest_entries}
            extra = [(n, d) for n, d in fallback if n not in names]
            enabled = list(manifest_entries) + extra

        # 撤下原生全量 skills 段（SkillUseRail 本轮已重建）。原生段在无技能命中时
        # 提示「用 read_file 读 SKILL.md」，与 skill_protocol「禁止 read_file、只走
        # skill_tool」直接冲突——故无论 manifest 是否可用都接管：700/710/720 规则段
        # 与 manifest 无关、恒注入，只有 730 清单依赖 manifest（缺失时注入空清单提示）。
        builder.remove_section(SectionName.SKILLS)

        # 720 技能加载：flash 自有完整正文（含经验查询前置，已从 shared skill_protocol 剥离）。
        loading_base = _LOADING_CN if language == "cn" else _LOADING_EN

        # 730 技能执行规范：flash 自有 9 条执行纪律（⚠️ 已并入第 9 条）。
        execution_rules = _EXECUTION_RULES_CN if language == "cn" else _EXECUTION_RULES_EN

        if self._search_skill_visible():
            overview = _OVERVIEW_CN if language == "cn" else _OVERVIEW_EN
        else:
            overview = _OVERVIEW_CN_NO_SEARCH if language == "cn" else _OVERVIEW_EN_NO_SEARCH
        builder.add_section(PromptSection(
            name=_SECTION_OVERVIEW,
            content={language: overview},
            priority=_PRIORITY_OVERVIEW,
        ))
        builder.add_section(PromptSection(
            name=_SECTION_LOADING,
            content={language: loading_base},
            priority=_PRIORITY_LOADING,
        ))
        builder.add_section(PromptSection(
            name=_SECTION_CHOICE,
            content={language: _CHOICE_CN if language == "cn" else _CHOICE_EN},
            priority=_PRIORITY_CHOICE,
        ))
        # 730 技能执行规范：flash 自有 9 条执行纪律（已终态化）；todo 禁用时删规则 2。
        execution_header = (
            "# 技能执行规范（强制）\n\n"
            if language == "cn"
            else "# Skill Execution Protocol (Mandatory)\n\n"
        )
        if self._todo_disabled():
            neutralized = _strip_todo_rules(execution_rules, language)
            if neutralized is not None:
                execution_rules = neutralized
        builder.add_section(PromptSection(
            name=_SECTION_EXECUTION,
            content={language: execution_header + execution_rules},
            priority=_PRIORITY_EXECUTION,
        ))
        builder.add_section(PromptSection(
            name=_SECTION_CATALOG,
            content={language: self._render_catalog(enabled, language)},
            priority=_PRIORITY_CATALOG,
        ))

    def _resolve_manifest(self) -> Optional[Path]:
        if self._resolved_manifest is not None:
            return self._resolved_manifest
        if self._manifest_missing:
            return None

        candidates: list[Path] = []
        if self._manifest_path is not None:
            candidates.append(self._manifest_path)
        for skills_dir in self._skills_dirs:
            candidates.append(skills_dir / _MANIFEST_FILENAME)

        for candidate in candidates:
            if candidate.is_file():
                self._resolved_manifest = candidate
                return candidate

        self._manifest_missing = True
        return None

    def _load_enabled_skills_cached(self, manifest: Path) -> list[tuple[str, str]] | None:
        """按 (mtime, size) 缓存 ``_load_enabled_skills`` 的解析结果。

        解析失败（None）不缓存，下一轮重试；成功结果缓存到文件变化（部署侧更新
        manifest）为止，避免真实 manifest（16 万字符级）每轮同步重读重解析。
        """
        try:
            stat = manifest.stat()
            key = (stat.st_mtime_ns, stat.st_size)
        except OSError:
            # stat 失败交给底层 read_text 处理（同样返回 None）。
            return _load_enabled_skills(manifest)

        cached = self._enabled_cache
        if cached is not None and cached[0] == key:
            return cached[1]

        result = _load_enabled_skills(manifest)
        if result is not None:
            self._enabled_cache = (key, result)
        return result

    def _resolve_language(self) -> str:
        lang = getattr(self._system_prompt_builder, "language", None) or "cn"
        return "cn" if lang in ("cn", "zh") else "en"

    def _fallback_skills(self) -> list[tuple[str, str]]:
        """从 fallback provider 取实际已加载技能 (name, description)（评审 #3）。"""
        provider = self._fallback_skills_provider
        if provider is None:
            return []
        try:
            result = provider()
        except Exception as exc:
            logger.warning("[FlashSkillRail] fallback skills provider failed: %s", exc)
            return []
        if not result:
            return []
        return [(str(n), str(d or "")) for n, d in result]

    def _render_catalog(self, enabled: list[tuple[str, str]] | None, language: str) -> str:
        header = (
            "# 技能清单\n\n已启用的技能（名称 + 一句话说明）。需要用某个技能时，"
            "用 skill_tool 加载其 SKILL.md。\n"
            if language == "cn"
            else "# Skill Catalog\n\nEnabled skills (name + one-line description). "
            "Load a skill's SKILL.md through skill_tool when you need it.\n"
        )
        search_on = self._search_skill_visible()
        if enabled is None:
            if language == "cn":
                note = (
                    "当前技能清单不可用（manifest.yaml 缺失或解析失败）。"
                    "需要用技能时，先用 search_skill 检索，再经 skill_tool 加载。"
                    if search_on
                    else "当前技能清单不可用（manifest.yaml 缺失或解析失败）。"
                    "请用基础工具完成当前任务。"
                )
            else:
                note = (
                    "The skill catalog is unavailable (manifest.yaml missing or unparsable). "
                    "To use a skill, search with search_skill first, then load it via skill_tool."
                    if search_on
                    else "The skill catalog is unavailable (manifest.yaml missing or unparsable). "
                    "Complete the task with base tools."
                )
            return header + note
        if not enabled:
            if language == "cn":
                note = (
                    "当前没有默认启用的技能（manifest.yaml 中 default_enabled 均为关闭）。"
                    "需要用技能时，先用 search_skill 检索，再经 skill_tool 加载。"
                    if search_on
                    else "当前没有默认启用的技能（manifest.yaml 中 default_enabled 均为关闭）。"
                    "请用基础工具完成当前任务。"
                )
            else:
                note = (
                    "No skills are enabled by default (all default_enabled entries are off). "
                    "To use a skill, search with search_skill first, then load it via skill_tool."
                    if search_on
                    else "No skills are enabled by default (all default_enabled entries are off). "
                    "Complete the task with base tools."
                )
            return header + note
        shown = enabled[: self._max_entries]
        hidden = len(enabled) - len(shown)
        lines = [header]
        for name, description in shown:
            desc = _catalog_excerpt(description, self._description_max_length) if description else ""
            lines.append(f"- {name}: {desc}" if desc else f"- {name}")
        if hidden > 0:
            if search_on:
                tail = (
                    f"\n其余 {hidden} 个技能未列出，需要时用 search_skill 检索。"
                    if language == "cn"
                    else f"\nThe other {hidden} skills are not listed; use search_skill to find them."
                )
            else:
                tail = (
                    f"\n以下仅展示前 {self._max_entries} 条，其余 {hidden} 个未列出。"
                    if language == "cn"
                    else (
                        f"\nOnly the first {self._max_entries} skills are shown; "
                        f"the other {hidden} are not listed."
                    )
                )
            lines.append(tail)
        return "\n".join(lines)


__all__ = [
    "FlashSkillRail",
    "_load_enabled_skills",
    "_one_line",
    "_truncate",
]
