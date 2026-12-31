# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from __future__ import annotations

import hashlib
import json
import logging
import os
import sys
from copy import deepcopy
from functools import lru_cache
from pathlib import Path
from types import FunctionType, MethodType
from typing import Any, Literal

from openjiuwen.agent_teams.paths import get_agent_teams_home as get_agent_teams_dir
from openjiuwen.core.foundation.tool.utils.callable_schema_extractor import (
    CallableSchemaExtractor,
)
from openjiuwen.core.sys_operation import (
    LocalWorkConfig,
    OperationMode,
    SandboxGatewayConfig,
    SysOperation,
    SysOperationCard,
)
from openjiuwen.core.sys_operation import base as sysop_base
from openjiuwen.core.sys_operation.config import (
    ContainerScope,
    PreDeployLauncherConfig,
    SandboxIsolationConfig,
)
from openjiuwen.harness.schema.deep_agent_spec import SysOperationSpec
from pydantic import PrivateAttr

from jiuwenswarm.common.agentos_runtime import is_agentos_runtime
from jiuwenswarm.common.config import (
    get_sandbox_endpoint,
    get_sandbox_network_mode,
    get_sandbox_runtime,
    get_sandbox_startup_mode,
)
from jiuwenswarm.common.paths import (
    get_agent_root_dir,
    get_agent_sessions_dir,
    get_agent_teams_dir,
    get_agent_workspace_dir,
    get_config_file,
    get_profile_data_dir,
    get_user_workspace_dir,
)
from jiuwenswarm.common.projectless_workspace import (
    ProjectlessTaskWorkspace,
    get_projectless_tasks_dir,
)
from jiuwenswarm.enterprise.edition import is_enterprise

logger = logging.getLogger(__name__)


class TurnOperationSpec(SysOperationSpec):
    """Share the turn-owned operation with SDK tools without global registration."""

    _operation: SysOperation | None = PrivateAttr(default=None)

    @classmethod
    def bind(cls, card: SysOperationCard, operation: SysOperation) -> TurnOperationSpec:
        spec = cls(id=card.id, mode=card.mode, work_config=card.work_config, gateway_config=card.gateway_config)
        spec._operation = operation
        return spec

    def resolve(self) -> SysOperation:
        if self._operation is None:
            self._operation = SysOperation(self.build_card())
        return self._operation


_BUILTIN_OPERATION_MODULES = frozenset(
    f"openjiuwen.core.sys_operation.{backend}.{kind}_operation"
    for backend in ("local", "sandbox")
    for kind in ("fs", "shell", "code")
)


def _builtin_method(method: Any) -> FunctionType | None:
    if not isinstance(method, MethodType):
        return None
    function = method.__func__
    owner = type(method.__self__)
    if (
        owner.__module__ in _BUILTIN_OPERATION_MODULES
        and isinstance(function, FunctionType)
        and function.__module__ == owner.__module__
    ):
        if vars(owner).get(function.__name__) is function:
            return function
    return None


@lru_cache(maxsize=128)
def _builtin_schema(function: FunctionType) -> dict[str, Any]:
    # Core skips self when inspecting an unbound function. Never retain the
    # bound operation, which owns the session's workspace or sandbox config.
    return CallableSchemaExtractor.generate_schema(function)


@lru_cache(maxsize=128)
def _builtin_description(function: FunctionType) -> str:
    return CallableSchemaExtractor.extract_function_description(function)


class _OperationSchemaExtractor(CallableSchemaExtractor):
    """Reuse reflection results only for Core's fixed operation methods."""

    @classmethod
    def generate_schema(cls, callable_obj: Any) -> dict[str, Any]:
        function = _builtin_method(callable_obj)
        if function is not None:
            return deepcopy(_builtin_schema(function))
        return super().generate_schema(callable_obj)

    @staticmethod
    def extract_function_description(callable_obj: Any) -> str:
        function = _builtin_method(callable_obj)
        if function is not None:
            return _builtin_description(function)
        return CallableSchemaExtractor.extract_function_description(callable_obj)


# Scope the compatibility hook to BaseOperation's module. Leave the shared
# tool extractor, custom adapters and Runner registration lifecycle intact.
if getattr(sysop_base, "CallableSchemaExtractor", None) is CallableSchemaExtractor:
    sysop_base.CallableSchemaExtractor = _OperationSchemaExtractor


PreserveFileSharingMode = Literal["mount"]
_PRESERVE_FILE_SHARING_MODE: PreserveFileSharingMode = "mount"
# Bump when auto bind mounts / filesystem_policy shape changes so idle
# sandboxes with the previous mount set are not reused.
_SANDBOX_MOUNT_POLICY_SUFFIX = "profile_cron_ro_sessions_ro"
_TOOL_HOME_MOUNT_POLICY_SUFFIX = "tool_home"
_TOOL_HOME_DIR_NAME = ".tool-home"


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


def _resolve_workspace_dir() -> Path | None:
    """Resolve agent workspace directory for sandbox rw bind."""
    try:
        workspace = Path(get_agent_workspace_dir()).expanduser().resolve()
    except OSError as exc:
        logger.debug("[sysop_builder] workspace dir resolve failed: %s", exc)
        return None
    if workspace == Path(workspace.anchor):
        logger.warning(
            "[sysop_builder] refusing to mount filesystem root %s as workspace",
            workspace,
        )
        return None
    try:
        workspace.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        logger.warning(
            "[sysop_builder] could not ensure workspace dir %s: %s",
            workspace,
            exc,
        )
        return None
    if not workspace.is_dir():
        logger.debug(
            "[sysop_builder] workspace %s is not a directory; skipping",
            workspace,
        )
        return None
    return workspace


def _resolve_sessions_dir() -> Path | None:
    """Resolve agent ``sessions/`` directory for sandbox read-only bind.

    Chat uploads live under ``sessions/<sid>/uploads/``. Mounting the whole
    ``sessions/`` tree read-only lets sandboxed ``read_file`` see attachment
    paths without granting write access to history or uploads.
    """
    try:
        sessions = Path(get_agent_sessions_dir()).expanduser().resolve()
    except OSError as exc:
        logger.debug("[sysop_builder] sessions dir resolve failed: %s", exc)
        return None
    if sessions == Path(sessions.anchor):
        logger.warning(
            "[sysop_builder] refusing to mount filesystem root %s as sessions",
            sessions,
        )
        return None
    try:
        sessions.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        logger.warning(
            "[sysop_builder] could not ensure sessions dir %s: %s",
            sessions,
            exc,
        )
        return None
    if not sessions.is_dir():
        logger.debug(
            "[sysop_builder] sessions %s is not a directory; skipping",
            sessions,
        )
        return None
    return sessions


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


