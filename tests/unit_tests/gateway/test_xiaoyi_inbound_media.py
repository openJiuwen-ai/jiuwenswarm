# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""手机入站附件：save_dir 落盘 + 入站 GET 代理分流。"""

from __future__ import annotations

from pathlib import Path

import pytest

from jiuwenswarm.gateway.channel_manager.im_platforms.xiaoyi.xiaoyi_utils import media as media_mod
from jiuwenswarm.gateway.channel_manager.im_platforms.xiaoyi.xiaoyi_utils.media import (
    MediaFile,
    _proxy_for_url,
    download_and_save_media,
    download_and_save_media_list,
    download_and_save_media_list_with_failures,
    format_media_download_failures,
)


class _FakeResponse:
    def __init__(self, body: bytes = b"ok") -> None:
        self.status = 200
        self.headers = {"content-type": "text/plain"}
        self._body = body

    def raise_for_status(self) -> None:
        return None

    async def read(self) -> bytes:
        return self._body

    async def __aenter__(self) -> "_FakeResponse":
        return self

    async def __aexit__(self, *exc) -> bool:
        return False


class _FakeSession:
    last_get: dict | None = None

    def __init__(self, *args, **kwargs) -> None:
        pass

    async def __aenter__(self) -> "_FakeSession":
        return self

    async def __aexit__(self, *exc) -> bool:
        return False

    def get(self, url: str, **kwargs):
        type(self).last_get = {"url": url, **kwargs}
        return _FakeResponse()


def test_proxy_for_public_host(monkeypatch):
    monkeypatch.setenv("CLAW_HTTP_PROXY", "http://127.0.0.1:7890")
    assert _proxy_for_url("https://obs.example.com/a.md") == "http://127.0.0.1:7890"


def test_proxy_for_loopback_and_ip_is_direct(monkeypatch):
    monkeypatch.setenv("CLAW_HTTP_PROXY", "http://127.0.0.1:7890")
    assert _proxy_for_url("http://127.0.0.1:8080/a.md") is None
    assert _proxy_for_url("http://localhost/a.md") is None
    assert _proxy_for_url("http://10.0.0.8/a.md") is None


@pytest.mark.asyncio
async def test_fetch_from_url_passes_proxy_for_public_host(monkeypatch):
    monkeypatch.setenv("CLAW_HTTP_PROXY", "http://127.0.0.1:7890")
    _FakeSession.last_get = None
    monkeypatch.setattr(media_mod.aiohttp, "ClientSession", _FakeSession)
    await media_mod._fetch_from_url("https://obs.example.com/a.md", 1000, 5000)
    assert _FakeSession.last_get is not None
    assert _FakeSession.last_get["proxy"] == "http://127.0.0.1:7890"


@pytest.mark.asyncio
async def test_fetch_from_url_skips_proxy_for_loopback(monkeypatch):
    monkeypatch.setenv("CLAW_HTTP_PROXY", "http://127.0.0.1:7890")
    _FakeSession.last_get = None
    monkeypatch.setattr(media_mod.aiohttp, "ClientSession", _FakeSession)
    await media_mod._fetch_from_url("http://127.0.0.1:9/a.md", 1000, 5000)
    assert _FakeSession.last_get is not None
    assert "proxy" not in _FakeSession.last_get


class _ChunkedContent:
    def __init__(self, chunks: list[bytes]) -> None:
        self._chunks = chunks

    async def iter_chunked(self, size: int):
        del size
        for chunk in self._chunks:
            yield chunk


class _ChunkedResponse(_FakeResponse):
    def __init__(
        self,
        *,
        chunks: list[bytes],
        mime_type: str = "video/mp4",
        content_length: int | None = None,
    ) -> None:
        self.status = 200
        self.headers = {"content-type": mime_type}
        if content_length is not None:
            self.headers["content-length"] = str(content_length)
        self.content = _ChunkedContent(chunks)

    async def read(self) -> bytes:
        raise AssertionError("streaming path must not call response.read()")


class _ChunkedSession(_FakeSession):
    response: _ChunkedResponse | None = None

    def get(self, url: str, **kwargs):
        del url, kwargs
        assert type(self).response is not None
        return type(self).response


@pytest.mark.asyncio
async def test_download_and_save_media_honors_save_dir(tmp_path, monkeypatch):
    async def fake_download(url, dest_path, max_bytes, timeout_ms):
        del url, max_bytes, timeout_ms
        body = b"hello"
        dest_path.write_bytes(body)
        return len(body), "text/plain"

    monkeypatch.setattr(media_mod, "_download_from_url_to_file", fake_download)
    dest = tmp_path / "ws"
    dest.mkdir()
    result = await download_and_save_media(
        "https://example.com/a.txt",
        "text/plain",
        "a.txt",
        save_dir=str(dest),
    )
    assert Path(result.path) == dest / "a.txt"
    assert (dest / "a.txt").read_bytes() == b"hello"


@pytest.mark.asyncio
async def test_download_and_save_media_list_forwards_save_dir(tmp_path, monkeypatch):
    async def fake_download(url, dest_path, max_bytes, timeout_ms):
        del url, max_bytes, timeout_ms
        body = b"x"
        dest_path.write_bytes(body)
        return len(body), "application/pdf"

    monkeypatch.setattr(media_mod, "_download_from_url_to_file", fake_download)
    dest = tmp_path / "ws"
    dest.mkdir()
    results = await download_and_save_media_list(
        [MediaFile(uri="https://example.com/a.pdf", mime_type="application/pdf", name="a.pdf")],
        save_dir=str(dest),
    )
    assert len(results) == 1
    assert Path(results[0].path) == dest / "a.pdf"
    assert (dest / "a.pdf").read_bytes() == b"x"


