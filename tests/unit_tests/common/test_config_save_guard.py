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
    # 隔离写盘：守卫一旦回归而放行，也不允许改写本机真实 config.yaml。
    monkeypatch.setattr(handlers, "update_default_models_in_config", lambda *a, **k: None)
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


@pytest.mark.parametrize(
    "raw_config",
    [
        {},
        {"models": {}},
        {"models": {"defaults": []}},
        # get_default_models 的环境变量回退占位条目：字段全空，不算"已配置"
        {"models": {"defaults": [{"model_client_config": {"model_name": "", "api_key": ""}}]}},
        {"models": {"agentos": [{"model_client_config": {"model_name": ""}}]}},
    ],
)
def test_placeholder_only_config_counts_as_no_configured_models(raw_config):
    """空/占位配置不得被当成"已配置模型"，否则守卫退化为无条件拒绝空列表。"""
    assert handlers._has_configured_models(raw_config) is False


@pytest.mark.parametrize(
    "raw_config",
    [
        {"models": {"defaults": [{"model_client_config": {"model_name": "qwen3-4b"}}]}},
        {"models": {"defaults": [{"model_client_config": {"api_key": "sk-x"}}]}},
        {"models": {"default": {"model_client_config": {"model_name": "legacy"}}}},
        {"models": {"agentos": [{"model_client_config": {"model_name": "backup"}}]}},
    ],
)
def test_real_model_entry_counts_as_configured(raw_config):
    assert handlers._has_configured_models(raw_config) is True


def test_get_default_models_is_not_the_guard_basis():
    """回归护栏：守卫不得再依赖带环境变量回退的 get_default_models。"""
    assert not hasattr(handlers, "get_default_models")


@pytest.mark.asyncio
async def test_empty_models_list_cannot_wipe_configured_models(config_files, monkeypatch):
    written: list[object] = []
    monkeypatch.setattr(handlers, "build_models_defaults_from_frontend", lambda raw: [])
    monkeypatch.setattr(handlers, "get_config_raw", lambda: {
        "models": {"defaults": [{"model_client_config": {"model_name": "keep-me"}}]}
    })
    monkeypatch.setattr(
        handlers, "update_default_models_in_config", lambda models, *a, **k: written.append(models)
    )
    channel = SimpleNamespace(send_response=AsyncMock())

    await handlers.config_save_all_handler(
        channel, None, "save-empty-models", {"models": []}, None
    )

    response = channel.send_response.call_args.kwargs
    assert response["ok"] is False
    assert response["code"] == "BAD_REQUEST"
    assert "refusing to replace configured models" in response["error"]
    assert written == []
    assert config_files.read_text(encoding="utf-8") == "UNRELATED_SETTING=preserved\n"


@pytest.mark.asyncio
async def test_empty_models_list_is_accepted_when_nothing_is_configured(
    config_files, monkeypatch
):
    """全新安装（磁盘无模型、环境变量也空）时清空模型列表不该被拒。"""
    written: list[object] = []
    monkeypatch.setattr(handlers, "build_models_defaults_from_frontend", lambda raw: [])
    monkeypatch.setattr(
        handlers, "update_default_models_in_config", lambda models, *a, **k: written.append(models)
    )
    channel = SimpleNamespace(send_response=AsyncMock())

    await handlers.config_save_all_handler(
        channel, None, "save-empty-models-ok", {"models": []}, None
    )

    response = channel.send_response.call_args.kwargs
    assert response["ok"] is True, response
    assert written == [[]]
