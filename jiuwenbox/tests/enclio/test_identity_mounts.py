# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Verify Enclio policy identities and duplicate mount precedence."""


import os
import sys
from dataclasses import asdict, replace
from pathlib import Path

import pytest

from jiuwenbox.enclio import Deployment, Mount, SandboxPolicy
from jiuwenbox.enclio._mounts import build_mounts
from jiuwenbox.enclio._policy import compile_plan, snapshot_deployment
from jiuwenbox.models.policy import BindMount, FilesystemPolicy, ProcessPolicy


def _deployment(tmp_path):
    return Deployment(
        runtime_mounts=(Mount('/usr', '/usr', mode='ro'),),
        python=sys.executable,
        allow_host_network=True,
        backing_root=str(tmp_path / 'backing'),
    )


def _snapshot(deployment):
    import jiuwenbox

    snapshot = snapshot_deployment(deployment, str(Path(jiuwenbox.__file__).parent.parent))
    snapshot['runtime'] = [asdict(row) for row in deployment.runtime_mounts]
    return snapshot


def test_direct_engine_policy_without_process_keeps_service_identity(tmp_path):
    snapshot = _snapshot(_deployment(tmp_path))
    assert compile_plan(SandboxPolicy(), snapshot).identity == (os.getuid(), os.getgid())


@pytest.mark.parametrize('uid,gid', [(65534, 65534), (12345, 23456), (0, 0)])
def test_direct_engine_policy_uses_configured_identity(tmp_path, uid, gid):
    snapshot = _snapshot(_deployment(tmp_path))
    policy = SandboxPolicy(process=ProcessPolicy(run_as_user=str(uid), run_as_group=str(gid)))
    plan = compile_plan(policy, snapshot)
    mounts = build_mounts(snapshot, asdict(plan))
    assert plan.identity == (mounts.uid, mounts.gid) == (uid, gid)
    assert (snapshot['uid'], snapshot['gid']) == (os.getuid(), os.getgid())


def test_duplicate_removal_preserves_last_override_and_nested_rw(tmp_path):
    first, second = tmp_path / 'first', tmp_path / 'second'
    first.mkdir()
    second.mkdir()
    rows = [
        BindMount(host_path=str(first), sandbox_path='/project', mode='ro'),
        BindMount(host_path=str(second), sandbox_path='/project', mode='ro'),
        BindMount(host_path=str(first), sandbox_path='/project', mode='ro'),
        BindMount(host_path=str(second), sandbox_path='/project/data', mode='rw'),
    ]
    snapshot = _snapshot(_deployment(tmp_path))
    plan = compile_plan(SandboxPolicy(filesystem_policy=FilesystemPolicy(bind_mounts=rows)), snapshot)
    mounts = build_mounts(snapshot, asdict(plan))
    assert [row for row in mounts.ro_binds if row[1] == '/project'] == [
        (str(second), '/project'), (str(first), '/project'),
    ]
    assert (str(second), '/project/data') in mounts.rw_binds


def test_build_mounts_uses_fresh_proc_by_default(tmp_path):
    """Enclio-built sandboxes mount a private procfs, not the host one.

    This drives the real conversion chain (SandboxPolicy -> compile_plan ->
    build_mounts -> to_args) and checks the final bwrap arguments, so a lost
    bind_proc decision between steps cannot pass.
    """
    snapshot = _snapshot(_deployment(tmp_path))
    plan = compile_plan(SandboxPolicy(), snapshot)
    mounts = build_mounts(snapshot, asdict(plan))

    assert snapshot['allow_host_proc'] is False
    assert mounts.unshare_user is True
    assert mounts.bind_proc is False
    args = mounts.to_args()
    assert '--proc' in args
    proc_binds = [
        i for i, arg in enumerate(args)
        if arg == '--bind' and args[i + 1:i + 3] == ['/proc', '/proc']
    ]
    assert not proc_binds, f'unexpected --bind /proc /proc in {args!r}'


def test_allow_host_proc_must_be_bool(tmp_path):
    deployment = replace(_deployment(tmp_path), allow_host_proc=1)
    with pytest.raises(ValueError, match='invalid_deployment_budget'):
        _snapshot(deployment)


def test_build_mounts_can_opt_into_host_proc(tmp_path):
    """Restricted containers may explicitly reuse the container procfs."""
    deployment = replace(_deployment(tmp_path), allow_host_proc=True)
    snapshot = _snapshot(deployment)
    plan = compile_plan(SandboxPolicy(), snapshot)
    mounts = build_mounts(snapshot, asdict(plan))

    assert snapshot['allow_host_proc'] is True
    assert mounts.unshare_user is True
    assert mounts.bind_proc is True
    args = mounts.to_args()
    proc_binds = [
        i for i, arg in enumerate(args)
        if arg == '--bind' and args[i + 1:i + 3] == ['/proc', '/proc']
    ]
    assert proc_binds, f'no --bind /proc /proc in {args!r}'
    assert '--proc' not in args