def _is_jiuwenswarm_data_root(resolved: Path) -> bool:
    """Keep the installation-wide data roots outside tenant project mounts."""
    if not (is_agentos_runtime() or is_enterprise()):
        return False
    try:
        return resolved in {
            get_user_workspace_dir().expanduser().resolve(),
            get_profile_data_dir().expanduser().resolve(),
        }
    except OSError:
        return False


def _resolve_project_dir(override: str | Path | None) -> Path | None:
    """Resolve the host directory to bind into the sandbox as ``rw``.

    Priority:
      1. ``override`` argument (caller-supplied; useful for tests / explicit
         project pinning when ``cwd`` is not what we want).
      2. ``JIUSWARM_SANDBOX_PROJECT_DIR`` env (allows operations to pin a
         project dir without code changes).
      3. On POSIX, ``Path.cwd()`` when ``build_filesystem_policy`` is called.
         Windows shares the managed workspace without granting ACLs on the
         server's working directory.

    Returns ``None`` when the resolved path doesn't exist, isn't a directory,
    is the filesystem root (we refuse to ``rw``-bind ``/``; that would
    expose every other host file the user didn't intend to share), or is the
    jiuwenswarm data root (``.jiuwenswarm`` / ``JIUWENSWARM_DATA_DIR``) in
    AgentOS, where the dedicated workspace mount already covers that tree.
    """
    candidates: list[Path] = []
    if override is not None:
        candidates.append(Path(override))
    env_override = os.getenv("JIUSWARM_SANDBOX_PROJECT_DIR")
    if env_override:
        candidates.append(Path(env_override))
    if sys.platform != "win32":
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
        if _is_jiuwenswarm_data_root(resolved):
            # ``jiuwenswarm-start`` often runs with cwd under the data root;
            # mounting that whole tree as project_dir duplicates the dedicated
            # agent workspace mount and exposes unrelated host state.
            logger.debug(
                "[sysop_builder] project_dir candidate %s is the jiuwenswarm "
                "data root; skipping mount",
                resolved,
            )
            continue
        return resolved
    return None


def _sandbox_isolation_custom_id(project_dir: str | Path | None) -> str:
    """Share a sandbox only when its project and tenant workspace match."""
    project = _resolve_project_dir(project_dir)
    if is_enterprise():
        workspace = get_agent_workspace_dir().expanduser().resolve()
        material = f"{workspace}\0{project or ''}"
    elif project is not None:
        material = str(project)
    else:
        return "project_default"
    digest = hashlib.sha256(material.encode("utf-8")).hexdigest()[:16]
    return f"project_{digest}"


def _resolve_posix_id(value: str, *, kind: Literal["user", "group"]) -> str | None:
    """Return a numeric uid/gid string; resolve name lookups when ``value`` is not digits."""
    if value.isdigit():
        return value
    try:
        if kind == "user":
            import pwd

            return str(pwd.getpwnam(value).pw_uid)
        import grp

        return str(grp.getgrnam(value).gr_gid)
    except KeyError:
        logger.warning(
            "[sysop_builder] ADX sandbox %s %r could not be resolved to a numeric id",
            kind,
            value,
        )
        return None
    except ImportError:
        logger.warning(
            "[sysop_builder] posix user/group lookup is unavailable; cannot resolve %s %r",
            kind,
            value,
        )
        return None


def _resolve_agent_root_dir() -> Path | None:
    """Resolve develop's original YuanRong identity mount for personal use."""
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
        logger.warning("[sysop_builder] could not ensure agent_root %s: %s", agent_root, exc)
        return None
    if not agent_root.is_dir():
        logger.warning("[sysop_builder] agent_root %s is not a directory; skipping mount", agent_root)
        return None
    return agent_root


def _as_posix_id_int(value: str | int | None) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    return parsed if parsed >= 0 else None


def _chown_sandbox_paths(
    paths: list[Path], uid: str | int | None, gid: str | int | None,
) -> None:
    """Align bind sources/mountpoints with the tool UID when the server runs as root."""
    uid_int = _as_posix_id_int(uid)
    gid_int = _as_posix_id_int(gid)
    if uid_int is None and gid_int is None:
        return
    if not hasattr(os, "geteuid") or os.geteuid() != 0:
        return
    target_uid = -1 if uid_int is None else uid_int
    target_gid = -1 if gid_int is None else gid_int
    for path in paths:
        try:
            os.chown(path, target_uid, target_gid)
        except OSError as exc:
            logger.warning("[sysop_builder] could not chown sandbox directory %s: %s", path, exc)


