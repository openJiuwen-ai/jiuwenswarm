# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Session path recovery retains originals and rejects ambiguous attribution."""

import hashlib
import json
from pathlib import Path

import pytest

from jiuwenswarm.common import session_path_recovery as recovery


@pytest.fixture
def roots(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(recovery, "get_runtime_state_path", lambda sid: tmp_path / "runtime" / "a_b-unique.yaml")
    monkeypatch.setattr(recovery, "get_default_project_workspace_dir", lambda: tmp_path / "projects")
    monkeypatch.setattr(recovery, "get_agent_sessions_dir", lambda: tmp_path / "sessions")
    return tmp_path


def test_identity_stamped_profile_recovery_and_retry(roots: Path) -> None:
    sid = "a/b"
    digest = hashlib.sha256(sid.encode()).hexdigest()[:16]
    source = roots / "runtime" / f"a_b.{digest}.skill-retrieval.json"
    source.parent.mkdir()
    payload = {"session_id": sid, "schema_version": 1, "enabled": True}
    payload["profile_checksum"] = hashlib.sha256(json.dumps(payload, ensure_ascii=True, sort_keys=True,
                                                            separators=(",", ":")).encode()).hexdigest()
    source.write_text(json.dumps(payload), encoding="utf-8")
    original = source.read_bytes()
    assert recovery.recover_legacy_session_paths(sid)["skill_profile"] == "recovered"
    assert recovery.recover_legacy_session_paths(sid)["skill_profile"] == "already_recovered"
    assert source.read_bytes() == original
    assert source.with_name(f"a_b-unique.{digest}.skill-retrieval.json").read_bytes() == original


def test_workspace_requires_owner_and_preserves_original_on_failure_retry(roots: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = roots / "projects" / "a_b"
    source.mkdir(parents=True)
    (source / "artifact.txt").write_text("old artifact", encoding="utf-8")
    assert recovery.recover_legacy_session_paths("a/b")["workspace"] == "requires_explicit_owner"
    copytree = recovery.shutil.copytree
    monkeypatch.setattr(recovery.shutil, "copytree", lambda *args, **kwargs: (_ for _ in ()).throw(OSError("disk full")))
    with pytest.raises(OSError, match="disk full"):
        recovery.recover_legacy_session_paths("a/b", workspace_owner="a/b")
    assert (source / "artifact.txt").read_text() == "old artifact"
    monkeypatch.setattr(recovery.shutil, "copytree", copytree)
    assert recovery.recover_legacy_session_paths("a/b", workspace_owner="a/b")["workspace"] == "recovered"
    with pytest.raises(FileExistsError):
        recovery.recover_legacy_session_paths("a/b", workspace_owner="a/b")
    assert (source / "artifact.txt").read_text() == "old artifact"


def test_shared_legacy_workspace_refuses_guessed_owner(roots: Path) -> None:
    (roots / "projects" / "a_b").mkdir(parents=True)
    metadata = roots / "sessions" / "other" / "metadata.json"
    metadata.parent.mkdir(parents=True)
    metadata.write_text(json.dumps({"session_id": "a:b"}), encoding="utf-8")
    with pytest.raises(ValueError, match="Ambiguous"):
        recovery.recover_legacy_session_paths("a/b", workspace_owner="a/b")
