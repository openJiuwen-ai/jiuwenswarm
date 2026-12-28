# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import os
from unittest.mock import AsyncMock

import pytest
from dotenv import dotenv_values

from jiuwenswarm.common.config_panel import config_set_handlers
from jiuwenswarm.common.config_panel import tui_models_handlers as tui_handlers
from jiuwenswarm.server.control import config_service

_EMBED_ENV_KEYS = ("EMBED_ENABLED", "EMBED_API_BASE", "EMBED_MODEL", "EMBED_API_KEY")


@pytest.fixture(autouse=True)
def _restore_embed_env():
    """apply_config_payload mutates os.environ; restore it after each test."""
    previous = {key: os.environ.get(key) for key in _EMBED_ENV_KEYS}
    yield
    for key, value in previous.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value


def _isolate_panel(monkeypatch, tmp_path, env_text="", raw=None):
    env_file = tmp_path / ".env"
    env_file.write_text(env_text, encoding="utf-8")
    monkeypatch.setattr(config_service, "get_env_file", lambda: env_file)
    monkeypatch.setattr(config_service, "_read_raw_config", lambda: raw or {})


def test_panel_embed_enabled_defaults_to_true(monkeypatch, tmp_path):
    monkeypatch.delenv("EMBED_ENABLED", raising=False)
    _isolate_panel(monkeypatch, tmp_path)
    payload = config_service.get_panel()
    assert payload["embed_enabled"] == "true"


def test_panel_reads_embed_enabled_and_fields_from_env(monkeypatch, tmp_path):
    monkeypatch.delenv("EMBED_ENABLED", raising=False)
    _isolate_panel(
        monkeypatch,
        tmp_path,
        "EMBED_ENABLED=false\n"
        "EMBED_API_BASE=https://embed.example.test/v1\n"
        "EMBED_MODEL=text-embedding-test\n"
        "EMBED_API_KEY=secret\n",
    )
    payload = config_service.get_panel()
    assert payload["embed_enabled"] == "false"
    assert payload["embed_api_base"] == "https://embed.example.test/v1"
    assert payload["embed_model"] == "text-embedding-test"
    assert payload["embed_api_key"] == "secret"


def test_apply_config_payload_writes_embed_env(monkeypatch, tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text("", encoding="utf-8")
    monkeypatch.setattr(config_set_handlers, "ENV_FILE", env_file)
    monkeypatch.setattr(config_set_handlers, "_get_crypto_provider", lambda: None)
    monkeypatch.setattr(config_set_handlers, "get_config_raw", lambda: {})
    monkeypatch.setattr(config_set_handlers, "get_config", lambda: {})
    for key in ("EMBED_ENABLED", "EMBED_API_BASE", "EMBED_MODEL", "EMBED_API_KEY"):
        monkeypatch.delenv(key, raising=False)

    config_set_handlers.apply_config_payload(
        {
            "embed_enabled": "false",
            "embed_api_base": "https://embed.example.test/v1",
            "embed_model": "text-embedding-test",
            "embed_api_key": "secret",
        }
    )

    values = dotenv_values(env_file)
    assert values["EMBED_ENABLED"] == "false"
    assert values["EMBED_API_BASE"] == "https://embed.example.test/v1"
    assert values["EMBED_MODEL"] == "text-embedding-test"
    assert values["EMBED_API_KEY"] == "secret"


def test_clear_embed_fields_writes_empty_values(monkeypatch, tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text(
        "EMBED_ENABLED=false\nEMBED_API_BASE=https://a.test\nEMBED_MODEL=m\nEMBED_API_KEY=k\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(config_set_handlers, "ENV_FILE", env_file)
    monkeypatch.setattr(config_set_handlers, "_get_crypto_provider", lambda: None)
    monkeypatch.setattr(config_set_handlers, "get_config_raw", lambda: {})
    monkeypatch.setattr(config_set_handlers, "get_config", lambda: {})

    config_set_handlers.apply_config_payload(
        {
            "embed_enabled": "false",
            "embed_api_base": "",
            "embed_model": "",
            "embed_api_key": "",
        }
    )

    values = dotenv_values(env_file)
    assert values["EMBED_ENABLED"] == "false"
    assert values["EMBED_API_BASE"] == ""
    assert values["EMBED_MODEL"] == ""
    assert values["EMBED_API_KEY"] == ""


@pytest.mark.asyncio
async def test_tui_embed_enabled_switch_is_env_only(monkeypatch):
    monkeypatch.setattr(tui_handlers, "_get_crypto_provider", lambda: None)
    persisted: dict[str, str] = {}
    monkeypatch.setattr(
        tui_handlers, "persist_env_updates", lambda updates: persisted.update(updates)
    )
    monkeypatch.setattr(tui_handlers, "clear_agent_config_cache", AsyncMock())
    config_data: dict = {"embed": {"embed_enabled": "${EMBED_ENABLED:-true}"}}

    def fake_update_config(mutator):
        mutator(config_data)

    monkeypatch.setattr(tui_handlers, "update_config", fake_update_config)
    channel = AsyncMock()

    await tui_handlers.config_set_handler(
        channel,
        None,
        "req",
        {"embed_enabled": "false", "embed_model": "text-embedding-test"},
        None,
    )

    assert persisted["EMBED_ENABLED"] == "false"
    assert config_data["embed"]["embed_enabled"] == "${EMBED_ENABLED:-true}"
    assert config_data["embed"]["embed_model"] == "text-embedding-test"
    assert channel.send_response.call_args.kwargs["ok"] is True
