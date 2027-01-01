# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Approved input, filesystem, syscall and byte-stream boundary scenarios."""

import asyncio
import json
import os
import signal
from dataclasses import replace
from pathlib import Path

import pytest

from jiuwenbox.enclio import CommandRequest, Endpoint, LiteSandboxEngine, Mount, Network
from jiuwenbox.models.policy import FilesystemPolicy, SyscallPolicy

pytestmark = pytest.mark.asyncio


def command(source, *arguments, **options):
    return CommandRequest(("/usr/bin/python3", "-c", source, *arguments), **options)


def successful(result):
    assert (result.status, result.exit_code, result.command_started, result.cleanup_complete) == (
        "exited", 0, True, True,
    ), result


def assert_output_boundary(result, budget, size, stream):
    expected = b"x" * min(budget, size)
    assert result.stdout == (expected if stream == 1 else b""), result
    assert result.stderr == (expected if stream == 2 else b""), result
    assert result.cleanup_complete, result
    if size <= budget:
        successful(result)
        assert result.term_signal is None and result.limit_reason is None, result
    else:
        assert (result.status, result.limit_reason) == ("resource_limit", "output"), result


@pytest.mark.parametrize("code", [0, 1, 124, 125, 126, 137])
async def test_explicit_exit_is_not_a_signal(vm_engine, vm_policy, code):
    result = await vm_engine.run(
        vm_policy, command("import sys; print('setup_error'); sys.exit(int(sys.argv[1]))", str(code)),
    )
    assert (result.status, result.exit_code, result.term_signal, result.stdout, result.cleanup_complete) == (
        "exited", code, None, b"setup_error\n", True,
    ), result


@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGKILL, signal.SIGSEGV])
async def test_target_signal_and_core_disabled(vm_engine, vm_policy, sig, tmp_path):
    result = await vm_engine.run(vm_policy, command(
        "import os,resource,signal,sys; assert resource.getrlimit(resource.RLIMIT_CORE)==(0,0); "
        "os.kill(os.getpid(),int(sys.argv[1]))", str(sig),
    ))
    assert (result.status, result.term_signal, result.limit_reason, result.cleanup_complete) == (
        "signalled", sig, None, True,
    ), result
    assert not list(tmp_path.glob("core*"))


@pytest.mark.parametrize("size", [0, 31, 32, 33])
async def test_stdin_budget_and_binary_bytes(vm_deployment, vm_policy, size):
    engine = LiteSandboxEngine(replace(vm_deployment, max_input_bytes=32))
    data = (b"\x00\xff" * 17)[:size]
    result = await engine.run(
        vm_policy, command("import sys; sys.stdout.buffer.write(sys.stdin.buffer.read())", stdin=data),
    )
    if size > 32:
        assert (result.status, result.command_started) == ("invalid_request", False), result
    else:
        successful(result)
        assert result.stdout == data


@pytest.mark.parametrize("budget,size,stream", [
    (32, 31, 1), (32, 32, 2), (32, 33, 1), (32, 33, 2), (0, 0, 1), (0, 1, 2),
])
async def test_exact_output_boundary(vm_deployment, vm_policy, budget, size, stream):
    engine = LiteSandboxEngine(replace(vm_deployment, max_output_bytes=budget))
    result = await engine.run(vm_policy, command(
        "import os,sys; os.write(int(sys.argv[1]),b'x'*int(sys.argv[2]))", str(stream), str(size),
    ))
    assert_output_boundary(result, budget, size, stream)


@pytest.mark.parametrize("kind", ["file", "directory"])
@pytest.mark.parametrize("mode", ["ro", "rw"])
async def test_mount_mutations_and_host_state(vm_engine, vm_policy, tmp_path, kind, mode):
    source = tmp_path / "source"
    if kind == "directory":
        source.mkdir()
        target = source / "data"
    else:
        target = source
    target.write_text("original")
    policy = replace(vm_policy, mounts=(*vm_policy.mounts, Mount(str(source), "/data", kind, mode)))
    path = "/data/data" if kind == "directory" else "/data"
    result = await vm_engine.run(policy, command("""
import errno, pathlib, sys
p=pathlib.Path(sys.argv[1]); assert p.read_text()=='original'
print('READY',flush=True)
try:
    p.write_text('changed')
except OSError as exc:
    assert sys.argv[2]=='ro' and exc.errno==errno.EROFS, exc
else:
    assert sys.argv[2]=='rw'
""", path, mode))
    successful(result)
    assert target.read_text() == ("changed" if mode == "rw" else "original")