def _build_agentos_workspace_mounts(
    *, uid: str | int | None = None, gid: str | int | None = None,
) -> tuple[list[dict[str, Any]], str]:
    """Port agent_os's workspace and host user-directory mapping."""
    workspace = _resolve_workspace_dir()
    project = Path("~/workspace").expanduser().resolve()
    if workspace is None:
        raise ValueError("ADX sandbox requires a resolvable workspace directory")
    home = Path.home()
    home_target = str(project.parent)
    real_workspace = None
    real_project = None
    user_dir = os.environ.get("JIUWENSWARM_USER_DIRECTORY", None)
    if user_dir:
        real_workspace = Path(user_dir) / ".jiuwenswarm" / "agent" / "workspace"
        real_project = Path(user_dir) / "workspace"

    workspace_str = str(workspace)
    project_str = str(project)
    tool_home_local: Path | None = None
    if user_dir:
        # The agent server runs in a sandbox where its home is mounted at
        # Path.home() while ADX bind sources use the host-side user directory.
        tool_home_local = home / _TOOL_HOME_DIR_NAME
        tool_home_local.mkdir(parents=True, exist_ok=True)
    mounts: list[dict[str, Any]] = []
    if tool_home_local is not None:
        mounts.append({
            "source": str(Path(user_dir) / _TOOL_HOME_DIR_NAME),
            "target": home_target,
            "readonly": False,
        })

    def _add_mount(source: Path | str, target: str, *, readonly: bool = False) -> None:
        if target in {entry["target"] for entry in mounts}:
            return
        mounts.append({"source": str(source), "target": target, "readonly": readonly})
        if tool_home_local is None:
            return
        try:
            relative = Path(target).resolve().relative_to(Path(home_target))
        except ValueError:
            return
        if str(relative) == ".":
            return
        (tool_home_local / relative).mkdir(parents=True, exist_ok=True)

    _add_mount(real_workspace if real_workspace is not None else workspace, workspace_str)

    # Team roster, tasks and member workspaces. Target is the directory the
    # server already resolves; the host source keeps that path with the
    # process home rewritten to JIUWENSWARM_USER_DIRECTORY.
    agent_teams = Path(get_agent_teams_dir()).expanduser().resolve()
    if agent_teams == Path(agent_teams.anchor):
        logger.warning(
            "[sysop_builder] refusing to mount filesystem root %s as agent_teams",
            agent_teams,
        )
    else:
        agent_teams.mkdir(parents=True, exist_ok=True)
        real_agent_teams = agent_teams
        if user_dir and agent_teams.is_relative_to(home):
            real_agent_teams = Path(user_dir) / agent_teams.relative_to(home)
        _add_mount(real_agent_teams, str(agent_teams))

    if real_project is not None:
        if project.is_dir():
            _add_mount(real_project, project_str)
        else:
            logger.warning(
                "[sysop_builder] project dir %s does not exist; skipping mount",
                project,
            )

    # Projectless task cwd and outputs lie outside the persistent Agent workspace.
    tasks = get_projectless_tasks_dir()
    tasks.mkdir(parents=True, exist_ok=True)
    real_tasks = tasks
    if user_dir and tasks.is_relative_to(home):
        real_tasks = Path(user_dir) / tasks.relative_to(home)
    _add_mount(real_tasks, str(tasks))

    if tool_home_local is not None:
        tree = [tool_home_local]
        tree.extend(path for path in sorted(tool_home_local.rglob("*")) if path.is_dir())
        _chown_sandbox_paths(tree, uid, gid)
    return mounts, workspace_str


def _authorization_state_paths() -> tuple[Path, ...]:
    if not is_enterprise():
        return ()
    return (
        get_agent_sessions_dir().resolve(),
        (get_profile_data_dir() / ".skill_authorization").resolve(),
    )


def _authorization_read_only_overlays(
    source: str, target: str, protected: tuple[Path, ...],
) -> set[Path]:
    """Reject writable aliases and protect state underneath a writable mount."""
    if not protected:
        return set()
    host = Path(source).resolve()
    destination = Path(target)
    if any(host.is_relative_to(path) or destination.is_relative_to(path) for path in protected):
        raise ValueError("sandbox mount cannot write service-owned authorization state")
    nested = {path for path in protected if path.is_relative_to(host)}
    if nested and host != destination:
        raise ValueError("sandbox mount cannot alias service-owned authorization state")
    return nested


def _build_adx_extra_params() -> dict[str, Any]:
    """Carry the existing tool configuration and workspace mapping into ADX."""
    endpoint = get_sandbox_endpoint()
    keys = ("image", "rootfs", "runtime", "cpu", "cpu_limit", "memory", "mem_limit",
            "idle_timeout", "idle_action", "pause_policy", "failover",
            "user", "group", "network", "connection", "env", "create_timeout",
            "schedule_timeout", "endpoint_file", "restart_policy")
    extra = {key: endpoint[key] for key in keys if key in endpoint}
    if is_agentos_runtime():
        user_dir = Path(os.environ.get("JIUWENSWARM_USER_DIRECTORY", "").strip())
        if not user_dir.is_absolute() or user_dir == Path("/") or ".." in user_dir.parts:
            raise ValueError("Invalid AgentOS user directory for ADX workspace mounts")
        # Preserve caller-side POSIX lookup; ADX receives the numeric pair separately.
        user = "" if endpoint.get("user") is None else str(endpoint["user"]).strip()
        group = "" if endpoint.get("group") is None else str(endpoint["group"]).strip()
        extra.pop("user", None)
        extra.pop("group", None)
        if user and group:
            uid = _resolve_posix_id(user, kind="user")
            gid = _resolve_posix_id(group, kind="group")
            if uid is not None and gid is not None:
                extra.update(user=uid, group=gid)
        # Match the ADX provider's legacy rootfs runtime without changing the create request.
        runtime = extra.get("runtime")
        if not runtime:
            rootfs = extra.get("rootfs")
            if isinstance(rootfs, str) and rootfs.lstrip().startswith("{"):
                rootfs = json.loads(rootfs)
            runtime = rootfs.get("runtime") if isinstance(rootfs, dict) else None
        # Managed runsc uses the service UID, but its image may lack a passwd entry.
        can_resolve_user = not user or "user" in extra
        if runtime == "runsc" and can_resolve_user and hasattr(os, "geteuid"):
            tool_uid = int(extra["user"]) if "user" in extra else os.geteuid()
            env = extra.get("env") or {}
            if tool_uid and not (env.get("USER") or env.get("LOGNAME")):
                try:
                    import pwd

                    name = pwd.getpwuid(tool_uid).pw_name
                except (ImportError, KeyError, OverflowError):
                    logger.warning("Cannot resolve runsc tool UID %s", tool_uid)
                else:
                    extra["env"] = {**env, "USER": name, "LOGNAME": name}
        # Keep the sandbox HOME aligned with the writable persistent home mount.
        env = dict(extra.get("env") or {})
        env["HOME"] = str(Path("~/workspace").expanduser().resolve().parent)
        extra["env"] = env
        workspace_mounts, default_workdir = _build_agentos_workspace_mounts(
            uid=extra.get("user"), gid=extra.get("group"),
        )
    else:
        agent_root = _resolve_agent_root_dir()
        if agent_root is None:
            raise ValueError("ADX sandbox requires a resolvable agent_root directory")
        default_workdir = str(agent_root)
        workspace_mounts = [{"source": default_workdir, "target": default_workdir, "readonly": False}]
    mounts = [{"host_path": entry["source"], "target": entry["target"],
               "options": ["ro" if entry.get("readonly") else "rw"]} for entry in workspace_mounts]
    by_target = {Path(entry["target"]): entry for entry in mounts}
    for entry in endpoint.get("mounts", []):
        target = Path(entry["target"])
        workspace_mount = by_target.get(target)
        if workspace_mount is None:
            mounts.append(dict(entry))
        elif workspace_mount != entry:
            raise ValueError(f"ADX mount cannot replace a workspace mount at {target}")
    protected = _authorization_state_paths()
    read_only_paths: set[Path] = set()
    for mount in mounts:
        if "ro" not in mount.get("options", []):
            read_only_paths.update(_authorization_read_only_overlays(
                mount["host_path"], mount["target"], protected,
            ))
    for path in sorted(read_only_paths):
        existing = next((entry for entry in mounts if entry["target"] == str(path)), None)
        if existing is None:
            path.mkdir(parents=True, exist_ok=True)
            mounts.append({"host_path": str(path), "target": str(path), "options": ["ro"]})
    extra["mounts"] = mounts
    extra["workdir"] = str(endpoint.get("workdir") or default_workdir)
    _apply_tool_sandbox_env_overrides(extra)
    for env_name, request, limit in (("TOOL_SANDBOX_CPU", "cpu", "cpu_limit"),
                                     ("TOOL_SANDBOX_MEMORY", "memory", "mem_limit")):
        if os.environ.get(env_name, "").strip() and limit in extra:
            extra[limit] = max(int(extra[limit]), extra[request])
    return extra


