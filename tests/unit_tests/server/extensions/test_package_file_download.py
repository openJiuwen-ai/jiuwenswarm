# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Non-previewable package files stay downloadable: text as redacted data URLs, binary as signed links."""

from __future__ import annotations

import base64
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

from jiuwenswarm.agents.harness.common.tools.web_file_download import (
    validate_file_download_token,
)
from jiuwenswarm.server.runtime import extension_package_manager as catalog


def test_package_file_read_returns_download_for_unsupported_type(tmp_path: Path) -> None:
    pkg = tmp_path / "preview-demo"
    pkg.mkdir()
    (pkg / "assets").mkdir()
    (pkg / "index.mjs").write_text("export const answer = 42;\n", encoding="utf-8")
    (pkg / "assets" / "logo.bin").write_bytes(b"\x00\xff\xfe")
    (pkg / "README.md").write_text("# demo\n", encoding="utf-8")
    (pkg / ".env").write_text("SECRET=1\n", encoding="utf-8")

    tree = {node["path"]: node for node in catalog.list_package_files(pkg)}
    assert tree["index.mjs"]["previewable"] is False

    read = catalog.read_package_file(pkg, "index.mjs")
    assert read["path"] == "index.mjs"
    assert read["content"] is None
    assert read["download_url"].startswith("data:text/plain;charset=utf-8;base64,")
    decoded = base64.b64decode(read["download_url"].split(",", 1)[1]).decode("utf-8")
    assert "export const answer = 42;" in decoded

    binary = catalog.read_package_file(pkg, "assets/logo.bin")
    assert binary["path"] == "assets/logo.bin"
    assert binary["content"] is None
    assert binary["download_url"].startswith("/file-api/download?")
    token = parse_qs(urlparse(binary["download_url"]).query)["token"][0]
    payload = validate_file_download_token(token, check_expiry=True)
    assert payload is not None
    assert payload["path"] == str(pkg / "assets" / "logo.bin")

    assert catalog.read_package_file(pkg, "README.md")["content"] == "# demo\n"

    with pytest.raises(ValueError, match="file not previewable"):
        catalog.read_package_file(pkg, ".env")
