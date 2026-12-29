# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Use the ProcessRuntime filesystem model and bubblewrap mount ordering."""

import json
from pathlib import Path

from jiuwenbox.models.policy import (
    BindMount,
    BindRootEntries,
    DeviceMount,
    DirectoryMount,
    FileMount,
    FilesystemPolicy,
    ProcessPolicy,
    SecurityPolicy,
)
from jiuwenbox.supervisor.bwrap import BwrapConfig
from jiuwenbox.supervisor.filesystem import materialize_directories, materialize_files

from ._policy import CompiledPlan, Mount, RUNTIME_LINKS, under, validate_filesystem
from ._protocol import BwrapArgs


def _unique_binds(mounts: list[BindMount]) -> list[BindMount]:
    """Keep the last exact occurrence without reordering distinct overrides."""
    seen = set()
    result = []
    for mount in reversed(mounts):
        key = (mount.host_path, mount.sandbox_path, mount.mode)
        if key not in seen:
            seen.add(key)
            result.append(mount)
    return list(reversed(result))


def _runtime_bind(row: Mount | dict) -> BindMount:
    if isinstance(row, dict):
        return BindMount.model_construct(host_path=row["source"], sandbox_path=row["target"], mode="ro")
    return BindMount.model_construct(host_path=row.source, sandbox_path=row.target, mode="ro")


def _load_compiled_filesystem(filesystem_json: str) -> FilesystemPolicy:
    """Reconstruct an already-validated FilesystemPolicy without re-expanding env vars.

    ``compile_plan()`` already expanded and validated policy paths once. Using
    ``model_construct`` avoids a second ``os.path.expandvars`` pass in Engine's
    environment (which previously ran in Supervisor under ``BOOTSTRAP_ENV``).
    """
    raw = json.loads(filesystem_json)
    if not isinstance(raw, dict):
        raise ValueError("invalid_filesystem_json")
    return FilesystemPolicy.model_construct(
        directories=[
            item if isinstance(item, str) else DirectoryMount.model_construct(**item)
            for item in raw.get("directories", [])
        ],
        files=[
            item if isinstance(item, str) else FileMount.model_construct(**item)
            for item in raw.get("files", [])
        ],
        read_only=list(raw.get("read_only", [])),
        read_write=list(raw.get("read_write", [])),
        bind_mounts=[BindMount.model_construct(**item) for item in raw.get("bind_mounts", [])],
        bind_root_entries=[BindRootEntries.model_construct(**item) for item in raw.get("bind_root_entries", [])],
        device=[DeviceMount.model_construct(**item) for item in raw.get("device", [])],
    )


def build_mounts(config: dict, plan: CompiledPlan | dict) -> BwrapConfig:
    if isinstance(plan, dict):
        filesystem_json = plan["filesystem_json"]
        uid, gid = plan["identity"]
        mode = plan["mode"]
    else:
        filesystem_json = plan.filesystem_json
        uid, gid = plan.identity
        mode = plan.mode
    filesystem = _load_compiled_filesystem(filesystem_json)
    runtime_binds = [_runtime_bind(row) for row in config["runtime"]]
    runtime_ro_pairs = {(row.host_path, row.sandbox_path) for row in runtime_binds}
    filesystem.bind_mounts[:0] = runtime_binds
    filesystem.bind_mounts = _unique_binds(filesystem.bind_mounts)
    policy = SecurityPolicy(
        name="lite", filesystem_policy=filesystem,
        process=ProcessPolicy(run_as_user=str(uid), run_as_group=str(gid)),
    )
    bwrap = BwrapConfig.from_policy(policy, [])
    # Re-validate both final host sources and sandbox targets of every
    # policy-derived mount (including expanded bind_root_entries) before adding
    # our trusted /jiuwenbox bind. Trusted runtime mounts are excluded from
    # policy bind_mounts source checks.
    policy_binds = [
        BindMount.model_construct(host_path=src, sandbox_path=dst, mode="ro")
        for src, dst in bwrap.ro_binds
        if (src, dst) not in runtime_ro_pairs
    ] + [
        BindMount.model_construct(host_path=src, sandbox_path=dst, mode="rw")
        for src, dst in bwrap.rw_binds
    ]
    policy_devices = [
        DeviceMount.model_construct(host_path=src, sandbox_path=dst)
        for src, dst in bwrap.device_binds
    ]
    validate_filesystem(FilesystemPolicy.model_construct(
        read_only=[target for _, target in (*bwrap.ro_binds, *bwrap.rw_binds)],
        bind_mounts=policy_binds,
        device=policy_devices,
    ))
    bwrap.uid, bwrap.gid = uid, gid
    bwrap.unshare_net = mode != "host"
    bwrap.unshare_cgroup = False
    # Reuse the container's procfs for userns sandboxes. A masked /proc can
    # make the kernel reject a fresh proc mount in a nested user namespace;
    # binding sidesteps that check but exposes other processes in this
    # container, so it stays scoped to this enclio-built (userns) sandbox.
    bwrap.bind_proc = bwrap.unshare_user
    bwrap.cap_drop = ["ALL"]
    bwrap.as_pid_1 = True

    # Deployments provide the interpreter and its libraries. Policy mounts
    # retain the same later-overrides-earlier semantics as ProcessRuntime.
    bwrap.ro_binds.append((str(Path(config["package_root"]) / "jiuwenbox"), "/jiuwenbox"))
    if filesystem.directories or filesystem.files:
        root = Path(config["backing_root"])
        directory_binds = materialize_directories(
            filesystem.directories, root / "directories", policy, config["uid"], config["gid"],
        )
        file_binds = materialize_files(
            filesystem.files, root / "files", policy, config["uid"], config["gid"],
        )
        bwrap.rw_binds.extend(
            (row["host_path"], row["sandbox_path"]) for row in (*directory_binds, *file_binds)
        )

    # These paths belong to the fresh temporary root unless policy mounts
    # supply a persistent directory at the same destination.
    for path, permissions in (("/tmp", "01777"), ("/dev/shm", "01777"), ("/run", None)):
        bwrap.add_dir_mount(path, permissions)
    targets = [target for _, target in (*bwrap.ro_binds, *bwrap.rw_binds)]
    bwrap.symlinks = [
        (source, target) for target, source in RUNTIME_LINKS.items()
        if "/" not in targets and target not in targets and any(under("/" + source, mounted) for mounted in targets)
    ]
    bwrap.extra_args = ["--new-session", "--clearenv"]
    bwrap.env = {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}
    return bwrap


def build_bwrap_args(config: dict, plan: CompiledPlan) -> BwrapArgs:
    """Build immutable bwrap argument fragments in Engine without per-run FDs."""
    bwrap = build_mounts(config, plan)
    prefix, suffix = bwrap.render_args_parts()
    prefix[0] = config["bwrap"]
    return BwrapArgs(
        binary=config["bwrap"],
        prefix=tuple(prefix),
        suffix=tuple(suffix),
        sandbox_python=config["sandbox_python"],
    )
