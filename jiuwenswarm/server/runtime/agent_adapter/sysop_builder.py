# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from __future__ import annotations

import hashlib
import json
import logging
import os
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, Literal

from openjiuwen.core.sys_operation import (
    LocalWorkConfig,
    OperationMode,
    SandboxGatewayConfig,
    SysOperationCard,
)
from openjiuwen.core.sys_operation.config import (
    ContainerScope,
    PreDeployLauncherConfig,
    SandboxIsolationConfig,
    SandboxLauncherConfig,
)
from pydantic import ValidationError

from jiuwenswarm.common.config import (
    get_sandbox_endpoint,
    get_sandbox_runtime,
    get_sandbox_startup_mode,
)
from jiuwenswarm.common.utils import (
    get_agent_root_dir,
    get_config_file,
)
from jiuwenswarm.edition import is_enterprise
from jiuwenswarm.server.sandbox_lifecycle import (
    ResolvedBackend,
    SandboxBackendConfigError,
    resolve_sandbox_backend,
)

logger = logging.getLogger(__name__)


PreserveFileSharingMode = Literal["mount"]
_PRESERVE_FILE_SHARING_MODE: PreserveFileSharingMode = "mount"


def _normalize_fs_entry(entry: Any) -> dict[str, str] | None:
    if entry is None:
        return None
    if isinstance(entry, str):
        path = entry.strip()
        if not path:
            return None
        return {"path": path}
    if isinstance(entry, dict):
        path = str(entry.get("path") or "").strip()
        if not path:
            return None
        return {"path": path}
    return None


def _sandbox_files_entry_path(entry: Any) -> str | None:
    """Extract the path string from a sandbox.files allow/deny entry."""
    normalized = _normalize_fs_entry(entry)
    if normalized is None:
        return None
    return normalized["path"]


def _is_strict_path_prefix(parent: str, child: str) -> bool:
    """Return True when ``parent`` is a strict directory ancestor of ``child``."""
    parent_norm = parent.rstrip("/") or "/"
    child_norm = child.rstrip("/") or "/"
    if parent_norm == child_norm:
        return False
    if parent_norm == "/":
        return child_norm != "/"
    return child_norm.startswith(parent_norm + "/")


def validate_sandbox_files_runtime(files: dict[str, Any] | None) -> None:
    """Reject invalid ``sandbox.files`` shapes."""
    if not isinstance(files, dict):
        return
    for bucket in ("allow", "deny"):
        entries = files.get(bucket)
        if not isinstance(entries, list):
            continue
        for entry in entries:
            _normalize_fs_entry(entry)


def find_nested_files_conflict(
    path: str,
    bucket: str,
    files: dict[str, Any],
) -> str | None:
    """Return an error message when ``path`` would create unsupported nesting.

    Supported: allow parent + deny child (parent rw, child ro).
    Rejected: allow child while deny ancestor exists, or deny parent while allow
    descendant exists (parent deny overrides child allow at mount time).
    """
    target = _resolve_display_path(path)
    if target is None:
        return None

    if bucket == "allow":
        for entry in files.get("deny") or []:
            deny_path = _sandbox_files_entry_path(entry)
            if deny_path is None:
                continue
            deny_resolved = _resolve_display_path(deny_path)
            if deny_resolved is not None and _is_strict_path_prefix(deny_resolved, target):
                return (
                    f"cannot allow {path!r}: ancestor {deny_path!r} is deny_write; "
                    f"remove `/sandbox files remove {deny_path}` first"
                )
    elif bucket == "deny":
        for entry in files.get("allow") or []:
            allow_path = _sandbox_files_entry_path(entry)
            if allow_path is None:
                continue
            allow_resolved = _resolve_display_path(allow_path)
            if allow_resolved is not None and _is_strict_path_prefix(target, allow_resolved):
                return (
                    f"cannot deny {path!r}: descendant {allow_path!r} is allow_write; "
                    f"remove `/sandbox files remove {allow_path}` first"
                )
    return None


def _resolve_shared_dir(shared_dir: str | Path | None = None) -> Path | None:
    """Resolve sandbox rw bind root (shared downloads + workspace).

    Prefer an explicit ``shared_dir`` (enterprise multi-tenant workspace).
    Otherwise mount ``get_agent_root_dir()`` (e.g. ``~/.jiuwenswarm/agent``)
    rather than only ``agent/jiuwenclaw_workspace``, so sibling download paths remain writable.
    """
    try:
        if shared_dir is not None and str(shared_dir).strip():
            shared = Path(shared_dir).expanduser().resolve()
        else:
            shared = Path(get_agent_root_dir()).expanduser().resolve()
    except (TypeError, ValueError, OSError) as exc:
        logger.debug("[sysop_builder] shared dir resolve failed: %s", exc)
        return None
    if shared == Path(shared.anchor):
        logger.warning(
            "[sysop_builder] refusing to mount filesystem root %s as shared dir",
            shared,
        )
        return None
    try:
        shared.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        logger.warning(
            "[sysop_builder] could not ensure shared dir %s: %s",
            shared,
            exc,
        )
        return None
    if not shared.is_dir():
        logger.debug(
            "[sysop_builder] shared dir %s is not a directory; skipping",
            shared,
        )
        return None
    return shared


# Backward-compatible alias
_resolve_workspace_dir = _resolve_shared_dir


def _resolve_config_ro_path() -> Path | None:
    """Resolve jiuwenswarm config.yaml for ro bind (internal startup_mode only)."""
    try:
        raw = get_config_file()
    except Exception as exc:  # noqa: BLE001
        logger.debug("[sysop_builder] config file path resolve failed: %s", exc)
        return None
    if raw is None:
        return None
    try:
        resolved = Path(raw).expanduser().resolve()
    except OSError as exc:
        logger.warning(
            "[sysop_builder] config file %s could not be resolved: %s",
            raw,
            exc,
        )
        return None
    if not resolved.exists():
        logger.warning(
            "[sysop_builder] config file %s does not exist on host; "
            "skipping from sandbox bind list",
            resolved,
        )
        return None
    return resolved


def _resolve_project_dir(override: str | Path | None) -> Path | None:
    """Resolve the host directory to bind into the sandbox as ``rw``.

    Priority:
      1. ``override`` argument (caller-supplied; useful for tests / explicit
         project pinning when ``cwd`` is not what we want).
      2. ``JIUSWARM_SANDBOX_PROJECT_DIR`` env (allows operations to pin a
         project dir without code changes).
      3. ``Path.cwd()``: the process working directory at the time
         ``build_filesystem_policy`` is called.

    Returns ``None`` when the resolved path doesn't exist, isn't a directory,
    or is the filesystem root (we refuse to ``rw``-bind ``/``; that would
    expose every other host file the user didn't intend to share).
    """
    candidates: list[Path] = []
    if override is not None:
        candidates.append(Path(override))
    env_override = os.getenv("JIUSWARM_SANDBOX_PROJECT_DIR")
    if env_override:
        candidates.append(Path(env_override))
    candidates.append(Path.cwd())

    for cand in candidates:
        try:
            resolved = cand.expanduser().resolve()
        except OSError as exc:
            logger.debug(
                "[sysop_builder] project_dir candidate %s could not be resolved: %s",
                cand, exc,
            )
            continue
        if not resolved.is_dir():
            logger.debug(
                "[sysop_builder] project_dir candidate %s is not a directory; skipping",
                resolved,
            )
            continue
        if resolved == Path(resolved.anchor):
            # Filesystem root (``/`` on POSIX, ``C:\`` on Windows). Refusing
            # to rw-bind root is non-negotiable: it would shadow every other
            # ro mount the policy carefully set up, plus expose host secrets
            # that the user never intended the sandbox to see.
            logger.warning(
                "[sysop_builder] refusing to mount filesystem root %s as rw "
                "project directory; pick a more specific cwd or set "
                "JIUSWARM_SANDBOX_PROJECT_DIR",
                resolved,
            )
            return None
        return resolved
    return None


