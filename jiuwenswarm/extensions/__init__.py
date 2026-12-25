# Copyright (c) Huawei Technologies Co., Ltd. 2025. All rights reserved.

"""Extensions 包门面：re-export 延迟加载。

identity_provider 等轻量子包（纯 stdlib）此前导入即连带
loader→registry→gateway 全链（冷启秒级），并经 utils.IdentityFieldFilter
的首条日志内联导入在调用线程上同步支付（[startup] 归因时不可见）。
改为 PEP 562 懒导出后，轻量子包不再触发重链；门面名字首次访问才导入，
`from jiuwenswarm.extensions import X` 语义不变。
"""

from __future__ import annotations

from importlib import import_module
from typing import Any

_LAZY_EXPORTS: dict[str, str] = {
    "ExtensionLoader": "jiuwenswarm.extensions.loader",
    "ExtensionManager": "jiuwenswarm.extensions.manager",
    "ExtensionRegistry": "jiuwenswarm.extensions.registry",
    "AgentServerClientExtension": "jiuwenswarm.extensions.sdk.agent_server_client",
    "BaseExtension": "jiuwenswarm.extensions.sdk.base",
    "CryptoUtility": "jiuwenswarm.extensions.sdk.crypto_utility",
    "ThirdAgentExtension": "jiuwenswarm.extensions.sdk.third_agent",
    "ExtensionMetadata": "jiuwenswarm.extensions.types",
    "ExtensionConfig": "jiuwenswarm.extensions.types",
}

__all__ = [
    "BaseExtension",
    "AgentServerClientExtension",
    "CryptoUtility",
    "ThirdAgentExtension",
    "ExtensionMetadata",
    "ExtensionConfig",
    "ExtensionRegistry",
    "ExtensionLoader",
    "ExtensionManager",
]


def __getattr__(name: str) -> Any:
    module_path = _LAZY_EXPORTS.get(name)
    if module_path is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(module_path), name)
    globals()[name] = value  # 缓存后后续访问零开销
    return value
