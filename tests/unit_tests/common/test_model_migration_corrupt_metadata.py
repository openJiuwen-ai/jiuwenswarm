# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""A corrupt session metadata.json must not abort the model migration (#7987)."""

from __future__ import annotations

import json
import sys
import types
from pathlib import Path

import pytest

from jiuwenswarm.common import model_migration


class _FakeProvider:
    def __init__(self, migrated: list[tuple[str, object]]) -> None:
        self._migrated = migrated

    def update_session_model_selection(self, sid: str, selection: object, expected_selection: object = None) -> None:
        self._migrated.append((sid, selection))


def test_non_object_metadata_is_skipped_and_later_sessions_still_migrate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    sessions = tmp_path / "sessions"
    for sid, payload in [
        ("s-list", '["not", "an", "object"]'),
        ("s-null", "null"),
        ("s-1", json.dumps({"model": "old-name"})),
        ("s-2", json.dumps({"model": "old-name"})),
    ]:
        (sessions / sid).mkdir(parents=True)
        (sessions / sid / "metadata.json").write_text(payload, encoding="utf-8")

    migrated: list[tuple[str, object]] = []
    fake = _FakeProvider(migrated)
    monkeypatch.setattr(model_migration, "is_agentos_runtime", lambda: False)
    monkeypatch.setattr(model_migration, "get_agent_sessions_dir", lambda: sessions)
    monkeypatch.setattr(model_migration, "_name_map", lambda: {"old-name": "new-id"})
    monkeypatch.setitem(
        sys.modules,
        "jiuwenswarm.common.external_providers",
        types.SimpleNamespace(provider=lambda name: fake),
    )

    report = model_migration.migrate_legacy_model_selections()

    assert sorted(sid for sid, _ in migrated) == ["s-1", "s-2"]
    assert report["sessions"] == 2
