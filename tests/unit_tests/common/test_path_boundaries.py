# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""项目授权根校验（``resolve_project_dir``）的边界测试。"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from jiuwenswarm.common import path_boundaries
from jiuwenswarm.common.path_boundaries import resolve_project_dir


def _use_fake_home(monkeypatch: pytest.MonkeyPatch, home: Path) -> None:
    """Point every home lookup at *home* and keep managed directories aside."""
    home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(Path, "home", staticmethod(lambda: home))
    monkeypatch.setattr(
        path_boundaries,
        "get_user_workspace_dir",
        lambda: home.parent / "managed-workspace",
    )
    monkeypatch.setattr(
        "jiuwenswarm.common.paths.get_extensions_dir",
        lambda: home.parent / "managed-extensions",
    )


def test_allows_project_inside_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """家目录下的正常项目必须仍可注册。"""
    home = tmp_path / "Users" / "alice"
    project = home / "projects" / "demo"
    project.mkdir(parents=True)
    _use_fake_home(monkeypatch, home)

    assert resolve_project_dir(project) == project.resolve()


def test_rejects_home_directory_itself(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """家目录本身是账号级根，不得注册为项目。"""
    home = tmp_path / "Users" / "alice"
    _use_fake_home(monkeypatch, home)

    with pytest.raises(ValueError):
        resolve_project_dir(home)


def test_rejects_account_container_and_sibling_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """账号容器与其他账号的家目录不得注册为项目。"""
    home = tmp_path / "Users" / "alice"
    sibling = tmp_path / "Users" / "bob"
    sibling.mkdir(parents=True)
    _use_fake_home(monkeypatch, home)

    with pytest.raises(ValueError):
        resolve_project_dir(tmp_path / "Users")
    with pytest.raises(ValueError):
        resolve_project_dir(sibling)


def test_allows_project_outside_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """家目录之外的工作目录不受影响。"""
    home = tmp_path / "Users" / "alice"
    home.mkdir(parents=True)
    project = tmp_path / "work" / "demo"
    project.mkdir(parents=True)
    _use_fake_home(monkeypatch, home)

    assert resolve_project_dir(project) == project.resolve()


def test_rejects_managed_workspace_directory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """受管工作区仍按完整包含关系拒绝。"""
    home = tmp_path / "Users" / "alice"
    _use_fake_home(monkeypatch, home)
    managed = tmp_path / "Users" / "managed-workspace" / "project"
    managed.mkdir(parents=True)

    with pytest.raises(ValueError):
        resolve_project_dir(managed)


@pytest.mark.skipif(os.name != "nt", reason="Windows system directory layout")
def test_rejects_windows_system_directory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _use_fake_home(monkeypatch, tmp_path / "Users" / "alice")
    windows_dir = Path(os.environ.get("SystemRoot", r"C:\Windows"))

    with pytest.raises(ValueError):
        resolve_project_dir(windows_dir)


@pytest.mark.skipif(os.name == "nt", reason="POSIX system directory layout")
def test_rejects_posix_system_directory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _use_fake_home(monkeypatch, tmp_path / "Users" / "alice")

    with pytest.raises(ValueError):
        resolve_project_dir(Path("/etc"))


def test_wide_roots_cover_account_and_application_trees(tmp_path: Path) -> None:
    home = tmp_path / "Users" / "alice"

    roots = path_boundaries._wide_roots(home)

    assert home.parent in roots
    if os.name == "nt":
        assert Path(f"{os.environ.get('SystemDrive', 'C:')}/Users") in roots
    else:
        assert {Path("/home"), Path("/opt"), Path("/srv"), Path("/mnt"), Path("/media")} <= set(roots)


def test_allows_market_app_subdirectory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """应用市场默认安装目录（.jiuwenswarm/profile/apps/<app>）下的子目录可注册为项目。"""
    home = tmp_path / "Users" / "alice"
    workspace = home / ".jiuwenswarm"
    apps_root = workspace / "profile" / "apps"
    app_dir = apps_root / "jump-jump"
    app_dir.mkdir(parents=True)
    monkeypatch.setattr(Path, "home", staticmethod(lambda: home))
    monkeypatch.setattr(path_boundaries, "get_user_workspace_dir", lambda: workspace)
    monkeypatch.setattr(path_boundaries, "get_market_apps_dir", lambda: apps_root)
    monkeypatch.setattr("jiuwenswarm.common.paths.get_extensions_dir", lambda: workspace / "extensions")

    assert resolve_project_dir(app_dir) == app_dir.resolve()


def test_rejects_market_apps_root_itself(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """应用市场安装根目录本身不得注册为项目。"""
    home = tmp_path / "Users" / "alice"
    workspace = home / ".jiuwenswarm"
    apps_root = workspace / "profile" / "apps"
    apps_root.mkdir(parents=True)
    monkeypatch.setattr(Path, "home", staticmethod(lambda: home))
    monkeypatch.setattr(path_boundaries, "get_user_workspace_dir", lambda: workspace)
    monkeypatch.setattr(path_boundaries, "get_market_apps_dir", lambda: apps_root)
    monkeypatch.setattr("jiuwenswarm.common.paths.get_extensions_dir", lambda: workspace / "extensions")

    with pytest.raises(ValueError):
        resolve_project_dir(apps_root)


def test_rejects_sensitive_dir_inside_market_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """应用目录内部的敏感凭证子目录仍不得注册为项目。"""
    home = tmp_path / "Users" / "alice"
    workspace = home / ".jiuwenswarm"
    apps_root = workspace / "profile" / "apps"
    sensitive_dir = apps_root / "jump-jump" / ".ssh"
    sensitive_dir.mkdir(parents=True)
    monkeypatch.setattr(Path, "home", staticmethod(lambda: home))
    monkeypatch.setattr(path_boundaries, "get_user_workspace_dir", lambda: workspace)
    monkeypatch.setattr(path_boundaries, "get_market_apps_dir", lambda: apps_root)
    monkeypatch.setattr("jiuwenswarm.common.paths.get_extensions_dir", lambda: workspace / "extensions")

    with pytest.raises(ValueError):
        resolve_project_dir(sensitive_dir)
