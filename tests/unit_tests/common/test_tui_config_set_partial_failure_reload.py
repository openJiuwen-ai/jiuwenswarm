# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""TUI config.set reloads committed YAML switches when the models/embed sync fails."""

from __future__ import annotations

import asyncio
import logging
from unittest.mock import AsyncMock

import pytest

from jiuwenswarm.common.config_panel import tui_models_handlers as handlers


@pytest.fixture
def failing_models_sync(monkeypatch):
    """Stub persistence so only the models/embed transaction fails."""
    monkeypatch.setattr(handlers, "_get_crypto_provider", lambda: None)
    monkeypatch.setattr(handlers, "persist_env_updates", lambda updates: None)
    # monkeypatch restores the original value even though the handler updates os.environ.
    monkeypatch.setenv("MODEL_NAME", "before-test")
    yaml_writes: list[bool] = []
    monkeypatch.setitem(
        handlers.CLI_CONFIG_YAML_SETTERS, "permissions_enabled", yaml_writes.append
    )

    def fail_update_config(mutator):
        raise OSError("simulated config.yaml write failure")

    monkeypatch.setattr(handlers, "update_config", fail_update_config)
    reload_mock = AsyncMock()
    monkeypatch.setattr(handlers, "clear_agent_config_cache", reload_mock)
    return yaml_writes, reload_mock


async def _config_set(params: dict) -> dict:
    channel = AsyncMock()
    await handlers.config_set_handler(channel, None, "req", params, None)
    await asyncio.sleep(0.01)  # let the fire-and-forget reload task run
    return channel.send_response.call_args.kwargs


def _assert_sync_failed_response(kwargs: dict) -> None:
    assert kwargs["ok"] is False
    assert kwargs["code"] == "CONFIG_SYNC_FAILED"
    assert kwargs["error"] == (
        "Failed to sync models/embed to config.yaml: simulated config.yaml write failure"
    )


@pytest.mark.asyncio
async def test_sync_failure_reloads_committed_yaml_switch(failing_models_sync):
    yaml_writes, reload_mock = failing_models_sync

    kwargs = await _config_set({"permissions_enabled": "true", "model": "glm-x"})

    _assert_sync_failed_response(kwargs)
    assert yaml_writes == [True]
    reload_mock.assert_awaited_once()


@pytest.mark.asyncio
async def test_sync_failure_without_yaml_switch_skips_reload(failing_models_sync):
    yaml_writes, reload_mock = failing_models_sync

    kwargs = await _config_set({"model": "glm-x"})

    _assert_sync_failed_response(kwargs)
    assert yaml_writes == []
    reload_mock.assert_not_awaited()


@pytest.mark.asyncio
async def test_sync_failure_reload_error_is_logged_not_raised(failing_models_sync, caplog):
    _, reload_mock = failing_models_sync
    reload_mock.side_effect = RuntimeError("agent server unavailable")

    with caplog.at_level(logging.WARNING):
        kwargs = await _config_set({"permissions_enabled": "true", "model": "glm-x"})

    _assert_sync_failed_response(kwargs)
    reload_mock.assert_awaited_once()
    assert "AGENT_RELOAD_CONFIG failed: agent server unavailable" in caplog.text


@pytest.mark.asyncio
async def test_invalid_language_rejects_before_writing_yaml_switches(failing_models_sync):
    yaml_writes, reload_mock = failing_models_sync

    kwargs = await _config_set({"permissions_enabled": "true", "preferred_language": "fr"})

    assert kwargs["ok"] is False
    assert kwargs["code"] == "BAD_REQUEST"
    assert kwargs["error"] == "preferred_language must be one of ['zh', 'en']"
    assert yaml_writes == []
    reload_mock.assert_not_awaited()
