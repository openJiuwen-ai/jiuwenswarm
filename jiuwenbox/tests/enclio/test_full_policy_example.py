# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Executable integration example with every SandboxPolicy member supplied.

Requires a Linux service account, Bubblewrap, public HTTPS access,
and permission to initialize resource controls. No LiteRuntime is needed.
"""

import asyncio
import base64
import json
import os
import sys
from pathlib import Path

import pytest

from jiuwenbox.enclio import (
    CommandRequest, Deployment, Endpoint, LiteSandboxEngine, Mount, Network, SandboxPolicy,
)
from jiuwenbox.models.policy import (
    ArchitectureSyscallPolicy, BindMount, BindRootEntries, CgroupPolicy, DeviceMount,
    DirectoryMount, FileMount, FilesystemPolicy, ProcessPolicy, SyscallPolicy,
)


pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.skipif(
        os.environ.get("JIUWENBOX_LITE_E2E") != "1",
        reason="requires a Linux deployment",
    ),
    pytest.mark.skipif(
        os.environ.get("JIUWENBOX_LITE_PUBLIC") != "1",
        reason="requires public HTTPS access to example.com:443",
    ),
    pytest.mark.skipif(
        os.environ.get("JIUWENBOX_LITE_RESOURCE_TESTS") != "1",
        reason="requires writable resource controls",
    ),
]


# This is the actual tool program executed inside the sandbox.
TOOL_PROGRAM = """
import ctypes
import errno
import json
import os
from pathlib import Path
import platform
import stat
import sys
import urllib.request

assert Path.cwd() == Path('/workspace')
assert os.environ['HOME'] == '/home/agent'
assert os.environ['APP_MODE'] == 'request'
assert Path('/inputs/instructions.txt').read_text() == 'approved input'
assert json.loads(Path('/assets/options.json').read_text()) == {'enabled': True}
assert stat.S_IMODE(Path('/cache').stat().st_mode) == 0o700
assert stat.S_IMODE(Path('/state/settings.json').stat().st_mode) == 0o600
with open('/dev/example-zero', 'rb') as stream:
    assert stream.read(8) == bytes(8)

libc = ctypes.CDLL(None, use_errno=True)
getppid_nr = 173 if platform.machine() == 'aarch64' else 110
assert libc.syscall(getppid_nr) == -1 and ctypes.get_errno() == errno.EPERM

# urllib uses the engine-injected HTTPS proxy; the TLS certificate is verified.
with urllib.request.urlopen('https://example.com/', timeout=10) as response:
    assert response.status == 200
    page = response.read(65536)
assert b'example domain' in page.lower()