async def test_unmounted_host_sentinel_and_symlink(vm_engine, vm_policy, tmp_path):
    sentinel = tmp_path.parent / (tmp_path.name + "-host-only")
    sentinel.write_text("private")
    (tmp_path / "link").symlink_to(sentinel)
    try:
        result = await vm_engine.run(vm_policy, command(
            "import os,sys; print('READY',flush=True); assert not os.path.exists(sys.argv[1]); "
            "assert not os.path.exists('/work/link')", str(sentinel),
        ))
        successful(result)
        assert sentinel.read_text() == "private"
    finally:
        sentinel.unlink()


@pytest.mark.parametrize("cwd,expected", [
    ("relative", "invalid_request"), ("/missing-directory", "setup_error"), ("/work", "exited"),
])
async def test_cwd_boundaries(vm_engine, vm_policy, cwd, expected):
    result = await vm_engine.run(vm_policy, command("import os; print(os.getcwd())", cwd=cwd))
    assert result.status == expected and result.cleanup_complete, result
    if expected != "exited":
        assert result.command_started is False, result


@pytest.mark.parametrize("persistent", [False, True])
async def test_tmp_lifetime(vm_engine, vm_policy, tmp_path, persistent):
    policy = vm_policy
    if persistent:
        storage = tmp_path / "tmp-storage"
        storage.mkdir()
        policy = replace(policy, mounts=(*policy.mounts, Mount(str(storage), "/tmp")))
    first = await vm_engine.run(policy, command("from pathlib import Path; Path('/tmp/one-run').write_text('x')"))
    successful(first)
    second = await vm_engine.run(policy, command("from pathlib import Path; print(Path('/tmp/one-run').exists())"))
    successful(second)
    assert second.stdout == (b"True\n" if persistent else b"False\n")


@pytest.mark.parametrize("variant", ["empty", "native", "other", "duplicates", "child"])
async def test_native_syscall_blacklist(vm_engine, vm_policy, variant):
    import platform

    native = "arm64" if platform.machine() == "aarch64" else "x86_64"
    other = "x86_64" if native == "arm64" else "arm64"
    entries = {} if variant == "empty" else {other if variant == "other" else native: {
        "blocked": ["getppid", "getppid"] if variant == "duplicates" else ["getppid"],
    }}
    policy = replace(vm_policy, syscall=SyscallPolicy.model_validate(entries))
    source = """
import ctypes,errno,os,platform,sys
if sys.argv[2]=='child':
    pid=os.fork()
    if pid: os._exit(os.waitstatus_to_exitcode(os.waitpid(pid,0)[1]))
lib=ctypes.CDLL(None,use_errno=True)
print('READY',flush=True)
nr=173 if platform.machine()=='aarch64' else 110
value=lib.syscall(nr)
if sys.argv[1]=='blocked': assert value==-1 and ctypes.get_errno()==errno.EPERM
else: assert value>0
"""
    expectation = "allowed" if variant in ("empty", "other") else "blocked"
    result = await vm_engine.run(policy, command(source, expectation, variant))
    successful(result)
    assert b"READY" in result.stdout


async def test_clone3_returns_enosys(vm_engine, vm_policy):
    probe = """
import ctypes,errno,json,threading
lib=ctypes.CDLL(None,use_errno=True)
assert lib.syscall(435,0,0)==-1
value=ctypes.get_errno()
print(value,flush=True)
"""
    control = await vm_engine.run(vm_policy, command(probe))
    successful(control)
    if int(control.stdout) not in (14, 22):
        pytest.skip(f"BLOCKED: unfiltered clone3 does not reach kernel argument validation: {control.stdout!r}")
    rules = SyscallPolicy.model_validate({arch: {"blocked": ["clone3"]} for arch in ("arm64", "x86_64")})
    result = await vm_engine.run(replace(vm_policy, syscall=rules), command(
        probe + "assert value==errno.ENOSYS\n"
        "values=[]\nt=threading.Thread(target=lambda: values.append('thread-ok'))\n"
        "t.start(); t.join(); assert values==['thread-ok']\n",
    ))
    successful(result)


