# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from __future__ import annotations

import asyncio
import hashlib
import io
import stat
import zipfile
from pathlib import Path

import httpx
import pytest

from jiuwenswarm.server.runtime.marketplace.hub_models import HubArtifact
from jiuwenswarm.server.runtime.marketplace.hub_package_downloader import (
    HubDownloadError,
    HubPackageDownloader,
)


class FakeStreamingResponse:
    def __init__(
        self, chunks: list[bytes], *, content_length: int | None = None
    ) -> None:
        self._chunks = chunks
        self.headers = (
            {"content-length": str(content_length)}
            if content_length is not None
            else {}
        )

    async def aiter_bytes(self):
        for chunk in self._chunks:
            yield chunk


_ZIP_EPOCH = (1980, 1, 1, 0, 0, 0)


def _zip_bytes(entries: dict[str, bytes], *, symlink: str | None = None) -> bytes:
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        for name, body in entries.items():
            info = zipfile.ZipInfo(filename=name, date_time=_ZIP_EPOCH)
            archive.writestr(info, body)
        if symlink is not None:
            info = zipfile.ZipInfo(symlink, date_time=_ZIP_EPOCH)
            info.create_system = 3
            info.external_attr = (stat.S_IFLNK | 0o777) << 16
            archive.writestr(info, "target")
    return stream.getvalue()


def _artifact(checksum: str) -> HubArtifact:
    return HubArtifact(
        asset_id="sales-expert",
        plugin_type="agent_template",
        version="1.2.3",
        download_url="https://downloads.example.test/sales-expert.zip",
        checksum_sha256=checksum,
    )


@pytest.mark.asyncio
async def test_download_and_extract_verifies_checksum_and_writes_files(
    tmp_path: Path,
) -> None:
    body = _zip_bytes({"sales-expert/manifest.json": b"{}"})

    async def fetch_bytes(_url: str) -> bytes:
        return body

    downloader = HubPackageDownloader(
        fetch_bytes=fetch_bytes,
        allowed_download_hosts=("downloads.example.test",),
    )
    await downloader.download_and_extract(
        _artifact(hashlib.sha256(body).hexdigest()), tmp_path
    )

    assert (tmp_path / "sales-expert" / "manifest.json").read_bytes() == b"{}"


@pytest.mark.asyncio
async def test_download_and_extract_rejects_checksum_mismatch(tmp_path: Path) -> None:
    body = _zip_bytes({"manifest.json": b"{}"})

    async def fetch_bytes(_url: str) -> bytes:
        return body

    downloader = HubPackageDownloader(
        fetch_bytes=fetch_bytes,
        allowed_download_hosts=("downloads.example.test",),
    )
    with pytest.raises(HubDownloadError, match="SHA256"):
        await downloader.download_and_extract(_artifact("0" * 64), tmp_path)

    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("checksum", ["", "a" * 63, "a" * 65, "g" * 64])
def test_checksum_must_be_exactly_64_hexadecimal_characters(checksum: str) -> None:
    with pytest.raises(HubDownloadError, match="64-character hexadecimal"):
        HubPackageDownloader._verify_checksum(b"archive", checksum)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body,error",
    [
        (_zip_bytes({"../escape.txt": b"bad"}), "非法路径"),
        (_zip_bytes({}, symlink="link"), "链接文件"),
    ],
    ids=["escape-path", "symlink"],
)
async def test_download_and_extract_rejects_unsafe_members(
    tmp_path: Path, body: bytes, error: str
) -> None:
    async def fetch_bytes(_url: str) -> bytes:
        return body

    downloader = HubPackageDownloader(
        fetch_bytes=fetch_bytes,
        allowed_download_hosts=("downloads.example.test",),
    )
    with pytest.raises(HubDownloadError, match=error):
        await downloader.download_and_extract(
            _artifact(hashlib.sha256(body).hexdigest()), tmp_path
        )


@pytest.mark.asyncio
async def test_download_and_extract_rejects_download_host_before_fetch(
    tmp_path: Path,
) -> None:
    fetched = False

    async def fetch_bytes(_url: str) -> bytes:
        nonlocal fetched
        fetched = True
        return b""

    downloader = HubPackageDownloader(
        fetch_bytes=fetch_bytes,
        allowed_download_hosts=("allowed.example.test",),
    )
    with pytest.raises(HubDownloadError, match="白名单"):
        await downloader.download_and_extract(_artifact(""), tmp_path)

    assert fetched is False


def test_plain_http_is_allowed_only_for_loopback_hosts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("AGENTIC_HUB_ALLOW_INSECURE_HTTP", raising=False)
    monkeypatch.delenv("TEAM_SKILLS_HUB_ALLOW_INSECURE_HTTP", raising=False)
    production = HubPackageDownloader(
        allowed_download_hosts=("downloads.example.test",)
    )
    with pytest.raises(HubDownloadError, match="HTTPS"):
        production.assert_download_url_allowed(
            "http://downloads.example.test/package.zip"
        )

    local = HubPackageDownloader(allowed_download_hosts=("localhost",))
    local.assert_download_url_allowed("http://localhost:8080/package.zip")


