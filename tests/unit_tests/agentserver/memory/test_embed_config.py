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
    monkeypatch.setattr(
        embed_config_module,
        "_embed_config_db_cache",
        {"api_key": "k", "base_url": "u", "model": "m"},
    )
    config = embed_config_module.get_embed_config()
    assert config["enabled"] is True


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
