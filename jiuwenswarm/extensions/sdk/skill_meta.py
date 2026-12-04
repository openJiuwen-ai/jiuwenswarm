# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Public Skill Meta SPI used by AgentServer extensions.

脑手分离部署下，技能的 SKILL.md 与脚本只存在于沙箱一侧，脑侧只持有技能的元数据。
扩展实现 ``SkillMetaSourceExtension.fetch_skills()`` 返回结构化的元数据清单；平台在
装配期把清单提供给 agent-core 的 ``SkillUseRail``，沙箱技能因此进入同一份技能列表，
模型经 ``skill_tool`` 按名称加载：读取经 sys_operation 落到沙箱，加载成功即触发技能
归属。扩展只负责取数；渲染、访问方式与治理由平台负责。

v1 契约：

- **注册期冻结**：``fetch_skills()`` 只在注册期被调用一次，校验后冻结；运行期不再执行
  扩展代码。
- **进程级**：清单对整个进程生效，不按会话区分。
- **纯数据**：``fetch_skills()`` 必须廉价且不做 IO（读包内配置可以，查库或请求接口
  不行）。

与 ``SkillSourceExtension`` 的区别：后者是技能市场 / 分发链（搜索、下载、验签、安装到
工作区）。本 SPI 不安装任何文件，只描述"沙箱里已经有哪些技能"。
"""

from __future__ import annotations

import posixpath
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

    name: 技能名。进程内唯一，并且必须与 ``sandbox_path`` 的最后一段相同——启用 / 停用
        名单是按目录名过滤的，两者不一致时名单会对这个技能失效。
    sandbox_path: 技能目录在沙箱内的绝对路径，以 ``/`` 开头，不含反斜杠和盘符。沙箱是
        Linux 环境，其他形式的路径在那里无法定位文件。
    description: 一句话描述，进入系统提示词的「技能」段，供模型选择技能。
    read_only: 技能目录在沙箱内是否为只读挂载。只读与否取决于启动器的挂载方式，由了解挂载
        情况的扩展声明。声明为只读时，平台在系统提示词中提示模型不要修改这些目录；默认可写，
        模型可以直接在沙箱里修改技能文件。本标记只对沙箱技能有意义，本地技能不受影响。
    """

    name: str
    sandbox_path: str
    description: str = ""
    read_only: bool = False


def _has_control_character(text: str) -> bool:
    return any(ord(character) < 0x20 or ord(character) == 0x7F for character in text)


def _is_canonical_sandbox_path(path: str, parts: list[str]) -> bool:
    """归一化后的 ``path``（按 ``/`` 拆成非空的 ``parts``）是否是规范的沙箱路径。

    必须仍是绝对路径且至少有一段；任何一段都不能是 ``..``，第一段不能带盘符冒号。
    """
    if not path.startswith("/") or not parts:
        return False
    if ".." in parts:
        return False
    return ":" not in parts[0]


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

    raw_path = str(meta.sandbox_path or "").strip()
    if not raw_path.startswith("/"):
        raise ValueError(
            "skill meta sandbox_path must be an absolute sandbox path starting with '/': "
            f"{raw_path!r}"
        )
    if "\\" in raw_path or _has_control_character(raw_path):
        raise ValueError(
            "skill meta sandbox_path must not contain backslashes or control characters: "
            f"{raw_path!r}"
        )
    path = posixpath.normpath(raw_path)
    parts = [part for part in path.split("/") if part]
    if not _is_canonical_sandbox_path(path, parts):
        raise ValueError(f"skill meta sandbox_path is not a canonical sandbox path: {raw_path!r}")

    # 启用 / 停用名单按目录名过滤（agent-core ``SkillUseRail._filter_skills``），
    # 所以技能名必须就是沙箱里的目录名。
    if posixpath.basename(path) != name:
        raise ValueError(
            f"skill meta name {name!r} must equal the last path segment of sandbox_path "
            f"{path!r}"
        )

    description = meta.description if isinstance(meta.description, str) else ""
    if not isinstance(meta.read_only, bool):
        raise ValueError(
            f"skill meta {name!r} field 'read_only' must be a bool; "
            f"got: {type(meta.read_only).__name__}"
        )

    return replace(
        meta,
        name=name,
        sandbox_path=path,
        description=description,
    )


class SkillMetaSourceExtension(BaseExtension, ABC):
    """沙箱技能元数据的提供方。

    ``fetch_skills()`` 只在注册期被调用一次（校验并冻结）。实现必须廉价、纯数据：
    读包内配置可以，做 IO 或查库不行。
    """

    @abstractmethod
    def fetch_skills(self) -> list[SkillMeta]:
        """返回沙箱内可用的技能元数据清单；空列表表示不提供。"""
        raise NotImplementedError


__all__ = [
    "SKILL_META_NAME_MAX_LENGTH",
    "SkillMeta",
    "SkillMetaSourceExtension",
    "validate_skill_meta",
]
