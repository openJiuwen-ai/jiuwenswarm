# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Explicit Client local model-sync purpose for ``models.list`` and local replace_all."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import yaml

pytest.importorskip("security_gateway")

from jiuwenswarm.common import config as config_module
from jiuwenswarm.common.config_panel import models_handlers
from jiuwenswarm.common.security import security_gateway as sg


@pytest.fixture(autouse=True)
def _sg_env(tmp_path, monkeypatch):
    monkeypatch.setenv("JIUWENSWARM_SECURITY_GATEWAY_ENABLED", "1")
    monkeypatch.setenv("JIUWENSWARM_SECURITY_GATEWAY_VAULT_DIR", str(tmp_path / "vault"))
    monkeypatch.delenv("JIUWENSWARM_SECURITY_GATEWAY_CRYPTO_MODE", raising=False)
    monkeypatch.delenv("JIUWENSWARM_RUNTIME_PROFILE", raising=False)
    sg.reset_security_gateway_for_tests()
    config_module._YAML_PARSE_CACHE.clear()
    yield
    sg.reset_security_gateway_for_tests()
    config_module._YAML_PARSE_CACHE.clear()


def _write_config(monkeypatch, path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    monkeypatch.setattr(config_module, "CONFIG_YAML_PATH", path)
    monkeypatch.setattr(config_module, "get_config_file", lambda: path)
    monkeypatch.setattr(config_module, "refresh_external_cli_state_sidecar", lambda *_a, **_k: None)
    config_module._YAML_PARSE_CACHE.clear()


def _cloud_model(model_id: str, api_base: str, api_key: str) -> dict:
    return {
        "model_id": model_id,
        "model_client_config": {
            "model_name": "cloud-model",
            "api_base": api_base,
            "client_provider": "OpenAI",
            "api_key": api_key,
        },
        "model_config_obj": {"temperature": 0.5},
    }


def _list_models(monkeypatch, params: dict) -> dict:
    channel = SimpleNamespace(send_response=AsyncMock())
    asyncio.run(models_handlers.models_list_handler(channel, SimpleNamespace(), "r", params, "s"))
    return channel.send_response.call_args.kwargs


def test_models_list_default_echoes_sg_reference_but_client_sync_purpose_resolves(tmp_path, monkeypatch):
    model_id = "mdl_cloud"
    api_base = "https://cloud.example/v1"
    reference = sg.put_secret(
        sg.record_id_for_model_api_key(model_id),
        "sk-cloud-secret",
        meta={"model_id": model_id, "api_base_hash": sg.api_base_hash(api_base)},
    )
    _write_config(
        monkeypatch,
        tmp_path / "cloud" / "config.yaml",
        {"models": {"defaults": [_cloud_model(model_id, api_base, reference)]}},
    )

    default_response = _list_models(monkeypatch, {})
    assert default_response["ok"]
    default_row = default_response["payload"]["models"][0]
    assert default_row["api_key"] == reference
    assert default_row["has_api_key"] is True

    other_purpose = _list_models(monkeypatch, {"purpose": "settings_page"})
    assert other_purpose["payload"]["models"][0]["api_key"] == reference

    sync_response = _list_models(monkeypatch, {"purpose": models_handlers.CLIENT_MODEL_SYNC_PURPOSE})
    assert sync_response["ok"]
    sync_row = sync_response["payload"]["models"][0]
    assert sync_row["api_key"] == "sk-cloud-secret"
    assert sync_row["has_api_key"] is True
    assert "sk-cloud-secret" not in yaml.safe_dump(sync_response["payload"].get("model_groups"))


def test_client_local_sync_round_trip_encrypts_in_local_vault(tmp_path, monkeypatch):
    model_id = "mdl_cloud"
    api_base = "https://cloud.example/v1"
    reference = sg.put_secret(
        sg.record_id_for_model_api_key(model_id),
        "sk-cloud-secret",
        meta={"model_id": model_id, "api_base_hash": sg.api_base_hash(api_base)},
    )
    _write_config(
        monkeypatch,
        tmp_path / "cloud" / "config.yaml",
        {"models": {"defaults": [_cloud_model(model_id, api_base, reference)]}},
    )

    sync_row = _list_models(
        monkeypatch, {"purpose": models_handlers.CLIENT_MODEL_SYNC_PURPOSE}
    )["payload"]["models"][0]
    assert sync_row["api_key"] == "sk-cloud-secret"

    # Client transformCloudModelsToLocal strips cloud identity fields before replace_all.
    local_row = {
        key: value
        for key, value in sync_row.items()
        if key not in {"model_id", "origin_index", "has_api_key", "original_model_name"}
    }
    local_row["is_agentos"] = False
    local_row["is_default"] = True

    local_config = tmp_path / "local" / "config.yaml"
    _write_config(monkeypatch, local_config, {"models": {"defaults": []}})
    channel = SimpleNamespace(send_response=AsyncMock())
    asyncio.run(
        models_handlers.models_replace_all_handler(
            channel,
            SimpleNamespace(),
            "r",
            {"models": [local_row]},
            "s",
            on_config_saved=lambda *_a, **_k: True,
        )
    )
    response = channel.send_response.call_args.kwargs
    assert response["ok"], response

    stored = yaml.safe_load(local_config.read_text(encoding="utf-8"))["models"]["defaults"][0]
    local_model_id = stored["model_id"]
    stored_ref = stored["model_client_config"]["api_key"]
    assert stored_ref == sg.reference_for_record(sg.record_id_for_model_api_key(local_model_id))
    assert stored_ref != reference
    assert stored_ref != "sk-cloud-secret"
    assert (
        sg.get_secret(
            stored_ref,
            expected_model_id=local_model_id,
            expected_api_base=api_base,
        )
        == "sk-cloud-secret"
    )

    # Settings-page readback of the local config still echoes the local reference.
    readback = _list_models(monkeypatch, {})
    assert readback["payload"]["models"][0]["api_key"] == stored_ref
    assert readback["payload"]["models"][0]["has_api_key"] is True


def test_client_sync_purpose_never_returns_login_model_credentials(monkeypatch):
    login_entry = {
        "model_id": "mdl_login",
        "source": "huawei-maas-login",
        "model_client_config": {
            "model_name": "login-model",
            "api_base": "https://login.example/v1",
            "client_provider": "OpenAI",
            "api_key": "sk-login-internal",
        },
        "model_config_obj": {},
    }
    monkeypatch.setattr(models_handlers, "get_available_models", lambda _config, _session: [login_entry])
    monkeypatch.setattr(models_handlers, "raw_model_credential_references_by_id", lambda: {})
    monkeypatch.setattr(models_handlers, "get_config", lambda: {"models": {}})
    channel = SimpleNamespace(send_response=AsyncMock())
    ws = SimpleNamespace(_jiuwen_auth_session="session-1")
    asyncio.run(
        models_handlers.models_list_handler(
            channel,
            ws,
            "r",
            {"purpose": models_handlers.CLIENT_MODEL_SYNC_PURPOSE},
            "session-1",
        )
    )
    response = channel.send_response.call_args.kwargs
    assert response["ok"]
    row = response["payload"]["models"][0]
    assert row["api_key"] == ""
    assert row["has_api_key"] is True


def test_config_adapter_preserves_explicit_client_sync_purpose(tmp_path, monkeypatch):
    from jiuwenswarm.common.schema.agent import AgentRequest
    from jiuwenswarm.common.schema.message import ReqMethod
    from jiuwenswarm.server.runtime.gateway_adapter.config_adapter import ConfigAdapter

    model_id = "mdl_cloud"
    api_base = "https://cloud.example/v1"
    reference = sg.put_secret(
        sg.record_id_for_model_api_key(model_id),
        "sk-cloud-secret",
        meta={"model_id": model_id, "api_base_hash": sg.api_base_hash(api_base)},
    )
    _write_config(
        monkeypatch,
        tmp_path / "cloud" / "config.yaml",
        {"models": {"defaults": [_cloud_model(model_id, api_base, reference)]}},
    )

    async def _handle(params: dict):
        request = AgentRequest(
            request_id="r",
            channel_id="web",
            req_method=ReqMethod.MODELS_LIST,
            params=params,
        )
        return await ConfigAdapter().handle(request)

    default_response = asyncio.run(_handle({}))
    assert default_response.ok
    assert default_response.payload["models"][0]["api_key"] == reference
    sync_response = asyncio.run(_handle({"purpose": models_handlers.CLIENT_MODEL_SYNC_PURPOSE}))
    assert sync_response.ok
    assert sync_response.payload["models"][0]["api_key"] == "sk-cloud-secret"


def test_client_sync_purpose_fails_closed_when_cloud_reference_cannot_resolve(tmp_path, monkeypatch):
    model_id = "mdl_missing"
    api_base = "https://cloud.example/v1"
    missing_ref = sg.reference_for_record(sg.record_id_for_model_api_key(model_id))
    _write_config(
        monkeypatch,
        tmp_path / "cloud" / "config.yaml",
        {"models": {"defaults": [_cloud_model(model_id, api_base, missing_ref)]}},
    )

    default_row = _list_models(monkeypatch, {})["payload"]["models"][0]
    assert default_row["api_key"] == missing_ref
    sync_row = _list_models(
        monkeypatch, {"purpose": models_handlers.CLIENT_MODEL_SYNC_PURPOSE}
    )["payload"]["models"][0]
    assert sync_row["api_key"] == ""
    assert sync_row["has_api_key"] is False


def test_client_sync_purpose_never_returns_imported_model_credentials(monkeypatch):
    imported_entry = {
        "model_id": "mdl_imported",
        "imported_model": True,
        "model_client_config": {
            "model_name": "imported-model",
            "api_base": "https://imported.example/v1",
            "client_provider": "OpenAI",
            "api_key": "sk-imported-internal",
        },
        "model_config_obj": {},
    }
    monkeypatch.setattr(models_handlers, "get_default_models", lambda _config: [imported_entry])
    monkeypatch.setattr(models_handlers, "raw_model_credential_references_by_id", lambda: {})
    monkeypatch.setattr(models_handlers, "get_config", lambda: {"models": {}})
    channel = SimpleNamespace(send_response=AsyncMock())
    asyncio.run(
        models_handlers.models_list_handler(
            channel,
            SimpleNamespace(),
            "r",
            {"purpose": models_handlers.CLIENT_MODEL_SYNC_PURPOSE},
            "s",
        )
    )
    response = channel.send_response.call_args.kwargs
    assert response["ok"]
    row = response["payload"]["models"][0]
    assert row["api_key"] == ""
    assert row["imported_model"] is True
