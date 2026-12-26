# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""多租户工作区路径与 tenant_key 工具.

``tenant_key = md5("{group_id}::{bot_id}::{user_id}")``，避免路径/日志直接暴露身份字段。
个人版路径门面仍在 ``jiuwenswarm.common.utils``；本模块承载纯多租户语义。
"""

from __future__ import annotations

import logging
import shutil
from pathlib import Path

from jiuwenswarm.enterprise.edition import is_enterprise

logger = logging.getLogger(__name__)

# tenant_key 纯契约（_TENANT_KEY_SEP / normalize_tenant_key_part / build_tenant_key）
# 真源已迁 gateway.common.tenant_key（下载 URL 签验两侧同码）；此处 re-export 保持既有链路。
from agent_gateway.common.tenant_key import (  # noqa: F401  # pylint: disable=wrong-import-order
    build_tenant_key,
    normalize_tenant_key_part,
)

__all__ = [
    "normalize_tenant_key_part",
    "build_tenant_key",
    "get_agent_workspace_relative_dir",
    "get_agent_root_relative_dir",
    "get_agent_sessions_relative_dir",
    "get_multi_tenant_user_workspace_dir",
    "seed_tenant_agent_workspace",
]


def get_agent_workspace_relative_dir() -> Path:
    """Relative agent workspace under a tenant root."""
    return Path("agent") / "workspace"


def get_agent_root_relative_dir() -> Path:
    return Path("agent")


def get_agent_sessions_relative_dir() -> Path:
    return Path("agent") / "sessions"


def _require_tenant_key(tenant_key: str | None) -> str:
    text = str(tenant_key or "").strip()
    if not text:
        raise ValueError(f"tenant_key required: tenant_key={tenant_key!r}")
    if any(token in text for token in ("\x00", "/", "\\")) or text in {".", ".."}:
        raise ValueError(f"tenant_key must not contain path syntax: {text!r}")
    return text


def _effective_tenant_key(tenant_key: str | None = None) -> str:
    """Explicit tenant_key > bound TenantContext > personal default."""
    if tenant_key is not None:
        return _require_tenant_key(tenant_key)
    try:
        from jiuwenswarm.enterprise.tenant.tenant_context import TenantContext

        bound = TenantContext.current_tenant_key()
        if bound:
            return _require_tenant_key(bound)
    except ImportError:
        pass
    return build_tenant_key()


def get_multi_tenant_user_workspace_dir(tenant_key: str | None = None) -> Path:
    """Tenant workspace root (under the profile zone).

    - Enterprise: ``profile/profile_{tenant_key}/``
      （租户隔离根，内含各自的 agent/）
    - Personal: ``profile/``

    agent/ 子树（sessions/workspace/skills/teams...）整体落在工作空间根——
    会话与工作区是跨 Pod 业务态，随共享卷持久化。
    """
    from jiuwenswarm.common.paths import _ENTERPRISE_TENANT_DIR_PREFIX, get_profile_data_dir

    if is_enterprise():
        tk = _effective_tenant_key(tenant_key)
        return get_profile_data_dir() / (_ENTERPRISE_TENANT_DIR_PREFIX + tk)
    return get_profile_data_dir()


def _seed_tenant_mcp_builtins(workspace: Path, template_workspace: Path) -> None:
    """Install a tenant-local copy of the bundled MCP packages.

    Runtime MCP lookup follows the bound tenant workspace, so each tenant
    needs its own ``mcp/mcp_builtins`` tree. ``_ensure_mcp_builtins`` is
    idempotent: missing directories are extracted, matching versions are
    skipped, and seed upgrades replace the tenant copy.
    """
    import portalocker

    from jiuwenswarm.common.utils import CopyDiffResult, _ensure_mcp_builtins

    mcp_dir = Path(workspace) / "mcp"
    mcp_builtins_dir = mcp_dir / "mcp_builtins"
    mcp_dir.mkdir(parents=True, exist_ok=True)
    lock_path = mcp_dir / ".mcp_builtins.lock"
    try:
        with portalocker.Lock(str(lock_path), timeout=30):
            _ensure_mcp_builtins(
                template_agent_workspace=template_workspace,
                mcp_builtins_dir=mcp_builtins_dir,
                overwrite=False,
                cumulative_diff=CopyDiffResult([], [], []),
            )
    except (OSError, portalocker.exceptions.LockException) as exc:
        logger.warning(
            "seed_tenant_agent_workspace: mcp_builtins install failed: %s",
            exc,
        )


def seed_tenant_agent_workspace(tenant_root: Path) -> None:
    """为租户工作区补种 DeepAgent 标准模板文件（幂等，已存在一律跳过）。

    ``prepare_workspace`` 只初始化默认工作区（个人版 ``~/.jiuwenswarm``），
    企业版各租户目录（``workspace_{tenant_key}``）由 ``TenantAgentPool`` 懒创建，
    此前从未播种 AGENT/SOUL/IDENTITY/USER/MEMORY.md 等模板。
    首次进入某租户请求时调用本函数补齐，使 write_memory/read_memory 等记忆工具
    有完整的工作区骨架。同时把预置 MCP 包解压到该租户自己的
    ``mcp/mcp_builtins``，与技能一样按租户各留一份副本。
    """
    from jiuwenswarm.common.paths import (
        find_package_root,
        get_config_file,
    )
    from jiuwenswarm.common.utils import (
        _resolve_preferred_language,
        _uses_jiuwen_memory,
    )


    workspace = Path(tenant_root) / get_agent_workspace_relative_dir()
    memory_dir = workspace / "memory"
    memory_dir.mkdir(parents=True, exist_ok=True)

    package_root = find_package_root()
    if package_root is None:
        logger.warning("seed_tenant_agent_workspace: package root not found, skip seeding")
        return
    template_workspace = package_root / "resources" / "agent" / "workspace"
    if not template_workspace.is_dir():
        logger.warning(
            "seed_tenant_agent_workspace: template missing: %s, skip seeding",
            template_workspace,
        )
        return

    config_path = get_config_file()
    # Tenant-shared skeleton: use global yaml, not per-request user memo.
    resolved_lang = _resolve_preferred_language(config_path, None)
    suffix = "_ZH" if resolved_lang == "zh" else "_EN"
    # (模板内相对路径, 落盘相对路径)，多语言文件去掉 _ZH/_EN 后缀
    entries: list[tuple[str, str]] = [
        (f"AGENT{suffix}.md", "AGENT.md"),
        (f"IDENTITY{suffix}.md", "IDENTITY.md"),
        (f"SOUL{suffix}.md", "SOUL.md"),
        ("USER.md", "USER.md"),
    ]
    if not _uses_jiuwen_memory(config_path):
        entries.append((f"memory/MEMORY{suffix}.md", "memory/MEMORY.md"))
    added: list[str] = []
    for src_rel, dst_rel in entries:
        src = template_workspace / src_rel
        if not src.is_file():
            continue
        dst = workspace / dst_rel
        if dst.exists():
            continue
        try:
            shutil.copy2(src, dst)
            added.append(dst_rel)
        except OSError as e:
            logger.warning("seed_tenant_agent_workspace: copy %s failed: %s", dst_rel, e)
    if added:
        logger.info("seed_tenant_agent_workspace: %s -> %s", ", ".join(added), workspace)
    _seed_tenant_mcp_builtins(workspace, template_workspace)