_TOOL_SANDBOX_ENV_OVERRIDES = (
    ("TOOL_SANDBOX_CPU", "cpu"),
    ("TOOL_SANDBOX_MEMORY", "memory"),
    ("TOOL_SANDBOX_IDLE_TIMEOUT", "idle_timeout"),
)


def _apply_tool_sandbox_env_overrides(extra_params: dict[str, Any]) -> None:
    """Override sandbox cpu / memory / idle_timeout when the env vars are set."""
    for env_name, key in _TOOL_SANDBOX_ENV_OVERRIDES:
        raw = os.environ.get(env_name)
        if raw is None or not str(raw).strip():
            continue
        text = str(raw).strip()
        try:
            extra_params[key] = int(text)
        except ValueError as exc:
            raise ValueError(f"{env_name} must be an integer, got {raw!r}") from exc


def _adx_http_port_range(value: int | dict[str, int | None]) -> dict[str, int | None]:
    if isinstance(value, dict):
        first, last = value["first"], value.get("last")
    else:
        first = last = value
    return {"first": first, "last": first if last is None else last}


def _adx_http_traffic_rule(
    *, action: str = "allow", direction: str = "egress", protocol: str = "any",
    cidr: str | None = None, domain: str | None = None,
    port_range: int | dict[str, int | None] | None = None,
    environment_port_range: int | dict[str, int | None] | None = None,
    priority: int = 100,
) -> dict[str, Any]:
    rule: dict[str, Any] = {"action": action, "direction": direction, "protocol": protocol, "priority": priority}
    peer: dict[str, Any] = {key: value for key, value in (("cidr", cidr), ("domain", domain)) if value is not None}
    if port_range is not None:
        peer["portRange"] = _adx_http_port_range(port_range)
    if peer:
        rule["peer"] = peer
    if environment_port_range is not None:
        rule["environmentPortRange"] = _adx_http_port_range(environment_port_range)
    return rule


def _adx_http_network(network: dict[str, Any]) -> dict[str, Any]:
    """Serialize tool policy as it crosses the ADX HTTP boundary."""
    if "schemaVersion" in network:
        return network
    if "traffic" not in network and "dns" not in network:
        legacy_fields = {"block_network": "blockNetwork", "dns_blacklist": "dnsBlacklist"}
        return {legacy_fields.get(key, key): value for key, value in network.items()}

    traffic, dns = network["traffic"], network["dns"]
    return {
        "schemaVersion": 2,
        "traffic": {
            "ingressDefaultAction": traffic.get("ingress_default_action", "allow"),
            "egressDefaultAction": traffic.get("egress_default_action", "allow"),
            "mode": traffic.get("mode", "stateful"),
            "rules": [_adx_http_traffic_rule(**rule) for rule in traffic.get("rules", [])],
        },
        "dns": {
            "defaultAction": dns["default_action"],
            "rules": [{"action": rule.get("action", "deny"), "pattern": rule["pattern"]} for rule in dns["rules"]],
        },
    }


def build_adx_sandbox_status_view() -> dict[str, Any]:
    """Read the configured native tool runtime without creating an environment."""
    runtime = get_sandbox_runtime()
    endpoint = get_sandbox_endpoint()
    try:
        mounts = _build_adx_extra_params()["mounts"]
    except Exception as exc:
        logger.warning("[sysop_builder] tool status mount resolution failed: %s", exc)
        mounts = [] if is_agentos_runtime() else list(endpoint.get("mounts") or [])
    return {"type": "adx-environment", "enabled": bool(runtime.get("enabled")),
            "runtime": endpoint.get("runtime", "runsc"), "mounts": mounts}


