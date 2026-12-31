# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Share snapshot must fail closed when owner metadata cannot be verified."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from jiuwenswarm.gateway.channel_manager.web.file_http import build_share_snapshot


@pytest.fixture()
def sessions_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)
    d = tmp_path / "sessions"
    d.mkdir()
    monkeypatch.setattr("jiuwenswarm.common.utils.get_agent_sessions_dir", lambda: d)
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.session.session_history.get_agent_sessions_dir",
        lambda: d,
    )
    return d


def _write_session(
    sessions_dir: Path,
    session_id: str,
    *,
    metadata: object = None,
    history: list | None = None,
) -> Path:
    session_dir = sessions_dir / session_id
    session_dir.mkdir(parents=True)
    if metadata is not None:
        text = metadata if isinstance(metadata, str) else json.dumps(metadata)
        (session_dir / "metadata.json").write_text(text, encoding="utf-8")
    records = history if history is not None else [
        {"role": "user", "content": "hello", "channel_id": "web"}
    ]
    (session_dir / "history.json").write_text(
        "\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8"
    )
    return session_dir


def test_corrupt_owner_metadata_fails_closed(sessions_dir: Path):
    _write_session(sessions_dir, "s-corrupt", metadata="{not-json")
    with pytest.raises(FileNotFoundError, match="history_not_found"):
        build_share_snapshot(session_id="s-corrupt", user="alice")


def test_unreadable_owner_metadata_fails_closed(
    sessions_dir: Path, monkeypatch: pytest.MonkeyPatch
):
    _write_session(sessions_dir, "s-unreadable", metadata={"user_id": "alice"})
    original_read_text = Path.read_text

    def raise_oserror(self: Path, *args, **kwargs):
        if self.name == "metadata.json":
            raise OSError("permission denied")
        return original_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", raise_oserror)
    with pytest.raises(FileNotFoundError, match="history_not_found"):
        build_share_snapshot(session_id="s-unreadable", user="alice")


def test_non_dict_owner_metadata_fails_closed(sessions_dir: Path):
    _write_session(sessions_dir, "s-nondict", metadata="[]")
    with pytest.raises(FileNotFoundError, match="history_not_found"):
        build_share_snapshot(session_id="s-nondict", user="alice")


def test_owner_mismatch_fails_closed(sessions_dir: Path):
    _write_session(sessions_dir, "s-other", metadata={"user_id": "bob"})
    with pytest.raises(FileNotFoundError, match="history_not_found"):
        build_share_snapshot(session_id="s-other", user="alice")


def test_matching_owner_exports_snapshot(sessions_dir: Path):
    _write_session(
        sessions_dir,
        "s-ok",
        metadata={"user_id": "alice", "title": "My chat"},
    )
    snapshot, filename = build_share_snapshot(session_id="s-ok", user="alice")
    assert snapshot["session_id"] == "s-ok"
    assert snapshot["metadata"]["title"] == "My chat"
    assert snapshot["records"]
    assert filename.startswith("jiuwenswarm-share-")


def test_missing_metadata_still_exports(sessions_dir: Path):
    _write_session(sessions_dir, "s-nometa")
    snapshot, _ = build_share_snapshot(session_id="s-nometa", user="alice")
    assert snapshot["session_id"] == "s-nometa"
