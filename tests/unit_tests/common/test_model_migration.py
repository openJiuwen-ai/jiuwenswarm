# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Unit tests for legacy model-selection migration robustness."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from jiuwenswarm.common import model_migration


class _FakeMetadata:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict, tuple | None]] = []

    def update_session_model_selection(
        self, session_id, selection, expected_selection=None
    ):
        self.calls.append((session_id, selection, expected_selection))


@pytest.fixture
def fake_provider(monkeypatch):
    metadata = _FakeMetadata()
    monkeypatch.setattr(
        "jiuwenswarm.common.external_providers.provider",
        lambda name: metadata if name == "session_metadata" else SimpleNamespace(),
    )
    monkeypatch.setattr(model_migration, "_name_map", lambda catalog=None: {"gpt-x": "model-1"})
    return metadata


@pytest.fixture
def sessions_dir(monkeypatch, tmp_path):
    directory = tmp_path / "sessions"
    directory.mkdir()
    monkeypatch.setattr(model_migration, "get_agent_sessions_dir", lambda: directory)
    return directory


def _write_metadata(directory, name, payload):
    path = directory / name
    path.mkdir()
    (path / "metadata.json").write_text(json.dumps(payload), encoding="utf-8")
    return path


class TestMigrateLegacyModelSelections:
    @staticmethod
    @pytest.mark.parametrize("broken_payload", [None, [], "text", 42])
    def test_non_object_metadata_is_skipped_without_aborting(
        sessions_dir, fake_provider, broken_payload
    ):
        _write_metadata(sessions_dir, "sess_before", {"model": "gpt-x"})
        _write_metadata(sessions_dir, "sess_broken", broken_payload)
        _write_metadata(sessions_dir, "sess_after", {"model": "gpt-x"})

        report = model_migration.migrate_legacy_model_selections()

        # The malformed session must be skipped without aborting the loop:
        # sessions stored after the broken file are still migrated.
        assert sorted(call[0] for call in fake_provider.calls) == [
            "sess_after",
            "sess_before",
        ]
        assert report["sessions"] == 2
        # The skipped session is visible in the report, so an operator can
        # tell "nothing to migrate" from "metadata corrupt and skipped".
        assert report["invalid"] == 1

    @staticmethod
    def test_already_migrated_selection_is_left_alone(sessions_dir, fake_provider):
        _write_metadata(
            sessions_dir,
            "sess_migrated",
            {"model": "gpt-x", "model_selection": {"type": "model", "id": "m-1"}},
        )

        report = model_migration.migrate_legacy_model_selections()

        assert fake_provider.calls == []
        assert report["sessions"] == 0

    @staticmethod
    def test_unknown_model_counts_as_ambiguous(sessions_dir, fake_provider):
        _write_metadata(sessions_dir, "sess_unknown", {"model": "does-not-exist"})

        report = model_migration.migrate_legacy_model_selections()

        assert fake_provider.calls == []
        assert report["ambiguous"] == 1
