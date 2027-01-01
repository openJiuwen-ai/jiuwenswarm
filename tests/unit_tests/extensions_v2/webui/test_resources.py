# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""File publication, caller isolation, revocation and HTTP/E2A regression tests."""

from __future__ import annotations

import asyncio
import threading
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit
from unittest.mock import AsyncMock

import httpx
import pytest

from fastapi import FastAPI
from openjiuwen.core.events import PackageMetadata, SessionContext

from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.common.webui_resources import MAX_RESOURCE_BYTES, decode_resource_route, resource_path
from jiuwenswarm.extensions_v2.webui.adapter import WebUIDispatchAdapter
from jiuwenswarm.extensions_v2.webui.call_context import WebUIConnectionContext, bind_connection
from jiuwenswarm.extensions_v2.webui.contributions import WebUICatalogService
from jiuwenswarm.extensions_v2.webui.resources import WebUIResourceService, complete_before_cancel


def _service(tmp_path):
    record = SimpleNamespace(package_id="pkg.demo", root=tmp_path, version="1.0.0", generation=1)
    records = [record]
    service = WebUIResourceService(WebUICatalogService(lambda: records))
    ops = SimpleNamespace(package_metadata=PackageMetadata("pkg.demo", "1.0.0", tmp_path),
                          session_context=SessionContext("s1", metadata={"user_id": "u1"}))
    return service, ops, record, records


async def _publish(service, ops, files, *, previous=""):
    """Act as a plugin: write files, then request an entry URL."""
    directory = await service.create_directory(ops, previous=previous)
    try:
        async with directory:
            for name, value in files.items():
                target = directory.path / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(value.encode("utf-8") if isinstance(value, str) else value)
        entry = next(iter(files), "page.html")
        url = await service.asset_url(ops, entry, resource_id=directory.resource_id)
    except BaseException:
        await service.release(ops, directory.resource_id)
        raise
    base = url.rsplit("/", len(entry.split("/")))[0] + "/"
    return SimpleNamespace(resource_id=directory.resource_id, path=directory.path, base_url=base, url=lambda path: base + path)


def _parts(url):
    route, resource_id, path = urlsplit(url).path.split("/")[3:]
    return resource_id, path, route


async def _cancel_repeatedly(task, count):
    loop = asyncio.get_running_loop()
    for index in range(count):
        delivered = loop.create_future()
        task.cancel(f"cancel-{index + 1}")
        # The task handles this cancellation before the acknowledgement wakes us.
        loop.call_soon(delivered.set_result, None)
        await delivered


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel_count", [0, 1, 3])
@pytest.mark.parametrize("fail", [False, True])
async def test_complete_before_cancel_finishes_once_and_preserves_failure(cancel_count, fail):
    started, finish, finished = asyncio.Event(), asyncio.Event(), asyncio.Event()
    calls = []
    failure = OSError("write failed")

    async def operation():
        calls.append(True)
        started.set()
        await finish.wait()
        finished.set()
        if fail:
            raise failure
        return "written"

    task = asyncio.create_task(complete_before_cancel(operation()))
    try:
        await started.wait()
        await _cancel_repeatedly(task, cancel_count)
        assert not task.done() and not finished.is_set()
    finally:
        finish.set()
    if cancel_count:
        with pytest.raises(asyncio.CancelledError, match="cancel-1") as caught:
            await task
        assert caught.value.__cause__ is (failure if fail else None)
        assert task.cancelled()
    elif fail:
        with pytest.raises(OSError) as caught:
            await task
        assert caught.value is failure
    else:
        assert await task == "written"
    assert finished.is_set() and calls == [True]


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel_count", [0, 1])
async def test_complete_before_cancel_stops_when_operation_itself_is_cancelled(cancel_count):
    started, finish = asyncio.Event(), asyncio.Event()

    async def operation():
        started.set()
        await finish.wait()
        raise asyncio.CancelledError("operation cancelled")

    task = asyncio.create_task(complete_before_cancel(operation()))
    await started.wait()
    await _cancel_repeatedly(task, cancel_count)
    finish.set()
    with pytest.raises(asyncio.CancelledError) as caught:
        await asyncio.wait_for(task, 5)
    if cancel_count:
        assert str(caught.value) == "cancel-1"
        assert isinstance(caught.value.__cause__, asyncio.CancelledError)


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["release", "drop", "shutdown"])
async def test_cleanup_cannot_be_cancelled_while_waiting_for_its_lock(tmp_path, action):
    service, ops, _, _ = _service(tmp_path)
    published = await _publish(service, ops, {"page.html": "ready"})
    if action == "release":
        operation = service.release(ops, published.resource_id)
    elif action == "drop":
        operation = service.drop(session_id="s1")
    else:
        operation = service.shutdown()
    try:
        async with service._lock:
            task = asyncio.create_task(operation)
            started = asyncio.Event()
            asyncio.get_running_loop().call_soon(started.set)
            await started.wait()
            await _cancel_repeatedly(task, 3)
            pending = not task.done()
        with pytest.raises(asyncio.CancelledError, match="cancel-1"):
            await task
        assert pending and not service._sets and not published.path.exists()
    finally:
        await service.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["release", "drop", "shutdown"])
