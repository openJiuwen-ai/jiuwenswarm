"""Regression coverage for locating historical projectless artifacts."""

from jiuwenswarm.common import projectless_workspace


def test_linux_documents_dir_honors_xdg_user_dirs(tmp_path, monkeypatch):
    config_dir = tmp_path / "xdg"
    config_dir.mkdir()
    documents_dir = tmp_path / "文档"
    (config_dir / "user-dirs.dirs").write_text(
        f'XDG_DOCUMENTS_DIR="{documents_dir}"\n',
        encoding="utf-8",
    )
    monkeypatch.delenv("JIUWENSWARM_TASKS_DIR", raising=False)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config_dir))
    monkeypatch.setattr(projectless_workspace.sys, "platform", "linux")

    assert (
        projectless_workspace.get_projectless_tasks_dir()
        == (documents_dir / "JiuwenSwarm").resolve()
    )


def test_windows_documents_dir_honors_known_folder(tmp_path, monkeypatch):
    documents_dir = tmp_path / "Moved Documents"
    monkeypatch.delenv("JIUWENSWARM_TASKS_DIR", raising=False)
    monkeypatch.setattr(projectless_workspace.sys, "platform", "win32")
    monkeypatch.setattr(
        projectless_workspace,
        "_get_windows_documents_dir",
        lambda: documents_dir,
    )

    assert (
        projectless_workspace.get_projectless_tasks_dir()
        == (documents_dir / "JiuwenSwarm").resolve()
    )


def test_macos_documents_dir_defaults_to_home_documents(tmp_path, monkeypatch):
    monkeypatch.delenv("JIUWENSWARM_TASKS_DIR", raising=False)
    monkeypatch.setattr(projectless_workspace.sys, "platform", "darwin")
    monkeypatch.setattr(projectless_workspace.Path, "home", lambda: tmp_path)

    assert (
        projectless_workspace.get_projectless_tasks_dir()
        == (tmp_path / "Documents" / "JiuwenSwarm").resolve()
    )


def test_configured_tasks_root_overrides_documents(tmp_path, monkeypatch):
    configured = tmp_path / "historical-artifacts"
    monkeypatch.setenv("JIUWENSWARM_TASKS_DIR", str(configured))

    assert projectless_workspace.get_projectless_tasks_dir() == configured.resolve()