def _sandbox_isolation_custom_id(
    project_dir: str | Path | None,
    *,
    shared_dir: str | Path | None = None,
    sandbox_url: str | None = None,
) -> str:
    """Stable SysOperation isolation key suffix for per-project sandbox sharing.

    ``sandbox_url`` (box-server endpoint) 折进 digest: 它是沙箱身份的一部分,
    不同端口服务的是不同后端。端口进 key 后, 端口变化生成新 key、注册新 card,
    旧 card 自然被取代, 而非被 registry 按相同 key 复用到陈旧端口的旧 card。
    card 构建侧从 ``JiuwenBoxRunner.instance().get_owned_endpoint()`` 取本轮存活
    端口传入, 保证 key 与 base_url 同源。
    """
    resolved = _resolve_project_dir(project_dir)
    endpoint_token = (sandbox_url or "").strip().lower().rstrip("/")
    if is_enterprise():
        # Match the trusted workspace mounted for this tenant. A default
        # project must not reuse another tenant's cached sandbox client.
        root = Path(shared_dir if shared_dir is not None else get_agent_root_dir()).expanduser().resolve()
        scope = json.dumps(
            [
                str(root),
                str(resolved) if resolved is not None else None,
                endpoint_token,
            ]
        )
        digest = hashlib.sha256(scope.encode("utf-8")).hexdigest()[:24]
        return f"workspace_project_{digest}"
    if resolved is None:
        base = "project_default"
    else:
        digest = hashlib.sha256(str(resolved).encode("utf-8")).hexdigest()[:16]
        base = f"project_{digest}"
    if not endpoint_token:
        return base
    ep_digest = hashlib.sha256(endpoint_token.encode("utf-8")).hexdigest()[:8]
    return f"{base}_ep_{ep_digest}"


def _resolve_agent_root_dir() -> Path | None:
    """Resolve agent_root for yuanrong identity mount (enterprise_dev-style)."""
    try:
        agent_root = Path(get_agent_root_dir()).expanduser().resolve()
    except OSError as exc:
        logger.debug("[sysop_builder] agent_root resolve failed: %s", exc)
        return None
    if agent_root == Path(agent_root.anchor):
        logger.warning(
            "[sysop_builder] refusing to mount filesystem root %s as agent_root",
            agent_root,
        )
        return None
    try:
        agent_root.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        logger.warning(
            "[sysop_builder] could not ensure agent_root %s: %s",
            agent_root,
            exc,
        )
        return None
    if not agent_root.is_dir():
        logger.warning(
            "[sysop_builder] agent_root %s is not a directory; skipping mount",
            agent_root,
        )
        return None
    return agent_root


def _merge_yuanrong_mounts(
    agent_root_mount: dict[str, Any],
    config_mounts: list[Any] | None,
) -> list[dict[str, Any]]:
    """Merge forced agent_root mount with optional yaml mounts; dedupe by source+target."""
    merged: list[dict[str, Any]] = [dict(agent_root_mount)]
    seen = {
        (
            str(agent_root_mount.get("source") or ""),
            str(agent_root_mount.get("target") or ""),
        )
    }
    for entry in config_mounts or []:
        if not isinstance(entry, dict):
            continue
        source = str(entry.get("source") or "").strip()
        target = str(entry.get("target") or source).strip()
        if not source or not target:
            continue
        key = (source, target)
        if key in seen:
            continue
        seen.add(key)
        mount = {
            "source": source,
            "target": target,
            "readonly": bool(entry.get("readonly", False)),
        }
        merged.append(mount)
    return merged


def _skill_state_paths(shared_root: Path | None) -> list[Path]:
    from jiuwenswarm.common.utils import get_agent_sessions_dir, get_user_workspace_dir

    paths = [get_agent_sessions_dir(), get_user_workspace_dir() / ".skill_authorization"]
    if shared_root is not None:
        paths.extend([shared_root / "sessions", shared_root / "agent" / "sessions"])
    return paths


def _protect_yuanrong_skill_state(mounts: list[dict[str, Any]], agent_root: Path) -> list[dict[str, Any]]:
    """Keep service state read-only beneath writable workspace mounts."""
    protected = _skill_state_paths(agent_root)
    for mount in mounts:
        if mount.get("readonly"):
            continue
        source = Path(mount["source"]).expanduser().resolve()
        target = Path(mount["target"]).expanduser()
        if any(source == path.resolve() or path.resolve() in source.parents for path in protected):
            raise ValueError("yuanrong mount cannot override service-owned session state")
        if source != target and any(source in path.resolve().parents for path in protected):
            raise ValueError("yuanrong mount cannot alias service-owned session state")
    result = list(mounts)
    for path in protected:
        path.mkdir(parents=True, exist_ok=True)
        resolved = str(path.resolve())
        result.append({"source": resolved, "target": resolved, "readonly": True})
    return result


def _build_yuanrong_extra_params() -> dict[str, Any]:
    """Assemble yuanrong provider extra_params; always identity-mount agent_root."""
    endpoint = get_sandbox_endpoint()
    executor = str(endpoint.get("executor") or "docker").strip().lower() or "docker"
    agent_root = _resolve_agent_root_dir()
    if agent_root is None:
        raise ValueError("yuanrong sandbox requires a resolvable agent_root directory")

    agent_root_str = str(agent_root)
    agent_root_mount = {
        "source": agent_root_str,
        "target": agent_root_str,
        "readonly": False,
    }
    config_mounts = endpoint.get("mounts")
    if not isinstance(config_mounts, list):
        config_mounts = None

    extra_params: dict[str, Any] = {
        "executor": executor,
        "mounts": _protect_yuanrong_skill_state(
            _merge_yuanrong_mounts(agent_root_mount, config_mounts), agent_root
        ),
    }

    workdir = endpoint.get("workdir")
    if workdir is not None and str(workdir).strip():
        extra_params["workdir"] = str(workdir).strip()
    else:
        extra_params["workdir"] = agent_root_str

    for key in ("image", "cpu", "cpu_limit", "memory", "mem_limit", "rootfs"):
        if key not in endpoint:
            continue
        value = endpoint[key]
        if key == "rootfs":
            if isinstance(value, dict):
                rootfs = dict(value)
                existing = rootfs.get("mounts")
                rootfs["mounts"] = _protect_yuanrong_skill_state(
                    _merge_yuanrong_mounts(
                        agent_root_mount,
                        existing if isinstance(existing, list) else None,
                    ),
                    agent_root,
                )
                if "workdir" not in rootfs or not str(rootfs.get("workdir") or "").strip():
                    rootfs["workdir"] = extra_params["workdir"]
                extra_params["rootfs"] = rootfs
            continue
        if value is not None:
            extra_params[key] = value
    return extra_params


def build_yuanrong_sandbox_status_view() -> dict[str, Any]:
    """Read-only yuanrong status for TUI ``/sandbox`` (enabled / executor / mounts)."""
    runtime = get_sandbox_runtime()
    endpoint = get_sandbox_endpoint()
    executor = str(endpoint.get("executor") or "docker").strip().lower() or "docker"
    try:
        mounts = list(_build_yuanrong_extra_params().get("mounts") or [])
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "[sysop_builder] yuanrong status mounts fallback: %s",
            exc,
        )
        config_mounts = endpoint.get("mounts")
        mounts = [
            {
                "source": str(entry.get("source") or "").strip(),
                "target": str(entry.get("target") or entry.get("source") or "").strip(),
                "readonly": bool(entry.get("readonly", False)),
            }
            for entry in (config_mounts if isinstance(config_mounts, list) else [])
            if isinstance(entry, dict) and str(entry.get("source") or "").strip()
        ]
    return {
        "type": "yuanrong",
        "enabled": bool(runtime.get("enabled")),
        "executor": executor,
        "mounts": mounts,
    }