def _team_context_from_spec(spec: Any) -> dict[str, str] | None:
    """Derive the team mount context from a ``TeamAgentSpec``.

    The team home ALWAYS resolves through openjiuwen's authoritative
    ``team_home(team_name)`` — never reverse-derived from the workspace root.
    Two verified facts make this safe for every layout (PR #9847 review):

    1. Member real workspaces live under ``team_home(team_name)/workspaces/``
       regardless of the spec's workspace root shape — openjiuwen's member
       workspace layout keys off the team NAME only (see its team workspace
       binder / paths modules), never off the spec's workspace root. A group-chat child team (workspace root =
       ``<outer>/runs/<hash>``) still has its members' workspaces under the
       standard team home.
    2. jiuwenswarm aligns the openjiuwen home to its own data root at startup
       (``configure_openjiuwen_home(get_workspace_root_dir())``, bootstrap.py),
       so ``team_home(team_name)`` and the jiuwenswarm-side team directory
       are the same tree — there is no second data root to diverge.

    The workspace root is carried for information only (it is NOT used to
    derive mounts). An empty/missing root keeps the default
    ``team_home(team_name) / "team-workspace"`` value for the field.

    Returns:
        ``{"team_name", "session_id", "team_home", "workspace_root"}``,
        or None when the spec carries no resolvable team identity.
    """
    from openjiuwen.agent_teams.paths import team_home

    team_name = str(getattr(spec, "team_name", "") or "").strip()
    if not team_name:
        return None
    team_home_dir = team_home(team_name)
    workspace = getattr(spec, "workspace", None)
    raw_root = getattr(workspace, "root_path", None) if workspace is not None else None
    root_str = str(raw_root or "").strip()
    try:
        if root_str:
            workspace_root = Path(root_str).expanduser().resolve()
        else:
            workspace_root = team_home_dir / "team-workspace"
    except OSError as exc:
        # Unresolvable root string: mounts do not depend on it (team home is
        # authoritative), so keep the context and carry the raw string.
        logger.warning(
            "[sysop_builder] team workspace root resolution failed (team=%s): %s",
            team_name,
            exc,
        )
        workspace_root = Path(root_str or str(team_home_dir / "team-workspace"))
    return {
        "team_name": team_name,
        "session_id": "",
        "team_home": str(team_home_dir),
        "workspace_root": str(workspace_root),
    }


def _team_mount_intent(team_context: dict[str, str] | None) -> list[tuple[str, str]]:
    """Type-neutral team mount intent: ``(host_path, "rw")`` pairs.

    Deliberately free of any jiuwenbox/bwrap dialect (design D-20261105-1041
    §3.1): consumers encode this list into their own create protocol. No mkdir
    and no existence check here — creation is the encoding side's concern so
    a missing directory degrades through the bind-mount tolerance path
    (D-20261104-1000) instead of failing policy construction.

    Covers, for the current team only:
      - ``<team_home>/workspaces/``            in-team member workspace links
      - ``<team_home>/team-workspace/``        shared artifacts tree
      - ``<team_home>/sessions/<sid>/worktrees/`` session-scoped worktrees
      - ``<team_home>/../jiuwen_team_members/`` dynamic/predefined member
        real directories (outside the team tree; the in-team entries are
        only links and link-creation failure retreats to this directory).
      - ``workspace_root`` — when it is NOT the default
        ``<team_home>/team-workspace`` (e.g. a group-chat child team's
        private runs workspace). Projectless members' cwd lives under
        ``workspace_root/artifacts/<date>/chat-n>/work/<member>/``, so
        without this bind their cwd is invisible inside the sandbox
        (PR #9847 review). Mounted only when it passes a pure-geometry
        boundary check (see below).

    Boundary check for the workspace-root bind (zero-state, spec-only):
    the root must live inside the ``.agent_teams`` tree (the deployment's
    team state root, == ``team_home.parent``) at depth >= 2. Depth 0 is the
    teams root itself (all teams + team.db — never mountable via this
    path); depth 1 is some other team's home. The symlinks are already
    resolved by the context builder, so a link pointing outside the tree
    resolves outside and is rejected here. Anything outside the teams tree
    (a tampered spec value) is rejected with a warning.
    """
    if not team_context:
        return []
    team_home_dir = Path(team_context["team_home"])
    # Sanitize the session id through openjiuwen's canonical rule (the same
    # one team_session_dir uses) so an untrusted id can never escape the team
    # tree: "../../etc" becomes a single segment, never a path traversal.
    from openjiuwen.agent_teams.paths import safe_path_segment

    session_id = safe_path_segment(str(team_context.get("session_id") or ""), "default")
    paths = [
        team_home_dir / "workspaces",
        team_home_dir / "team-workspace",
        team_home_dir / "sessions" / session_id / "worktrees",
        team_home_dir.parent / "jiuwen_team_members",
    ]
    # Group-chat / relocated workspace root: mount it so projectless member
    # cwd (its artifacts tree) resolves in the sandbox (PR #9847 review).
    # Pure-geometry boundary: inside the teams tree at depth >= 2; the
    # default layout is already covered by the team-workspace entry above.
    ws_root_raw = str(team_context.get("workspace_root") or "").strip()
    approved_ws_root = None
    if ws_root_raw:
        ws_root = Path(ws_root_raw)
        teams_root = team_home_dir.parent
        is_default_layout = ws_root == team_home_dir / "team-workspace"
        in_tree_deep = (
            teams_root in ws_root.parents
        ) and ws_root.parent != teams_root
        if is_default_layout:
            pass  # default layout: the team-workspace entry already covers it
        elif in_tree_deep:
            # inside the teams tree at depth >= 2 (e.g. <outer>/runs/<hash>,
            # legacy team-runs/<key>/workspace) — mount it
            approved_ws_root = ws_root
            paths.append(ws_root)
        else:
            logger.warning(
                "[sysop_builder] workspace root %s is outside the teams "
                "tree or too shallow; skipping its mount (projectless "
                "member cwd may be invisible in the sandbox) (team=%s)",
                ws_root,
                team_context.get("team_name", ""),
            )
    # Defense in depth: every in-team path must stay inside team_home (the
    # members dir is the sanctioned sibling). A composed path that escaped
    # (impossible with the sanitizer above, kept as a guard) is dropped.
    # The geometry-approved workspace root (outside team_home by design for
    # relocated layouts) rides through as a third sanctioned shape.
    team_home_resolved = team_home_dir
    safe_paths = []
    for p in paths:
        if "jiuwen_team_members" in p.name:
            if p.parent == team_home_dir.parent:
                safe_paths.append(p)
        elif team_home_resolved == p or team_home_resolved in p.parents:
            safe_paths.append(p)
        elif approved_ws_root is not None and p == approved_ws_root:
            safe_paths.append(p)
    return [(str(p), "rw") for p in safe_paths]


def _consultation_resource_leaf(resource: str) -> Path:
    leaf = Path(resource).resolve(strict=True)
    if leaf.name != "consult-reference-models" or not (leaf / "SKILL.md").is_file():
        raise ValueError("Consultation skill mount must point to the shared skill directory")
    return leaf


