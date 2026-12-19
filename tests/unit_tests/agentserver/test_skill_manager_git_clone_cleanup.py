from __future__ import annotations

import asyncio

import pytest

from jiuwenswarm.server.runtime.skill import skill_manager as skill_manager_module
from jiuwenswarm.server.runtime.skill.skill_manager import SkillManager


class _FakeGitProc:
    """可控的 git 子进程桩：记录 kill/wait，并按需挂起 communicate。"""

    def __init__(self, *, returncode: int = 0, hang: bool = False):
        self.returncode = returncode
        self.hang = hang
        self.killed = False
        self.waited = False
        self._started = asyncio.Event()

    async def communicate(self):
        self._started.set()
        if self.hang:
            await asyncio.sleep(60)
        return b"", b"fatal: fake failure"

    def kill(self):
        self.killed = True
        self.returncode = -9

    async def wait(self):
        self.waited = True
        return self.returncode

    async def wait_started(self):
        await self._started.wait()


def _install_fake_git(monkeypatch, proc: _FakeGitProc, dest):
    """让 git clone 启动后先在 dest 留下半成品，模拟真实 clone 被中断。"""

    async def fake_create_subprocess_exec(*args, **kwargs):
        git_dir = dest / ".git"
        git_dir.mkdir(parents=True, exist_ok=True)
        (git_dir / "HEAD").write_text("", encoding="utf-8")
        return proc

    monkeypatch.setattr(
        skill_manager_module.asyncio,
        "create_subprocess_exec",
        fake_create_subprocess_exec,
    )


def _make_manager(tmp_path) -> SkillManager:
    return SkillManager(workspace_dir=str(tmp_path / "workspace"))


async def test_git_clone_timeout_discards_partial_dest(monkeypatch, tmp_path):
    manager = _make_manager(tmp_path)
    dest = tmp_path / "marketplace" / "repo"
    proc = _FakeGitProc(hang=True)
    _install_fake_git(monkeypatch, proc, dest)
    monkeypatch.setattr(skill_manager_module, "_SKILL_GIT_TIMEOUT", 0.05)

    assert await manager._git_clone("https://example.com/repo.git", dest) is None
    assert proc.killed is True
    assert proc.waited is True
    assert not dest.exists()


async def test_git_clone_cancel_discards_partial_dest(monkeypatch, tmp_path):
    manager = _make_manager(tmp_path)
    dest = tmp_path / "marketplace" / "repo"
    proc = _FakeGitProc(hang=True)
    _install_fake_git(monkeypatch, proc, dest)
    monkeypatch.setattr(skill_manager_module, "_SKILL_GIT_TIMEOUT", 30)

    task = asyncio.create_task(manager._git_clone("https://example.com/repo.git", dest))
    await proc.wait_started()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert proc.killed is True
    assert proc.waited is True
    assert not dest.exists()


async def test_git_clone_nonzero_exit_discards_partial_dest(monkeypatch, tmp_path):
    manager = _make_manager(tmp_path)
    dest = tmp_path / "marketplace" / "repo"
    proc = _FakeGitProc(returncode=128)
    _install_fake_git(monkeypatch, proc, dest)

    assert await manager._git_clone("https://example.com/repo.git", dest) is None
    assert not dest.exists()


async def test_git_clone_success_keeps_dest(monkeypatch, tmp_path):
    manager = _make_manager(tmp_path)
    dest = tmp_path / "marketplace" / "repo"
    proc = _FakeGitProc(returncode=0)
    _install_fake_git(monkeypatch, proc, dest)

    async def fake_get_commit(path):
        return "deadbeef"

    monkeypatch.setattr(manager, "_git_get_commit", fake_get_commit)

    assert await manager._git_clone("https://example.com/repo.git", dest) == "deadbeef"
    assert dest.exists()


async def test_git_clone_failure_keeps_preexisting_dest(monkeypatch, tmp_path):
    manager = _make_manager(tmp_path)
    dest = tmp_path / "marketplace" / "repo"
    dest.mkdir(parents=True)
    (dest / "keep.txt").write_text("existing", encoding="utf-8")
    proc = _FakeGitProc(returncode=128)
    _install_fake_git(monkeypatch, proc, dest)

    assert await manager._git_clone("https://example.com/repo.git", dest) is None
    assert (dest / "keep.txt").read_text(encoding="utf-8") == "existing"
