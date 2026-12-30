# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from dotenv import dotenv_values

from jiuwenswarm.common.config_panel import config_set_handlers
from jiuwenswarm.server.control import config_service


def test_panel_shows_hub_address_saved_under_legacy_name(monkeypatch, tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text("TEAM_SKILLS_HUB_BASE_URL=https://hub.example.test\n", encoding="utf-8")
    monkeypatch.setattr(config_service, "get_env_file", lambda: env_file)
    monkeypatch.setattr(config_service, "_read_raw_config", lambda: {})
    monkeypatch.delenv("AGENTIC_HUB_BASE_URL", raising=False)
    monkeypatch.setenv("TEAM_SKILLS_HUB_BASE_URL", "https://hub.example.test")

    payload = config_service.get_panel()

    assert payload["teamskills_market_url"] == "https://hub.example.test"


def test_clearing_hub_address_also_blanks_legacy_name(monkeypatch, tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text("TEAM_SKILLS_HUB_BASE_URL=https://hub.example.test\n", encoding="utf-8")
    monkeypatch.setattr(config_set_handlers, "ENV_FILE", env_file)
    monkeypatch.setattr(config_set_handlers, "_get_crypto_provider", lambda: None)
    monkeypatch.setattr(config_set_handlers, "get_config_raw", lambda: {})
    monkeypatch.setattr(config_set_handlers, "get_config", lambda: {})
    monkeypatch.delenv("AGENTIC_HUB_BASE_URL", raising=False)
    monkeypatch.setenv("TEAM_SKILLS_HUB_BASE_URL", "https://hub.example.test")

    config_set_handlers.apply_config_payload({"teamskills_market_url": ""})

    values = dotenv_values(env_file)
    assert values["AGENTIC_HUB_BASE_URL"] == ""
    assert values["TEAM_SKILLS_HUB_BASE_URL"] == ""
