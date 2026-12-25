# Copyright (c) Huawei Technologies Co., Ltd. 2025. All rights reserved.

"""SDK 包门面：re-export 延迟加载。

sdk 下 skill_source 等子模块自身很轻，但本 __init__ 曾 eager 导入
agent_server_client（其模块体导入 jiuwenswarm.gateway 全链）。懒导出后，
只导入某个 sdk 子模块（如 extensions.sdk.skill_source）的进程不再连带
gateway 链；`from jiuwenswarm.extensions.sdk import X` 语义不变。
"""

from __future__ import annotations

from importlib import import_module
from typing import Any

_LAZY_EXPORTS: dict[str, str] = {
    "AgentServerClientExtension": "jiuwenswarm.extensions.sdk.agent_server_client",
    "BaseExtension": "jiuwenswarm.extensions.sdk.base",
    "ConfigProviderExtension": "jiuwenswarm.extensions.sdk.config_provider",
    "CryptoUtility": "jiuwenswarm.extensions.sdk.crypto_utility",
    "PathProviderExtension": "jiuwenswarm.extensions.sdk.path_provider",
    "ThirdAgentExtension": "jiuwenswarm.extensions.sdk.third_agent",
    "ArtifactDescriptor": "jiuwenswarm.extensions.sdk.skill_source",
    "ArtifactRef": "jiuwenswarm.extensions.sdk.skill_source",
    "DownloadPolicy": "jiuwenswarm.extensions.sdk.skill_source",
    "ProviderInvocationContext": "jiuwenswarm.extensions.sdk.skill_source",
    "InstalledArtifact": "jiuwenswarm.extensions.sdk.skill_source",
    "SkillCandidate": "jiuwenswarm.extensions.sdk.skill_source",
    "SkillRef": "jiuwenswarm.extensions.sdk.skill_source",
    "SkillSearchRequest": "jiuwenswarm.extensions.sdk.skill_source",
    "SkillSearchResult": "jiuwenswarm.extensions.sdk.skill_source",
    "SkillUpdateStatus": "jiuwenswarm.extensions.sdk.skill_source",
    "SkillSourceExtension": "jiuwenswarm.extensions.sdk.skill_source",
    "SkillSourceProvider": "jiuwenswarm.extensions.sdk.skill_source",
    "SourceConfig": "jiuwenswarm.extensions.sdk.skill_source",
    "SourceDescriptor": "jiuwenswarm.extensions.sdk.skill_source",
    "SecretResolver": "jiuwenswarm.extensions.sdk.skill_source",
    "TrustPolicy": "jiuwenswarm.extensions.sdk.skill_source",
    "OutboundStreamExtension": "jiuwenswarm.extensions.sdk.outbound_stream",
    "StreamMapContext": "jiuwenswarm.extensions.sdk.outbound_stream",
    "SkillMeta": "jiuwenswarm.extensions.sdk.skill_meta",
    "SkillMetaSourceExtension": "jiuwenswarm.extensions.sdk.skill_meta",
    "validate_skill_meta": "jiuwenswarm.extensions.sdk.skill_meta",
}

__all__ = [
    "BaseExtension",
    "ConfigProviderExtension",
    "PathProviderExtension",
    "AgentServerClientExtension",
    "CryptoUtility",
    "ThirdAgentExtension",
    "OutboundStreamExtension",
    "StreamMapContext",
    "ArtifactDescriptor",
    "ArtifactRef",
    "DownloadPolicy",
    "ProviderInvocationContext",
    "InstalledArtifact",
    "SkillCandidate",
    "SkillRef",
    "SkillSearchRequest",
    "SkillSearchResult",
    "SkillUpdateStatus",
    "SkillSourceExtension",
    "SkillSourceProvider",
    "SourceConfig",
    "SourceDescriptor",
    "SecretResolver",
    "TrustPolicy",
    "SkillMeta",
    "SkillMetaSourceExtension",
    "validate_skill_meta",
]


def __getattr__(name: str) -> Any:
    module_path = _LAZY_EXPORTS.get(name)
    if module_path is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(module_path), name)
    globals()[name] = value  # 缓存后后续访问零开销
    return value
