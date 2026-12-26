# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Strict model-selection reads share the metadata writer's process lock."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from contextlib import contextmanager
import ctypes
import json
import multiprocessing
from pathlib import Path
import sys
import threading

import pytest

from jiuwenswarm.common.model_errors import MODEL_GROUP_INVALID, ModelSelectionError
from agent_gateway.common.model_selection import ModelSelection
from jiuwenswarm.common import external_providers, model_selection_store as store
from jiuwenswarm.server.runtime.session import lifecycle
from jiuwenswarm.server.runtime.session import session_metadata


@pytest.fixture
def sessions(tmp_path, monkeypatch):
    root = tmp_path / "agent" / "sessions"
    for module in (store, lifecycle, session_metadata):
        monkeypatch.setattr(module, "get_agent_sessions_dir", lambda: root)
    monkeypatch.setitem(external_providers._providers, "session_metadata", session_metadata)
    return root


def write_metadata(sessions, value):
    path = sessions / "session-a" / "metadata.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")
    return path


@contextmanager
def windows_exclusive_metadata(path):
    """Keep the real Windows sharing-violation window open deterministically."""
    if sys.platform != "win32":
        yield
        return
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    create = kernel.CreateFileW
    create.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                       wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    create.restype = wintypes.HANDLE
    close = kernel.CloseHandle
    close.argtypes = [wintypes.HANDLE]
    close.restype = wintypes.BOOL
    handle = create(str(path), 0x80000000, 0, None, 3, 0, None)
    if handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        yield
    finally:
        close(handle)


def replace_selection_with_writer_locks(sessions, entered, release):
    """Exercise the real metadata writer, including its in-process file lock."""
    root = Path(sessions)
    original_replace = session_metadata._atomic_replace
    original_lifecycle_root = lifecycle.get_agent_sessions_dir
    original_metadata_root = session_metadata.get_agent_sessions_dir
    lifecycle.get_agent_sessions_dir = lambda: root
    session_metadata.get_agent_sessions_dir = lambda: root

    def held_replace(source, destination, **kwargs):
        held = lifecycle._HELD_LOCKS.paths
        assert lifecycle.resource_path("project", "default") in held
        assert lifecycle.resource_path("session", "session-a") in held
        assert session_metadata._FILE_LOCK._is_owned()
        with windows_exclusive_metadata(destination):
            entered.set()
            assert release.wait(10), "reader did not release the held replacement"
        original_replace(source, destination, **kwargs)

    session_metadata._atomic_replace = held_replace
    try:
        session_metadata.update_session_model_selection("session-a", {"type": "model", "id": "mdl_new"})
    finally:
        session_metadata._atomic_replace = original_replace
        lifecycle.get_agent_sessions_dir = original_lifecycle_root
        session_metadata.get_agent_sessions_dir = original_metadata_root


@pytest.mark.parametrize("writer_location", ["thread", "process"])
def test_read_waits_for_atomic_replacement_and_returns_committed_selection(sessions, writer_location):
    write_metadata(sessions, {
        "session_id": "session-a", "project_id": "default", "work_mode": "work",
        "model_selection": {"type": "model", "id": "mdl_old"},
    })
    # A warm cache must still wait for the active writer.
    assert store.get_session_model_selection("session-a").id == "mdl_old"
    context = multiprocessing.get_context("spawn")
    entered, release = context.Event(), context.Event()
    writer = None
    writer_future = None
    with ThreadPoolExecutor(max_workers=2) as executor:
        try:
            if writer_location == "process":
                writer = context.Process(target=replace_selection_with_writer_locks, args=(sessions, entered, release))
                writer.start()
            else:
                writer_future = executor.submit(replace_selection_with_writer_locks, sessions, entered, release)
            assert entered.wait(10), "writer never reached its protected atomic replacement"
            reader_started = threading.Event()

            def read():
                reader_started.set()
                return store.get_session_model_selection(" session-a ")

            reader = executor.submit(read)
            assert reader_started.wait(2)
            # The old reader raises PermissionError on Windows (or sees stale
            # bytes elsewhere) before the writer has committed its new value.
            with pytest.raises(FutureTimeout):
                reader.result(timeout=0.05)
            release.set()
            assert reader.result(timeout=5) == ModelSelection(type="model", id="mdl_new")
        finally:
            release.set()
            if writer is not None:
                writer.join(10)
                if writer.is_alive():
                    writer.terminate()
                    writer.join(5)
                assert writer.exitcode == 0
            if writer_future is not None:
                writer_future.result(timeout=5)


def test_missing_metadata_returns_none_without_creating_session(sessions):
    assert store.get_session_model_selection("session-a") is None
    assert not (sessions / "session-a").exists()


