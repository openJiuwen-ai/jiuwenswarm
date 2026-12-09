# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Skill Meta Source — 沙箱技能元数据扩展示例（脑手分离）。

技能的 SKILL.md 与脚本只存在于沙箱一侧（由启动器挂载或直接放进沙箱），脑侧不保存任何
技能文件。本扩展只做一件事：告诉平台"沙箱里有哪些技能、在什么路径、是做什么的"。
平台会把这份清单并入技能列表，模型经 ``skill_tool`` 按名称加载，读取自动经沙箱完成。

★ 需要你改的只有 ``_SKILLS``：把示例数据换成你的技能清单。数据来源不限（配置写死、
读包内文件等），但 ``fetch_skills()`` 只在注册期被调用一次，必须廉价且不做 IO。
"""

from __future__ import annotations

from typing import Any

from jiuwenswarm.extensions.sdk.skill_meta import (
    SkillMeta,
    SkillMetaSourceExtension,
)

#: 技能清单。name 必须与 sandbox_path 的最后一段相同；sandbox_path 是技能目录在沙箱内的
#: 绝对路径，必须与技能文件在沙箱里的实际位置一致（技能由启动器挂进沙箱，或直接放进沙箱）。
#: read_only 表示技能目录在沙箱内是否只读：目录为只读时设为 True，平台会提示模型
#: 不要修改这些目录；以可写方式挂载时设为 False（默认），模型可以直接修改技能文件。
_SKILLS: tuple[dict[str, Any], ...] = (
    {
        "name": "csv-summary",
        "sandbox_path": "/workspace/skills/csv-summary",
        "description": "对 CSV 做行列统计并输出 Markdown 汇总报告（行数 / 列清单 / 空值 / 数值列统计）",
        "read_only": True,
    },
)


class SkillMetaSourceExampleExtension(SkillMetaSourceExtension):
    """把沙箱技能元数据提供给平台。"""

    async def initialize(self, config: Any) -> None:
        return None

    async def shutdown(self) -> None:
        return None

    def fetch_skills(self) -> list[SkillMeta]:
        return [
            SkillMeta(
                name=item["name"],
                sandbox_path=item["sandbox_path"],
                description=item.get("description", ""),
                read_only=bool(item.get("read_only", False)),
            )
            for item in _SKILLS
        ]


async def register_extensions(registry: Any) -> list[SkillMetaSourceExtension]:
    extension = SkillMetaSourceExampleExtension()
    registry.register_skill_meta_source(extension)
    return [extension]
