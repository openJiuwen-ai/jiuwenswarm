"""Regression: a cancelled audio download must not leave its temp file behind.

``_download_audio_to_tempfile`` runs in a worker thread via ``asyncio.to_thread``.
Cancelling the awaiting coroutine does not stop that thread, so the path it
would have returned never reaches the caller. The download therefore has to
register the path before writing, which is what these tests pin down.
"""
import asyncio
import os

import pytest

from jiuwenswarm.agents.harness.common.tools import audio_tools


class _FakeResponse:
    """Minimal stand-in for the streamed ``requests`` response."""

    def __init__(self, chunks, content_type="audio/mpeg"):
        self.headers = {"content-type": content_type}
        self._chunks = chunks

    def raise_for_status(self):
        return None

    def iter_content(self, chunk_size=64 * 1024):
        for chunk in self._chunks:
            yield chunk


def test_download_reports_path_before_writing(monkeypatch, tmp_path):
    """The callback fires so the caller holds a path even if the await dies."""
    seen = []
    created = {}

    def fake_get(url, **kwargs):
        return _FakeResponse([b"abc"])

    def fake_named_tempfile(delete=False, suffix=""):
        handle = open(tmp_path / ("audio" + suffix), "wb")
        created["path"] = handle.name
        return handle

    monkeypatch.setattr(audio_tools.requests, "get", fake_get)
    monkeypatch.setattr(audio_tools.tempfile, "NamedTemporaryFile", fake_named_tempfile)

    path = audio_tools._download_audio_to_tempfile("https://example.com/a.mp3", seen.append)

    assert seen == [path], "callback must receive the path the function returns"
    assert os.path.exists(path)


def test_cancelled_download_still_cleans_registered_path(monkeypatch, tmp_path):
    """Cancelling mid-download removes the file the worker created."""
    created = {}
    release = None

    def fake_get(url, **kwargs):
        return _FakeResponse([b"x" * 16])

    def fake_named_tempfile(delete=False, suffix=""):
        handle = open(tmp_path / ("audio" + suffix), "wb")
        created["path"] = handle.name
        return handle

    monkeypatch.setattr(audio_tools.requests, "get", fake_get)
    monkeypatch.setattr(audio_tools.tempfile, "NamedTemporaryFile", fake_named_tempfile)

    async def scenario():
        nonlocal release
        release = asyncio.Event()
        started = asyncio.Event()

        original = audio_tools._download_audio_to_tempfile

        def slow_download(url, on_created=None):
            # Create and register the file, then block until released, so the
            # task is cancelled while the worker thread is still running.
            handle = fake_named_tempfile()
            if on_created is not None:
                on_created(handle.name)
            started.set()
            release.wait(timeout=5)
            handle.close()
            return handle.name

        monkeypatch.setattr(audio_tools, "_download_audio_to_tempfile", slow_download)
        try:
            task = asyncio.create_task(audio_tools.audio_question_answering(
                "https://example.com/a.mp3", "what is said?"))
            await started.wait()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        finally:
            monkeypatch.setattr(audio_tools, "_download_audio_to_tempfile", original)

    monkeypatch.setenv("AUDIO_API_KEY", "test-key")
    asyncio.run(scenario())

    assert created.get("path")
    assert not os.path.exists(created["path"]), "cancelled download left a temp file behind"
