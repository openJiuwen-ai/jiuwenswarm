# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Tests for trajectory store configuration resolution."""

from __future__ import annotations

import logging
import re
from pathlib import Path

from jiuwenswarm.observability.config import (
    DEFAULT_QUEUE_SIZE,
    TrajectoryStoreSettings,
    is_trajectory_diagnosis_enabled,
    load_trajectory_store_settings,
    session_database_path,
)

test_logger = logging.getLogger("tests.trajectory_config")


def test_config_defaults_enable_the_unconditional_data_plane(tmp_path: Path) -> None:
    settings = load_trajectory_store_settings({}, workspace=tmp_path)

    assert settings == TrajectoryStoreSettings(
        enabled=True,
        database_path=tmp_path / ".trace" / "sessions",
        retention_days=7,
        queue_size=4096,
        batch_size=64,
        flush_interval_ms=500,
    )
    test_logger.info("recording is on even for configs predating the trajectory switches")


def test_config_resolves_relative_path_and_rejects_non_positive_limits(
    tmp_path: Path,
) -> None:
    settings = load_trajectory_store_settings(
        {
            "trajectory_ui": {
                "enabled": "false",
                "db_path": "custom/trajectory.sqlite3",
                "queue_size": 0,
                "batch_size": 12,
            }
        },
        workspace=tmp_path,
    )

    assert settings.enabled is True
    assert settings.database_path == tmp_path / "custom" / "trajectory.sqlite3"
    assert settings.queue_size == DEFAULT_QUEUE_SIZE
    assert settings.batch_size == 12
    test_logger.info("trajectory config normalized paths and unsafe limits")


def test_discarding_ended_spans_frames_defaults_on_and_reads_loose_booleans(
    tmp_path: Path,
) -> None:
    """Nothing reads the frames of an ended span, so they go by default.

    A config predating the switch still discards them; keeping them is what a
    frame-by-frame replay of a finished answer would ask for, explicitly.
    """
    default = load_trajectory_store_settings({}, workspace=tmp_path)
    assert default.discard_final_span_frames is True

    kept = load_trajectory_store_settings(
        {"trajectory_ui": {"discard_final_span_frames": "off"}},
        workspace=tmp_path,
    )
    assert kept.discard_final_span_frames is False
    test_logger.info("frame discard defaults on and accepts the usual boolean spellings")


def test_trajectory_switches_no_longer_control_the_data_plane(
    tmp_path: Path,
) -> None:
    """Recording is unconditional; the switches only drive presentation.

    Toggling diagnosis or the legacy enabled key must not change the settings
    the AgentServer compares to decide whether the writer restarts.
    """
    diagnosis_only = load_trajectory_store_settings(
        {"trajectory_ui": {"enabled": False, "diagnosis_enabled": True}},
        workspace=tmp_path,
    )
    view_only = load_trajectory_store_settings(
        {"trajectory_ui": {"enabled": True, "diagnosis_enabled": False}},
        workspace=tmp_path,
    )
    both = load_trajectory_store_settings(
        {"trajectory_ui": {"enabled": True, "diagnosis_enabled": True}},
        workspace=tmp_path,
    )
    neither = load_trajectory_store_settings(
        {"trajectory_ui": {"enabled": False, "diagnosis_enabled": False}},
        workspace=tmp_path,
    )
    legacy_absent = load_trajectory_store_settings(
        {"trajectory_ui": {}},
        workspace=tmp_path,
    )

    assert diagnosis_only.enabled is True
    assert view_only.enabled is True
    assert neither.enabled is True
    assert legacy_absent.enabled is True
    assert both == view_only == neither == legacy_absent
    test_logger.info("all switch combinations resolve to the same always-on settings")


def test_diagnosis_enabled_ignores_the_trajectory_view_switch() -> None:
    assert is_trajectory_diagnosis_enabled({"trajectory_ui": {"enabled": False, "diagnosis_enabled": True}}) is True
    assert is_trajectory_diagnosis_enabled({"trajectory_ui": {"enabled": True, "diagnosis_enabled": False}}) is False
    assert is_trajectory_diagnosis_enabled({"trajectory_ui": {"enabled": True}}) is False
    assert is_trajectory_diagnosis_enabled({}) is False
    test_logger.info("diagnosis availability follows only its own switch")


def test_session_database_path_is_deterministic_and_traversal_safe(
    tmp_path: Path,
) -> None:
    database_root = tmp_path / "trajectory-sessions"

    first = session_database_path(database_root, "../../outside\\session")
    second = session_database_path(database_root, "../../outside\\session")

    assert first == second
    assert first.parent.parent == database_root
    assert re.fullmatch(r"[0-9a-f]{2}", first.parent.name)
    assert re.fullmatch(r"[0-9a-f]{64}\.sqlite3", first.name)
    assert "outside" not in str(first.relative_to(database_root))
    test_logger.info("session database paths contain only SHA-256 components")


def test_zero_retention_keeps_trajectory_forever(tmp_path: Path) -> None:
    """Zero is accepted for retention while negative values use the default."""
    for value in (0, "0"):
        settings = load_trajectory_store_settings(
            {"trajectory_ui": {"retention_days": value}},
            workspace=tmp_path,
        )
        assert settings.retention_days == 0
    invalid = load_trajectory_store_settings(
        {"trajectory_ui": {"retention_days": -1}},
        workspace=tmp_path,
    )
    assert invalid.retention_days == 7
    test_logger.info("zero retention disables automatic expiry")