@pytest.mark.parametrize("cancel_count", [1, 3])
async def test_cleanup_finishes_before_propagating_cancellation(tmp_path, monkeypatch, action, cancel_count):
    from jiuwenswarm.extensions_v2.webui import resources

    service, ops, _, _ = _service(tmp_path)
    published = await _publish(service, ops, {"page.html": "ready"})
    root = Path(service._directory.name)
    started, finish = threading.Event(), threading.Event()
    original = resources._delete_directory

    def delete(path):
        started.set()
        assert finish.wait(timeout=5)
        original(path)

    monkeypatch.setattr(resources, "_delete_directory", delete)
    if action == "release":
        operation = service.release(ops, published.resource_id)
    elif action == "drop":
        operation = service.drop(session_id="s1")
    else:
        operation = service.shutdown()
    task = asyncio.create_task(operation)
    try:
        assert await asyncio.to_thread(started.wait, 5)
        await _cancel_repeatedly(task, cancel_count)
        assert not task.done() and published.path.is_dir()
        finish.set()
        with pytest.raises(asyncio.CancelledError, match="cancel-1"):
            await task
        assert not published.path.exists() and not service._sets
        if action == "shutdown":
            assert service._directory is None and not root.exists()
    finally:
        finish.set()
        await service.shutdown()


@pytest.mark.asyncio
async def test_cancelled_cleanup_preserves_io_error_and_ownership_for_retry(tmp_path, monkeypatch):
    from jiuwenswarm.extensions_v2.webui import resources

    service, ops, _, _ = _service(tmp_path)
    published = await _publish(service, ops, {"page.html": "ready"})
    started, finish = threading.Event(), threading.Event()
    original = resources._delete_directory
    failure = OSError("delete failed")

    def delete(path):
        started.set()
        assert finish.wait(timeout=5)
        raise failure

    monkeypatch.setattr(resources, "_delete_directory", delete)
    task = asyncio.create_task(service.release(ops, published.resource_id))
    try:
        assert await asyncio.to_thread(started.wait, 5)
        await _cancel_repeatedly(task, 3)
        finish.set()
        with pytest.raises(asyncio.CancelledError, match="cancel-1") as caught:
            await task
        assert caught.value.__cause__ is failure
        assert service._sets[published.resource_id].revoked and published.path.is_dir()
        resource_id, path, route = _parts(published.url("page.html"))
        with pytest.raises(FileNotFoundError):
            await service.read(resource_id, path, route=route)
    finally:
        finish.set()
        monkeypatch.setattr(resources, "_delete_directory", original)
        await service.shutdown()
    assert not published.path.exists()


@pytest.mark.parametrize("path", [
    "../x.html", "/x.html", "a/../x.html", "./x.html", "a//x.html", "a\\x.html",
    "%2e%2e/x.html", "x.html?user_id=other", "x.txt", "x.html\n", "C:/x.html",
    "CON.html", "a./x.html", "a*/x.html", "a /x.html",
])
def test_resource_paths_reject_traversal_ambiguous_and_nonportable_names(path):
    with pytest.raises(ValueError):
        resource_path(path)


@pytest.mark.asyncio
async def test_published_files_are_immutable_and_routing_does_not_grant_access(tmp_path):
    service, ops, record, records = _service(tmp_path)
    try:
        files = {"zh.html": "<!doctype html><p>用量</p>", "css/page.css": "body{margin:0}"}
        published = await _publish(service, ops, files)
        resource_id, path, route = _parts(published.url("zh.html"))
        assert decode_resource_route(route) == ("u1", "s1", "")
        files["zh.html"] = "mutated"
        assert await service.read(resource_id, path, route=route) == (
            "<!doctype html><p>用量</p>".encode(), "text/html; charset=utf-8")
        for wrong_id, wrong_path, wrong_route in (
            ("X" * 43, path, route), (resource_id, "missing.html", route), (resource_id, path, route + "A"),
        ):
            with pytest.raises(FileNotFoundError):
                await service.read(wrong_id, wrong_path, route=wrong_route)
        record.generation += 1
        with pytest.raises(FileNotFoundError):
            await service.read(resource_id, path, route=route)
    finally:
        await service.shutdown()


@pytest.mark.asyncio
async def test_background_publication_retains_original_user_and_scope(tmp_path):
    service, ops, record, records = _service(tmp_path)
    try:
        first = await _publish(service, ops, {"page.html": "first"})
        ops.session_context = SessionContext("s1")
        second = await _publish(service, ops, {"page.html": "second"}, previous=first.resource_id)
        assert second.base_url.split("/")[3] == first.base_url.split("/")[3]
        for context in (SessionContext("s2"), SessionContext("s1", metadata={"user_id": "other"})):
            ops.session_context = context
            with pytest.raises(PermissionError):
                await _publish(service, ops, {"page.html": "forbidden"}, previous=first.resource_id)
            with pytest.raises(PermissionError):
                await service.release(ops, first.resource_id)
        ops.session_context = SessionContext("s1")
        await service.release(ops, first.resource_id)
        resource_id, path, route = _parts(second.url("page.html"))
        assert (await service.read(resource_id, path, route=route))[0] == b"second"
        await service.release(ops, first.resource_id)
    finally:
        await service.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("scope", ["package", "session", "connection", "shutdown"])
