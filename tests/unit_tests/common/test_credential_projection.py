# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""S2 read-side projection tests: credential display and identity separation.

Covers the shared projection helpers (``common.credentials.fields``), the
``public_api_key`` display form, the identity comparison primitives, the
control-plane ``get_panel`` payload and the raw stored-credential maps.
Write-path behaviour lives in the dedicated write-protocol test files.
"""

import yaml

from jiuwenswarm.common.config import (
    _duplicate_api_key_matches,
    credential_identity_value,
    credential_stored_value_matches,
    public_api_key,
    stored_model_credential_values_by_id,
)
from jiuwenswarm.common.credentials.fields import (
    CREDENTIAL_MASK,
    apply_config_panel_projection,
    project_credential,
    project_custom_headers,
)


class _DecryptCountingCrypto:
    """Crypto stub whose decrypt call is observable — display must never call it."""

    def __init__(self):
        self.decrypt_calls = 0

    def encrypt(self, value: str) -> str:
        return "ENC::" + value

    def decrypt(self, value: str) -> str:
        self.decrypt_calls += 1
        return value.removeprefix("ENC::")


class _BrokenCrypto:
    def encrypt(self, value: str) -> str:
        return "ENC::" + value

    def decrypt(self, value: str) -> str:
        raise ValueError("sensitive provider details")


# --- project_credential: value forms --------------------------------------- #

def test_project_credential_empty_is_unconfigured():
    projection = project_credential("")
    assert projection == {
        "value": "",
        "configured": False,
        "is_reference": False,
        "available": True,
    }


def test_project_credential_plaintext_is_masked_without_decryption(monkeypatch):
    import jiuwenswarm.common.config as cfg

    crypto = _DecryptCountingCrypto()
    monkeypatch.setattr(cfg, "get_crypto_provider", lambda: crypto)
    projection = project_credential("sk-plain-secret")
    assert projection["value"] == CREDENTIAL_MASK
    assert projection["configured"] is True
    assert projection["is_reference"] is False
    assert crypto.decrypt_calls == 0


def test_project_credential_ciphertext_is_masked_without_decryption(monkeypatch):
    import jiuwenswarm.common.config as cfg

    crypto = _DecryptCountingCrypto()
    monkeypatch.setattr(cfg, "get_crypto_provider", lambda: crypto)
    projection = project_credential("ENC::sk-hidden")
    assert projection["value"] == CREDENTIAL_MASK
    assert projection["configured"] is True
    assert crypto.decrypt_calls == 0


def test_project_credential_env_expression_is_masked():
    assert project_credential("${API_KEY}")["value"] == CREDENTIAL_MASK
    assert project_credential("${API_KEY:-fallback}")["value"] == CREDENTIAL_MASK


def test_project_credential_exec_reference_is_masked_and_marked():
    projection = project_credential("exec:op read 'Model Key'")
    assert projection["value"] == CREDENTIAL_MASK
    assert projection["configured"] is True
    assert projection["is_reference"] is True


def test_project_credential_never_runs_external_command(monkeypatch):
    """A projected reference must not resolve: no subprocess, no resolver call."""
    from jiuwenswarm.common.credentials import resolver

    def _fail_run(*args, **kwargs):  # pragma: no cover - failure signal
        raise AssertionError("display projection must not execute commands")

    monkeypatch.setattr(resolver.subprocess, "run", _fail_run)
    projection = project_credential("exec:op read 'Model Key'")
    assert projection["value"] == CREDENTIAL_MASK


def test_project_credential_failure_omits_value_and_marks_unavailable(monkeypatch):
    from jiuwenswarm.common.credentials import fields

    def _raise(value):
        raise RuntimeError("classification failed")

    monkeypatch.setattr(fields, "credential_is_reference", _raise)
    projection = fields.project_credential("exec:op read x")
    assert projection["available"] is False
    assert projection["value"] == ""
    assert projection["configured"] is False
    assert projection["is_reference"] is False


# --- apply_config_panel_projection ----------------------------------------- #

def test_panel_projection_masks_credentials_and_adds_status():
    payload = {
        "api_key": "ENC::sk-1",
        "asr_api_key": "",
        "email_token": "exec:op read token",
    }
    apply_config_panel_projection(payload)
    assert payload["api_key"] == CREDENTIAL_MASK
    assert payload["api_key_credential_configured"] == "true"
    assert payload["api_key_credential_is_reference"] == "false"
    assert payload["asr_api_key"] == ""
    assert payload["asr_api_key_credential_configured"] == "false"
    assert payload["asr_api_key_credential_is_reference"] == "false"
    assert payload["email_token"] == CREDENTIAL_MASK
    assert payload["email_token_credential_is_reference"] == "true"


def test_panel_projection_keeps_business_identifiers_plaintext():
    payload = {
        "video_vendor_key": "volcano",
        "audio_vendor_key": "minimax",
        "vision_vendor_key": "dashscope",
        "agent_key": "leader_agent",
        "api_key": "sk-plain",
    }
    apply_config_panel_projection(payload)
    assert payload["video_vendor_key"] == "volcano"
    assert payload["audio_vendor_key"] == "minimax"
    assert payload["vision_vendor_key"] == "dashscope"
    assert payload["agent_key"] == "leader_agent"
    assert payload["api_key"] == CREDENTIAL_MASK


def test_panel_projection_drops_unclassified_credential_like_keys():
    payload = {"brand_new_vendor_token": "sk-leaky", "model": "gpt-4o"}
    apply_config_panel_projection(payload)
    assert "brand_new_vendor_token" not in payload
    assert payload["model"] == "gpt-4o"


def test_panel_projection_keeps_context_window_tokens_plaintext():
    """Business context-window fields contain ``token`` but are not credentials.

    Regression: the read-side projection must mirror the write-path exclusion
    in ``encrypt_config_params`` instead of dropping these keys, otherwise the
    web media-model dialog falls back to the default window and silently
    overwrites the stored value on save.
    """
    payload = {
        "audio_context_window_tokens": 262144,
        "video_context_window_tokens": 1048576,
        "video_gen_context_window_tokens": "",
        "vision_context_window_tokens": 131072,
        "visual_gen_context_window_tokens": 262144,
        "brand_new_vendor_token": "sk-leaky",
    }
    apply_config_panel_projection(payload)
    assert payload["audio_context_window_tokens"] == 262144
    assert payload["video_context_window_tokens"] == 1048576
    assert payload["video_gen_context_window_tokens"] == ""
    assert payload["vision_context_window_tokens"] == 131072
    assert payload["visual_gen_context_window_tokens"] == 262144
    assert "brand_new_vendor_token" not in payload


def test_panel_projection_failure_marks_status_unavailable(monkeypatch):
    from jiuwenswarm.common.credentials import fields

    monkeypatch.setattr(fields, "credential_is_reference", lambda value: (_ for _ in ()).throw(RuntimeError("x")))
    payload = {"github_token": "exec:gh auth token"}
    fields.apply_config_panel_projection(payload)
    assert "github_token" not in payload
    assert payload["github_token_credential_configured"] == "false"
    assert payload["github_token_credential_is_reference"] == "false"
    assert payload["github_token_credential_available"] == "false"


# --- project_custom_headers ------------------------------------------------- #

def test_custom_header_projection_masks_refs_and_credential_names():
    projected = project_custom_headers(
        {
            "Authorization": "Bearer sk-resolved",
            "X-Trace-Id": "abc",
            "X-Vault-Token": "exec:op read hdr",
        },
        reference_names={"X-Vault-Token"},
    )
    assert projected["Authorization"] == CREDENTIAL_MASK
    assert projected["X-Trace-Id"] == "abc"
    assert projected["X-Vault-Token"] == CREDENTIAL_MASK


def test_custom_header_projection_keeps_empty_values_empty():
    projected = project_custom_headers({"Authorization": ""}, reference_names=set())
    assert projected["Authorization"] == ""


# --- public_api_key display form ------------------------------------------- #

def test_public_api_key_masks_configured_and_empty_for_unconfigured(monkeypatch):
    import jiuwenswarm.common.config as cfg

    monkeypatch.setattr(cfg, "get_crypto_provider", lambda: None)
    assert public_api_key("") == ""
    assert public_api_key("sk-plain") == CREDENTIAL_MASK
    assert public_api_key("ENC::sk-cipher") == CREDENTIAL_MASK
    assert public_api_key("exec:op read k") == CREDENTIAL_MASK


def test_public_api_key_never_leaks_even_when_decryption_fails(monkeypatch):
    import jiuwenswarm.common.config as cfg

    monkeypatch.setattr(cfg, "get_crypto_provider", lambda: _BrokenCrypto())
    assert public_api_key("ENC::sk-hidden") == CREDENTIAL_MASK


def test_same_display_different_keys_stay_distinguishable(monkeypatch):
    """Identity regression: both keys show '****' yet compare independently."""
    import jiuwenswarm.common.config as cfg

    class Crypto:
        def encrypt(self, value: str) -> str:
            return "ENC::" + value

        def decrypt(self, value: str) -> str:
            return value.removeprefix("ENC::")

    monkeypatch.setattr(cfg, "get_crypto_provider", lambda: Crypto())
    first = cfg._normalize_model_entry({"model_client_config": {"api_key": "sk-alpha"}})
    second = cfg._normalize_model_entry({"model_client_config": {"api_key": "sk-beta"}})
    crypto = Crypto()
    first["model_client_config"]["api_key"] = crypto.encrypt("sk-alpha")
    second["model_client_config"]["api_key"] = crypto.encrypt("sk-beta")

    assert public_api_key(first["model_client_config"]["api_key"]) == CREDENTIAL_MASK
    assert public_api_key(second["model_client_config"]["api_key"]) == CREDENTIAL_MASK
    # Identity comparison (dedup / delete matching) still tells them apart.
    assert _duplicate_api_key_matches(
        first["model_client_config"], second["model_client_config"]
    ) is False
    # And each key still matches only its own declaration.
    assert _duplicate_api_key_matches(
        first["model_client_config"], {"api_key": "sk-alpha"}
    ) is True


# --- identity primitives ---------------------------------------------------- #

def test_credential_identity_value_forms(monkeypatch):
    import jiuwenswarm.common.config as cfg

    class Crypto:
        def decrypt(self, value: str) -> str:
            return value.removeprefix("ENC::")

    monkeypatch.setattr(cfg, "get_crypto_provider", lambda: Crypto())
    assert credential_identity_value("") == ""
    assert credential_identity_value("sk-p") == "sk-p"
    assert credential_identity_value("exec:op read x") == "exec:op read x"
    assert credential_identity_value("ENC::sk-real") == "sk-real"


def test_credential_identity_decrypt_failure_keeps_stored_form(monkeypatch):
    import jiuwenswarm.common.config as cfg

    monkeypatch.setattr(cfg, "get_crypto_provider", lambda: _BrokenCrypto())
    assert credential_identity_value("ENC::broken") == "ENC::broken"


def test_stored_value_matches_exact_rules(monkeypatch):
    import jiuwenswarm.common.config as cfg

    class Crypto:
        def decrypt(self, value: str) -> str:
            return value.removeprefix("ENC::")

    monkeypatch.setattr(cfg, "get_crypto_provider", lambda: Crypto())
    assert credential_stored_value_matches("ENC::sk-1", "ENC::sk-1")
    # Older TUI surfaces echoed the decrypted plaintext.
    assert credential_stored_value_matches("ENC::sk-1", "sk-1")
    assert not credential_stored_value_matches("ENC::sk-1", "sk-2")
    assert not credential_stored_value_matches("", "sk-1")
    # Partial / asterisk-embedding values never match (no contains-star rule).
    assert not credential_stored_value_matches("ENC::sk-1", "**")
    assert not credential_stored_value_matches("ENC::sk-1", "ENC::sk-1-extra")


def test_duplicate_api_key_matches_tri_state(monkeypatch):
    import jiuwenswarm.common.config as cfg

    class Crypto:
        def decrypt(self, value: str) -> str:
            return value.removeprefix("ENC::")

    monkeypatch.setattr(cfg, "get_crypto_provider", lambda: Crypto())
    # Empty on either side cannot discriminate.
    assert _duplicate_api_key_matches({"api_key": ""}, {"api_key": "sk-1"}) is None
    assert _duplicate_api_key_matches(None, {"api_key": "sk-1"}) is None
    # A reference only equals the same reference string.
    assert _duplicate_api_key_matches({"api_key": "exec:a"}, {"api_key": "exec:a"}) is True
    assert _duplicate_api_key_matches({"api_key": "exec:a"}, {"api_key": "exec:b"}) is False
    assert _duplicate_api_key_matches({"api_key": "exec:a"}, {"api_key": "sk-p"}) is False
    # ${VAR} compares expanded; ciphertext compares decrypted.
    monkeypatch.setenv("SHARED_KEY", "sk-same")
    assert _duplicate_api_key_matches(
        {"api_key": "${SHARED_KEY}"}, {"api_key": "sk-same"}
    ) is True
    assert _duplicate_api_key_matches(
        {"api_key": "ENC::sk-real"}, {"api_key": "sk-real"}
    ) is True


# --- stored raw credential map ---------------------------------------------- #

def _write_models_config(tmp_path, monkeypatch, entries):
    import jiuwenswarm.common.config as m

    config_file = tmp_path / "config.yaml"
    config_file.write_text(yaml.dump({"models": {"defaults": entries}}), encoding="utf-8")
    monkeypatch.setattr(m, "CONFIG_YAML_PATH", config_file)
    monkeypatch.setattr(m, "get_config_file", lambda: config_file)
    return m


def test_stored_model_credential_values_covers_all_forms(tmp_path, monkeypatch):
    m = _write_models_config(
        tmp_path,
        monkeypatch,
        [
            {"model_id": "mdl-plain", "model_client_config": {"api_key": "sk-plain"}},
            {"model_id": "mdl-var", "model_client_config": {"api_key": "${API_KEY}"}},
            {"model_id": "mdl-cipher", "model_client_config": {"api_key": "ENC::x"}},
            {"model_id": "mdl-ref", "model_client_config": {"api_key": "exec:op read k"}},
            {"model_id": "mdl-empty", "model_client_config": {}},
        ],
    )
    stored = m.stored_model_credential_values_by_id()
    assert stored["mdl-plain"] == {"api_key": "sk-plain"}
    assert stored["mdl-var"] == {"api_key": "${API_KEY}"}
    assert stored["mdl-cipher"] == {"api_key": "ENC::x"}
    assert stored["mdl-ref"] == {"api_key": "exec:op read k"}
    assert "mdl-empty" not in stored


def test_stored_values_do_not_resolve_or_decrypt(tmp_path, monkeypatch):
    """The raw map must expose stored declarations only — never resolved plaintext."""
    m = _write_models_config(
        tmp_path,
        monkeypatch,
        [{"model_id": "mdl-1", "model_client_config": {"api_key": "ENC::secret"}}],
    )
    monkeypatch.setattr(m, "get_crypto_provider", lambda: _DecryptCountingCrypto())
    assert stored_model_credential_values_by_id()["mdl-1"]["api_key"] == "ENC::secret"


# --- control-plane get_panel ------------------------------------------------ #

def _panel_with_env(tmp_path, monkeypatch, env_text):
    from jiuwenswarm.server.control import config_service

    env_file = tmp_path / ".env"
    if env_text:
        env_file.write_text(env_text, encoding="utf-8")
    # Isolate from the developer's real environment: only the written .env
    # decides what the panel shows.
    for env_key in config_service._CONFIG_SET_ENV_MAP.values():
        monkeypatch.delenv(env_key, raising=False)
    monkeypatch.setattr(config_service, "get_env_file", lambda: env_file)
    monkeypatch.setattr(config_service, "_read_raw_config", lambda: {})
    return config_service.get_panel()


def test_get_panel_projects_env_credential_forms(tmp_path, monkeypatch):
    payload = _panel_with_env(
        tmp_path,
        monkeypatch,
        "\n".join(
            [
                'API_KEY="ENC::sk-cipher"',
                'JINA_API_KEY="sk-plain"',
                'EMAIL_TOKEN="exec:op read mail"',
                'VIDEO_VENDOR_KEY="volcano"',
                'AGENT_KEY="leader_agent"',
            ]
        ),
    )
    assert payload["api_key"] == CREDENTIAL_MASK
    assert payload["api_key_credential_configured"] == "true"
    assert payload["jina_api_key"] == CREDENTIAL_MASK
    assert payload["email_token_credential_is_reference"] == "true"
    assert payload["email_token_credential_configured"] == "true"
    # Business identifiers stay plaintext.
    assert payload["video_vendor_key"] == "volcano"
    assert payload["agent_key"] == "leader_agent"
    # Unconfigured credentials show empty + not-configured status.
    assert payload["github_token"] == ""
    assert payload["github_token_credential_configured"] == "false"
    # No plaintext / ciphertext value anywhere in the public payload.
    assert "sk-plain" not in str(payload)
    assert "ENC::sk-cipher" not in str(payload)
    assert "exec:op read mail" not in str(payload)
