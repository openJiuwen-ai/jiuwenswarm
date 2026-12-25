# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""config.save_all must not overwrite on-disk configuration from stale defaults."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from jiuwenswarm.common.config_panel import config_set_handlers as handlers


@pytest.fixture
def config_files(monkeypatch, tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text("UNRELATED_SETTING=preserved\n", encoding="utf-8")
    (tmp_path / "config.yaml").write_text("models: {}\n", encoding="utf-8")
    monkeypatch.setattr(handlers, "ENV_FILE", env_file)
    monkeypatch.setattr(handlers, "get_config_raw", lambda: {})
    monkeypatch.setattr(handlers, "get_config", lambda: {})
    monkeypatch.setattr(handlers, "_get_crypto_provider", lambda: None)
    return env_file


@pytest.mark.asyncio
async def test_save_all_with_stale_revision_is_rejected(config_files):
    channel = SimpleNamespace(send_response=AsyncMock())

    await handlers.config_save_all_handler(
        channel, None, "save-stale", {"config": {"free_search_ddg_enabled": "true"}, "config_revision": "stale"}, None,
    )

    response = channel.send_response.call_args.kwargs
    assert response["ok"] is False
    assert response["code"] == "CONFLICT"
    assert config_files.read_text(encoding="utf-8") == "UNRELATED_SETTING=preserved\n"


@pytest.mark.asyncio
async def test_default_snapshot_cannot_blank_existing_values(config_files, monkeypatch):
    first_key, first_env = next(iter(handlers.CONFIG_SET_ENV_MAP.items()))
    monkeypatch.setenv(first_env, "configured-value")
    snapshot = {key: "" for key in handlers.CONFIG_SET_ENV_MAP}
    channel = SimpleNamespace(send_response=AsyncMock())

    await handlers.config_save_all_handler(channel, None, "save-defaults", {"config": snapshot}, None)

    response = channel.send_response.call_args.kwargs
    assert response["ok"] is False
    assert response["code"] == "BAD_REQUEST"
    assert first_key in response["error"]
    assert config_files.read_text(encoding="utf-8") == "UNRELATED_SETTING=preserved\n"


@pytest.mark.asyncio
async def test_config_get_exposes_revision_that_matches_disk(config_files):
    channel = SimpleNamespace(send_response=AsyncMock())
    await handlers.config_get_handler(channel, None, "get", {}, None)
    payload = channel.send_response.call_args.kwargs["payload"]
    assert payload["config_revision"] == handlers._config_revision()
    assert payload["config_revision"]


def test_empty_models_guard_uses_the_real_default_model_reader():
    """The empty-models guard must read on-disk defaults, not raise NameError."""
    from jiuwenswarm.common import config as config_module

    assert handlers.get_default_models is config_module.get_default_models


@pytest.mark.asyncio
async def test_empty_models_list_cannot_wipe_configured_models(
    config_files, monkeypatch
):
    monkeypatch.setattr(handlers, "build_models_defaults_from_frontend", lambda raw: [])
    monkeypatch.setattr(
        handlers, "get_default_models", lambda raw=None: [{"name": "keep-me"}]
    )
    channel = SimpleNamespace(send_response=AsyncMock())

    await handlers.config_save_all_handler(
        channel, None, "save-empty-models", {"models": []}, None
    )

    response = channel.send_response.call_args.kwargs
    assert response["ok"] is False
    assert response["code"] == "BAD_REQUEST"
    assert "refusing to replace configured models" in response["error"]
    assert config_files.read_text(encoding="utf-8") == "UNRELATED_SETTING=preserved\n"
