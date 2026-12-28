# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Tests for the vector model enabled switch."""

import asyncio

import pytest

from jiuwenswarm.agents.harness.common.memory import config as embed_config_module
from jiuwenswarm.agents.harness.common.memory.embeddings import (
    MockEmbeddingProvider,
    OpenAICompatibleEmbeddingProvider,
    create_embedding_provider,
)


@pytest.fixture(autouse=True)
def _reset_embed_cache(monkeypatch):
    monkeypatch.setattr(embed_config_module, "_embed_config_db_cache", None)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (True, True),
        (False, False),
        ("false", False),
        (" FALSE ", False),
        ("0", False),
        ("off", False),
        ("disabled", False),
        ("true", True),
        ("1", True),
        ("", True),
        (None, True),
    ],
)
def test_parse_embed_enabled(value, expected):
    assert embed_config_module._parse_embed_enabled(value, True) is expected


def test_get_embed_config_defaults_enabled_to_true(monkeypatch):
    monkeypatch.setattr(
        embed_config_module,
        "_load_config",
        lambda: {"embed": {"embed_api_key": "k", "embed_base_url": "u", "embed_model": "m"}},
    )
    assert embed_config_module.get_embed_config() == {
        "enabled": True,
        "api_key": "k",
        "base_url": "u",
        "model": "m",
    }


def test_get_embed_config_reads_disabled_switch(monkeypatch):
    monkeypatch.setattr(
        embed_config_module,
        "_load_config",
        lambda: {"embed": {"embed_enabled": "false", "embed_model": "m"}},
    )
    config = embed_config_module.get_embed_config()
    assert config["enabled"] is False
    assert embed_config_module.is_embed_enabled(config) is False


def test_get_embed_config_reads_disabled_env_for_legacy_yaml(monkeypatch):
    monkeypatch.setenv("EMBED_ENABLED", "false")
    monkeypatch.setattr(
        embed_config_module,
        "_load_config",
        lambda: {"embed": {"embed_model": "m"}},
    )
    assert embed_config_module.get_embed_config()["enabled"] is False


def test_is_embed_enabled_accepts_raw_yaml_section(monkeypatch):
    monkeypatch.delenv("EMBED_ENABLED", raising=False)
    assert embed_config_module.is_embed_enabled({"embed_enabled": "false"}) is False
    assert embed_config_module.is_embed_enabled({"embed_model": "m"}) is True
    monkeypatch.setenv("EMBED_ENABLED", "false")
    assert embed_config_module.is_embed_enabled({"embed_model": "m"}) is False


def test_get_embed_config_db_cache_defaults_enabled_to_true(monkeypatch):
    monkeypatch.delenv("EMBED_ENABLED", raising=False)
    monkeypatch.setattr(embed_config_module, "_load_config", lambda: {})
    monkeypatch.setattr(
        embed_config_module,
        "_embed_config_db_cache",
        {"api_key": "k", "base_url": "u", "model": "m"},
    )
    config = embed_config_module.get_embed_config()
    assert config["enabled"] is True


def test_get_embed_config_db_cache_respects_disabled_env(monkeypatch):
    monkeypatch.setenv("EMBED_ENABLED", "false")
    monkeypatch.setattr(embed_config_module, "_load_config", lambda: {})
    monkeypatch.setattr(
        embed_config_module,
        "_embed_config_db_cache",
        {"api_key": "db-key", "base_url": "https://db.test", "model": "db-model"},
    )
    config = embed_config_module.get_embed_config()
    assert config["enabled"] is False
    assert config["api_key"] == "db-key"
    assert embed_config_module.is_embed_enabled(config) is False


def test_get_embed_config_db_cache_respects_yaml_switch(monkeypatch):
    monkeypatch.delenv("EMBED_ENABLED", raising=False)
    monkeypatch.setattr(
        embed_config_module,
        "_load_config",
        lambda: {"embed": {"embed_enabled": "false"}},
    )
    monkeypatch.setattr(
        embed_config_module,
        "_embed_config_db_cache",
        {"api_key": "db-key", "base_url": "https://db.test", "model": "db-model"},
    )
    assert embed_config_module.get_embed_config()["enabled"] is False


