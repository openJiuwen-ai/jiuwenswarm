# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import re
from pathlib import Path
from unittest.mock import mock_open

import pytest

import jiuwenswarm.common.paths as paths_module
from jiuwenswarm.common import file_download_token


@pytest.fixture
def secret_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.delenv("JIUWENSWARM_FILE_DOWNLOAD_SECRET", raising=False)
    # The secret file is pinned to the data-root config dir; point the data
    # root at tmp_path (resetting path caches) instead of the deprecated
    # JIUWENSWARM_WORKSPACE env var, which path resolution no longer honours.
    monkeypatch.setattr(paths_module, "_user_home", None)
    monkeypatch.setattr(paths_module, "_workspace_base_dir", None)
    monkeypatch.setattr(paths_module, "_initialized", False)
    monkeypatch.setattr(paths_module, "_config_dir", None)
    monkeypatch.setattr(paths_module, "_workspace_dir", None)
    monkeypatch.setattr(paths_module, "_root_dir", None)
    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(tmp_path / "data"))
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
