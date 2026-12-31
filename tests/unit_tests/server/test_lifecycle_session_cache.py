# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Read paths reuse a Session's validated directories and execution-state image.

Writers and admission keep reading the files; the reuse must still notice a
replaced, linked, archived or restored directory and a replaced state file.
"""

from __future__ import annotations

from collections.abc import Iterator
import json
from pathlib import Path
import shutil
import sys

import pytest

from jiuwenswarm.server.runtime.session import lifecycle as lc
from jiuwenswarm.server.runtime.session import session_metadata as sm


@pytest.fixture
def root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    monkeypatch.setattr(lc, "get_agent_root_dir", lambda: tmp_path)
    monkeypatch.setattr(lc, "get_agent_sessions_dir", lambda: tmp_path / "sessions")
    monkeypatch.setattr(sm, "get_agent_sessions_dir", lambda: tmp_path / "sessions")
    lc._SESSION_LOCATION_STAMPS.clear()
    lc._STATE_IMAGES.clear()
    yield tmp_path
    lc._SESSION_LOCATION_STAMPS.clear()
    lc._STATE_IMAGES.clear()


@pytest.fixture
def escape_checks(monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    """Paths whose resolution was compared against the sessions root."""
    calls: list[Path] = []
    original = lc._escapes_managed_storage

    def counting(path: Path) -> bool:
        calls.append(path)
        return original(path)

    monkeypatch.setattr(lc, "_escapes_managed_storage", counting)
    return calls


def _write_state(root: Path, session_id: str, value: dict) -> None:
    lc.atomic_json(lc.resource_path("session", session_id), value)


@pytest.fixture
def state_reads(monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    """Lifecycle state files that were actually read."""
    reads: list[Path] = []
    original = lc.read_json

    def counting(path: Path) -> dict:
        reads.append(path)
        return original(path)

    monkeypatch.setattr(lc, "read_json", counting)
    return reads


def test_session_location_reports_both_storage_areas(root: Path, escape_checks: list[Path]) -> None:
    location = lc.session_location("s1")
    assert location == (
        root / "sessions" / "s1", root / "sessions_archived" / "s1", False, False,
    )
    location.active.mkdir(parents=True)
    assert lc.session_location("s1").active_exists
    shutil.rmtree(location.active)
    location.archived.mkdir(parents=True)
    location = lc.session_location("s1")
    assert (location.active_exists, location.archived_exists) == (False, True)
    assert lc.resolve_session("s1") == location.archived
    assert escape_checks == [root / "sessions" / "s1", root / "sessions_archived" / "s1"]


def test_session_paths_reuses_validation_until_an_entry_changes(
    root: Path, escape_checks: list[Path]
) -> None:
    active, archived = root / "sessions" / "s1", root / "sessions_archived" / "s1"
    active.mkdir(parents=True)
    for _ in range(3):
        assert lc.session_paths("s1") == (active, archived)
    assert escape_checks == [active]

    # Files coming and going inside the directory do not change its identity.
    (active / "history.jsonl").write_text("{}\n", encoding="utf-8")
    (active / "history.jsonl").unlink()
    lc.session_paths("s1")
    assert escape_checks == [active]

    # Another directory under the same name is validated again.
    replacement = root / "replacement"
    replacement.mkdir()
    active.rmdir()
    replacement.rename(active)
    lc.session_paths("s1")
    assert escape_checks == [active, active]


@pytest.mark.skipif(sys.platform == "win32", reason="creating symlinks needs a privilege on Windows")
def test_symlink_replacement_is_rejected_without_being_resolved(
    root: Path, escape_checks: list[Path]
) -> None:
    outside = root / "outside"
    outside.mkdir()
    active, archived = lc.session_paths("s1")
    active.mkdir(parents=True)
    assert lc.session_paths("s1") == (active, archived)
    assert escape_checks == [active]

    # The validated directory replaced by a link.
    shutil.rmtree(active)
    active.symlink_to(outside, target_is_directory=True)
    with pytest.raises(lc.LifecycleError) as rejected:
        lc.session_paths("s1")
    assert rejected.value.code == "BAD_REQUEST"

    # A link in the archive area, with nothing in the active area.
    active.unlink()
    archived.parent.mkdir(parents=True, exist_ok=True)
    archived.symlink_to(outside, target_is_directory=True)
    with pytest.raises(lc.LifecycleError) as rejected:
        lc.session_paths("s1")
    assert rejected.value.code == "BAD_REQUEST"
    # Links are refused by their own mode, never by resolving them.
    assert escape_checks == [active]

    # A real directory back in the active area is validated and accepted again.
    archived.unlink()
    active.mkdir()
    assert lc.session_location("s1").active_exists
    assert escape_checks == [active, active]


def test_conflicting_locations_keep_raising(root: Path) -> None:
    active, archived = lc.session_paths("s1")
    active.mkdir(parents=True)
    archived.mkdir(parents=True)
    for _ in range(2):
        with pytest.raises(lc.LifecycleError) as conflict:
            lc.session_paths("s1")
        assert conflict.value.code == "SESSION_ID_CONFLICT"
    archived.rmdir()
    assert lc.session_paths("s1") == (active, archived)


def test_archive_and_restore_are_seen_without_a_restart(root: Path) -> None:
    active, archived = lc.session_paths("s1")
    active.mkdir(parents=True)
    assert lc.resolve_session("s1") == active
    archived.parent.mkdir(parents=True, exist_ok=True)
    active.rename(archived)
    assert lc.session_location("s1").archived_exists
    assert lc.resolve_session("s1") == archived
    archived.rename(active)
    assert not lc.session_location("s1").archived_exists
    assert lc.resolve_session("s1") == active


def test_file_in_the_session_slot_is_not_a_session_directory(root: Path) -> None:
    active, _ = lc.session_paths("s1")
    active.parent.mkdir(parents=True)
    active.write_text("not a directory", encoding="utf-8")
    assert lc.resolve_session("s1", must_exist=False) == active
    with pytest.raises(lc.LifecycleError) as missing:
        lc.resolve_session("s1")
    assert missing.value.code == "NOT_FOUND"


def test_explicit_root_is_validated_on_every_call(tmp_path: Path, escape_checks: list[Path]) -> None:
    sessions = tmp_path / "elsewhere" / "sessions"
    active = sessions / "s1"
    active.mkdir(parents=True)
    for _ in range(3):
        assert lc.session_paths("s1", sessions_root=sessions) == (
            active, sessions.parent / "sessions_archived" / "s1",
        )
    assert escape_checks == [active, active, active]


def test_roots_do_not_share_validated_entries(
    root: Path, tmp_path: Path, escape_checks: list[Path]
) -> None:
    other = tmp_path / "other-tenant" / "sessions"
    (root / "sessions" / "s1").mkdir(parents=True)
    (other / "s1").mkdir(parents=True)
    lc.session_paths("s1")
    lc.session_paths("s1")
    lc.session_paths("s1", sessions_root=other)
    assert escape_checks == [root / "sessions" / "s1", other / "s1"]


def test_invalid_id_is_rejected_before_the_root_is_resolved(monkeypatch: pytest.MonkeyPatch) -> None:
    def unexpected() -> Path:
        raise AssertionError("the sessions root must not be resolved for an invalid id")

    monkeypatch.setattr(lc, "get_agent_sessions_dir", unexpected)
    for resolve in (lc.session_paths, lc.session_location, lc.resolve_session):
        with pytest.raises(lc.LifecycleError) as rejected:
            resolve("../escape")
        assert rejected.value.code == "BAD_REQUEST"


def test_validated_locations_are_bounded(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lc, "_SESSION_LOCATION_MAX", 2)
    for index in range(3):
        lc.session_paths(f"s{index}")
    assert list(lc._SESSION_LOCATION_STAMPS) == [
        (str(root / "sessions"), "s1"), (str(root / "sessions"), "s2"),
    ]


def test_state_image_follows_replacement_and_reuses_the_decoded_value(
    root: Path, state_reads: list[Path]
) -> None:
    _write_state(root, "s1", {"generation": 1, "execution_state": {"executions": {}}})
    first = lc.session_state_image("s1")
    assert first == lc.state("session", "s1")
    assert len(state_reads) == 2
    assert lc.session_state_image("s1") == first
    assert len(state_reads) == 2
    _write_state(root, "s1", {"generation": 2})
    assert lc.session_state_image("s1") == {"generation": 2}
    assert len(state_reads) == 3


def test_state_image_hands_out_independent_top_level_copies(root: Path) -> None:
    _write_state(root, "s1", {"generation": 1})
    image = lc.session_state_image("s1")
    image["generation"] = 99
    assert lc.session_state_image("s1") == {"generation": 1}


def test_state_image_keeps_the_read_contract_for_missing_and_invalid_files(root: Path) -> None:
    assert lc.session_state_image("absent") == {}
    broken = lc.resource_path("session", "broken")
    broken.parent.mkdir(parents=True, exist_ok=True)
    broken.write_text("[]", encoding="utf-8")
    with pytest.raises(lc.LifecycleError):
        lc.session_state_image("broken")
    with pytest.raises(lc.LifecycleError):
        lc.state("session", "broken")


def test_state_always_reads_the_file(root: Path, state_reads: list[Path]) -> None:
    _write_state(root, "s1", {"generation": 1})
    lc.session_state_image("s1")
    assert len(state_reads) == 1
    lc.state("session", "s1")
    lc.state("session", "s1")
    assert len(state_reads) == 3


def _create_session(root: Path, session_id: str) -> Path:
    session_dir = root / "sessions" / session_id
    session_dir.mkdir(parents=True, exist_ok=True)
    (session_dir / "metadata.json").write_text(
        json.dumps({"session_id": session_id, "title": "title", "work_mode": "chat"}),
        encoding="utf-8",
    )
    _write_state(root, session_id, {"generation": 1})
    return session_dir


def test_metadata_read_path_reuses_the_state_image_unless_asked_to_bust(
    root: Path, state_reads: list[Path]
) -> None:
    _create_session(root, "s1")

    def state_file_reads() -> list[Path]:
        return [path for path in state_reads if path == lc.resource_path("session", "s1")]

    assert sm.get_session_metadata("s1", enable_writeback=False)["title"] == "title"
    assert sm.get_session_metadata("s1", enable_writeback=False)["title"] == "title"
    assert len(state_file_reads()) == 1
    assert sm.get_session_metadata("s1", cache_bust=True, enable_writeback=False)["title"] == "title"
    assert len(state_file_reads()) == 2


def test_metadata_read_path_sees_a_write_fence_published_later(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _create_session(root, "s1")
    assert sm.get_session_metadata("s1", enable_writeback=False)["title"] == "title"
    _write_state(root, "s1", {"write_blocked": True})
    raw_reads: list[str] = []

    def raw_metadata(session_id: str) -> dict:
        raw_reads.append(session_id)
        return {"session_id": session_id, "source": "raw"}

    monkeypatch.setattr(lc, "raw_metadata", raw_metadata)
    assert sm.get_session_metadata("s1", enable_writeback=False)["source"] == "raw"
    assert raw_reads == ["s1"]
