# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Pure-stdlib internal execution protocol and shared lightweight value types.

This module (and its transitive imports) MUST stay strictly within the Python
standard library so the one-shot Supervisor subprocess can decode and validate
Engine payloads without importing Pydantic, PyYAML, asyncio, Uvicorn, or
JiuwenBox server models.
"""

from __future__ import annotations

import json
import math
import posixpath
import re
from dataclasses import dataclass

PROTOCOL_VERSION = 1
INLINE_FRAME_MAX_BYTES = 16 * 1024
_PERSISTENT_OPERATIONS = frozenset({"exec", "read_file", "write_file", "list_dir", "search_files"})

PROXY_URL = "http://127.0.0.1:18080"
PROXY_ENV: dict[str, str] = {
    "http_proxy": PROXY_URL,
    "https_proxy": PROXY_URL,
    "all_proxy": "socks5h://127.0.0.1:18080",
    "no_proxy": "",
}

_RUN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")
_ENV_KEY_RE = re.compile(r"^[a-zA-Z_][a-zA-Z_0-9]*$")
# Strict allowlist of bwrap prefix options that Enclio's build_mounts() can emit.
# Lite always drops all capabilities (--cap-drop ALL, cap_add=[]) and never emits
# --cap-add or --share-net; omitting them here is an intentional fail-closed guard.
_BWRAP_PREFIX_ARITY: dict[str, int] = {
    "--unshare-user": 0,
    "--unshare-pid": 0,
    "--unshare-net": 0,
    "--unshare-ipc": 0,
    "--unshare-cgroup": 0,
    "--unshare-uts": 0,
    "--die-with-parent": 0,
    "--as-pid-1": 0,
    "--uid": 1,
    "--gid": 1,
    "--cap-drop": 1,
    "--proc": 1,
    "--dev": 1,
    "--perms": 1,
    "--dir": 1,
    "--tmpfs": 1,
    "--remount-ro": 1,
    "--ro-bind": 2,
    "--bind": 2,
    "--symlink": 2,
    "--dev-bind": 2,
}
_BWRAP_SUFFIX_ARITY: dict[str, int] = {
    "--new-session": 0,
    "--clearenv": 0,
    "--chdir": 1,
    "--setenv": 2,
}
_REQUIRED_BWRAP_PREFIX_FLAGS = frozenset({
    "--unshare-user",
    "--unshare-pid",
    "--unshare-ipc",
    "--unshare-uts",
    "--die-with-parent",
    "--as-pid-1",
})
_REQUIRED_BWRAP_SUFFIX_FLAGS = frozenset({"--new-session", "--clearenv"})

# Budget for the egress rule snapshot: total IP/port entries and serialized size.
_MAX_RULE_ENTRIES = 4096
_MAX_RULES_JSON_BYTES = 256 * 1024
_MAX_BPF_HEX_CHARS = 512 * 1024
_MAX_BWRAP_ARGS = 16384
_MAX_ARGV_ITEMS = 4096
_MAX_ENV_ITEMS = 2048

_RUN_PAYLOAD_KEYS = frozenset({
    "version",
    "id",
    "startup",
    "startup_deadline",
    "cleanup",
    "deadline",
    "identity",
    "service_identity",
    "bwrap",
    "limits",
    "network",
    "bpf",
    "command",
    "environment",
    "filesystem_json",
})
_BWRAP_KEYS = frozenset({"binary", "prefix", "suffix", "sandbox_python"})
_LIMITS_KEYS = frozenset({"memory_max", "cpu_max", "pids_max"})
_NETWORK_KEYS = frozenset({"mode", "endpoints", "rules_json"})
_COMMAND_KEYS = frozenset({"argv", "cwd", "env"})
_INSTANCE_PAYLOAD_KEYS = frozenset({
    "version",
    "generation_id",
    "instance_id",
    "startup",
    "startup_deadline",
    "cleanup",
    "identity",
    "service_identity",
    "bwrap",
    "limits",
    "network",
    "bpf",
    "worker_bpf",
    "proxy_worker_bpf",
    "environment",
})
_PERSISTENT_REQUEST_KEYS = frozenset({
    "version",
    "generation_id",
    "instance_id",
    "run_id",
    "operation",
    "deadline",
    "command",
    "file_op",
})


def _is_strict_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _check_positive_finite(value: object, maximum: float, err: str) -> float:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        raise ValueError(err)
    num = float(value)
    if not math.isfinite(num) or not 0 < num <= maximum:
        raise ValueError(err)
    return num


def _check_abs_path(value: object, err: str) -> str:
    if not isinstance(value, str) or "\x00" in value:
        raise ValueError(err)
    if not value.startswith("/") or value.startswith("//"):
        raise ValueError(err)
    if len(value.encode("utf-8", "surrogateescape")) > 4095 or posixpath.normpath(value) != value:
        raise ValueError(err)
    return value


def _check_id_pair(value: object, err: str) -> tuple[int, int]:
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        raise ValueError(err)
    uid, gid = value
    if not _is_strict_int(uid) or not _is_strict_int(gid):
        raise ValueError(err)
    if not (0 <= uid <= 0xFFFFFFFF and 0 <= gid <= 0xFFFFFFFF):
        raise ValueError(err)
    return (int(uid), int(gid))


def _check_str_list(value: object, max_items: int, err: str) -> tuple[str, ...]:
    if not isinstance(value, (list, tuple)) or len(value) > max_items:
        raise ValueError(err)
    result: list[str] = []
    for item in value:
        if not isinstance(item, str) or "\x00" in item:
            raise ValueError(err)
        result.append(item)
    return tuple(result)


def _check_env_map(value: object, max_items: int, err: str) -> tuple[tuple[str, str], ...]:
    if not isinstance(value, dict) or len(value) > max_items:
        raise ValueError(err)
    items: list[tuple[str, str]] = []
    for k, v in value.items():
        if not isinstance(k, str) or not _ENV_KEY_RE.fullmatch(k):
            raise ValueError(err)
        if k.lower() in PROXY_ENV or k.upper().startswith(("ENCLIO_", "JIUWENBOX_")):
            raise ValueError(err)
        if not isinstance(v, str) or "\x00" in v:
            raise ValueError(err)
        items.append((k, v))
    items.sort()
    return tuple(items)


def _parse_bwrap_options(
    tokens: tuple[str, ...], arity_map: dict[str, int],
) -> list[tuple[str, tuple[str, ...]]]:
    """Parse bwrap option tokens strictly by flag arity, rejecting unknown flags."""
    parsed: list[tuple[str, tuple[str, ...]]] = []
    idx = 0
    total = len(tokens)
    while idx < total:
        flag = tokens[idx]
        arity = arity_map.get(flag)
        if arity is None or idx + arity >= total:
            raise ValueError("invalid_bwrap_args")
        values = tokens[idx + 1:idx + 1 + arity]
        parsed.append((flag, values))
        idx += 1 + arity
    return parsed


@dataclass(frozen=True)
class EgressRules:
    """Immutable Process-compatible egress rule snapshot.

    Carries the resolved ``ResolvedNetworkRules`` output in a serializable,
    frozen form. Empty collections are valid (e.g. ``default_deny=True`` with
    all lists empty means "deny all"). The proxy applies the §3 contract
    (port check -> conditional TCP 53 exception -> blocked IPs -> default ->
    allowed IPs) to each candidate numeric address after the existing
    public-IP safety check.
    """

    default_deny: bool = False
    allow_dns: bool = True
    allowed_ips: tuple[str, ...] = ()
    blocked_ips: tuple[str, ...] = ()
    allowed_ports: tuple[int, ...] = ()
    blocked_ports: tuple[int, ...] = ()

    def to_json(self) -> str:
        return json.dumps({
            "default_deny": self.default_deny,
            "allow_dns": self.allow_dns,
            "allowed_ips": list(self.allowed_ips),
            "blocked_ips": list(self.blocked_ips),
            "allowed_ports": list(self.allowed_ports),
            "blocked_ports": list(self.blocked_ports),
        }, sort_keys=True)

    @classmethod
    def from_json(cls, data: str) -> "EgressRules":
        """Reconstruct a rule snapshot from its JSON encoding.

        Accepts only the object shape produced by ``to_json``; any structural
        deviation (missing keys, wrong types, non-integer ports, invalid
        CIDR/IP entries, or rule-budget overflow) is rejected so a corrupted
        or truncated snapshot cannot loosen egress.
        """
        obj = json.loads(data)
        if not isinstance(obj, dict):
            raise ValueError("invalid_rules_json")
        if set(obj.keys()) != {
            "default_deny",
            "allow_dns",
            "allowed_ips",
            "blocked_ips",
            "allowed_ports",
            "blocked_ports",
        }:
            raise ValueError("invalid_rules_json")
        if not isinstance(obj["default_deny"], bool):
            raise ValueError("invalid_rules_json")
        if not isinstance(obj["allow_dns"], bool):
            raise ValueError("invalid_rules_json")
        import ipaddress

        for key in ("allowed_ips", "blocked_ips"):
            raw = obj[key]
            if not isinstance(raw, list) or any(not isinstance(v, str) for v in raw):
                raise ValueError("invalid_rules_json")
            for entry in raw:
                try:
                    ipaddress.ip_network(entry, strict=False)
                except ValueError as exc:
                    raise ValueError("invalid_rules_json") from exc
        for key in ("allowed_ports", "blocked_ports"):
            raw = obj[key]
            if not isinstance(raw, list):
                raise ValueError("invalid_rules_json")
            for port in raw:
                if not _is_strict_int(port) or not 1 <= port <= 65535:
                    raise ValueError("invalid_rules_json")
        total = (
            len(obj["allowed_ips"])
            + len(obj["blocked_ips"])
            + len(obj["allowed_ports"])
            + len(obj["blocked_ports"])
        )
        if total > _MAX_RULE_ENTRIES:
            raise ValueError("invalid_rules_json")
        if len(data.encode()) > _MAX_RULES_JSON_BYTES:
            raise ValueError("invalid_rules_json")
        return cls(
            default_deny=obj["default_deny"],
            allow_dns=obj["allow_dns"],
            allowed_ips=tuple(obj["allowed_ips"]),
            blocked_ips=tuple(obj["blocked_ips"]),
            allowed_ports=tuple(obj["allowed_ports"]),
            blocked_ports=tuple(obj["blocked_ports"]),
        )


def _validate_egress_rules(rules: EgressRules) -> str:
    """Validate port values, IP/CIDR format and budget, returning JSON."""
    for port in (*rules.allowed_ports, *rules.blocked_ports):
        if not _is_strict_int(port) or not 1 <= port <= 65535:
            raise ValueError("invalid_network_rules")
    import ipaddress

    for ip in (*rules.allowed_ips, *rules.blocked_ips):
        try:
            ipaddress.ip_network(ip, strict=False)
        except ValueError as exc:
            raise ValueError("invalid_network_rules") from exc
    total = (
        len(rules.allowed_ips)
        + len(rules.blocked_ips)
        + len(rules.allowed_ports)
        + len(rules.blocked_ports)
    )
    if total > _MAX_RULE_ENTRIES:
        raise ValueError("invalid_network_rules")
    encoded = rules.to_json()
    if len(encoded.encode()) > _MAX_RULES_JSON_BYTES:
        raise ValueError("invalid_network_rules")
    return encoded


@dataclass(frozen=True)
class CgroupLimits:
    """Pure-stdlib cgroup resource limits shared by Engine, Supervisor and cgroup.py."""

    memory_max: int | None = None
    cpu_max: tuple[int, int] | None = None
    pids_max: int | None = None

    def is_empty(self) -> bool:
        return self.memory_max is None and self.cpu_max is None and self.pids_max is None

    def to_dict(self) -> dict[str, object]:
        return {
            "memory_max": self.memory_max,
            "cpu_max": list(self.cpu_max) if self.cpu_max is not None else None,
            "pids_max": self.pids_max,
        }

    @classmethod
    def from_dict(cls, obj: object) -> "CgroupLimits":
        if not isinstance(obj, dict) or set(obj.keys()) != _LIMITS_KEYS:
            raise ValueError("invalid_limits")
        mem = obj["memory_max"]
        if mem is not None and (not _is_strict_int(mem) or mem <= 0):
            raise ValueError("invalid_limits")
        cpu = obj["cpu_max"]
        cpu_pair: tuple[int, int] | None = None
        if cpu is not None:
            if not isinstance(cpu, (list, tuple)) or len(cpu) != 2:
                raise ValueError("invalid_limits")
            quota, period = cpu
            if not _is_strict_int(quota) or not _is_strict_int(period):
                raise ValueError("invalid_limits")
            if quota <= 0 or period <= 0:
                raise ValueError("invalid_limits")
            cpu_pair = (int(quota), int(period))
        pids = obj["pids_max"]
        if pids is not None and (not _is_strict_int(pids) or pids < 1):
            raise ValueError("invalid_limits")
        return cls(memory_max=mem, cpu_max=cpu_pair, pids_max=pids)


@dataclass(frozen=True)
class BwrapArgs:
    """Trusted bwrap argument fragments rendered in Engine without per-run FDs."""

    binary: str
    prefix: tuple[str, ...]
    suffix: tuple[str, ...]
    sandbox_python: str

    def to_dict(self) -> dict[str, object]:
        return {
            "binary": self.binary,
            "prefix": list(self.prefix),
            "suffix": list(self.suffix),
            "sandbox_python": self.sandbox_python,
        }

    @classmethod
    def from_dict(cls, obj: object) -> "BwrapArgs":
        if not isinstance(obj, dict) or set(obj.keys()) != _BWRAP_KEYS:
            raise ValueError("invalid_bwrap_args")
        binary = _check_abs_path(obj["binary"], "invalid_bwrap_args")
        sandbox_python = _check_abs_path(obj["sandbox_python"], "invalid_bwrap_args")
        prefix = _check_str_list(obj["prefix"], _MAX_BWRAP_ARGS, "invalid_bwrap_args")
        suffix = _check_str_list(obj["suffix"], _MAX_BWRAP_ARGS, "invalid_bwrap_args")
        if not prefix or prefix[0] != binary or len(prefix) + len(suffix) > _MAX_BWRAP_ARGS:
            raise ValueError("invalid_bwrap_args")
        prefix_ops = _parse_bwrap_options(prefix[1:], _BWRAP_PREFIX_ARITY)
        suffix_ops = _parse_bwrap_options(suffix, _BWRAP_SUFFIX_ARITY)
        prefix_flags = {flag for flag, _ in prefix_ops}
        suffix_flags = {flag for flag, _ in suffix_ops}
        if not _REQUIRED_BWRAP_PREFIX_FLAGS.issubset(prefix_flags):
            raise ValueError("invalid_bwrap_args")
        if not any(flag == "--cap-drop" and vals == ("ALL",) for flag, vals in prefix_ops):
            raise ValueError("invalid_bwrap_args")
        if not _REQUIRED_BWRAP_SUFFIX_FLAGS.issubset(suffix_flags):
            raise ValueError("invalid_bwrap_args")
        return cls(binary=binary, prefix=prefix, suffix=suffix, sandbox_python=sandbox_python)


@dataclass(frozen=True)
class NetworkPayload:
    """Validated network mode and authorization snapshot for one run."""

    mode: str
    endpoints: tuple[tuple[str, str, int], ...] = ()
    rules_json: str = ""

    def to_dict(self) -> dict[str, object]:
        return {
            "mode": self.mode,
            "endpoints": [list(ep) for ep in self.endpoints],
            "rules_json": self.rules_json,
        }

    @classmethod
    def from_dict(cls, obj: object) -> "NetworkPayload":
        if not isinstance(obj, dict) or set(obj.keys()) != _NETWORK_KEYS:
            raise ValueError("invalid_network_payload")
        mode = obj["mode"]
        if mode not in ("none", "host", "isolated"):
            raise ValueError("invalid_network_payload")
        raw_endpoints = obj["endpoints"]
        if not isinstance(raw_endpoints, list) or len(raw_endpoints) > 256:
            raise ValueError("invalid_network_payload")
        endpoints: list[tuple[str, str, int]] = []
        for row in raw_endpoints:
            if not isinstance(row, (list, tuple)) or len(row) != 3:
                raise ValueError("invalid_network_payload")
            kind, address, port = row
            if kind not in ("dns", "ip") or not isinstance(address, str):
                raise ValueError("invalid_network_payload")
            if not address or "\x00" in address:
                raise ValueError("invalid_network_payload")
            if not _is_strict_int(port) or not 1 <= port <= 65535:
                raise ValueError("invalid_network_payload")
            endpoints.append((kind, address, int(port)))
        rules_json = obj["rules_json"]
        if not isinstance(rules_json, str):
            raise ValueError("invalid_network_payload")
        has_endpoints = bool(endpoints)
        has_rules = bool(rules_json)
        if mode != "isolated" and (has_endpoints or has_rules):
            raise ValueError("invalid_network_payload")
        if mode == "isolated" and has_endpoints == has_rules:
            raise ValueError("invalid_network_payload")
        if has_rules:
            EgressRules.from_json(rules_json)
        return cls(mode=mode, endpoints=tuple(endpoints), rules_json=rules_json)


@dataclass(frozen=True)
class CommandPayload:
    """Validated command request for one run."""

    argv: tuple[str, ...]
    cwd: str
    env: tuple[tuple[str, str], ...] = ()

    def to_dict(self) -> dict[str, object]:
        return {
            "argv": list(self.argv),
            "cwd": self.cwd,
            "env": dict(self.env),
        }

    @classmethod
    def from_dict(cls, obj: object) -> "CommandPayload":
        if not isinstance(obj, dict) or set(obj.keys()) != _COMMAND_KEYS:
            raise ValueError("invalid_command_payload")
        argv = _check_str_list(obj["argv"], _MAX_ARGV_ITEMS, "invalid_command_payload")
        if not argv or not argv[0]:
            raise ValueError("invalid_command_payload")
        cwd = _check_abs_path(obj["cwd"], "invalid_command_payload")
        env = _check_env_map(obj["env"], _MAX_ENV_ITEMS, "invalid_command_payload")
        return cls(argv=argv, cwd=cwd, env=env)


@dataclass(frozen=True)
class RunPayload:
    """Versioned internal execution payload transmitted via sealed memfd."""

    version: int
    run_id: str
    startup: float
    startup_deadline: float
    cleanup: float
    deadline: float | None
    identity: tuple[int, int]
    service_identity: tuple[int, int]
    bwrap: BwrapArgs
    limits: CgroupLimits
    network: NetworkPayload
    bpf: str
    command: CommandPayload
    environment: tuple[tuple[str, str], ...]
    filesystem_json: str = ""


def encode_run_payload(payload: RunPayload) -> dict[str, object]:
    """Serialize a validated RunPayload to a JSON-encodable dict."""
    return {
        "version": payload.version,
        "id": payload.run_id,
        "startup": payload.startup,
        "startup_deadline": payload.startup_deadline,
        "cleanup": payload.cleanup,
        "deadline": payload.deadline,
        "identity": list(payload.identity),
        "service_identity": list(payload.service_identity),
        "bwrap": payload.bwrap.to_dict(),
        "limits": payload.limits.to_dict(),
        "network": payload.network.to_dict(),
        "bpf": payload.bpf,
        "command": payload.command.to_dict(),
        "environment": dict(payload.environment),
        "filesystem_json": payload.filesystem_json,
    }


def decode_run_payload(data: object) -> RunPayload:
    """Strictly validate and reconstruct a RunPayload from decoded JSON."""
    if not isinstance(data, dict) or set(data.keys()) != _RUN_PAYLOAD_KEYS:
        raise ValueError("invalid_payload")
    version = data["version"]
    if not _is_strict_int(version) or version != PROTOCOL_VERSION:
        raise ValueError("unsupported_protocol_version")
    run_id = data["id"]
    if not isinstance(run_id, str) or not _RUN_ID_RE.fullmatch(run_id):
        raise ValueError("invalid_run_id")
    startup = _check_positive_finite(data["startup"], 300.0, "invalid_startup_window")
    raw_startup_deadline = data["startup_deadline"]
    if not isinstance(raw_startup_deadline, (int, float)) or isinstance(raw_startup_deadline, bool):
        raise ValueError("invalid_startup_deadline")
    startup_deadline = float(raw_startup_deadline)
    if not math.isfinite(startup_deadline):
        raise ValueError("invalid_startup_deadline")
    cleanup = _check_positive_finite(data["cleanup"], 60.0, "invalid_cleanup_window")
    raw_deadline = data["deadline"]
    deadline: float | None = None
    if raw_deadline is not None:
        if not isinstance(raw_deadline, (int, float)) or isinstance(raw_deadline, bool):
            raise ValueError("invalid_deadline")
        deadline = float(raw_deadline)
        if not math.isfinite(deadline):
            raise ValueError("invalid_deadline")
    identity = _check_id_pair(data["identity"], "invalid_identity")
    service_identity = _check_id_pair(data["service_identity"], "invalid_service_identity")
    bwrap = BwrapArgs.from_dict(data["bwrap"])
    limits = CgroupLimits.from_dict(data["limits"])
    network = NetworkPayload.from_dict(data["network"])
    prefix_flags = {flag for flag, _ in _parse_bwrap_options(bwrap.prefix[1:], _BWRAP_PREFIX_ARITY)}
    has_unshare_net = "--unshare-net" in prefix_flags
    expected_unshare_net = network.mode != "host"
    if has_unshare_net != expected_unshare_net:
        raise ValueError("invalid_bwrap_args")
    bpf = data["bpf"]
    if not isinstance(bpf, str) or len(bpf) > _MAX_BPF_HEX_CHARS or len(bpf) % 2 != 0:
        raise ValueError("invalid_bpf")
    try:
        bytes.fromhex(bpf)
    except ValueError as exc:
        raise ValueError("invalid_bpf") from exc
    command = CommandPayload.from_dict(data["command"])
    environment = _check_env_map(data["environment"], _MAX_ENV_ITEMS, "invalid_environment")
    filesystem_json = data["filesystem_json"]
    if not isinstance(filesystem_json, str):
        raise ValueError("invalid_filesystem_json")
    return RunPayload(
        version=version,
        run_id=run_id,
        startup=startup,
        startup_deadline=startup_deadline,
        cleanup=cleanup,
        deadline=deadline,
        identity=identity,
        service_identity=service_identity,
        bwrap=bwrap,
        limits=limits,
        network=network,
        bpf=bpf,
        command=command,
        environment=environment,
        filesystem_json=filesystem_json,
    )


def _check_bpf_hex(value: object, err: str) -> str:
    if not isinstance(value, str) or len(value) > _MAX_BPF_HEX_CHARS or len(value) % 2 != 0:
        raise ValueError(err)
    try:
        bytes.fromhex(value)
    except ValueError as exc:
        raise ValueError(err) from exc
    return value


def _check_optional_deadline(value: object, err: str) -> float | None:
    if value is None:
        return None
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        raise ValueError(err)
    num = float(value)
    if not math.isfinite(num):
        raise ValueError(err)
    return num


def _check_token_id(value: object, err: str) -> str:
    if not isinstance(value, str) or not _RUN_ID_RE.fullmatch(value):
        raise ValueError(err)
    return value


@dataclass(frozen=True)
class InstancePayload:
    """Versioned bootstrap payload for one persistent physical sandbox instance."""

    version: int
    generation_id: str
    instance_id: str
    startup: float
    startup_deadline: float
    cleanup: float
    identity: tuple[int, int]
    service_identity: tuple[int, int]
    bwrap: BwrapArgs
    limits: CgroupLimits
    network: NetworkPayload
    bpf: str
    worker_bpf: str
    proxy_worker_bpf: str
    environment: tuple[tuple[str, str], ...]


def encode_instance_payload(payload: InstancePayload) -> dict[str, object]:
    return {
        "version": payload.version,
        "generation_id": payload.generation_id,
        "instance_id": payload.instance_id,
        "startup": payload.startup,
        "startup_deadline": payload.startup_deadline,
        "cleanup": payload.cleanup,
        "identity": list(payload.identity),
        "service_identity": list(payload.service_identity),
        "bwrap": payload.bwrap.to_dict(),
        "limits": payload.limits.to_dict(),
        "network": payload.network.to_dict(),
        "bpf": payload.bpf,
        "worker_bpf": payload.worker_bpf,
        "proxy_worker_bpf": payload.proxy_worker_bpf,
        "environment": dict(payload.environment),
    }


def decode_instance_payload(data: object) -> InstancePayload:
    if not isinstance(data, dict) or set(data.keys()) != _INSTANCE_PAYLOAD_KEYS:
        raise ValueError("invalid_instance_payload")
    version = data["version"]
    if not _is_strict_int(version) or version != PROTOCOL_VERSION:
        raise ValueError("unsupported_protocol_version")
    generation_id = _check_token_id(data["generation_id"], "invalid_generation_id")
    instance_id = _check_token_id(data["instance_id"], "invalid_instance_id")
    startup = _check_positive_finite(data["startup"], 300.0, "invalid_startup_window")
    startup_deadline = _check_optional_deadline(data["startup_deadline"], "invalid_startup_deadline")
    if startup_deadline is None:
        raise ValueError("invalid_startup_deadline")
    cleanup = _check_positive_finite(data["cleanup"], 60.0, "invalid_cleanup_window")
    identity = _check_id_pair(data["identity"], "invalid_identity")
    service_identity = _check_id_pair(data["service_identity"], "invalid_service_identity")
    bwrap = BwrapArgs.from_dict(data["bwrap"])
    limits = CgroupLimits.from_dict(data["limits"])
    network = NetworkPayload.from_dict(data["network"])
    prefix_flags = {flag for flag, _ in _parse_bwrap_options(bwrap.prefix[1:], _BWRAP_PREFIX_ARITY)}
    if ("--unshare-net" in prefix_flags) != (network.mode != "host"):
        raise ValueError("invalid_bwrap_args")
    bpf = _check_bpf_hex(data["bpf"], "invalid_bpf")
    worker_bpf = _check_bpf_hex(data["worker_bpf"], "invalid_worker_bpf")
    if not worker_bpf:
        raise ValueError("invalid_worker_bpf")
    proxy_worker_bpf = _check_bpf_hex(data["proxy_worker_bpf"], "invalid_proxy_worker_bpf")
    if network.mode == "isolated" and not proxy_worker_bpf:
        raise ValueError("invalid_proxy_worker_bpf")
    environment = _check_env_map(data["environment"], _MAX_ENV_ITEMS, "invalid_environment")
    return InstancePayload(
        version=version,
        generation_id=generation_id,
        instance_id=instance_id,
        startup=startup,
        startup_deadline=startup_deadline,
        cleanup=cleanup,
        identity=identity,
        service_identity=service_identity,
        bwrap=bwrap,
        limits=limits,
        network=network,
        bpf=bpf,
        worker_bpf=worker_bpf,
        proxy_worker_bpf=proxy_worker_bpf,
        environment=environment,
    )


@dataclass(frozen=True)
class PersistentRequest:
    """Versioned per-run request dispatched to a persistent physical sandbox."""

    version: int
    generation_id: str
    instance_id: str
    run_id: str
    operation: str
    deadline: float | None
    command: CommandPayload | None = None
    file_op: dict[str, object] | None = None


def encode_persistent_request(req: PersistentRequest) -> dict[str, object]:
    return {
        "version": req.version,
        "generation_id": req.generation_id,
        "instance_id": req.instance_id,
        "run_id": req.run_id,
        "operation": req.operation,
        "deadline": req.deadline,
        "command": req.command.to_dict() if req.command is not None else None,
        "file_op": dict(req.file_op) if req.file_op is not None else None,
    }


def _validate_file_op_dict(operation: str, obj: object) -> dict[str, object]:
    if not isinstance(obj, dict) or obj.get("operation") != operation:
        raise ValueError("invalid_file_op_payload")
    _check_abs_path(obj.get("path"), "invalid_file_op_payload")
    if operation == "read_file":
        if set(obj.keys()) != {"operation", "path", "max_read_bytes"}:
            raise ValueError("invalid_file_op_payload")
        limit = obj["max_read_bytes"]
        if not _is_strict_int(limit) or not 0 <= limit <= 64 * 1024 * 1024:
            raise ValueError("invalid_file_op_payload")
    elif operation == "write_file":
        if set(obj.keys()) != {
            "operation", "path", "mkdir_parents", "mode", "content_length", "max_input_bytes",
        }:
            raise ValueError("invalid_file_op_payload")
        if not isinstance(obj["mkdir_parents"], bool):
            raise ValueError("invalid_file_op_payload")
        mode = obj["mode"]
        if mode is not None and (not _is_strict_int(mode) or not 0 <= mode <= 0o777):
            raise ValueError("invalid_file_op_payload")
        max_in = obj["max_input_bytes"]
        if not _is_strict_int(max_in) or not 0 <= max_in <= 256 * 1024 * 1024:
            raise ValueError("invalid_file_op_payload")
        content_len = obj["content_length"]
        if not _is_strict_int(content_len) or not 0 <= content_len <= max_in:
            raise ValueError("invalid_file_op_payload")
    elif operation == "list_dir":
        if set(obj.keys()) != {
            "operation", "path", "recursive", "max_depth",
            "include_files", "include_dirs", "max_output_bytes",
        }:
            raise ValueError("invalid_file_op_payload")
        for key in ("recursive", "include_files", "include_dirs"):
            if not isinstance(obj[key], bool):
                raise ValueError("invalid_file_op_payload")
        depth = obj["max_depth"]
        if depth is not None and (not _is_strict_int(depth) or not 0 <= depth <= 4096):
            raise ValueError("invalid_file_op_payload")
        max_out = obj["max_output_bytes"]
        if not _is_strict_int(max_out) or not 0 <= max_out <= 256 * 1024 * 1024:
            raise ValueError("invalid_file_op_payload")
    elif operation == "search_files":
        if set(obj.keys()) != {"operation", "path", "patterns", "exclude_patterns", "max_output_bytes"}:
            raise ValueError("invalid_file_op_payload")
        for key in ("patterns", "exclude_patterns"):
            items = _check_str_list(obj[key], 256, "invalid_file_op_payload")
            if any(len(item) > 4096 for item in items):
                raise ValueError("invalid_file_op_payload")
        max_out = obj["max_output_bytes"]
        if not _is_strict_int(max_out) or not 0 <= max_out <= 256 * 1024 * 1024:
            raise ValueError("invalid_file_op_payload")
    else:
        raise ValueError("invalid_file_op_payload")
    return dict(obj)


def decode_persistent_request(data: object) -> PersistentRequest:
    if not isinstance(data, dict) or set(data.keys()) != _PERSISTENT_REQUEST_KEYS:
        raise ValueError("invalid_persistent_request")
    version = data["version"]
    if not _is_strict_int(version) or version != PROTOCOL_VERSION:
        raise ValueError("unsupported_protocol_version")
    generation_id = _check_token_id(data["generation_id"], "invalid_generation_id")
    instance_id = _check_token_id(data["instance_id"], "invalid_instance_id")
    run_id = _check_token_id(data["run_id"], "invalid_run_id")
    operation = data["operation"]
    if operation not in _PERSISTENT_OPERATIONS:
        raise ValueError("invalid_operation")
    deadline = _check_optional_deadline(data["deadline"], "invalid_deadline")
    if operation == "exec":
        if data["file_op"] is not None:
            raise ValueError("invalid_persistent_request")
        command = CommandPayload.from_dict(data["command"])
        return PersistentRequest(
            version=version,
            generation_id=generation_id,
            instance_id=instance_id,
            run_id=run_id,
            operation=operation,
            deadline=deadline,
            command=command,
            file_op=None,
        )
    if data["command"] is not None:
        raise ValueError("invalid_persistent_request")
    file_op = _validate_file_op_dict(operation, data["file_op"])
    return PersistentRequest(
        version=version,
        generation_id=generation_id,
        instance_id=instance_id,
        run_id=run_id,
        operation=operation,
        deadline=deadline,
        command=None,
        file_op=file_op,
    )
