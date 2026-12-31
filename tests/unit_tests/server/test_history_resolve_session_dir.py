# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Resolving a Session directory skips the ancestor walk for real directories.

The result must equal a full resolution, and anything that could redirect the
path keeps the full resolution.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
import shutil
import sys

import pytest

from jiuwenswarm.server.runtime.session import session_history as history


@pytest.fixture
def sessions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    root = tmp_path / "sessions"
    root.mkdir()
    monkeypatch.setattr(history, "get_agent_sessions_dir", lambda: root)
    history._RESOLVED_ROOTS.clear()
    yield root
    history._RESOLVED_ROOTS.clear()


@pytest.fixture
def resolutions(monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    """Paths whose ancestors were walked by ``Path.resolve``."""
    walked: list[Path] = []
    original = Path.resolve

    def counting(self: Path, *args, **kwargs) -> Path:
        walked.append(self)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", counting, raising=False)
    # Python 3.11 defines resolve() on the concrete path class only.
    concrete = type(Path())
    if "resolve" in vars(concrete):
        monkeypatch.setattr(concrete, "resolve", counting)
    return walked


def test_real_directory_is_resolved_through_the_root_once(
    sessions: Path, resolutions: list[Path]
) -> None:
    session_dir = sessions / "s1"
    session_dir.mkdir()
    expected = session_dir.resolve()
    resolutions.clear()
    for _ in range(4):
        assert history.resolve_session_dir("s1") == (expected, None)
    # The root is walked one time; the directory itself never is.
    assert resolutions == [sessions]


def test_missing_directory_keeps_the_resolved_shape(sessions: Path) -> None:
    assert history.resolve_session_dir("absent") == (sessions.resolve() / "absent", None)
    created = sessions / "created"
    assert history.resolve_session_dir("created", create=True) == (created.resolve(), None)
    assert created.is_dir()


def test_invalid_ids_are_refused_without_touching_the_disk(sessions: Path, resolutions: list[Path]) -> None:
    assert history.resolve_session_dir("../escape") == (None, "invalid session_id")
    assert history.resolve_session_dir("") == (None, "invalid session_id")
    assert resolutions == [] and not (sessions.parent / "escape").exists()


@pytest.mark.skipif(sys.platform == "win32", reason="creating symlinks needs a privilege on Windows")
def test_links_keep_the_full_resolution(tmp_path: Path, sessions: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (sessions / "escaping").symlink_to(outside, target_is_directory=True)
    assert history.resolve_session_dir("escaping") == (None, "invalid session_id")

    # A link to another Session inside the root resolves to that Session.
    (sessions / "real").mkdir()
    (sessions / "alias").symlink_to(sessions / "real", target_is_directory=True)
    assert history.resolve_session_dir("alias") == (sessions.resolve() / "real", None)


@pytest.mark.skipif(sys.platform == "win32", reason="creating symlinks needs a privilege on Windows")
def test_roots_do_not_share_their_resolution(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    real_root = tmp_path / "real" / "sessions"
    (real_root / "s1").mkdir(parents=True)
    linked_root = tmp_path / "linked" / "sessions"
    linked_root.parent.mkdir()
    linked_root.symlink_to(real_root, target_is_directory=True)

    monkeypatch.setattr(history, "get_agent_sessions_dir", lambda: linked_root)
    assert history.resolve_session_dir("s1") == (real_root.resolve() / "s1", None)
    monkeypatch.setattr(history, "get_agent_sessions_dir", lambda: real_root)
    assert history.resolve_session_dir("s1") == (real_root.resolve() / "s1", None)
    shutil.rmtree(linked_root.parent)
    monkeypatch.setattr(history, "get_agent_sessions_dir", lambda: real_root)
    assert history.resolve_session_dir("s1") == (real_root.resolve() / "s1", None)