def build_filesystem_policy(
    files_runtime: dict[str, Any] | None,
    *,
    project_dir: str | Path | None = None,
    is_code_agent: bool = False,
    startup_mode: str | None = None,
    shared_dir: str | Path | None = None,
) -> tuple[dict[str, Any], list[dict[str, str]]]:
    """build jiuwenbox filesystem policy."""
    del is_code_agent  # retained for caller compatibility
    files_runtime = files_runtime or {}
    validate_sandbox_files_runtime(files_runtime)
    effective_startup_mode = (
        startup_mode if startup_mode is not None else get_sandbox_startup_mode()
    )

    allow_files: list[dict[str, Any]] = []
    allow_dirs: list[dict[str, Any]] = []
    bind_mounts: list[dict[str, Any]] = []
    upload_list: list[dict[str, str]] = []
    writable_paths: list[str] = []
    read_write_promote: list[str] = []
    read_only_promote: list[str] = []

    def _record_rw_bind(
        host_path: str,
        sandbox_path: str,
        *,
        is_dir: bool,
        permissions: str,
    ) -> None:
        """Register an rw bind mount (used by intrinsic / project-dir paths).

        We deliberately do NOT also append the path to ``allow_files`` /
        ``allow_dirs``: jiuwenbox's policy validator rejects any
        ``bind_mount.sandbox_path`` that also appears in ``filesystem_policy
        .files`` (or ``.directories``) with
        ``"Filesystem file path '<x>' conflicts with a bind mount"``. Earlier
        revisions duplicated bind-mounted paths into the allow lists so that
        ``/sandbox status`` could read "what's writable" from a single
        place, but that view is now computed independently by
        :func:`list_effective_sandbox_files`, so the redundancy serves no
        purpose and actively breaks sandbox creation in mount mode.

        ``permissions`` is intentionally unused for the same reason -- bind
        mounts carry their own mode; the previous ``permissions`` value is
        kept in the signature so the callers (intrinsic / intrinsic-dir /
        project-dir) stay symmetric and self-documenting at the call site.
        """
        del permissions  # retained on the signature for caller-side symmetry
        bind_mounts.append({
            "host_path": host_path,
            "sandbox_path": sandbox_path,
            "mode": "rw",
        })
        if sandbox_path not in writable_paths:
            writable_paths.append(sandbox_path)

    def _record_user_deny_bind(host_path: str, sandbox_path: str) -> None:
        """Register a deny_write bind: ``bind_mount mode=rw`` + ``read_only`` patch."""
        bind_mounts.append({
            "host_path": host_path,
            "sandbox_path": sandbox_path,
            "mode": "rw",
        })
        if sandbox_path not in read_only_promote:
            read_only_promote.append(sandbox_path)

    def _record_ro_resource_bind(host_path: str, sandbox_path: str) -> None:
        """Register a built-in readonly resource bind (intrinsic host data).

        Used for resources the sandbox must be able to *read* but never
        write — currently only :func:`get_config_file` (sensitive
        credentials). The intent is distinct from :func:`_record_user_deny_bind`,
        which represents a user-driven ``files.deny`` entry where the
        underlying host path is normally rw and deny is just an extra
        constraint. Here the host path is *intrinsically* read-only from
        the sandbox's perspective and there is no user-side rw semantics
        to preserve.

        The built-in skills directory is intentionally **not** routed
        through this helper; it is rw-mountable so the sandboxed agent
        can also edit / install skills. See the call site in
        :func:`build_filesystem_policy`.

        Implementation: ``mode=ro`` bind + ``read_only_promote`` belt-and-
        suspenders.

        - ``mode=ro`` makes the first-pass mount land in bwrap's
          ``--ro-bind`` stage, which is the natural and self-documenting
          encoding for "ro intrinsic resource".
        - The :data:`read_only_promote` entry adds the path to the policy
          ``read_only`` list, granting Landlock read-only access and
          scheduling a trailing ``--remount-ro``. That remount flips the file
          back to read-only when a later rw bind overlays it; it resolves
          because :meth:`BwrapConfig.to_args` emits a ro-bind nested under a
          rw parent *after* the rw parent (see
          ``_partition_nested_ro_binds`` in ``bwrap.py``).
        """
        bind_mounts.append({
            "host_path": host_path,
            "sandbox_path": sandbox_path,
            "mode": "ro",
        })
        if sandbox_path not in read_only_promote:
            read_only_promote.append(sandbox_path)

    mounted_rw_paths: set[str] = set()

    def _mount_rw_dir(resolved: Path) -> None:
        path_str = str(resolved)
        if path_str in mounted_rw_paths:
            return
        _record_rw_bind(path_str, path_str, is_dir=True, permissions="0777")
        mounted_rw_paths.add(path_str)

    resolved_workspace = _resolve_shared_dir(shared_dir)
    if resolved_workspace is not None:
        _mount_rw_dir(resolved_workspace)

    resolved_project = _resolve_project_dir(project_dir)
    if resolved_project is not None:
        _mount_rw_dir(resolved_project)

    if effective_startup_mode == "internal":
        config_path = _resolve_config_ro_path()
        if config_path is not None:
            config_str = str(config_path)
            _record_ro_resource_bind(config_str, config_str)

    # Session metadata is service-owned. A writable tenant/project parent must
    # never let a tool edit, rename or remove Skill authorization files.
    # Cover both default agent roots and explicit enterprise tenant roots.
    protected_paths = _skill_state_paths(resolved_workspace)
    if resolved_project is not None and any(
        resolved_project == path.resolve() or path.resolve() in resolved_project.parents
        for path in protected_paths
    ):
        raise ValueError("project_dir cannot be a service-owned session directory")
    for protected in protected_paths:
        protected.mkdir(parents=True, exist_ok=True)
        protected_str = str(protected.resolve())
        _record_ro_resource_bind(protected_str, protected_str)

    for entry in files_runtime.get("allow") or []:
        normalized = _normalize_fs_entry(entry)
        if normalized is None:
            continue
        path = normalized["path"].rstrip("/") or "/"
        normalized["path"] = path
        host = Path(path)
        if not host.exists():
            raise FileNotFoundError(
                f"sandbox files.allow path does not exist on host: {path!r}"
            )
        resolved_host = host.resolve()
        if resolved_host != host and any(
            resolved_host == protected.resolve() or resolved_host in protected.resolve().parents
            for protected in protected_paths
        ):
            raise ValueError("sandbox files.allow cannot alias service-owned session state")
        if any(resolved_host == protected.resolve() or protected.resolve() in resolved_host.parents
               for protected in protected_paths):
            raise ValueError("sandbox files.allow cannot override service-owned session state")
        _record_rw_bind(
            path,
            path,
            is_dir=host.is_dir(),
            permissions="0666",
        )
        if path not in read_write_promote:
            read_write_promote.append(path)

    for entry in files_runtime.get("deny") or []:
        normalized = _normalize_fs_entry(entry)
        if normalized is None:
            continue
        path = normalized["path"].rstrip("/") or "/"
        normalized["path"] = path
        host = Path(path)
        if not host.exists():
            raise FileNotFoundError(
                f"sandbox files.deny path does not exist on host: {path!r}"
            )
        _record_user_deny_bind(path, path)

    fs_policy: dict[str, Any] = {
        "files": allow_files,
        "directories": allow_dirs,
    }
    if bind_mounts:
        fs_policy["bind_mounts"] = bind_mounts
    if read_write_promote:
        fs_policy["read_write"] = read_write_promote
    if read_only_promote:
        fs_policy["read_only"] = read_only_promote

    return {"filesystem_policy": fs_policy}, upload_list


def build_process_policy() -> dict[str, Any]:
    """获取当前进程的有效用户名与用户组名。

    仅企业版（Linux 容器）调用：使用 ``geteuid`` / ``getegid`` 解析有效身份；
    若 passwd/group 中无对应条目, 则回退为 UID/GID 的字符串形式。
    非 POSIX 平台（如 Windows 单机版）返回空 dict，调用方跳过 process 段。
    """
    if not hasattr(os, "geteuid"):
        return {}
    import grp
    import pwd

    uid = os.geteuid()
    gid = os.getegid()
    try:
        username = pwd.getpwuid(uid).pw_name
    except KeyError:
        username = str(uid)
    try:
        groupname = grp.getgrgid(gid).gr_name
    except KeyError:
        groupname = str(gid)

    process_policy: dict[str, Any] = {
        "run_as_user": username,
        "run_as_group": groupname,
    }
    return process_policy


def _tenant_isolation_prefix(shared_dir: str | Path | None) -> str | None:
    """会话级隔离键的租户命名空间（仅企业版）。

    项目级键（CUSTOM）的 ``custom_id`` 里已经折进了企业租户的工作区，见
    ``_sandbox_isolation_custom_id``；会话级键（SESSION）的身份只有 session_id，
    没有这一维度。企业版在这里补上，避免不同租户的同名会话落到同一个载体。
    """
    if not is_enterprise():
        return None
    root = Path(
        shared_dir if shared_dir is not None else get_agent_root_dir()
    ).expanduser().resolve()
    digest = hashlib.sha256(str(root).encode("utf-8")).hexdigest()[:12]
    return f"tenant_{digest}"


def resolve_plugin_backend(
    launcher_type: str | None,
    launcher_params: Mapping[str, Any] | None = None,
) -> ResolvedBackend | None:
    """组卡与适配器共用的后端解析入口（本地载体返回 None）。

    后端的配置由后端自己校验，平台不代为检查；这里解析声明需要用到配置。配置不符合后端的
    配置模型时记 error 并按后端的默认值解析，让组卡结果和 agent 的工作目录保持一致；真正
    创建载体时后端会再次校验并报错。

    按默认值也构造不出配置（模型有必填字段），或 ``sandbox_workspace`` 不是沙箱内可用的
    路径时，没有合理的默认值可以回退，抛 :class:`SandboxBackendConfigError`。
    """
    try:
        return resolve_sandbox_backend(launcher_type, launcher_params)
    except ValidationError as exc:
        logger.error(
            "[sysop_builder] sandbox.%s 不符合后端的配置模型，按后端默认值解析: %s",
            str(launcher_type or "").strip().lower(),
            exc,
        )
        try:
            return resolve_sandbox_backend(launcher_type, None)
        except ValidationError as retry_exc:
            raise SandboxBackendConfigError(
                f"sandbox.{str(launcher_type or '').strip().lower()} 缺少必填配置，"
                "且后端的配置模型没有可用的默认值"
            ) from retry_exc


