# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""JW-87: profile 迁移兼容链在无软链权限时的降级与告警。"""

from __future__ import annotations

import logging
import os
from pathlib import Path

import pytest

from jiuwenswarm.common import paths


def _denied_symlink(self, target, target_is_directory=False):  # noqa: ANN001, ARG001
    raise PermissionError(1314, "A required privilege is not held by the client.")


@pytest.fixture(autouse=True)
def _reset_warnings():
    paths._COMPAT_LINK_WARNED.clear()
    yield
    paths._COMPAT_LINK_WARNED.clear()


@pytest.mark.skipif(os.name != "nt", reason="junction fallback is Windows-only")
def test_symlink_permission_failure_falls_back_to_junction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    profile_agent = tmp_path / "profile" / "agent"
    profile_agent.mkdir(parents=True)
    (profile_agent / "marker.txt").write_text("ok", encoding="utf-8")
    link = tmp_path / "agent"

    monkeypatch.setattr(Path, "symlink_to", _denied_symlink)
    try:
        paths._ensure_compat_symlink(link, Path("profile") / "agent")

        assert paths._is_migration_link(link)
        assert link.resolve() == profile_agent.resolve()
        assert (link / "marker.txt").read_text(encoding="utf-8") == "ok"
    finally:
        if paths._is_migration_link(link):
            paths._remove_compat_link(link)


@pytest.mark.skipif(os.name != "nt", reason="junction fallback is Windows-only")
def test_junction_link_is_idempotent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    profile_agent = tmp_path / "profile" / "agent"
    profile_agent.mkdir(parents=True)
    link = tmp_path / "agent"

    monkeypatch.setattr(Path, "symlink_to", _denied_symlink)
    try:
        paths._ensure_compat_symlink(link, Path("profile") / "agent")
        assert paths._is_migration_link(link)

        # 第二次启动：既使建链能力仍然不可用，也不应重建/破坏已有 junction。
        monkeypatch.setattr(paths, "_create_windows_junction", lambda *_a, **_k: False)
        paths._ensure_compat_symlink(link, Path("profile") / "agent")

        assert paths._is_migration_link(link)
        assert link.resolve() == profile_agent.resolve()
    finally:
        if paths._is_migration_link(link):
            paths._remove_compat_link(link)


@pytest.mark.skipif(os.name != "nt", reason="junction fallback is Windows-only")
def test_junction_creation_handles_special_chars_in_data_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 数据根可能含 '&'/空格；不能进入 cmd 命令行被当作分隔符
    weird_root = tmp_path / "user & data root"
    profile_agent = weird_root / "profile" / "agent"
    profile_agent.mkdir(parents=True)
    (profile_agent / "marker.txt").write_text("ok", encoding="utf-8")
    link = weird_root / "agent"

    monkeypatch.setattr(Path, "symlink_to", _denied_symlink)
    try:
        paths._ensure_compat_symlink(link, Path("profile") / "agent")
        assert paths._is_migration_link(link)
        assert link.resolve() == profile_agent.resolve()
        assert (link / "marker.txt").read_text(encoding="utf-8") == "ok"
    finally:
        if paths._is_migration_link(link):
            paths._remove_compat_link(link)


@pytest.mark.skipif(os.name != "nt", reason="junction fallback is Windows-only")
def test_junction_pointing_elsewhere_is_replaced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    old_target = tmp_path / "old"
    old_target.mkdir()
    new_target = tmp_path / "profile" / "agent"
    new_target.mkdir(parents=True)
    link = tmp_path / "agent"
    assert paths._create_windows_junction(link, Path("old"))

    monkeypatch.setattr(Path, "symlink_to", _denied_symlink)
    try:
        paths._ensure_compat_symlink(link, Path("profile") / "agent")
        assert link.resolve() == new_target.resolve()
    finally:
        if paths._is_migration_link(link):
            paths._remove_compat_link(link)


def test_remove_compat_link_is_idempotent(tmp_path: Path) -> None:
    # 并发/异常路径下重复删除不应抛 FileNotFoundError
    missing = tmp_path / "agent"
    paths._remove_compat_link(missing)
    paths._remove_compat_link(missing)