async def test_scope_cleanup_revokes_files_and_closed_scopes_reject_publication(tmp_path, scope):
    service, ops, record, records = _service(tmp_path)
    connection = WebUIConnectionContext("tab1", user_id="u1")
    if scope == "connection":
        ops.session_context = None
    with bind_connection(connection):
        try:
            published = await _publish(service, ops, {"page.html": "content"})
            directory = Path(service._directory.name)
            resource_id, path, route = _parts(published.url("page.html"))
            if scope == "shutdown":
                await service.shutdown()
                assert not directory.exists()
            else:
                kwargs = {f"{scope}_id": {"package": "pkg.demo", "session": "s1", "connection": "tab1"}[scope]}
                await service.drop(**kwargs)
                assert not (directory / resource_id).exists()
            with pytest.raises(FileNotFoundError):
                await service.read(resource_id, path, route=route)
            if scope != "package":
                with pytest.raises(PermissionError):
                    await _publish(service, ops, {"page.html": "late"})
        finally:
            await service.shutdown()


@pytest.mark.asyncio
async def test_budget_type_and_path_conflicts_fail_without_partial_publication(tmp_path):
    service, ops, record, records = _service(tmp_path)
    try:
        for files in ({}, {"page.html": "x" * (MAX_RESOURCE_BYTES + 1)},
                      {"page.html": "x", "page.html/child.css": "x"},
                      {f"{i}.css": "x" for i in range(65)},
                      {f"{i}.css": b"x" * MAX_RESOURCE_BYTES for i in range(5)}):
            with pytest.raises((ValueError, OSError)):
                await _publish(service, ops, files)
        assert service._sets == {}
        assert list(Path(service._directory.name).iterdir()) == []
        exact = await _publish(service, ops, {"page.html": b"x" * MAX_RESOURCE_BYTES})
        resource_id, path, route = _parts(exact.url("page.html"))
        assert len((await service.read(resource_id, path, route=route))[0]) == MAX_RESOURCE_BYTES
        for _ in range(31):
            await _publish(service, ops, {"page.html": "small"})
        with pytest.raises(ValueError, match="Too many"):
            await _publish(service, ops, {"page.html": "overflow"})
    finally:
        await service.shutdown()


@pytest.mark.asyncio
async def test_cleanup_waits_for_plugin_writer_and_unpublished_files_are_inaccessible(tmp_path):
    service, ops, record, records = _service(tmp_path)
    directory = await service.create_directory(ops)
    try:
        async with directory:
            (directory.path / "page.html").write_text("complete", encoding="utf-8")
            with pytest.raises(ValueError, match="Finish"):
                await service.asset_url(ops, "page.html", resource_id=directory.resource_id)
            route = service._sets[directory.resource_id].route
            with pytest.raises(FileNotFoundError):
                await service.read(directory.resource_id, "page.html", route=route)
            cleanup = asyncio.create_task(service.drop(session_id="s1"))
            await asyncio.sleep(0)
            assert not cleanup.done() and directory.path.is_dir()
        await cleanup
        assert not directory.path.exists()
        with pytest.raises(PermissionError):
            async with directory:
                pass
    finally:
        await service.shutdown()


@pytest.mark.asyncio
async def test_file_changed_after_publication_is_not_served(tmp_path):
    service, ops, record, records = _service(tmp_path)
    try:
        published = await _publish(service, ops, {"page.html": "expected"})
        (Path(service._directory.name) / published.resource_id / "page.html").write_bytes(b"changed")
        resource_id, path, route = _parts(published.url("page.html"))
        with pytest.raises(FileNotFoundError, match="changed"):
            await service.read(resource_id, path, route=route)
    finally:
        await service.shutdown()


