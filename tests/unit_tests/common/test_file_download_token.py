# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import os
import re
from pathlib import Path
from unittest.mock import mock_open

import pytest

from jiuwenswarm.common import file_download_token


@pytest.fixture
def secret_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.delenv("JIUWENSWARM_FILE_DOWNLOAD_SECRET", raising=False)
    monkeypatch.setenv("JIUWENSWARM_WORKSPACE", str(tmp_path))
    path = file_download_token._get_secret_file_path()
    path.parent.mkdir(parents=True)
    return path


@pytest.mark.parametrize("padding", ["\r\n", " " * (4096 - 32)], ids=["crlf", "at-limit"])
def test_load_download_secret_preserves_existing_key(secret_file: Path, padding: str):
    key = "密" * 32
    contents = (key + padding).encode("utf-8")
    secret_file.write_bytes(contents)

    token = file_download_token.WebFileDownloadManager().generate_token("/test.txt", session_id="test-session")

    assert file_download_token.WebFileDownloadManager(secret=key).validate_token(token)
    assert secret_file.read_bytes() == contents


@pytest.mark.parametrize(
    "contents",
    [None, b"short", b"\xff", b"a" * 32 + b" " * (4097 - 32)],
    ids=["missing", "too-short", "invalid-utf8", "over-limit"],
)
def test_load_download_secret_replaces_invalid_key(secret_file: Path, contents: bytes | None):
    if contents is not None:
        secret_file.write_bytes(contents)

    manager = file_download_token.WebFileDownloadManager()

    new_key = secret_file.read_text(encoding="utf-8")
    assert re.fullmatch(r"[0-9a-f]{64}", new_key)
    token = manager.generate_token("/test.txt", session_id="test-session")
    assert file_download_token.WebFileDownloadManager().validate_token(token)


