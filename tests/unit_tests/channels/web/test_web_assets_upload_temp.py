# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""本地直连路径 assets/upload-temp 超限 413 必须携带 detail_key 与插值参数。

前端现在按 detail_key 渲染“压缩包多大、上限多少”；旧响应体只有
ASSET_LIMIT_EXCEEDED + "upload too large"，用户只能看到笼统的“文件数量、
单文件或压缩包体积超出限制”（issue #9085）。本地直连分支的响应体须与
staging/upload_http 内部路径口径一致。
"""

from __future__ import annotations

import io
import logging

import pytest

from jiuwenswarm.channels.web.app_web import _SpaStaticHandler
from jiuwenswarm.common.safe_archive import ArchiveLimits


class _StubConnection:
    """Minimal socket stand-in for the drain idle-timeout calls."""

    def __init__(self) -> None:
        self.timeout: float | None = None

    def gettimeout(self) -> float | None:
        return self.timeout

    def settimeout(self, value: float | None) -> None:
        self.timeout = value


class _AssetsUploadHarness(_SpaStaticHandler):
    def __init__(self, *, body: bytes, headers: dict[str, str]) -> None:
        self.path = "/file-api/assets/upload-temp"
        self.headers = headers
        self.rfile = io.BytesIO(body)
        self.connection = _StubConnection()
        self.logger = logging.getLogger("test-web-assets-upload-temp")
        self.sent: list[tuple[int, dict | None]] = []

    def _write_json(self, status: int, payload: dict | None) -> None:
        self.sent.append((status, payload))


def _post_oversized(body: bytes) -> _AssetsUploadHarness:
    handler = _AssetsUploadHarness(
        body=body,
        headers={
            "Content-Type": "multipart/form-data; boundary=----x",
            "Content-Length": str(len(body)),
        },
    )
    handler._handle_assets_upload_temp()
    return handler


def test_oversized_assets_upload_temp_413_carries_detail_params(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import jiuwenswarm.server.runtime.assets.upload_http as auh

    monkeypatch.setattr(auh, "MAX_ASSETS_UPLOAD_BYTES", 64)
    body = b"0" * 128

    handler = _post_oversized(body)

    status, payload = handler.sent[-1]
    assert status == 413
    assert payload is not None and payload["code"] == "ASSET_LIMIT_EXCEEDED"
    assert payload["detail_key"] == "assetTransfer.errors.zipTooLarge"
    assert payload["detail_params"]["sizeMB"] == "0.0"
    assert payload["detail_params"]["limitMB"] == f"{ArchiveLimits().zip_bytes / (1024 * 1024):.1f}"
    # 响应前请求体已读完，浏览器才能收到 413 JSON 而不是连接复位。
    assert handler.rfile.read() == b""


def test_within_limit_assets_upload_temp_delegates_to_internal_handler(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import jiuwenswarm.server.runtime.assets.upload_http as auh

    monkeypatch.setattr(auh, "MAX_ASSETS_UPLOAD_BYTES", 64)
    routed: list[dict] = []

    def _fake_handle(*, content_type: str, body: bytes) -> tuple[int, dict]:
        routed.append({"content_type": content_type, "body": body})
        return 400, {"code": "ASSET_INVALID_PACKAGE"}

    monkeypatch.setattr(auh, "handle_assets_upload_temp_http", _fake_handle)

    handler = _AssetsUploadHarness(
        body=b"small-body",
        headers={"Content-Type": "multipart/form-data; boundary=----x", "Content-Length": "10"},
    )
    handler._handle_assets_upload_temp()

    assert routed == [{"content_type": "multipart/form-data; boundary=----x", "body": b"small-body"}]
    assert handler.sent[-1] == (400, {"code": "ASSET_INVALID_PACKAGE"})