@pytest.mark.asyncio
async def test_http_uses_e2a_for_html_relative_css_head_and_revocation(tmp_path, monkeypatch):
    from jiuwenswarm.extensions_v2 import assembly
    from agent_gateway.channel_manager.web import webui_resource_http
    from agent_gateway.extensions_v2.webui.http import attach_browser_routes

    service, ops, record, records = _service(tmp_path)
    monkeypatch.setattr(assembly, "get_webui_runtime", lambda: SimpleNamespace(resources=service))
    adapter = WebUIDispatchAdapter()

    async def fetch(**kwargs):
        host_method = ReqMethod(kwargs["req_method"].value)
        assert host_method is ReqMethod.WEBUI_RESOURCE_READ
        assert kwargs["user_id"] == "u1" and kwargs["session_id"] == "s1"
        response = await adapter.handle(AgentRequest(
            "read", channel_id=kwargs["channel_id"], req_method=host_method,
            user_id=kwargs["user_id"], session_id=kwargs["session_id"], params=kwargs["params"],
        ))
        return response.ok, response.payload

    fetch_mock = AsyncMock(side_effect=fetch)
    monkeypatch.setattr(webui_resource_http, "fetch_agent_unary", fetch_mock)
    app = FastAPI()
    webui_resource_http.attach_webui_resource_routes(app, SimpleNamespace(agent_client=object()))
    attach_browser_routes(app, runtime_provider=lambda: None)
    try:
        files = {"page.html": '<!doctype html><link rel="stylesheet" href="page.css">' + "x" * 20000,
                 "page.css": "body{margin:0}"}
        published = await _publish(service, ops, files)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            html = await client.get(published.url("page.html"))
            assert html.status_code == 200 and html.text == files["page.html"]
            assert html.headers["content-type"] == "text/html; charset=utf-8"
            assert html.headers["cache-control"] == "no-store"
            assert html.headers["access-control-allow-origin"] == "*"
            assert "access-control-allow-credentials" not in html.headers
            assert "allow-same-origin" not in html.headers["content-security-policy"]
            css = await client.get(str(html.url).replace("page.html", "page.css"))
            assert css.status_code == 200 and css.text == files["page.css"]
            assert css.headers["access-control-allow-origin"] == "*"
            head = await client.head(published.url("page.html"))
            assert head.status_code == 200 and head.content == b""
            assert head.headers["content-length"] == str(len(files["page.html"].encode()))
            assert head.headers["access-control-allow-origin"] == "*"
            calls = fetch_mock.await_count
            invalid = await client.get("/extension-assets/_agent/invalid/bad/x.html")
            assert invalid.status_code == 404 and invalid.headers["access-control-allow-origin"] == "*"
            assert fetch_mock.await_count == calls
            await service.release(ops, published.resource_id)
            revoked = await client.get(published.url("page.html"))
            assert revoked.status_code == 404 and revoked.headers["access-control-allow-origin"] == "*"
            fetch_mock.return_value = (False, {"code": "SERVICE_UNAVAILABLE"})
            fetch_mock.side_effect = None
            unavailable = await client.get(published.url("page.html"))
            assert unavailable.status_code == 503 and unavailable.headers["access-control-allow-origin"] == "*"
    finally:
        await service.shutdown()


@pytest.mark.asyncio
async def test_revoked_activation_cannot_publish_and_a_new_activation_can(tmp_path):
    service, ops, record, records = _service(tmp_path)
    try:
        old = await _publish(service, ops, {"page.html": "old"})
        await service.drop(package_id="pkg.demo")
        with pytest.raises(PermissionError):
            await _publish(service, ops, {"page.html": "late"})
        records[0] = SimpleNamespace(**vars(record))
        new = await _publish(service, ops, {"page.html": "new"})
        assert old.resource_id != new.resource_id
        resource_id, path, route = _parts(old.url("page.html"))
        with pytest.raises(FileNotFoundError):
            await service.read(resource_id, path, route=route)
    finally:
        await service.shutdown()


@pytest.mark.asyncio
async def test_retiring_an_older_generation_keeps_the_current_activation_usable(tmp_path):
    service, ops, record, records = _service(tmp_path)
    try:
        # A hot reload publishes the successor before the previous generation is retired,
        # and the successor may already have published files of its own.
        records[0] = SimpleNamespace(package_id="pkg.demo", root=tmp_path, version="1.0.0", generation=2)
        published = await _publish(service, ops, {"page.html": "new"})
        resource_id, path, route = _parts(published.url("page.html"))

        await service.drop(package_id="pkg.demo", generation=1)
        data, _ = await service.read(resource_id, path, route=route)
        assert data == b"new"
        assert (await _publish(service, ops, {"page.html": "again"})).resource_id

        await service.drop(package_id="pkg.demo", generation=2)
        with pytest.raises(FileNotFoundError):
            await service.read(resource_id, path, route=route)
        with pytest.raises(PermissionError):
            await _publish(service, ops, {"page.html": "late"})
    finally:
        await service.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("identity", ["missing", "package", "root", "version", "scope"])
