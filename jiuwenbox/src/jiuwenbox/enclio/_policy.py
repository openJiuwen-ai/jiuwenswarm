# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Public inputs and bounded, pure policy compilation."""

import enum
import json
import math
import os
import posixpath
import pwd
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from jiuwenbox.models.policy import BindMount, CgroupPolicy, FilesystemPolicy, ProcessPolicy, SyscallPolicy
from jiuwenbox.server.runtime.errors import PolicyValidationError
from jiuwenbox.supervisor.daemon_ipc import MAX_HEADER_BYTES, MAX_STDIN_BYTES
from jiuwenbox.supervisor.posix_id import resolve_posix_id

from ._address import endpoint
from ._protocol import (
    CgroupLimits,
    EgressRules,
    PROXY_ENV,
    PROXY_URL,
    _MAX_ENV_ITEMS,
    _MAX_RULE_ENTRIES,
    _MAX_RULES_JSON_BYTES,
    _validate_egress_rules,
)

Kind = Literal["directory", "file"]
Mode = Literal["ro", "rw"]
RUNTIME_LINKS = {"/bin": "usr/bin", "/sbin": "usr/sbin", "/lib": "usr/lib", "/lib64": "usr/lib64"}
_ENV_KEY = re.compile(r"[a-zA-Z_][a-zA-Z_0-9]*")
_MAX_POLICY_KEY_BYTES = 512 * 1024
_MAX_POLICY_KEY_DEPTH = 12


@dataclass(frozen=True)
class Mount:
    source: str
    target: str
    kind: Kind = "directory"
    mode: Mode = "rw"


@dataclass(frozen=True)
class Endpoint:
    kind: Literal["dns", "ip"]
    address: str
    port: int


@dataclass(frozen=True)
class Network:
    mode: Literal["none", "host", "isolated"] = "none"
    endpoints: tuple[Endpoint, ...] = ()
    rules: EgressRules | None = None


@dataclass(frozen=True)
class Deployment:
    """Trusted locations and budgets. Runtime mounts must be read-only."""

    # Kept for source compatibility. Authorization is supplied in filesystem_policy.
    authorized_roots: tuple[str, ...] = ()
    runtime_mounts: tuple[Mount, ...] = ()
    bwrap: str = "/usr/bin/bwrap"
    python: str = "/usr/bin/python3"
    sandbox_python: str = "/usr/bin/python3"
    service_uid: int | str = field(default_factory=lambda: os.getuid())
    service_gid: int | str = field(default_factory=lambda: os.getgid())
    allow_host_network: bool = False
    max_concurrent: int = 8
    max_input_bytes: int = MAX_STDIN_BYTES
    max_output_bytes: int = 256 * 1024 * 1024
    startup_seconds: float = 15.0
    cleanup_seconds: float = 5.0
    backing_root: str | None = None
    max_resident_instances: int = 8
    file_operation_timeout_seconds: float = 60.0
    # Opt-in for restricted containers where a fresh procfs cannot be mounted.
    # Binding the host /proc exposes other processes' metadata, so it is off by default.
    allow_host_proc: bool = False


@dataclass(frozen=True)
class SandboxPolicy:
    mounts: tuple[Mount, ...] = ()
    default_cwd: str = "/tmp"
    network: Network = field(default_factory=Network)
    syscall: SyscallPolicy = field(default_factory=SyscallPolicy)
    limits: CgroupPolicy = field(default_factory=CgroupPolicy)
    version: str | None = None
    filesystem_policy: FilesystemPolicy | None = None
    environment: Mapping[str, str] = field(default_factory=dict)
    process: ProcessPolicy | None = None


@dataclass(frozen=True)
class CommandRequest:
    argv: tuple[str, ...]
    cwd: str | None = None
    env: Mapping[str, str] = field(default_factory=dict)
    stdin: bytes = b""
    timeout_seconds: float | None = None


@dataclass(frozen=True)
class FileOpRequest:
    operation: Literal["read_file", "write_file", "list_dir", "search_files"]
    path: str
    content: bytes = b""
    mkdir_parents: bool = True
    mode: int | None = None
    recursive: bool = False
    max_depth: int | None = None
    include_files: bool = True
    include_dirs: bool = True
    patterns: tuple[str, ...] = ()
    exclude_patterns: tuple[str, ...] = ()
    timeout_seconds: float | None = None


@dataclass(frozen=True)
class RunResult:
    run_id: str
    status: str
    exit_code: int | None = None
    term_signal: int | None = None
    stdout: bytes = b""
    stderr: bytes = b""
    command_started: bool | None = False
    limit_reason: str | None = None
    cleanup_complete: bool = True
    error_stage: str | None = None
    error_code: str | None = None
    initial_status: str | None = None


