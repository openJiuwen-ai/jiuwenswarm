# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""多租户工作区路径与 tenant_key 工具.

``tenant_key = md5("{group_id}::{bot_id}::{user_id}")``，避免路径/日志直接暴露身份字段。
个人版路径门面仍在 ``jiuwenswarm.common.utils``；本模块承载纯多租户语义。
"""

from __future__ import annotations

import json
import logging
import os
import re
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
    "TENANT_EXPERT_SEED_DIRS_ENV",
    "normalize_tenant_key_part",
    "build_tenant_key",
    "get_agent_workspace_relative_dir",
    "get_agent_root_relative_dir",
    "get_agent_sessions_relative_dir",
    "get_multi_tenant_user_workspace_dir",
    "seed_tenant_agent_workspace",
    "seed_tenant_expert_packages",
    "tenant_expert_seed_update_needed",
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
    seed_tenant_expert_packages(workspace)


TENANT_EXPERT_SEED_DIRS_ENV = "JIUWENSWARM_TENANT_EXPERT_SEED_DIRS"
_EXPERT_PACKAGE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


def _configured_expert_seed_dirs() -> tuple[Path, ...]:
    """Return configured seed directories containing prepackaged expert templates."""
    raw = os.getenv(TENANT_EXPERT_SEED_DIRS_ENV, "").strip()
    if not raw:
        return ()
    dirs: list[Path] = []
    for entry in raw.split(os.pathsep):
        cleaned = entry.strip()
        if cleaned:
            dirs.append(Path(cleaned))
    return tuple(dirs)


def _has_escaping_symlink(package_root: Path) -> bool:
    """Return True if any entry inside ``package_root`` resolves outside it."""
    for current_root, dirs, files in os.walk(package_root, followlinks=False):
        base = Path(current_root)
        for name in (*dirs, *files):
            entry = base / name
            if not entry.is_symlink():
                continue
            try:
                entry.resolve(strict=True).relative_to(package_root)
            except (OSError, ValueError):
                return True
    return False


def _discover_seed_expert_packages() -> list[tuple[str, Path]]:
    """Scan configured seed directories for immediate child expert packages with manifest.json."""
    discovered: list[tuple[str, Path]] = []
    seen: set[str] = set()
    for seed_dir in _configured_expert_seed_dirs():
        try:
            root_real = seed_dir.resolve(strict=True)
        except OSError:
            continue
        if not root_real.is_dir():
            continue
        try:
            entries = sorted(root_real.iterdir(), key=lambda p: p.name)
        except OSError:
            continue
        for child in entries:
            pkg_id = child.name
            if pkg_id in seen or pkg_id.startswith(".") or not _EXPERT_PACKAGE_ID_RE.match(pkg_id):
                continue
            try:
                child_real = child.resolve(strict=True)
                child_real.relative_to(root_real)
                manifest_real = (child_real / "manifest.json").resolve(strict=True)
                manifest_real.relative_to(child_real)
            except (OSError, ValueError):
                continue
            if not child_real.is_dir() or not manifest_real.is_file():
                continue
            if _has_escaping_symlink(child_real):
                continue
            seen.add(pkg_id)
            discovered.append((pkg_id, child_real))
    return discovered


def _load_marketplace_entries(registry_path: Path) -> list[dict]:
    if not registry_path.is_file():
        return []
    try:
        raw = json.loads(registry_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if isinstance(raw, dict) and isinstance(raw.get("plugins"), list):
        return [item for item in raw["plugins"] if isinstance(item, dict)]
    return []


def tenant_expert_seed_update_needed(workspace: Path) -> bool:
    """Fast check returning True when any configured seed expert is missing from ``workspace``."""
    packages = _discover_seed_expert_packages()
    if not packages:
        return False
    templates_root = Path(workspace) / "plugins" / "agent_templates"
    local_root = templates_root / "local"
    registered = {
        item.get("id")
        for item in _load_marketplace_entries(templates_root / "marketplace.json")
        if isinstance(item.get("id"), str)
    }
    return any(
        not (local_root / pkg_id).exists() or pkg_id not in registered
        for pkg_id, _ in packages
    )


def seed_tenant_expert_packages(workspace: Path) -> list[str]:
    """Idempotently seed prepackaged expert templates from ``JIUWENSWARM_TENANT_EXPERT_SEED_DIRS``."""
    import portalocker
    import tempfile

    packages = _discover_seed_expert_packages()
    if not packages:
        return []
    templates_root = Path(workspace) / "plugins" / "agent_templates"
    local_root = templates_root / "local"
    local_root.mkdir(parents=True, exist_ok=True)
    lock_path = templates_root / ".experts_seed.lock"
    seeded: list[str] = []
    try:
        with portalocker.Lock(str(lock_path), timeout=30):
            registry_path = templates_root / "marketplace.json"
            entries = _load_marketplace_entries(registry_path)
            registered = {item.get("id") for item in entries if isinstance(item.get("id"), str)}
            registry_dirty = False
            for pkg_id, source in packages:
                target = local_root / pkg_id
                if not target.exists():
                    try:
                        with tempfile.TemporaryDirectory(dir=local_root) as tmp:
                            staged = Path(tmp) / pkg_id
                            shutil.copytree(source, staged, symlinks=False)
                            try:
                                staged.replace(target)
                            except OSError:
                                if not target.exists():
                                    raise
                        seeded.append(pkg_id)
                    except OSError as exc:
                        logger.warning(
                            "seed_tenant_agent_workspace: copy expert %s failed: %s",
                            pkg_id,
                            exc,
                        )
                        continue
                if target.exists() and pkg_id not in registered:
                    entries.append({"id": pkg_id, "source": "local", "installed": True})
                    registered.add(pkg_id)
                    registry_dirty = True
            if registry_dirty:
                tmp_path: Path | None = None
                try:
                    with tempfile.NamedTemporaryFile(
                        mode="w",
                        encoding="utf-8",
                        dir=templates_root,
                        prefix=".marketplace.",
                        suffix=".tmp",
                        delete=False,
                    ) as stream:
                        tmp_path = Path(stream.name)
                        json.dump({"plugins": entries}, stream, ensure_ascii=False, indent=2)
                        stream.write("\n")
                    tmp_path.replace(registry_path)
                    tmp_path = None
                finally:
                    if tmp_path is not None:
                        tmp_path.unlink(missing_ok=True)
    except (OSError, portalocker.exceptions.LockException) as exc:
        logger.warning("seed_tenant_agent_workspace: expert seeding failed: %s", exc)
    if seeded:
        logger.info("seed_tenant_agent_workspace: seeded experts %s -> %s", ", ".join(seeded), local_root)
    return seeded
