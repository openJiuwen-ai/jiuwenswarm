"""Regression: a cancelled audio download must not leave its temp file behind.

``_download_audio_to_tempfile`` runs in a worker thread via ``asyncio.to_thread``.
Cancelling the awaiting coroutine does not stop that thread, so the path it
would have returned never reaches the caller. The download therefore has to
register the path before writing bytes, which is what these tests pin down.

``audio_tools`` imports ``fastmcp`` at module level, and the installed
``fastmcp`` is not importable on every environment we run tests in. The module
is loaded with its heavy imports stubbed; nothing asserted below touches them.
"""
import asyncio
import importlib.util
import os
import sys
import threading
import types
from pathlib import Path

import pytest

MODULE_PATH = (Path(__file__).resolve().parents[3]
               / "jiuwenswarm" / "agents" / "harness" / "common" / "tools" / "audio_tools.py")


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


def _load_audio_tools(monkeypatch):
    class _FastMCP:
        """Stand-in for ``fastmcp.FastMCP``; the module only instantiates it."""

        def __init__(self, *args, **kwargs):
            self.args = args
            self.kwargs = kwargs

        def tool(self, *args, **kwargs):
            return lambda func: func

    class _OpenAI:
        """Stand-in for ``openai.OpenAI``; no request is ever issued."""

        def __init__(self, *args, **kwargs):
            self.args = args
            self.kwargs = kwargs

    stubs = {
        "fastmcp": {"FastMCP": _FastMCP},
        "mutagen": {"File": lambda *a, **k: None},
        "openai": {"OpenAI": _OpenAI},
        "openjiuwen": {},
        "openjiuwen.core": {},
        "openjiuwen.core.foundation": {},
        "openjiuwen.core.foundation.tool": {"tool": lambda *a, **k: (lambda f: f)},
        "openjiuwen.core.runner": {"Runner": object},
        "jiuwenswarm.agents.harness.common.tools.multimodal_config":
            {"resolve_multimodal_connection": lambda *a, **k: {
                "api_key": "test-key",
                "api_base": "https://audio.example/v1",
                "model_name": "gpt-4o-audio-preview",
                "provider": "OpenAI",
            }},
        "jiuwenswarm.agents.harness.common.tools.ssl_config":
            {"get_requests_verify": lambda: True},
        "jiuwenswarm.common": {},
        "jiuwenswarm.common.config":
            {"get_config": lambda *a, **k: {}},
    }
    for name, attrs in stubs.items():
        module = types.ModuleType(name)
        for key, value in attrs.items():
            setattr(module, key, value)
        monkeypatch.setitem(sys.modules, name, module)
        # A submodule stub is only importable if each parent package is also a
        # module in sys.modules; make the chain resolvable without importing
        # the real packages.
        parts = name.split(".")
        for depth in range(1, len(parts)):
            parent = ".".join(parts[:depth])
            if parent not in sys.modules:
                pkg = types.ModuleType(parent)
                pkg.__path__ = []
                monkeypatch.setitem(sys.modules, parent, pkg)

    spec = importlib.util.spec_from_file_location("_audio_tools_under_test", MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_download_reports_path_before_writing(monkeypatch, tmp_path):
    """The callback fires, so a caller that loses the await still knows the path."""
    audio_tools = _load_audio_tools(monkeypatch)
    seen = []

    monkeypatch.setattr(audio_tools.requests, "get",
                        lambda url, **kw: _FakeResponse([b"abc"]))
    monkeypatch.setattr(audio_tools.tempfile, "NamedTemporaryFile",
                        lambda delete=False, suffix="": open(tmp_path / ("audio" + suffix), "wb"))

    path = audio_tools._download_audio_to_tempfile("https://example.com/a.mp3", seen.append)

    assert seen == [path], "callback must receive the same path the function returns"
    assert os.path.exists(path)


def test_registered_path_is_cleaned_when_await_never_returns(monkeypatch, tmp_path):
    """A path registered before the await is discarded if the await is cancelled.

    Rather than racing a real worker thread, this drives the cleanup contract
    directly: the download registers its path, then the coroutine is cancelled
    before it can hand the path back. That is exactly the state a cancelled
    ``asyncio.to_thread`` leaves behind, since the thread is not cancelled.
    """
    audio_tools = _load_audio_tools(monkeypatch)
    created = {}

    def registering_download(url, on_created=None, cancelled=None):
        handle = open(tmp_path / "audio.mp3", "wb")
        created["path"] = handle.name
        handle.close()
        if on_created is not None:
            on_created(handle.name)   # path is now known to the caller
        # Simulate the coroutine being cancelled before it can await the result.
        raise asyncio.CancelledError

    monkeypatch.setenv("AUDIO_API_KEY", "test-key")
    monkeypatch.setattr(audio_tools, "_download_audio_to_tempfile", registering_download)

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(audio_tools.audio_question_answering(
            "https://example.com/a.mp3", "what is said?"))

    assert created.get("path"), "the download must register its path before returning"
    assert not os.path.exists(created["path"]), "cancelled download left a temp file behind"


def test_cancellation_event_is_set_even_when_path_not_registered(monkeypatch, tmp_path):
    """The caller must signal cancellation to the worker even before ``on_created`` fires.

    If the coroutine is cancelled before the temp file has been registered, the
    ``downloaded`` list is empty but the worker may still create a file. The
    caller therefore has to set the ``cancelled`` event unconditionally whenever
    the await does not hand back the registered path.
    """
    audio_tools = _load_audio_tools(monkeypatch)
    created = {}
    events = []

    def nonregistering_download(url, on_created=None, cancelled=None):
        # Simulate the file being created but not yet reported to the caller.
        handle = open(tmp_path / "audio.mp3", "wb")
        created["path"] = handle.name
        handle.close()
        events.append(cancelled)
        raise asyncio.CancelledError

    monkeypatch.setenv("AUDIO_API_KEY", "test-key")
    monkeypatch.setattr(audio_tools, "_download_audio_to_tempfile", nonregistering_download)

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(audio_tools.audio_question_answering(
            "https://example.com/a.mp3", "what is said?"))

    assert events, "the caller should have passed a cancellation event to the worker"
    assert events[0].is_set(), (
        "caller did not signal cancellation when the path was never registered")


def test_worker_removes_its_own_file_when_cancelled(monkeypatch, tmp_path):
    """The worker deletes the file itself once its handle is closed.

    On Windows the caller's removal fails with ``WinError 32`` while the worker
    still holds the handle, so the worker has to finish the job. This exercises
    the worker's tail directly: the cancellation event is already set when the
    download completes, and the file must be gone.
    """
    audio_tools = _load_audio_tools(monkeypatch)
    created = {}
    cancelled = threading.Event()
    cancelled.set()

    def fake_named_tempfile(delete=False, suffix=""):
        handle = open(tmp_path / ("audio" + suffix), "wb")
        created["path"] = handle.name
        return handle

    monkeypatch.setattr(audio_tools.requests, "get",
                        lambda url, **kw: _FakeResponse([b"abc"]))
    monkeypatch.setattr(audio_tools.tempfile, "NamedTemporaryFile", fake_named_tempfile)

    path = audio_tools._download_audio_to_tempfile(
        "https://example.com/a.mp3", None, cancelled)

    assert path == "", "a cancelled download must not hand a path back"
    assert created.get("path")
    assert not os.path.exists(created["path"]), "worker did not remove its own temp file"


def test_completed_download_keeps_its_file(monkeypatch, tmp_path):
    """Without cancellation the file survives and its path is returned."""
    audio_tools = _load_audio_tools(monkeypatch)
    cancelled = threading.Event()   # never set

    def fake_named_tempfile(delete=False, suffix=""):
        return open(tmp_path / ("audio" + suffix), "wb")

    monkeypatch.setattr(audio_tools.requests, "get",
                        lambda url, **kw: _FakeResponse([b"abc"]))
    monkeypatch.setattr(audio_tools.tempfile, "NamedTemporaryFile", fake_named_tempfile)

    path = audio_tools._download_audio_to_tempfile(
        "https://example.com/a.mp3", None, cancelled)

    assert path
    assert os.path.exists(path)


def test_upload_handle_is_closed_before_temp_file_removal(monkeypatch, tmp_path):
    """``audio_metadata`` must close the upload handle before deleting the file.

    The multipart payload keeps whatever object it is given, so a bare
    ``open(local_path, "rb")`` stays open until garbage collection. ``finally``
    then tries to unlink a file that Windows still considers in use and the
    temp file is left behind (``WinError 32``). The handle has to be scoped.
    """
    audio_tools = _load_audio_tools(monkeypatch)
    local_path = tmp_path / "sample.mp3"
    local_path.write_bytes(b"\x00" * 64)

    observed = {}

    class _Response:
        text = ('{"metadata": {"music": [{"title": "T", '
                '"artists": [{"name": "A"}], "release_date": "2020"}]}}')

    def fake_post(url, files=None, data=None, timeout=None, verify=None):
        _, file_tuple = files[0]
        observed["handle"] = file_tuple[1]
        observed["closed_at_post"] = file_tuple[1].closed
        return _Response()

    real_discard = audio_tools._discard_tempfiles

    def recording_discard(*paths):
        handle = observed.get("handle")
        observed["closed_at_cleanup"] = None if handle is None else handle.closed
        real_discard(*paths)

    monkeypatch.setattr(audio_tools, "ACR_ACCESS_KEY", "key", raising=False)
    monkeypatch.setattr(audio_tools, "ACR_ACCESS_SECRET", "secret", raising=False)
    monkeypatch.setattr(audio_tools, "_compute_audio_length_seconds", lambda p: 3.0)
    monkeypatch.setattr(audio_tools, "_discard_tempfiles", recording_discard)
    monkeypatch.setattr(audio_tools.requests, "post", fake_post)

    # Take the download branch so cleanup is actually armed.
    def fake_download(url, on_created=None, cancelled=None):
        if on_created is not None:
            on_created(str(local_path))
        return str(local_path)

    monkeypatch.setattr(audio_tools, "_download_audio_to_tempfile", fake_download)

    asyncio.run(audio_tools.audio_metadata("https://example.com/a.mp3"))

    assert observed.get("handle") is not None, "the upload never carried a file handle"
    assert observed.get("closed_at_cleanup") is True, (
        "the upload handle was still open when the temp file was removed; on Windows "
        "this leaves the file behind with WinError 32")
    assert not local_path.exists(), "temp file was not removed"