@dataclass(frozen=True)
class CompiledPlan:
    cwd: str
    mode: str
    endpoints: tuple[tuple[str, str, int], ...]
    syscall_json: str
    limits: CgroupLimits
    filesystem_json: str
    environment: tuple[tuple[str, str], ...]
    identity: tuple[int, int]
    # Serialized EgressRules for the Process-compatible proxy path. Empty
    # when the plan uses the legacy exact-endpoint whitelist (direct engine
    # callers, E22) or a non-isolated mode.
    rules_json: str = ""

    @property
    def limits_json(self) -> str:
        """Compatibility view for callers expecting serialized cgroup limits."""
        return json.dumps(self.limits.to_dict(), sort_keys=True)


# Backwards-compatible internal alias.
Plan = CompiledPlan


def absolute(path: str) -> str:
    if not isinstance(path, str):
        raise ValueError("invalid_absolute_path")
    if not path.startswith("/") or path.startswith("//") or "\x00" in path:
        raise ValueError("invalid_absolute_path")
    if len(os.fsencode(path)) > 4095 or posixpath.normpath(path) != path:
        raise ValueError("invalid_absolute_path")
    return path


def under(path: str, root: str) -> bool:
    return root == "/" or path == root or path.startswith(root + "/")


def _mount(mount: Mount) -> Mount:
    if not isinstance(mount, Mount) or mount.kind not in ("file", "directory") or mount.mode not in ("ro", "rw"):
        raise ValueError("invalid_mount")
    return mount


def _bounded_seconds(value: float) -> float:
    if not isinstance(value, (float, int)) or isinstance(value, bool):
        raise ValueError("invalid_timeout")
    if not 0 < value <= 2**31 or not math.isfinite(value):
        raise ValueError("invalid_timeout")
    return float(value)


def snapshot_deployment(config: Deployment, package_root: str) -> dict:
    absolute(config.python)
    absolute(config.bwrap)
    runtime = tuple(_mount(mount) for mount in config.runtime_mounts)
    if len(runtime) > 64:
        raise ValueError("deployment_mount_budget")
    for mount in runtime:
        absolute(mount.source)
        absolute(mount.target)
        if mount.mode != "ro":
            raise ValueError("invalid_runtime_mount")
    if config.backing_root is not None:
        absolute(config.backing_root)
    sandbox_python = absolute(config.sandbox_python)
    resolved = sandbox_python
    for link, target in RUNTIME_LINKS.items():
        if under(resolved, link):
            resolved = "/" + target + resolved[len(link):]
            break
    if not any(under(resolved, mount.target) for mount in runtime):
        raise ValueError("python_outside_runtime")
    if not isinstance(config.allow_host_network, bool) or not isinstance(
        config.allow_host_proc, bool,
    ):
        raise ValueError("invalid_deployment_budget")
    for value, minimum, maximum in (
        (config.max_concurrent, 1, 256),
        (config.max_resident_instances, 1, 256),
        (config.max_input_bytes, 0, MAX_STDIN_BYTES),
        (config.max_output_bytes, 0, 256 * 1024 * 1024),
    ):
        if not isinstance(value, int) or isinstance(value, bool):
            raise ValueError("invalid_deployment_budget")
        if not minimum <= value <= maximum:
            raise ValueError("invalid_deployment_budget")
    startup = _bounded_seconds(config.startup_seconds)
    cleanup = _bounded_seconds(config.cleanup_seconds)
    file_op_timeout = _bounded_seconds(config.file_operation_timeout_seconds)
    if startup > 300 or cleanup > 60 or file_op_timeout > 3600:
        raise ValueError("invalid_deployment_window")
    return {
        "runtime": runtime, "package_root": package_root,
        "bwrap": config.bwrap, "python": config.python, "sandbox_python": sandbox_python,
        "uid": resolve_posix_id(str(config.service_uid), kind="user"),
        "gid": resolve_posix_id(str(config.service_gid), kind="group"),
        "allow_host_network": config.allow_host_network,
        "allow_host_proc": config.allow_host_proc,
        "max_concurrent": config.max_concurrent,
        "max_resident_instances": config.max_resident_instances,
        "max_input": config.max_input_bytes,
        "max_output": config.max_output_bytes, "startup": startup, "cleanup": cleanup,
        "file_op_timeout": file_op_timeout,
        "backing_root": config.backing_root,
    }


