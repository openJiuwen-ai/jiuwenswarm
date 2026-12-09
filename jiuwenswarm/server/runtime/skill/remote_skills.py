# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""远端（沙箱）技能的装配辅助。

脑手分离部署下，扩展经 ``SkillMetaSourceExtension`` 注册沙箱技能的元数据。本模块在装配期
读取这份冻结的清单，做成 agent-core ``SkillUseRail`` 需要的 provider，并识别 agent-core
是否具备相应能力。

agent-core 不支持、或者没有注册任何元数据时，下面的构造函数都返回 ``None``；调用方据此
不传新参数，技能组件保持纯本地扫盘，行为与没有这项能力时完全一致。
"""

from __future__ import annotations

import inspect
import logging
from pathlib import Path
from typing import Any, Callable

from jiuwenswarm.extensions.sdk.skill_meta import SkillMeta

logger = logging.getLogger(__name__)

#: agent-core ``SkillUseRail`` 接受远端技能条目的构造参数名。
_SKILL_META_PROVIDER_PARAM = "skill_meta_provider"
#: agent-core ``Skill`` 模型上标记远端条目的字段名。
_SKILL_REMOTE_FIELD = "remote"
#: agent-core ``SkillAuthorizationRail`` 接受远端技能探测器的构造参数名。
_REMOTE_SKILL_DETECTOR_PARAM = "remote_skill_detector"

_unsupported_warned = False
_detector_unsupported_warned = False


def list_registered_skill_meta() -> list[SkillMeta]:
    """返回扩展注册（冻结）的沙箱技能元数据；扩展系统未初始化或读取失败时返回空列表。"""
    try:
        from jiuwenswarm.extensions.registry import ExtensionRegistry

        return ExtensionRegistry.get_instance().list_skill_meta()
    except RuntimeError:
        # 扩展系统尚未初始化：没有远端技能，不是错误。
        return []
    except Exception:  # noqa: BLE001 — 清单读取失败不得影响本地技能装配
        logger.warning("[remote_skills] list skill meta failed", exc_info=True)
        return []


def core_supports_remote_skills() -> bool:
    """当前安装的 agent-core 是否支持远端技能条目。

    需要同时满足两点：``SkillUseRail`` 有 provider 参数，``Skill`` 模型有远端标记字段。
    只满足前者时，远端条目会被当成普通本地技能处理，所以按不支持对待。
    """
    try:
        from openjiuwen.core.single_agent.skills.skill_manager import Skill
        from openjiuwen.harness.rails.skills.skill_use_rail import SkillUseRail
    except Exception:  # noqa: BLE001 — 导入失败等同于不支持
        return False
    if _SKILL_REMOTE_FIELD not in getattr(Skill, "model_fields", {}):
        return False
    try:
        params = inspect.signature(SkillUseRail.__init__).parameters
    except (TypeError, ValueError):
        return False
    return _SKILL_META_PROVIDER_PARAM in params


def core_supports_remote_skill_detector() -> bool:
    """当前安装的 agent-core 授权闸门是否接受远端技能探测器。"""
    try:
        from openjiuwen.harness.rails.skills import skill_authorization_rail as module
    except Exception:  # noqa: BLE001 — 导入失败等同于不支持
        return False
    if not callable(getattr(module, "build_remote_skill_detector", None)):
        return False
    try:
        params = inspect.signature(module.SkillAuthorizationRail.__init__).parameters
    except (AttributeError, TypeError, ValueError):
        return False
    return _REMOTE_SKILL_DETECTOR_PARAM in params


def _skill_meta_to_core_skill(meta: SkillMeta) -> Any:
    from openjiuwen.core.single_agent.skills.skill_manager import Skill

    # ``Skill.directory`` 的类型是 ``Path``：在 Windows 上它会按宿主规则解析这个沙箱
    # 路径，但这不会影响发给沙箱的路径——agent-core 对远端技能（``remote=True``）统一
    # 用 POSIX 规则输出路径（见 agent-core ``harness/tools/skills/skill_paths.py``，
    # 由 test_skill_tool_remote.py 在各平台上验证）。
    return Skill(
        name=meta.name,
        description=meta.description,
        directory=Path(meta.sandbox_path),
        remote=True,
    )


def build_skill_meta_provider() -> Callable[[], list[Any]] | None:
    """构造喂给 ``SkillUseRail`` 的 provider；无需注入时返回 ``None``。

    provider 每次调用都返回新建的 ``Skill`` 对象，避免 agent-core 侧对条目的改写
    影响注册表里的冻结清单。
    """
    global _unsupported_warned

    metas = list_registered_skill_meta()
    if not metas:
        return None
    if not core_supports_remote_skills():
        if not _unsupported_warned:
            _unsupported_warned = True
            logger.warning(
                "[remote_skills] %d skill meta entries are registered but the installed "
                "agent-core does not support remote skills; they are ignored",
                len(metas),
            )
        return None

    def provider() -> list[Any]:
        return [_skill_meta_to_core_skill(meta) for meta in list_registered_skill_meta()]

    return provider


def build_remote_skill_detector(
    get_skills: Callable[[], Any],
) -> Callable[[str], bool] | None:
    """构造授权闸门用的远端技能探测器；agent-core 不支持时返回 ``None``。

    ``get_skills`` 返回当前的技能列表（通常是 ``SkillUseRail.skills_meta`` 的延迟读取），
    探测器据此判断某个技能名是否为远端技能。

    返回 ``None`` 表示当前 agent-core 不支持探测器（与"装配失败"区分：装配失败会抛出
    异常，由调用方记录）。存在已注册的沙箱技能时，不支持的情况只告警一次，说明闸门
    对它们会走"清单读不到"的放行分支。
    """
    global _detector_unsupported_warned

    if not core_supports_remote_skill_detector():
        if not _detector_unsupported_warned and list_registered_skill_meta():
            _detector_unsupported_warned = True
            logger.warning(
                "[remote_skills] the installed agent-core does not support the remote "
                "skill detector; remote skills go through the gate's "
                "'manifest unresolved' release branch"
            )
        return None
    from openjiuwen.harness.rails.skills.skill_authorization_rail import (
        build_remote_skill_detector as _core_build,
    )

    return _core_build(get_skills)


def list_read_only_skill_meta() -> list[SkillMeta]:
    """返回声明为只读的沙箱技能元数据，供只读提示词使用。

    只在 agent-core 支持远端技能时返回条目：不支持时这些技能不会进入技能列表，单独提示
    它们的目录只读只会让模型困惑。
    """
    if not core_supports_remote_skills():
        return []
    return [meta for meta in list_registered_skill_meta() if meta.read_only]


__all__ = [
    "build_remote_skill_detector",
    "build_skill_meta_provider",
    "core_supports_remote_skill_detector",
    "core_supports_remote_skills",
    "list_read_only_skill_meta",
    "list_registered_skill_meta",
]