async def test_publication_requires_the_actual_active_caller(tmp_path, identity):
    service, ops, record, records = _service(tmp_path)
    if identity == "missing":
        records.clear()
    elif identity == "package":
        ops.package_metadata = PackageMetadata("other", "1.0.0", tmp_path)
    elif identity == "root":
        ops.package_metadata = PackageMetadata("pkg.demo", "1.0.0", tmp_path / "other")
    elif identity == "version":
        ops.package_metadata = PackageMetadata("pkg.demo", "2.0.0", tmp_path)
    else:
        ops.session_context = None
    try:
        with pytest.raises(PermissionError):
            await _publish(service, ops, {"page.html": "content"})
        assert service._sets == {} and service._directory is None
    finally:
        await service.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("payload", [
    {"data": "!invalid!", "media_type": "text/html; charset=utf-8"},
    {"data": "", "media_type": "unrecognized"},
    {"data": None, "media_type": "text/css; charset=utf-8"},
    {"data": "A" * (4 * ((MAX_RESOURCE_BYTES + 2) // 3) + 4), "media_type": "image/png"},
])
async def test_http_rejects_invalid_or_oversized_internal_file_responses(tmp_path, monkeypatch, payload):
    from agent_gateway.channel_manager.web import webui_resource_http
    service, ops, record, records = _service(tmp_path)
    try:
        resource = await _publish(service, ops, {"page.html": "content"})
        monkeypatch.setattr(webui_resource_http, "fetch_agent_unary", AsyncMock(return_value=(True, payload)))
        app = FastAPI()
        webui_resource_http.attach_webui_resource_routes(app, SimpleNamespace(agent_client=object()))
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get(resource.url("page.html"))
            assert response.status_code == 502 and response.headers["access-control-allow-origin"] == "*"
    finally:
        await service.shutdown()


@pytest.mark.asyncio
async def test_static_assets_are_read_in_place_and_release_preserves_the_package(tmp_path):
    service, ops, record, records = _service(tmp_path)
    assets = tmp_path / "assets"
    assets.mkdir()
    (assets / "page.html").write_text('<link rel="stylesheet" href="page.css">', encoding="utf-8")
    (assets / "page.css").write_text("body{margin:0}", encoding="utf-8")
    try:
        url = await service.asset_url(ops, "page.html")
        resource_id, path, route = _parts(url)
        assert service._directory is None
        assert (await service.read(resource_id, "page.css", route=route))[0] == b"body{margin:0}"
        await service.release(ops, resource_id)
        assert (assets / "page.html").is_file() and (assets / "page.css").is_file()
        with pytest.raises(FileNotFoundError):
            await service.read(resource_id, path, route=route)
    finally:
        await service.shutdown()


@pytest.mark.asyncio
async def test_published_output_rejects_writes_and_unregistered_paths(tmp_path):
    service, ops, record, records = _service(tmp_path)
    try:
        output = await _publish(service, ops, {"page.html": "first"})
        with pytest.raises(ValueError, match="published"):
            await service.begin_write(output.resource_id, service._sets[output.resource_id])
        with pytest.raises(ValueError, match="registered"):
            await service.asset_url(ops, "new.html", resource_id=output.resource_id)
    finally:
        await service.shutdown()


@pytest.mark.asyncio
async def test_output_symlinks_are_rejected(tmp_path):
    service, ops, record, records = _service(tmp_path)
    output = await service.create_directory(ops)
    outside = tmp_path / "private.html"
    outside.write_text("private", encoding="utf-8")
    try:
        async with output:
            try:
                (output.path / "page.html").symlink_to(outside)
            except OSError as error:
                if getattr(error, "winerror", None) == 1314:
                    pytest.skip("Windows test account cannot create symbolic links")
                raise
        with pytest.raises(ValueError, match="symlinks"):
            await service.asset_url(ops, "page.html", resource_id=output.resource_id)
    finally:
        await service.shutdown()


@pytest.mark.asyncio
async def test_writer_misuse_is_rejected_while_scope_cleanup_is_waiting(tmp_path, monkeypatch):
    service, ops, record, records = _service(tmp_path)
    directory = await service.create_directory(ops)
    waiting = asyncio.Event()
    retire = service._retire

    async def wait_for_writer(items):
        waiting.set()
        await retire(items)

    monkeypatch.setattr(service, "_retire", wait_for_writer)
    try:
        async with directory:
            with pytest.raises(ValueError, match="Exit"):
                await service.release(ops, directory.resource_id)
            cleanup = asyncio.create_task(service.drop(session_id="s1"))
            await waiting.wait()
            with pytest.raises(PermissionError):
                await service.asset_url(ops, "page.html", resource_id=directory.resource_id)
        await cleanup
        assert not directory.path.exists()
    finally:
        await service.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("filename,size", [
    ("molstar.js", 3_962_863),
    ("bundle-4m.js", 4 * 1024 * 1024),
    ("exact-limit.js", 5 * 1024 * 1024),
    ("theme-4m.css", 4 * 1024 * 1024),
    ("exact-limit.css", 5 * 1024 * 1024),
])
async def test_packaged_static_large_js_and_css_assets_are_supported(tmp_path, monkeypatch, filename, size):
    from jiuwenswarm.common.webui_resources import MAX_STATIC_RESOURCE_BYTES_ENV
    monkeypatch.delenv(MAX_STATIC_RESOURCE_BYTES_ENV, raising=False)
    service, ops, record, records = _service(tmp_path)
    assets = tmp_path / "assets"
    assets.mkdir()
    payload = b"/*" + b"x" * (size - 4) + b"*/"
    (assets / filename).write_bytes(payload)
    try:
        url = await service.asset_url(ops, filename)
        resource_id, path, route = _parts(url)
        data, media_type, is_static = await service.read_with_meta(resource_id, path, route=route)
        assert len(data) == size and data == payload
        assert is_static is True
        expected_mime = "text/javascript; charset=utf-8" if filename.endswith(".js") else "text/css; charset=utf-8"
        assert media_type == expected_mime
        # Uninstalling / revoking the package invalidates previously issued large static URLs.
        await service.drop(package_id="pkg.demo")
        with pytest.raises(FileNotFoundError):
            await service.read(resource_id, path, route=route)
    finally:
        await service.shutdown()


@pytest.mark.asyncio
async def test_static_asset_limit_plus_one_reports_clear_reason_without_leaking_paths(tmp_path, monkeypatch):
    from jiuwenswarm.common.webui_resources import (
        MAX_STATIC_RESOURCE_BYTES,
        MAX_STATIC_RESOURCE_BYTES_ENV,
        RESOURCE_PREFIX,
        WebUIResourceLimitError,
    )
    monkeypatch.delenv(MAX_STATIC_RESOURCE_BYTES_ENV, raising=False)
    service, ops, record, records = _service(tmp_path)
    assets = tmp_path / "assets"
    assets.mkdir()
    over_js = MAX_STATIC_RESOURCE_BYTES + 1
    over_html = MAX_RESOURCE_BYTES + 1
    (assets / "oversized.js").write_bytes(b"x" * over_js)
    (assets / "oversized.html").write_bytes(b"x" * over_html)
    (assets / "exact.html").write_bytes(b"x" * MAX_RESOURCE_BYTES)
    try:
        with pytest.raises(WebUIResourceLimitError) as exc_js:
            await service.asset_url(ops, "oversized.js")
        msg_js = exc_js.value.user_message()
        assert "oversized.js" in msg_js
        assert f"{over_js:,}" in msg_js
        assert f"{MAX_STATIC_RESOURCE_BYTES:,}" in msg_js
        assert "Split" in msg_js
        assert str(tmp_path) not in msg_js
        assert RESOURCE_PREFIX not in msg_js

        # Non-JS/CSS static assets remain capped at 1 MiB.
        assert await service.asset_url(ops, "exact.html")
        with pytest.raises(WebUIResourceLimitError) as exc_html:
            await service.asset_url(ops, "oversized.html")
        assert "oversized.html" in exc_html.value.user_message()
        assert exc_html.value.limit_bytes == MAX_RESOURCE_BYTES
    finally:
        await service.shutdown()


@pytest.mark.asyncio
async def test_static_asset_limit_env_override_and_clamping(tmp_path, monkeypatch):
    from jiuwenswarm.common.webui_resources import (
        MAX_STATIC_RESOURCE_BYTES,
        MAX_STATIC_RESOURCE_BYTES_ENV,
        WebUIResourceLimitError,
        static_resource_limit_bytes,
    )
    monkeypatch.setenv(MAX_STATIC_RESOURCE_BYTES_ENV, str(2 * 1024 * 1024))
    assert static_resource_limit_bytes() == 2 * 1024 * 1024
    service, ops, record, records = _service(tmp_path)
    assets = tmp_path / "assets"
    assets.mkdir()
    (assets / "ok.js").write_bytes(b"x" * (2 * 1024 * 1024))
    (assets / "too-big.js").write_bytes(b"x" * (2 * 1024 * 1024 + 1))
    try:
        assert await service.asset_url(ops, "ok.js")
        with pytest.raises(WebUIResourceLimitError) as exc:
            await service.asset_url(ops, "too-big.js")
        assert exc.value.limit_bytes == 2 * 1024 * 1024
    finally:
        await service.shutdown()

    monkeypatch.setenv(MAX_STATIC_RESOURCE_BYTES_ENV, "1")
    assert static_resource_limit_bytes() == MAX_RESOURCE_BYTES
    monkeypatch.setenv(MAX_STATIC_RESOURCE_BYTES_ENV, str(MAX_STATIC_RESOURCE_BYTES * 10))
    assert static_resource_limit_bytes() == MAX_STATIC_RESOURCE_BYTES
    monkeypatch.setenv(MAX_STATIC_RESOURCE_BYTES_ENV, "invalid")
    assert static_resource_limit_bytes() == MAX_STATIC_RESOURCE_BYTES


@pytest.mark.asyncio
async def test_dynamic_directory_total_overflow_and_static_traversal_symlinks_rejected(tmp_path):
    from jiuwenswarm.common.webui_resources import MAX_RESOURCE_SET_BYTES, WebUIResourceLimitError
    service, ops, record, records = _service(tmp_path)
    assets = tmp_path / "assets"
    assets.mkdir()
    outside = tmp_path / "outside.js"
    outside.write_bytes(b"secret")
    try:
        # Dynamic generated directory total > 4 MiB still fails with structured limit error.
        with pytest.raises(WebUIResourceLimitError) as exc_dir:
            await _publish(service, ops, {f"{i}.js": b"x" * MAX_RESOURCE_BYTES for i in range(5)})
        assert exc_dir.value.scope == "resource_directory"
        assert exc_dir.value.limit_bytes == MAX_RESOURCE_SET_BYTES
        assert service._sets == {}

        # Out-of-bounds paths rejected.
        for bad_path in ("../outside.js", "/etc/passwd", "sub/../outside.js", "notes.txt"):
            with pytest.raises(ValueError, match="Invalid WebUI resource path"):
                await service.asset_url(ops, bad_path)

        # Symlink inside static assets/ rejected.
        try:
            (assets / "link.js").symlink_to(outside)
        except OSError as error:
            if getattr(error, "winerror", None) == 1314:
                pytest.skip("Windows test account cannot create symbolic links")
            raise
        with pytest.raises(ValueError, match="symlinks"):
            await service.asset_url(ops, "link.js")
    finally:
        await service.shutdown()


@pytest.mark.asyncio
async def test_concurrent_large_static_reads_respect_memory_budget(tmp_path, monkeypatch):
    from jiuwenswarm.common.webui_resources import MAX_STATIC_RESOURCE_BYTES_ENV
    monkeypatch.delenv(MAX_STATIC_RESOURCE_BYTES_ENV, raising=False)
    record = SimpleNamespace(package_id="pkg.demo", root=tmp_path, version="1.0.0", generation=1)
    records = [record]
    budget = 5 * 1024 * 1024
    service = WebUIResourceService(
        WebUICatalogService(lambda: records),
        max_concurrent_read_bytes=budget,
    )
    ops = SimpleNamespace(
        package_metadata=PackageMetadata("pkg.demo", "1.0.0", tmp_path),
        session_context=SessionContext("s1", metadata={"user_id": "u1"}),
    )
    assets = tmp_path / "assets"
    assets.mkdir()
    size = 4 * 1024 * 1024
    payload = b"//" + b"m" * (size - 2)
    (assets / "molstar.js").write_bytes(payload)
    try:
        url = await service.asset_url(ops, "molstar.js")
        resource_id, path, route = _parts(url)
        results = await asyncio.gather(
            *(service.read_with_meta(resource_id, path, route=route) for _ in range(4))
        )
        assert all(len(data) == size and is_static for data, _, is_static in results)
        assert service._read_budget.peak_in_flight <= budget
    finally:
        await service.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel_count", [2, 3])
async def test_read_budget_is_released_when_reader_is_cancelled_repeatedly(cancel_count):
    from jiuwenswarm.extensions_v2.webui.resources import _ReadMemoryBudget

    budget = _ReadMemoryBudget(max_bytes=1024)
    entered = asyncio.Event()
    hold = asyncio.Event()

    async def reader():
        async with budget.reserve(512):
            entered.set()
            await hold.wait()

    task = asyncio.create_task(reader())
    await entered.wait()
    assert budget._in_flight == 512

    # Hold the budget lock so the cancelled reader's release has to wait for it.
    await budget._condition.acquire()
    try:
        task.cancel("cancel-1")
        for _ in range(5):
            await asyncio.sleep(0)
        assert not task.done()
        # Cancel again while the release is blocked on the lock.
        await _cancel_repeatedly(task, cancel_count - 1)
        assert not task.done()
    finally:
        budget._condition.release()
    with pytest.raises(asyncio.CancelledError):
        await task
    for _ in range(5):
        await asyncio.sleep(0)
    assert budget._in_flight == 0

    # A later read that needs the whole budget must not wait forever.
    async def full_read():
        async with budget.reserve(1024):
            return budget._in_flight

    assert await asyncio.wait_for(full_read(), timeout=1) == 1024
    assert budget._in_flight == 0


def test_resource_limit_error_exposes_i18n_detail_key_and_params():
    from jiuwenswarm.common.webui_resources import WebUIResourceLimitError

    static = WebUIResourceLimitError(
        relative_path="huge.js", actual_bytes=5 * 1024 * 1024 + 1, limit_bytes=5 * 1024 * 1024, scope="static_asset",
    )
    assert static.detail_key == "webui.resourceLimitExceeded"
    assert static.detail_params() == {
        "path": "huge.js",
        "actual_bytes": 5 * 1024 * 1024 + 1,
        "limit_bytes": 5 * 1024 * 1024,
        "limit": "5 MiB",
        "scope": "static_asset",
    }
    unnamed = WebUIResourceLimitError(relative_path="", actual_bytes=2, limit_bytes=1)
    assert unnamed.detail_key == "webui.resourceLimitExceededUnnamed"
    directory = WebUIResourceLimitError(
        relative_path="", actual_bytes=5, limit_bytes=4, scope="resource_directory",
    )
    assert directory.detail_key == "webui.resourceDirectoryLimitExceeded"
    assert directory.detail_params()["scope"] == "resource_directory"
    # user_message() stays available as the fallback text.
    assert "huge.js" in static.user_message()


@pytest.mark.asyncio
async def test_adapter_returns_static_asset_flag_and_resource_too_large_error(tmp_path, monkeypatch):
    from jiuwenswarm.common.webui_resources import MAX_STATIC_RESOURCE_BYTES, MAX_STATIC_RESOURCE_BYTES_ENV
    from jiuwenswarm.extensions_v2 import assembly
    monkeypatch.delenv(MAX_STATIC_RESOURCE_BYTES_ENV, raising=False)
    service, ops, record, records = _service(tmp_path)
    monkeypatch.setattr(assembly, "get_webui_runtime", lambda: SimpleNamespace(resources=service))
    adapter = WebUIDispatchAdapter()
    assets = tmp_path / "assets"
    assets.mkdir()
    script = assets / "molstar.js"
    script.write_bytes(b"x" * 3_962_863)
    try:
        url = await service.asset_url(ops, "molstar.js")
        resource_id, path, _ = _parts(url)
        ok_resp = await adapter.handle(AgentRequest(
            "read-1", channel_id="web", req_method=ReqMethod.WEBUI_RESOURCE_READ,
            user_id="u1", session_id="s1",
            params={"resource_id": resource_id, "path": path, "connection_id": ""},
        ))
        assert ok_resp.ok is True
        assert ok_resp.payload["static_asset"] is True
        assert ok_resp.payload["media_type"] == "text/javascript; charset=utf-8"

        # If the asset grows past the limit before read, adapter returns RESOURCE_TOO_LARGE safely.
        script.write_bytes(b"x" * (MAX_STATIC_RESOURCE_BYTES + 1))
        err_resp = await adapter.handle(AgentRequest(
            "read-2", channel_id="web", req_method=ReqMethod.WEBUI_RESOURCE_READ,
            user_id="u1", session_id="s1",
            params={"resource_id": resource_id, "path": path, "connection_id": ""},
        ))
        assert err_resp.ok is False
        assert err_resp.payload["code"] == "RESOURCE_TOO_LARGE"
        assert "molstar.js" in err_resp.payload["error"]
        assert str(tmp_path) not in err_resp.payload["error"]
        assert resource_id not in err_resp.payload["error"]
        assert err_resp.payload["detail_key"] == "webui.resourceLimitExceeded"
        assert err_resp.payload["detail_params"] == {
            "path": "molstar.js",
            "actual_bytes": MAX_STATIC_RESOURCE_BYTES + 1,
            "limit_bytes": MAX_STATIC_RESOURCE_BYTES,
            "limit": "5 MiB",
            "scope": "static_asset",
        }
    finally:
        await service.shutdown()


@pytest.mark.asyncio
async def test_runtime_emits_user_visible_error_when_handler_hits_resource_limit(tmp_path, monkeypatch):
    from openjiuwen.core.events import Event, ExtensionEventBus, HandlerLevel
    from jiuwenswarm.common.webui_resources import MAX_STATIC_RESOURCE_BYTES, MAX_STATIC_RESOURCE_BYTES_ENV
    from jiuwenswarm.extensions_v2.webui.constants import CODE_RESOURCE_LIMIT_EXCEEDED
    from jiuwenswarm.extensions_v2.webui.models import RenderTarget, UiActionInput
    from jiuwenswarm.extensions_v2.webui.runtime import WebUIRuntime
    from jiuwenswarm.extensions_v2.webui.transport import RenderTransport

    monkeypatch.delenv(MAX_STATIC_RESOURCE_BYTES_ENV, raising=False)
    pushed: list[dict] = []

    class _Push:
        async def send_push(self, msg: dict) -> bool:
            pushed.append(msg)
            return True

    record = SimpleNamespace(package_id="pkg.demo", root=tmp_path, version="1.0.0", generation=1)
    assets = tmp_path / "assets"
    assets.mkdir()
    (assets / "huge.js").write_bytes(b"x" * (MAX_STATIC_RESOURCE_BYTES + 1))

    bus = ExtensionEventBus()
    runtime = WebUIRuntime(
        bus=bus,
        transport=RenderTransport(push=_Push()),
        catalog=WebUICatalogService(lambda: (record,)),
    )
    runtime.register_events()
    await bus.trigger(Event("ops.build", None))

    async def failing_ready(event, ops, next_handler):
        await ops.ui.asset_url("huge.js")
        return await next_handler(event)

    bus.register_event_handler(
        "ui.ready",
        failing_ready,
        {"target.package_id": "pkg.demo"},
        HandlerLevel.USER,
        package_metadata=PackageMetadata("pkg.demo", "1.0.0", tmp_path),
    )

    try:
        action = UiActionInput(
            event_type="ui.ready",
            target=RenderTarget(
                session_id="s1",
                slot_id="conversation.panel.right",
                package_id="pkg.demo",
                instance_key="viewer",
            ),
            payload={},
        )
        await runtime.dispatch(action, user_id="u1", channel_id="web")
        error_frames = [
            msg["payload"] for msg in pushed
            if msg.get("payload", {}).get("event_type") == "webui.render.error"
        ]
        assert len(error_frames) == 1
        frame = error_frames[0]
        assert frame["code"] == CODE_RESOURCE_LIMIT_EXCEEDED
        assert "huge.js" in frame["message"]
        assert str(tmp_path) not in frame["message"]
        assert frame["detail_key"] == "webui.resourceLimitExceeded"
        assert frame["detail_params"]["path"] == "huge.js"
        assert frame["detail_params"]["actual_bytes"] == MAX_STATIC_RESOURCE_BYTES + 1
        assert frame["detail_params"]["limit_bytes"] == MAX_STATIC_RESOURCE_BYTES
        assert frame["detail_params"]["scope"] == "static_asset"
    finally:
        await runtime.resources.shutdown()

def test_inspect_package_static_assets_reports_oversized_files(tmp_path, monkeypatch):
    from jiuwenswarm.common.webui_resources import (
        MAX_STATIC_RESOURCE_BYTES,
        MAX_STATIC_RESOURCE_BYTES_ENV,
        inspect_package_static_assets,
    )
    monkeypatch.delenv(MAX_STATIC_RESOURCE_BYTES_ENV, raising=False)
    assets = tmp_path / "assets"
    assets.mkdir()
    (assets / "ok-molstar.js").write_bytes(b"x" * 3_962_863)
    (assets / "too-big.js").write_bytes(b"x" * (MAX_STATIC_RESOURCE_BYTES + 1))
    (assets / "too-big.html").write_bytes(b"x" * (MAX_RESOURCE_BYTES + 1))

    diagnostics = inspect_package_static_assets(tmp_path)
    by_path = {item.relative_path: item for item in diagnostics}
    assert set(by_path) == {"too-big.js", "too-big.html"}
    assert by_path["too-big.js"].actual_bytes == MAX_STATIC_RESOURCE_BYTES + 1
    assert by_path["too-big.js"].limit_bytes == MAX_STATIC_RESOURCE_BYTES
    assert "too-big.js" in by_path["too-big.js"].message
    assert "Split" in by_path["too-big.js"].suggestion
    assert by_path["too-big.html"].limit_bytes == MAX_RESOURCE_BYTES
