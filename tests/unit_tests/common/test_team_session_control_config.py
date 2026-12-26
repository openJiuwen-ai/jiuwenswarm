# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Cluster mode session control switches: defaults, panel projection and persistence."""

from pathlib import Path

import pytest
import yaml

from jiuwenswarm.common import config
from jiuwenswarm.common.config_panel.config_set_handlers import (
    CONFIG_YAML_KEYS,
    WEB_UI_YAML_KEYS,
    ConfigChangeSet,
)
from jiuwenswarm.common.team_session_control import (
    TEAM_SESSION_CONTROL_DEFAULTS,
    flatten_team_session_control_for_config_panel,
)
from jiuwenswarm.server.control import config_service

EXPECTED_DEFAULTS = {
    "team_session_control_enabled": "false",
    "team_session_git_identity_enabled": "false",
    "team_session_leader_harness_enabled": "false",
    "team_session_hitt_enabled": "true",
}


@pytest.mark.parametrize("raw", [None, {}, {"experimental": None}, {"experimental": "bad"}])
def test_flatten_uses_defaults_when_missing(raw):
    assert flatten_team_session_control_for_config_panel(raw) == EXPECTED_DEFAULTS


def test_flatten_reads_persisted_values():
    raw = {
        "experimental": {
            "team_session_control_enabled": True,
            "team_session_git_identity_enabled": "true",
            "team_session_leader_harness_enabled": 0,
            "team_session_hitt_enabled": False,
        }
    }
    assert flatten_team_session_control_for_config_panel(raw) == {
        "team_session_control_enabled": "true",
        "team_session_git_identity_enabled": "true",
        "team_session_leader_harness_enabled": "false",
        "team_session_hitt_enabled": "false",
    }


def test_panel_exposes_session_control_defaults(monkeypatch):
    monkeypatch.setattr(config_service, "_read_raw_config", lambda: {})
    panel = config_service.get_panel()
    for key, expected in EXPECTED_DEFAULTS.items():
        assert panel[key] == expected


def test_keys_are_ui_only_yaml_keys():
    for key in TEAM_SESSION_CONTROL_DEFAULTS:
        assert key in CONFIG_YAML_KEYS
        assert key in WEB_UI_YAML_KEYS
        changes = ConfigChangeSet(env_updates={}, yaml_updated=[key])
        assert changes.reload_scopes == {"web_ui"}


@pytest.mark.parametrize("key", list(TEAM_SESSION_CONTROL_DEFAULTS))
@pytest.mark.parametrize("enabled", [False, True])
def test_update_round_trip_preserves_other_settings(monkeypatch, tmp_path, key, enabled):
    path = tmp_path / "config.yaml"
    path.write_text(
        "# user configuration\nexperimental:\n  task_asr_enabled: true\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(config, "CONFIG_YAML_PATH", path)
    config.update_team_session_control_in_config(key, enabled)
    text = path.read_text(encoding="utf-8")
    payload = yaml.safe_load(text)
    assert payload["experimental"][key] is enabled
    assert payload["experimental"]["task_asr_enabled"] is True
    assert "# user configuration" in text


def test_update_rejects_unknown_key(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "CONFIG_YAML_PATH", tmp_path / "config.yaml")
    with pytest.raises(ValueError):
        config.update_team_session_control_in_config("team_session_unknown", True)


def test_bundled_config_template_matches_defaults():
    raw = yaml.safe_load(
        (Path(__file__).resolve().parents[3] / "jiuwenswarm" / "resources" / "config.yaml").read_text(
            encoding="utf-8"
        )
    )
    assert flatten_team_session_control_for_config_panel(raw) == EXPECTED_DEFAULTS
