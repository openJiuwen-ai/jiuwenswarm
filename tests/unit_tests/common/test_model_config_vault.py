# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Tests for the transactional model-config helper used by Platform writers."""

from __future__ import annotations

import hashlib
import json
import os

import pytest
import yaml

pytest.importorskip("security_gateway")

from jiuwenswarm.common.security import model_config_vault as mv
from jiuwenswarm.common.security import security_gateway as sg


@pytest.fixture(autouse=True)
def _vault_env(tmp_path, monkeypatch):
    monkeypatch.setenv("JIUWENSWARM_SECURITY_GATEWAY_ENABLED", "1")
    monkeypatch.setenv(
        "JIUWENSWARM_SECURITY_GATEWAY_VAULT_DIR", str(tmp_path / "vault")
    )
    monkeypatch.delenv("JIUWENSWARM_SECURITY_GATEWAY_CRYPTO_MODE", raising=False)
    sg.reset_security_gateway_for_tests()
    yield
    sg.reset_security_gateway_for_tests()


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _config(tmp_path, text="models:\n  agentos: []\n"):
    path = tmp_path / "config" / "config.yaml"
    path.parent.mkdir(parents=True)
    path.write_text(text, encoding="utf-8")
    return path, text


def _ref(model_id: str) -> str:
    return sg.reference_for_record(sg.record_id_for_model_api_key(model_id))


def _apply(tmp_path, path, old_text, new_text, operations, **overrides):
    request = {
        "expected_config_sha256": None if old_text is None else _digest(old_text),
        "config_content": new_text,
        "operations": operations,
    }
    request.update(overrides)
    return mv.apply_model_config(
        request,
        config_path=path,
        vault_dir=tmp_path / "vault",
    )


def test_apply_writes_0600_config_and_bound_reference(tmp_path) -> None:
    path, old = _config(tmp_path)
    new = "models:\n  agentos:\n  - model_id: mdl_a\n    model_client_config:\n      api_key: sg://jiuwenswarm/config/models/mdl_a/api_key\n      api_base: http://base/v1\n"
    result = _apply(
        tmp_path,
        path,
        old,
        new,
        [
            {
                "type": "set",
                "model_id": "mdl_a",
                "api_base": "http://base/v1",
                "api_key": "sk-a",
                "field_path": "models.agentos.chat.model_client_config.api_key",
                "expected_fingerprint": "sha256:"
                + hashlib.sha256(b"sk-a").hexdigest()[:12],
            }
        ],
    )
    assert result["ok"] is True
    assert result["results"][0]["reference"] == _ref("mdl_a")
    assert path.read_text(encoding="utf-8") == new
    assert path.stat().st_mode & 0o777 == 0o600
    assert yaml.safe_load(path.read_text())["models"]["agentos"][0]["model_client_config"]["api_key"] == _ref("mdl_a")
    assert (
        sg.get_secret(_ref("mdl_a"), expected_model_id="mdl_a", expected_api_base="http://base/v1")
        == "sk-a"
    )
    with pytest.raises(sg.SecretBindingError):
        sg.get_secret(_ref("mdl_a"), expected_model_id="mdl_a", expected_api_base="http://other/v1")


def test_config_digest_mismatch_writes_nothing(tmp_path) -> None:
    path, old = _config(tmp_path)
    new = "models:\n  agentos: []\n# changed\n"
    with pytest.raises(mv.HelperError) as exc:
        _apply(
            tmp_path,
            path,
            "models:\n  agentos: []\n# different\n",
            new,
            [
                {
                    "type": "set",
                    "model_id": "mdl_a",
                    "api_base": "http://base",
                    "api_key": "sk-a",
                }
            ],
        )
    assert exc.value.code == "CONFIG_CHANGED"
    assert path.read_text(encoding="utf-8") == old
    with pytest.raises(sg.SecretNotFoundError):
        sg.get_secret(_ref("mdl_a"))


