# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Public Skill Meta SPI used by AgentServer extensions.

脑手分离部署下，技能的 SKILL.md 与脚本只存在于沙箱一侧，脑侧只持有技能的元数据。
扩展实现 ``SkillMetaSourceExtension.fetch_skills()`` 返回结构化的元数据清单；平台把
清单并入 agent-core ``SkillUseRail`` 的技能列表，沙箱技能因此进入同一份技能列表，
模型经 ``skill_tool`` 按名称加载：读取经 sys_operation 落到沙箱，加载成功即触发技能
归属。扩展只负责取数；渲染、访问方式与治理由平台负责。

契约：

- **每轮对话都会调用**：注册时调用一次 ``fetch_skills()``，之后平台每轮对话刷新技能
  列表时再调用一次。每次返回的都是当前的完整清单，平台不合并历次的结果：沙箱里新增
  了技能、删除了技能，或者改了技能描述，下一轮对话就按新的清单来。
- **后台刷新、当轮不等待**：每轮对话触发一次后台刷新（同时至多一个），取数在独立
  守护线程里执行；调用线程（AgentServer 的事件循环）立即拿到当前生效的清单，从不同步
  等待扩展——慢扩展只会让清单晚一两轮生效，不会阻塞任何会话。单个扩展最多被等
  ``_SKILL_META_FETCH_TIMEOUT_SECONDS``（默认 2 秒），这只约束后台刷新线程；超时或取数
  失败时该扩展沿用上一份清单并告警一次。因此扩展可以做短耗时 IO，但不应依赖长阻塞。
- **失败时沿用上一份清单**：某次调用抛出异常、返回不合法的条目，或者与其他扩展的
  技能重名时，平台继续使用这个扩展上一次给出的清单并记一条告警，其他扩展和当前对话
  不受影响。注册那一次出错仍然算扩展加载失败。
- **进程级**：清单对整个进程生效，不按会话区分。
- **无路径**：元数据不含技能目录路径。技能目录由平台按「技能根目录 + 名称」推导；
  挂载由插件在创建沙箱时完成，挂到与单机相同的布局（``<workspace>/skills``）。

与 ``SkillSourceExtension`` 的区别：后者是技能市场 / 分发链（搜索、下载、验签、安装到
工作区）。本 SPI 不安装任何文件，只描述"沙箱里有哪些技能"。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, replace
from typing import Any

from jiuwenswarm.extensions.sdk.base import BaseExtension

#: 技能名长度上限，与本地技能名的上限一致（skill_manager ``_MAX_SKILL_NAME_LENGTH``）。
SKILL_META_NAME_MAX_LENGTH = 128

#: 各文件系统都不接受的技能名字符；``:`` 还会被解析成盘符。
_SKILL_META_NAME_FORBIDDEN = frozenset('<>:"|?*')


@dataclass(frozen=True)
class SkillMeta:
    """一个沙箱技能在脑侧的元数据。

    name: 技能名。进程内唯一。启用 / 停用名单按目录名过滤，因此技能名必须是技能目录名
        （平台按「技能根目录 + 名称」推导目录，此约束天然成立）。
    description: 一句话描述，进入系统提示词的「技能」段，供模型选择技能。

    脑手分离下所有沙箱技能目录都只读：平台默认注入「不要修改技能目录」提示，列出全部
    沙箱技能，无需逐技能声明只读。
    """

    name: str
    description: str = ""


def _has_control_character(text: str) -> bool:
    return any(ord(character) < 0x20 or ord(character) == 0x7F for character in text)


def validate_skill_meta(meta: Any) -> SkillMeta:
    """校验并归一化一个技能元数据，返回冻结后的副本。

    Raises:
        ValueError: 元数据不符合契约。调用方让该扩展加载失败，不影响其他扩展。
    """
    if not isinstance(meta, SkillMeta):
        raise ValueError(
            f"skill meta items must be SkillMeta; got: {type(meta).__name__}"
        )

    name = str(meta.name or "").strip()
    if not name:
        raise ValueError("skill meta name must be a non-empty string")
    if "/" in name or "\\" in name:
        raise ValueError(f"skill meta name must not contain path separators: {name!r}")
    if len(name) > SKILL_META_NAME_MAX_LENGTH:
        raise ValueError(
            f"skill meta name is longer than {SKILL_META_NAME_MAX_LENGTH} characters: {name!r}"
        )
    if name.startswith(".") or set(name) <= {"."}:
        raise ValueError(f"skill meta name must not start with '.': {name!r}")
    if _SKILL_META_NAME_FORBIDDEN.intersection(name) or _has_control_character(name):
        raise ValueError(f"skill meta name contains a forbidden character: {name!r}")

    description = meta.description if isinstance(meta.description, str) else ""

    return replace(
        meta,
        name=name,
        description=description,
    )


class SkillMetaSourceExtension(BaseExtension, ABC):
    """沙箱技能清单的提供方。

    ``fetch_skills()`` 在注册时被调用一次，之后平台每轮对话触发一次后台刷新（独立
    守护线程里执行）；调用线程立即拿到当前生效的清单，不等扩展返回。注册那一次仍在
    调用线程上同步执行。
    """

    @abstractmethod
    def fetch_skills(self) -> list[SkillMeta]:
        """返回沙箱里当前可用的技能清单；空列表表示当前没有。"""
        raise NotImplementedError


__all__ = [
    "SKILL_META_NAME_MAX_LENGTH",
    "SkillMeta",
    "SkillMetaSourceExtension",
    "validate_skill_meta",
]