@pytest.mark.parametrize("session_id", ["", "../escape", "a/b", "a\\b", "a:b", "a" * 81])
def test_invalid_id_has_no_filesystem_side_effects(sessions, session_id):
    with pytest.raises(ValueError, match="invalid session_id"):
        store.get_session_model_selection(session_id)
    assert not sessions.parent.exists()


@pytest.mark.parametrize("content", ["{", "null", "[]", '"text"', '{"model_selection":{"type":"model","id":""}}'])
def test_corrupt_metadata_is_a_typed_error(sessions, content):
    path = write_metadata(sessions, {})
    path.write_text(content, encoding="utf-8")
    with pytest.raises(ModelSelectionError) as caught:
        store.get_session_model_selection("session-a")
    assert caught.value.code == MODEL_GROUP_INVALID
    assert isinstance(caught.value.__cause__, ValueError)


def test_metadata_permission_error_is_not_treated_as_missing(sessions, monkeypatch):
    path = write_metadata(sessions, {})
    original_read = Path.read_text

    def deny_metadata(candidate, *args, **kwargs):
        if candidate == path:
            raise PermissionError(13, "metadata access denied", str(path))
        return original_read(candidate, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", deny_metadata)
    with pytest.raises(ModelSelectionError) as caught:
        store.get_session_model_selection("session-a")
    assert caught.value.code == MODEL_GROUP_INVALID
    assert isinstance(caught.value.__cause__, PermissionError)


def test_lock_file_failure_is_not_treated_as_missing_metadata(sessions, monkeypatch):
    @contextmanager
    def unavailable_lock(*_args):
        raise FileNotFoundError("lock directory unavailable")
        yield  # pragma: no cover

    monkeypatch.setattr(lifecycle, "resource_lock", unavailable_lock)
    with pytest.raises(ModelSelectionError) as caught:
        store.get_session_model_selection("session-a")
    assert caught.value.code == MODEL_GROUP_INVALID
    assert isinstance(caught.value.__cause__, FileNotFoundError)


def test_read_releases_resource_lock_before_parsing(sessions, monkeypatch):
    write_metadata(sessions, {"model_selection": {"type": "model", "id": "mdl_a"}})
    original_loads = json.loads

    def unlocked_loads(text, *args, **kwargs):
        assert lifecycle.resource_path("session", "session-a") not in lifecycle._HELD_LOCKS.paths
        return original_loads(text, *args, **kwargs)

    monkeypatch.setattr(json, "loads", unlocked_loads)
    assert store.get_session_model_selection("session-a").id == "mdl_a"


def test_reader_is_reentrant_under_existing_session_lock(sessions):
    write_metadata(sessions, {"model_selection": {"type": "model", "id": "mdl_a"}})
    with lifecycle.resource_lock("session", "session-a"):
        assert store.get_session_model_selection("session-a").id == "mdl_a"


def test_reader_and_writer_normalize_the_same_session_id(sessions):
    selection = ModelSelection(type="model", id="mdl_a")
    store.set_session_model_selection(" session-a ", selection)
    assert store.get_session_model_selection(" session-a ") == selection
    assert not (sessions / " session-a ").exists()


def test_chat_selection_and_stale_metadata_preserve_mode(sessions):
    stale = {
        "session_id": "session-a", "project_id": "default", "model_mode": "manual",
        "model_selection": {"type": "model", "id": "old"},
    }
    path = write_metadata(sessions, stale)
    store.set_session_model_selection(
        "session-a", ModelSelection(type="model", id="new"), model_mode="auto",
    )
    session_metadata.update_session_model_selection("session-a", {"type": "model", "id": "replacement"})
    session_metadata._write_metadata_sync("session-a", {**stale, "title": "updated"})
    saved = json.loads(path.read_text())
    assert saved["model_mode"] == "auto"
    assert saved["model_selection"]["id"] == "replacement"
    assert saved["title"] == "updated"

    store.set_session_model_selection("session-a", ModelSelection(type="model_group", id="group"))
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["model_mode"] == "auto"
    assert saved["model_selection"]["type"] == "model_group"


def test_legacy_selection_update_does_not_invent_mode(sessions):
    path = write_metadata(sessions, {"session_id": "session-a", "project_id": "default"})
    store.set_session_model_selection("session-a", ModelSelection(type="model", id="new"))
    saved = json.loads(path.read_text())
    assert "model_mode" not in saved
    from jiuwenswarm.server.runtime.session.session_info import to_session_info
    assert "model_mode" not in to_session_info(saved)


@pytest.mark.parametrize("model_mode, selection_type", [("default", "model"), (True, "model"), ("auto", "model_group")])
def test_invalid_model_mode_does_not_change_metadata(sessions, model_mode, selection_type):
    path = write_metadata(sessions, {
        "session_id": "session-a", "project_id": "default", "model_mode": "manual",
    })
    before = path.read_text()
    with pytest.raises(ValueError, match="model_mode"):
        store.set_session_model_selection(
            "session-a", ModelSelection(type=selection_type, id="new"), model_mode=model_mode,
        )
    assert path.read_text() == before


@pytest.mark.asyncio
@pytest.mark.parametrize("model_mode", ["auto", "manual"])
async def test_selection_handler_returns_persisted_mode(sessions, model_mode):
    from jiuwenswarm.common.config_panel.model_resource_handlers import session_selection_handler
    from types import SimpleNamespace
    path = write_metadata(sessions, {
        "session_id": "session-a", "project_id": "default", "title": "keep",
        "model_mode": "manual" if model_mode == "auto" else "auto",
        "model_selection": {"type": "model", "id": "old"},
    })
    responses = []
    async def send_response(*args, **kwargs):
        responses.append(kwargs)
    async def validate(*args, **kwargs):
        return None
    await session_selection_handler(
        SimpleNamespace(send_response=send_response), None, "req",
        {"session_id": "session-a", "model_mode": model_mode,
         "model_selection": {"type": "model", "id": "new"}},
        None, selection_validator=validate,
    )
    assert responses[-1]["ok"] is True
    assert responses[-1]["payload"]["model_mode"] == model_mode
    saved = json.loads(path.read_text())
    assert saved["model_mode"] == model_mode
    assert saved["model_selection"]["id"] == "new"
    assert saved["title"] == "keep"
    from jiuwenswarm.server.runtime.session.session_info import to_session_info
    assert to_session_info(saved)["model_mode"] == model_mode


@pytest.mark.asyncio
@pytest.mark.parametrize("params", [
    {"model_mode": "default", "model_selection": {"type": "model", "id": "new"}},
    {"model_mode": "auto"},
    {"model_mode": "auto", "model_selection": {"type": "model_group", "id": "new"}},
])
async def test_selection_handler_rejects_invalid_policy_without_writing(sessions, params):
    from jiuwenswarm.common.config_panel.model_resource_handlers import session_selection_handler
    from types import SimpleNamespace
    path = write_metadata(sessions, {
        "session_id": "session-a", "project_id": "default", "model_mode": "manual",
        "model_selection": {"type": "model", "id": "old"},
    })
    before = path.read_text()
    responses = []
    async def validate(*args, **kwargs):
        return None
    async def send_response(*args, **kwargs):
        responses.append(kwargs)
    await session_selection_handler(
        SimpleNamespace(send_response=send_response), None, "req",
        {"session_id": "session-a", **params}, None, selection_validator=validate,
    )
    assert responses[-1]["ok"] is False
    assert responses[-1]["code"] == "BAD_REQUEST"
    assert path.read_text() == before


def test_failed_policy_write_preserves_both_committed_fields(sessions, monkeypatch):
    original = {
        "session_id": "session-a", "project_id": "default", "model_mode": "manual",
        "model_selection": {"type": "model", "id": "old"},
    }
    path = write_metadata(sessions, original)
    def fail_replace(*args, **kwargs):
        raise OSError("write failed")
    monkeypatch.setattr(session_metadata, "_atomic_replace", fail_replace)
    with pytest.raises(OSError, match="write failed"):
        store.set_session_model_selection(
            "session-a", ModelSelection(type="model", id="new"), model_mode="auto",
        )
    assert json.loads(path.read_text()) == original


def test_session_details_return_saved_mode(sessions):
    from jiuwenswarm.common.schema.agent import AgentRequest
    from jiuwenswarm.common.schema.message import ReqMethod
    from jiuwenswarm.server.control.repositories.session_repository import _load_metadata
    write_metadata(sessions, {
        "session_id": "session-a", "project_id": "default", "work_mode": "work",
        "mode": "agent.work.normal", "model_mode": "auto",
        "model_selection": {"type": "model", "id": "chosen"},
    })
    response = _load_metadata(AgentRequest(
        request_id="details", channel_id="web", req_method=ReqMethod.SESSION_GET_METADATA,
        params={"session_id": "session-a"},
    ))
    assert response.ok
    assert response.payload["model_mode"] == "auto"
    assert response.payload["model_selection"]["id"] == "chosen"



def test_model_policy_init_preserves_metadata_already_published(sessions):
    path = write_metadata(sessions, {
        "session_id": "session-a", "project_id": "default", "title": "existing",
        "message_count": 3, "model_mode": "manual",
        "model_selection": {"type": "model", "id": "old"},
    })
    session_metadata.init_session_metadata(
        session_id="session-a", project_id="default", model_mode="auto",
        model_selection={"type": "model", "id": "new"},
    )
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["model_mode"] == "auto"
    assert saved["model_selection"] == {"type": "model", "id": "new"}
    assert saved["title"] == "existing"
    assert saved["message_count"] == 3