def test_config_write_failure_rolls_back_set_overwrite_and_delete(
    tmp_path, monkeypatch
) -> None:
    path, old = _config(tmp_path)
    new = "models:\n  agentos: []\n# newer\n"
    sg.put_secret(
        sg.record_id_for_model_api_key("mdl_old"),
        "sk-old",
        meta={"model_id": "mdl_old", "api_base_hash": sg.api_base_hash("http://old")},
    )

    def fail_write(*args, **kwargs):
        raise mv.HelperError("CONFIG_WRITE_FAILED", "simulated")

    monkeypatch.setattr(mv, "_write_config_atomic", fail_write)
    with pytest.raises(mv.HelperError) as exc:
        _apply(
            tmp_path,
            path,
            old,
            new,
            [
                {
                    "type": "set",
                    "model_id": "mdl_new",
                    "api_base": "http://new",
                    "api_key": "sk-new",
                },
                {
                    "type": "set",
                    "model_id": "mdl_old",
                    "api_base": "http://new",
                    "api_key": "sk-replaced",
                },
                {"type": "delete", "reference": _ref("mdl_old")},
            ],
        )
    assert exc.value.code == "CONFIG_WRITE_FAILED"
    assert path.read_text(encoding="utf-8") == old
    with pytest.raises(sg.SecretNotFoundError):
        sg.get_secret(_ref("mdl_new"))
    # Rollback restores the original record snapshot (secret + binding).
    assert (
        sg.get_secret(_ref("mdl_old"), expected_model_id="mdl_old", expected_api_base="http://old")
        == "sk-old"
    )


def test_rebind_and_copy_binding_rules(tmp_path) -> None:
    path, old = _config(tmp_path)
    _apply(
        tmp_path,
        path,
        old,
        "models:\n  agentos: []\n# 1\n",
        [
            {
                "type": "set",
                "model_id": "mdl_a",
                "api_base": "http://old/v1",
                "api_key": "sk-a",
            }
        ],
    )
    current = path.read_text()
    fp = "sha256:" + hashlib.sha256(b"sk-a").hexdigest()[:12]
    # Wrong fingerprint on rebind is rejected without changing the binding.
    with pytest.raises(mv.HelperError) as exc:
        _apply(
            tmp_path,
            path,
            current,
            current + "# 2\n",
            [
                {
                    "type": "rebind",
                    "model_id": "mdl_a",
                    "api_base": "http://new/v1",
                    "expected_fingerprint": "sha256:000000000000",
                }
            ],
        )
    assert exc.value.code == "FINGERPRINT_MISMATCH"
    _apply(
        tmp_path,
        path,
        current,
        current + "# 2\n",
        [
            {
                "type": "rebind",
                "model_id": "mdl_a",
                "api_base": "http://new/v1",
                "expected_fingerprint": fp,
            }
        ],
    )
    assert (
        sg.get_secret(_ref("mdl_a"), expected_model_id="mdl_a", expected_api_base="http://new/v1")
        == "sk-a"
    )
    # Copy with a matching fingerprint creates an independent record.
    current = path.read_text()
    _apply(
        tmp_path,
        path,
        current,
        current + "# 3\n",
        [
            {
                "type": "copy",
                "source_reference": _ref("mdl_a"),
                "model_id": "mdl_b",
                "api_base": "http://new/v1",
                "expected_fingerprint": fp,
            }
        ],
    )
    assert (
        sg.get_secret(_ref("mdl_b"), expected_model_id="mdl_b", expected_api_base="http://new/v1")
        == "sk-a"
    )
    # Copy with a different fingerprint fails closed.
    current = path.read_text()
    with pytest.raises(mv.HelperError) as exc:
        _apply(
            tmp_path,
            path,
            current,
            current + "# 4\n",
            [
                {
                    "type": "copy",
                    "source_reference": _ref("mdl_a"),
                    "model_id": "mdl_c",
                    "api_base": "http://new/v1",
                    "expected_fingerprint": "sha256:111111111111",
                }
            ],
        )
    assert exc.value.code == "FINGERPRINT_MISMATCH"
    with pytest.raises(sg.SecretNotFoundError):
        sg.get_secret(_ref("mdl_c"))


