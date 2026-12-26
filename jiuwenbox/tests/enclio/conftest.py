# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Shared fixtures for Enclio engine and Linux isolation tests."""

import os
import sys
import hashlib
from dataclasses import replace
from pathlib import Path

import pytest

from jiuwenbox.enclio import Deployment, LiteSandboxEngine, Mount, SandboxPolicy
from jiuwenbox.enclio._policy import snapshot_deployment


@pytest.fixture(scope="session")
def enclio_runtime_mounts() -> tuple[Mount, ...]:
    runtime = [Mount("/usr", "/usr", mode="ro")]
    if Path("/etc/ssl/certs").is_dir():
        runtime.append(Mount("/etc/ssl/certs", "/etc/ssl/certs", mode="ro"))
    # RHEL and UBI expose the system CA bundle at paths used by OpenSSL and curl.
    for target in ("/etc/pki/tls/cert.pem", "/etc/pki/tls/certs/ca-bundle.crt"):
        bundle = Path(target)
        if bundle.is_file():
            runtime.append(Mount(str(bundle.resolve()), target, kind="file", mode="ro"))
    return tuple(runtime)


@pytest.fixture
def vm_deployment(enclio_runtime_mounts: tuple[Mount, ...]):
    if sys.platform != "linux" or os.environ.get("JIUWENBOX_LITE_E2E") != "1":
        pytest.skip("BLOCKED: requires the Linux VM functional deployment")
    return Deployment(runtime_mounts=enclio_runtime_mounts, python=sys.executable, cleanup_seconds=2)


@pytest.fixture
def vm_engine(vm_deployment):
    return LiteSandboxEngine(vm_deployment)


@pytest.fixture
def vm_policy(tmp_path):
    return SandboxPolicy(mounts=(Mount(str(tmp_path), "/work"),), default_cwd="/work")


@pytest.fixture
def resource_policy(vm_policy):
    from jiuwenbox.models.policy import CgroupPolicy

    if os.environ.get("JIUWENBOX_LITE_RESOURCE_TESTS") != "1":
        pytest.skip("BLOCKED: requires an isolated writable cgroup management view")
    return replace(vm_policy, limits=CgroupPolicy(memory_max="128MiB", pids_max=64))


@pytest.fixture
def external_observer(vm_deployment, tmp_path, request):
    if os.geteuid() != 0:
        pytest.skip(
            "BLOCKED: independent /proc inspection of non-dumpable namespaces "
            "requires the scoped root observer phase"
        )
    from quality_observation import Observation

    observations = []

    def create(root=None):
        base = Path(os.environ.get("JIUWENBOX_QUALITY_EVIDENCE", str(tmp_path)))
        key = hashlib.sha256(request.node.nodeid.encode()).hexdigest()[:16]
        observer = Observation(os.getpid() if root is None else root, base / f"{key}-{len(observations)}.json")
        observations.append(observer)
        return observer

    yield create
    for observer in observations:
        observer.emergency_kill()
        observer.close()


@pytest.fixture
def deployment_snapshot():
    package_root = str(Path(__file__).resolve().parents[2] / "src")

    def snapshot(deployment):
        return snapshot_deployment(deployment, package_root)

    return snapshot
