# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""S2 write-protocol tests for the flat config payload (CONFIG_SET / SAVE_ALL).

Covers ``resolve_credential_param_writes`` (pure) and the
``apply_config_payload`` round trip: three-state actions, old-client
compatibility, encryption-before-persist ordering and clear semantics.
"""

import pytest

from jiuwenswarm.common.config_panel import config_set_handlers as handlers
from jiuwenswarm.common.credentials.fields import (
    CredentialFieldError,
    resolve_credential_param_writes,
)


def _stored_matches(stored: str, incoming: str) -> bool:
    """Pure stand-in for the identity matcher: raw equality plus a stub
    ciphertext identity (ENC::x identifies as its plaintext x)."""
    if not stored or not incoming:
        return False
    if stored == incoming:
        return True
    return stored.removeprefix("ENC::") == incoming


# --- resolve_credential_param_writes (pure) ---------------------------------- #

def test_no_action_empty_and_mask_values_keep_the_declaration():
    params = {"api_key": "", "email_token": "****", "github_token": "******"}
    stored = {"api_key": "ENC::old", "email_token": "ENC::old", "github_token": "ENC::old"}
    remaining = resolve_credential_param_writes(params, stored, stored_matches=_stored_matches)
    assert remaining == {}


def test_no_action_stored_match_keeps_the_declaration():
    params = {"api_key": "ENC::old"}
    remaining = resolve_credential_param_writes(
        {"api_key": "ENC::old"}, {"api_key": "ENC::old"}, stored_matches=_stored_matches
    )
    assert remaining == {}
    # Decrypted plaintext echoed back by an older surface also keeps it.
    remaining = resolve_credential_param_writes(
        {"api_key": "old"}, {"api_key": "ENC::old"}, stored_matches=_stored_matches
    )
    assert remaining == {}


def test_no_action_other_non_empty_value_replaces():
    remaining = resolve_credential_param_writes(
        {"api_key": "sk-brand-new"}, {"api_key": "ENC::old"}, stored_matches=_stored_matches
    )
    assert remaining == {"api_key": "sk-brand-new"}


def test_keep_action_drops_the_field_and_the_action():
    remaining = resolve_credential_param_writes(
        {"api_key": "****", "api_key_action": "keep"},
        {"api_key": "ENC::old"},
        stored_matches=_stored_matches,
    )
    assert remaining == {}


def test_keep_action_with_new_value_conflicts():
    with pytest.raises(CredentialFieldError) as excinfo:
        resolve_credential_param_writes(
            {"api_key": "sk-new", "api_key_action": "keep"},
            {"api_key": "ENC::old"},
            stored_matches=_stored_matches,
        )
    assert excinfo.value.detail_key == "config.errors.credentialActionValueConflict"


def test_replace_action_requires_a_new_value():
    with pytest.raises(CredentialFieldError) as empty_exc:
        resolve_credential_param_writes(
            {"api_key": "", "api_key_action": "replace"},
            {"api_key": "ENC::old"},
            stored_matches=_stored_matches,
        )
    assert empty_exc.value.detail_key == "config.errors.credentialRequired"
    with pytest.raises(CredentialFieldError):
        resolve_credential_param_writes(
            {"api_key": "****", "api_key_action": "replace"},
            {"api_key": "ENC::old"},
            stored_matches=_stored_matches,
        )


def test_replace_action_keeps_the_new_value_for_write():
    remaining = resolve_credential_param_writes(
        {"api_key": "sk-new", "api_key_action": "replace"},
        {"api_key": "ENC::old"},
        stored_matches=_stored_matches,
    )
    assert remaining == {"api_key": "sk-new"}


def test_clear_action_rewrites_the_value_as_empty():
    remaining = resolve_credential_param_writes(
        {"api_key": "whatever", "api_key_action": "clear"},
        {"api_key": "ENC::old"},
        stored_matches=_stored_matches,
    )
    assert remaining == {"api_key": ""}


def test_unknown_action_is_rejected():
    with pytest.raises(CredentialFieldError) as excinfo:
        resolve_credential_param_writes(
            {"api_key": "sk-new", "api_key_action": "drop"},
            {"api_key": "ENC::old"},
            stored_matches=_stored_matches,
        )
    assert excinfo.value.detail_key == "config.errors.credentialActionInvalid"


def test_action_fields_never_survive_the_resolution():
    remaining = resolve_credential_param_writes(
        {"email_token": "new-token", "email_token_action": "replace", "api_key": ""},
        {"email_token": "ENC::old", "api_key": "ENC::old"},
        stored_matches=_stored_matches,
    )
    assert remaining == {"email_token": "new-token"}


# --- apply_config_payload round trip ----------------------------------------- #

class _StubCrypto:
    @staticmethod
    def encrypt(value: str) -> str:
        return "enc:" + value

    @staticmethod
    def decrypt(value: str) -> str:
        return value.removeprefix("enc:")


def _apply(monkeypatch, tmp_path, params, *, env_text=""):
    """Run apply_config_payload with isolated .env / YAML writes.

    Returns (env_updates, persisted_env) where ``persisted_env`` captures
    what the (stubbed) persistence layer received. ``env_text`` seeds the
    stored .env declarations that old-client compatibility compares against.
    """
    import os

    import jiuwenswarm.common.config as cfg
    import jiuwenswarm.common.paths as paths

    env_file = tmp_path / ".env"
    if env_text:
        env_file.write_text(env_text, encoding="utf-8")
    monkeypatch.setattr(paths, "get_env_file", lambda: env_file)
    monkeypatch.setattr(handlers, "get_config_raw", lambda: {})
    monkeypatch.setattr(handlers, "persist_env_updates", lambda updates: None)
    monkeypatch.setattr(handlers, "_get_crypto_provider", lambda: _StubCrypto())
    monkeypatch.setattr(cfg, "get_crypto_provider", lambda: _StubCrypto())
    persisted: dict[str, str] = {}
    monkeypatch.setattr(handlers, "persist_env_updates", lambda updates: persisted.update(updates))
    saved_environ = dict(os.environ)
    try:
        result = handlers.apply_config_payload(params)
    finally:
        os.environ.clear()
        os.environ.update(saved_environ)
    return result.env_updates, persisted


def test_apply_writes_encrypted_replacement(tmp_path, monkeypatch):
    env_updates, persisted = _apply(
        monkeypatch, tmp_path, {"api_key": "sk-brand-new"}, env_text='API_KEY="enc:old-stored"\n'
    )
    assert env_updates["API_KEY"] == "enc:sk-brand-new"
    assert persisted == env_updates


def test_apply_keeps_stored_declaration_for_mask_and_empty(tmp_path, monkeypatch):
    env_updates, persisted = _apply(
        monkeypatch, tmp_path,
        {"api_key": "****", "jina_api_key": ""},
        env_text='API_KEY="enc:old-stored"\nJINA_API_KEY="enc:old-jina"\n',
    )
    assert "API_KEY" not in env_updates
    assert "JINA_API_KEY" not in env_updates
    assert persisted == {}


def test_apply_keeps_declaration_for_exact_stored_match(tmp_path, monkeypatch):
    env_updates, _ = _apply(
        monkeypatch, tmp_path, {"api_key": "enc:old-stored"}, env_text='API_KEY="enc:old-stored"\n'
    )
    assert "API_KEY" not in env_updates


def test_apply_keep_action_writes_nothing(tmp_path, monkeypatch):
    env_updates, persisted = _apply(
        monkeypatch, tmp_path,
        {"api_key": "****", "api_key_action": "keep"},
        env_text='API_KEY="enc:old-stored"\n',
    )
    assert "API_KEY" not in env_updates
    assert "api_key" not in persisted
    assert persisted == {}


def test_apply_clear_action_persists_empty_declaration(tmp_path, monkeypatch):
    env_updates, persisted = _apply(
        monkeypatch, tmp_path,
        {"api_key": "whatever", "api_key_action": "clear"},
        env_text='API_KEY="enc:old-stored"\n',
    )
    assert env_updates["API_KEY"] == ""
    assert persisted["API_KEY"] == ""


def test_apply_unknown_action_fails_before_any_write(tmp_path, monkeypatch):
    with pytest.raises(CredentialFieldError):
        _apply(
            monkeypatch, tmp_path,
            {"api_key": "sk-new", "api_key_action": "drop"},
            env_text='API_KEY="enc:old-stored"\n',
        )


def test_apply_keep_conflict_fails_before_any_write(tmp_path, monkeypatch):
    with pytest.raises(CredentialFieldError):
        _apply(
            monkeypatch, tmp_path,
            {"api_key": "sk-new", "api_key_action": "keep"},
            env_text='API_KEY="enc:old-stored"\n',
        )


def test_apply_leaves_non_credential_and_identifier_fields_untouched(tmp_path, monkeypatch):
    env_updates, _ = _apply(
        monkeypatch, tmp_path,
        {"video_vendor_key": "volcano-new", "agent_key": "leader_agent", "video_model": "seedance"},
        env_text='VIDEO_VENDOR_KEY="volcano"\n',
    )
    assert env_updates["VIDEO_VENDOR_KEY"] == "volcano-new"
    assert env_updates["AGENT_KEY"] == "leader_agent"
    assert env_updates["VIDEO_MODEL_NAME"] == "seedance"
