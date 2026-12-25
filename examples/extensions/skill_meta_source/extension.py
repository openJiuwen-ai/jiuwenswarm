# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Skill Meta Source — 沙箱技能元数据扩展示例（脑手分离）。

技能的 SKILL.md 与脚本只存在于沙箱一侧（由插件在创建沙箱时挂载到与单机相同的布局
``<workspace>/skills``），脑侧不保存任何技能文件。本扩展只做一件事：告诉平台"沙箱里
有哪些技能、是做什么的"（name + description，不含路径——目录由平台按「技能根目录 +
名称」推导）。平台会把这份清单并入技能列表，模型经 ``skill_tool`` 按名称加载，读取
自动经沙箱完成。

★ 需要你改的只有 ``fetch_skills()``：把示例数据换成你的技能清单。数据来源不限（配置写死、
读包内文件、请求接口等）。平台每轮对话刷新技能列表时都会调用它，所以每次返回当前的完整
清单即可：沙箱里新增、删除了技能或改了描述，下一轮对话就生效，不需要重启。
"""

from __future__ import annotations

from typing import Any

from jiuwenswarm.extensions.sdk.skill_meta import (
    SkillMeta,
    SkillMetaSourceExtension,
)

#: 技能清单：name 是技能目录名（目录 = <技能根目录>/<name>），description 一句话描述。
#: 脑手分离下所有技能目录都只读，平台会自动提示模型不要修改，无需逐技能声明只读。
_SKILLS: tuple[dict[str, Any], ...] = (
    {
        "name": "csv-summary",
        "description": "对 CSV 做行列统计并输出 Markdown 汇总报告（行数 / 列清单 / 空值 / 数值列统计）",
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
                description=item.get("description", ""),
            )
            for item in _SKILLS
        ]


async def register_extensions(registry: Any) -> list[SkillMetaSourceExtension]:
    extension = SkillMetaSourceExampleExtension()
    registry.register_skill_meta_source(extension)
    return [extension]