def build_filesystem_policy(
    files_runtime: dict[str, Any] | None,
    *,
    project_dir: str | Path | None = None,
    is_code_agent: bool = False,
    startup_mode: str | None = None,
    team_context: dict[str, str] | None = None,
    consultation_skill_dir: str | None = None,
    session_workspace: ProjectlessTaskWorkspace | None = None,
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
          because :meth:`BwrapConfig.to_args` emits binds in destination
          depth order, so a bind nested under a rw parent is always emitted
          after that parent (see ``bwrap.py``).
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

    resolved_workspace = _resolve_workspace_dir()
    if resolved_workspace is not None:
        _mount_rw_dir(resolved_workspace)

    # Session uploads / history: read-only so sandboxed tools can open
    # ``sessions/<sid>/uploads/...`` (chat attachments) without write access.
    resolved_sessions = _resolve_sessions_dir()
    if resolved_sessions is not None:
        sessions_str = str(resolved_sessions)
        _record_ro_resource_bind(sessions_str, sessions_str)

    resolved_project = _resolve_project_dir(project_dir)
    if resolved_project is not None:
        _mount_rw_dir(resolved_project)
    if session_workspace is not None:
        _mount_rw_dir(session_workspace.work_dir)
        _mount_rw_dir(session_workspace.outputs_dir)

    # Team member mounts (design D-20261105-1041 KD3): encode the type-neutral
    # intent into the jiuwenbox dialect. Each intent path is created on demand
    # (worktrees and member workspaces materialize after card construction);
    # a directory that cannot be created degrades with a warning instead of
    # failing the whole policy build (bind-mount tolerance, D-20261104-1000).
    for intent_host, _intent_mode in _team_mount_intent(team_context):
        intent_path = Path(intent_host)
        try:
            intent_path.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            logger.warning(
                "[sysop_builder] team mount dir unavailable, skipping: %s (%s)",
                intent_host,
                exc,
            )
            continue
        _mount_rw_dir(intent_path)

    if effective_startup_mode == "internal":
        config_path = _resolve_config_ro_path()
        if config_path is not None:
            config_str = str(config_path)
            _record_ro_resource_bind(config_str, config_str)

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

    if consultation_skill_dir is not None:
        leaf = _consultation_resource_leaf(consultation_skill_dir)
        target = str(leaf)
        inherits_deny = any(leaf.is_relative_to(Path(path).resolve()) for path in read_only_promote)
        if inherits_deny:
            # Explicit deny takes precedence even if YAML also lists a writable child.
            bind_mounts[:] = [
                mount for mount in bind_mounts
                if mount["mode"] != "rw" or not Path(mount["sandbox_path"]).resolve().is_relative_to(leaf)
            ]
            read_write_promote[:] = [
                path for path in read_write_promote if not Path(path).resolve().is_relative_to(leaf)
            ]
            if not any(mount["sandbox_path"] == target for mount in bind_mounts):
                _record_ro_resource_bind(target, target)
        elif not any(mount["sandbox_path"] == target for mount in bind_mounts):
            _mount_rw_dir(leaf)

    # Keep Gateway state read-only even when a project mount contains it.
    from agent_gateway.common.paths import get_gateway_cron_dir

    cron_dir = get_gateway_cron_dir().resolve()
    cron_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    protected = _authorization_state_paths()
    read_only_paths: set[Path] = set()
    for mount in bind_mounts:
        if mount["mode"] != "rw":
            continue
        host = Path(mount["host_path"]).resolve()
        if host.is_relative_to(cron_dir):
            raise ValueError("Gateway cron data cannot be mounted writable")
        read_only_paths.update(_authorization_read_only_overlays(
            mount["host_path"], mount["sandbox_path"], protected,
        ))
    for path in sorted(read_only_paths - {resolved_sessions}):
        path.mkdir(parents=True, exist_ok=True)
        _record_ro_resource_bind(str(path), str(path))
    cron_path = str(cron_dir)
    _record_ro_resource_bind(cron_path, cron_path)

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
    """Resolve the AgentServer process identity for jiuwenbox ``process`` policy.

    Enterprise/Linux only (see !6640): use ``geteuid`` / ``getegid`` so the
    sandbox runs as the same user that wrote session uploads (often root in
    the agentserver container), matching !3819. Non-POSIX hosts (Windows
    personal builds without ``grp``/``pwd``) return ``{}`` so callers skip
    the process fragment.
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
    return {
        "run_as_user": username,
        "run_as_group": groupname,
    }


def _adx_consultation_source(leaf: Path) -> Path:
    """Use the same host home mapping as the AgentOS task mounts."""
    if is_agentos_runtime():
        user_directory = os.environ.get("JIUWENSWARM_USER_DIRECTORY")
        home = Path.home().resolve()
        if user_directory and leaf.is_relative_to(home):
            return Path(user_directory) / leaf.relative_to(home)
    return leaf


def _entry_custom_id(
    isolation_custom_id: str | None,
    project_dir: str | Path | None,
    *,
    consultation_mount: tuple[str, str, str] | None = None,
) -> str:
    """Resolve the isolation custom id: caller-supplied entry id wins over project hash.

    Team entry cards (design D-20261105-1041 KD2) pass a deterministic
    ``entry_<team>_<entry>`` id so every spec entry maps to its own isolation
    key; the single-agent path keeps the project-hash derivation unchanged.
    """
    key = isolation_custom_id or _sandbox_isolation_custom_id(project_dir)
    if consultation_mount is not None:
        identity = hashlib.sha256("\x00".join(consultation_mount).encode("utf-8")).hexdigest()[:16]
        key = f"{key}_moa_skill_{identity}"
    return key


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
    isolation_custom_id: str | None = None,
    team_context: dict[str, str] | None = None,
    consultation_skill_dir: str | None = None,
    session_workspace: ProjectlessTaskWorkspace | None = None,
) -> SysOperationCard | None:
    """Create a sandbox SysOperationCard for the configured provider."""
    # 触发 sandbox provider 注册（@SandboxRegistry.provider 装饰器副作用）
    import openjiuwen.extensions.sys_operation.sandbox.providers  # noqa: F401

    normalized_type = str(sandbox_type or "").strip().lower()
    try:
        if normalized_type in {"jiuwenbox", "jiuwenbox-conch"}:
            from jiuwenswarm.server.runtime.no_host_fallback_jiuwenbox import (
                install_no_host_fallback_jiuwenbox_providers,
            )

            install_no_host_fallback_jiuwenbox_providers()

        if normalized_type == "adx-environment":
            extra_params = _build_adx_extra_params()
            consultation_mount = None
            if consultation_skill_dir is not None:
                leaf = _consultation_resource_leaf(consultation_skill_dir)
                source = _adx_consultation_source(leaf)
                mounts = extra_params["mounts"]
                covering = max(
                    (mount for mount in mounts if leaf.is_relative_to(mount["target"])),
                    key=lambda mount: len(Path(mount["target"]).parts),
                    default=None,
                )
                mode = "ro" if covering is not None and "ro" in covering.get("options", []) else "rw"
                if covering is not None and Path(covering["target"]) == leaf:
                    if Path(covering["host_path"]).resolve() != source.resolve():
                        raise ValueError("ADX consultation Skill mount points to a different directory")
                else:
                    mounts.append({"host_path": str(source), "target": str(leaf), "options": [mode]})
                consultation_mount = (str(source), str(leaf), mode)
            # Use a project-derived default when no explicit isolation ID is supplied,
            # so unrelated projects do not share the same ADX tool sandbox.
            custom_id = _entry_custom_id(
                isolation_custom_id or _sandbox_isolation_custom_id(project_dir),
                project_dir,
                consultation_mount=consultation_mount,
            )
            # Do not reattach to a pre-upgrade sandbox using the old mount policy.
            custom_id = f"{custom_id}_{_TOOL_HOME_MOUNT_POLICY_SUFFIX}"
            connection = extra_params.pop("connection", None) or {}
            # The HTTP provider gets the endpoint from the launcher and authentication from the card.
            token = connection.get("token")
            if is_agentos_runtime() and os.getenv("ADX_TOKEN"):
                extra_params["token_env"] = "ADX_TOKEN"
                token = None
            if extra_params.get("rootfs"):
                extra_params.pop("image", None)
            network = extra_params.get("network")
            if network:
                extra_params["network"] = _adx_http_network(network)
            sysop_card = SysOperationCard(
                mode=OperationMode.SANDBOX,
                work_config=LocalWorkConfig(shell_allowlist=None),
                gateway_config=SandboxGatewayConfig(
                    auth_headers={"Authorization": f"Bearer {token}"} if token else {},
                    isolation=SandboxIsolationConfig(container_scope=ContainerScope.CUSTOM, custom_id=custom_id),
                    launcher_config=PreDeployLauncherConfig(
                        base_url=sandbox_url, sandbox_type="adx-environment", idle_ttl_seconds=idle_ttl_seconds,
                        extra_params=extra_params,
                    ),
                ),
            )
            logger.info(
                "[sysop_builder] ADX SysOperationCard created:\n"
                "  base_url=%s sandbox_type=adx-environment\n"
                "  isolation_custom_id=%s\n"
                "  idle_ttl=%s idle_timeout=%s\n"
                "  runtime=%s workdir=%s user=%s group=%s\n"
                "  mounts(%d)=%s",
                sandbox_url,
                sysop_card.gateway_config.isolation.custom_id,
                idle_ttl_seconds,
                extra_params.get("idle_timeout"),
                extra_params.get("runtime", "runsc"),
                extra_params.get("workdir"),
                extra_params.get("user"),
                extra_params.get("group"),
                len(extra_params.get("mounts") or []),
                extra_params.get("mounts") or [],
            )
            return sysop_card

        policy, upload_list = build_filesystem_policy(
            files_runtime,
            project_dir=project_dir,
            is_code_agent=is_code_agent,
            startup_mode=startup_mode,
            team_context=team_context,
            consultation_skill_dir=consultation_skill_dir,
            session_workspace=session_workspace,
        )
        # !3819 + !6640: enterprise only — align sandbox uid with AgentServer
        # so root-owned session uploads (700/600) remain readable. Personal /
        # Windows builds keep the packaged enterprise-policy defaults.
        if is_enterprise():
            process_policy = build_process_policy()
            if process_policy:
                policy = {**policy, "process": process_policy}
        # Forward the configured sandbox network mode in the client policy
        # fragment: jiuwenbox's append-merge only preserves fields present in
        # the fragment, so a root-policy-only ``network.mode`` (e.g. ``host``
        # on privilege-limited hosts) is lost after merge and the sandbox
        # creation would fall back to isolated networking.
        network_mode = get_sandbox_network_mode()
        if network_mode:
            policy = {**policy, "network": {"mode": network_mode}}
        extra_params = {
            "policy": policy,
            "policy_mode": "append",
            "excluded_commands": list(excluded_commands or []),
            "fallback_on_failure": bool(fallback_on_failure),
            "preserve_file_sharing_mode": _PRESERVE_FILE_SHARING_MODE,
            "preserve_files_upload": upload_list,
        }
        if (
            sys.platform == "win32"
            and normalized_type == "jiuwenbox"
            and (startup_mode or get_sandbox_startup_mode()) == "internal"
        ):
            extra_params["api_sandbox_runtime"] = "windows"

        if normalized_type == "jiuwenbox-conch":
            endpoint = get_sandbox_endpoint()
            template_name = str(endpoint.get("template_name") or "").strip()
            if not template_name:
                raise ValueError("sandbox.template_name is required for jiuwenbox-conch")
            if any(value for value in files_runtime.values()) or upload_list:
                raise ValueError("jiuwenbox-conch supports directory mounts, not sandbox.files uploads/allow/deny")
            conch = dict(endpoint.get("conch") or {})
            mounts = []
            for entry in policy.get("filesystem_policy", {}).get("bind_mounts", []):
                mount = dict(entry)
                host = Path(mount["host_path"])
                config_path = _resolve_config_ro_path()
                if host.is_file() and config_path is not None and host.resolve() == config_path:
                    # Conch cannot mount a single file. Do not widen this bind
                    # to the config directory, which may contain credentials.
                    logger.info("[sysop_builder] Conch omits the single-file config bind")
                    continue
                elif not host.is_dir():
                    raise ValueError("Conch mounts require host directories")
                mounts.append(mount)
            conch.update(template_name=template_name, filesystem_policy={"bind_mounts": mounts})
            user = "" if endpoint.get("user") is None else str(endpoint["user"]).strip()
            group = "" if endpoint.get("group") is None else str(endpoint["group"]).strip()
            if bool(user) != bool(group):
                raise ValueError("sandbox.user and sandbox.group must both be set for Conch")
            if user:
                conch.update(run_as_user=user, run_as_group=group)
            extra_params["policy"] = {"conch": conch}
            extra_params["api_sandbox_runtime"] = "conch"
            extra_params["fallback_on_failure"] = False
            sandbox_type = "jiuwenbox"

        if idle_check_interval is not None:
            extra_params["idle_check_interval"] = idle_check_interval

        consultation_mount = None
        if consultation_skill_dir is not None:
            leaf = str(_consultation_resource_leaf(consultation_skill_dir))
            read_only = policy.get("filesystem_policy", {}).get("read_only", [])
            consultation_mount = (leaf, leaf, "ro" if leaf in read_only else "rw")
        isolation_root = session_workspace.root_dir if session_workspace is not None else project_dir
        isolation_custom_id = _entry_custom_id(
            isolation_custom_id, isolation_root, consultation_mount=consultation_mount,
        )
        # Do not reattach to a pre-upgrade sandbox using the old mount policy.
        isolation_custom_id = f"{isolation_custom_id}_{_SANDBOX_MOUNT_POLICY_SUFFIX}"
        gateway_config = SandboxGatewayConfig(
            isolation=SandboxIsolationConfig(
                container_scope=ContainerScope.CUSTOM,
                custom_id=isolation_custom_id,
            ),
            launcher_config=PreDeployLauncherConfig(
                base_url=sandbox_url,
                sandbox_type=sandbox_type,
                idle_ttl_seconds=idle_ttl_seconds,
                extra_params=extra_params,
            ),
        )
        sysop_card = SysOperationCard(
            mode=OperationMode.SANDBOX,
            work_config=LocalWorkConfig(shell_allowlist=None),
            gateway_config=gateway_config,
        )

        fs_policy = policy.get("filesystem_policy", {}) if isinstance(policy, dict) else {}
        logger.info(
            "[sysop_builder] sandbox SysOperationCard created:\n"
            "  base_url=%s sandbox_type=%s\n"
            "  isolation_custom_id=%s\n"
            "  idle_ttl=%s idle_check_interval=%s\n"
            "  preserve_file_sharing_mode=%s\n"
            "  excluded_commands(%d)=%s\n"
            "  filesystem_policy.files(%d)=%s\n"
            "  filesystem_policy.directories(%d)=%s\n"
            "  filesystem_policy.bind_mounts(%d)=%s\n"
            "  filesystem_policy.read_write(%d)=%s\n"
            "  filesystem_policy.read_only(%d)=%s\n"
            "  preserve_files_upload(%d)=%s\n"
            "  policy_mode=%s",
            sandbox_url,
            sandbox_type,
            isolation_custom_id,
            idle_ttl_seconds,
            idle_check_interval,
            _PRESERVE_FILE_SHARING_MODE,
            len(extra_params["excluded_commands"]),
            extra_params["excluded_commands"] or "[]",
            len(fs_policy.get("files") or []),
            fs_policy.get("files") or [],
            len(fs_policy.get("directories") or []),
            fs_policy.get("directories") or [],
            len(fs_policy.get("bind_mounts") or []),
            fs_policy.get("bind_mounts") or [],
            len(fs_policy.get("read_write") or []),
            fs_policy.get("read_write") or [],
            len(fs_policy.get("read_only") or []),
            fs_policy.get("read_only") or [],
            len(upload_list),
            upload_list or [],
            extra_params["policy_mode"],
        )
        return sysop_card
    except Exception as exc:  # noqa: BLE001
        logger.warning("[sysop_builder] create sandbox sysop card failed: %s", exc)
        return None



def create_local_sysop_card() -> SysOperationCard:
    """构造本地模式 SysOperationCard."""
    logger.debug("[sysop_builder] local SysOperationCard created (mode=LOCAL)")
    return SysOperationCard(
        mode=OperationMode.LOCAL,
        work_config=LocalWorkConfig(shell_allowlist=None),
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
) -> dict[str, list[dict[str, str]]]:
    """Auto-configured sandbox entries that users cannot mutate via ``/sandbox``.

    Mirrors :func:`build_filesystem_policy` auto-managed mounts:

    - ``workspace`` → ``allow_write`` (rw)
    - ``sessions/`` → ``deny_write`` (ro; chat uploads / session artifacts)
    - ``project_dir`` (when resolved) → ``allow_write`` (rw)
    - ``config.yaml`` → ``deny_write`` (ro) only when ``startup_mode=internal``
    """
    del is_code_agent
    allow: list[dict[str, str]] = []
    deny: list[dict[str, str]] = []
    effective_startup_mode = (
        startup_mode if startup_mode is not None else get_sandbox_startup_mode()
    )

    workspace = _resolve_workspace_dir()
    if workspace is not None:
        _append_unique(
            allow,
            {
                "path": str(workspace) + "/",
                "access": "rw",
                "kind": "directory",
            },
        )

    sessions = _resolve_sessions_dir()
    if sessions is not None:
        _append_unique(
            deny,
            {
                "path": str(sessions) + "/",
                "access": "ro",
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

    if resolved_project is not None:
        is_mountable_project = (
            resolved_project.is_dir()
            and resolved_project != Path(resolved_project.anchor)
            and not _is_jiuwenswarm_data_root(resolved_project)
        )
        if is_mountable_project:
            project_str = str(resolved_project)
            if not any(
                item.get("path", "").rstrip("/") == project_str for item in allow
            ):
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
    "build_filesystem_policy",
    "build_process_policy",
    "build_adx_sandbox_status_view",
    "create_sandbox_sysop_card",
    "create_local_sysop_card",
    "effective_files_from_policy",
    "find_auto_managed_match",
    "find_nested_files_conflict",
    "list_auto_managed_sandbox_paths",
    "list_effective_sandbox_files",
    "validate_sandbox_files_runtime",
]