def _bootstrap_fallback_tempdir() -> str:
    """Resolve the POSIX default tempdir under BOOTSTRAP_ENV (no TMPDIR/TEMP/TMP)."""
    from jiuwenbox.server.workspace import _writable_directory

    for candidate in ("/tmp", "/var/tmp", "/usr/tmp"):
        if _writable_directory(Path(candidate)):
            return candidate
    return "/tmp"


def _bootstrap_reserved_roots() -> tuple[str, ...]:
    """Compute reserved state roots resolved under BOOTSTRAP_ENV without mkdir.

    BOOTSTRAP_ENV strips HOME, TMPDIR, and JIUWENBOX_HOME. Resolve strictly
    from pwd.getpwuid(geteuid()) (never Engine's HOME) and POSIX fallback
    tempdirs ("/tmp", "/var/tmp", "/usr/tmp") without reading Engine's TMPDIR
    or tempfile.tempdir cache.
    """
    from jiuwenbox.server.workspace import _writable_directory

    euid = os.geteuid()
    roots: list[str] = []
    try:
        home = Path(pwd.getpwuid(euid).pw_dir)
    except KeyError:
        home = None
    if home is not None:
        candidate = home / ".jiuwenbox"
        try:
            if candidate.exists() or candidate.is_symlink():
                if _writable_directory(candidate):
                    roots.append(str(candidate))
            elif _writable_directory(home):
                roots.append(str(candidate))
        except OSError:
            pass
    if not roots:
        roots.append(str(Path(_bootstrap_fallback_tempdir()) / f"jiuwenbox-state-{euid}"))
    return tuple(roots)


def validate_filesystem(filesystem: FilesystemPolicy) -> None:
    # Service-managed storage paths belong to the caller's environment.
    # Import lazily so policy lookup is only performed when validation is needed.
    from jiuwenbox.server.policy_engine import PolicyEngine

    # Treat bulk declarations as binds for validation only. Keep the extra
    # Lite checks here so native ProcessRuntime policy semantics stay unchanged.
    bulk_binds = [
        BindMount(host_path=row.host_root, sandbox_path=row.sandbox_path, mode=row.mode)
        for row in filesystem.bind_root_entries
    ]
    PolicyEngine.validate_filesystem_policy(filesystem.model_copy(update={
        "bind_mounts": [*filesystem.bind_mounts, *bulk_binds],
    }))
    targets = [
        *filesystem.read_only, *filesystem.read_write,
        *(row if isinstance(row, str) else row.path for row in (*filesystem.directories, *filesystem.files)),
        *(row.sandbox_path for row in (*filesystem.bind_mounts, *bulk_binds, *filesystem.device)),
    ]
    host_paths = [
        *(row.host_path for row in (*filesystem.bind_mounts, *bulk_binds, *filesystem.device)),
    ]
    # Also reject paths under the default BOOTSTRAP_ENV state root so moving
    # build_mounts() from Supervisor to Engine never relaxes reserved-path checks
    # when Engine runs with an explicit JIUWENBOX_HOME override.
    bootstrap_roots = tuple(posixpath.normpath(root) for root in _bootstrap_reserved_roots())
    for path in (*targets, *host_paths):
        normalized = posixpath.normpath("/" + path.lstrip("/")) if path.startswith("/") else path
        if any(under(normalized, root) for root in bootstrap_roots):
            raise PolicyValidationError(
                f"Policy cannot directly reference '{path}'; this path is reserved "
                "for server-managed backing storage"
            )
    for target in targets:
        # Lexical aliases must not bypass Lite's trusted launcher boundary.
        normalized = posixpath.normpath("/" + target.lstrip("/"))
        if under(normalized, "/jiuwenbox"):
            raise ValueError("reserved_sandbox_path")


class _UncacheablePolicy(Exception):
    """Sentinel raised when a policy input cannot be canonically snapshotted."""


