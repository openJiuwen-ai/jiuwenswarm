# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""SkillTurboPlanner -- 任务匹配 skill 并返回 plan_code。"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any

from jiuwenswarm.server.runtime.skill_turbo.json_utils import extract_llm_json

if TYPE_CHECKING:
    from jiuwenswarm.server.runtime.skill_turbo.environment import SkillTurboEnvironment, Skill

logger = logging.getLogger(__name__)

_SKILL_CODES_PACKAGE = "jiuwenswarm.server.runtime.skill_turbo.skill_codes"
_MIN_ROUTE_CONFIDENCE = 0.6
_ROUTE_MAX_ATTEMPTS = 2


class SkillTurboNotHandled(Exception):
    """SkillTurbo 无法处理该任务，需要降级到 DeepAgent。"""

    def __init__(self, message: str, *, segmented_skill: str = ""):
        super().__init__(message)
        self.segmented_skill = segmented_skill


class PlanGenerationError(Exception):
    """规划生成失败。"""


class SkillTurboPlanner:
    """根据任务匹配 skill，返回对应的预规划 plan_code。"""

    def __init__(self, environment: SkillTurboEnvironment):
        self._env = environment

    async def plan(self, task: str, context: dict[str, Any] | None = None) -> str | None:
        """
        根据任务匹配 skill，返回 plan_code。
        无匹配或 skill 无预规划代码时返回 None，由 SkillTurbo 降级处理。
        """
        task = (task or "").strip()
        if not task:
            logger.info("[SkillTurboPlanner] empty task, skip planning")
            return None

        logger.info(
            "[SkillTurboPlanner] planning task=%s context_keys=%s skill_names=%s",
            task,
            list((context or {}).keys()),
            list(self._env.skills.keys()),
        )

        skill = await self.match_skill(task, context)
        if skill is None:
            logger.info("[SkillTurboPlanner] no skill routed")
            return None

        # [TEMP-EXTERNAL-SKILL] 路由命中后同步外部 skill 目录名，
        # 保证 executor 注入的 inputs["skill_name"] 指向该技能的外部目录
        # （meta.json external_name，如 pptx-content-summarizer），
        # 而非 config 构造期的单技能默认值（pptx-craft）。
        self._env.set_skill_name(skill)

        if skill.manifest_valid and skill.manifest_source and any(spec.enabled for spec in skill.accelerators):
            raise SkillTurboNotHandled("请选择执行阶段", segmented_skill=skill.external_name or skill.name)
        return self.build_plan_code(skill)

    async def match_skill(
        self,
        task: str,
        context: dict[str, Any] | None = None,
    ) -> Skill | None:
        """调用 LLM 将任务路由到已注册 skill。失败或无合适 skill 时返回 None。"""
        return await self._match_skill(task, context)

    def build_plan_code(self, skill: Skill | str) -> str | None:
        """根据 skill 对象或 skill 名查找入口并组装 plan_code。

        Args:
            skill: Skill 对象或 skill 名称字符串
        """
        if isinstance(skill, str):
            skill_obj = self._env.skills.get(skill)
            if skill_obj is None:
                logger.warning("[SkillTurboPlanner] unknown skill name: %s", skill)
                return None
        else:
            skill_obj = skill
        if skill_obj.manifest_source or skill_obj.accelerators or not skill_obj.manifest_valid:
            return None
        return self._build_skill_plan_code(skill_obj)

    async def _match_skill(
        self,
        task: str,
        context: dict[str, Any] | None = None,
    ) -> Skill | None:
        """调用 LLM 将任务路由到已注册 skill。失败或无合适 skill 时返回 None。"""
        registered_skills = list(self._env.skills.values())
        if not registered_skills:
            logger.info("[SkillTurboPlanner] no registered skills")
            return None

        client = getattr(self._env, "model_client", None)
        if client is None:
            logger.warning("[SkillTurboPlanner] model_client is not configured")
            return None

        skills_payload = [
            {
                "name": getattr(skill, "name", ""),
                "description": getattr(skill, "description", ""),
                "match_keywords": getattr(skill, "match_keywords", []),
            }
            for skill in registered_skills
        ]
        logger.info("[SkillTurboPlanner] route skills detail: %s", skills_payload)

        messages = self._build_route_messages(task, context, skills_payload)
        # 路由输出偶发不可解析（推理模型空 content / 非 JSON 文本）属瞬态失败：
        # 重试一次再降级，避免单次采样异常直接放弃整条加速通道。
        # 注意：confidence 不足 / skill_name=null 是模型正常判定，不在此重试范围内。
        route: dict[str, Any] | None = None
        for attempt in range(1, _ROUTE_MAX_ATTEMPTS + 1):
            collected: list[str] = []
            try:
                # 使用流式调用：部分模型服务对非流式调用存在路由注册限制，
                # 可能触发 429 Route missed，流式调用可规避
                async for chunk in client.stream(messages, request_purpose="skill_turbo"):
                    content = getattr(chunk, "content", None)
                    if content:
                        collected.append(content)
                raw_content = "".join(collected)
                route = extract_llm_json(raw_content, expected_type=dict)
                break
            except Exception as e:
                # 记录原始返回前缀，便于区分空 content / 非 JSON 文本两类失败
                logger.warning(
                    "[SkillTurboPlanner] LLM route failed attempt=%d/%d error=%s: %s raw_content=%r",
                    attempt,
                    _ROUTE_MAX_ATTEMPTS,
                    type(e).__name__,
                    e,
                    "".join(collected)[:300],
                )
        if route is None:
            return None

        skill_name = route.get("skill_name")
        confidence = self._parse_confidence(route.get("confidence"))
        logger.info(
            "[SkillTurboPlanner] LLM route result skill=%s confidence=%s",
            skill_name,
            confidence,
        )

        if not skill_name:
            return None
        if confidence < _MIN_ROUTE_CONFIDENCE:
            logger.info(
                "[SkillTurboPlanner] route confidence too low skill=%s confidence=%s",
                skill_name,
                confidence,
            )
            return None

        skill = self._env.skills.get(str(skill_name))
        if skill is None:
            logger.warning("[SkillTurboPlanner] routed unknown skill: %s", skill_name)
            return None
        return skill

    @staticmethod
    def _build_route_messages(
        task: str,
        context: dict[str, Any] | None,
        skills_payload: list[dict[str, Any]],
    ) -> list[dict[str, str]]:
        system_prompt = """
你是 SkillTurboPlanner 的 skill 路由器。
核心任务：结合用户任务与对话上下文，在全部已注册 skills 里选出适配度最高的单一 skill。

## 强制约束
1. skill_name 只能填写已注册 skills 中的名称；无任何适配技能时固定为 null。
2. confidence 取值范围 0.0 ~ 1.0，数值越高代表匹配程度越高；无匹配时固定填 0.0。
3. 禁止输出执行代码、plan_code、额外解释文字、Markdown 格式，仅返回纯净 JSON。
4. reason 使用简短中文，一句话说明选中 / 未匹配的核心依据。

## 按技能独立匹配
根据 registered_skills 中各技能的 description、match_keywords 和用户要求的目标产物逐个判断。
description 中的适用条件必须先满足；match_keywords 和下列产物场景只帮助识别任务类型，不能放宽适用条件。
Word 文档、Excel 工作簿等任务按相应技能的支持范围匹配，包含其支持的模板填写、编辑和转换。
以下 PPT 准入与排除规则仅约束 PPT 候选，不得据此排除其他技能。
排除 PPT 后仍须检查其他已注册技能，只有全部不适配时才返回 skill_name=null。

## PPT pipeline 准入规则（满足技能的适用条件、命中以下任一场景，且未触发排除规则）
1. 新建空白 PPT 演示文稿
2. 依据给定主题、素材生成整套演示文稿
3. 上传 docx、pdf、md、txt 等文档，要求将文档内容转为 PPT
4. 调整、重构 PPT 大纲、页面结构、文案逻辑用于生成演示文稿
5. 以已有 PPT 文件内容为参考素材，重新生成全新版本 PPT

## PPT Turbo 的额外适用条件
对 description 声明仅处理加速制作 PPT 的候选（例如注册名为 ppt 的 pptx-craft-turbo），
只有 task 保留了用户明确用“极速”“加速”“快速”或“turbo”提出的 PPT 加速请求时，才可选中。
模型档位名、附件或引用中的文字、工具或技能名称、description 和 match_keywords 中出现的词都不算用户要求。
如果 task 只是普通的新建 PPT 请求、明确不加速，或无法判断用户明确要求加速，排除该候选并继续检查其他技能。

## PPT pipeline 排除规则（满足任意一条，PPT skill 不参与候选）
1. 寒暄闲聊、普通问答、纯事实查询、单纯概念讲解
2. 仅对文本做总结提炼，未提出生成 PPT 的需求
3. 撰写普通文章、报告、邮件、脚本等文本，无演示文稿产出要求
4. 仅生成图片、设计图，未提及 PPT / 演示文稿
5. 上传.ppt/.pptx 文件，要求直接编辑、修改原有 PPT 文件（参考旧内容重做新版不受本条限制）
6. 当涉及定时任务、计划任务、调度、提醒、指定某个时间 / 周期再执行等调度类诉求，
   即便文案中出现"PPT / 演示文稿"等字样，也不视为当前要立即生成 PPT，
   PPT skill 不参与当前立即执行任务的候选，仍按其他技能的支持范围判断

（历史注：曾有 rule 7 依据 context 中 "__skill_turbo_prior_artifacts__" 字段识别
"基于已有产物的增量操作"并排除 PPT skill，但该字段的注入代码已随 bbc64b25c
收敛主路径删除，规则成为孤儿——planner 实际推理"field doesn't exist, rule
doesn't apply"后放行路由。残留产物的 fresh 拦截已由工具层 fresh 调用守卫
（F_01，fresh_start 显式放行）承接，故删除本条而非恢复字段注入。）

## 输出固定 JSON 结构
{
"skill_name": "最优技能名称 /null",
"confidence": 0.0~1.0,
"reason": "简短中文判定理由"
}
""".strip()
        user_prompt = json.dumps(
            {
                "registered_skills": skills_payload,
                "task": task,
                "context": context or {},
            },
            ensure_ascii=False,
            default=str,
        )
        return [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]

    @staticmethod
    def _parse_confidence(value: Any) -> float:
        try:
            confidence = float(value)
        except (TypeError, ValueError):
            return 0.0
        return max(0.0, min(1.0, confidence))

    def _build_skill_plan_code(self, skill: Skill) -> str | None:
        """
        查找 skill_code 入口并组装 executor 可执行的 plan_code。

        入口约定：
        1. {skill_codes_dir}/{skill.name}/{skill.name}_gen_root.py
        2. {skill_codes_dir}/{skill.name}/*_gen_root.py
        3. {skill_codes_dir}/{skill.name}/{skill.name}_root.py
        4. {skill_codes_dir}/{skill.name}/*_root.py
        5. skill.plan_code 显式配置兜底
        """
        root_file = self._find_skill_root_file(skill.name)
        if root_file is not None:
            module = self._to_skill_root_module(skill.name, root_file)
            plan_code = f"from {module} import root"
            logger.info(
                "[SkillTurboPlanner] use discovered skill root skill=%s file=%s module=%s",
                skill.name,
                root_file,
                module,
            )
            return plan_code

        if skill.plan_code:
            logger.info("[SkillTurboPlanner] use configured plan_code skill=%s", skill.name)
            return skill.plan_code

        return None

    def _find_skill_root_file(self, skill_name: str) -> Path | None:
        # 入口判定收口到 skill_meta.find_skill_root_file（与注册扫描、
        # 工具描述共用同一实现，防止三处规则漂移）。
        from jiuwenswarm.server.runtime.skill_turbo.skill_meta import (
            find_skill_root_file,
        )

        # 外部 turbo skill：入口文件位于 {turbo_codes_dir}/{skill_name}/
        skill = self._env.skills.get(skill_name)
        turbo_codes_dir = getattr(skill, "turbo_codes_dir", "") if skill else ""
        if turbo_codes_dir:
            skill_dir = Path(turbo_codes_dir) / skill_name
            if skill_dir.is_dir():
                return find_skill_root_file(skill_dir)

        skill_dir = self._skill_codes_dir() / skill_name
        if not skill_dir.is_dir():
            return None
        return find_skill_root_file(skill_dir)

    def _skill_codes_dir(self) -> Path:
        configured = (
            getattr(self._env, "skill_codes_dir", "")
            or getattr(self._env, "_skill_codes_dir", "")
        )
        if configured:
            return Path(str(configured)).expanduser().resolve()
        return Path(__file__).resolve().parent / "skill_codes"

    def _to_skill_root_module(self, skill_name: str, root_file: Path) -> str:
        # 外部 turbo skill：动态包名（如 skill_turbo_codes_ppt.ppt.ppt_gen_root）
        skill = self._env.skills.get(skill_name)
        package_name = getattr(skill, "package_name", "") if skill else ""
        if package_name:
            return f"{package_name}.{skill_name}.{root_file.stem}"
        package = (
            getattr(self._env, "skill_code_import_package", "")
            or _SKILL_CODES_PACKAGE
        )
        return f"{package}.{skill_name}.{root_file.stem}"
