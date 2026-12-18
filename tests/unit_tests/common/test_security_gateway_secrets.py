# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Security-gateway references for model api_keys.

The tests exercise the real ``security_gateway`` package in a temporary
vault: reference round-trip, configuration-time resolution, save-path
encryption, legacy fall-through, and the migration command.
"""

from __future__ import annotations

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
    sg.reset_security_gateway_for_tests()
    config_module._YAML_PARSE_CACHE.clear()
    config_module._RESOLVED_CONFIG_CACHE.clear()
    yield
    sg.reset_security_gateway_for_tests()
    config_module._YAML_PARSE_CACHE.clear()
    config_module._RESOLVED_CONFIG_CACHE.clear()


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


def test_migrate_rebinds_existing_reference(tmp_path, monkeypatch) -> None:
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

    result = sg.migrate_model_api_keys()

    assert result == {"migrated": 0, "rebound": 1, "dry_run": False}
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
