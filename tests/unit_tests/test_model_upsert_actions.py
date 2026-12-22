# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""S2 write-protocol tests for models.upsert (field-level api_key_action).

``upsert_model_resource`` runs against a monkeypatched in-memory config, so
the tests stay pure pytest functions with tmp-free state.
"""

from copy import deepcopy
from types import SimpleNamespace

import pytest

from jiuwenswarm.common import config as config_module
from jiuwenswarm.common.config import upsert_model_resource
from jiuwenswarm.common.credentials.fields import CredentialFieldError
from jiuwenswarm.common.model_catalog import ModelCatalog


@pytest.fixture
def catalog_state(monkeypatch):
    state = {"models": {
        "defaults": [{
            "model_id": "mdl_a", "alias": "A",
            "model_client_config": {"model_name": "same", "client_provider": "OpenAI", "api_key": "enc:old"},
        }, {
            "model_id": "mdl_b", "alias": "B",
            "model_client_config": {"model_name": "same", "client_provider": "OpenAI"},
        }],
        "agentos": [{"model_id": "mdl_os", "model_client_config": {"model_name": "remote"}}],
        "groups": [],
    }}

    def update(mutator):
        candidate = deepcopy(state)
        result = mutator(candidate)
        if result is not None:
            state.clear()
            state.update(result)
        return deepcopy(state)

    monkeypatch.setattr(config_module, "update_config", update)
    monkeypatch.setattr(config_module, "get_config_raw", lambda: deepcopy(state))
    monkeypatch.setattr(config_module, "get_config", lambda: deepcopy(state))
    monkeypatch.setattr("jiuwenswarm.common.model_catalog.get_config", lambda: deepcopy(state))
    monkeypatch.setattr(ModelCatalog, "find_references", lambda *args, **kwargs: [])
    return state


@pytest.fixture
def crypto(monkeypatch):
    provider = SimpleNamespace(
        encrypt=lambda value: "enc:" + value,
        decrypt=lambda value: value.removeprefix("enc:"),
    )
    monkeypatch.setattr(config_module, "get_crypto_provider", lambda: provider)
    return provider


def test_keep_action_preserves_the_stored_ciphertext(catalog_state, crypto):
    saved = upsert_model_resource({
        "model_id": "mdl_a", "alias": "renamed",
        "model_client_config": {"api_key": "****", "api_key_action": "keep"},
    })
    assert saved["model_client_config"]["api_key"] == "enc:old"
    assert "api_key_action" not in saved["model_client_config"]


def test_keep_action_with_new_value_conflicts(catalog_state, crypto):
    with pytest.raises(CredentialFieldError) as caught:
        upsert_model_resource({
            "model_id": "mdl_a",
            "model_client_config": {"api_key": "sk-new", "api_key_action": "keep"},
        })
    assert caught.value.detail_key == "config.errors.credentialActionValueConflict"


def test_replace_action_encrypts_the_new_value(catalog_state, crypto):
    saved = upsert_model_resource({
        "model_id": "mdl_a",
        "model_client_config": {"api_key": "sk-rotated", "api_key_action": "replace"},
    })
    assert saved["model_client_config"]["api_key"] == "enc:sk-rotated"


def test_replace_action_rejects_mask_and_empty(catalog_state, crypto):
    for value in ("****", ""):
        with pytest.raises(CredentialFieldError) as caught:
            upsert_model_resource({
                "model_id": "mdl_a",
                "model_client_config": {"api_key": value, "api_key_action": "replace"},
            })
        assert caught.value.detail_key == "config.errors.credentialRequired"


def test_clear_action_deletes_the_declaration(catalog_state, crypto):
    saved = upsert_model_resource({
        "model_id": "mdl_a",
        "model_client_config": {"api_key": "whatever", "api_key_action": "clear"},
    })
    assert "api_key" not in saved["model_client_config"]
    stored = config_module.get_config_raw()["models"]["defaults"][0]
    assert "api_key" not in stored["model_client_config"]


def test_unknown_action_is_rejected(catalog_state, crypto):
    with pytest.raises(CredentialFieldError) as caught:
        upsert_model_resource({
            "model_id": "mdl_a",
            "model_client_config": {"api_key": "sk-new", "api_key_action": "drop"},
        })
    assert caught.value.detail_key == "config.errors.credentialActionInvalid"


def test_mask_without_action_keeps_the_stored_value(catalog_state, crypto):
    saved = upsert_model_resource({
        "model_id": "mdl_a", "alias": "renamed",
        "model_client_config": {"api_key": "****"},
    })
    assert saved["model_client_config"]["api_key"] == "enc:old"


def test_new_entry_rejects_placeholder_and_keep(catalog_state, crypto):
    with pytest.raises(CredentialFieldError) as masked:
        upsert_model_resource({
            "model_id": "mdl_new", "alias": "new",
            "model_client_config": {"model_name": "n", "client_provider": "OpenAI", "api_key": "****"},
        })
    assert masked.value.detail_key == "config.errors.credentialRequired"
    with pytest.raises(CredentialFieldError) as keep:
        upsert_model_resource({
            "model_id": "mdl_new2", "alias": "new-two",
            "model_client_config": {"model_name": "n", "client_provider": "OpenAI", "api_key_action": "keep"},
        })
    assert keep.value.detail_key == "config.errors.credentialKeepWithoutStored"


def test_new_entry_valid_credential_is_required_and_encrypted(catalog_state, crypto):
    saved = upsert_model_resource({
        "model_id": "mdl_new", "alias": "new",
        "model_client_config": {"model_name": "n", "client_provider": "OpenAI", "api_key": "sk-fresh"},
    })
    assert saved["model_client_config"]["api_key"] == "enc:sk-fresh"
