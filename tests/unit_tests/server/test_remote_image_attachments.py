# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""External url image attachments are downloaded, stored and never dropped (#8436)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Self

import pytest

from jiuwenswarm.server.runtime.attachments import media_attachments as media

PNG = b"\x89PNG\r\n\x1a\n" + b"payload-bytes"


@pytest.fixture
def uploads(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(media, "get_agent_sessions_dir", lambda: tmp_path)
    return tmp_path


def _files(url: str = "https://example.com/cat.png", **extra: object) -> dict[str, object]:
    return {"uploaded_images": [{"url": url, "filename": "cat.png", **extra}]}


def test_url_item_is_downloaded_into_the_session_uploads(
    uploads: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(media, "_read_remote_image", lambda url, *, limit: PNG)

    files = media.image_url_prompt_files(_files(), "sess-1")

    item = files["uploaded_images"][0]
    stored = Path(item["path"])
    assert stored.is_file() and stored.read_bytes() == PNG
    assert stored.parent == uploads / "sess-1" / "uploads"
    assert item["mime_type"] == "image/png"
    assert item["size_bytes"] == len(PNG)
    assert "url" not in item


def test_non_image_payload_fails_instead_of_dropping_the_attachment(
    uploads: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(media, "_read_remote_image", lambda url, *, limit: b"<html>nope</html>")

    with pytest.raises(media.ImageAttachmentError) as error:
        media.image_url_prompt_files(_files(), "sess-1")

    assert "not a supported image" in str(error.value)


def test_local_path_items_are_never_downloaded(uploads: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def _unexpected(url: str, *, limit: int) -> bytes:
        raise AssertionError("a local path item must not be fetched")

    monkeypatch.setattr(media, "_read_remote_image", _unexpected)
    files = {"uploaded_images": [{"filename": "a.png", "path": "/tmp/a.png", "mime_type": "image/png"}]}

    assert media.image_url_prompt_files(files, "sess-1") == files


@pytest.mark.parametrize(
    ("url", "reason"),
    [
        ("http://127.0.0.1/a.png", "network_host_not_public"),
        ("http://169.254.169.254/latest/meta-data/a.png", "network_metadata_host"),
        ("file:///etc/passwd", "network_scheme_not_http"),
    ],
)
def test_non_public_targets_are_refused_before_any_request(
    uploads: Path, url: str, reason: str,
) -> None:
    with pytest.raises(media.ImageAttachmentError) as error:
        media._read_remote_image(url, limit=1024)

    assert reason in str(error.value)


def test_oversized_download_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    class _Response:
        def __enter__(self) -> Self:
            return self

        def __exit__(self, *exc: object) -> bool:
            return False

        def read(self, size: int) -> bytes:
            return b"0" * size

    class _Opener:
        def open(self, request: object, timeout: float | None = None) -> _Response:
            return _Response()

    monkeypatch.setattr(media, "public_fetch_url_rejection_reason_sync", lambda url: None)
    monkeypatch.setattr(media.urllib.request, "build_opener", lambda *handlers: _Opener())

    with pytest.raises(media.ImageAttachmentError) as error:
        media._read_remote_image("https://example.com/huge.png", limit=4)

    assert "larger than" in str(error.value)


@pytest.mark.asyncio
async def test_preparation_rewrites_request_files_before_the_turn(
    uploads: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(media, "_read_remote_image", lambda url, *, limit: PNG)
    request = SimpleNamespace(params={"files": _files()}, session_id="sess-2")

    await media.prepare_remote_image_attachments(request)

    stored = Path(request.params["files"]["uploaded_images"][0]["path"])
    assert stored.is_file()
    assert stored.parent == uploads / "sess-2" / "uploads"


@pytest.mark.asyncio
async def test_preparation_leaves_path_only_payloads_untouched(
    uploads: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _unexpected(url: str, *, limit: int) -> bytes:
        raise AssertionError("nothing to download here")

    monkeypatch.setattr(media, "_read_remote_image", _unexpected)
    files = {"uploaded_images": [{"filename": "a.png", "path": "/tmp/a.png"}]}
    request = SimpleNamespace(params={"files": files}, session_id="sess-3")

    await media.prepare_remote_image_attachments(request)

    assert request.params["files"] is files