def create_sandbox_sysop_card(
    sandbox_url: str,
    sandbox_type: str,
    *,
    files_runtime: dict[str, Any] | None = None,
    excluded_commands: list[str] | None = None,
    idle_ttl_seconds: int | None = None,
    idle_check_interval: int | None = None,
    fallback_on_failure: bool = False,
    project_dir: str | Path | None = None,
    is_code_agent: bool = False,
    startup_mode: str | None = None,
    shared_dir: str | Path | None = None,
    launcher_type: str | None = None,
    launcher_params: dict[str, Any] | None = None,
) -> SysOperationCard | None:
    """Create sandbox SysOperationCard (pre_deploy / plugin launcher / yuanrong).

    ``launcher_type`` 为空或 ``pre_deploy`` 时沿用现状（``PreDeployLauncherConfig``）；
    其它取值表示"载体由插件创建"，此时 ``launcher_params`` 作为插件自定义参数
    整块放进 ``extra_params``，框架不解释其内容。载体的工作区模式、隔离粒度和
    载体内工作区来自后端的声明（``resolve_plugin_backend``）。
    """
    _t0 = time.monotonic()
    # 触发 sandbox provider 注册（@SandboxRegistry.provider 装饰器副作用）
    import openjiuwen.extensions.sys_operation.sandbox.providers  # noqa: F401

    normalized_type = str(sandbox_type or "").strip().lower()
    normalized_launcher = str(launcher_type or "").strip().lower()
    is_plugin_launcher = bool(normalized_launcher) and normalized_launcher != "pre_deploy"
    if is_plugin_launcher and normalized_type == "yuanrong":
        raise ValueError(
            "sandbox.type=yuanrong 由 provider 自行创建沙箱，不能同时配置 "
            f"sandbox.launcher_type={normalized_launcher!r}"
        )
    if is_plugin_launcher and not normalized_type:
        # 插件路径未配置 type 时按 jiuwenbox 交互（载体里跑的就是它），
        # 避免落到 SandboxLauncherConfig.sandbox_type 的默认值 "mock"。
        normalized_type = "jiuwenbox"
        sandbox_type = "jiuwenbox"
        logger.warning(
            "[sysop_builder] sandbox.type 未配置，launcher_type=%r 路径默认使用 "
            "type=jiuwenbox",
            normalized_launcher,
        )
    isolation_custom_id = ""
    try:
        if normalized_type == "yuanrong":
            extra_params = _build_yuanrong_extra_params()
            isolation_custom_id = _sandbox_isolation_custom_id(
                project_dir, shared_dir=shared_dir, sandbox_url=sandbox_url,
            )
            gateway_config = SandboxGatewayConfig(
                isolation=SandboxIsolationConfig(
                    container_scope=ContainerScope.CUSTOM,
                    custom_id=isolation_custom_id,
                ),
                launcher_config=PreDeployLauncherConfig(
                    base_url=sandbox_url,
                    sandbox_type="yuanrong",
                    idle_ttl_seconds=idle_ttl_seconds,
                    extra_params=extra_params,
                ),
            )
            sysop_card = SysOperationCard(
                mode=OperationMode.SANDBOX,
                work_config=LocalWorkConfig(shell_allowlist=None),
                gateway_config=gateway_config,
            )
            logger.info(
                "[sysop_builder] yuanrong SysOperationCard created:\n"
                "  base_url=%s sandbox_type=yuanrong\n"
                "  isolation_custom_id=%s\n"
                "  idle_ttl=%s\n"
                "  executor=%s workdir=%s\n"
                "  mounts(%d)=%s",
                sandbox_url,
                isolation_custom_id,
                idle_ttl_seconds,
                extra_params.get("executor"),
                extra_params.get("workdir"),
                len(extra_params.get("mounts") or []),
                extra_params.get("mounts") or [],
            )
            logger.info(
                "[SandboxPerf] sysop_builder.create_sandbox_card: agent_id=%s "
                "sandbox_type=yuanrong total_ms=%.1f",
                isolation_custom_id,
                (time.monotonic() - _t0) * 1000,
            )
            return sysop_card

        _t_policy0 = time.monotonic()
        # 后端声明决定策略形态。远端工作区（脑手分离）时框架不写 bind_mounts——
        # host_path（载体上的数据目录）由后端在自己的 launch() 里建好并声明，是后端
        # 自己的事，框架不知道也不该替它定。框架只给载体内工作区（agent cwd 用它）+
        # isolation_key（分槽标识）；policy 空，bind_mounts 由后端创建载体时写入。
        backend = (
            resolve_plugin_backend(normalized_launcher, launcher_params)
            if is_plugin_launcher
            else None
        )
        remote_workspace = backend.workspace if backend is not None else None
        if remote_workspace:
            policy: dict[str, Any] = {}
            upload_list: list[dict[str, str]] = []
        else:
            policy, upload_list = build_filesystem_policy(
                files_runtime,
                project_dir=project_dir,
                is_code_agent=is_code_agent,
                startup_mode=startup_mode,
                shared_dir=shared_dir,
            )
        policy_ms = (time.monotonic() - _t_policy0) * 1000
        if is_enterprise():
            process_policy = build_process_policy()
            if process_policy:
                policy['process'] = process_policy
        effective_fallback = bool(fallback_on_failure)
        if is_plugin_launcher and effective_fallback:
            # 插件路径 fail-closed：provider 的"失败回落本地执行"会让用户在
            # 宿主机裸跑而不自知，配置里写了也不生效。
            logger.warning(
                "[sysop_builder] launcher_type=%r 为插件后端，"
                "sandbox.fallback_on_failure 不生效（禁止静默回落本地执行）",
                normalized_launcher,
            )
            effective_fallback = False
        extra_params = {
            "policy": policy,
            "policy_mode": "append",
            "excluded_commands": list(excluded_commands or []),
            "fallback_on_failure": effective_fallback,
            "preserve_file_sharing_mode": _PRESERVE_FILE_SHARING_MODE,
            "preserve_files_upload": upload_list,
        }

        if idle_check_interval is not None:
            extra_params["idle_check_interval"] = idle_check_interval

        # 隔离粒度由后端声明（resolve_sandbox_backend）：本地载体固定项目级；插件载体取
        # 后端的 isolation 声明，旧 launcher 没有声明时同样是项目级。会话级的身份只有
        # session_id，企业版用 prefix 补回项目级键里原有的租户维度。
        if is_plugin_launcher:
            container_scope = (
                ContainerScope.SESSION
                if backend is not None and backend.session_isolated
                else ContainerScope.CUSTOM
            )
            isolation_prefix = (
                _tenant_isolation_prefix(shared_dir)
                if container_scope == ContainerScope.SESSION
                else None
            )
            isolation_custom_id = (
                ""
                if container_scope == ContainerScope.SESSION
                else _sandbox_isolation_custom_id(
                    project_dir,
                    shared_dir=shared_dir,
                    sandbox_url=None,
                )
            )
        else:
            container_scope = ContainerScope.CUSTOM
            isolation_prefix = None
            isolation_custom_id = _sandbox_isolation_custom_id(
                project_dir,
                shared_dir=shared_dir,
                sandbox_url=sandbox_url,
            )
        if is_plugin_launcher:
            # 插件自定义参数在前，框架保留键在后：policy / policy_mode 等由
            # jiuwenbox provider 消费，插件不得覆盖。
            launcher_extra = dict(launcher_params or {})
            launcher_extra.update(extra_params)
            launcher_config = SandboxLauncherConfig(
                launcher_type=normalized_launcher,
                sandbox_type=sandbox_type,
                idle_ttl_seconds=idle_ttl_seconds,
                extra_params=launcher_extra,
            )
        else:
            launcher_config = PreDeployLauncherConfig(
                base_url=sandbox_url,
                sandbox_type=sandbox_type,
                idle_ttl_seconds=idle_ttl_seconds,
                extra_params=extra_params,
            )
        gateway_config = SandboxGatewayConfig(
            isolation=SandboxIsolationConfig(
                container_scope=container_scope,
                custom_id=isolation_custom_id,
                prefix=isolation_prefix,
            ),
            launcher_config=launcher_config,
        )
        sysop_card = SysOperationCard(
            mode=OperationMode.SANDBOX,
            work_config=LocalWorkConfig(shell_allowlist=None),
            gateway_config=gateway_config,
        )

        logger.info(
            "[sysop_builder] sandbox SysOperationCard created:\n"
            "  base_url=%s sandbox_type=%s\n"
            "  container_scope=%s isolation_custom_id=%s isolation_prefix=%s\n"
            "  remote_workspace=%s\n"
            "  launcher_type=%s\n"
            "  idle_ttl=%s idle_check_interval=%s\n"
            "  preserve_file_sharing_mode=%s\n"
            "  excluded_commands(%d)=%s\n"
            "  policy=%s\n"
            "  preserve_files_upload(%d)=%s\n"
            "  policy_mode=%s",
            sandbox_url,
            sandbox_type,
            container_scope.value,
            isolation_custom_id,
            isolation_prefix,
            remote_workspace,
            normalized_launcher or "pre_deploy",
            idle_ttl_seconds,
            idle_check_interval,
            _PRESERVE_FILE_SHARING_MODE,
            len(extra_params["excluded_commands"]),
            extra_params["excluded_commands"] or "[]",
            json.dumps(policy, ensure_ascii=False, indent=2),
            len(upload_list),
            upload_list or [],
            extra_params["policy_mode"],
        )
        logger.info(
            "[SandboxPerf] sysop_builder.create_sandbox_card: agent_id=%s "
            "policy_ms=%.1f total_ms=%.1f",
            isolation_custom_id,
            policy_ms,
            (time.monotonic() - _t0) * 1000,
        )
        return sysop_card
    except SandboxBackendConfigError:
        # 插件路径 fail-closed（N14）：后端配置有误且没有默认值可用时，必须让使用者看到
        # 错误。这里不能像其它异常那样返回 None——那会让调用方改用本机执行，等于静默
        # 跳过沙箱隔离。
        logger.exception("[sysop_builder] sandbox backend config is invalid")
        raise
    except Exception as exc:  # noqa: BLE001
        logger.warning("[sysop_builder] create sandbox sysop card failed: %s", exc)
        logger.info(
            "[SandboxPerf] sysop_builder.create_sandbox_card: agent_id=%s ok=0 "
            "total_ms=%.1f",
            isolation_custom_id or "-",
            (time.monotonic() - _t0) * 1000,
        )
        return None


