# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import re
from pathlib import Path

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
