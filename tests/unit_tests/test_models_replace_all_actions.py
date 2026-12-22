# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""S2 write-protocol tests for the models domain (MODELS_REPLACE_ALL).

Covers the field-level ``api_key_action`` tri-state, old-client
compatibility (missing / empty / mask values keep the stored declaration),
new-entry required-credential validation and whole-batch identity checks.
The merge helper is a pure function, so all tests are plain pytest functions.
"""

import pytest

from jiuwenswarm.common.config_panel import models_handlers
from jiuwenswarm.common.config_panel.models_handlers import (
    ConfigPanelBadRequest,
    _merge_models_for_replace_all,
    build_models_defaults_from_frontend,
)
from jiuwenswarm.common.credentials.fields import CredentialFieldError


class _StubCrypto:
    """Predictable crypto stub: encrypt(s) -> 'enc:' + s."""

    @staticmethod
    def encrypt(value: str) -> str:
        return f"enc:{value}"

    @staticmethod
    def decrypt(value: str) -> str:
        return value.removeprefix("enc:")


def _raw_entry(api_key: str = "${API_KEY}") -> dict:
    """A persisted YAML entry using placeholders."""
    return {
        "model_client_config": {
            "api_base": "${API_BASE:-https://api.example.com}",
            "api_key": api_key,
            "model_name": "gpt-4o",
            "client_provider": "OpenAI",
            "timeout": 1800,
            "verify_ssl": False,
            "custom_headers": {"X-Trace-Id": "abc", "Authorization": "Bearer raw-stored"},
        },
        "model_config_obj": {"temperature": 0.95},
        "is_default": True,
        "alias": "gpt",
    }


def _resolved_entry(raw: dict, *, api_key_plain: str, api_base: str = "https://api.example.com") -> dict:
    raw_mcc = raw["model_client_config"]
    return {
        "model_client_config": {
            "api_base": api_base,
            "api_key": api_key_plain,
            "model_name": raw_mcc["model_name"],
            "client_provider": raw_mcc["client_provider"],
            "timeout": raw_mcc["timeout"],
            "verify_ssl": raw_mcc["verify_ssl"],
            "custom_headers": {
                "X-Trace-Id": "abc",
                "Authorization": "Bearer resolved-plain",
            },
        },
        "model_config_obj": dict(raw["model_config_obj"]),
        "is_default": raw["is_default"],
        "alias": raw["alias"],
    }


def _parsed_item(**overrides) -> dict:
    item = {
        "model_name": "gpt-4o",
        "api_base": "https://api.example.com",
        "api_key": "sk-real-secret",
        "api_key_provided": True,
        "api_key_action": None,
        "model_provider": "OpenAI",
        "temperature": 0.95,
        "is_default": True,
        "alias": "gpt",
        "origin_index": 0,
    }
    item.update(overrides)
    return item


# --- three-state actions ----------------------------------------------------- #

def test_keep_action_preserves_stored_placeholder():
    raw = _raw_entry("${API_KEY}")
    resolved = _resolved_entry(raw, api_key_plain="sk-real-secret")
    out = _merge_models_for_replace_all(
        [_parsed_item(api_key="", api_key_action="keep")], [raw], [resolved], crypto=_StubCrypto()
    )
    assert out[0]["model_client_config"]["api_key"] == "${API_KEY}"


def test_keep_action_preserves_stored_ciphertext_and_reference():
    raw = _raw_entry("ENC::stored-cipher")
    resolved = _resolved_entry(raw, api_key_plain="sk-real-secret")
    out = _merge_models_for_replace_all(
        [_parsed_item(api_key="****", api_key_action="keep")], [raw], [resolved], crypto=_StubCrypto()
    )
    assert out[0]["model_client_config"]["api_key"] == "ENC::stored-cipher"

    raw_ref = _raw_entry("exec:op read k")
    resolved_ref = _resolved_entry(raw_ref, api_key_plain="sk-resolved")
    out_ref = _merge_models_for_replace_all(
        [_parsed_item(api_key="", api_key_action="keep")], [raw_ref], [resolved_ref], crypto=_StubCrypto()
    )
    assert out_ref[0]["model_client_config"]["api_key"] == "exec:op read k"


def test_replace_action_writes_encrypted_new_value():
    raw = _raw_entry("ENC::old")
    resolved = _resolved_entry(raw, api_key_plain="sk-old-plain")
    out = _merge_models_for_replace_all(
        [_parsed_item(api_key="sk-brand-new", api_key_action="replace")], [raw], [resolved], crypto=_StubCrypto()
    )
    assert out[0]["model_client_config"]["api_key"] == "enc:sk-brand-new"


def test_replace_action_with_unchanged_value_keeps_raw():
    raw = _raw_entry("${API_KEY}")
    resolved = _resolved_entry(raw, api_key_plain="sk-real-secret")
    out = _merge_models_for_replace_all(
        [_parsed_item(api_key="sk-real-secret", api_key_action="replace")], [raw], [resolved], crypto=_StubCrypto()
    )
    assert out[0]["model_client_config"]["api_key"] == "${API_KEY}"


def test_replace_action_without_value_is_rejected():
    raw = _raw_entry("${API_KEY}")
    resolved = _resolved_entry(raw, api_key_plain="sk-real-secret")
    with pytest.raises(CredentialFieldError):
        _merge_models_for_replace_all(
            [_parsed_item(api_key="", api_key_action="replace")], [raw], [resolved], crypto=_StubCrypto()
        )


def test_keep_action_with_new_value_conflicts_in_build():
    item = dict(_parsed_item(api_key="sk-new", api_key_action="keep"), origin_index=0)
    raw = [_raw_entry("${API_KEY}")]
    with pytest.raises(CredentialFieldError) as excinfo:
        build_models_defaults_from_frontend([item])
    assert "keep" in str(excinfo.value)


def test_clear_action_on_openai_account_provider_pops_declaration():
    raw = _raw_entry("ENC::old")
    resolved = _resolved_entry(raw, api_key_plain="sk-old")
    out = _merge_models_for_replace_all(
        [_parsed_item(api_key="", api_key_action="clear", model_provider="OpenAIAccount")],
        [raw],
        [resolved],
        crypto=_StubCrypto(),
    )
    assert "api_key" not in out[0]["model_client_config"]


def test_clear_action_on_required_provider_is_rejected():
    raw = _raw_entry("ENC::old")
    resolved = _resolved_entry(raw, api_key_plain="sk-old")
    with pytest.raises(CredentialFieldError):
        _merge_models_for_replace_all(
            [_parsed_item(api_key="", api_key_action="clear", model_provider="OpenAI")],
            [raw],
            [resolved],
            crypto=_StubCrypto(),
        )


def test_unknown_action_is_rejected_in_build():
    item = dict(_parsed_item(api_key="sk-new", api_key_action="drop"), origin_index=0)
    with pytest.raises(CredentialFieldError):
        build_models_defaults_from_frontend([item])


# --- old-client compatibility (no action) ------------------------------------- #

def test_no_action_mask_value_keeps_raw():
    raw = _raw_entry("ENC::stored")
    resolved = _resolved_entry(raw, api_key_plain="sk-real-secret")
    for mask in ("****", "******"):
        out = _merge_models_for_replace_all(
            [_parsed_item(api_key=mask)], [raw], [resolved], crypto=_StubCrypto()
        )
        assert out[0]["model_client_config"]["api_key"] == "ENC::stored"


def test_no_action_empty_value_keeps_raw():
    """Empty no longer clears an existing declaration; clear is explicit."""
    raw = _raw_entry("ENC::stored")
    resolved = _resolved_entry(raw, api_key_plain="sk-real-secret")
    out = _merge_models_for_replace_all(
        [_parsed_item(api_key="")], [raw], [resolved], crypto=_StubCrypto()
    )
    assert out[0]["model_client_config"]["api_key"] == "ENC::stored"


def test_no_action_changed_plaintext_still_replaces():
    raw = _raw_entry("ENC::stored")
    resolved = _resolved_entry(raw, api_key_plain="sk-real-secret")
    out = _merge_models_for_replace_all(
        [_parsed_item(api_key="sk-changed")], [raw], [resolved], crypto=_StubCrypto()
    )
    assert out[0]["model_client_config"]["api_key"] == "enc:sk-changed"


def test_exec_reference_round_trip_stays_verbatim():
    raw = _raw_entry("exec:op read k")
    resolved = _resolved_entry(raw, api_key_plain="sk-resolved")
    out = _merge_models_for_replace_all(
        [_parsed_item(api_key="exec:op read k")], [raw], [resolved], crypto=_StubCrypto()
    )
    assert out[0]["model_client_config"]["api_key"] == "exec:op read k"


# --- custom_headers masking round trip ---------------------------------------- #

def test_masked_custom_header_value_keeps_raw_declaration():
    raw = _raw_entry()
    resolved = _resolved_entry(raw, api_key_plain="sk-real-secret")
    out = _merge_models_for_replace_all(
        [_parsed_item(
            api_key="sk-real-secret",
            custom_headers={"X-Trace-Id": "abc", "Authorization": "****"},
        )],
        [raw],
        [resolved],
        crypto=_StubCrypto(),
    )
    assert out[0]["model_client_config"]["custom_headers"]["Authorization"] == "Bearer raw-stored"
    assert out[0]["model_client_config"]["custom_headers"]["X-Trace-Id"] == "abc"


def test_changed_custom_header_value_is_written():
    raw = _raw_entry()
    resolved = _resolved_entry(raw, api_key_plain="sk-real-secret")
    out = _merge_models_for_replace_all(
        [_parsed_item(
            api_key="sk-real-secret",
            custom_headers={"X-Trace-Id": "changed"},
        )],
        [raw],
        [resolved],
        crypto=_StubCrypto(),
    )
    assert out[0]["model_client_config"]["custom_headers"]["X-Trace-Id"] == "changed"


# --- whole-batch identity checks ----------------------------------------------- #

def test_unknown_model_id_rejects_the_batch():
    raw = [_raw_entry()]
    raw[0]["model_id"] = "mdl-1"
    resolved = [_resolved_entry(raw[0], api_key_plain="sk-real-secret")]
    with pytest.raises(CredentialFieldError):
        _merge_models_for_replace_all(
            [_parsed_item(model_id="mdl-gone", origin_index=0)], raw, resolved, crypto=_StubCrypto()
        )


def test_duplicate_model_id_rejects_the_batch():
    raw = [_raw_entry(), _raw_entry()]
    raw[0]["model_id"] = "mdl-1"
    raw[1]["model_id"] = "mdl-1"
    resolved = [_resolved_entry(raw[0], api_key_plain="sk-1"), _resolved_entry(raw[1], api_key_plain="sk-2")]
    with pytest.raises(CredentialFieldError):
        _merge_models_for_replace_all(
            [
                _parsed_item(model_id="mdl-1", origin_index=0),
                _parsed_item(model_id="mdl-1", origin_index=1),
            ],
            raw,
            resolved,
            crypto=_StubCrypto(),
        )


def test_stale_origin_index_conflict_rejects_the_batch():
    """Reorder / concurrent modification: origin_index disagrees with model_id."""
    raw = [_raw_entry(), _raw_entry()]
    raw[0]["model_id"] = "mdl-1"
    raw[1]["model_id"] = "mdl-2"
    resolved = [_resolved_entry(raw[0], api_key_plain="sk-1"), _resolved_entry(raw[1], api_key_plain="sk-2")]
    with pytest.raises(CredentialFieldError):
        _merge_models_for_replace_all(
            [_parsed_item(model_id="mdl-1", origin_index=1)], raw, resolved, crypto=_StubCrypto()
        )


def test_model_id_match_survives_reordered_persisted_list():
    """model_id matching keeps the merge correct when rows were reordered."""
    raw = [_raw_entry("ENC::b"), _raw_entry("ENC::a")]
    raw[0]["model_id"] = "mdl-b"
    raw[1]["model_id"] = "mdl-a"
    resolved = [_resolved_entry(raw[0], api_key_plain="sk-b"), _resolved_entry(raw[1], api_key_plain="sk-a")]
    out = _merge_models_for_replace_all(
        [
            _parsed_item(model_id="mdl-a", origin_index=None, api_key="sk-a"),
            _parsed_item(model_id="mdl-b", origin_index=None, api_key="sk-b"),
        ],
        raw,
        resolved,
        crypto=_StubCrypto(),
    )
    assert out[0]["model_client_config"]["api_key"] == "ENC::a"
    assert out[1]["model_client_config"]["api_key"] == "ENC::b"


# --- new-entry required credential ---------------------------------------------- #

def _write_models_stub(raw_defaults, monkeypatch):
    monkeypatch.setattr(models_handlers, "_get_crypto_provider", lambda: _StubCrypto())
    monkeypatch.setattr(models_handlers, "get_config_raw", lambda: {"models": {"defaults": raw_defaults}})
    monkeypatch.setattr(models_handlers, "get_default_models", lambda: [
        _resolved_entry(entry, api_key_plain="sk-stored") for entry in raw_defaults
    ])


def test_new_entry_with_mask_is_rejected(monkeypatch):
    _write_models_stub([], monkeypatch)
    item = dict(_parsed_item(origin_index=None, api_key="****", model_provider="OpenAI"))
    with pytest.raises(CredentialFieldError):
        build_models_defaults_from_frontend([item])


def test_new_entry_with_empty_value_is_rejected(monkeypatch):
    _write_models_stub([], monkeypatch)
    item = dict(_parsed_item(origin_index=None, api_key="", model_provider="OpenAI"))
    with pytest.raises(ConfigPanelBadRequest):
        build_models_defaults_from_frontend([item])


def test_new_entry_keep_action_is_rejected(monkeypatch):
    """A new record has no stored declaration to inherit."""
    _write_models_stub([], monkeypatch)
    item = dict(_parsed_item(origin_index=None, api_key="", api_key_action="keep", model_provider="OpenAI"))
    with pytest.raises(CredentialFieldError):
        build_models_defaults_from_frontend([item])


def test_new_entry_valid_credential_is_encrypted(monkeypatch):
    _write_models_stub([], monkeypatch)
    item = dict(_parsed_item(origin_index=None, api_key="sk-new-entry", model_provider="OpenAI"))
    out = build_models_defaults_from_frontend([item])
    assert out[0]["model_client_config"]["api_key"] == "enc:sk-new-entry"


def test_action_field_never_reaches_model_configuration(monkeypatch):
    _write_models_stub([_raw_entry()], monkeypatch)
    item = dict(_parsed_item(api_key="sk-new", api_key_action="replace", model_provider="OpenAI"))
    out = build_models_defaults_from_frontend([item])
    assert "api_key_action" not in str(out)
    assert out[0]["model_client_config"]["api_key"] == "enc:sk-new"


def test_batch_failure_writes_nothing(monkeypatch):
    """A whole-batch rejection never produces a partial candidates list."""
    raw = [_raw_entry()]
    raw[0]["model_id"] = "mdl-1"
    _write_models_stub(raw, monkeypatch)
    items = [
        dict(_parsed_item(model_id="mdl-1", origin_index=0, api_key="sk-1", model_provider="OpenAI")),
        dict(
            _parsed_item(model_id="mdl-gone", origin_index=1, api_key="sk-2", model_provider="OpenAI"),
            alias="gpt-two",
        ),
    ]
    with pytest.raises(CredentialFieldError):
        build_models_defaults_from_frontend(items)