message = sys.stdin.buffer.read().decode()
Path('result.txt').write_text(message)
Path('/cache/last-request').write_text(os.environ['REQUEST_ID'])
Path('/state/settings.json').write_text(json.dumps({'last_request': os.environ['REQUEST_ID']}))
Path.home().joinpath('ready').write_text('ok')
print(json.dumps({
    'message': message,
    'request_id': os.environ['REQUEST_ID'],
    'app_mode': os.environ['APP_MODE'],
    'cwd': str(Path.cwd()),
    'home': str(Path.home()),
    'https_ok': True,
}, sort_keys=True))
"""


async def test_run_with_all_sandbox_policy_members(tmp_path: Path) -> None:
    """Show deployment -> complete policy -> command -> run -> persisted result."""
    # Prepare caller-owned data. Production callers supply authorized real paths.
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    instructions = tmp_path / "instructions.txt"
    instructions.write_text("approved input")
    assets = tmp_path / "assets"
    assets.mkdir()
    (assets / "options.json").write_text('{"enabled": true}')
    backing_root = tmp_path / "backing"

    # Deployment is trusted service configuration; reuse the engine across calls.
    deployment = Deployment(
        runtime_mounts=(
            Mount(source="/usr", target="/usr", kind="directory", mode="ro"),
            Mount(source="/etc/ssl/certs", target="/etc/ssl/certs", kind="directory", mode="ro"),
        ),
        python=sys.executable,
        bwrap=os.environ.get("JIUWENBOX_LITE_BWRAP", "/usr/bin/bwrap"),
        sandbox_python="/usr/bin/python3",
        service_uid=os.getuid(),
        service_gid=os.getgid(),
        backing_root=str(backing_root),
    )
    engine = LiteSandboxEngine(deployment)

    # All SandboxPolicy members are explicit; none come from a policy fixture.
    policy = SandboxPolicy(
        mounts=(
            Mount(source=str(workspace), target="/workspace", kind="directory", mode="rw"),
        ),
        default_cwd="/workspace",
        network=Network(
            mode="isolated",
            endpoints=(Endpoint(kind="dns", address="example.com", port=443),),
        ),
        syscall=SyscallPolicy(
            arm64=ArchitectureSyscallPolicy(blocked=["getppid", "unshare", "setns", "mount", "umount2"]),
            x86_64=ArchitectureSyscallPolicy(blocked=["getppid", "unshare", "setns", "mount", "umount2"]),
        ),
        limits=CgroupPolicy(
            memory_max=256 * 1024 * 1024,
            cpu_max=(100_000, 100_000),
            pids_max=64,
        ),
        # Currently caller metadata, not an engine-enforced version or cache key.
        version="example-all-members-v1",
        filesystem_policy=FilesystemPolicy(
            directories=[
                DirectoryMount(path="/cache", permissions="0700"),
                DirectoryMount(path="/home/agent", permissions="0700"),
            ],
            files=[FileMount(path="/state/settings.json", permissions="0600")],
            read_only=["/usr", "/inputs", "/assets"],
            read_write=["/workspace", "/tmp", "/cache", "/home/agent", "/state/settings.json"],
            bind_mounts=[
                BindMount(host_path=str(instructions), sandbox_path="/inputs/instructions.txt", mode="ro"),
            ],
            bind_root_entries=[
                BindRootEntries(host_root=str(assets), sandbox_path="/assets", mode="ro"),
            ],
            device=[DeviceMount(host_path="/dev/zero", sandbox_path="/dev/example-zero")],
        ),
        environment={"HOME": "/home/agent", "APP_MODE": "policy"},
        process=ProcessPolicy(run_as_user=str(os.getuid()), run_as_group=str(os.getgid())),
    )

    # CommandRequest contains only this invocation's command, input and overrides.
    command = CommandRequest(
        argv=("/usr/bin/python3", "-c", TOOL_PROGRAM),
        cwd=None,  # Inherit policy.default_cwd; set a sandbox path to override it.
        env={"APP_MODE": "request", "REQUEST_ID": "request-001"},
        stdin=b"hello from Enclio",
        timeout_seconds=30,
    )
    cancel = asyncio.Event()  # A caller may set this event to cancel the invocation.

    result = await engine.run(policy, command, cancel=cancel)

    assert result.status == "exited", result
    assert result.exit_code == 0, (result, result.stderr.decode(errors="replace"))
    assert result.command_started is True, result
    assert result.cleanup_complete is True, result
    assert result.stderr == b"", result
    assert json.loads(result.stdout) == {
        "message": "hello from Enclio",
        "request_id": "request-001",
        "app_mode": "request",
        "cwd": "/workspace",
        "home": "/home/agent",
        "https_ok": True,
    }
    assert (workspace / "result.txt").read_text() == "hello from Enclio"
    assert instructions.read_text() == "approved input"

    # Inspect backing independently after run() confirms sandbox cleanup.
    def backing_name(path: str) -> str:
        return base64.urlsafe_b64encode(path.encode()).decode().rstrip("=")

    cache = backing_root / "directories" / backing_name("/cache")
    home = backing_root / "directories" / backing_name("/home/agent")
    settings = backing_root / "files" / backing_name("/state/settings.json")
    assert (cache / "last-request").read_text() == "request-001"
    assert (home / "ready").read_text() == "ok"
    assert json.loads(settings.read_text()) == {"last_request": "request-001"}
    assert not (Path("/sys/fs/cgroup/jiuwenbox") / result.run_id).exists()