def test_multimodal_vision_config_is_independent_of_vector_switch(monkeypatch):
    from jiuwenswarm.agents.harness.common.tools import multimodal_config

    monkeypatch.setenv("EMBED_ENABLED", "false")
    monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)
    embed = {
        "embed_enabled": "false",
        "embed_api_key": "embed-key",
        "embed_api_base": "https://embed.test",
        "vision_model": "embed-vision-model",
    }
    config = {
        "embed": embed,
        "models": {
            "vision": {
                "enabled": True,
                "model_client_config": {
                    "api_key": "vision-key",
                    "api_base": "https://vision.test/v1",
                    "model_name": "vision-model",
                    "client_provider": "OpenAI",
                },
            }
        },
    }

    resolved = multimodal_config.resolve_multimodal_connection(config, "vision")
    assert resolved["api_key"] == "vision-key"
    assert resolved["api_base"] == "https://vision.test/v1"
    assert resolved["model_name"] == "vision-model"
    assert multimodal_config.multimodal_model_enabled(config, "vision") is True

    embed_only = multimodal_config.resolve_multimodal_connection({"embed": embed}, "vision")
    assert embed_only["api_key"] == ""
    assert embed_only["api_base"] == ""
    assert embed_only["model_name"] == ""


def test_apply_ce_defaults_skips_hardcoded_embedding_model_when_disabled(monkeypatch):
    from jiuwenswarm.agents.harness.common.tools import task_tools
    from jiuwenswarm.common import config as common_config

    values = {}

    class _FakeCEConfig:
        def set_value(self, key, value):
            values[key] = value

    monkeypatch.setattr(task_tools, "_ce_config", _FakeCEConfig())
    monkeypatch.setattr(common_config, "get_config", lambda: {"embed": {"embed_enabled": "false"}})
    monkeypatch.delenv("EMBEDDING_MODEL", raising=False)
    monkeypatch.delenv("EMBED_MODEL", raising=False)

    task_tools._apply_ce_defaults()

    assert "EMBEDDING_MODEL" not in values


def test_apply_ce_defaults_keeps_default_embedding_model_when_enabled(monkeypatch):
    from jiuwenswarm.agents.harness.common.tools import task_tools
    from jiuwenswarm.common import config as common_config

    values = {}

    class _FakeCEConfig:
        def set_value(self, key, value):
            values[key] = value

    monkeypatch.setattr(task_tools, "_ce_config", _FakeCEConfig())
    monkeypatch.setattr(common_config, "get_config", lambda: {"embed": {"embed_enabled": "true"}})
    monkeypatch.delenv("EMBEDDING_MODEL", raising=False)
    monkeypatch.delenv("EMBED_MODEL", raising=False)

    task_tools._apply_ce_defaults()

    assert values["EMBEDDING_MODEL"] == "text-embedding-3-small"


def test_disabled_embedding_ignores_env_and_falls_back_to_mock(monkeypatch):
    monkeypatch.setenv("EMBED_API_KEY", "env-key")
    monkeypatch.setenv("EMBED_MODEL", "env-model")
    monkeypatch.setenv("EMBED_BASE_URL", "https://env.example.test")
    monkeypatch.setattr(
        embed_config_module,
        "get_embed_config",
        lambda: {"enabled": False, "api_key": "cfg-key", "base_url": "https://cfg.test", "model": "cfg-model"},
    )
    provider = asyncio.run(create_embedding_provider())
    assert isinstance(provider, MockEmbeddingProvider)
    direct = OpenAICompatibleEmbeddingProvider()
    assert direct.api_key == ""
    assert direct.model == ""
    assert direct.base_url == ""


def test_enabled_embedding_still_uses_configured_credentials(monkeypatch):
    monkeypatch.delenv("EMBED_API_KEY", raising=False)
    monkeypatch.delenv("EMBED_KEY", raising=False)
    monkeypatch.setattr(
        embed_config_module,
        "get_embed_config",
        lambda: {"enabled": True, "api_key": "cfg-key", "base_url": "https://cfg.test", "model": "cfg-model"},
    )
    provider = asyncio.run(create_embedding_provider())
    assert isinstance(provider, OpenAICompatibleEmbeddingProvider)
    assert provider.api_key == "cfg-key"
    assert provider.base_url == "https://cfg.test"
    assert provider.model == "cfg-model"
