from pathlib import Path
from types import SimpleNamespace

import pytest

from jiuwenbox.server import workspace


def _missing_user(_uid: int) -> None:
    raise KeyError(_uid)


def test_explicit_home_is_preserved(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(workspace.pwd, "getpwuid", _missing_user)
    state = tmp_path / "configured"
    assert workspace.resolve_jiuwenbox_home({"JIUWENBOX_HOME": str(state)}) == state
    assert not state.exists()


def test_registered_home_takes_priority(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(workspace.pwd, "getpwuid", lambda _: SimpleNamespace(pw_dir=str(tmp_path)))
    monkeypatch.setenv("HOME", "/")
    assert workspace.resolve_jiuwenbox_home({}) == tmp_path / ".jiuwenbox"


def test_unregistered_user_with_writable_home(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(workspace.pwd, "getpwuid", _missing_user)
    monkeypatch.setenv("HOME", str(tmp_path))
    assert workspace.resolve_jiuwenbox_home({}) == tmp_path / ".jiuwenbox"


def test_unregistered_user_without_home_uses_private_fallback(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(workspace.pwd, "getpwuid", _missing_user)
    monkeypatch.setattr(workspace.tempfile, "gettempdir", lambda: str(tmp_path))
    monkeypatch.delenv("HOME", raising=False)
    root = tmp_path / f"jiuwenbox-state-{workspace.os.geteuid()}"
    assert not root.exists()
    assert workspace.resolve_jiuwenbox_home({}) == root
    assert root.stat().st_mode & 0o777 == 0o700
    assert workspace.resolve_jiuwenbox_home({}) == root


def test_unwritable_implicit_home_falls_back(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(workspace.pwd, "getpwuid", _missing_user)
    monkeypatch.setattr(workspace.tempfile, "gettempdir", lambda: str(tmp_path))
    home = tmp_path / "unwritable-home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    can_write = workspace._writable_directory
    monkeypatch.setattr(workspace, "_writable_directory", lambda path: path != home and can_write(path))
    assert workspace.resolve_jiuwenbox_home({}) == workspace._fallback_home()


def test_fallback_rejects_symlink(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(workspace.tempfile, "gettempdir", lambda: str(tmp_path))
    monkeypatch.setattr(workspace.pwd, "getpwuid", _missing_user)
    monkeypatch.delenv("HOME", raising=False)
    root = workspace._fallback_home()
    target = tmp_path / "target"
    target.mkdir(mode=0o700)
    root.symlink_to(target, target_is_directory=True)
    with pytest.raises(PermissionError):
        workspace.resolve_jiuwenbox_home({})
