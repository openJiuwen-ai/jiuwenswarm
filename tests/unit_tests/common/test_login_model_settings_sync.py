"""Saved login-model windows must reach the config the Gateway builds models from."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

GATEWAY_CONFIG = """\
# Gateway-owned settings; the settings page never writes this file directly.
channels:
  web:
    send_file_allowed: true
logging:
  level: INFO
"""


def _gateway(tmp_path: Path) -> Path:
    target = tmp_path / "config-gateway.yaml"
    target.write_text(GATEWAY_CONFIG, encoding="utf-8")
    return target


@pytest.fixture
def saved_config(monkeypatch, tmp_path):
    from jiuwenswarm.common import config as config_module
    from jiuwenswarm.common import paths

    data: dict = {"models": {"defaults": [{"model_client_config": {"model_name": "deepseek"}}]}}
    gateway = _gateway(tmp_path)
    monkeypatch.setattr(config_module, "update_config", lambda mutate: mutate(data))
    monkeypatch.setattr(config_module, "get_config", lambda: data)
    monkeypatch.setattr(paths, "get_gateway_config_file", lambda *args, **kwargs: gateway)
    return data, gateway


def test_saved_windows_are_mirrored_into_the_gateway_config(saved_config):
    from jiuwenswarm.common.config import update_login_model_settings_in_config

    data, gateway = saved_config
    update_login_model_settings_in_config({"glm-5": 1048576, "kimi": 131072})

    written = yaml.safe_load(gateway.read_text(encoding="utf-8"))
    assert written["models"]["login_model_settings"] == {
        "glm-5": {"context_window": 1048576},
        "kimi": {"context_window": 131072},
    }
    # Gateway-owned sections and the round-trip comment survive.
    assert written["channels"] == {"web": {"send_file_allowed": True}}
    assert written["logging"] == {"level": "INFO"}
    assert "Gateway-owned settings" in gateway.read_text(encoding="utf-8")
    # The AgentServer config keeps the value it already persisted.
    assert data["models"]["login_model_settings"] == {
        "glm-5": {"context_window": 1048576},
        "kimi": {"context_window": 131072},
    }


def test_removing_every_window_drops_the_gateway_section(saved_config):
    from jiuwenswarm.common.config import update_login_model_settings_in_config

    data, gateway = saved_config
    update_login_model_settings_in_config({"glm-5": 1048576, "kimi": 131072})
    update_login_model_settings_in_config({"glm-5": None, "kimi": None})

    written = yaml.safe_load(gateway.read_text(encoding="utf-8"))
    assert "login_model_settings" not in (written.get("models") or {})
    assert written["channels"] == {"web": {"send_file_allowed": True}}
    assert "login_model_settings" not in data["models"]


def test_unchanged_windows_do_not_rewrite_the_gateway_config(saved_config):
    from jiuwenswarm.common.config import sync_login_model_settings_to_gateway_config

    _, gateway = saved_config
    sync_login_model_settings_to_gateway_config({"models": {"login_model_settings": {"glm-5": {"context_window": 1}}}})
    before = gateway.read_bytes()
    assert sync_login_model_settings_to_gateway_config(
        {"models": {"login_model_settings": {"glm-5": {"context_window": 1}}}}
    ) is False
    assert gateway.read_bytes() == before


def test_missing_gateway_config_is_never_created(saved_config, monkeypatch, tmp_path):
    from jiuwenswarm.common import config as config_module
    from jiuwenswarm.common import paths

    absent = tmp_path / "absent" / "config-gateway.yaml"
    monkeypatch.setattr(paths, "get_gateway_config_file", lambda *args, **kwargs: absent)

    assert config_module.sync_login_model_settings_to_gateway_config(
        {"models": {"login_model_settings": {"glm-5": {"context_window": 1}}}}
    ) is False
    assert not absent.exists()


@pytest.mark.parametrize(
    "settings,expected",
    [
        ({"glm-5": {"context_window": 131072}}, {"glm-5": {"context_window": 131072}}),
        ({"glm-5": {"context_window": "1M"}}, {"glm-5": {"context_window": 1048576}}),
        ({"glm-5": {"context_window": 0}}, {}),
        ({"glm-5": {"context_window": True}}, {}),
        ({"glm-5": "131072", "kimi": {"window": 1}, "": {"context_window": 2}}, {}),
    ],
)
def test_snapshot_keeps_only_usable_windows(settings, expected):
    from jiuwenswarm.common.config import login_model_settings_snapshot

    assert login_model_settings_snapshot({"models": {"login_model_settings": settings}}) == expected


def test_existing_gateway_config_picks_up_owned_keys(tmp_path):
    from jiuwenswarm.common import utils

    gateway = _gateway(tmp_path)
    template = tmp_path / "template.yaml"
    template.write_text("logging:\n  level: DEBUG\nmodels:\n  stream_idle_timeout: 180\n", encoding="utf-8")
    legacy = {
        "models": {"login_model_settings": {"glm-5": {"context_window": 1048576}}},
        "channels": {"web": {"send_file_allowed": False}},
    }

    utils._merge_existing_gateway_config(gateway, template, legacy)

    written = yaml.safe_load(gateway.read_text(encoding="utf-8"))
    # Owned key arrives, template key arrives, and the user's own value is untouched.
    assert written["models"]["login_model_settings"] == {"glm-5": {"context_window": 1048576}}
    assert written["models"]["stream_idle_timeout"] == 180
    assert written["channels"] == {"web": {"send_file_allowed": True}}
    assert written["logging"] == {"level": "INFO"}