def _snapshot_value(value: object, depth: int = 0) -> tuple[object, object]:
    """Build an independent plain copy and a type-preserving canonical key in one pass."""
    if depth > _MAX_POLICY_KEY_DEPTH:
        raise _UncacheablePolicy()
    if value is None:
        return None, ["N"]
    if isinstance(value, enum.Enum):
        _, canonical_inner = _snapshot_value(value.value, depth + 1)
        return value, ["E", type(value).__qualname__, canonical_inner]
    if isinstance(value, bool):
        return value, ["B", value]
    if isinstance(value, int):
        return value, ["I", value]
    if isinstance(value, float):
        if not math.isfinite(value):
            raise _UncacheablePolicy()
        return value, ["F", value]
    if isinstance(value, str):
        return value, ["S", value]
    if isinstance(value, list):
        plain_items = []
        canon_items = []
        for item in value:
            p_item, c_item = _snapshot_value(item, depth + 1)
            plain_items.append(p_item)
            canon_items.append(c_item)
        return plain_items, ["L", canon_items]
    if isinstance(value, tuple):
        plain_items = []
        canon_items = []
        for item in value:
            p_item, c_item = _snapshot_value(item, depth + 1)
            plain_items.append(p_item)
            canon_items.append(c_item)
        return tuple(plain_items), ["T", canon_items]
    if isinstance(value, Mount):
        p_src, c_src = _snapshot_value(value.source, depth + 1)
        p_dst, c_dst = _snapshot_value(value.target, depth + 1)
        p_kind, c_kind = _snapshot_value(value.kind, depth + 1)
        p_mode, c_mode = _snapshot_value(value.mode, depth + 1)
        return Mount(p_src, p_dst, p_kind, p_mode), ["Mount", c_src, c_dst, c_kind, c_mode]
    if isinstance(value, Endpoint):
        p_kind, c_kind = _snapshot_value(value.kind, depth + 1)
        p_addr, c_addr = _snapshot_value(value.address, depth + 1)
        p_port, c_port = _snapshot_value(value.port, depth + 1)
        return Endpoint(p_kind, p_addr, p_port), ["Endpoint", c_kind, c_addr, c_port]
    if isinstance(value, EgressRules):
        p_dd, c_dd = _snapshot_value(value.default_deny, depth + 1)
        p_ad, c_ad = _snapshot_value(value.allow_dns, depth + 1)
        p_ai, c_ai = _snapshot_value(value.allowed_ips, depth + 1)
        p_bi, c_bi = _snapshot_value(value.blocked_ips, depth + 1)
        p_ap, c_ap = _snapshot_value(value.allowed_ports, depth + 1)
        p_bp, c_bp = _snapshot_value(value.blocked_ports, depth + 1)
        return (
            EgressRules(p_dd, p_ad, p_ai, p_bi, p_ap, p_bp),
            ["EgressRules", c_dd, c_ad, c_ai, c_bi, c_ap, c_bp],
        )
    if isinstance(value, Network):
        p_mode, c_mode = _snapshot_value(value.mode, depth + 1)
        p_eps, c_eps = _snapshot_value(value.endpoints, depth + 1)
        p_rules, c_rules = _snapshot_value(value.rules, depth + 1)
        return Network(p_mode, p_eps, p_rules), ["Network", c_mode, c_eps, c_rules]
    if isinstance(value, BaseModel):
        extra = getattr(value, "__pydantic_extra__", None)
        if extra:
            raise _UncacheablePolicy()
        raw = value.__dict__
        plain_dict: dict[str, object] = {}
        canon_fields = []
        for name in sorted(type(value).model_fields):
            if name in raw:
                p_val, c_val = _snapshot_value(raw[name], depth + 1)
                plain_dict[name] = p_val
                canon_fields.append([name, c_val])
        return plain_dict, ["M", type(value).__qualname__, canon_fields]
    if isinstance(value, Mapping):
        if len(value) > 2048:
            raise _UncacheablePolicy()
        plain_dict = {}
        canon_pairs = []
        for k, v in value.items():
            if not isinstance(k, str):
                raise _UncacheablePolicy()
            p_val, c_val = _snapshot_value(v, depth + 1)
            plain_dict[k] = p_val
            canon_pairs.append([k, c_val])
        canon_pairs.sort(key=lambda item: item[0])
        return plain_dict, ["D", canon_pairs]
    raise _UncacheablePolicy()


def _resolve_process_identity_from_data(
    process_data: dict[str, object] | None, deployment: dict,
) -> tuple[int, int]:
    if process_data is None:
        return (deployment["uid"], deployment["gid"])
    user = process_data.get("run_as_user")
    group = process_data.get("run_as_group")
    if not isinstance(user, str) or not isinstance(group, str):
        raise _UncacheablePolicy()
    resolved = []
    for value, kind in ((user, "user"), (group, "group")):
        try:
            resolved.append(resolve_posix_id(value, kind=kind))
        except ValueError:
            # Match ProcessRuntime's unresolved identity fallback.
            resolved.append(65534)
    return (resolved[0], resolved[1])


