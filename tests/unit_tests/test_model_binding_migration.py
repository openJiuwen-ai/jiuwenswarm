# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Migration rewrites inherited model names and keeps explicit bindings."""

import json
import logging
from pathlib import Path

from jiuwenswarm.common import model_binding_migration as migration


def _write_metadata(root: Path, session: str, **fields) -> Path:
    directory = root / session
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "metadata.json"
    path.write_text(json.dumps({"session_id": session, **fields}), encoding="utf-8")
    return path


def _runtime_state(root: Path, session: str, model: str) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    path = root / f"{session}.yaml"
    path.write_text(
        f"model: {model}\navailable_models:\n- {model}\nmode: agent.work.normal\n",
        encoding="utf-8",
    )
    return path


def test_migration_rewrites_only_inherited_bindings(tmp_path, monkeypatch):
    sessions = tmp_path / "sessions"
    states = tmp_path / "runtime_state"
    default = _write_metadata(sessions, "s-default", model="old", model_source="default")
    legacy = _write_metadata(sessions, "s-legacy", model="old")
    explicit = _write_metadata(sessions, "s-explicit", model="old", model_source="explicit")
    state = _runtime_state(states, "s-default", "old")

    monkeypatch.setattr(migration, "get_agent_sessions_dir", lambda: sessions)
    monkeypatch.setattr(migration, "get_runtime_state_dir", lambda: states)
    monkeypatch.setattr(migration, "get_model_names", lambda: ["new-default"])
    monkeypatch.setattr(migration, "get_default_models", lambda: [])

    dry = migration.migrate()
    assert dry["changed"] == 2
    assert dry["legacy_without_source"] == 1
    assert json.loads(default.read_text(encoding="utf-8"))["model"] == "old"

    applied = migration.migrate(apply=True, include_legacy=True)
    assert applied["default_model"] == "new-default"
    assert applied["changed"] == 3
    assert applied["explicit_kept"] == 1
    assert json.loads(default.read_text(encoding="utf-8"))["model"] == "new-default"
    assert json.loads(legacy.read_text(encoding="utf-8"))["model"] == "new-default"
    assert json.loads(explicit.read_text(encoding="utf-8"))["model"] == "old"
    assert "new-default" in state.read_text(encoding="utf-8")


def test_default_model_comes_from_is_default_entry(tmp_path, monkeypatch):
    """默认模型取 models.defaults 里 is_default=True 的条目，不是清单首项。"""
    sessions = tmp_path / "sessions"
    states = tmp_path / "runtime_state"
    _write_metadata(sessions, "s-default", model="old", model_source="default")
    monkeypatch.setattr(migration, "get_agent_sessions_dir", lambda: sessions)
    monkeypatch.setattr(migration, "get_runtime_state_dir", lambda: states)
    monkeypatch.setattr(migration, "get_model_names", lambda: ["first-listed", "real-default"])
    monkeypatch.setattr(
        migration, "get_default_models",
        lambda: [
            {"alias": "first-listed", "is_default": False,
             "model_client_config": {"model_name": "first-listed"}},
            {"is_default": True, "model_client_config": {"model_name": "real-default"}},
        ],
    )
    report = migration.migrate()
    assert report["default_model"] == "real-default"
    assert report["session_metadata"][0]["to"] == "real-default"


def test_explicit_session_runtime_state_is_left_alone(tmp_path, monkeypatch):
    """显式绑定会话的 runtime_state 不得被迁移单侧改写（metadata 与 state 分叉）。"""
    sessions = tmp_path / "sessions"
    states = tmp_path / "runtime_state"
    _write_metadata(sessions, "s-explicit", model="old", model_source="explicit")
    state = _runtime_state(states, "s-explicit", "old")
    monkeypatch.setattr(migration, "get_agent_sessions_dir", lambda: sessions)
    monkeypatch.setattr(migration, "get_runtime_state_dir", lambda: states)
    monkeypatch.setattr(migration, "get_model_names", lambda: ["new-default"])
    monkeypatch.setattr(migration, "get_default_models", lambda: [])

    report = migration.migrate(apply=True)
    assert report["explicit_skipped"] == 1
    assert report["runtime_state"] == []
    assert "old" in state.read_text(encoding="utf-8")


def test_main_keeps_full_report_past_log_masking_limit(tmp_path, monkeypatch, capsys):
    """真实规模（598 会话）的报告要原样打到 stdout，不能被日志脱敏压成 omit 摘要。"""
    sessions = tmp_path / "sessions"
    states = tmp_path / "runtime_state"
    for index in range(598):
        _write_metadata(sessions, f"s-{index:04d}", model="old", model_source="default")
    monkeypatch.setattr(migration, "get_agent_sessions_dir", lambda: sessions)
    monkeypatch.setattr(migration, "get_runtime_state_dir", lambda: states)
    monkeypatch.setattr(migration, "get_model_names", lambda: ["new-default"])
    monkeypatch.setattr(migration, "get_default_models", lambda: [])

    assert migration.main([]) == 0
    out = capsys.readouterr().out
    assert len(out.encode("utf-8")) > 64 * 1024, "报告没到脱敏上限，这条用例守不住回归"
    report = json.loads(out)
    assert report["changed"] == 598
    assert len(report["session_metadata"]) == 598
    assert report["session_metadata"][0]["to"] == "new-default"
    # The one-shot CLI must not leave the module logger reconfigured.
    assert migration.logger.level == logging.NOTSET
    assert migration.logger.propagate is True
