# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""JW-87: profile 迁移兼容链在无软链权限时使用 Windows 目录联接（junction）。"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from jiuwenswarm.common import paths


@pytest.mark.skipif(os.name != "nt", reason="junction creation is Windows-only")
def test_junction_link_serves_legacy_path(tmp_path: Path) -> None:
    profile_agent = tmp_path / "profile" / "agent"
    profile_agent.mkdir(parents=True)
    (profile_agent / "marker.txt").write_text("ok", encoding="utf-8")
    link = tmp_path / "agent"

    paths._ensure_compat_dir_link(link, Path("profile") / "agent")

    assert paths._is_migration_link(link)
    assert link.resolve() == profile_agent.resolve()
    assert (link / "marker.txt").read_text(encoding="utf-8") == "ok"


@pytest.mark.skipif(os.name != "nt", reason="junction creation is Windows-only")
def test_junction_link_is_idempotent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    profile_agent = tmp_path / "profile" / "agent"
    profile_agent.mkdir(parents=True)
    link = tmp_path / "agent"

    paths._ensure_compat_dir_link(link, Path("profile") / "agent")
    assert paths._is_migration_link(link)

    # 第二次启动：已指向目标时不应重建，即使建链能力暂时不可用。
    def _fail(*_args, **_kwargs):
        raise AssertionError("CreateJunction must not be called for an up-to-date link")

    monkeypatch.setattr(paths._winapi, "CreateJunction", _fail)
    paths._ensure_compat_dir_link(link, Path("profile") / "agent")

    assert paths._is_migration_link(link)
    assert link.resolve() == profile_agent.resolve()


@pytest.mark.skipif(os.name != "nt", reason="junction creation is Windows-only")
def test_junction_creation_handles_special_chars_in_data_root(tmp_path: Path) -> None:
    # 数据根可能含 '&'/空格；junction 直接走 API，不经过命令行解析。
    weird_root = tmp_path / "user & data root"
    profile_agent = weird_root / "profile" / "agent"
    profile_agent.mkdir(parents=True)
    (profile_agent / "marker.txt").write_text("ok", encoding="utf-8")
    link = weird_root / "agent"

    paths._ensure_compat_dir_link(link, Path("profile") / "agent")

    assert paths._is_migration_link(link)
    assert link.resolve() == profile_agent.resolve()
    assert (link / "marker.txt").read_text(encoding="utf-8") == "ok"


@pytest.mark.skipif(os.name != "nt", reason="junction creation is Windows-only")
def test_junction_pointing_elsewhere_is_replaced(tmp_path: Path) -> None:
    old_target = tmp_path / "old"
    old_target.mkdir()
    new_target = tmp_path / "profile" / "agent"
    new_target.mkdir(parents=True)
    link = tmp_path / "agent"
    paths._ensure_compat_dir_link(link, Path("old"))
    assert link.resolve() == old_target.resolve()

    paths._ensure_compat_dir_link(link, Path("profile") / "agent")

    assert paths._is_migration_link(link)
    assert link.resolve() == new_target.resolve()


@pytest.mark.skipif(os.name != "nt", reason="junction creation is Windows-only")
def test_junction_creation_failure_raises(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    profile_agent = tmp_path / "profile" / "agent"
    profile_agent.mkdir(parents=True)
    link = tmp_path / "agent"

    def _fail(*_args, **_kwargs):
        raise OSError("junction creation denied")

    monkeypatch.setattr(paths._winapi, "CreateJunction", _fail)
    with pytest.raises(paths.WorkspaceMigrationError):
        paths._ensure_compat_dir_link(link, Path("profile") / "agent")
    assert not link.exists()


def test_real_path_is_never_overwritten(tmp_path: Path) -> None:
    link = tmp_path / "agent"
    link.mkdir()
    (link / "keep.txt").write_text("keep", encoding="utf-8")
    target = tmp_path / "profile" / "agent"
    target.mkdir(parents=True)

    paths._ensure_compat_dir_link(link, Path("profile") / "agent")

    assert not paths._is_migration_link(link)
    assert (link / "keep.txt").read_text(encoding="utf-8") == "keep"


def test_non_directory_target_raises(tmp_path: Path) -> None:
    link = tmp_path / "agent"

    with pytest.raises(paths.WorkspaceMigrationError):
        paths._ensure_compat_dir_link(link, Path("profile") / "missing")