@dataclass(frozen=True)
class PolicySnapshot:
    """Single-pass independent snapshot shared by cache key lookup and compilation."""

    key: bytes | None
    policy: SandboxPolicy
    mounts: tuple[Mount, ...] | None = None
    default_cwd: str | None = None
    network: Network | None = None
    filesystem_data: dict[str, object] | None = None
    syscall_data: dict[str, object] | None = None
    limits_data: dict[str, object] | None = None
    environment: tuple[tuple[str, str], ...] | None = None
    process_data: dict[str, object] | None = None
    resolved_identity: tuple[int, int] | None = None


def _contains_dynamic_path_markers(value: object) -> bool:
    """Return True if any string inside a mount/filesystem structure contains '$' or '~'."""
    if isinstance(value, str):
        return "$" in value or "~" in value
    if isinstance(value, Mount):
        return _contains_dynamic_path_markers(value.source) or _contains_dynamic_path_markers(value.target)
    if isinstance(value, (list, tuple)):
        return any(_contains_dynamic_path_markers(item) for item in value)
    if isinstance(value, dict):
        return any(_contains_dynamic_path_markers(v) for v in value.values())
    return False


def snapshot_policy(policy: SandboxPolicy, deployment: dict) -> PolicySnapshot:
    """Capture an independent policy snapshot and content key in a single pass.

    Both cache lookup and plan compilation consume this snapshot so UID/GID
    resolution and mutable nested fields cannot diverge between key and plan.
    """
    if not isinstance(policy, SandboxPolicy):
        return PolicySnapshot(key=None, policy=policy)
    try:
        if not isinstance(policy.network, Network):
            return PolicySnapshot(key=None, policy=policy)
        if isinstance(policy.network.endpoints, (tuple, list)) and len(policy.network.endpoints) > 256:
            return PolicySnapshot(key=None, policy=policy)
        if isinstance(policy.network.rules, EgressRules):
            rules = policy.network.rules
            rule_lists = (
                rules.allowed_ips,
                rules.blocked_ips,
                rules.allowed_ports,
                rules.blocked_ports,
            )
            if all(isinstance(seq, (tuple, list)) for seq in rule_lists):
                total = sum(len(seq) for seq in rule_lists)
                if total > _MAX_RULE_ENTRIES:
                    return PolicySnapshot(key=None, policy=policy)
        if isinstance(policy.mounts, (tuple, list)) and len(policy.mounts) > 128:
            return PolicySnapshot(key=None, policy=policy)
        if not isinstance(policy.syscall, SyscallPolicy) or not isinstance(policy.limits, CgroupPolicy):
            return PolicySnapshot(key=None, policy=policy)
        if policy.filesystem_policy is not None and not isinstance(policy.filesystem_policy, FilesystemPolicy):
            return PolicySnapshot(key=None, policy=policy)
        if policy.process is not None and not isinstance(policy.process, ProcessPolicy):
            return PolicySnapshot(key=None, policy=policy)

        _, c_dep_uid = _snapshot_value(deployment["uid"])
        _, c_dep_gid = _snapshot_value(deployment["gid"])
        _, c_dep_host = _snapshot_value(deployment["allow_host_network"])
        _, c_dep_backing = _snapshot_value(deployment["backing_root"])
        _, c_dep_runtime = _snapshot_value(deployment["runtime"])

        p_mounts, c_mounts = _snapshot_value(policy.mounts)
        p_cwd, c_cwd = _snapshot_value(policy.default_cwd)
        p_network, c_network = _snapshot_value(policy.network)
        p_syscall, c_syscall = _snapshot_value(policy.syscall)
        p_limits, c_limits = _snapshot_value(policy.limits)
        _, c_version = _snapshot_value(policy.version)
        p_fs, c_fs = _snapshot_value(policy.filesystem_policy)
        p_env, c_env = _snapshot_value(policy.environment)
        p_process, c_process = _snapshot_value(policy.process)

        if not isinstance(p_mounts, (tuple, list)):
            raise _UncacheablePolicy()
        if not isinstance(p_env, dict):
            raise _UncacheablePolicy()
        # Filesystem/mount paths with '$' or '~' depend on live process env at
        # compile time; bypass caching so env changes take effect immediately.
        if _contains_dynamic_path_markers(p_mounts) or _contains_dynamic_path_markers(p_fs):
            raise _UncacheablePolicy()
        resolved_identity = _resolve_process_identity_from_data(p_process, deployment)
        _, c_identity = _snapshot_value(resolved_identity)

        canonical = {
            "deployment": [c_dep_uid, c_dep_gid, c_dep_host, c_dep_backing, c_dep_runtime],
            "policy": [
                c_mounts, c_cwd, c_network, c_syscall, c_limits,
                c_version, c_fs, c_env, c_process, c_identity,
            ],
        }
        encoded = json.dumps(canonical, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    except (_UncacheablePolicy, TypeError, ValueError, AttributeError, KeyError, RecursionError):
        return PolicySnapshot(key=None, policy=policy)
    if len(encoded) > _MAX_POLICY_KEY_BYTES:
        return PolicySnapshot(key=None, policy=policy)
    return PolicySnapshot(
        key=encoded,
        policy=policy,
        mounts=tuple(p_mounts),
        default_cwd=p_cwd,
        network=p_network,
        filesystem_data=p_fs,
        syscall_data=p_syscall,
        limits_data=p_limits,
        environment=tuple(sorted(p_env.items())),
        process_data=p_process,
        resolved_identity=resolved_identity,
    )


def policy_cache_key(policy: SandboxPolicy, deployment: dict) -> bytes | None:
    """Build a bounded, type-preserving content key for policy compilation caching."""
    return snapshot_policy(policy, deployment).key


def _compile_plan_parts(
    *,
    default_cwd: object,
    network: Network,
    raw_mounts: object,
    filesystem_data: dict[str, object] | None,
    environment_map: Mapping[str, str],
    syscall_data: dict[str, object],
    limits_data: dict[str, object],
    process_data: dict[str, object] | None,
    resolved_identity: tuple[int, int] | None,
    deployment: dict,
) -> CompiledPlan:
    mode = network.mode
    if mode not in ("none", "host", "isolated") or (mode == "host" and not deployment["allow_host_network"]):
        raise ValueError("network_mode_denied")
    # The endpoint whitelist (direct engine callers, E22) and the egress rule
    # snapshot (Lite Runtime YAML, E01-E27) are mutually exclusive. Neither
    # is carried for non-isolated modes.
    has_endpoints = bool(network.endpoints)
    has_rules = network.rules is not None
    if mode != "isolated" and (has_endpoints or has_rules):
        raise ValueError("invalid_network_rules")
    if mode == "isolated" and has_endpoints == has_rules:
        # Must carry exactly one of the two; both set or both empty is invalid.
        raise ValueError("invalid_network_rules")
    if has_endpoints and len(network.endpoints) > 256:
        raise ValueError("invalid_network_rules")
    endpoints = tuple(sorted({
        endpoint(row.kind, row.address, row.port) for row in network.endpoints
    }))
    rules_json = _validate_egress_rules(network.rules) if has_rules else ""
    if len(raw_mounts) > 128:
        raise ValueError("mount_budget")
    mounts = tuple(_mount(entry) for entry in raw_mounts)
    filesystem = FilesystemPolicy.model_validate(
        filesystem_data if filesystem_data is not None else {"read_write": ["/tmp"]},
    )
    filesystem.bind_mounts.extend(
        BindMount(host_path=row.source, sandbox_path=row.target, mode=row.mode) for row in mounts
    )
    try:
        validate_filesystem(filesystem)
    except PolicyValidationError as exc:
        raise ValueError("invalid_filesystem_policy") from exc
    if (filesystem.directories or filesystem.files) and deployment["backing_root"] is None:
        raise ValueError("backing_root_required")
    environment = dict(environment_map)
    validate_environment(environment)
    syscall = SyscallPolicy.model_validate(syscall_data)
    for architecture in (syscall.arm64, syscall.x86_64):
        if len(architecture.blocked) > 1024 or any(len(name) > 128 for name in architecture.blocked):
            raise ValueError("syscall_budget")
    identity = (deployment["uid"], deployment["gid"])
    if process_data is not None:
        process = ProcessPolicy.model_validate(process_data)
        if resolved_identity is not None:
            identity = resolved_identity
        else:
            resolved = []
            for value, kind in ((process.run_as_user, "user"), (process.run_as_group, "group")):
                try:
                    resolved.append(resolve_posix_id(value, kind=kind))
                except ValueError:
                    # Match ProcessRuntime's unresolved identity fallback.
                    resolved.append(65534)
            identity = (resolved[0], resolved[1])
    cgroup_model = CgroupPolicy.model_validate(limits_data)
    limits = CgroupLimits(
        memory_max=cgroup_model.memory_max,
        cpu_max=cgroup_model.cpu_max,
        pids_max=cgroup_model.pids_max,
    )
    return CompiledPlan(
        cwd=absolute(default_cwd),
        mode=mode,
        endpoints=endpoints,
        syscall_json=syscall.model_dump_json(),
        limits=limits,
        filesystem_json=filesystem.model_dump_json(),
        environment=tuple(sorted(environment.items())),
        identity=identity,
        rules_json=rules_json,
    )


def compile_plan_from_snapshot(snapshot: PolicySnapshot, deployment: dict) -> CompiledPlan:
    """Compile a plan strictly from an immutable PolicySnapshot."""
    if snapshot.key is None:
        return compile_plan(snapshot.policy, deployment)
    return _compile_plan_parts(
        default_cwd=snapshot.default_cwd,
        network=snapshot.network,
        raw_mounts=snapshot.mounts,
        filesystem_data=snapshot.filesystem_data,
        environment_map=dict(snapshot.environment),
        syscall_data=snapshot.syscall_data,
        limits_data=snapshot.limits_data,
        process_data=snapshot.process_data,
        resolved_identity=snapshot.resolved_identity,
        deployment=deployment,
    )


def compile_plan(policy: SandboxPolicy, deployment: dict) -> CompiledPlan:
    return _compile_plan_parts(
        default_cwd=policy.default_cwd,
        network=policy.network,
        raw_mounts=policy.mounts,
        filesystem_data=policy.filesystem_policy.model_dump() if policy.filesystem_policy is not None else None,
        environment_map=dict(policy.environment),
        syscall_data=policy.syscall.model_dump(),
        limits_data=policy.limits.model_dump(),
        process_data=policy.process.model_dump() if policy.process is not None else None,
        resolved_identity=None,
        deployment=deployment,
    )


def validate_environment(env: Mapping[str, str]) -> None:
    # Reserve 1 slot when HOME is absent because Engine may inject HOME from
    # build_process_env() before encoding RunPayload (capped at _MAX_ENV_ITEMS).
    max_items = _MAX_ENV_ITEMS if "HOME" in env else _MAX_ENV_ITEMS - 1
    if len(env) > max_items:
        raise ValueError("invalid_environment")
    for key, value in env.items():
        if not isinstance(key, str) or not _ENV_KEY.fullmatch(key):
            raise ValueError("invalid_environment")
        if key.lower() in PROXY_ENV or key.upper().startswith(("ENCLIO_", "JIUWENBOX_")):
            raise ValueError("invalid_environment")
        if not isinstance(value, str) or "\x00" in value:
            raise ValueError("invalid_environment")


def snapshot_command(command: CommandRequest, plan: Plan, max_input: int) -> dict:
    """在命令进入沙箱前校验并固化请求，返回可直接序列化传给 supervisor 的快照字典"""
    # argv：必须是元组、非空，且首元素（可执行文件）非空。
    if not isinstance(command.argv, tuple) or not command.argv or not command.argv[0]:
        raise ValueError("invalid_argv")
    # 数量预算：参数最多 4096 个、环境变量最多 1024 个。
    if len(command.argv) > 4096 or len(command.env) > 1024:
        raise ValueError("request_budget")
    env = dict(command.env)
    # 环境变量：键必须是合法 shell 标识符，不得与 supervisor 注入的代理变量
    # （大小写不敏感）冲突，不得使用 ENCLIO_/JIUWENBOX_ 保留前缀，值不得含 NUL 字节。
    validate_environment(env)
    # 每个参数必须是字符串且不含 NUL（NUL 会在 execve 传参时截断字符串）。
    if any(not isinstance(arg, str) or "\x00" in arg for arg in command.argv):
        raise ValueError("invalid_argv")
    # stdin：必须是字节串，且不超过部署配置的 max_input 上限。
    if not isinstance(command.stdin, bytes) or len(command.stdin) > max_input:
        raise ValueError("stdin_budget")
    # timeout_seconds：可选；设置时必须是有限的正数且不超过 2**31 秒。
    if command.timeout_seconds is not None:
        _bounded_seconds(command.timeout_seconds)
    # cwd：未指定时使用执行计划的默认工作目录，指定时必须为合法绝对路径。
    cwd = plan.cwd if command.cwd is None else absolute(command.cwd)
    request = {"argv": command.argv, "cwd": cwd, "env": env}
    # 单串预算：每个参数及 "key=value" 形式的环境变量按文件系统编码后须小于 128 KiB。
    strings = (*command.argv, *(f"{key}={value}" for key, value in env.items()))
    if any(len(os.fsencode(value)) >= 128 * 1024 for value in strings):
        raise ValueError("argument_budget")
    # 总量预算：整个请求 JSON 序列化后不得超过 MAX_HEADER_BYTES（1 MiB 的 IPC 头部上限）。
    if len(json.dumps(request).encode()) > MAX_HEADER_BYTES:
        raise ValueError("request_budget")
    return request


def _is_strict_int_in_range(value: object, low: int, high: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and low <= value <= high


def snapshot_file_op(op: FileOpRequest, max_input: int, max_output: int) -> dict:
    """Validate and freeze a native in-sandbox file operation request."""
    if not isinstance(op, FileOpRequest):
        raise ValueError("invalid_file_op")
    if op.operation not in ("read_file", "write_file", "list_dir", "search_files"):
        raise ValueError("invalid_file_op")
    if not _is_strict_int_in_range(max_input, 0, 256 * 1024 * 1024):
        raise ValueError("invalid_file_op")
    if not _is_strict_int_in_range(max_output, 0, 256 * 1024 * 1024):
        raise ValueError("invalid_file_op")
    path = absolute(op.path)
    if op.timeout_seconds is not None:
        _bounded_seconds(op.timeout_seconds)
    if op.operation == "write_file":
        if not isinstance(op.content, bytes) or len(op.content) > max_input:
            raise ValueError("stdin_budget")
        if not isinstance(op.mkdir_parents, bool):
            raise ValueError("invalid_file_op")
        if op.mode is not None and not _is_strict_int_in_range(op.mode, 0, 0o777):
            raise ValueError("invalid_file_mode")
        payload = {
            "operation": "write_file",
            "path": path,
            "mkdir_parents": op.mkdir_parents,
            "mode": op.mode,
            "content_length": len(op.content),
            "max_input_bytes": max_input,
        }
    elif op.operation == "read_file":
        payload = {
            "operation": "read_file",
            "path": path,
            "max_read_bytes": min(64 * 1024 * 1024, max_output),
        }
    elif op.operation == "list_dir":
        if not all(isinstance(flag, bool) for flag in (op.recursive, op.include_files, op.include_dirs)):
            raise ValueError("invalid_file_op")
        if op.max_depth is not None and not _is_strict_int_in_range(op.max_depth, 0, 4096):
            raise ValueError("invalid_file_op")
        payload = {
            "operation": "list_dir",
            "path": path,
            "recursive": op.recursive,
            "max_depth": op.max_depth,
            "include_files": op.include_files,
            "include_dirs": op.include_dirs,
            "max_output_bytes": max_output,
        }
    else:
        if not isinstance(op.patterns, (tuple, list)) or not isinstance(op.exclude_patterns, (tuple, list)):
            raise ValueError("invalid_file_op")
        if len(op.patterns) > 256 or len(op.exclude_patterns) > 256:
            raise ValueError("request_budget")
        patterns = list(op.patterns)
        excludes = list(op.exclude_patterns)
        for item in (*patterns, *excludes):
            if not isinstance(item, str) or "\x00" in item or len(item) > 4096:
                raise ValueError("invalid_file_op")
        payload = {
            "operation": "search_files",
            "path": path,
            "patterns": patterns,
            "exclude_patterns": excludes,
            "max_output_bytes": max_output,
        }
    if len(json.dumps(payload).encode()) > MAX_HEADER_BYTES:
        raise ValueError("request_budget")
    return payload


def validate_persistent_policy(policy: SandboxPolicy, plan: CompiledPlan, *, machine: str | None = None) -> None:
    """Fail-fast validation of persistent-mode preconditions (no silent fallback)."""
    if not plan.limits.is_empty():
        raise ValueError(
            "persistent mode does not support non-empty cgroup limits yet; "
            "use lite.execution_mode=one_shot"
        )
    if _contains_dynamic_path_markers(policy.mounts):
        raise ValueError(
            "persistent mode does not support dynamic mount paths with '$' or '~'; "
            "use lite.execution_mode=one_shot"
        )
    fs = policy.filesystem_policy
    if fs is not None:
        if fs.bind_root_entries:
            raise ValueError(
                "persistent mode does not support bind_root_entries; "
                "use lite.execution_mode=one_shot"
            )
        if _contains_dynamic_path_markers(fs.model_dump()):
            raise ValueError(
                "persistent mode does not support dynamic filesystem paths with '$' or '~'; "
                "use lite.execution_mode=one_shot"
            )
    raw_machine = (machine or os.uname().machine).lower() if hasattr(os, "uname") else "x86_64"
    arch_policy = policy.syscall.arm64 if raw_machine in ("aarch64", "arm64") else policy.syscall.x86_64
    blocked = set(arch_policy.blocked)
    if "prctl" in blocked:
        raise ValueError(
            "persistent mode requires prctl (for PR_SET_DUMPABLE and worker seccomp); "
            "use lite.execution_mode=one_shot"
        )
