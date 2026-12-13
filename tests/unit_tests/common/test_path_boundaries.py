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


def _use_installed_layout(monkeypatch: pytest.MonkeyPatch, home: Path) -> Path:
    """Mirror a real installation: the agent workspace sits inside the data directory.

    Returns the agent workspace, whose ``<work_mode>/`` children hold the projects
    created from a name only.
    """
    data = home / ".jiuwenswarm"
    workspace = data / "profile" / "agent" / "workspace"
    workspace.mkdir(parents=True)
    monkeypatch.setattr(Path, "home", staticmethod(lambda: home))
    monkeypatch.setattr(path_boundaries, "get_user_workspace_dir", lambda: data)
    monkeypatch.setattr(path_boundaries, "get_agent_root_dir", lambda: workspace.parent)
    monkeypatch.setattr(path_boundaries, "get_market_apps_dir", lambda: data / "profile" / "apps")
    monkeypatch.setattr(
        "jiuwenswarm.common.paths.get_extensions_dir",
        lambda: workspace / "extensions",
    )
    return workspace


@pytest.mark.parametrize("work_mode", ["work", "code", "design"])
def test_allows_default_project_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, work_mode: str
) -> None:
    """只输入项目名新建的空白项目落在数据目录内，必须仍可注册。"""
    workspace = _use_installed_layout(monkeypatch, tmp_path / "Users" / "alice")
    project = workspace / work_mode / "demo"
    project.mkdir(parents=True)

    assert resolve_project_dir(project) == project.resolve()


def test_allows_subdirectory_of_default_project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """默认项目内的更深层目录同样可注册为项目。"""
    workspace = _use_installed_layout(monkeypatch, tmp_path / "Users" / "alice")
    project = workspace / "work" / "demo" / "packages" / "api"
    project.mkdir(parents=True)

    assert resolve_project_dir(project) == project.resolve()


def test_rejects_default_project_mode_roots(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """各模式桶根汇聚了全部空白项目，不得整体注册为项目。"""
    workspace = _use_installed_layout(monkeypatch, tmp_path / "Users" / "alice")

    for work_mode in ("work", "code", "design"):
        bucket = workspace / work_mode
        bucket.mkdir()
        with pytest.raises(ValueError):
            resolve_project_dir(bucket)


@pytest.mark.parametrize(
    "relative",
    [
        pytest.param(".jiuwenswarm/profile/agent/workspace", id="agent_workspace"),
        pytest.param(".jiuwenswarm/profile/agent/workspace/memory", id="agent_memory"),
        pytest.param(".jiuwenswarm/profile/agent/workspace/extensions", id="managed_extensions"),
        pytest.param(".jiuwenswarm/profile/agent/sessions", id="session_traces"),
        pytest.param(".jiuwenswarm/config", id="data_config"),
        pytest.param(".jiuwenswarm/auth", id="login_state"),
    ],
)
def test_rejects_other_state_inside_data_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, relative: str
) -> None:
    """豁免只覆盖默认项目目录，数据目录内的其余状态仍整体拒绝。"""
    home = tmp_path / "Users" / "alice"
    _use_installed_layout(monkeypatch, home)
    state = home / relative
    state.mkdir(parents=True, exist_ok=True)

    with pytest.raises(ValueError):
        resolve_project_dir(state)


def test_rejects_symlink_escaping_default_project_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """默认项目桶内的符号链接指向桶外时，按真实目标判定。"""
    workspace = _use_installed_layout(monkeypatch, tmp_path / "Users" / "alice")
    memory = workspace / "memory"
    memory.mkdir()
    link = workspace / "work" / "linked"
    link.parent.mkdir()
    try:
        os.symlink(memory, link, target_is_directory=True)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"symlink unavailable: {exc}")

    with pytest.raises(ValueError):
        resolve_project_dir(link)


def test_rejects_sensitive_dir_inside_default_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """默认项目桶内的敏感凭证目录名仍不得注册为项目。"""
    workspace = _use_installed_layout(monkeypatch, tmp_path / "Users" / "alice")
    sensitive_dir = workspace / "work" / ".ssh"
    sensitive_dir.mkdir(parents=True)

    with pytest.raises(ValueError):
        resolve_project_dir(sensitive_dir)


def _use_root_account_layout(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Mirror a root-account deployment: the data directory sits under ``/root``.

    Returns the agent workspace whose ``<work_mode>/`` children hold the
    projects created from a name only.
    """
    home = tmp_path / "root"
    workspace = _use_installed_layout(monkeypatch, home)
    monkeypatch.setattr(path_boundaries, "_system_protected_roots", lambda: [home])
    return workspace


@pytest.mark.parametrize(
    "relative",
    [
        pytest.param(".jiuwenswarm/profile/agent/workspace/work/demo", id="blank_project"),
        pytest.param(".jiuwenswarm/profile/apps/jump-jump", id="market_app"),
        pytest.param(".jiuwenswarm/profile/agent/workspace/work/demo/packages/api", id="project_subdir"),
    ],
)
def test_allows_managed_roots_under_root_account_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, relative: str
) -> None:
    """root 账号部署（数据目录位于 /root 内）时，受管项目根的子目录仍可注册。"""
    home = tmp_path / "root"
    _use_root_account_layout(monkeypatch, tmp_path)
    managed = home / relative
    managed.mkdir(parents=True)

    assert resolve_project_dir(managed) == managed.resolve()


@pytest.mark.parametrize(
    "relative",
    [
        pytest.param("repos/demo", id="unmanaged_home_child"),
        pytest.param(".jiuwenswarm/profile/agent/workspace", id="agent_workspace"),
        pytest.param(".jiuwenswarm/profile/agent/workspace/work", id="mode_bucket_root"),
        pytest.param(".jiuwenswarm/config", id="data_config"),
    ],
)
def test_rejects_unmanaged_paths_under_root_account_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, relative: str
) -> None:
    """root 账号主目录内，受管项目子树之外的路径仍不得注册为项目。"""
    home = tmp_path / "root"
    _use_root_account_layout(monkeypatch, tmp_path)
    outside = home / relative
    outside.mkdir(parents=True, exist_ok=True)

    with pytest.raises(ValueError):
        resolve_project_dir(outside)


def test_rejects_sensitive_dir_inside_default_project_under_root_account_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """root 账号部署下，默认项目内的敏感凭证目录名仍不得注册为项目。"""
    _use_root_account_layout(monkeypatch, tmp_path)
    workspace = tmp_path / "root" / ".jiuwenswarm" / "profile" / "agent" / "workspace"
    sensitive_dir = workspace / "work" / "demo" / ".ssh"
    sensitive_dir.mkdir(parents=True)

    with pytest.raises(ValueError):
        resolve_project_dir(sensitive_dir)
