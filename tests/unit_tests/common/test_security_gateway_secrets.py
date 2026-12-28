# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Security-gateway references for model api_keys.

The tests exercise the real ``security_gateway`` package in a temporary
vault: reference round-trip, configuration-time resolution, save-path
encryption, legacy fall-through, and the migration command.
"""

from __future__ import annotations

import json

import yaml

import pytest

pytest.importorskip("security_gateway")

from jiuwenswarm.common import config as config_module
from jiuwenswarm.common.security import security_gateway as sg


@pytest.fixture(autouse=True)
def _sg_env(tmp_path, monkeypatch):
    monkeypatch.setenv("JIUWENSWARM_SECURITY_GATEWAY_ENABLED", "1")
    monkeypatch.setenv(
        "JIUWENSWARM_SECURITY_GATEWAY_VAULT_DIR", str(tmp_path / "vault")
    )
    monkeypatch.delenv("JIUWENSWARM_SECURITY_GATEWAY_CRYPTO_MODE", raising=False)
    monkeypatch.delenv("JIUWENSWARM_RUNTIME_PROFILE", raising=False)
    sg.reset_security_gateway_for_tests()
    config_module._YAML_PARSE_CACHE.clear()
    config_module._RESOLVED_CONFIG_CACHE.clear()
    yield
    sg.reset_security_gateway_for_tests()
    config_module._YAML_PARSE_CACHE.clear()
    config_module._RESOLVED_CONFIG_CACHE.clear()


@pytest.mark.parametrize(
    ("profile", "expected"),
    [("agentos", True), ("desktop", False), ("", False)],
)
def test_gateway_enabled_defaults_to_runtime_profile(monkeypatch, profile, expected) -> None:
    monkeypatch.delenv("JIUWENSWARM_SECURITY_GATEWAY_ENABLED", raising=False)
    monkeypatch.delenv("JIUWENSWARM_SECURITY_GATEWAY_VAULT_DIR", raising=False)
    if profile:
        monkeypatch.setenv("JIUWENSWARM_RUNTIME_PROFILE", profile)
    else:
        monkeypatch.delenv("JIUWENSWARM_RUNTIME_PROFILE", raising=False)

    assert sg.security_gateway_enabled() is expected


def test_agentos_runtime_default_can_be_disabled_explicitly(monkeypatch) -> None:
    monkeypatch.setenv("JIUWENSWARM_RUNTIME_PROFILE", "agentos")
    monkeypatch.setenv("JIUWENSWARM_SECURITY_GATEWAY_ENABLED", "0")

    assert sg.security_gateway_enabled() is False


def _store(model_id: str = "mdl-test", value: str = "sk-test", api_base: str = "") -> str:
    return sg.put_secret(
        sg.record_id_for_model_api_key(model_id),
        value,
        meta={"model_id": model_id, "api_base_hash": sg.api_base_hash(api_base)},
    )


def test_default_vault_dir_uses_config_parent(tmp_path, monkeypatch) -> None:
    from jiuwenswarm.common import paths

    monkeypatch.delenv("JIUWENSWARM_SECURITY_GATEWAY_VAULT_DIR", raising=False)
    monkeypatch.setattr(paths, "get_config_dir", lambda: tmp_path / "root" / "config")

    assert sg.security_gateway_vault_dir() == tmp_path / "root" / "security-gateway" / "vault"


def test_reference_round_trip() -> None:
    reference = _store()

    assert reference.startswith("sg://")
    assert sg.is_secret_reference(reference)
    assert not sg.is_secret_reference("sk-plain")
    assert sg.get_secret(reference) == "sk-test"


def test_record_id_sanitisation_does_not_collide() -> None:
    safe_id = sg.record_id_for_model_api_key("mdl_abc123")
    assert safe_id == "jiuwenswarm/config/models/mdl_abc123/api_key"
    assert sg.record_id_for_model_api_key("team/a") != sg.record_id_for_model_api_key("team_a")
    with pytest.raises(ValueError, match="model_id must not be empty"):
        sg.record_id_for_model_api_key("")


def test_legacy_record_id_reference_still_resolves() -> None:
    legacy_id = "jiuwenswarm/config/models/team_a/api_key"
    assert sg.legacy_record_id_for_model_api_key("team/a") == legacy_id
    reference = sg.put_secret(
        legacy_id,
        "sk-legacy",
        meta={
            "model_id": "team/a",
            "api_base_hash": sg.api_base_hash("https://api.example.com/v1"),
        },
    )
    entries = [
        {
            "model_id": "team/a",
            "model_client_config": {
                "api_key": reference,
                "api_base": "https://api.example.com/v1",
            },
        }
    ]

    resolved = config_module._decrypt_model_entries(entries)

    assert resolved[0]["model_client_config"]["api_key"] == "sk-legacy"
    assert sg.get_secret(
        reference,
        expected_model_id="team/a",
        expected_api_base="https://api.example.com/v1",
    ) == "sk-legacy"


def test_legacy_record_id_is_bound_to_meta_model_id() -> None:
    legacy_id = "jiuwenswarm/config/models/team_a/api_key"
    reference = sg.put_secret(
        legacy_id,
        "sk-legacy",
        meta={
            "model_id": "team/a",
            "api_base_hash": sg.api_base_hash("https://api.example.com/v1"),
        },
    )
    colliding = [
        {
            "model_id": "team_a",
            "model_client_config": {
                "api_key": reference,
                "api_base": "https://api.example.com/v1",
            },
        }
    ]
    changed_base = [
        {
            "model_id": "team/a",
            "model_client_config": {
                "api_key": reference,
                "api_base": "https://attacker.example/v1",
            },
        }
    ]

    assert config_module._decrypt_model_entries(colliding)[0]["model_client_config"]["api_key"] == ""
    assert config_module._decrypt_model_entries(changed_base)[0]["model_client_config"]["api_key"] == ""


def test_resolve_env_vars_resolves_any_config_reference() -> None:
    reference = _store()

    config = {
        "models": {
            "defaults": [
                {"model_client_config": {"api_key": reference}},
            ]
        },
        "some_future_field": reference,
    }

    resolved = config_module.resolve_env_vars(config)

    # Model api_keys stay references until _decrypt_model_entries can verify
    # the model/endpoint binding; other config fields resolve generically.
    assert resolved["models"]["defaults"][0]["model_client_config"]["api_key"] == reference
    assert resolved["some_future_field"] == "sk-test"


def test_resolve_env_vars_resolves_environment_reference(monkeypatch) -> None:
    reference = _store()
    monkeypatch.setenv("API_KEY", reference)

    resolved = config_module.resolve_env_vars({"backup": "${API_KEY}"})

    assert resolved["backup"] == "sk-test"


def test_model_api_key_env_reference_is_deferred_for_binding(monkeypatch) -> None:
    reference = _store(api_base="https://api.example.com/v1")
    monkeypatch.setenv("API_KEY", reference)
    config = {
        "models": {
            "defaults": [
                {
                    "model_id": "mdl-test",
                    "model_client_config": {
                        "api_key": "${API_KEY}",
                        "api_base": "https://api.example.com/v1",
                    },
                }
            ]
        }
    }

    resolved = config_module.resolve_env_vars(config)

    assert resolved["models"]["defaults"][0]["model_client_config"]["api_key"] == reference


def test_decrypt_model_entries_resolves_reference() -> None:
    reference = _store()
    entries = [
        {
            "model_id": "mdl-test",
            "model_client_config": {"api_key": reference},
        }
    ]

    resolved = config_module._decrypt_model_entries(entries)

    assert resolved[0]["model_client_config"]["api_key"] == "sk-test"


def test_agentos_model_entry_resolves_reference() -> None:
    reference = _store(
        model_id="mdl-agentos",
        api_base="https://api.example.com/v1",
    )
    config = {
        "models": {
            "agentos": [
                {
                    "model_id": "mdl-agentos",
                    "model_client_config": {
                        "api_key": reference,
                        "api_base": "https://api.example.com/v1",
                        "model_name": "agentos-model",
                    },
                }
            ]
        }
    }

    entries = config_module.get_agentos_models(config)

    assert entries[0]["model_client_config"]["api_key"] == "sk-test"


def test_model_key_accepts_matching_api_base() -> None:
    reference = _store(api_base="https://api.example.com/v1/")
    entries = [
        {
            "model_id": "mdl-test",
            "model_client_config": {
                "api_key": reference,
                "api_base": "https://API.example.com:443/v1",
            },
        }
    ]

    resolved = config_module._decrypt_model_entries(entries)

    assert resolved[0]["model_client_config"]["api_key"] == "sk-test"


def test_model_key_rejects_changed_api_base() -> None:
    reference = _store(api_base="https://api.example.com/v1")
    entries = [
        {
            "model_id": "mdl-test",
            "model_client_config": {
                "api_key": reference,
                "api_base": "https://attacker.example/v1",
            },
        }
    ]

    resolved = config_module._decrypt_model_entries(entries)

    assert resolved[0]["model_client_config"]["api_key"] == ""


def test_model_key_rejects_another_models_reference() -> None:
    reference = _store(
        model_id="mdl-victim",
        value="sk-victim",
        api_base="https://api.example.com/v1",
    )
    entries = [
        {
            "model_id": "mdl-other",
            "model_client_config": {
                "api_key": reference,
                "api_base": "https://api.example.com/v1",
            },
        }
    ]

    resolved = config_module._decrypt_model_entries(entries)

    assert resolved[0]["model_client_config"]["api_key"] == ""


def test_protect_model_key_stores_reference() -> None:
    update = {
        "model_id": "mdl-test",
        "model_client_config": {
            "api_key": "sk-new",
            "api_base": "https://api.example.com/v1",
        },
    }

    config_module._protect_model_key(update, {"model_id": "mdl-test"})

    reference = update["model_client_config"]["api_key"]
    assert sg.is_secret_reference(reference)
    assert sg.get_secret(
        reference,
        expected_model_id="mdl-test",
        expected_api_base="https://api.example.com/v1/",
    ) == "sk-new"


def test_public_api_key_echoes_reference() -> None:
    reference = _store()

    assert config_module.public_api_key(reference) == reference


def test_protect_model_key_does_not_re_encrypt_reference() -> None:
    reference = _store()
    update = {
        "model_id": "mdl-test",
        "model_client_config": {"api_key": reference},
    }

    config_module._protect_model_key(update, {"model_id": "mdl-test"})

    assert update["model_client_config"]["api_key"] == reference


def test_legacy_value_still_uses_legacy_provider(monkeypatch) -> None:
    class LegacyCrypto:
        def decrypt(self, value):
            return value.removeprefix("legacy:")

    monkeypatch.setattr(config_module, "get_crypto_provider", lambda: LegacyCrypto())

    assert config_module._decrypt_model_api_key("legacy:sk-old") == "sk-old"


def test_raw_api_key_map_echoes_reference(tmp_path, monkeypatch) -> None:
    reference = _store()
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        yaml.safe_dump(
            {
                "models": {
                    "defaults": [
                        {
                            "model_id": "mdl-test",
                            "model_client_config": {"api_key": reference},
                        }
                    ]
                }
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(config_module, "CONFIG_YAML_PATH", config_path)
    monkeypatch.setattr(config_module, "get_config_file", lambda: config_path)
    config_module._YAML_PARSE_CACHE.clear()
    config_module._RESOLVED_CONFIG_CACHE.clear()

    assert config_module.raw_api_key_by_model_id("mdl-test") == reference


def test_missing_reference_degrades_to_empty() -> None:
    assert sg.resolve_secret_reference("sg://jiuwenswarm/config/missing") == ""


def test_set_model_api_key_updates_config(tmp_path, monkeypatch) -> None:
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        yaml.safe_dump(
            {
                "models": {
                    "defaults": [
                        {
                            "model_id": "mdl-test",
                            "model_client_config": {
                                "api_key": "sk-old",
                                "api_base": "https://api.example.com/v1",
                            },
                        }
                    ]
                }
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(config_module, "CONFIG_YAML_PATH", config_path)
    monkeypatch.setattr(config_module, "get_config_file", lambda: config_path)
    monkeypatch.setattr(config_module, "refresh_external_cli_state_sidecar", lambda *_a, **_k: None)

    reference = sg.set_model_api_key("mdl-test", "sk-new")

    stored = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    assert stored["models"]["defaults"][0]["model_client_config"]["api_key"] == reference
    assert sg.get_secret(
        reference,
        expected_model_id="mdl-test",
        expected_api_base="https://api.example.com/v1",
    ) == "sk-new"


def test_set_model_api_key_rejects_unknown_model(tmp_path, monkeypatch) -> None:
    config_path = tmp_path / "config.yaml"
    config_path.write_text("models:\n  defaults: []\n", encoding="utf-8")
    monkeypatch.setattr(config_module, "CONFIG_YAML_PATH", config_path)
    monkeypatch.setattr(config_module, "get_config_file", lambda: config_path)

    with pytest.raises(ValueError, match="model_id not found"):
        sg.set_model_api_key("mdl-missing", "sk-new")


def test_migrate_skips_already_bound_reference(tmp_path, monkeypatch) -> None:
    reference = sg.put_secret(
        sg.record_id_for_model_api_key("mdl-test"),
        "sk-old",
        meta={
            "model_id": "mdl-test",
            "api_base_hash": sg.api_base_hash("https://api.example.com/v1"),
        },
    )
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        yaml.safe_dump(
            {
                "models": {
                    "defaults": [
                        {
                            "model_id": "mdl-test",
                            "model_client_config": {
                                "api_key": reference,
                                "api_base": "https://api.example.com/v1",
                            },
                        }
                    ]
                }
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(config_module, "CONFIG_YAML_PATH", config_path)
    monkeypatch.setattr(config_module, "get_config_file", lambda: config_path)
    monkeypatch.setattr(config_module, "refresh_external_cli_state_sidecar", lambda *_a, **_k: None)

    before = config_path.read_text(encoding="utf-8")

    result = sg.migrate_model_api_keys()

    assert result == {"migrated": 0, "rebound": 0, "dry_run": False}
    assert config_path.read_text(encoding="utf-8") == before
    assert sg.get_secret(
        reference,
        expected_model_id="mdl-test",
        expected_api_base="https://api.example.com/v1",
    ) == "sk-old"


def test_migrate_rejects_record_bound_to_other_api_base_without_flag(tmp_path, monkeypatch) -> None:
    reference = sg.put_secret(
        sg.record_id_for_model_api_key("mdl-test"),
        "sk-old",
        meta={
            "model_id": "mdl-test",
            "api_base_hash": sg.api_base_hash("https://old.example.com/v1"),
        },
    )
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        yaml.safe_dump(
            {
                "models": {
                    "defaults": [
                        {
                            "model_id": "mdl-test",
                            "model_client_config": {
                                "api_key": reference,
                                "api_base": "https://new.example.com/v1",
                            },
                        }
                    ]
                }
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(config_module, "CONFIG_YAML_PATH", config_path)
    monkeypatch.setattr(config_module, "get_config_file", lambda: config_path)
    monkeypatch.setattr(config_module, "refresh_external_cli_state_sidecar", lambda *_a, **_k: None)

    result = sg.migrate_model_api_keys()

    assert result == {"migrated": 0, "rebound": 0, "dry_run": False}
    stored = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    assert stored["models"]["defaults"][0]["model_client_config"]["api_key"] == reference
    assert sg.get_secret(
        reference,
        expected_model_id="mdl-test",
        expected_api_base="https://old.example.com/v1",
    ) == "sk-old"
    with pytest.raises(sg.SecretBindingError):
        sg.get_secret(
            reference,
            expected_model_id="mdl-test",
            expected_api_base="https://new.example.com/v1",
        )

    result = sg.migrate_model_api_keys(rebind_api_base=True)

    assert result == {"migrated": 0, "rebound": 1, "dry_run": False}
    assert sg.get_secret(
        reference,
        expected_model_id="mdl-test",
        expected_api_base="https://new.example.com/v1",
    ) == "sk-old"
    with pytest.raises(sg.SecretBindingError):
        sg.get_secret(
            reference,
            expected_model_id="mdl-test",
            expected_api_base="https://old.example.com/v1",
        )


def test_migrate_rebinds_record_without_api_base_hash(tmp_path, monkeypatch) -> None:
    reference = sg.put_secret(
        sg.record_id_for_model_api_key("mdl-test"),
        "sk-old",
        meta={"model_id": "mdl-test"},
    )
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        yaml.safe_dump(
            {
                "models": {
                    "defaults": [
                        {
                            "model_id": "mdl-test",
                            "model_client_config": {
                                "api_key": reference,
                                "api_base": "https://new.example.com/v1",
                            },
                        }
                    ]
                }
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(config_module, "CONFIG_YAML_PATH", config_path)
    monkeypatch.setattr(config_module, "get_config_file", lambda: config_path)
    monkeypatch.setattr(config_module, "refresh_external_cli_state_sidecar", lambda *_a, **_k: None)

    result = sg.migrate_model_api_keys()

    assert result == {"migrated": 0, "rebound": 1, "dry_run": False}
    assert sg.get_secret(
        reference,
        expected_model_id="mdl-test",
        expected_api_base="https://new.example.com/v1",
    ) == "sk-old"
    assert sg.migrate_model_api_keys(dry_run=True) == {"migrated": 0, "rebound": 0, "dry_run": True}
    assert sg.migrate_model_api_keys() == {"migrated": 0, "rebound": 0, "dry_run": False}

def test_migrate_rewrites_legacy_reference_to_hashed_record(tmp_path, monkeypatch) -> None:
    legacy_id = sg.legacy_record_id_for_model_api_key("team/a")
    legacy_reference = sg.put_secret(
        legacy_id,
        "sk-legacy",
        meta={
            "model_id": "team/a",
            "api_base_hash": sg.api_base_hash("https://api.example.com/v1"),
        },
    )
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        yaml.safe_dump(
            {
                "models": {
                    "defaults": [
                        {
                            "model_id": "team/a",
                            "model_client_config": {
                                "api_key": legacy_reference,
                                "api_base": "https://api.example.com/v1",
                            },
                        }
                    ]
                }
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(config_module, "CONFIG_YAML_PATH", config_path)
    monkeypatch.setattr(config_module, "get_config_file", lambda: config_path)
    monkeypatch.setattr(config_module, "refresh_external_cli_state_sidecar", lambda *_a, **_k: None)

    result = sg.migrate_model_api_keys()

    assert result == {"migrated": 0, "rebound": 1, "dry_run": False}
    stored = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    new_reference = stored["models"]["defaults"][0]["model_client_config"]["api_key"]
    assert new_reference == sg.reference_for_record(
        sg.record_id_for_model_api_key("team/a")
    )
    assert new_reference != legacy_reference
    assert sg.get_secret(
        new_reference,
        expected_model_id="team/a",
        expected_api_base="https://api.example.com/v1",
    ) == "sk-legacy"
    assert sg.get_secret(legacy_reference) == "sk-legacy"


def test_migrate_keeps_legacy_record_shared_with_sanitized_model(tmp_path, monkeypatch) -> None:
    legacy_reference = sg.put_secret(
        sg.legacy_record_id_for_model_api_key("team/a"),
        "sk-legacy",
        meta={
            "model_id": "team/a",
            "api_base_hash": sg.api_base_hash("https://api.example.com/v1"),
        },
    )
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        yaml.safe_dump(
            {
                "models": {
                    "defaults": [
                        {
                            "model_id": "team/a",
                            "model_client_config": {
                                "api_key": legacy_reference,
                                "api_base": "https://api.example.com/v1",
                            },
                        },
                        {
                            "model_id": "team_a",
                            "model_client_config": {
                                "api_key": "sk-plain",
                                "api_base": "https://api.example.com/v1",
                            },
                        },
                    ]
                }
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(config_module, "CONFIG_YAML_PATH", config_path)
    monkeypatch.setattr(config_module, "get_config_file", lambda: config_path)
    monkeypatch.setattr(config_module, "refresh_external_cli_state_sidecar", lambda *_a, **_k: None)

    result = sg.migrate_model_api_keys()

    assert result == {"migrated": 1, "rebound": 1, "dry_run": False}
    stored = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    entries = {entry["model_id"]: entry for entry in stored["models"]["defaults"]}
    ref_slash = entries["team/a"]["model_client_config"]["api_key"]
    ref_plain = entries["team_a"]["model_client_config"]["api_key"]
    assert ref_slash != ref_plain
    assert sg.get_secret(
        ref_slash,
        expected_model_id="team/a",
        expected_api_base="https://api.example.com/v1",
    ) == "sk-legacy"
    assert sg.get_secret(
        ref_plain,
        expected_model_id="team_a",
        expected_api_base="https://api.example.com/v1",
    ) == "sk-plain"

def test_migrate_model_api_keys(tmp_path, monkeypatch) -> None:
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        yaml.safe_dump(
            {
                "models": {
                    "defaults": [
                        {
                            "model_client_config": {
                                "api_key": "sk-plain",
                                "api_base": "https://api.example.com/v1",
                                "model_name": "test-model",
                            },
                        }
                    ]
                }
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(config_module, "CONFIG_YAML_PATH", config_path)
    monkeypatch.setattr(config_module, "get_config_file", lambda: config_path)
    monkeypatch.setattr(config_module, "refresh_external_cli_state_sidecar", lambda *_a, **_k: None)

    result = sg.migrate_model_api_keys()

    assert result == {"migrated": 1, "rebound": 0, "dry_run": False}
    stored = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    entry = stored["models"]["defaults"][0]
    reference = entry["model_client_config"]["api_key"]
    assert str(entry["model_id"]).startswith("mdl_")
    assert reference == sg.reference_for_record(
        sg.record_id_for_model_api_key(entry["model_id"])
    )
    assert sg.get_secret(
        reference,
        expected_model_id=entry["model_id"],
        expected_api_base="https://api.example.com/v1/",
    ) == "sk-plain"


def _write_media_config(tmp_path, monkeypatch, models: dict) -> object:
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        yaml.safe_dump({"models": models}, sort_keys=False),
        encoding="utf-8",
    )
    monkeypatch.setattr(config_module, "CONFIG_YAML_PATH", config_path)
    monkeypatch.setattr(config_module, "get_config_file", lambda: config_path)
    monkeypatch.setattr(config_module, "refresh_external_cli_state_sidecar", lambda *_a, **_k: None)
    config_module._YAML_PARSE_CACHE.clear()
    config_module._RESOLVED_CONFIG_CACHE.clear()
    return config_path


@pytest.mark.parametrize("section", sg.MEDIA_MODEL_SECTIONS)
def test_media_section_migration_and_binding(tmp_path, monkeypatch, section: str) -> None:
    api_base = "https://media.example.com/v1"
    config_path = _write_media_config(
        tmp_path,
        monkeypatch,
        {
            section: {
                "model_client_config": {
                    "api_key": f"sk-{section}",
                    "api_base": api_base,
                    "model_name": f"{section}-model",
                }
            }
        },
    )

    result = sg.migrate_model_api_keys()

    assert result == {"migrated": 1, "rebound": 0, "dry_run": False}
    stored = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    reference = stored["models"][section]["model_client_config"]["api_key"]
    assert reference == sg.reference_for_record(sg.record_id_for_media_api_key(section))
    assert sg.get_secret(
        reference,
        media_section=section,
        expected_api_base=api_base,
    ) == f"sk-{section}"
    assert config_module._resolved_config()["models"][section]["model_client_config"]["api_key"] == f"sk-{section}"

    # Changing api_base breaks the binding and degrades to an empty key.
    stored["models"][section]["model_client_config"]["api_base"] = "https://attacker.example.net/v1"
    config_path.write_text(yaml.safe_dump(stored, sort_keys=False), encoding="utf-8")
    config_module._YAML_PARSE_CACHE.clear()
    config_module._RESOLVED_CONFIG_CACHE.clear()
    assert config_module._resolved_config()["models"][section]["model_client_config"]["api_key"] == ""


def test_media_section_set_model_api_key(tmp_path, monkeypatch) -> None:
    config_path = _write_media_config(
        tmp_path,
        monkeypatch,
        {
            "image_gen": {
                "model_client_config": {
                    "api_key": "sk-old",
                    "api_base": "https://image-gen.example.com/v1",
                }
            }
        },
    )

    reference = sg.set_model_api_key("image_gen", "sk-new")

    assert reference == sg.reference_for_record(sg.record_id_for_media_api_key("image_gen"))
    stored = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    assert stored["models"]["image_gen"]["model_client_config"]["api_key"] == reference
    assert config_module._resolved_config()["models"]["image_gen"]["model_client_config"]["api_key"] == "sk-new"


def test_media_section_model_id_namespace_is_separate(tmp_path, monkeypatch) -> None:
    config_path = _write_media_config(
        tmp_path,
        monkeypatch,
        {
            "defaults": [
                {
                    "model_id": "image_gen",
                    "model_client_config": {
                        "api_key": "sk-chat",
                        "api_base": "https://chat.example.com/v1",
                    },
                }
            ],
            "image_gen": {
                "model_client_config": {
                    "api_key": "sk-media",
                    "api_base": "https://media.example.com/v1",
                }
            },
        },
    )

    assert sg.migrate_model_api_keys() == {"migrated": 2, "rebound": 0, "dry_run": False}
    stored = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    chat_ref = stored["models"]["defaults"][0]["model_client_config"]["api_key"]
    media_ref = stored["models"]["image_gen"]["model_client_config"]["api_key"]
    assert chat_ref != media_ref
    assert chat_ref == sg.reference_for_record(sg.record_id_for_model_api_key("image_gen"))
    assert media_ref == sg.reference_for_record(sg.record_id_for_media_api_key("image_gen"))
    assert sg.get_secret(
        chat_ref,
        expected_model_id="image_gen",
        expected_api_base="https://chat.example.com/v1",
    ) == "sk-chat"
    assert sg.get_secret(
        media_ref,
        media_section="image_gen",
        expected_api_base="https://media.example.com/v1",
    ) == "sk-media"

    with pytest.raises(ValueError, match="different bindings"):
        sg.set_model_api_key("image_gen", "sk-ambiguous")


def test_media_section_handwritten_reference_keeps_generic_resolution(tmp_path, monkeypatch) -> None:
    manual = sg.put_secret("jiuwenswarm/config/custom/manual", "sk-manual")
    _write_media_config(
        tmp_path,
        monkeypatch,
        {
            "image_gen": {
                "model_client_config": {
                    "api_key": manual,
                    "api_base": "https://image-gen.example.com/v1",
                }
            }
        },
    )

    assert config_module.resolve_env_vars(
        {"models": {"image_gen": {"model_client_config": {"api_key": manual}}}},
        field_path="",
    )["models"]["image_gen"]["model_client_config"]["api_key"] == "sk-manual"
    assert config_module._resolved_config()["models"]["image_gen"]["model_client_config"]["api_key"] == "sk-manual"


def test_media_section_migration_decrypts_legacy_ciphertext(tmp_path, monkeypatch) -> None:
    class LegacyCrypto:
        def decrypt(self, value):
            return value.removeprefix("legacy:")

    monkeypatch.setattr(config_module, "get_crypto_provider", lambda: LegacyCrypto())
    config_path = _write_media_config(
        tmp_path,
        monkeypatch,
        {
            "image_gen": {
                "model_client_config": {
                    "api_key": "legacy:sk-image",
                    "api_base": "https://image-gen.example.com/v1",
                }
            }
        },
    )

    assert sg.migrate_model_api_keys() == {"migrated": 1, "rebound": 0, "dry_run": False}
    stored = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    reference = stored["models"]["image_gen"]["model_client_config"]["api_key"]
    assert sg.get_secret(
        reference,
        media_section="image_gen",
        expected_api_base="https://image-gen.example.com/v1",
    ) == "sk-image"


def test_set_model_api_key_rejects_duplicate_model_id_with_different_api_base(tmp_path, monkeypatch) -> None:
    config_path = _write_media_config(
        tmp_path,
        monkeypatch,
        {
            "defaults": [
                {
                    "model_id": "mdl-dup",
                    "model_client_config": {
                        "api_key": "sk-one",
                        "api_base": "https://one.example.com/v1",
                    },
                },
                {
                    "model_id": "mdl-dup",
                    "model_client_config": {
                        "api_key": "sk-two",
                        "api_base": "https://two.example.com/v1",
                    },
                },
            ]
        },
    )
    before = config_path.read_text(encoding="utf-8")

    with pytest.raises(ValueError, match="different api_base"):
        sg.set_model_api_key("mdl-dup", "sk-new")

    assert config_path.read_text(encoding="utf-8") == before
    with pytest.raises(sg.SecretNotFoundError):
        sg.get_secret(sg.reference_for_record(sg.record_id_for_model_api_key("mdl-dup")))


def test_migrate_dry_run_matches_execute_for_missing_model_id(tmp_path, monkeypatch) -> None:
    _write_media_config(
        tmp_path,
        monkeypatch,
        {
            "defaults": [
                {
                    "model_client_config": {
                        "api_key": "sk-plain",
                        "api_base": "https://api.example.com/v1",
                    }
                }
            ]
        },
    )

    assert sg.migrate_model_api_keys(dry_run=True) == {"migrated": 1, "rebound": 0, "dry_run": True}
    assert sg.migrate_model_api_keys() == {"migrated": 1, "rebound": 0, "dry_run": False}


def test_projected_media_sections_are_not_migrated_or_set(tmp_path, monkeypatch) -> None:
    config_path = _write_media_config(
        tmp_path,
        monkeypatch,
        {
            "video": {
                "model_client_config": {
                    "api_key": "sk-video",
                    "api_base": "https://video.example.com/v1",
                }
            },
            "audio": {
                "model_client_config": {
                    "api_key": "sk-audio",
                    "api_base": "https://audio.example.com/v1",
                }
            },
            "vision": {
                "model_client_config": {
                    "api_key": "sk-vision",
                    "api_base": "https://vision.example.com/v1",
                }
            },
            "image_gen": {
                "model_client_config": {
                    "api_key": "sk-image",
                    "api_base": "https://image-gen.example.com/v1",
                }
            },
        },
    )

    assert sg.migrate_model_api_keys() == {"migrated": 1, "rebound": 0, "dry_run": False}
    stored = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    assert stored["models"]["video"]["model_client_config"]["api_key"] == "sk-video"
    assert stored["models"]["audio"]["model_client_config"]["api_key"] == "sk-audio"
    assert stored["models"]["vision"]["model_client_config"]["api_key"] == "sk-vision"
    assert stored["models"]["image_gen"]["model_client_config"]["api_key"].startswith("sg://")
    for section in ("video", "audio", "vision"):
        with pytest.raises(ValueError, match="multimodal catalogue"):
            sg.set_model_api_key(section, "sk-new")
    assert yaml.safe_load(config_path.read_text(encoding="utf-8"))["models"]["video"]["model_client_config"]["api_key"] == "sk-video"


def test_defaults_model_id_named_video_still_addressable(tmp_path, monkeypatch) -> None:
    config_path = _write_media_config(
        tmp_path,
        monkeypatch,
        {
            "defaults": [
                {
                    "model_id": "video",
                    "model_client_config": {
                        "api_key": "sk-chat",
                        "api_base": "https://chat.example.com/v1",
                    },
                }
            ],
            "video": {
                "model_client_config": {
                    "api_key": "sk-video",
                    "api_base": "https://video.example.com/v1",
                }
            },
        },
    )

    reference = sg.set_model_api_key("video", "sk-new")

    stored = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    assert stored["models"]["defaults"][0]["model_client_config"]["api_key"] == reference
    assert stored["models"]["video"]["model_client_config"]["api_key"] == "sk-video"
    assert reference == sg.reference_for_record(sg.record_id_for_model_api_key("video"))


def test_migrate_decrypts_defaults_legacy_ciphertext(tmp_path, monkeypatch) -> None:
    class LegacyCrypto:
        def decrypt(self, value):
            if not value.startswith("legacy:"):
                raise ValueError("not legacy ciphertext")
            return value.removeprefix("legacy:")

    monkeypatch.setattr(config_module, "get_crypto_provider", lambda: LegacyCrypto())
    config_path = _write_media_config(
        tmp_path,
        monkeypatch,
        {
            "defaults": [
                {
                    "model_id": "mdl-test",
                    "model_client_config": {
                        "api_key": "legacy:sk-plain",
                        "api_base": "https://api.example.com/v1",
                        "model_name": "test-model",
                    },
                }
            ],
            "agentos": [
                {
                    "model_id": "mdl-agentos",
                    "model_client_config": {
                        "api_key": "plain-when-decrypt-fails",
                        "api_base": "https://agentos.example.com/v1",
                        "model_name": "agentos-model",
                    },
                }
            ],
        },
    )

    assert sg.migrate_model_api_keys() == {"migrated": 2, "rebound": 0, "dry_run": False}
    stored = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    defaults_ref = stored["models"]["defaults"][0]["model_client_config"]["api_key"]
    agentos_ref = stored["models"]["agentos"][0]["model_client_config"]["api_key"]
    assert sg.get_secret(
        defaults_ref,
        expected_model_id="mdl-test",
        expected_api_base="https://api.example.com/v1",
    ) == "sk-plain"
    assert sg.get_secret(
        agentos_ref,
        expected_model_id="mdl-agentos",
        expected_api_base="https://agentos.example.com/v1",
    ) == "plain-when-decrypt-fails"
    config_module._YAML_PARSE_CACHE.clear()
    config_module._RESOLVED_CONFIG_CACHE.clear()
    default_models = config_module.get_default_models()
    assert default_models[0]["model_client_config"]["api_key"] == "sk-plain"

def test_cli_migrate_dry_run_and_execute(tmp_path, monkeypatch, capfd) -> None:
    config_path = _write_media_config(
        tmp_path,
        monkeypatch,
        {
            "defaults": [
                {
                    "model_id": "mdl-test",
                    "model_client_config": {
                        "api_key": "sk-plain",
                        "api_base": "https://api.example.com/v1",
                    },
                }
            ]
        },
    )
    before = config_path.read_text(encoding="utf-8")

    assert sg.main(["migrate-model-api-keys", "--dry-run"]) == 0
    output = capfd.readouterr().out.strip()
    assert json.loads(output) == {"migrated": 1, "rebound": 0, "dry_run": True}
    assert config_path.read_text(encoding="utf-8") == before
    assert not (tmp_path / "vault").exists()

    assert sg.main(["migrate-model-api-keys"]) == 0
    output = capfd.readouterr().out.strip()
    assert json.loads(output) == {"migrated": 1, "rebound": 0, "dry_run": False}
    stored = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    reference = stored["models"]["defaults"][0]["model_client_config"]["api_key"]
    assert reference.startswith("sg://")
    assert sg.get_secret(
        reference,
        expected_model_id="mdl-test",
        expected_api_base="https://api.example.com/v1",
    ) == "sk-plain"


def test_cli_set_model_api_key_uses_flag_and_stdin(tmp_path, monkeypatch, capfd) -> None:
    from io import StringIO

    config_path = _write_media_config(
        tmp_path,
        monkeypatch,
        {
            "defaults": [
                {
                    "model_id": "mdl-test",
                    "model_client_config": {
                        "api_key": "sk-old",
                        "api_base": "https://api.example.com/v1",
                    },
                }
            ]
        },
    )

    assert sg.main(["set-model-api-key", "--model-id", "mdl-test", "--key", "sk-flag"]) == 0
    reference = capfd.readouterr().out.strip()
    stored = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    assert stored["models"]["defaults"][0]["model_client_config"]["api_key"] == reference
    assert sg.get_secret(
        reference,
        expected_model_id="mdl-test",
        expected_api_base="https://api.example.com/v1",
    ) == "sk-flag"

    monkeypatch.setattr("sys.stdin", StringIO("sk-stdin\n"))
    assert sg.main(["set-model-api-key", "--model-id", "mdl-test"]) == 0
    reference = capfd.readouterr().out.strip()
    stored = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    assert stored["models"]["defaults"][0]["model_client_config"]["api_key"] == reference
    assert sg.get_secret(
        reference,
        expected_model_id="mdl-test",
        expected_api_base="https://api.example.com/v1",
    ) == "sk-stdin"


def test_cli_reports_failures_without_modifying_config(tmp_path, monkeypatch, capfd) -> None:
    config_path = _write_media_config(
        tmp_path,
        monkeypatch,
        {
            "defaults": [
                {
                    "model_id": "mdl-test",
                    "model_client_config": {
                        "api_key": "sk-old",
                        "api_base": "https://api.example.com/v1",
                    },
                }
            ]
        },
    )
    before = config_path.read_text(encoding="utf-8")

    assert sg.main(
        ["set-model-api-key", "--model-id", "mdl-missing", "--key", "sk-new"]
    ) == 1
    assert "failed to set model api_key" in capfd.readouterr().err
    assert config_path.read_text(encoding="utf-8") == before

    def _boom(**_kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(sg, "migrate_model_api_keys", _boom)
    assert sg.main(["migrate-model-api-keys"]) == 1
    assert "migration failed: boom" in capfd.readouterr().err
    assert config_path.read_text(encoding="utf-8") == before


@pytest.mark.parametrize(
    "argv",
    [
        ["migrate-model-api-keys", "--unknown-flag"],
        ["set-model-api-key", "--key", "sk-new"],
        ["unknown-command"],
    ],
)
def test_cli_argument_validation_fails_with_exit_2(argv, tmp_path, monkeypatch) -> None:
    config_path = _write_media_config(
        tmp_path,
        monkeypatch,
        {
            "defaults": [
                {
                    "model_id": "mdl-test",
                    "model_client_config": {
                        "api_key": "sk-old",
                        "api_base": "https://api.example.com/v1",
                    },
                }
            ]
        },
    )
    before = config_path.read_text(encoding="utf-8")

    with pytest.raises(SystemExit) as exc:
        sg.main(argv)

    assert exc.value.code == 2
    assert config_path.read_text(encoding="utf-8") == before


def test_disabled_gateway_commands_do_not_write_vault_or_config(
    tmp_path, monkeypatch, capfd
) -> None:
    vault_dir = tmp_path / "vault"
    config_path = _write_media_config(
        tmp_path,
        monkeypatch,
        {
            "defaults": [
                {
                    "model_id": "mdl-test",
                    "model_client_config": {
                        "api_key": "sk-plain",
                        "api_base": "https://api.example.com/v1",
                    },
                }
            ]
        },
    )
    monkeypatch.delenv("JIUWENSWARM_SECURITY_GATEWAY_ENABLED", raising=False)
    monkeypatch.delenv("JIUWENSWARM_SECURITY_GATEWAY_VAULT_DIR", raising=False)
    before = config_path.read_text(encoding="utf-8")

    assert sg.main(["migrate-model-api-keys"]) == 1
    assert "security gateway is disabled" in capfd.readouterr().err
    assert config_path.read_text(encoding="utf-8") == before
    assert not vault_dir.exists()

    assert sg.main(
        ["set-model-api-key", "--model-id", "mdl-test", "--key", "sk-new"]
    ) == 1
    assert "security gateway is disabled" in capfd.readouterr().err
    assert config_path.read_text(encoding="utf-8") == before
    assert not vault_dir.exists()


def test_disabled_gateway_legacy_save_path_falls_back(tmp_path, monkeypatch) -> None:
    monkeypatch.delenv("JIUWENSWARM_SECURITY_GATEWAY_ENABLED", raising=False)
    monkeypatch.delenv("JIUWENSWARM_SECURITY_GATEWAY_VAULT_DIR", raising=False)

    class LegacyCrypto:
        def encrypt(self, value):
            return f"legacy:{value}"

        def decrypt(self, value):
            return value.removeprefix("legacy:")

    monkeypatch.setattr(config_module, "get_crypto_provider", lambda: LegacyCrypto())
    update = {
        "model_id": "mdl-test",
        "model_client_config": {
            "api_key": "sk-new",
            "api_base": "https://api.example.com/v1",
        },
    }
    current = {
        "model_id": "mdl-test",
        "model_client_config": {
            "api_key": "sk-old",
            "api_base": "https://api.example.com/v1",
        },
    }

    config_module._protect_model_key(update, current)

    assert update["model_client_config"]["api_key"] == "legacy:sk-new"
    assert not (tmp_path / "vault").exists()

def test_migrate_is_idempotent_for_bound_reference(tmp_path, monkeypatch) -> None:
    config_path = _write_media_config(
        tmp_path,
        monkeypatch,
        {
            "defaults": [
                {
                    "model_id": "mdl-test",
                    "model_client_config": {
                        "api_key": "sk-plain",
                        "api_base": "https://api.example.com/v1",
                    },
                }
            ]
        },
    )

    assert sg.migrate_model_api_keys() == {"migrated": 1, "rebound": 0, "dry_run": False}
    after_first = config_path.read_text(encoding="utf-8")
    assert sg.migrate_model_api_keys(dry_run=True) == {"migrated": 0, "rebound": 0, "dry_run": True}
    assert sg.migrate_model_api_keys() == {"migrated": 0, "rebound": 0, "dry_run": False}
    assert config_path.read_text(encoding="utf-8") == after_first


def test_set_model_api_key_rechecks_api_base_inside_config_lock(tmp_path, monkeypatch) -> None:
    config_path = _write_media_config(
        tmp_path,
        monkeypatch,
        {
            "defaults": [
                {
                    "model_id": "mdl-test",
                    "model_client_config": {
                        "api_key": "sk-old",
                        "api_base": "https://old.example.com/v1",
                    },
                }
            ]
        },
    )
    real_load = sg._load_config_data

    def _race_load(path):
        # Simulate another writer changing api_base right before our lock-held
        # reload; the writer must read under the lock and bind the new value.
        stored = yaml.safe_load(config_path.read_text(encoding="utf-8"))
        stored["models"]["defaults"][0]["model_client_config"]["api_base"] = "https://new.example.com/v1"
        config_path.write_text(yaml.safe_dump(stored, sort_keys=False), encoding="utf-8")
        config_module._YAML_PARSE_CACHE.clear()
        return real_load(path)

    monkeypatch.setattr(sg, "_load_config_data", _race_load)

    reference = sg.set_model_api_key("mdl-test", "sk-new")

    stored = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    assert stored["models"]["defaults"][0]["model_client_config"]["api_base"] == "https://new.example.com/v1"
    assert sg.get_secret(
        reference,
        expected_model_id="mdl-test",
        expected_api_base="https://new.example.com/v1",
    ) == "sk-new"
    with pytest.raises(sg.SecretBindingError):
        sg.get_secret(
            reference,
            expected_model_id="mdl-test",
            expected_api_base="https://old.example.com/v1",
        )


def test_set_model_api_key_does_not_orphan_record_when_model_disappears(tmp_path, monkeypatch) -> None:
    config_path = _write_media_config(
        tmp_path,
        monkeypatch,
        {
            "defaults": [
                {
                    "model_id": "mdl-test",
                    "model_client_config": {
                        "api_key": "sk-old",
                        "api_base": "https://api.example.com/v1",
                    },
                }
            ]
        },
    )
    real_load = sg._load_config_data

    def _race_load(path):
        # The model disappears before the lock-held reload; no orphan record
        # may be created and the original config entry error is preserved.
        config_path.write_text(
            yaml.safe_dump({"models": {"defaults": []}}, sort_keys=False),
            encoding="utf-8",
        )
        config_module._YAML_PARSE_CACHE.clear()
        return real_load(path)

    monkeypatch.setattr(sg, "_load_config_data", _race_load)

    with pytest.raises(ValueError, match="model_id not found"):
        sg.set_model_api_key("mdl-test", "sk-new")

    reference = sg.reference_for_record(sg.record_id_for_model_api_key("mdl-test"))
    with pytest.raises(sg.SecretNotFoundError):
        sg.get_secret(reference)


def test_resolve_validate_api_key_resolves_model_reference(monkeypatch) -> None:
    import asyncio

    from jiuwenswarm.common.config_panel import models_handlers as mh

    monkeypatch.setenv("PROBE_API_BASE", "https://api.example.com/v1")
    reference = _store(model_id="mdl_probe", value="sk-probe", api_base="https://api.example.com/v1")

    assert asyncio.run(
        mh.resolve_validate_api_key(
            reference,
            api_base="${PROBE_API_BASE}",
            model="probe-model",
            params={"model_id": "mdl_probe"},
        )
    ) == "sk-probe"
    assert asyncio.run(
        mh.resolve_validate_api_key(
            reference,
            api_base="https://attacker.example.net/v1",
            model="probe-model",
            params={"model_id": "mdl_probe"},
        )
    ) == ""


def test_resolve_validate_api_key_resolves_media_reference(monkeypatch) -> None:
    import asyncio

    from jiuwenswarm.common.config_panel import models_handlers as mh

    monkeypatch.setenv("PROBE_MEDIA_BASE", "https://media.example.com/v1")
    record_id = sg.record_id_for_media_api_key("image_gen")
    reference = sg.put_secret(
        record_id,
        "sk-image",
        meta={"section": "image_gen", "api_base_hash": sg.api_base_hash("https://media.example.com/v1")},
    )

    assert asyncio.run(
        mh.resolve_validate_api_key(
            reference,
            api_base="${PROBE_MEDIA_BASE}",
            model="image-model",
            params={},
        )
    ) == "sk-image"


def test_config_validate_handler_never_probes_with_sg_literal(monkeypatch) -> None:
    import asyncio

    from jiuwenswarm.common.config_panel import models_handlers as mh

    captured: dict = {}

    class _Channel:
        async def send_response(self, ws, req_id, *, ok, error, code, payload=None):
            captured.update(ok=ok, error=error, code=code)

    reference = "sg://jiuwenswarm/config/models/mdl_missing/api_key"
    monkeypatch.setattr(mh, "resolve_secret_reference", lambda *a, **k: "")

    asyncio.run(
        mh.config_validate_model_handler(
            _Channel(),
            None,
            "req-1",
            {
                "api_base": "https://api.example.com/v1",
                "api_key": reference,
                "model": "probe-model",
                "model_provider": "OpenAI",
                "model_id": "mdl_missing",
            },
        )
    )
    assert captured["ok"] is False
    assert captured["code"] == "BAD_REQUEST"
    assert "sg://" in captured["error"]
    assert "failed to resolve" in captured["error"]


def test_config_validate_handler_reports_sg_binding_mismatch() -> None:
    import asyncio

    from jiuwenswarm.common.config_panel import models_handlers as mh

    captured: dict = {}

    class _Channel:
        async def send_response(self, ws, req_id, *, ok, error, code, payload=None):
            captured.update(ok=ok, error=error, code=code)

    reference = _store(
        model_id="mdl_probe",
        value="sk-probe",
        api_base="https://api.example.com/v1",
    )

    asyncio.run(
        mh.config_validate_model_handler(
            _Channel(),
            None,
            "req-2",
            {
                "api_base": "https://attacker.example.net/v1",
                "api_key": reference,
                "model": "probe-model",
                "model_provider": "OpenAI",
                "model_id": "mdl_probe",
            },
        )
    )
    assert captured["ok"] is False
    assert captured["code"] == "BAD_REQUEST"
    assert "sg://" in captured["error"]
    assert "failed to resolve" in captured["error"]


def test_set_model_api_key_rolls_back_vault_on_config_write_failure(
    tmp_path, monkeypatch
) -> None:
    config_path = _write_media_config(
        tmp_path,
        monkeypatch,
        {
            "defaults": [
                {
                    "model_id": "mdl-test",
                    "model_client_config": {
                        "api_key": "sk-old",
                        "api_base": "https://api.example.com/v1",
                    },
                }
            ]
        },
    )
    reference = sg.set_model_api_key("mdl-test", "sk-old")
    before = config_path.read_text(encoding="utf-8")

    def _fail_write(*_args, **_kwargs):
        raise sg.HelperError("CONFIG_WRITE_FAILED", "simulated")

    monkeypatch.setattr(sg, "_write_config_atomic", _fail_write)
    with pytest.raises(sg.HelperError) as exc:
        sg.set_model_api_key("mdl-test", "sk-new")
    assert exc.value.code == "CONFIG_WRITE_FAILED"
    assert config_path.read_text(encoding="utf-8") == before
    assert (
        sg.get_secret(
            reference,
            expected_model_id="mdl-test",
            expected_api_base="https://api.example.com/v1",
        )
        == "sk-old"
    )


def test_set_model_api_key_sidecar_failure_does_not_rollback_vault(
    tmp_path, monkeypatch
) -> None:
    config_path = _write_media_config(
        tmp_path,
        monkeypatch,
        {
            "defaults": [
                {
                    "model_id": "mdl-test",
                    "model_client_config": {
                        "api_key": "sk-old",
                        "api_base": "https://api.example.com/v1",
                    },
                }
            ]
        },
    )

    def _boom(*_args, **_kwargs):
        raise RuntimeError("sidecar down")

    monkeypatch.setattr(config_module, "refresh_external_cli_state_sidecar", _boom)
    reference = sg.set_model_api_key("mdl-test", "sk-new")
    stored = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    assert stored["models"]["defaults"][0]["model_client_config"]["api_key"] == reference
    assert (
        sg.get_secret(
            reference,
            expected_model_id="mdl-test",
            expected_api_base="https://api.example.com/v1",
        )
        == "sk-new"
    )


def test_set_model_api_key_lock_timeout_preserves_config_and_vault(
    tmp_path, monkeypatch
) -> None:
    import portalocker

    config_path = _write_media_config(
        tmp_path,
        monkeypatch,
        {
            "defaults": [
                {
                    "model_id": "mdl-test",
                    "model_client_config": {
                        "api_key": "sk-old",
                        "api_base": "https://api.example.com/v1",
                    },
                }
            ]
        },
    )
    reference = sg.set_model_api_key("mdl-test", "sk-old")
    before = config_path.read_text(encoding="utf-8")
    lock_path = config_path.with_name("config.lock")
    held = portalocker.Lock(
        str(lock_path),
        timeout=0,
        flags=portalocker.LockFlags.EXCLUSIVE | portalocker.LockFlags.NON_BLOCKING,
    )
    held.acquire()
    try:
        with pytest.raises(sg.HelperError) as exc:
            sg.set_model_api_key("mdl-test", "sk-new", lock_timeout=0.05)
        assert exc.value.code == "CONFIG_LOCK_TIMEOUT"
    finally:
        held.release()
    assert config_path.read_text(encoding="utf-8") == before
    assert (
        sg.get_secret(
            reference,
            expected_model_id="mdl-test",
            expected_api_base="https://api.example.com/v1",
        )
        == "sk-old"
    )


def test_migrate_backfills_model_id_from_reference_metadata(
    tmp_path, monkeypatch
) -> None:
    api_base = "https://api.example.com/v1"
    reference = sg.put_secret(
        sg.record_id_for_model_api_key("mdl-real"),
        "sk-real",
        meta={
            "model_id": "mdl-real",
            "api_base_hash": sg.api_base_hash(api_base),
        },
    )
    config_path = _write_media_config(
        tmp_path,
        monkeypatch,
        {
            "defaults": [
                {
                    "model_client_config": {
                        "api_key": reference,
                        "api_base": api_base,
                    }
                }
            ]
        },
    )
    before = config_path.read_text(encoding="utf-8")

    assert sg.migrate_model_api_keys(dry_run=True) == {
        "migrated": 0,
        "rebound": 0,
        "dry_run": True,
    }
    assert config_path.read_text(encoding="utf-8") == before
    assert sg.migrate_model_api_keys() == {
        "migrated": 0,
        "rebound": 0,
        "dry_run": False,
    }
    stored = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    entry = stored["models"]["defaults"][0]
    assert entry["model_id"] == "mdl-real"
    assert entry["model_client_config"]["api_key"] == reference
    assert sg.resolve_model_api_keys(
        {
            "items": [
                {
                    "reference": reference,
                    "model_id": "mdl-real",
                    "api_base": api_base,
                }
            ]
        },
        vault_dir=tmp_path / "vault",
    ) == {"ok": True, "secrets": ["sk-real"]}


def test_migrate_backfills_and_normalizes_legacy_reference_without_model_id(
    tmp_path, monkeypatch
) -> None:
    api_base = "https://api.example.com/v1"
    legacy_id = sg.legacy_record_id_for_model_api_key("team/a")
    legacy_reference = sg.put_secret(
        legacy_id,
        "sk-legacy",
        meta={
            "model_id": "team/a",
            "api_base_hash": sg.api_base_hash(api_base),
        },
    )
    config_path = _write_media_config(
        tmp_path,
        monkeypatch,
        {
            "defaults": [
                {
                    "model_client_config": {
                        "api_key": legacy_reference,
                        "api_base": api_base,
                    }
                }
            ]
        },
    )

    assert sg.migrate_model_api_keys() == {
        "migrated": 0,
        "rebound": 1,
        "dry_run": False,
    }
    stored = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    entry = stored["models"]["defaults"][0]
    assert entry["model_id"] == "team/a"
    canonical = sg.reference_for_record(sg.record_id_for_model_api_key("team/a"))
    assert entry["model_client_config"]["api_key"] == canonical
    assert (
        sg.get_secret(
            canonical,
            expected_model_id="team/a",
            expected_api_base=api_base,
        )
        == "sk-legacy"
    )


def test_migrate_leaves_unprovable_reference_without_model_id_untouched(
    tmp_path, monkeypatch
) -> None:
    warnings: list[str] = []
    real_warning = sg.logger.warning

    def _capture(message, *args, **kwargs):
        warnings.append(str(message) % args if args else str(message))
        return real_warning(message, *args, **kwargs)

    monkeypatch.setattr(sg.logger, "warning", _capture)
    api_base = "https://api.example.com/v1"
    # Record id belongs to mdl-a but metadata claims another model: the id
    # cannot be proven from the record, so migration must not guess one.
    reference = sg.put_secret(
        sg.record_id_for_model_api_key("mdl-a"),
        "sk-body",
        meta={
            "model_id": "mdl-other",
            "api_base_hash": sg.api_base_hash(api_base),
        },
    )
    config_path = _write_media_config(
        tmp_path,
        monkeypatch,
        {
            "defaults": [
                {
                    "model_client_config": {
                        "api_key": reference,
                        "api_base": api_base,
                    }
                }
            ]
        },
    )
    before = config_path.read_text(encoding="utf-8")

    assert sg.migrate_model_api_keys(dry_run=True) == {
        "migrated": 0,
        "rebound": 0,
        "dry_run": True,
    }
    assert sg.migrate_model_api_keys() == {
        "migrated": 0,
        "rebound": 0,
        "dry_run": False,
    }
    assert config_path.read_text(encoding="utf-8") == before
    stored = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    entry = stored["models"]["defaults"][0]
    assert "model_id" not in entry
    assert entry["model_client_config"]["api_key"] == reference
    assert any("without a provable model_id" in message for message in warnings)