@pytest.mark.asyncio
async def test_fetch_from_url_within_limit_accepts_large_body(monkeypatch):
    chunks = [b"x" * (1024 * 1024), b"x" * (1024 * 1024)]
    _ChunkedSession.response = _ChunkedResponse(
        chunks=chunks, mime_type="video/mp4", content_length=2 * 1024 * 1024
    )
    monkeypatch.setattr(media_mod.aiohttp, "ClientSession", _ChunkedSession)
    data, mime_type = await media_mod._fetch_from_url(
        "https://obs.example.com/video.mp4", 10_000_000, 5000
    )
    assert data == b"".join(chunks)
    assert mime_type == "video/mp4"


@pytest.mark.asyncio
async def test_fetch_from_url_rejects_declared_large_response(monkeypatch):
    _ChunkedSession.response = _ChunkedResponse(
        chunks=[b"x"], mime_type="video/mp4", content_length=85_066_588
    )
    monkeypatch.setattr(media_mod.aiohttp, "ClientSession", _ChunkedSession)
    with pytest.raises(ValueError, match="File too large"):
        await media_mod._fetch_from_url(
            "https://obs.example.com/video.mp4", 30_000_000, 5000
        )


def test_media_download_options_default_limit():
    from jiuwenswarm.gateway.channel_manager.im_platforms.xiaoyi.xiaoyi_utils.media import (
        MediaDownloadOptions,
    )

    assert MediaDownloadOptions().max_bytes == 30_000_000


@pytest.mark.asyncio
async def test_fetch_from_url_streams_chunks_and_enforces_limit(monkeypatch):
    _ChunkedSession.response = _ChunkedResponse(chunks=[b"a" * 600, b"b" * 600])
    monkeypatch.setattr(media_mod.aiohttp, "ClientSession", _ChunkedSession)
    with pytest.raises(ValueError, match="File too large"):
        await media_mod._fetch_from_url("https://example.com/v.mp4", 1000, 5000)


@pytest.mark.asyncio
async def test_download_and_save_media_streams_chunks_to_file(tmp_path, monkeypatch):
    chunks = [b"a" * 10, b"b" * 20]
    _ChunkedSession.response = _ChunkedResponse(
        chunks=chunks, mime_type="video/mp4", content_length=30
    )
    monkeypatch.setattr(media_mod.aiohttp, "ClientSession", _ChunkedSession)
    result = await download_and_save_media(
        "https://example.com/v.mp4",
        "video/mp4",
        "v.mp4",
        save_dir=str(tmp_path),
    )
    assert Path(result.path) == tmp_path / "v.mp4"
    assert (tmp_path / "v.mp4").read_bytes() == b"".join(chunks)
    assert [p.name for p in tmp_path.iterdir()] == ["v.mp4"]


@pytest.mark.asyncio
async def test_download_and_save_media_aborts_when_stream_exceeds_limit(tmp_path, monkeypatch):
    from jiuwenswarm.gateway.channel_manager.im_platforms.xiaoyi.xiaoyi_utils.media import (
        MediaDownloadOptions,
    )

    _ChunkedSession.response = _ChunkedResponse(chunks=[b"a" * 600, b"b" * 600])
    monkeypatch.setattr(media_mod.aiohttp, "ClientSession", _ChunkedSession)
    with pytest.raises(ValueError, match="File too large"):
        await download_and_save_media(
            "https://example.com/v.mp4",
            "video/mp4",
            "v.mp4",
            options=MediaDownloadOptions(max_bytes=1000),
            save_dir=str(tmp_path),
        )
    assert not (tmp_path / "v.mp4").exists()
    assert list(tmp_path.iterdir()) == []


@pytest.mark.asyncio
async def test_download_list_returns_failure_details_and_prompt(tmp_path, monkeypatch):
    async def fake_download(url, dest_path, max_bytes, timeout_ms):
        del max_bytes, timeout_ms
        if url.endswith("bad.mp4"):
            raise ValueError("File too large: 85066588 bytes (limit: 30000000)")
        dest_path.write_bytes(b"ok")
        return 2, "video/mp4"

    monkeypatch.setattr(media_mod, "_download_from_url_to_file", fake_download)
    files = [
        MediaFile(uri="https://example.com/ok.mp4", mime_type="video/mp4", name="ok.mp4"),
        MediaFile(uri="https://example.com/bad.mp4", mime_type="video/mp4", name="bad.mp4"),
    ]
    results, failures = await download_and_save_media_list_with_failures(
        files, save_dir=str(tmp_path)
    )
    assert [item.file_name for item in results] == ["ok.mp4"]
    assert len(failures) == 1
    assert failures[0].file_name == "bad.mp4"
    assert failures[0].mime_type == "video/mp4"
    assert "File too large" in failures[0].reason
    notice = format_media_download_failures(failures)
    assert "附件下载失败" in notice
    assert "bad.mp4" in notice
    assert "File too large" in notice
