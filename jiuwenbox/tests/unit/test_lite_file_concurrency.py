# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Concurrency and publication semantics of the Lite file API."""

import asyncio
import base64
import os
import stat
import subprocess
import sys
from unittest.mock import AsyncMock

import pytest

from jiuwenbox.enclio import Deployment, Mount, RunResult, SandboxPolicy
from jiuwenbox.server.runtime.base import RuntimeExecRequest
from jiuwenbox.server.runtime.lite import LiteRuntime, _LiteState, _WRITE_FILE_SCRIPT


@pytest.fixture
def runtime(tmp_path):
    """Hold each engine call until the test explicitly releases it."""
    entered = asyncio.Queue()

    async def run(policy, command, *, cancel):
        release = asyncio.Event()
        entered.put_nowait((command, release))
        await asyncio.wait_for(release.wait(), 5)
        return RunResult("test", "exited", exit_code=0, stdout=base64.b64encode(b"ok"))

    engine = AsyncMock()
    engine.run.side_effect = run
    rt = LiteRuntime(Deployment(backing_root=str(tmp_path)), engine=engine)
    for sid in ("one", "two"):
        rt._states[sid] = _LiteState()
        rt._policies[sid] = SandboxPolicy(mounts=(Mount(str(tmp_path / sid), "/workspace"),))
    return rt, entered


async def _next(entered):
    return await asyncio.wait_for(entered.get(), 2)


@pytest.mark.asyncio
async def test_shared_readers_and_queued_writer_order(runtime):
    rt, entered = runtime
    path = "/workspace/a"
    readers = [asyncio.create_task(rt.read_file("one", path)) for _ in range(2)]
    first, second = await _next(entered), await _next(entered)
    writer = asyncio.create_task(rt.write_file("one", "/workspace/./a", b"new"))
    later = asyncio.create_task(rt.read_file("one", path))
    await asyncio.sleep(0)
    assert entered.empty()
    first[1].set()
    await readers[0]
    assert entered.empty()
    second[1].set()
    command, release = await _next(entered)
    assert command.stdin == b"new" and entered.empty()
    release.set()
    command, release = await _next(entered)
    assert "lite-read" in command.argv
    release.set()
    assert all(result.ok for result in await asyncio.gather(*readers, writer, later))
    assert not rt._states["one"].files


@pytest.mark.asyncio
async def test_writer_only_blocks_the_same_sandbox_path(runtime):
    rt, entered = runtime
    path = "/workspace/a"
    first = asyncio.create_task(rt.write_file("one", path, b"first"))
    _, release = await _next(entered)
    second = asyncio.create_task(rt.write_file("one", path, b"second"))
    others = [
        asyncio.create_task(rt.write_file("two", path, b"other sandbox")),
        asyncio.create_task(rt.write_file("one", "/workspace/b", b"other file")),
        asyncio.create_task(rt.exec("one", RuntimeExecRequest(command=["pwd"]))),
    ]
    calls = [await _next(entered) for _ in others]
    assert {cmd.stdin for cmd, _ in calls} == {b"other sandbox", b"other file", b""}
    for _, done in calls:
        done.set()
    await asyncio.gather(*others)
    assert entered.empty()
    release.set()
    command, done = await _next(entered)
    assert command.stdin == b"second"
    done.set()
    assert (await first).ok and (await second).ok


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["stop", "cleanup"])
async def test_close_wakes_file_waiters_without_running_them(runtime, action):
    rt, entered = runtime
    path = "/workspace/busy"
    state = rt._states["one"]
    writer = asyncio.create_task(rt.write_file("one", path, b"busy"))
    _, release = await _next(entered)
    reader = asyncio.create_task(rt.read_file("one", path))
    queued = asyncio.create_task(rt.write_file("one", path, b"queued"))
    await asyncio.sleep(0)
    assert state.inflight == 3 and entered.empty()
    closing = asyncio.create_task(getattr(rt, action)("one"))
    results = await asyncio.wait_for(asyncio.gather(reader, queued), 2)
    assert all(result.error == "sandbox_state" for result in results)
    assert entered.empty() and state.inflight == 1
    release.set()
    await asyncio.gather(writer, closing)
    assert not state.files and not state.active


@pytest.mark.asyncio
async def test_cancel_waiter_and_holder_releases_next_writer(runtime):
    rt, entered = runtime
    path = "/workspace/a"
    holder = asyncio.create_task(rt.write_file("one", path, b"first"))
    await _next(entered)
    waiting = asyncio.create_task(rt.read_file("one", path))
    last = asyncio.create_task(rt.write_file("one", path, b"last"))
    await asyncio.sleep(0)
    waiting.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiting
    assert entered.empty()
    holder.cancel()
    with pytest.raises(asyncio.CancelledError):
        await holder
    command, release = await _next(entered)
    assert command.stdin == b"last"
    release.set()
    assert (await last).ok
    assert not rt._states["one"].files and not rt._states["one"].active


def _write(path, data, *, size=None, mode="", parents="1"):
    return subprocess.run(
        [sys.executable, "-I", "-S", "-c", _WRITE_FILE_SCRIPT, "lite-write",
         str(path), parents, mode, str(len(data) if size is None else size)],
        input=data, capture_output=True, timeout=5, check=False,
    )


def test_atomic_write_preserves_old_version_and_mode(tmp_path):
    path = tmp_path / "new dir" / "a file"
    assert _write(path, b"x", parents="0").returncode != 0
    assert _write(path, b"original", mode="640").returncode == 0
    with path.open("rb") as previous:
        assert _write(path, b"new\x00data").returncode == 0
        assert previous.read() == b"original"
    assert path.read_bytes() == b"new\x00data"
    assert stat.S_IMODE(path.stat().st_mode) == 0o640
    assert _write(path, b"", mode="600").returncode == 0
    assert path.read_bytes() == b""
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_short_upload_keeps_previous_file_and_removes_temp(tmp_path):
    path = tmp_path / "target"
    path.write_bytes(b"previous")
    assert _write(path, b"short", size=100).returncode != 0
    assert _write(path, b"new", mode="4755").returncode != 0
    assert path.read_bytes() == b"previous"
    assert list(tmp_path.iterdir()) == [path]


def test_atomic_write_rejects_links_and_directories(tmp_path):
    path = tmp_path / "target"
    path.write_bytes(b"previous")
    link = tmp_path / "alias"
    link.symlink_to(path)
    assert _write(link, b"new").returncode != 0
    assert link.is_symlink()
    link.unlink()
    os.link(path, link)
    assert _write(path, b"new").returncode != 0
    assert _write(tmp_path, b"new").returncode == 45
    assert path.read_bytes() == link.read_bytes() == b"previous"


def test_partial_input_does_not_publish_until_complete(tmp_path):
    path = tmp_path / "shared"
    path.write_bytes(b"old")
    prefix = b"A" * (2 * 1024 * 1024)
    argv = [
        sys.executable, "-I", "-S", "-c", _WRITE_FILE_SCRIPT, "lite-write",
        str(path), "0", "", str(len(prefix) + 1),
    ]
    with subprocess.Popen(argv, stdin=subprocess.PIPE, stderr=subprocess.PIPE) as writer:
        try:
            writer.stdin.write(prefix)
            writer.stdin.flush()
            assert path.read_bytes() == b"old"
            _, error = writer.communicate(b"Z", timeout=10)
            assert writer.returncode == 0, error
        finally:
            if writer.poll() is None:
                writer.kill()
    assert path.read_bytes() == prefix + b"Z"
    assert list(tmp_path.iterdir()) == [path]
