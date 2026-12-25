# Copyright (c) Huawei Technologies Co., Ltd. 2025. All rights reserved.

"""Tools for JiuWenSwarm AgentServer.

包门面 re-export 延迟加载：本 __init__ 曾 eager 导入全部工具箱
（memory_tools / send_file_to_user / skill_toolkits /
skill_retrieval_toolkits / symphony_toolkits，[startup] importtime 实测
冷启秒级），而 agentserver 启动期只直接用 bash_tool_safety 子模块。
懒导出后工具箱推迟到首次取门面名字（会话装配 task_tools/interface_code
等）才加载；`from ...common.tools import X` 语义不变。
"""

from __future__ import annotations

from importlib import import_module
from typing import Any

_LAZY_EXPORTS: dict[str, str] = {
    "set_global_memory_manager": "jiuwenswarm.agents.harness.common.tools.memory_tools",
    "init_memory_manager_async": "jiuwenswarm.agents.harness.common.tools.memory_tools",
    "get_decorated_tools": "jiuwenswarm.agents.harness.common.tools.memory_tools",
    "memory_search": "jiuwenswarm.agents.harness.common.tools.memory_tools",
    "memory_get": "jiuwenswarm.agents.harness.common.tools.memory_tools",
    "write_memory": "jiuwenswarm.agents.harness.common.tools.memory_tools",
    "edit_memory": "jiuwenswarm.agents.harness.common.tools.memory_tools",
    "read_memory": "jiuwenswarm.agents.harness.common.tools.memory_tools",
    "set_group_chat_mode": "jiuwenswarm.agents.harness.common.tools.memory_tools",
    "is_group_chat_mode": "jiuwenswarm.agents.harness.common.tools.memory_tools",
    "SendFileToolkit": "jiuwenswarm.agents.harness.common.tools.send_file_to_user",
    "get_send_file_request_context": "jiuwenswarm.agents.harness.common.tools.send_file_to_user",
    "reset_send_file_request_context": "jiuwenswarm.agents.harness.common.tools.send_file_to_user",
    "set_send_file_request_context": "jiuwenswarm.agents.harness.common.tools.send_file_to_user",
    "SkillToolkit": "jiuwenswarm.agents.harness.common.tools.skill_toolkits",
    "is_skill_retrieval_enabled": "jiuwenswarm.agents.harness.common.tools.skill_retrieval_toolkits",
    "SkillRetrievalToolkit": "jiuwenswarm.agents.harness.common.tools.skill_retrieval_toolkits",
    "SymphonyToolkit": "jiuwenswarm.agents.harness.common.tools.symphony_toolkits",
}

# Re-export deep openjiuwen symbols at ≤3-layer depth so task_tools.py can comply
# with the G.IMP import-depth lint rule without creating additional files.
# 与原 eager 版一致：tool 与 context_evolver 分别处理可选依赖缺失。
_OPENJIUWEN_EXPORTS = (
    "tool",
    "ce_config",
    "JSONFileConnector",
    "TaskMemoryService",
    "AddMemoryRequest",
)

__all__ = [
    "set_global_memory_manager",
    "init_memory_manager_async",
    "get_decorated_tools",
    "memory_search",
    "memory_get",
    "write_memory",
    "edit_memory",
    "read_memory",
    "set_group_chat_mode",
    "is_group_chat_mode",
    "SendFileToolkit",
    "get_send_file_request_context",
    "reset_send_file_request_context",
    "set_send_file_request_context",
    "SkillToolkit",
    "is_skill_retrieval_enabled",
    "SkillRetrievalToolkit",
    "SymphonyToolkit",
    # openjiuwen re-exports
    "tool",
    "ce_config",
    "JSONFileConnector",
    "TaskMemoryService",
    "AddMemoryRequest",
]


def _load_openjiuwen_reexports() -> dict[str, Any]:
    values: dict[str, Any] = dict.fromkeys(_OPENJIUWEN_EXPORTS)
    try:
        from openjiuwen.core.foundation.tool.tool import tool
    except ImportError:
        pass
    else:
        values["tool"] = tool

    try:
        from openjiuwen.extensions.context_evolver.core import config as ce_config
        from openjiuwen.extensions.context_evolver.core.file_connector.json_file_connector import (
            JSONFileConnector,
        )
        from openjiuwen.extensions.context_evolver.service.task_memory_service import (
            AddMemoryRequest,
            TaskMemoryService,
        )
    except ImportError:
        pass
    else:
        values.update(
            ce_config=ce_config,
            JSONFileConnector=JSONFileConnector,
            TaskMemoryService=TaskMemoryService,
            AddMemoryRequest=AddMemoryRequest,
        )
    return values


def __getattr__(name: str) -> Any:
    if name in _OPENJIUWEN_EXPORTS:
        # 首次访问时加载并缓存可选导出
        values = _load_openjiuwen_reexports()
        for exported_name, value in values.items():
            globals()[exported_name] = value
        return values[name]
    module_path = _LAZY_EXPORTS.get(name)
    if module_path is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(module_path), name)
    globals()[name] = value  # 缓存后后续访问零开销
    return value