# ── Delivery verification (protected-task) execution context ──────────────
#
# A registered delivery task is reviewed in a dedicated, throw-away sandbox.
# The candidate artifacts and the original inputs are mounted read-only; the
# only writable mount is an isolated scratch directory. The project root and
# the shared agent workspace are never mounted here. Hiding write tools from
# the model is *not* a substitute for mount isolation: a verification run must
# be unable to mutate the candidate, the inputs or the original project even
# if it calls a write-capable tool or shell command.

_DELIVERY_VERIFICATION_SCOPE = "delivery_verification"


def _resolve_delivery_path(
    raw: str | Path,
    *,
    field: str,
    require_exists: bool = False,
    require_dir: bool = False,
) -> Path:
    """Resolve a delivery path to its canonical absolute form.

    ``Path.resolve()`` follows every symlink in the path, which is exactly the
    property the alias checks below need: a symlink alias of the candidate or
    the project must compare equal to its target.
    """
    try:
        path = Path(raw).expanduser()
    except (TypeError, ValueError, OSError) as exc:
        raise ValueError(f"{field} is not a valid path: {raw!r}") from exc
    try:
        resolved = path.resolve()
    except (OSError, RuntimeError) as exc:
        raise ValueError(f"{field} cannot be resolved: {path}") from exc
    if require_exists and not resolved.exists():
        raise ValueError(f"{field} does not exist: {resolved}")
    if require_dir and not resolved.is_dir():
        raise ValueError(f"{field} must be a directory: {resolved}")
    return resolved


def _paths_overlap(left: Path, right: Path) -> bool:
    """True when two canonical paths are equal or one contains the other."""
    return left == right or left in right.parents or right in left.parents


def _reject_overlapping_delivery_paths(
    left: Path,
    right: Path,
    *,
    left_name: str,
    right_name: str,
) -> None:
    if _paths_overlap(left, right):
        raise ValueError(
            f"{left_name} must not overlap or alias {right_name}: "
            f"{left} <-> {right}"
        )


def _delivery_protected_state_paths(shared_root: Path | None) -> list[Path]:
    """Service-owned state that must never become writable through scratch."""
    try:
        protected = _skill_state_paths(shared_root)
    except Exception as exc:  # noqa: BLE001 - tenant context may be unavailable
        logger.warning(
            "[sysop_builder] cannot resolve service-owned session paths for "
            "delivery verification: %s",
            exc,
        )
        return []
    resolved: list[Path] = []
    for path in protected:
        try:
            resolved.append(path.expanduser().resolve())
        except (OSError, RuntimeError):
            logger.warning(
                "[sysop_builder] skip unresolvable service-owned path %s", path
            )
    return resolved


def _resolve_delivery_verification_context(
    *,
    candidate_dir: str | Path,
    scratch_dir: str | Path,
    inputs_dir: str | Path | None = None,
    project_dir: str | Path | None = None,
    extra_read_only_paths: list[str | Path] | tuple[str | Path, ...] | None = None,
    shared_dir: str | Path | None = None,
) -> tuple[Path, Path, Path | None, tuple[Path, ...]]:
    """Resolve and validate delivery verification mounts.

    Returns ``(candidate, scratch, inputs, extra_read_only)``. Raises
    :class:`ValueError` for missing/invalid paths and for any alias or
    containment relationship that would let the writable scratch directory
    reach the candidate, the inputs, the project or service-owned state.
    """
    candidate = _resolve_delivery_path(
        candidate_dir, field="candidate_dir", require_exists=True, require_dir=True
    )
    scratch = _resolve_delivery_path(scratch_dir, field="scratch_dir")
    inputs = (
        _resolve_delivery_path(
            inputs_dir, field="inputs_dir", require_exists=True, require_dir=True
        )
        if inputs_dir is not None and str(inputs_dir).strip()
        else None
    )
    project = (
        _resolve_delivery_path(project_dir, field="project_dir")
        if project_dir is not None and str(project_dir).strip()
        else _resolve_project_dir(None)
    )
    extras: list[Path] = []
    raw_extras: Any = extra_read_only_paths
    if isinstance(raw_extras, (str, Path)):
        raw_extras = [raw_extras]
    for raw in raw_extras or []:
        if raw is None or not str(raw).strip():
            continue
        extras.append(
            _resolve_delivery_path(
                raw, field="extra_read_only_paths", require_exists=True
            )
        )

    shared_root = (
        _resolve_delivery_path(shared_dir, field="shared_dir")
        if shared_dir is not None and str(shared_dir).strip()
        else None
    )
    protected = _delivery_protected_state_paths(shared_root)

    # The scratch directory is the only writable mount, so it must be disjoint
    # from every read-only source and from service-owned session state.
    for path, name in (
        (candidate, "candidate_dir"),
        *((path, "inputs_dir") for path in ([inputs] if inputs else [])),
        *((path, "project_dir") for path in ([project] if project else [])),
        *((path, "extra_read_only_paths") for path in extras),
        *((path, "service-owned session state") for path in protected),
    ):
        _reject_overlapping_delivery_paths(
            scratch, path, left_name="scratch_dir", right_name=name
        )

    # The shared workspace itself is never mounted, so scratch must not alias
    # it or nest inside it: scratch under shared_dir would turn a sub-directory
    # of the shared workspace into a writable mount.
    if shared_root is not None:
        _reject_overlapping_delivery_paths(
            scratch, shared_root, left_name="scratch_dir", right_name="shared_dir"
        )

    # The candidate itself is read-only, but it must not be the project (or a
    # sub/parent of it): a candidate inside the project would still expose the
    # original tree to verification code and blur "candidate vs. project".
    if project is not None:
        _reject_overlapping_delivery_paths(
            candidate, project, left_name="candidate_dir", right_name="project_dir"
        )

    # Only create the scratch directory after validation so a rejected path
    # never has side effects inside the candidate/project.
    if not scratch.exists():
        try:
            scratch.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise ValueError(
                f"scratch_dir could not be created: {scratch}"
            ) from exc
    if not scratch.is_dir():
        raise ValueError(f"scratch_dir must be a directory: {scratch}")

    return candidate, scratch, inputs, tuple(extras)


