# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Tests for the transactional model-config helper used by Platform writers."""

from __future__ import annotations

import hashlib
import io
import json
import os
import sys
import threading

import pytest
import yaml

pytest.importorskip("security_gateway")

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
    if os.name == "posix":
        path.chmod(0o600)
    return path, text


def _ref(model_id: str) -> str:
    return sg.reference_for_record(sg.record_id_for_model_api_key(model_id))


def _media_ref(section: str = "image_gen") -> str:
    return sg.reference_for_record(sg.record_id_for_media_api_key(section))


def _apply(tmp_path, path, old_text, new_text, operations, **overrides):
    request = {
        "expected_config_sha256": None if old_text is None else _digest(old_text),
        "config_content": new_text,
        "operations": operations,
    }
    request.update(overrides)
    return sg.apply_model_config(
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
    if os.name == "posix":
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
    with pytest.raises(sg.HelperError) as exc:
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
        raise sg.HelperError("CONFIG_WRITE_FAILED", "simulated")

    monkeypatch.setattr(sg, "_write_config_atomic", fail_write)
    with pytest.raises(sg.HelperError) as exc:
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
    with pytest.raises(sg.HelperError) as exc:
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
    with pytest.raises(sg.HelperError) as exc:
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
    with pytest.raises(sg.HelperError) as exc:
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
    with pytest.raises(sg.HelperError) as exc:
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
    result = sg.resolve_model_api_keys(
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
    with pytest.raises(sg.HelperError) as exc:
        sg.resolve_model_api_keys(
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
        type("In", (), {"buffer": io.BytesIO(json.dumps(request).encode())})(),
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


def _ops_set(model_id: str, api_key: str, api_base: str = "http://base/v1"):
    return {
        "type": "set",
        "model_id": model_id,
        "api_base": api_base,
        "api_key": api_key,
    }


def test_transaction_mid_operation_failure_rolls_back_prior_ops(tmp_path) -> None:
    path, old = _config(tmp_path)
    new = "models:\n  agentos: []\n# mid-fail\n"
    sg.put_secret(
        sg.record_id_for_model_api_key("mdl_old"),
        "sk-old",
        meta={"model_id": "mdl_old", "api_base_hash": sg.api_base_hash("http://old/v1")},
    )
    with pytest.raises(sg.HelperError) as exc:
        _apply(
            tmp_path,
            path,
            old,
            new,
            [
                _ops_set("mdl_new", "sk-new", "http://new/v1"),
                _ops_set("mdl_old", "sk-replaced", "http://new/v1"),
                {
                    "type": "verify",
                    "model_id": "mdl_missing",
                    "api_base": "http://base/v1",
                },
            ],
        )
    assert exc.value.code == "SECRET_NOT_FOUND"
    assert path.read_text(encoding="utf-8") == old
    with pytest.raises(sg.SecretNotFoundError):
        sg.get_secret(_ref("mdl_new"))
    assert (
        sg.get_secret(_ref("mdl_old"), expected_model_id="mdl_old", expected_api_base="http://old/v1")
        == "sk-old"
    )


def _fsync_fail_for(predicate):
    real_fsync = os.fsync

    def _fake(fd):
        try:
            target = os.readlink(f"/proc/self/fd/{fd}")
        except OSError:
            target = ""
        if predicate(target, fd):
            raise OSError("simulated fsync failure")
        return real_fsync(fd)

    return _fake


@pytest.mark.skipif(sys.platform != "linux", reason="uses /proc/self/fd")
@pytest.mark.parametrize("payload_size", [128, 16 * 1024])
def test_fsync_sees_flushed_complete_config(tmp_path, monkeypatch, payload_size) -> None:
    path, old = _config(tmp_path)
    comment = "#" + "x" * payload_size + "\n"
    new = "models:\n  agentos: []\n" + comment
    assert len(new.encode("utf-8")) > payload_size
    observed: list[bytes] = []
    real_fsync = os.fsync

    def _spy(fd):
        try:
            target = os.readlink(f"/proc/self/fd/{fd}")
        except OSError:
            target = ""
        if ".atomic-" in target:
            with open(target, "rb") as snapshot:
                observed.append(snapshot.read())
        return real_fsync(fd)

    monkeypatch.setattr(sg.os, "fsync", _spy)
    result = _apply(tmp_path, path, old, new, [_ops_set("mdl_a", "sk-a")])
    assert result["ok"] is True
    assert observed == [new.encode("utf-8")]
    assert path.read_text(encoding="utf-8") == new


@pytest.mark.skipif(sys.platform != "linux", reason="uses /proc/self/fd")
def test_pre_commit_fsync_failure_rolls_back_vault(tmp_path, monkeypatch) -> None:
    path, old = _config(tmp_path)
    new = "models:\n  agentos: []\n# pre-commit\n"
    monkeypatch.setattr(
        sg.os,
        "fsync",
        _fsync_fail_for(lambda target, _fd: ".atomic-" in target),
    )
    with pytest.raises(sg.HelperError) as exc:
        _apply(tmp_path, path, old, new, [_ops_set("mdl_a", "sk-a")])
    assert exc.value.code == "CONFIG_WRITE_FAILED"
    assert path.read_text(encoding="utf-8") == old
    with pytest.raises(sg.SecretNotFoundError):
        sg.get_secret(_ref("mdl_a"))


@pytest.mark.skipif(sys.platform != "linux", reason="uses /proc/self/fd")
def test_post_commit_dir_fsync_warning_does_not_rollback_vault(tmp_path, monkeypatch) -> None:
    path, old = _config(tmp_path)
    new = "models:\n  agentos: []\n# post-commit\n"
    config_dir = str(path.parent.resolve())
    monkeypatch.setattr(
        sg.os,
        "fsync",
        _fsync_fail_for(lambda target, _fd: target == config_dir),
    )
    result = _apply(tmp_path, path, old, new, [_ops_set("mdl_a", "sk-a")])
    assert result["ok"] is True
    assert result["warnings"] == ["CONFIG_DIRSYNC_FAILED"]
    assert path.read_text(encoding="utf-8") == new
    assert (
        sg.get_secret(_ref("mdl_a"), expected_model_id="mdl_a", expected_api_base="http://base/v1")
        == "sk-a"
    )


def test_explicit_vault_dir_does_not_touch_env_or_global_cache(tmp_path, monkeypatch) -> None:
    monkeypatch.delenv("JIUWENSWARM_SECURITY_GATEWAY_ENABLED", raising=False)
    monkeypatch.delenv("JIUWENSWARM_SECURITY_GATEWAY_VAULT_DIR", raising=False)
    path, old = _config(tmp_path)
    new = "models:\n  agentos: []\n# explicit\n"
    result = _apply(tmp_path, path, old, new, [_ops_set("mdl_a", "sk-a")])
    assert result["ok"] is True
    assert "JIUWENSWARM_SECURITY_GATEWAY_ENABLED" not in os.environ
    assert "JIUWENSWARM_SECURITY_GATEWAY_VAULT_DIR" not in os.environ
    state = sg.vault_state_for_tests()
    assert state["handle"] is None
    assert state["dir"] == ""
    with sg.open_vault_at(tmp_path / "vault") as vault:
        assert (
            sg.get_secret(
                _ref("mdl_a"),
                expected_model_id="mdl_a",
                expected_api_base="http://base/v1",
                vault=vault,
            )
            == "sk-a"
        )


def test_concurrent_different_vault_dirs_stay_isolated(tmp_path) -> None:
    configs = {}
    for name in ("a", "b"):
        path, old = _config(
            tmp_path / name,
            text="models:\n  agentos: []\n",
        )
        configs[name] = (path, old)
    barrier = threading.Barrier(2)
    errors: list[BaseException] = []
    results: dict[str, dict] = {}

    def run(name: str) -> None:
        path, old = configs[name]
        try:
            barrier.wait(timeout=5)
            results[name] = sg.apply_model_config(
                {
                    "expected_config_sha256": _digest(old),
                    "config_content": old + f"# {name}\n",
                    "operations": [_ops_set(f"mdl_{name}", f"sk-{name}")],
                },
                config_path=path,
                vault_dir=tmp_path / f"vault_{name}",
            )
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=run, args=(name,)) for name in ("a", "b")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=15)
    assert not errors
    assert results["a"]["ok"] is True and results["b"]["ok"] is True
    state = sg.vault_state_for_tests()
    assert state["handle"] is None and state["dir"] == ""
    with sg.open_vault_at(tmp_path / "vault_a") as vault_a:
        assert sg.get_secret(_ref("mdl_a"), vault=vault_a) == "sk-a"
        with pytest.raises(sg.SecretNotFoundError):
            sg.get_secret(_ref("mdl_b"), vault=vault_a)
    with sg.open_vault_at(tmp_path / "vault_b") as vault_b:
        assert sg.get_secret(_ref("mdl_b"), vault=vault_b) == "sk-b"


def test_enabled_explicit_false_rejects_writes_but_resolve_still_reads(tmp_path, monkeypatch) -> None:
    path, old = _config(tmp_path)
    new = "models:\n  agentos: []\n# enabled\n"
    _apply(tmp_path, path, old, new, [_ops_set("mdl_a", "sk-a")])
    monkeypatch.setenv("JIUWENSWARM_SECURITY_GATEWAY_ENABLED", "0")
    before = path.read_text(encoding="utf-8")
    with pytest.raises(sg.HelperError) as exc:
        _apply(tmp_path, path, before, before + "# 2\n", [_ops_set("mdl_b", "sk-b")])
    assert exc.value.code == "SECURITY_GATEWAY_DISABLED"
    assert path.read_text(encoding="utf-8") == before
    with pytest.raises(sg.SecretNotFoundError):
        sg.get_secret(_ref("mdl_b"), expected_model_id="mdl_b", expected_api_base="http://base/v1")
    resolved = sg.resolve_model_api_keys(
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
    assert resolved == {"ok": True, "secrets": ["sk-a"]}


def test_cli_enabled_false_returns_structured_error(tmp_path, monkeypatch, capfd) -> None:
    path, old = _config(tmp_path)
    monkeypatch.setenv("JIUWENSWARM_SECURITY_GATEWAY_ENABLED", "0")
    request = {
        "expected_config_sha256": _digest(old),
        "config_content": old + "# 2\n",
        "operations": [_ops_set("mdl_a", "sk-super-secret")],
    }
    monkeypatch.setattr(
        "sys.stdin",
        type("In", (), {"buffer": io.BytesIO(json.dumps(request).encode())})(),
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
    assert json.loads(captured.out)["error"]["code"] == "SECURITY_GATEWAY_DISABLED"
    assert "sk-super-secret" not in captured.out + captured.err
    assert path.read_text(encoding="utf-8") == old
    assert not (tmp_path / "vault").exists()


@pytest.mark.skipif(os.name != "posix", reason="POSIX fchmod/fchown semantics")
def test_write_without_fchmod_or_fchown_succeeds(tmp_path, monkeypatch) -> None:
    path, old = _config(tmp_path)
    new = "models:\n  agentos: []\n# no-fchmod\n"
    monkeypatch.delattr(sg.os, "fchmod", raising=False)
    monkeypatch.delattr(sg.os, "fchown", raising=False)
    result = _apply(tmp_path, path, old, new, [_ops_set("mdl_a", "sk-a")])
    assert result["ok"] is True
    assert path.read_text(encoding="utf-8") == new
    assert path.stat().st_mode & 0o777 == 0o600


def test_resolve_rejects_missing_fields_and_strict_binding_mismatch(tmp_path) -> None:
    path, old = _config(tmp_path)
    _apply(tmp_path, path, old, old + "# 1\n", [_ops_set("mdl_a", "sk-a")])
    vault_dir = tmp_path / "vault"
    with pytest.raises(sg.HelperError) as exc:
        sg.resolve_model_api_keys(
            {"items": [{"reference": _ref("mdl_a"), "api_base": "http://base/v1"}]},
            vault_dir=vault_dir,
        )
    assert exc.value.code == "MODEL_ID_REQUIRED"
    with pytest.raises(sg.HelperError) as exc:
        sg.resolve_model_api_keys(
            {"items": [{"reference": _ref("mdl_a"), "model_id": "mdl_a"}]},
            vault_dir=vault_dir,
        )
    assert exc.value.code == "API_BASE_REQUIRED"
    with pytest.raises(sg.HelperError) as exc:
        sg.resolve_model_api_keys(
            {
                "items": [
                    {
                        "reference": _ref("mdl_a"),
                        "model_id": "mdl_a",
                        "api_base": "http://wrong/v1",
                    }
                ]
            },
            vault_dir=vault_dir,
        )
    assert exc.value.code == "SECRET_BINDING_MISMATCH"
    with pytest.raises(sg.HelperError) as exc:
        sg.resolve_model_api_keys(
            {
                "items": [
                    {
                        "reference": _ref("mdl_a"),
                        "model_id": "mdl_other",
                        "api_base": "http://base/v1",
                    }
                ]
            },
            vault_dir=vault_dir,
        )
    assert exc.value.code == "SECRET_BINDING_MISMATCH"


def test_config_lock_timeout_and_unavailable_classification(tmp_path, monkeypatch) -> None:
    import portalocker

    path, old = _config(tmp_path)
    lock_path = path.with_name("config.lock")
    flags = portalocker.LockFlags.EXCLUSIVE | portalocker.LockFlags.NON_BLOCKING
    held = portalocker.Lock(str(lock_path), timeout=0, flags=flags)
    held.acquire()
    try:
        with pytest.raises(sg.HelperError) as exc:
            sg.apply_model_config(
                {
                    "expected_config_sha256": _digest(old),
                    "config_content": old + "# held\n",
                    "operations": [_ops_set("mdl_a", "sk-a")],
                },
                config_path=path,
                vault_dir=tmp_path / "vault",
                lock_timeout=0.05,
            )
        assert exc.value.code == "CONFIG_LOCK_TIMEOUT"
    finally:
        held.release()
    assert path.read_text(encoding="utf-8") == old

    class _BoomLock:
        def __init__(self, *args, **kwargs):
            raise portalocker.exceptions.LockException("timeout-like message")

    monkeypatch.setattr(portalocker, "Lock", _BoomLock)
    with pytest.raises(sg.HelperError) as exc:
        sg.apply_model_config(
            {
                "expected_config_sha256": _digest(old),
                "config_content": old + "# boom\n",
                "operations": [_ops_set("mdl_a", "sk-a")],
            },
            config_path=path,
            vault_dir=tmp_path / "vault",
            lock_timeout=0.05,
        )
    assert exc.value.code == "CONFIG_LOCK_UNAVAILABLE"


def test_multimodal_recovery_failure_refuses_write(tmp_path) -> None:
    path, old = _config(tmp_path)
    journal = path.with_name(".multimodal-transaction.json")
    journal.write_text("{not valid json", encoding="utf-8")
    with pytest.raises(sg.HelperError) as exc:
        _apply(tmp_path, path, old, old + "# 2\n", [_ops_set("mdl_a", "sk-a")])
    assert exc.value.code == "MM_RECOVERY_REQUIRED"
    assert path.read_text(encoding="utf-8") == old
    assert journal.exists()
    with pytest.raises(sg.SecretNotFoundError):
        sg.get_secret(_ref("mdl_a"))


@pytest.mark.skipif(os.name != "posix", reason="POSIX symlink semantics")
def test_symlink_config_is_rejected_before_vault_mutation(tmp_path) -> None:
    target, old = _config(tmp_path)
    link = target.with_name("linked.yaml")
    link.symlink_to(target)
    with pytest.raises(sg.HelperError) as exc:
        sg.apply_model_config(
            {
                "expected_config_sha256": _digest(old),
                "config_content": old + "# via-link\n",
                "operations": [_ops_set("mdl_a", "sk-a")],
            },
            config_path=link,
            vault_dir=tmp_path / "vault",
        )
    assert exc.value.code == "CONFIG_SYMLINK"
    assert target.read_text(encoding="utf-8") == old
    with pytest.raises(sg.SecretNotFoundError):
        sg.get_secret(_ref("mdl_a"))


def test_explicit_vault_keeps_other_directory_global_handle_open(tmp_path) -> None:
    # Fixture env points the process-wide handle at tmp_path/vault.
    global_ref = sg.put_secret(
        sg.record_id_for_model_api_key("mdl_global"),
        "sk-global",
        meta={"model_id": "mdl_global", "api_base_hash": sg.api_base_hash("http://g/v1")},
    )
    global_handle = sg.vault_state_for_tests()["handle"]
    assert global_handle is not None
    other_config = tmp_path / "other" / "config" / "config.yaml"
    other_config.parent.mkdir(parents=True)
    other_text = "models:\n  agentos: []\n"
    other_config.write_text(other_text, encoding="utf-8")
    result = sg.apply_model_config(
        {
            "expected_config_sha256": _digest(other_text),
            "config_content": other_text + "# other\n",
            "operations": [_ops_set("mdl_other", "sk-other")],
        },
        config_path=other_config,
        vault_dir=tmp_path / "other" / "vault",
    )
    assert result["ok"] is True
    assert sg.vault_state_for_tests()["handle"] is global_handle
    assert (
        sg.get_secret(
            global_ref,
            expected_model_id="mdl_global",
            expected_api_base="http://g/v1",
        )
        == "sk-global"
    )
    with pytest.raises(sg.SecretNotFoundError):
        sg.get_secret(
            _ref("mdl_other"),
            expected_model_id="mdl_other",
            expected_api_base="http://base/v1",
        )


def test_pinned_cached_handle_survives_global_directory_switch(
    tmp_path, monkeypatch
) -> None:
    reference = sg.put_secret(
        sg.record_id_for_model_api_key("mdl_pin"),
        "sk-pin",
        meta={
            "model_id": "mdl_pin",
            "api_base_hash": sg.api_base_hash("http://pin/v1"),
        },
    )
    old_handle = sg.vault_state_for_tests()["handle"]
    assert old_handle is not None
    with sg.open_vault_at(tmp_path / "vault") as pinned:
        assert pinned is old_handle
        assert sg.vault_state_for_tests()["pins"][id(pinned)] == 1
        monkeypatch.setenv(
            "JIUWENSWARM_SECURITY_GATEWAY_VAULT_DIR", str(tmp_path / "vault2")
        )
        new_handle = sg.open_vault(force=True)
        assert new_handle is not None and new_handle is not pinned
        state = sg.vault_state_for_tests()
        assert state["handle"] is new_handle
        assert id(pinned) in state["retired"]
        assert sg.get_secret(reference, vault=pinned) == "sk-pin"
        assert (
            sg.secret_reference_meta(reference, vault=pinned).get("model_id")
            == "mdl_pin"
        )
    state = sg.vault_state_for_tests()
    assert id(pinned) not in state["retired"]
    assert state["pins"] == {}


def test_concurrent_open_vault_at_same_dir_opens_once(tmp_path, monkeypatch) -> None:
    """Concurrent explicit-dir callers share one handle and reuse the cache.

    The vault library allows only one open handle per database per process, so
    the first miss must open under the lock and later callers must reuse that
    handle instead of racing into a second Vault.open().
    """
    from security_gateway.vault import Vault

    opens: list[str] = []
    orig_open = Vault.open.__func__

    def counting_open(cls, cfg, schema, **kwargs):
        opens.append(cfg.data_dir)
        return orig_open(cls, cfg, schema, **kwargs)

    monkeypatch.setattr(Vault, "open", classmethod(counting_open))
    vault_dir = tmp_path / "vault"
    barrier = threading.Barrier(4)
    errors: list[BaseException] = []

    def worker() -> None:
        try:
            barrier.wait(timeout=5)
            with sg.open_vault_at(vault_dir) as vault:
                assert vault is not None
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=15)
    assert not errors
    assert len(opens) == 1
    with sg.open_vault_at(vault_dir) as again:
        assert again is not None
    assert len(opens) == 1
    assert sg.vault_state_for_tests()["pins"] == {}


def test_open_vault_at_symlink_alias_reuses_handle(tmp_path, monkeypatch) -> None:
    """A symlink spelling of the vault directory shares the same handle.

    The comparison key is the realpath: otherwise a second Vault.open() on
    the same database would be attempted and refused in-process.
    """
    from security_gateway.vault import Vault

    vault_dir = tmp_path / "vault"
    vault_dir.mkdir()
    alias = tmp_path / "vault-alias"
    alias.symlink_to(vault_dir, target_is_directory=True)
    opens: list[str] = []
    orig_open = Vault.open.__func__

    def counting_open(cls, cfg, schema, **kwargs):
        opens.append(cfg.data_dir)
        return orig_open(cls, cfg, schema, **kwargs)

    monkeypatch.setattr(Vault, "open", classmethod(counting_open))
    with sg.open_vault_at(vault_dir) as real_handle:
        with sg.open_vault_at(alias) as alias_handle:
            assert alias_handle is real_handle
    with sg.open_vault_at(alias) as again:
        assert again is real_handle
    assert len(opens) == 1


def test_emit_result_and_error_handle_short_writes_and_eintr(monkeypatch) -> None:
    written: list[bytes] = []
    calls = {"n": 0}

    def fake_write(fd, data):
        assert fd == 1
        calls["n"] += 1
        if calls["n"] in (2, 5):
            raise InterruptedError("interrupted")
        chunk = min(3, len(data))
        written.append(bytes(data[:chunk]))
        return chunk

    monkeypatch.setattr(sg.os, "write", fake_write)
    assert sg.emit_result({"ok": True, "text": "密钥"}, code=7) == 7
    out = b"".join(written)
    assert json.loads(out.decode("utf-8")) == {"ok": True, "text": "密钥"}
    assert out.endswith(b"\n")

    written.clear()
    calls["n"] = 0
    assert sg.emit_error(sg.HelperError("CONFIG_WRITE_FAILED", "boom")) == 1
    out = b"".join(written)
    assert json.loads(out.decode("utf-8")) == {
        "ok": False,
        "error": {"code": "CONFIG_WRITE_FAILED", "message": "boom"},
    }
    assert out.endswith(b"\n")


def test_emit_result_and_error_swallow_broken_pipe(monkeypatch) -> None:
    calls: list[bytes] = []

    def broken_write(fd, data):
        assert fd == 1
        calls.append(bytes(data))
        raise BrokenPipeError()

    monkeypatch.setattr(sg.os, "write", broken_write)
    assert sg.emit_result({"ok": True}, code=0) == 0
    assert sg.emit_error(RuntimeError("boom")) == 1
    assert len(calls) == 2


def test_media_reference_verify_delete_and_resolve(tmp_path) -> None:
    path, old = _config(tmp_path)
    media_ref = _media_ref()
    api_base = "http://media.example/v1"
    fingerprint = "sha256:" + hashlib.sha256(b"sk-media").hexdigest()[:12]
    result = _apply(
        tmp_path,
        path,
        old,
        old + "# media-set\n",
        [
            {
                "type": "set",
                "media_section": "image_gen",
                "api_base": api_base,
                "api_key": "sk-media",
                "field_path": "models.image_gen.model_client_config.api_key",
            }
        ],
    )
    assert result["results"][0]["reference"] == media_ref
    current = path.read_text(encoding="utf-8")

    result = _apply(
        tmp_path,
        path,
        current,
        current + "# verify-explicit\n",
        [
            {
                "type": "verify",
                "media_section": "image_gen",
                "reference": media_ref,
                "api_base": api_base,
                "expected_fingerprint": fingerprint,
            }
        ],
    )
    assert result["results"] == [{"type": "verify", "verified": True}]
    current = path.read_text(encoding="utf-8")

    result = _apply(
        tmp_path,
        path,
        current,
        current + "# verify-inferred\n",
        [
            {
                "type": "verify",
                "reference": media_ref,
                "api_base": api_base,
                "expected_fingerprint": fingerprint,
            }
        ],
    )
    assert result["results"] == [{"type": "verify", "verified": True}]
    current = path.read_text(encoding="utf-8")

    with pytest.raises(sg.HelperError) as exc:
        _apply(
            tmp_path,
            path,
            current,
            current + "# verify-wrong-base\n",
            [
                {
                    "type": "verify",
                    "media_section": "image_gen",
                    "api_base": "http://wrong.example/v1",
                }
            ],
        )
    assert exc.value.code == "SECRET_BINDING_MISMATCH"
    assert path.read_text(encoding="utf-8") == current

    vault_dir = tmp_path / "vault"
    assert sg.resolve_model_api_keys(
        {
            "items": [
                {
                    "reference": media_ref,
                    "media_section": "image_gen",
                    "api_base": api_base,
                }
            ]
        },
        vault_dir=vault_dir,
    ) == {"ok": True, "secrets": ["sk-media"]}
    assert sg.resolve_model_api_keys(
        {"items": [{"reference": media_ref, "api_base": api_base}]},
        vault_dir=vault_dir,
    ) == {"ok": True, "secrets": ["sk-media"]}
    assert sg.resolve_model_api_keys(
        {
            "items": [
                {
                    "reference": media_ref,
                    "model_id": "image_gen",
                    "api_base": api_base,
                }
            ]
        },
        vault_dir=vault_dir,
    ) == {"ok": True, "secrets": ["sk-media"]}
    with pytest.raises(sg.HelperError) as exc:
        sg.resolve_model_api_keys(
            {
                "items": [
                    {
                        "reference": media_ref,
                        "media_section": "image_gen",
                        "api_base": "http://wrong.example/v1",
                    }
                ]
            },
            vault_dir=vault_dir,
        )
    assert exc.value.code == "SECRET_BINDING_MISMATCH"
    with pytest.raises(sg.HelperError) as exc:
        sg.resolve_model_api_keys(
            {
                "items": [
                    {
                        "reference": media_ref,
                        "model_id": "other_model",
                        "api_base": api_base,
                    }
                ]
            },
            vault_dir=vault_dir,
        )
    assert exc.value.code == "SECRET_BINDING_MISMATCH"

    result = _apply(
        tmp_path,
        path,
        current,
        current + "# media-delete\n",
        [{"type": "delete", "reference": media_ref}],
    )
    assert result["results"] == [{"type": "delete", "deleted": True}]
    with pytest.raises(sg.SecretNotFoundError):
        sg.get_secret(media_ref)


def test_media_delete_rolls_back_on_config_write_failure(tmp_path, monkeypatch) -> None:
    path, old = _config(tmp_path)
    media_ref = _media_ref()
    api_base = "http://media.example/v1"
    _apply(
        tmp_path,
        path,
        old,
        old + "# media\n",
        [
            {
                "type": "set",
                "media_section": "image_gen",
                "api_base": api_base,
                "api_key": "sk-media",
            }
        ],
    )
    current = path.read_text(encoding="utf-8")

    def fail_write(*args, **kwargs):
        raise sg.HelperError("CONFIG_WRITE_FAILED", "simulated")

    monkeypatch.setattr(sg, "_write_config_atomic", fail_write)
    with pytest.raises(sg.HelperError) as exc:
        _apply(
            tmp_path,
            path,
            current,
            current + "# fail\n",
            [{"type": "delete", "reference": media_ref}],
        )
    assert exc.value.code == "CONFIG_WRITE_FAILED"
    assert path.read_text(encoding="utf-8") == current
    assert (
        sg.get_secret(media_ref, media_section="image_gen", expected_api_base=api_base)
        == "sk-media"
    )


def test_copy_rejects_media_source_reference(tmp_path) -> None:
    path, old = _config(tmp_path)
    media_ref = _media_ref()
    _apply(
        tmp_path,
        path,
        old,
        old + "# media\n",
        [
            {
                "type": "set",
                "media_section": "image_gen",
                "api_base": "http://media.example/v1",
                "api_key": "sk-media",
            }
        ],
    )
    current = path.read_text(encoding="utf-8")
    fingerprint = "sha256:" + hashlib.sha256(b"sk-media").hexdigest()[:12]
    with pytest.raises(sg.HelperError) as exc:
        _apply(
            tmp_path,
            path,
            current,
            current + "# copy\n",
            [
                {
                    "type": "copy",
                    "source_reference": media_ref,
                    "model_id": "mdl_copy",
                    "api_base": "http://base/v1",
                    "expected_fingerprint": fingerprint,
                }
            ],
        )
    assert exc.value.code == "INVALID_REFERENCE"
    assert path.read_text(encoding="utf-8") == current
    with pytest.raises(sg.SecretNotFoundError):
        sg.get_secret(_ref("mdl_copy"))


def test_verify_rejects_media_reference_with_conflicting_model_id(tmp_path) -> None:
    path, old = _config(tmp_path)
    media_ref = _media_ref()
    media_base = "http://media.example/v1"
    chat_base = "http://chat.example/v1"
    _apply(
        tmp_path,
        path,
        old,
        old + "# media-and-chat\n",
        [
            {
                "type": "set",
                "media_section": "image_gen",
                "api_base": media_base,
                "api_key": "sk-media",
            },
            {
                "type": "set",
                "model_id": "mdl_a",
                "api_base": chat_base,
                "api_key": "sk-chat",
            },
        ],
    )
    current = path.read_text(encoding="utf-8")
    for op in (
        {
            "type": "verify",
            "model_id": "mdl_a",
            "reference": media_ref,
            "api_base": media_base,
        },
        {
            "type": "verify",
            "model_id": "mdl_a",
            "media_section": "image_gen",
            "reference": media_ref,
            "api_base": media_base,
        },
    ):
        with pytest.raises(sg.HelperError) as exc:
            _apply(tmp_path, path, current, current + "# verify-conflict\n", [op])
        assert exc.value.code == "SECRET_BINDING_MISMATCH"
        assert path.read_text(encoding="utf-8") == current
        assert (
            sg.get_secret(media_ref, media_section="image_gen", expected_api_base=media_base)
            == "sk-media"
        )
        assert (
            sg.get_secret(_ref("mdl_a"), expected_model_id="mdl_a", expected_api_base=chat_base)
            == "sk-chat"
        )
    result = _apply(
        tmp_path,
        path,
        current,
        current + "# verify-media-model-id\n",
        [
            {
                "type": "verify",
                "model_id": "image_gen",
                "reference": media_ref,
                "api_base": media_base,
            }
        ],
    )
    assert result["results"] == [{"type": "verify", "verified": True}]


def test_write_ops_ignore_media_reference_without_explicit_section(tmp_path) -> None:
    path, old = _config(tmp_path)
    media_ref = _media_ref()
    media_base = "http://media.example/v1"
    _apply(
        tmp_path,
        path,
        old,
        old + "# media-and-chat\n",
        [
            {
                "type": "set",
                "media_section": "image_gen",
                "api_base": media_base,
                "api_key": "sk-media",
            },
            {
                "type": "set",
                "model_id": "mdl_a",
                "api_base": "http://chat.example/v1",
                "api_key": "sk-chat-old",
            },
        ],
    )
    current = path.read_text(encoding="utf-8")

    result = _apply(
        tmp_path,
        path,
        current,
        current + "# stray-set\n",
        [
            {
                "type": "set",
                "model_id": "mdl_a",
                "api_key": "sk-chat-new",
                "api_base": "http://chat.example/v1",
                "reference": media_ref,
            }
        ],
    )
    assert result["results"][0]["reference"] == _ref("mdl_a")
    current = path.read_text(encoding="utf-8")
    assert (
        sg.get_secret(media_ref, media_section="image_gen", expected_api_base=media_base)
        == "sk-media"
    )
    assert (
        sg.get_secret(_ref("mdl_a"), expected_model_id="mdl_a", expected_api_base="http://chat.example/v1")
        == "sk-chat-new"
    )

    result = _apply(
        tmp_path,
        path,
        current,
        current + "# stray-rebind\n",
        [
            {
                "type": "rebind",
                "model_id": "mdl_a",
                "api_base": "http://chat2.example/v1",
                "reference": media_ref,
            }
        ],
    )
    assert result["results"][0]["reference"] == _ref("mdl_a")
    current = path.read_text(encoding="utf-8")
    assert (
        sg.get_secret(media_ref, media_section="image_gen", expected_api_base=media_base)
        == "sk-media"
    )
    assert (
        sg.get_secret(_ref("mdl_a"), expected_model_id="mdl_a", expected_api_base="http://chat2.example/v1")
        == "sk-chat-new"
    )

    result = _apply(
        tmp_path,
        path,
        current,
        current + "# stray-copy\n",
        [
            {
                "type": "copy",
                "source_reference": _ref("mdl_a"),
                "model_id": "mdl_copy",
                "api_base": "http://copy.example/v1",
                "reference": media_ref,
            }
        ],
    )
    assert result["results"][0]["reference"] == _ref("mdl_copy")
    assert (
        sg.get_secret(_ref("mdl_copy"), expected_model_id="mdl_copy", expected_api_base="http://copy.example/v1")
        == "sk-chat-new"
    )
    assert (
        sg.get_secret(media_ref, media_section="image_gen", expected_api_base=media_base)
        == "sk-media"
    )


@pytest.mark.parametrize(
    "operation",
    [
        {"type": "set", "api_key": "sk-hijack", "api_base": "http://media.example/v1"},
        {"type": "rebind", "api_base": "http://media.example/v1"},
        {
            "type": "copy",
            "source_reference": _ref("mdl_src"),
            "api_base": "http://media.example/v1",
        },
    ],
)
def test_write_ops_with_stray_media_reference_reject_missing_target(
    tmp_path, operation
) -> None:
    path, old = _config(tmp_path)
    media_ref = _media_ref()
    media_base = "http://media.example/v1"
    _apply(
        tmp_path,
        path,
        old,
        old + "# media-and-source\n",
        [
            {
                "type": "set",
                "media_section": "image_gen",
                "api_base": media_base,
                "api_key": "sk-media",
            },
            {
                "type": "set",
                "model_id": "mdl_src",
                "api_base": "http://src.example/v1",
                "api_key": "sk-src",
            },
        ],
    )
    current = path.read_text(encoding="utf-8")
    op = dict(operation, reference=media_ref)
    with pytest.raises(sg.HelperError) as exc:
        _apply(tmp_path, path, current, current + "# stray-missing-target\n", [op])
    assert exc.value.code == "INVALID_REQUEST"
    assert path.read_text(encoding="utf-8") == current
    assert (
        sg.get_secret(media_ref, media_section="image_gen", expected_api_base=media_base)
        == "sk-media"
    )


@pytest.mark.parametrize(
    "operation",
    [
        {
            "type": "set",
            "model_id": "mdl_a",
            "media_section": "image_gen",
            "api_key": "sk-overwrite",
            "api_base": "http://media.example/v1",
        },
        {
            "type": "rebind",
            "model_id": "mdl_a",
            "media_section": "image_gen",
            "api_base": "http://media.example/v1",
        },
        {
            "type": "copy",
            "model_id": "mdl_a",
            "media_section": "image_gen",
            "source_reference": _ref("mdl_src"),
            "api_base": "http://media.example/v1",
        },
    ],
)
def test_write_ops_reject_conflicting_media_section_and_model_id(
    tmp_path, operation
) -> None:
    path, old = _config(tmp_path)
    media_ref = _media_ref()
    media_base = "http://media.example/v1"
    _apply(
        tmp_path,
        path,
        old,
        old + "# media-and-models\n",
        [
            {
                "type": "set",
                "media_section": "image_gen",
                "api_base": media_base,
                "api_key": "sk-media",
            },
            {
                "type": "set",
                "model_id": "mdl_a",
                "api_base": "http://chat.example/v1",
                "api_key": "sk-chat",
            },
            {
                "type": "set",
                "model_id": "mdl_src",
                "api_base": "http://src.example/v1",
                "api_key": "sk-src",
            },
        ],
    )
    current = path.read_text(encoding="utf-8")
    with pytest.raises(sg.HelperError) as exc:
        _apply(tmp_path, path, current, current + "# write-conflict\n", [operation])
    assert exc.value.code == "SECRET_BINDING_MISMATCH"
    assert path.read_text(encoding="utf-8") == current
    assert (
        sg.get_secret(media_ref, media_section="image_gen", expected_api_base=media_base)
        == "sk-media"
    )
    assert (
        sg.get_secret(_ref("mdl_a"), expected_model_id="mdl_a", expected_api_base="http://chat.example/v1")
        == "sk-chat"
    )
    assert (
        sg.get_secret(_ref("mdl_src"), expected_model_id="mdl_src", expected_api_base="http://src.example/v1")
        == "sk-src"
    )


def test_explicit_media_section_rebind_and_copy_target_media_record(tmp_path) -> None:
    path, old = _config(tmp_path)
    media_ref = _media_ref()
    _apply(
        tmp_path,
        path,
        old,
        old + "# media-and-source\n",
        [
            {
                "type": "set",
                "media_section": "image_gen",
                "api_base": "http://media.example/v1",
                "api_key": "sk-media",
            },
            {
                "type": "set",
                "model_id": "mdl_src",
                "api_base": "http://src.example/v1",
                "api_key": "sk-src",
            },
        ],
    )
    current = path.read_text(encoding="utf-8")

    result = _apply(
        tmp_path,
        path,
        current,
        current + "# media-rebind\n",
        [
            {
                "type": "rebind",
                "media_section": "image_gen",
                "api_base": "http://media2.example/v1",
            }
        ],
    )
    assert result["results"][0]["reference"] == media_ref
    current = path.read_text(encoding="utf-8")
    assert (
        sg.get_secret(media_ref, media_section="image_gen", expected_api_base="http://media2.example/v1")
        == "sk-media"
    )

    result = _apply(
        tmp_path,
        path,
        current,
        current + "# media-copy\n",
        [
            {
                "type": "copy",
                "media_section": "image_gen",
                "source_reference": _ref("mdl_src"),
                "api_base": "http://media3.example/v1",
            }
        ],
    )
    assert result["results"][0]["reference"] == media_ref
    assert (
        sg.get_secret(media_ref, media_section="image_gen", expected_api_base="http://media3.example/v1")
        == "sk-src"
    )
    assert (
        sg.get_secret(_ref("mdl_src"), expected_model_id="mdl_src", expected_api_base="http://src.example/v1")
        == "sk-src"
    )


def test_delete_media_reference_rejects_conflicting_model_id(tmp_path) -> None:
    path, old = _config(tmp_path)
    media_ref = _media_ref()
    media_base = "http://media.example/v1"
    _apply(
        tmp_path,
        path,
        old,
        old + "# media\n",
        [
            {
                "type": "set",
                "media_section": "image_gen",
                "api_base": media_base,
                "api_key": "sk-media",
            }
        ],
    )
    current = path.read_text(encoding="utf-8")
    with pytest.raises(sg.HelperError) as exc:
        _apply(
            tmp_path,
            path,
            current,
            current + "# delete-conflict\n",
            [{"type": "delete", "model_id": "mdl_a", "reference": media_ref}],
        )
    assert exc.value.code == "SECRET_BINDING_MISMATCH"
    assert path.read_text(encoding="utf-8") == current
    assert (
        sg.get_secret(media_ref, media_section="image_gen", expected_api_base=media_base)
        == "sk-media"
    )


@pytest.mark.parametrize(
    "bad_ref",
    [
        "sg://jiuwenswarm/config/media/video/api_key",
        "sg://jiuwenswarm/config/media/image_gen/api_key/extra",
        "sg://jiuwenswarm/config/media/image_gen/not_api_key",
        "sg://jiuwenswarm/config/media//api_key",
        "sg://jiuwenswarm/config/other/image_gen/api_key",
        "not-a-secret-reference",
    ],
)
def test_invalid_media_references_are_rejected(tmp_path, bad_ref: str) -> None:
    path, old = _config(tmp_path)
    with pytest.raises(sg.HelperError) as exc:
        _apply(
            tmp_path,
            path,
            old,
            old + "# invalid-delete\n",
            [{"type": "delete", "reference": bad_ref}],
        )
    assert exc.value.code == "INVALID_REFERENCE"
    with pytest.raises(sg.HelperError) as exc:
        _apply(
            tmp_path,
            path,
            old,
            old + "# invalid-verify\n",
            [
                {
                    "type": "verify",
                    "media_section": "image_gen",
                    "reference": bad_ref,
                    "api_base": "http://media.example/v1",
                }
            ],
        )
    assert exc.value.code == "INVALID_REFERENCE"
    with pytest.raises(sg.HelperError) as exc:
        sg.resolve_model_api_keys(
            {
                "items": [
                    {
                        "reference": bad_ref,
                        "media_section": "image_gen",
                        "api_base": "http://media.example/v1",
                    }
                ]
            },
            vault_dir=tmp_path / "vault",
        )
    assert exc.value.code == "INVALID_REFERENCE"
    assert path.read_text(encoding="utf-8") == old


@pytest.mark.skipif(os.name != "posix", reason="POSIX file mode semantics")
def test_apply_preserves_existing_config_mode(tmp_path) -> None:
    path, old = _config(tmp_path)
    path.chmod(0o640)
    new = "models:\n  agentos: []\n# keep-mode\n"
    result = _apply(tmp_path, path, old, new, [_ops_set("mdl_a", "sk-a")])
    assert result["ok"] is True
    assert path.read_text(encoding="utf-8") == new
    assert path.stat().st_mode & 0o777 == 0o640


@pytest.mark.skipif(os.name != "posix", reason="POSIX file mode semantics")
def test_apply_new_config_uses_private_default_mode(tmp_path) -> None:
    path = tmp_path / "config" / "config.yaml"
    path.parent.mkdir(parents=True)
    new = "models:\n  agentos: []\n# new-file\n"
    result = _apply(tmp_path, path, None, new, [_ops_set("mdl_a", "sk-a")])
    assert result["ok"] is True
    assert path.read_text(encoding="utf-8") == new
    assert path.stat().st_mode & 0o777 == 0o600
