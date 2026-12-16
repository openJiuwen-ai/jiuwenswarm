# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""沙箱技能的装配辅助。

脑手分离部署下，扩展经 ``SkillMetaSourceExtension`` 提供沙箱技能的元数据（name +
description，无路径）。本模块在装配期按「是否注册了这样的扩展」决定要不要给 agent-core
``SkillUseRail`` 一个 provider；provider 每次被取条目时都先向扩展重新获取清单，再按部署
推导出技能目录。

没有注册扩展、或者 agent-core 不支持时，构造函数返回 ``None``；调用方据此不传新参数，
技能组件保持纯本地扫盘，行为与没有这项能力时完全一致。
"""

from __future__ import annotations

import inspect
import logging
from pathlib import Path
from typing import Any, Callable

from jiuwenswarm.extensions.sdk.skill_meta import SkillMeta

logger = logging.getLogger(__name__)

#: agent-core ``SkillUseRail`` 接受技能元数据条目的构造参数名。
_SKILL_META_PROVIDER_PARAM = "skill_meta_provider"

_unsupported_warned = False


def _registry():
    """返回扩展注册表；扩展系统尚未初始化时返回 ``None``。"""
    try:
        from jiuwenswarm.extensions.registry import ExtensionRegistry

        return ExtensionRegistry.get_instance()
    except RuntimeError:
        # 扩展系统尚未初始化：没有沙箱技能，不是错误。
        return None


def has_skill_meta_source() -> bool:
    """是否有扩展注册了沙箱技能清单；读取失败时按没有处理。"""
    try:
        registry = _registry()
        return registry is not None and registry.has_skill_meta_source()
    except Exception:  # noqa: BLE001 — 注册表读取失败不得影响本地技能装配
        logger.warning("[remote_skills] read skill meta sources failed", exc_info=True)
        return False


def refresh_registered_skill_meta() -> list[SkillMeta]:
    """触发一次沙箱技能清单刷新并返回当前生效的清单；扩展系统尚未初始化时返回空列表。

    刷新在注册表的后台线程里进行，这里立即返回当前清单，不等待扩展取数——调用方
    （``SkillUseRail`` 每轮对话刷新技能列表时经 provider 走到这里）跑在事件循环线程上，
    慢扩展不会阻塞任何会话；新清单写好后从下一轮对话起生效。单个扩展取数失败或超时时
    注册表沿用它的上一份清单，这里不会因此拿到残缺的清单。
    """
    try:
        registry = _registry()
        return [] if registry is None else registry.refresh_skill_meta()
    except Exception:  # noqa: BLE001 — 清单刷新失败不得影响本地技能装配
        logger.warning("[remote_skills] refresh skill meta failed", exc_info=True)
        return []


def list_registered_skill_meta() -> list[SkillMeta]:
    """返回当前生效的沙箱技能清单，不向扩展重新获取；读取失败时返回空列表。

    只读提示词用它读取本轮已经刷新过的清单。
    """
    try:
        registry = _registry()
        return [] if registry is None else registry.list_skill_meta()
    except Exception:  # noqa: BLE001 — 清单读取失败不得影响本地技能装配
        logger.warning("[remote_skills] list skill meta failed", exc_info=True)
        return []


def core_supports_skill_meta_provider() -> bool:
    """当前安装的 agent-core 能否按「技能根目录 + 名称」读取沙箱技能。

    只看一个条件：``SkillUseRail`` 接受技能元数据 provider。provider 条目从哪个位置读取由
    agent-core 自己决定，不靠这里给条目打标记：

    - 仍带 ``Skill.remote`` 字段的版本（agent-core dev-stable）：``SkillUseRail._merge_remote_skills``
      把每个 provider 条目复制为 ``remote=True``，按沙箱内路径读取；
    - 已去掉该字段的版本：所有技能统一经 sys_operation 读取，脑手分离下路由到沙箱。

    所以不以「``Skill`` 模型是否还有 ``remote`` 字段」作为门控：该字段在 dev-stable 上仍然
    存在，按它门控会让沙箱技能注入在当前依赖上整体失效。

    不支持时不注入条目并告警一次，技能组件保持纯本地扫盘。
    """
    try:
        from openjiuwen.harness.rails.skills.skill_use_rail import SkillUseRail
    except Exception:  # noqa: BLE001 — 导入失败等同于不支持
        return False
    try:
        params = inspect.signature(SkillUseRail.__init__).parameters
    except (TypeError, ValueError):
        return False
    return _SKILL_META_PROVIDER_PARAM in params


def _skill_meta_to_core_skill(meta: SkillMeta, skills_root: str | Path) -> Any:
    from openjiuwen.core.single_agent.skills.skill_manager import Skill

    # 目录按「技能根目录 + 名称」推导。脑手分离下 skills_root 是沙箱内路径（如
    # /workspace/skills），读取经 sys_operation 路由到沙箱；本地部署下是脑侧技能根
    # 目录。skill_tool 对目录统一按 POSIX 规则拼接（见 agent-core skill_paths.py）。
    return Skill(
        name=meta.name,
        description=meta.description,
        directory=Path(skills_root) / meta.name,
    )


def build_skill_meta_provider(
    skills_root: str | Path,
) -> Callable[[], list[Any]] | None:
    """构造喂给 ``SkillUseRail`` 的 provider；无需注入时返回 ``None``。

    只要有扩展注册了沙箱技能清单就返回 provider，哪怕它当前的清单是空的：清单在运行
    期间会变，启动时为空的扩展之后也可能提供技能。provider 每次被取条目时先向扩展重新
    获取清单（agent-core 每轮对话刷新技能列表时取一次），并返回新建的 ``Skill`` 对象，
    避免 agent-core 侧对条目的改写影响注册表里的清单。
    """
    global _unsupported_warned

    if not has_skill_meta_source():
        # 没有扩展提供沙箱技能清单：不传 provider，技能组件保持纯本地扫盘。
        return None
    if not core_supports_skill_meta_provider():
        if not _unsupported_warned:
            _unsupported_warned = True
            logger.warning(
                "[remote_skills] a skill meta source is registered but the installed "
                "agent-core cannot read sandbox skills by root directory (its SkillUseRail "
                "does not accept a skill meta provider); its skills are ignored. "
                "Upgrade agent-core to enable them",
            )
        return None

    def provider() -> list[Any]:
        return [
            _skill_meta_to_core_skill(meta, skills_root)
            for meta in refresh_registered_skill_meta()
        ]

    return provider


def list_read_only_skill_meta() -> list[SkillMeta]:
    """返回当前生效的沙箱技能清单，供只读提示词使用。

    脑手分离下所有沙箱技能目录都只读，因此返回全部条目（无需逐技能声明只读）。清单在
    本轮对话开始时已经由 provider 向扩展重新获取过，这里直接读取。

    只在 agent-core 支持技能元数据 provider 时返回条目：不支持时这些技能不会进入技能
    列表，单独提示它们的目录只读只会让模型困惑。
    """
    if not core_supports_skill_meta_provider():
        return []
    return list_registered_skill_meta()


__all__ = [
    "build_skill_meta_provider",
    "core_supports_skill_meta_provider",
    "has_skill_meta_source",
    "list_read_only_skill_meta",
    "list_registered_skill_meta",
    "refresh_registered_skill_meta",
]