async def test_unknown_syscall_and_same_version_policy_changes(vm_engine, vm_policy):
    rules = SyscallPolicy.model_validate({
        arch: {"blocked": ["definitely_not_a_linux_syscall"]} for arch in ("arm64", "x86_64")
    })
    result = await vm_engine.run(replace(vm_policy, syscall=rules, version="same"), command("print('allowed')"))
    successful(result)
    blocked = SyscallPolicy.model_validate({arch: {"blocked": ["getppid"]} for arch in ("arm64", "x86_64")})
    result = await vm_engine.run(replace(vm_policy, syscall=blocked, version="same"), command(
        "import ctypes,errno,platform; lib=ctypes.CDLL(None,use_errno=True); "
        "assert lib.syscall(173 if platform.machine()=='aarch64' else 110)==-1; assert ctypes.get_errno()==errno.EPERM",
    ))
    successful(result)


@pytest.mark.parametrize("change", [
    {"argv": ()}, {"argv": ["/bin/true"]}, {"argv": ("/bin/true", "a\x00b")},
    {"env": {"HTTP_PROXY": "x"}}, {"env": {"ENCLIO_SECRET": "x"}},
    {"env": {"JIUWENBOX_SECRET": "x"}}, {"env": {"a-b": "x"}},
    {"timeout_seconds": 0}, {"timeout_seconds": float("nan")}, {"timeout_seconds": True},
])
async def test_invalid_request_never_executes(vm_engine, vm_policy, tmp_path, change):
    request = command("open('/work/should-not-exist','w').close()")
    result = await vm_engine.run(vm_policy, replace(request, **change))
    assert (result.status, result.command_started, result.cleanup_complete) == ("invalid_request", False, True), result
    assert not (tmp_path / "should-not-exist").exists()


@pytest.mark.parametrize("mode,endpoints", [
    ("host", ()), ("none", (Endpoint("dns", "example.com", 443),)),
    ("host", (Endpoint("dns", "example.com", 443),)), ("isolated", ()), ("invalid", ()),
])
async def test_network_configuration_combinations(vm_engine, vm_policy, mode, endpoints):
    result = await vm_engine.run(replace(vm_policy, network=Network(mode, endpoints)), command("print('wrong')"))
    assert (result.status, result.command_started) == ("invalid_policy", False), result


@pytest.mark.parametrize("mode", ["none", "host"])
async def test_network_namespace_and_no_proxy(vm_deployment, vm_policy, mode):
    engine = LiteSandboxEngine(replace(vm_deployment, allow_host_network=True))
    result = await engine.run(replace(vm_policy, network=Network(mode)), command(
        "import json,os,socket; s=socket.socket(); s.bind(('127.0.0.1',0)); s.listen(); "
        "c=socket.create_connection(s.getsockname()); a,_=s.accept(); a.close(); c.close(); s.close(); "
        "print(json.dumps([os.readlink('/proc/self/ns/net'),"
        "{k:v for k,v in os.environ.items() if 'proxy' in k.lower()}]))",
    ))
    successful(result)
    namespace, proxy = json.loads(result.stdout)
    assert (namespace == os.readlink("/proc/self/ns/net")) == (mode == "host")
    assert proxy == {}


async def test_private_procfs_hides_host_processes(vm_engine, vm_policy):
    host_pid = str(os.getpid())
    result = await vm_engine.run(vm_policy, command("""
import os, sys
pids = [name for name in os.listdir('/proc') if name.isdigit()]
assert sys.argv[1] not in pids, (sys.argv[1], pids)
assert str(os.getpid()) in pids
print('private-procfs')
""", host_pid))
    successful(result)
    assert result.stdout == b'private-procfs\n'


async def test_backing_requires_root_and_reserved_target(vm_engine, vm_policy):
    for filesystem in (FilesystemPolicy(directories=["/data"]), FilesystemPolicy(read_write=["/jiuwenbox/x"])):
        result = await vm_engine.run(replace(vm_policy, filesystem_policy=filesystem), command("print('wrong')"))
        assert (result.status, result.command_started) == ("invalid_policy", False), result