def _build_delivery_verification_policy_from_context(
    candidate: Path,
    scratch: Path,
    inputs: Path | None,
    extras: tuple[Path, ...],
) -> tuple[dict[str, Any], list[dict[str, str]]]:
    bind_mounts: list[dict[str, Any]] = []
    read_only: list[str] = []
    for path in (candidate, *([inputs] if inputs else []), *extras):
        host_path = str(path)
        if host_path in read_only:
            # Candidate / inputs / extras may legitimately canonicalize to the
            # same directory; emit one bind mount to keep the policy valid.
            continue
        bind_mounts.append(
            {"host_path": host_path, "sandbox_path": host_path, "mode": "ro"}
        )
        read_only.append(host_path)
    scratch_path = str(scratch)
    bind_mounts.append(
        {"host_path": scratch_path, "sandbox_path": scratch_path, "mode": "rw"}
    )

    fs_policy: dict[str, Any] = {
        "files": [],
        "directories": [],
        "bind_mounts": bind_mounts,
    }
    if read_only:
        fs_policy["read_only"] = read_only
    fs_policy["read_write"] = [scratch_path]
    return {"filesystem_policy": fs_policy}, []


def build_delivery_verification_policy(
    *,
    candidate_dir: str | Path,
    scratch_dir: str | Path,
    inputs_dir: str | Path | None = None,
    project_dir: str | Path | None = None,
    extra_read_only_paths: list[str | Path] | tuple[str | Path, ...] | None = None,
    shared_dir: str | Path | None = None,
    startup_mode: str | None = None,
) -> tuple[dict[str, Any], list[dict[str, str]]]:
    """Build a filesystem policy for a read-only delivery verification run.

    ``candidate_dir``, ``inputs_dir`` and every ``extra_read_only_paths`` entry
    are bind-mounted ``mode="ro"`` **and** promoted into ``read_only``.
    ``scratch_dir`` is the single ``mode="rw"`` mount. ``project_dir`` and
    ``shared_dir`` are used only for safety checks; neither is mounted, so a
    verification run cannot write to the original project or workspace.

    ``startup_mode`` is accepted for caller symmetry but intentionally ignored:
    the verification context never inherits the ordinary startup mounts
    (config files, shared workspace, session state).
    """
    del startup_mode  # verification never inherits ordinary startup mounts
    candidate, scratch, inputs, extras = _resolve_delivery_verification_context(
        candidate_dir=candidate_dir,
        scratch_dir=scratch_dir,
        inputs_dir=inputs_dir,
        project_dir=project_dir,
        extra_read_only_paths=extra_read_only_paths,
        shared_dir=shared_dir,
    )
    return _build_delivery_verification_policy_from_context(
        candidate, scratch, inputs, extras
    )


def _build_delivery_verification_yuanrong_params(
    candidate: Path,
    scratch: Path,
    inputs: Path | None,
    extras: tuple[Path, ...],
) -> dict[str, Any]:
    """Assemble yuanrong mounts: read-only candidate/inputs, writable scratch."""
    endpoint = get_sandbox_endpoint()
    executor = str(endpoint.get("executor") or "docker").strip().lower() or "docker"
    mounts: list[dict[str, Any]] = []
    seen_read_only: set[str] = set()
    for path in (candidate, *([inputs] if inputs else []), *extras):
        source = str(path)
        if source in seen_read_only:
            continue
        seen_read_only.add(source)
        mounts.append({"source": source, "target": source, "readonly": True})
    scratch_path = str(scratch)
    mounts.append(
        {"source": scratch_path, "target": scratch_path, "readonly": False}
    )

    # No agent_root / shared / project identity mount here: those carry the
    # writable original tree and would defeat the read-only candidate. Only
    # non-mount execution options are inherited from the endpoint config.
    extra_params: dict[str, Any] = {
        "executor": executor,
        "mounts": mounts,
        "workdir": scratch_path,
    }
    for key in ("image", "cpu", "cpu_limit", "memory", "mem_limit"):
        value = endpoint.get(key)
        if value is not None:
            extra_params[key] = value
    return extra_params


def _delivery_verification_isolation_custom_id(
    candidate: Path,
    scratch: Path,
    *,
    inputs: Path | None = None,
    extras: tuple[Path, ...] = (),
    sandbox_url: str | None = None,
) -> str:
    """Distinct isolation key so verification never reuses an ordinary sandbox.

    The ordinary project card keys its sandbox by project dir; reusing that key
    would hand back a container with writable project mounts. The dedicated
    ``delivery_verify_`` prefix and candidate/scratch digest keep the two
    families disjoint.
    """
    endpoint_token = (sandbox_url or "").strip().lower().rstrip("/")
    scope = json.dumps(
        [
            _DELIVERY_VERIFICATION_SCOPE,
            str(candidate),
            str(scratch),
            endpoint_token,
            str(inputs) if inputs is not None else None,
            sorted({str(path) for path in extras}),
        ]
    )
    digest = hashlib.sha256(scope.encode("utf-8")).hexdigest()[:24]
    return f"delivery_verify_{digest}"


def create_delivery_verification_sysop_card(
    sandbox_url: str,
    sandbox_type: str,
    *,
    candidate_dir: str | Path,
    scratch_dir: str | Path,
    inputs_dir: str | Path | None = None,
    project_dir: str | Path | None = None,
    extra_read_only_paths: list[str | Path] | tuple[str | Path, ...] | None = None,
    shared_dir: str | Path | None = None,
    excluded_commands: list[str] | None = None,
    idle_ttl_seconds: int | None = None,
    idle_check_interval: int | None = None,
    fallback_on_failure: bool = False,
    startup_mode: str | None = None,
    launcher_type: str | None = None,
    launcher_params: dict[str, Any] | None = None,
) -> SysOperationCard | None:
    """Create the dedicated SysOperationCard used to verify a delivery task.

    Policy invariants are enforced before any sandbox is created and propagate
    as :class:`ValueError` (never swallowed): the candidate and inputs are
    read-only, scratch is the only writable mount, and no writable alias of the
    project / shared workspace can be introduced through ``launcher_params``.
    """
    del startup_mode  # verification never inherits ordinary startup mounts
    # Trigger sandbox provider registration (decorator side effects).
    import openjiuwen.extensions.sys_operation.sandbox.providers  # noqa: F401

    candidate, scratch, inputs, extras = _resolve_delivery_verification_context(
        candidate_dir=candidate_dir,
        scratch_dir=scratch_dir,
        inputs_dir=inputs_dir,
        project_dir=project_dir,
        extra_read_only_paths=extra_read_only_paths,
        shared_dir=shared_dir,
    )

    normalized_type = str(sandbox_type or "").strip().lower()
    normalized_launcher = str(launcher_type or "").strip().lower()
    is_plugin_launcher = bool(normalized_launcher) and normalized_launcher != "pre_deploy"
    if is_plugin_launcher and normalized_type == "yuanrong":
        raise ValueError(
            "sandbox.type=yuanrong 由 provider 自行创建沙箱，不能同时配置 "
            f"sandbox.launcher_type={normalized_launcher!r}"
        )
    if is_plugin_launcher and not normalized_type:
        normalized_type = "jiuwenbox"
        sandbox_type = "jiuwenbox"
        logger.warning(
            "[sysop_builder] delivery verification sandbox.type 未配置，"
            "launcher_type=%r 路径默认使用 type=jiuwenbox",
            normalized_launcher,
        )

    isolation_custom_id = _delivery_verification_isolation_custom_id(
        candidate, scratch, inputs=inputs, extras=extras, sandbox_url=sandbox_url
    )

    try:
        if normalized_type == "yuanrong":
            extra_params = _build_delivery_verification_yuanrong_params(
                candidate, scratch, inputs, extras
            )
            gateway_config = SandboxGatewayConfig(
                isolation=SandboxIsolationConfig(
                    container_scope=ContainerScope.CUSTOM,
                    custom_id=isolation_custom_id,
                ),
                launcher_config=PreDeployLauncherConfig(
                    base_url=sandbox_url,
                    sandbox_type="yuanrong",
                    idle_ttl_seconds=idle_ttl_seconds,
                    extra_params=extra_params,
                ),
            )
            logger.info(
                "[sysop_builder] delivery verification yuanrong SysOperationCard created:\n"
                "  base_url=%s isolation_custom_id=%s\n"
                "  workdir=%s mounts=%s",
                sandbox_url,
                isolation_custom_id,
                extra_params.get("workdir"),
                extra_params.get("mounts") or [],
            )
            return SysOperationCard(
                mode=OperationMode.SANDBOX,
                work_config=LocalWorkConfig(shell_allowlist=None),
                gateway_config=gateway_config,
            )

        policy, upload_list = _build_delivery_verification_policy_from_context(
            candidate, scratch, inputs, extras
        )
        if is_enterprise():
            process_policy = build_process_policy()
            if process_policy:
                policy["process"] = process_policy

        # Acceptance sandboxes are always fail-closed: a fallback would run the
        # verification on the host without the read-only mount protection, no
        # matter whether the carrier is pre_deploy or a plugin launcher.
        effective_fallback = bool(fallback_on_failure)
        if effective_fallback:
            logger.warning(
                "[sysop_builder] delivery verification 验收沙盒不允许 "
                "sandbox.fallback_on_failure（禁止静默回落本地执行）"
            )
            effective_fallback = False
        extra_params = {
            "policy": policy,
            "policy_mode": "append",
            "excluded_commands": list(excluded_commands or []),
            "fallback_on_failure": effective_fallback,
            "preserve_file_sharing_mode": _PRESERVE_FILE_SHARING_MODE,
            "preserve_files_upload": upload_list,
        }
        if idle_check_interval is not None:
            extra_params["idle_check_interval"] = idle_check_interval

        if is_plugin_launcher:
            # Plugin params are merged first; framework keys win. Mount-like
            # plugin keys are dropped: they could otherwise alias the project
            # or candidate as writable and defeat the read-only policy.
            launcher_extra = dict(launcher_params or {})
            for key in (
                "mounts",
                "bind_mounts",
                "volumes",
                "sandbox_workspace",
                "host_workspace",
                "read_write",
                "filesystem_policy",
                "policy",
            ):
                if key in launcher_extra:
                    logger.warning(
                        "[sysop_builder] delivery verification 忽略插件载体参数 %r："
                        "验收沙盒的挂载与读写策略由框架强制",
                        key,
                    )
                    launcher_extra.pop(key, None)
            launcher_extra.update(extra_params)
            launcher_config = SandboxLauncherConfig(
                launcher_type=normalized_launcher,
                sandbox_type=sandbox_type,
                idle_ttl_seconds=idle_ttl_seconds,
                extra_params=launcher_extra,
            )
        else:
            launcher_config = PreDeployLauncherConfig(
                base_url=sandbox_url,
                sandbox_type=sandbox_type,
                idle_ttl_seconds=idle_ttl_seconds,
                extra_params=extra_params,
            )

        gateway_config = SandboxGatewayConfig(
            isolation=SandboxIsolationConfig(
                container_scope=ContainerScope.CUSTOM,
                custom_id=isolation_custom_id,
            ),
            launcher_config=launcher_config,
        )
        logger.info(
            "[sysop_builder] delivery verification SysOperationCard created:\n"
            "  base_url=%s sandbox_type=%s isolation_custom_id=%s\n"
            "  launcher_type=%s policy=%s",
            sandbox_url,
            sandbox_type,
            isolation_custom_id,
            normalized_launcher or "pre_deploy",
            json.dumps(policy, ensure_ascii=False, indent=2),
        )
        return SysOperationCard(
            mode=OperationMode.SANDBOX,
            work_config=LocalWorkConfig(shell_allowlist=None),
            gateway_config=gateway_config,
        )
    except ValueError:
        # Path/alias validation is a security boundary: never degrade it to a
        # "card creation failed, fall back to nothing" log line.
        raise
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "[sysop_builder] create delivery verification sysop card failed: %s",
            exc,
        )
        return None