def test_verify_checks_fingerprint_and_binding_without_mutation(tmp_path) -> None:
    path, old = _config(tmp_path)
    set_fp = "sha256:" + hashlib.sha256(b"sk-a").hexdigest()[:12]
    result = _apply(
        tmp_path,
        path,
        old,
        "models:\n  agentos: []\n# 1\n",
        [
            {
                "type": "set",
                "model_id": "mdl_a",
                "api_base": "http://base/v1",
                "api_key": "sk-a",
            }
        ],
    )
    assert result["ok"] is True
    current = path.read_text(encoding="utf-8")
    result = _apply(
        tmp_path,
        path,
        current,
        current + "# 2\n",
        [
            {
                "type": "verify",
                "model_id": "mdl_a",
                "api_base": "http://base/v1",
                "expected_fingerprint": set_fp,
            }
        ],
    )
    assert result["results"] == [{"type": "verify", "verified": True}]
    current = path.read_text(encoding="utf-8")
    with pytest.raises(mv.HelperError) as exc:
        _apply(
            tmp_path,
            path,
            current,
            current + "# 3\n",
            [
                {
                    "type": "verify",
                    "model_id": "mdl_a",
                    "api_base": "http://base/v1",
                    "expected_fingerprint": "sha256:111111111111",
                }
            ],
        )
    assert exc.value.code == "FINGERPRINT_MISMATCH"
    with pytest.raises(mv.HelperError) as exc:
        _apply(
            tmp_path,
            path,
            current,
            current + "# 3\n",
            [
                {
                    "type": "verify",
                    "model_id": "mdl_a",
                    "api_base": "http://wrong/v1",
                    "expected_fingerprint": set_fp,
                }
            ],
        )
    assert exc.value.code == "SECRET_BINDING_MISMATCH"
    assert path.read_text(encoding="utf-8") == current


def test_resolve_checks_binding_and_returns_secrets(tmp_path) -> None:
    path, old = _config(tmp_path)
    _apply(
        tmp_path,
        path,
        old,
        "models:\n  agentos: []\n# 1\n",
        [
            {
                "type": "set",
                "model_id": "mdl_a",
                "api_base": "http://base/v1",
                "api_key": "sk-a",
            }
        ],
    )
    result = mv.resolve_model_api_keys(
        {
            "items": [
                {
                    "reference": _ref("mdl_a"),
                    "model_id": "mdl_a",
                    "api_base": "http://base/v1",
                }
            ]
        },
        vault_dir=tmp_path / "vault",
    )
    assert result == {"ok": True, "secrets": ["sk-a"]}
    with pytest.raises(mv.HelperError) as exc:
        mv.resolve_model_api_keys(
            {
                "items": [
                    {
                        "reference": _ref("mdl_a"),
                        "model_id": "mdl_a",
                        "api_base": "http://wrong/v1",
                    }
                ]
            },
            vault_dir=tmp_path / "vault",
        )
    assert exc.value.code == "SECRET_BINDING_MISMATCH"


def test_cli_error_is_structured_and_secret_free(tmp_path, monkeypatch, capfd) -> None:
    path, old = _config(tmp_path)
    request = {
        "expected_config_sha256": _digest("wrong"),
        "config_content": old,
        "operations": [
            {
                "type": "set",
                "model_id": "mdl_a",
                "api_base": "http://base",
                "api_key": "sk-super-secret",
            }
        ],
    }
    monkeypatch.setattr(
        "sys.stdin",
        type("In", (), {"buffer": __import__("io").BytesIO(json.dumps(request).encode())})(),
    )
    rc = sg.main(
        [
            "apply-model-api-keys",
            "--config-path",
            str(path),
            "--vault-dir",
            str(tmp_path / "vault"),
        ]
    )
    captured = capfd.readouterr()
    assert rc == 1
    assert "sk-super-secret" not in captured.out
    assert "sk-super-secret" not in captured.err
    assert json.loads(captured.out)["error"]["code"] == "CONFIG_CHANGED"
    assert path.read_text(encoding="utf-8") == old
    assert os.path.exists(path)
