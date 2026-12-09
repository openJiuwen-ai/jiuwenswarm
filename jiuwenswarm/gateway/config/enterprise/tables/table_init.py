# coding: utf-8
# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved

"""企业版 Gateway 本地库表初始化。"""

from __future__ import annotations

from openjiuwen_runtime.foundation.db.handler import DBHandler
from openjiuwen_runtime.foundation.db.table_def import TableDefinition

from .a2a_migration import ensure_dispatch_user_column, ensure_user_state_identity
from .a2a_models import (
    A2A_OUTBOUND_DISPATCH_TABLE_DEF,
    A2A_OUTBOUND_RUNTIME_STATE_TABLE_DEF,
    A2A_OUTBOUND_USER_STATE_TABLE_DEF,
)
from .application_config_models import (
    AUDIT_LOG_CONFIG_TABLE_DEF,
    CONTENT_MASKING_CONFIG_TABLE_DEF,
    CRON_POLICY_TABLE_DEF,
    LOG_MASKING_RULE_TABLE_DEF,
    LOGGING_CONFIG_TABLE_DEF,
    MEMORY_CONFIG_TABLE_DEF,
    TASK_MEMORY_CONFIG_TABLE_DEF,
)
from .quota_models import QUOTA_TABLE_DEFINITIONS
from .cron_job_models import CRON_JOB_TABLE_DEF
from .cron_run_models import CRON_RUN_TABLE_DEF
from .notification_models import USER_NOTIFICATION_TABLE_DEF
from .instance_resource_models import INSTANCE_AGENT_RESOURCE_TABLE_DEF
from .key_models import (
    GATEWAY_ENC_KEYPAIR_TABLE_DEF,
    GATEWAY_SIGN_KEYPAIR_TABLE_DEF,
    MANAGER_SIGN_PUBKEY_TABLE_DEF,
)
from .link_binding_state_models import LINK_BINDING_STATE_TABLE_DEF
from .session_map_models import SESSION_MAP_TABLE_DEF
from .template_models import (
    A2A_ACCESS_POLICY_TEMPLATE_TABLE_DEF,
    A2A_OUTBOUND_TEMPLATE_TABLE_DEF,
    AGENT_TEMPLATE_TABLE_DEF,
    EMBEDDING_TEMPLATE_TABLE_DEF,
    EXTENSION_CONFIG_TEMPLATE_TABLE_DEF,
    MCP_TEMPLATE_TABLE_DEF,
    MODEL_TEMPLATE_TABLE_DEF,
    PERMISSIONS_TEMPLATE_TABLE_DEF,
    SKILL_PREBUILT_TEMPLATE_TABLE_DEF,
)

ALL_TABLE_DEFINITIONS: tuple[TableDefinition, ...] = (
    GATEWAY_ENC_KEYPAIR_TABLE_DEF,
    GATEWAY_SIGN_KEYPAIR_TABLE_DEF,
    MANAGER_SIGN_PUBKEY_TABLE_DEF,
    MODEL_TEMPLATE_TABLE_DEF,
    EMBEDDING_TEMPLATE_TABLE_DEF,
    EXTENSION_CONFIG_TEMPLATE_TABLE_DEF,
    SKILL_PREBUILT_TEMPLATE_TABLE_DEF,
    MCP_TEMPLATE_TABLE_DEF,
    PERMISSIONS_TEMPLATE_TABLE_DEF,
    AGENT_TEMPLATE_TABLE_DEF,
    A2A_OUTBOUND_TEMPLATE_TABLE_DEF,
    A2A_ACCESS_POLICY_TEMPLATE_TABLE_DEF,
    A2A_OUTBOUND_USER_STATE_TABLE_DEF,
    A2A_OUTBOUND_RUNTIME_STATE_TABLE_DEF,
    A2A_OUTBOUND_DISPATCH_TABLE_DEF,
    INSTANCE_AGENT_RESOURCE_TABLE_DEF,
    LOG_MASKING_RULE_TABLE_DEF,
    CONTENT_MASKING_CONFIG_TABLE_DEF,
    LOGGING_CONFIG_TABLE_DEF,
    TASK_MEMORY_CONFIG_TABLE_DEF,
    MEMORY_CONFIG_TABLE_DEF,
    AUDIT_LOG_CONFIG_TABLE_DEF,
    CRON_POLICY_TABLE_DEF,
    *QUOTA_TABLE_DEFINITIONS,
    CRON_JOB_TABLE_DEF,
    CRON_RUN_TABLE_DEF,
    USER_NOTIFICATION_TABLE_DEF,
    SESSION_MAP_TABLE_DEF,
    LINK_BINDING_STATE_TABLE_DEF,
)


async def init_all_tables(handler: DBHandler) -> None:
    """对已连接的 ``handler`` 依次 ``init_table``，幂等（表已存在则跳过创建逻辑）。"""
    for table_def in ALL_TABLE_DEFINITIONS:
        if table_def is A2A_OUTBOUND_USER_STATE_TABLE_DEF:
            await ensure_user_state_identity(handler.get_engine())
        if table_def is A2A_OUTBOUND_DISPATCH_TABLE_DEF:
            await ensure_dispatch_user_column(handler.get_engine())
        await handler.init_table(table_def)