def delivery_verification_card_for_team(
    *,
    candidate_dir: str,
    scratch_dir: str,
    project_dir: str | None = None,
    extra_read_only_paths: list[str] | None = None,
) -> SysOperationCard | None:
    """Resolve the current sandbox configuration only for a real review."""
    runtime = get_sandbox_runtime()
    if not runtime.get("enabled"):
        return None
    from jiuwenswarm.common.config import is_dll_sandbox_enabled

    if is_dll_sandbox_enabled():
        return None
    endpoint = get_sandbox_endpoint()
    url = endpoint.get("url") or ""
    sandbox_type = endpoint.get("type") or ""
    launcher = endpoint.get("launcher_type")
    if sandbox_type == "jiuwenbox" and launcher in ("", None, "pre_deploy"):
        from jiuwenswarm.server.sandbox.jiuwenbox_runner import JiuwenBoxRunner

        owned = JiuwenBoxRunner.instance().get_owned_endpoint()
        if owned is not None:
            url = f"http://{owned[0]}:{owned[1]}"
    return create_delivery_verification_sysop_card(
        url,
        sandbox_type,
        candidate_dir=candidate_dir,
        scratch_dir=scratch_dir,
        inputs_dir=project_dir,
        project_dir=project_dir,
        extra_read_only_paths=extra_read_only_paths,
        launcher_type=launcher,
        launcher_params=endpoint.get("launcher_params"),
        fallback_on_failure=False,
    )


def make_delivery_verification_sysop_factory(
    *,
    sandbox_url: str,
    sandbox_type: str,
    project_dir: str | Path | None = None,
    shared_dir: str | Path | None = None,
    excluded_commands: list[str] | None = None,
    idle_ttl_seconds: int | None = None,
    idle_check_interval: int | None = None,
    launcher_type: str | None = None,
    launcher_params: dict[str, Any] | None = None,
) -> Callable[..., SysOperationCard | None]:
    """Return an on-demand factory for read-only delivery verification cards.

    Building the factory has **no side effects**: it creates no directory and
    no sandbox. Only when the returned callable is invoked with the candidate
    and scratch directories does it delegate to
    :func:`create_delivery_verification_sysop_card`, always with
    ``fallback_on_failure=False`` so a failed mount/isolation setup can never
    silently degrade to host-local execution.

    The bound ``project_dir`` / ``shared_dir`` are passed through to every
    call so the candidate/scratch overlap and alias checks still reject a
    writable mount that reaches the project or the shared workspace.
    """

    def factory(
        *,
        candidate_dir: str | Path,
        scratch_dir: str | Path,
        inputs_dir: str | Path | None = None,
        extra_read_only_paths: list[str | Path] | tuple[str | Path, ...] | None = None,
    ) -> SysOperationCard | None:
        return create_delivery_verification_sysop_card(
            sandbox_url,
            sandbox_type,
            candidate_dir=candidate_dir,
            scratch_dir=scratch_dir,
            inputs_dir=inputs_dir,
            project_dir=project_dir,
            extra_read_only_paths=extra_read_only_paths,
            shared_dir=shared_dir,
            excluded_commands=excluded_commands,
            idle_ttl_seconds=idle_ttl_seconds,
            idle_check_interval=idle_check_interval,
            fallback_on_failure=False,
            launcher_type=launcher_type,
            launcher_params=launcher_params,
        )

    return factory


def create_local_sysop_card(work_dir: str | None = None) -> SysOperationCard:
    """构造本地模式 SysOperationCard.

    Args:
        work_dir: 本地 work_dir；为空时不在 ``LocalWorkConfig`` 中显式设置。
    """
    _t0 = time.monotonic()
    work_config = (
        LocalWorkConfig(work_dir=work_dir, shell_allowlist=None)
        if work_dir
        else LocalWorkConfig(shell_allowlist=None)
    )
    logger.info(
        "[sysop_builder] local SysOperationCard created (mode=LOCAL, work_dir=%s)",
        work_dir or "<default>",
    )
    logger.info(
        "[SandboxPerf] sysop_builder.create_local_sysop_card: work_dir=%s "
        "elapsed_ms=%.1f",
        work_dir or "<default>",
        (time.monotonic() - _t0) * 1000,
    )
    return SysOperationCard(
        mode=OperationMode.LOCAL,
        work_config=work_config,
    )


def _append_unique(target: list[dict[str, str]], entry: dict[str, str]) -> None:
    """Append ``entry`` to ``target`` if no existing item shares its ``path``.

    Pulled out of :func:`list_auto_managed_sandbox_paths` / :func:`list_effective_
    sandbox_files` so both helpers (and any future caller) dedupe by path the
    same way: first-write-wins, comparison on the literal ``path`` string.
    Auto-managed entries always come first, so user entries cannot override
    them just by replaying the same path.
    """
    if not any(item.get("path") == entry["path"] for item in target):
        target.append(entry)


def _classify_host_kind(path: str) -> str:
    try:
        return "directory" if Path(path).expanduser().is_dir() else "file"
    except OSError:
        return "file"


