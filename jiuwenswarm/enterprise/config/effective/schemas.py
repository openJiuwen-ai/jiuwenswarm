"""企业级配置路由上下文、加载结果与 ``template_ref`` 槽位定义。

槽位枚举、槽位 → 实体表映射与 ``normalize_template_ref`` 的唯一实现在
``e2a.template_slots``；本模块 re-export 保持既有导入路径，
只保留依赖本仓加载流程的数据快照。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from e2a.template_slots import (
    DEFAULT_AGENT_LOAD_SLOTS,
    MODEL_SLOT_KEYS,
    SLOT_ENTITY_TABLE,
    TemplateRefSlot,
    normalize_template_ref,
)

# react / execution_guard / advanced_config 槽位以字符串接线：e2a.template_slots
# （协议包，固定 commit）尚未登记这些槽位，这里在仓内派生默认加载槽位集合，
# 待协议包发版后收敛。元素为 TemplateRefSlot 枚举与字符串的混合集合，loader
# 侧统一取 .value 收敛（TemplateRefSlot 是 StrEnum，字符串比较语义一致）。
REACT_SLOT = "react"
REACT_ENTITY_TABLE = "react_template"
EXECUTION_GUARD_SLOT = "execution_guard"
EXECUTION_GUARD_ENTITY_TABLE = "execution_guard_template"
ADVANCED_CONFIG_SLOT = "advanced_config"
ADVANCED_CONFIG_ENTITY_TABLE = "advanced_config_template"
SOURCE_CONFIG_SLOT = "source_config"
SOURCE_CONFIG_ENTITY_TABLE = "source_config_template"
# A2UI 与高级配置一样是仓内字符串槽位：e2a.template_slots 尚未登记。
A2UI_SLOT = "a2ui"
A2UI_ENTITY_TABLE = "a2ui_template"
# 话题/提示推荐开关：recommendation_template；e2a.template_slots 尚未登记。
RECOMMENDATION_SLOT = "recommendation"
RECOMMENDATION_ENTITY_TABLE = "recommendation_template"
DEFAULT_AGENT_LOAD_SLOTS = frozenset({
    *DEFAULT_AGENT_LOAD_SLOTS,
    REACT_SLOT,
    EXECUTION_GUARD_SLOT,
    ADVANCED_CONFIG_SLOT,
    SOURCE_CONFIG_SLOT,
    A2UI_SLOT,
    RECOMMENDATION_SLOT,
})


@dataclass(frozen=True)
class RoutingContext:
    """企业配置路由三元组；不含 ``gateway_id``（Agent 业务不消费）。"""

    group_id: str
    bot_id: str
    user_id: str

    def as_dict(self) -> dict[str, str]:
        return {
            "group_id": self.group_id,
            "bot_id": self.bot_id,
            "user_id": self.user_id,
        }


@dataclass
class EffectiveEnterpriseConfig:
    """单次路由上下文下解析完成的企业级配置快照。"""

    routing: RoutingContext
    resource_id: str | None = None
    instance_agent_resource: dict[str, Any] | None = None
    ref_template_id: str | None = None
    agent_template: dict[str, Any] | None = None
    template_ref: dict[str, list[str]] = field(default_factory=dict)
    models: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    embedding: list[dict[str, Any]] | None = None
    skill_prebuilt: list[dict[str, Any]] | None = None
    extension_config: list[dict[str, Any]] | None = None
    source_config: list[dict[str, Any]] | None = None
    mcp: list[dict[str, Any]] | None = None
    permissions: list[dict[str, Any]] | None = None
    # react 运行策略（react_template.data 按键深度合并 config.react：
    # data 配置键覆盖，未配置键保留本地值）。
    react: list[dict[str, Any]] | None = None
    # 执行护栏（execution_guard_template.body 整段替换 config.execution_guard）。
    execution_guard: list[dict[str, Any]] | None = None
    a2a_access_policy: list[dict[str, Any]] | None = None
    # 高级配置模板（advanced_config_template）；列映射至 config 顶层 / a4p / kv_cache。
    advanced_config: list[dict[str, Any]] | None = None
    # A2UI 模板（a2ui_template）；经 template_ref.a2ui 引用。无启用模板则 apply fail closed。
    a2ui: list[dict[str, Any]] | None = None
    # 推荐开关模板（recommendation_template）；经 template_ref.recommendation 引用。
    recommendation: list[dict[str, Any]] | None = None
    # expert_package_template.swarmflow（JSON 列）里的 Swarmflow 企业策略。
    swarmflow: dict[str, Any] | None = None
    # swarmflow 策略加载失败标记：与「策略缺省」区分开。置位时解析侧按
    # fail-closed 处理（能力门禁视为禁止），不沿用本地缺省放行。
    swarmflow_load_failed: bool = False
    service_id: str | None = None
    send_file_allowed: bool = True
    debug: dict[str, Any] = field(default_factory=dict)
    # Private per-request credentials; excluded from repr and public as_dict().
    agent_client_credentials: dict[str, str] | None = field(default=None, repr=False)

    def as_dict(self) -> dict[str, Any]:
        return {
            "routing": self.routing.as_dict(),
            "resource_id": self.resource_id,
            "instance_agent_resource": self.instance_agent_resource,
            "ref_template_id": self.ref_template_id,
            "agent_template": self.agent_template,
            "template_ref": dict(self.template_ref),
            "models": dict(self.models),
            "embedding": self.embedding,
            "skill_prebuilt": self.skill_prebuilt,
            "extension_config": self.extension_config,
            "source_config": self.source_config,
            "mcp": self.mcp,
            "permissions": self.permissions,
            "react": self.react,
            "execution_guard": self.execution_guard,
            "a2a_access_policy": self.a2a_access_policy,
            "advanced_config": self.advanced_config,
            "a2ui": self.a2ui,
            "recommendation": self.recommendation,
            "swarmflow": self.swarmflow,
            "swarmflow_load_failed": self.swarmflow_load_failed,
            "service_id": self.service_id,
            "send_file_allowed": self.send_file_allowed,
            "debug": dict(self.debug),
        }


__all__ = (
    "DEFAULT_AGENT_LOAD_SLOTS",
    "EffectiveEnterpriseConfig",
    "MODEL_SLOT_KEYS",
    "REACT_SLOT",
    "REACT_ENTITY_TABLE",
    "EXECUTION_GUARD_SLOT",
    "EXECUTION_GUARD_ENTITY_TABLE",
    "ADVANCED_CONFIG_SLOT",
    "ADVANCED_CONFIG_ENTITY_TABLE",
    "A2UI_SLOT",
    "A2UI_ENTITY_TABLE",
    "RECOMMENDATION_SLOT",
    "RECOMMENDATION_ENTITY_TABLE",
    "SOURCE_CONFIG_SLOT",
    "SOURCE_CONFIG_ENTITY_TABLE",
    "RoutingContext",
    "SLOT_ENTITY_TABLE",
    "TemplateRefSlot",
    "normalize_template_ref",
)