def test_plain_http_download_allows_explicitly_opted_in_whitelisted_host(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TEAM_SKILLS_HUB_ALLOW_INSECURE_HTTP", "true")
    downloader = HubPackageDownloader(allowed_download_hosts=("119.8.233.112",))

    downloader.assert_download_url_allowed("http://119.8.233.112:8080/package.zip")


@pytest.mark.asyncio
async def test_streaming_download_aborts_when_size_limit_is_exceeded() -> None:
    response = FakeStreamingResponse(
        [b"a" * (30 * 1024 * 1024), b"b" * (21 * 1024 * 1024)]
    )

    with pytest.raises(HubDownloadError, match="大小超过限制"):
        await HubPackageDownloader._read_bounded_response(response)


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["disconnect", "read_timeout", 408, 429, 500, 502, 503, 504])
async def test_http_download_recovers_from_transient_failure(monkeypatch, failure) -> None:
    calls = []

    async def handle(request):
        calls.append(request)
        if len(calls) == 1:
            if failure == "disconnect":
                raise httpx.RemoteProtocolError("", request=request)
            if failure == "read_timeout":
                raise httpx.ReadTimeout("", request=request)
            return httpx.Response(failure)
        return httpx.Response(200, content=b"archive")

    delays: list[float] = []

    async def fake_sleep(delay: float) -> None:
        delays.append(delay)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: client)
    assert await HubPackageDownloader(retry_transient_errors=True)._http_fetch_bytes("https://localhost/file.zip") == b"archive"
    assert len(calls) == 2
    assert delays == [0.2]
    assert client.is_closed


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status, attempts, retry_enabled",
    [(400, 1, True), (401, 1, True), (403, 1, True), (404, 1, True), (503, 3, True), (503, 1, False)],
)
async def test_http_download_limits_retries_and_reports_failure(
    monkeypatch, status, attempts, retry_enabled
) -> None:
    calls = []

    async def handle(request):
        calls.append(request)
        return httpx.Response(status)

    delays: list[float] = []

    async def fake_sleep(delay: float) -> None:
        delays.append(delay)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: client)
    with pytest.raises(HubDownloadError) as error:
        await HubPackageDownloader(retry_transient_errors=retry_enabled)._http_fetch_bytes("https://localhost/file.zip?token=secret")
    assert error.value.code == "hub_unavailable"
    assert "HTTPStatusError" in str(error.value)
    assert "secret" not in str(error.value)
    assert len(calls) == attempts
    assert delays == ([0.2, 0.4] if attempts == 3 else [])
    assert client.is_closed


@pytest.mark.asyncio
async def test_http_download_keeps_total_timeout_budget(monkeypatch) -> None:
    calls = []

    async def handle(request):
        calls.append(request)
        await asyncio.sleep(0.6)
        raise httpx.ReadTimeout("", request=request)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: client)
    started = asyncio.get_running_loop().time()
    with pytest.raises(HubDownloadError, match="TimeoutError"):
        await HubPackageDownloader(timeout=1, retry_transient_errors=True)._http_fetch_bytes("https://localhost/file.zip")
    assert asyncio.get_running_loop().time() - started < 1.5
    assert len(calls) == 2
    assert client.is_closed


@pytest.mark.asyncio
async def test_http_download_propagates_cancellation(monkeypatch) -> None:
    async def handle(request):
        raise asyncio.CancelledError()

    client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: client)
    with pytest.raises(asyncio.CancelledError):
        await HubPackageDownloader(retry_transient_errors=True)._http_fetch_bytes("https://localhost/file.zip")
    assert client.is_closed


@pytest.mark.asyncio
async def test_http_download_does_not_retry_oversized_response(monkeypatch) -> None:
    calls = []

    async def handle(request):
        calls.append(request)
        return httpx.Response(200, content=b"oversized")

    client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: client)
    with pytest.raises(HubDownloadError) as error:
        await HubPackageDownloader(max_download_bytes=1, retry_transient_errors=True)._http_fetch_bytes("https://localhost/file.zip")
    assert error.value.code == "file_too_large"
    assert len(calls) == 1
    assert client.is_closed


@pytest.mark.asyncio
async def test_default_http_download_allows_continuous_reads_beyond_total_timeout(monkeypatch) -> None:
    class SlowStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            for _ in range(3):
                await asyncio.sleep(0.4)
                yield b"x"

    client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, stream=SlowStream()))
    )
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: client)
    assert await HubPackageDownloader(timeout=1)._http_fetch_bytes("https://localhost/file.zip") == b"xxx"
    assert client.is_closed
