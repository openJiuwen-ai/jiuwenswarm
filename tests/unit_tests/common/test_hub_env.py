# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from jiuwenswarm.common.hub_env import hub_env, hub_env_update


def test_hub_env_prefers_current_name(monkeypatch):
    monkeypatch.setenv("AGENTIC_HUB_BASE_URL", "https://current.example.test")
    monkeypatch.setenv("TEAM_SKILLS_HUB_BASE_URL", "https://legacy.example.test")

    assert hub_env("AGENTIC_HUB_BASE_URL") == "https://current.example.test"


def test_hub_env_falls_back_to_legacy_name_then_default(monkeypatch):
    monkeypatch.setenv("AGENTIC_HUB_AUTH_MODE", "")
    monkeypatch.setenv("TEAM_SKILLS_HUB_AUTH_MODE", "keycloak")

    assert hub_env("AGENTIC_HUB_AUTH_MODE", "gitcode") == "keycloak"
    assert hub_env("AGENTIC_HUB_AUTH_MODE", "gitcode", environ={}) == "gitcode"


def test_hub_env_reads_other_names_as_is(monkeypatch):
    monkeypatch.setenv("SKILLHUB_OAUTH_BASE_URL", "https://oauth.example.test")

    assert hub_env("SKILLHUB_OAUTH_BASE_URL") == "https://oauth.example.test"


def test_hub_env_update_blanks_legacy_value_only_when_clearing(monkeypatch):
    monkeypatch.setenv("TEAM_SKILLS_HUB_BASE_URL", "https://legacy.example.test")

    assert hub_env_update("AGENTIC_HUB_BASE_URL", "https://current.example.test") == {
        "AGENTIC_HUB_BASE_URL": "https://current.example.test"
    }
    assert hub_env_update("AGENTIC_HUB_BASE_URL", "") == {
        "AGENTIC_HUB_BASE_URL": "",
        "TEAM_SKILLS_HUB_BASE_URL": "",
    }


def test_hub_env_update_leaves_unset_legacy_and_other_names_alone(monkeypatch):
    monkeypatch.delenv("TEAM_SKILLS_HUB_USER_TOKEN", raising=False)

    assert hub_env_update("AGENTIC_HUB_USER_TOKEN", "") == {"AGENTIC_HUB_USER_TOKEN": ""}
    assert hub_env_update("GITHUB_TOKEN", "") == {"GITHUB_TOKEN": ""}