def test_load_download_secret_bounds_read(
    secret_file: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
):
    reader = mock_open(read_data="a" * 4097)
    open_file = Path.open

    def open_secret(path: Path, mode: str = "r", *args, **kwargs):
        if path == secret_file and mode == "r":
            return reader()
        return open_file(path, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", open_secret)

    file_download_token.WebFileDownloadManager()

    reader.return_value.read.assert_called_once_with(4097)
    assert "密钥文件超过 4096 个字符，将重新生成密钥" in caplog.text


@pytest.fixture
def sg_secret_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    pytest.importorskip("security_gateway")
    from jiuwenswarm.common.security import security_gateway as sg

    monkeypatch.setenv("JIUWENSWARM_SECURITY_GATEWAY_ENABLED", "1")
    monkeypatch.setenv(
        "JIUWENSWARM_SECURITY_GATEWAY_VAULT_DIR", str(tmp_path / "vault")
    )
    monkeypatch.delenv("JIUWENSWARM_SECURITY_GATEWAY_CRYPTO_MODE", raising=False)
    monkeypatch.delenv("JIUWENSWARM_RUNTIME_PROFILE", raising=False)
    sg.reset_security_gateway_for_tests()
    yield sg
    sg.reset_security_gateway_for_tests()


def test_load_download_secret_stores_new_secret_in_vault(
    secret_file: Path, sg_secret_env
):
    manager = file_download_token.WebFileDownloadManager()

    contents = secret_file.read_text(encoding="utf-8")
    assert contents.startswith("sg://")
    assert re.fullmatch(r"[0-9a-f]{64}", manager._secret)
    assert contents != manager._secret
    assert sg_secret_env.get_secret(contents) == manager._secret
    token = manager.generate_token("/test.txt", session_id="test-session")
    assert file_download_token.WebFileDownloadManager().validate_token(token)


def test_load_download_secret_migrates_legacy_plaintext_to_vault(
    secret_file: Path, sg_secret_env
):
    legacy = "a" * 64
    secret_file.write_text(legacy, encoding="utf-8")

    manager = file_download_token.WebFileDownloadManager()

    assert manager._secret == legacy
    contents = secret_file.read_text(encoding="utf-8")
    assert contents.startswith("sg://")
    assert sg_secret_env.get_secret(contents) == legacy
    token = manager.generate_token("/test.txt", session_id="test-session")
    assert file_download_token.WebFileDownloadManager().validate_token(token)


def test_load_download_secret_resolves_reference_with_gateway_disabled(
    secret_file: Path, sg_secret_env, monkeypatch: pytest.MonkeyPatch
):
    manager = file_download_token.WebFileDownloadManager()
    reference = secret_file.read_text(encoding="utf-8")
    monkeypatch.setenv("JIUWENSWARM_SECURITY_GATEWAY_ENABLED", "0")

    loaded = file_download_token.WebFileDownloadManager()

    assert loaded._secret == manager._secret
    assert secret_file.read_text(encoding="utf-8") == reference


def test_inject_file_download_secret_env_passes_plaintext(
    secret_file: Path, sg_secret_env
):
    env = dict(os.environ)

    file_download_token.inject_file_download_secret_env(env, create=True)

    key = file_download_token._SECRET_ENV_KEY
    assert re.fullmatch(r"[0-9a-f]{64}", env[key])
    assert secret_file.read_text(encoding="utf-8").startswith("sg://")
    assert env[key] == sg_secret_env.get_secret(secret_file.read_text(encoding="utf-8"))


def test_inject_file_download_secret_env_replaces_short_env_secret(
    secret_file: Path, sg_secret_env
):
    env = dict(os.environ)
    env[file_download_token._SECRET_ENV_KEY] = "short"

    file_download_token.inject_file_download_secret_env(env, create=True)

    secret = env[file_download_token._SECRET_ENV_KEY]
    assert len(secret) == 64
    assert secret == sg_secret_env.get_secret(secret_file.read_text(encoding="utf-8"))


def test_inject_file_download_secret_env_read_only_does_not_create(
    secret_file: Path, sg_secret_env
):
    env = dict(os.environ)

    file_download_token.inject_file_download_secret_env(env)

    assert file_download_token._SECRET_ENV_KEY not in env
    assert not secret_file.exists()


def test_load_download_secret_vault_write_failure_does_not_write_plaintext(
    secret_file: Path, sg_secret_env, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(file_download_token, "_store_secret_in_vault", lambda _secret: None)

    manager = file_download_token.WebFileDownloadManager()

    assert re.fullmatch(r"[0-9a-f]{64}", manager._secret)
    assert not secret_file.exists()


def test_load_download_secret_unresolved_reference_is_not_rotated(
    secret_file: Path, sg_secret_env
):
    reference = "sg://jiuwenswarm/config/missing_download_secret"
    secret_file.write_text(reference, encoding="utf-8")

    first = file_download_token.WebFileDownloadManager()
    second = file_download_token.WebFileDownloadManager()

    assert re.fullmatch(r"[0-9a-f]{64}", first._secret)
    assert second._secret == first._secret
    assert secret_file.read_text(encoding="utf-8") == reference


def test_load_download_secret_reads_legacy_home_file_with_data_dir(
    tmp_path: Path, sg_secret_env, monkeypatch: pytest.MonkeyPatch
):
    home = tmp_path / "home"
    data_dir = tmp_path / "data"
    legacy_file = home / ".jiuwenswarm" / "config" / ".file_download_secret"
    legacy_file.parent.mkdir(parents=True)
    legacy_file.write_text("b" * 64, encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("JIUWENSWARM_WORKSPACE", raising=False)
    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(data_dir))

    manager = file_download_token.WebFileDownloadManager()

    assert manager._secret == "b" * 64
    primary_file = data_dir / "config" / ".file_download_secret"
    assert primary_file.read_text(encoding="utf-8").startswith("sg://")
    assert sg_secret_env.get_secret(primary_file.read_text(encoding="utf-8")) == "b" * 64
    assert legacy_file.read_text(encoding="utf-8") == "b" * 64


def test_load_download_secret_migrates_plaintext_even_when_env_key_wins(
    secret_file: Path, sg_secret_env, monkeypatch: pytest.MonkeyPatch
):
    secret_file.write_text("d" * 64, encoding="utf-8")
    monkeypatch.setenv("JIUWENSWARM_FILE_DOWNLOAD_SECRET", "e" * 64)

    secret = file_download_token._load_or_create_secret()

    assert secret == "e" * 64
    contents = secret_file.read_text(encoding="utf-8")
    assert contents.startswith("sg://")
    assert sg_secret_env.get_secret(contents) == "d" * 64


def test_load_download_secret_new_data_dir_ignores_foreign_legacy_reference(
    tmp_path: Path, sg_secret_env, monkeypatch: pytest.MonkeyPatch
):
    home = tmp_path / "home"
    data_dir = tmp_path / "data"
    legacy_file = home / ".jiuwenswarm" / "config" / ".file_download_secret"
    legacy_file.parent.mkdir(parents=True)
    foreign_reference = "sg://jiuwenswarm/config/foreign_file_download_secret"
    legacy_file.write_text(foreign_reference, encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("JIUWENSWARM_WORKSPACE", raising=False)
    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(data_dir))
    monkeypatch.setenv("JIUWENSWARM_SECURITY_GATEWAY_VAULT_DIR", str(data_dir / "vault"))

    manager = file_download_token.WebFileDownloadManager()

    primary_file = data_dir / "config" / ".file_download_secret"
    contents = primary_file.read_text(encoding="utf-8")
    assert contents.startswith("sg://")
    assert contents != foreign_reference
    assert sg_secret_env.get_secret(contents) == manager._secret
    assert legacy_file.read_text(encoding="utf-8") == foreign_reference


def test_inject_new_data_dir_ignores_foreign_legacy_reference(
    tmp_path: Path, sg_secret_env, monkeypatch: pytest.MonkeyPatch
):
    home = tmp_path / "home"
    data_dir = tmp_path / "data"
    legacy_file = home / ".jiuwenswarm" / "config" / ".file_download_secret"
    legacy_file.parent.mkdir(parents=True)
    foreign_reference = "sg://jiuwenswarm/config/foreign_file_download_secret"
    legacy_file.write_text(foreign_reference, encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("JIUWENSWARM_WORKSPACE", raising=False)
    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(data_dir))
    monkeypatch.setenv("JIUWENSWARM_SECURITY_GATEWAY_VAULT_DIR", str(data_dir / "vault"))
    monkeypatch.delenv("JIUWENSWARM_FILE_DOWNLOAD_SECRET", raising=False)
    env = dict(os.environ)

    file_download_token.inject_file_download_secret_env(env, create=True)

    secret = env[file_download_token._SECRET_ENV_KEY]
    assert len(secret) == 64
    primary_file = data_dir / "config" / ".file_download_secret"
    contents = primary_file.read_text(encoding="utf-8")
    assert contents.startswith("sg://")
    assert contents != foreign_reference
    assert sg_secret_env.get_secret(contents) == secret
    assert legacy_file.read_text(encoding="utf-8") == foreign_reference


def test_secret_file_path_respects_data_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.delenv("JIUWENSWARM_WORKSPACE", raising=False)
    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(tmp_path / "data"))

    assert file_download_token._get_secret_file_path() == (
        tmp_path / "data" / "config" / ".file_download_secret"
    )


@pytest.mark.usefixtures("secret_file")
def test_token_without_session_validates_as_no_expiration():
    manager = file_download_token.WebFileDownloadManager()
    token = manager.generate_token("/test.txt")

    payload = manager.validate_token(token)

    assert payload is not None
    assert payload["path"] == "/test.txt"
    assert payload.get("sid") == ""


@pytest.mark.usefixtures("secret_file")
def test_no_expiration_payload_with_blank_path_stays_invalid():
    manager = file_download_token.WebFileDownloadManager()
    token = manager.generate_token("/test.txt")
    payload = manager.validate_token(token)
    assert payload is not None
    broken = dict(payload)
    broken["path"] = ""
    assert manager.validate_token(manager._sign_payload(broken)) is None


@pytest.mark.usefixtures("secret_file")
def test_no_expiration_payload_with_non_string_sid_stays_invalid():
    manager = file_download_token.WebFileDownloadManager()
    token = manager.generate_token("/test.txt")
    payload = manager.validate_token(token)
    assert payload is not None
    broken = dict(payload)
    broken["sid"] = None
    assert manager.validate_token(manager._sign_payload(broken)) is None