def _resolve_display_path(raw: str | Path | None) -> str | None:
    """Resolve ``raw`` into the canonical absolute path used in display/compare.

    Expands ``~`` and symlinks the same way :func:`build_filesystem_policy`
    does so that ``list_auto_managed_sandbox_paths`` and
    :func:`find_auto_managed_match` agree on what counts as the "same" entry.
    Returns ``None`` for blank or unresolvable inputs.
    """
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    try:
        return str(Path(text).expanduser().resolve())
    except OSError as exc:
        logger.debug(
            "[sysop_builder] path %r could not be resolved for display: %s",
            text, exc,
        )
        return None


def _filesystem_policy_to_display_entries(
    fs_policy: dict[str, Any],
) -> dict[str, list[dict[str, str]]]:
    """Convert ``filesystem_policy.bind_mounts`` into ``/sandbox`` display entries."""
    allow: list[dict[str, str]] = []
    deny: list[dict[str, str]] = []
    read_only = {
        str(path)
        for path in (fs_policy.get("read_only") or [])
        if str(path).strip()
    }
    for mount in fs_policy.get("bind_mounts") or []:
        if not isinstance(mount, dict):
            continue
        host_path = str(mount.get("host_path") or mount.get("sandbox_path") or "").strip()
        if not host_path:
            continue
        sandbox_path = str(mount.get("sandbox_path") or host_path).strip()
        mount_mode = str(mount.get("mode") or "rw").lower()
        access = "ro" if sandbox_path in read_only or mount_mode == "ro" else "rw"
        kind = _classify_host_kind(host_path)
        if kind == "directory" and host_path != "/":
            display_path = host_path.rstrip("/") + "/"
        else:
            display_path = host_path
        entry = {"path": display_path, "access": access, "kind": kind}
        bucket = deny if access == "ro" else allow
        _append_unique(bucket, entry)
    return {"allow_write": allow, "deny_write": deny}


def effective_files_from_policy(policy: dict[str, Any]) -> dict[str, list[dict[str, str]]]:
    """Derive ``/sandbox`` display entries from a cached launcher policy dict."""
    fs_policy = policy.get("filesystem_policy") if isinstance(policy, dict) else {}
    if not isinstance(fs_policy, dict):
        fs_policy = {}
    return _filesystem_policy_to_display_entries(fs_policy)


def list_auto_managed_sandbox_paths(
    project_dir: str | Path | None = None,
    *,
    is_code_agent: bool = False,
    startup_mode: str | None = None,
    shared_dir: str | Path | None = None,
) -> dict[str, list[dict[str, str]]]:
    """Auto-configured sandbox entries that users cannot mutate via ``/sandbox``.

    Mirrors :func:`build_filesystem_policy` auto-managed mounts:

    - ``shared`` (agent root / multi-tenant workspace) → ``allow_write`` (rw)
    - ``project_dir`` (when resolved) → ``allow_write`` (rw)
    - ``config.yaml`` → ``deny_write`` (ro) only when ``startup_mode=internal``
    """
    del is_code_agent
    allow: list[dict[str, str]] = []
    deny: list[dict[str, str]] = []
    effective_startup_mode = (
        startup_mode if startup_mode is not None else get_sandbox_startup_mode()
    )

    workspace = _resolve_shared_dir(shared_dir)
    if workspace is not None:
        _append_unique(
            allow,
            {
                "path": str(workspace) + "/",
                "access": "rw",
                "kind": "directory",
            },
        )

    resolved_project: Path | None
    if project_dir is not None:
        try:
            resolved_project = Path(project_dir).expanduser().resolve()
        except OSError as exc:
            logger.debug(
                "[sysop_builder] auto view: project_dir %r resolve failed: %s",
                project_dir,
                exc,
            )
            resolved_project = None
    else:
        resolved_project = _resolve_project_dir(None)

    if (
        resolved_project is not None
        and resolved_project.is_dir()
        and resolved_project != Path(resolved_project.anchor)
    ):
        project_str = str(resolved_project)
        if not any(item.get("path", "").rstrip("/") == project_str for item in allow):
            _append_unique(
                allow,
                {
                    "path": project_str + "/",
                    "access": "rw",
                    "kind": "directory",
                },
            )

    if effective_startup_mode == "internal":
        config_path = _resolve_config_ro_path()
        if config_path is not None:
            _append_unique(
                deny,
                {"path": str(config_path), "access": "ro", "kind": "file"},
            )

    return {"allow_write": allow, "deny_write": deny}


def list_effective_sandbox_files(
    files_runtime: dict[str, Any] | None,
    *,
    project_dir: str | Path | None = None,
    is_code_agent: bool = False,
    startup_mode: str | None = None,
) -> dict[str, list[dict[str, str]]]:
    """Read-only "what will the sandbox actually allow / deny writes to" view.

    The result is the union of :func:`list_auto_managed_sandbox_paths` and the
    user-configured ``files.allow`` / ``files.deny`` entries from
    ``config.yaml::sandbox.files``. Auto entries appear first so any
    duplicate user entry is suppressed (and stays out of the displayed list).

    Mirrors the union :func:`build_filesystem_policy` would assemble, but does
    NOT create empty files or directories on the host. Intended for display
    by ``/sandbox status`` / ``/sandbox files list``.

    Args:
        files_runtime: ``sandbox.files`` dict from ``get_sandbox_runtime()``.
        project_dir: explicit override for the rw bind-mount root. Callers
            should pass the trusted-directory project root cached on the
            adapter (i.e. ``trusted_dirs[0]``); ``None`` means "unknown",
            which suppresses the project-dir entry instead of falling back
            to ``cwd``.

    Returns:
        ``{"allow_write": [...], "deny_write": [...]}`` where every entry is
        ``{"path": str, "access": "rw"|"ro", "kind": "file" | "directory"}``.
    """
    auto = list_auto_managed_sandbox_paths(
        project_dir=project_dir,
        is_code_agent=is_code_agent,
        startup_mode=startup_mode,
    )
    allow = list(auto["allow_write"])
    deny = list(auto["deny_write"])

    files_runtime = files_runtime or {}
    validate_sandbox_files_runtime(files_runtime)

    def _emit(bucket: list[dict[str, str]], entry: Any, *, access: str) -> None:
        normalized = _normalize_fs_entry(entry)
        if normalized is None:
            return
        stripped = str(normalized["path"]).rstrip("/") or "/"
        kind = _classify_host_kind(stripped)
        display = stripped + "/" if kind == "directory" and stripped != "/" else stripped
        _append_unique(
            bucket,
            {
                "path": display,
                "access": access,
                "kind": kind,
            },
        )

    for entry in files_runtime.get("allow") or []:
        _emit(allow, entry, access="rw")
    for entry in files_runtime.get("deny") or []:
        _emit(deny, entry, access="ro")

    return {"allow_write": allow, "deny_write": deny}


def find_auto_managed_match(
    path: str,
    *,
    project_dir: str | Path | None = None,
    is_code_agent: bool = False,
    startup_mode: str | None = None,
) -> tuple[str, str] | None:
    """Return ``(bucket, canonical_path)`` if ``path`` is auto-managed; else ``None``.

    Used by ``/sandbox files allow|deny`` to refuse mutations that would
    duplicate or contradict an auto-managed entry. Comparison normalizes
    ``~``, trailing slashes, and ``./`` segments so the user can't sneak the
    same path in by varying its surface form.

    Args:
        path: user-supplied path (may use ``~``, trailing slash, etc.).
        project_dir: project-root override forwarded to
            :func:`list_auto_managed_sandbox_paths`.

    Returns:
        ``(bucket, canonical_path)`` where ``bucket`` is ``"allow_write"`` or
        ``"deny_write"`` and ``canonical_path`` is the entry's displayed
        path (trailing-slash for directories). ``None`` when the path is
        not auto-managed.
    """
    target = _resolve_display_path(path)
    if target is None:
        return None
    auto = list_auto_managed_sandbox_paths(
        project_dir=project_dir,
        is_code_agent=is_code_agent,
        startup_mode=startup_mode,
    )
    for bucket in ("allow_write", "deny_write"):
        for entry in auto.get(bucket, []):
            candidate = _resolve_display_path(entry.get("path", ""))
            if candidate is not None and candidate == target:
                return bucket, str(entry.get("path", ""))
    return None


__all__ = [
    "PreserveFileSharingMode",
    "build_delivery_verification_policy",
    "build_filesystem_policy",
    "build_process_policy",
    "build_yuanrong_sandbox_status_view",
    "create_delivery_verification_sysop_card",
    "create_local_sysop_card",
    "create_sandbox_sysop_card",
    "effective_files_from_policy",
    "find_auto_managed_match",
    "find_nested_files_conflict",
    "list_auto_managed_sandbox_paths",
    "list_effective_sandbox_files",
    "make_delivery_verification_sysop_factory",
    "validate_sandbox_files_runtime",
]