def test_real_path_is_never_overwritten_and_warns(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    link = tmp_path / "agent"
    link.mkdir()
    (link / "keep.txt").write_text("keep", encoding="utf-8")

    with caplog.at_level(logging.WARNING, logger=paths.logger.name):
        paths._ensure_compat_symlink(link, Path("profile") / "agent")

    assert not paths._is_migration_link(link)
    assert (link / "keep.txt").read_text(encoding="utf-8") == "keep"
    assert any("real directory/file" in record.getMessage() for record in caplog.records)


def test_link_failure_warns_and_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """符号链接与 junction 都建不出来：告警一次并抛迁移异常（不静默降级）。"""
    target = tmp_path / "profile" / "agent"
    target.mkdir(parents=True)
    link = tmp_path / "agent"

    monkeypatch.setattr(Path, "symlink_to", _denied_symlink)
    monkeypatch.setattr(paths, "_create_windows_junction", lambda *_a, **_k: False)

    with caplog.at_level(logging.WARNING, logger=paths.logger.name):
        with pytest.raises(paths.WorkspaceMigrationError):
            paths._ensure_compat_symlink(link, Path("profile") / "agent")

    assert not link.exists()
    messages = [record.getMessage() for record in caplog.records]
    assert any("could not be created" in message for message in messages)
    assert sum("could not be created" in message for message in messages) == 1

    # 同一进程内重复启动（每次迁移都会再调一遍）不重复刷告警，但仍抛异常。
    with caplog.at_level(logging.WARNING, logger=paths.logger.name):
        with pytest.raises(paths.WorkspaceMigrationError):
            paths._ensure_compat_symlink(link, Path("profile") / "agent")
    assert sum(
        "could not be created" in record.getMessage() for record in caplog.records
    ) == 1


# mklink 相对目标断言依赖 monkeypatch 全局 os.name 后 Path 构造仍可用，
# 仅 Windows 可运行（Linux 上 Path 会按 os.name 派发实例化 WindowsPath 而抛错）。
@pytest.mark.skipif(os.name != "nt", reason="junction fallback is Windows-only")
def test_junction_target_rel_uses_resolved_spelling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """mklink 的相对目标必须按解析后拼写计算（Windows-only，stub subprocess）。

    ``abs_target`` 已被 resolve（真实长路径）；若基准 ``link.parent`` 保留
    8.3 短名/链等未解析拼写，relpath 只做词法归一会算出越界相对路径，
    mklink /J 的目标随之落空。argv 中只允许出现解析后的相对目标。
    """
    profile_agent = tmp_path / "profile" / "agent"
    profile_agent.mkdir(parents=True)
    link = tmp_path / "agent"

    argv_list: list[list[str]] = []
    cwd_list: list[str] = []

    def _fake_run(argv, **kwargs):  # noqa: ANN001, ANN003
        argv_list.append(list(argv))
        cwd_list.append(str(kwargs.get("cwd")))
        # 模拟 mklink /J 落地：junction 目录出现，尾部 link.is_dir() 才为真
        link.mkdir()

        class _Completed:  # noqa: B903
            returncode = 0
            stdout = b""
            stderr = b""

        return _Completed()

    monkeypatch.setattr(paths.subprocess, "run", _fake_run)
    monkeypatch.setattr(paths.os, "name", "nt", raising=False)

    assert paths._create_windows_junction(link, Path("profile") / "agent")
    assert argv_list, "junction creation must invoke mklink once"
    argv = argv_list[0]
    assert argv[argv.index("mklink") + 1] == "/J"
    assert argv[argv.index("mklink") + 2] == link.name
    target_rel = argv[argv.index("mklink") + 3]
    # 相对目标按解析后基准计算：与 link.parent 的解析后目录同层可达
    expected_rel = os.path.relpath(
        profile_agent.resolve(), start=str(link.parent.resolve())
    )
    assert target_rel == expected_rel
    # 命令行不含数据根绝对路径（可能含 & ^ 或空格）
    assert str(tmp_path) not in " ".join(argv)
    # cwd 是 link 父目录的原拼写（Windows 会解析到同一真实目录）
    assert cwd_list == [str(link.parent)]


@pytest.mark.skipif(os.name != "nt", reason="junction fallback is Windows-only")
def test_junction_target_rel_is_confined_under_parent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    r"""相对目标不得越出 link 父目录：解析拼写混用会得到 ..\..\.. 越界值。

    基准用未解析拼写时（回归用例），relpath 会产出 ``..\\..`` 形态；解析后
    基准保证目标始终是 ``profile\\agent`` 这类父目录内相对路径。
    """
    profile_agent = tmp_path / "profile" / "agent"
    profile_agent.mkdir(parents=True)
    link = tmp_path / "agent"

    argv_list: list[list[str]] = []

    def _fake_run(argv, **kwargs):  # noqa: ANN001, ANN003
        argv_list.append(list(argv))
        link.mkdir()

        class _Completed:  # noqa: B903
            returncode = 0
            stdout = b""
            stderr = b""

        return _Completed()

    monkeypatch.setattr(paths.subprocess, "run", _fake_run)
    monkeypatch.setattr(paths.os, "name", "nt", raising=False)

    assert paths._create_windows_junction(link, Path("profile") / "agent")
    target_rel = argv_list[0][argv_list[0].index("mklink") + 3]
    # 解析后基准的 relpath 结果不含 ".."（都在 link 父目录之内）
    assert ".." not in target_rel
    assert target_rel.replace("\\", "/") == "profile/agent"
