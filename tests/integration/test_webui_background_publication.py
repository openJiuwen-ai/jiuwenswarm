# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Read committed publications at real Web client page boundaries in Chromium.

Build the frontend first or point WEBUI_FRONTEND_DIST at its build directory.
Only the network transports and unrelated RPC responses are substituted.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
from pathlib import Path
from urllib.parse import urlsplit
from zipfile import ZipFile

import pytest
from openjiuwen.core.events import ExtensionEventBus
from playwright.async_api import async_playwright, expect

from jiuwenswarm.extensions_v2.management.webui_package_manager import WebUIPackageManager
from jiuwenswarm.channels.web.app_web import _inject_user_web_runtime_config
from jiuwenswarm.channels.web.webui_startup import inject_webui_startup, published_resource, read_webui_startup
from jiuwenswarm.extensions_v2.management import containers
from jiuwenswarm.extensions_v2.management.registry import ExtensionManager
from jiuwenswarm.server.runtime.marketplace.extension_install_state import ExtensionInstallState


@pytest.fixture(autouse=True)
def use_managed_install_store(tmp_path, monkeypatch):
    monkeypatch.setenv("EXTENSION_INSTALL_DIR", str(tmp_path / "store"))


def _package(root: Path, name: str, label: str = "", dependency: str = "", version: str = "1.0.0") -> Path:
    source = root / name / version
    (source / "assets").mkdir(parents=True)
    manifest = {
        "schemaVersion": 1, "package_type": "extension",
        "package": {"id": name, "domain": "webui", "version": version},
        "frontend": {"entry": "assets/index.js"},
    }
    entry = "export function register() {}"
    if label:
        manifest["ui"] = {"apiVersion": 1, "items": [{
            "id": "label", "type": "web.slot.contribution", "scope": "application",
            "slot": "application.sidebar.footer", "renderer": {"kind": "webui-tree"},
        }]}
        entry = """export function register(registrar) {
            registrar.registerEventHandler('ui.ready', (_, ops) => ops.ui.render({
                root: {component: 'Text', props: {value: LABEL}}
            }), {viewId: 'label'});
        }""".replace("LABEL", json.dumps({"zh": label, "en": label}))
    if dependency:
        manifest["requires"] = {"packages": [{"id": dependency, "version": "==1.0.0"}]}
    (source / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    (source / "assets/index.js").write_text(entry, encoding="utf-8")
    return source


async def _open_page(
    browser, workspace: Path, *, unavailable_indexes: set[str] | None = None,
    allow_index_response: asyncio.Event | None = None, rpc=None, path="/chat/new",
    messages: list[str] | None = None, socket_requests: list[str] | None = None,
):
    default_dist = Path(__file__).resolve().parents[2] / "jiuwenswarm/channels/web/frontend/dist"
    dist = Path(os.environ.get("WEBUI_FRONTEND_DIST", default_dist))
    index = _inject_user_web_runtime_config((dist / "index.html").read_text(encoding="utf-8"))
    current_reads = []

    def connect(socket):

        def reply(raw):
            request = json.loads(raw)
            if socket_requests is not None:
                socket_requests.append(request["method"])
            payload = {"setup_guide_enabled": False} if request["method"] == "config.get" else {}
            socket.send(json.dumps({"type": "res", "id": request["id"], "ok": True, "payload": payload}))

        async def call_rpc(raw):
            await rpc(socket, json.loads(raw))

        socket.on_message(reply if rpc is None else call_rpc)

    async def serve(route):
        path = urlsplit(route.request.url).path
        if allow_index_response is not None and path.startswith("/webui/releases/") and path.endswith("/index.json"):
            await allow_index_response.wait()
        if unavailable_indexes is not None and path in unavailable_indexes:
            await route.fulfill(status=503)
        elif path.startswith("/webui/releases/"):
            resource = published_resource(workspace, path)
            if resource is None:
                await route.fulfill(status=404)
            else:
                asset, mime = resource
                await route.fulfill(body=asset, content_type=mime)
        elif route.request.is_navigation_request():
            await route.fulfill(content_type="text/html", body=inject_webui_startup(index, workspace))
        elif path == "/webui/current.json":
            current_reads.append(path)
            await route.fulfill(json=read_webui_startup(workspace))
        elif (dist / path.lstrip("/")).is_file():
            await route.fulfill(path=dist / path.lstrip("/"))
        else:
            await route.fulfill(json={})

    page = await browser.new_page(viewport={"width": 1440, "height": 1000})
    if messages is not None:
        page.on("console", lambda message: messages.append(message.text))
    await page.route("**/*", serve)
    await page.route_web_socket("**/*", connect)
    await page.goto(f"http://localhost{path}")
    return page, current_reads



@pytest.mark.integration
@pytest.mark.asyncio
async def test_browser_button_opens_its_panel_only_with_a_current_accepted_receipt(tmp_path, monkeypatch):
    workspace = tmp_path / "workspace"
    manager = ExtensionManager(tmp_path / "store", report_path=tmp_path / "report.yaml")
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    monkeypatch.setattr(containers, "_webui_publisher", lambda: WebUIPackageManager(workspace))
    root = _package(tmp_path, "test.panel-navigation")
    manifest_file = root / "manifest.json"
    manifest = json.loads(manifest_file.read_bytes())
    manifest["ui"] = {"apiVersion": 1, "items": [
        {"type": "web.slot.contribution", "id": view_id, "slot": slot, "scope": scope,
         "renderer": {"kind": "webui-tree"}}
        for view_id, slot, scope in (
            ("source", "conversation.input.above", "session"),
            ("footer", "application.sidebar.footer", "application"),
            ("details", "conversation.panel.right", "session"),
            ("summary", "conversation.panel.right", "session"),
        )
    ]}
    manifest_file.write_text(json.dumps(manifest), encoding="utf-8")
    (root / "assets/index.js").write_text("""export function register(r) {
      const button = (value, panel, id) => ({component:'Button', props:{value,openPanel:panel},events:{'ui.click':{id}}});
      const node = (component, props, children) => ({component, props, ...(children ? {children} : {})});
      r.registerEventHandler('ui.ready', (_, ops) => ops.ui.render({root:node('Box', {}, [
        button('Replace before receipt','details','stale'), button('Reject receipt','details','reject'),
      ])}), {viewId:'source'});
      r.registerEventHandler('ui.ready', (_, ops) => ops.ui.render({root:button('Open from footer','summary','open')}), {viewId:'footer'});
      let panelRevision = 0;
      const draw = (ops, title, content) => ops.ui.render({root:node('Panel', {title}, [
        node('Text', {value:content}), button('Refresh panel', 'missing', 'refresh'),
      ])});
      r.registerEventHandler('ui.ready', (_, ops) => draw(ops, 'Details tab', 'Details body'), {viewId:'details'});
      r.registerEventHandler('ui.ready', (_, ops) => draw(ops, 'Summary tab', 'Summary body'), {viewId:'summary'});
      r.registerEventHandler('ui.click', (_, ops) => ops.ui.render({root:node('Box', {}, [
        button('Replaced before receipt','details','open'), button('Refresh source','missing','refresh-source'),
      ])}), {actionId:'stale'});
      r.registerEventHandler('ui.click', () => undefined, {actionId:'open'});
      r.registerEventHandler('ui.click', () => { throw new Error('Rejected by the plugin'); }, {actionId:'reject'});
      r.registerEventHandler('ui.click', (_, ops) => ops.ui.render({root:node('Text', {value:'Source refreshed'})}), {actionId:'refresh-source'});
      r.registerEventHandler('ui.click', (_, ops) => draw(ops, 'Details tab', 'Details refreshed ' + ++panelRevision), {actionId:'refresh'});
    }""", encoding="utf-8")

    async def rpc(route, frame):
        method, request_id = frame["method"], frame["id"]
        session_id = frame.get("params", {}).get("session_id")
        payload = {"setup_guide_enabled": False} if method == "config.get" else {}
        if method == "session.get_metadata":
            payload = {"session_id": session_id, "mode": "agent", "work_mode": "work"}
        route.send(json.dumps({"type": "res", "id": request_id, "ok": True, "payload": payload}))
        if method == "history.get":
            route.send(json.dumps({"type": "event", "event": "history.message", "payload": {
                "session_id": session_id, "request_id": request_id, "status": "done", "has_more": False,
            }}))

    try:
        installed, = await containers.install_sources(manager, store, [root], origin="user")
        assert not installed.error and installed.overall_status == "enabled", installed
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(executable_path=os.getenv("CHROMIUM_EXECUTABLE_PATH"))
            try:
                draft, _ = await _open_page(browser, workspace, rpc=rpc)
                await draft.get_by_role("button", name="Open from footer").click()
                assert not await draft.get_by_text("Summary body", exact=True).is_visible()
                await draft.context.close()
                page, _ = await _open_page(browser, workspace, rpc=rpc, path="/chat/web_abcd_123456789012")
                await page.get_by_role("button", name="Reject receipt").click()
                assert not await page.get_by_text("Details body", exact=True).is_visible()
                await page.get_by_role("button", name="Replace before receipt").click()
                after_replace = page.get_by_role("button", name="Replaced before receipt")
                await expect(after_replace).to_be_visible()
                assert not await page.get_by_text("Details body", exact=True).is_visible()
                await after_replace.click()
                await expect(page.get_by_text("Details body", exact=True)).to_be_visible()
                await page.get_by_role("button", name="Refresh source").click()
                await expect(page.get_by_text("Source refreshed", exact=True)).to_be_visible()
                await expect(page.get_by_text("Details body", exact=True)).to_be_visible()
                await page.get_by_role("button", name="Refresh panel").click()
                await expect(page.get_by_text("Details refreshed 1", exact=True)).to_be_visible()
                await page.get_by_role("button", name="Open from footer").click()
                await expect(page.get_by_text("Summary body", exact=True)).to_be_visible()
                assert not await page.get_by_text("Details refreshed 1", exact=True).is_visible()
            finally:
                await browser.close()
    finally:
        await manager.shutdown()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_cold_start_loads_the_101st_published_package(tmp_path, monkeypatch):
    workspace = tmp_path / "workspace"
    manager = ExtensionManager(tmp_path / "store", report_path=tmp_path / "report.yaml")
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    monkeypatch.setattr(containers, "_webui_publisher", lambda: WebUIPackageManager(workspace))

    def source(index):
        label = f"Installed extension {index}"
        root = _package(tmp_path, f"test.publication-{index:03}", label)
        manifest_file = root / "manifest.json"
        manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
        # Keep the last package actionable without exceeding the footer's three visible contributions.
        manifest["ui"]["items"][0]["order"] = 0 if index == 101 else index
        manifest_file.write_text(json.dumps(manifest), encoding="utf-8")
        if index == 101:
            handlers = """
              r.registerEventHandler('ui.ready', (_, ops) => ops.ui.render({root: {
                component:'Button', props:{value:'Run package 101'}, events:{'ui.click':{id:'run'}},
              }}), {viewId:'label'});
              r.registerEventHandler('ui.click', (_, ops) => ops.ui.render({root: {
                component:'Text', props:{value:'Package 101 clicked'},
              }}), {actionId:'run'});"""
        else:
            handlers = """
              r.registerEventHandler('ui.ready', (_, ops) => ops.ui.render({root: {
                component:'Text', props:{value:LABEL},
              }}), {viewId:'label'});""".replace("LABEL", json.dumps(label))
        (root / "assets/index.js").write_text(
            f"export function register(r) {{ {handlers} console.info('registered package {index}'); }}",
            encoding="utf-8",
        )
        return root

    async def install(sources):
        outcomes = await containers.install_sources(manager, store, sources, origin="user")
        assert len(outcomes) == len(sources)
        assert all(not item.error and item.overall_status == "enabled" for item in outcomes)

    try:
        await install([source(index) for index in range(1, 101)])
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(executable_path=os.getenv("CHROMIUM_EXECUTABLE_PATH"))
            try:
                registrations = []
                first, _ = await _open_page(browser, workspace, messages=registrations)
                await expect(first.get_by_test_id("web-extensions-view")).to_have_count(3)
                assert sorted(m for m in registrations if m.startswith("registered package ")) == sorted(
                    f"registered package {i}" for i in range(1, 101)
                )
                await first.context.close()
                await install([source(101)])
                registrations = []
                second, _ = await _open_page(browser, workspace, messages=registrations)
                await expect(second.get_by_test_id("web-extensions-view")).to_have_count(3)
                assert sorted(m for m in registrations if m.startswith("registered package ")) == sorted(
                    f"registered package {i}" for i in range(1, 102)
                )
                await second.get_by_role("button", name="Run package 101").click()
                await expect(second.get_by_text("Package 101 clicked", exact=True)).to_be_visible()
            finally:
                await browser.close()
    finally:
        await manager.shutdown()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_publication_is_read_on_page_entry(tmp_path, monkeypatch):
    workspace = tmp_path / "workspace"
    manager = ExtensionManager(tmp_path / "store", report_path=tmp_path / "report.yaml")
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    publisher = WebUIPackageManager(workspace)
    monkeypatch.setattr(containers, "_webui_publisher", lambda: publisher)

    async def install(source):
        outcome, = await containers.install_sources(manager, store, [source], origin="user")
        assert not outcome.error
        return outcome.overall_status

    await install(_package(tmp_path, "test.existing", "Existing sidebar extension"))
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(executable_path=os.getenv("CHROMIUM_EXECUTABLE_PATH"))
        try:
            page, current_reads = await _open_page(browser, workspace)
            existing = page.get_by_text("Existing sidebar extension", exact=True)
            deferred = page.get_by_text("Deferred sidebar extension", exact=True)
            updated = page.get_by_text("Updated sidebar extension", exact=True)
            await expect(existing).to_be_visible()
            original_index = read_webui_startup(workspace)["indexUrl"]
            document = await page.evaluate_handle("document")
            consumer = _package(tmp_path, "test.consumer", "Deferred sidebar extension", "test.dependency")
            assert await install(consumer) == "pending"
            await install(_package(tmp_path, "test.dependency"))
            async with asyncio.timeout(10):
                while not store.get("test.consumer").active:
                    await asyncio.sleep(0.05)
            await expect(deferred).to_have_count(0)
            await expect(existing).to_be_visible()
            assert not current_reads

            settings = page.locator('[data-testid="session-sidebar-nav-item"][data-variant="settings"]')
            await settings.click()
            await expect(page.get_by_test_id("settings-page")).to_be_visible()
            await expect(deferred).to_be_visible()
            assert len(current_reads) == 1
            assert await page.evaluate("(original) => document === original", document)

            previous_consumer = await deferred.element_handle()
            reloaded = await containers.apply_webui_action(manager, store, "test.dependency", "reload")
            assert reloaded["reports"][0].status == "SUCCESS"
            assert await previous_consumer.evaluate("(element) => element.isConnected")

            await install(_package(tmp_path, "test.existing", "Updated sidebar extension", version="1.0.1"))
            await expect(existing).to_be_visible()
            await expect(updated).to_have_count(0)
            assert published_resource(workspace, original_index) is not None
            await page.evaluate("window.dispatchEvent(new Event('focus'))")
            assert len(current_reads) == 1
            await page.locator('[data-testid="session-sidebar-nav-item"][data-variant="chat"]').click()
            await expect(updated).to_be_visible()
            await expect(existing).to_have_count(0)
            await page.wait_for_function("(element) => !element.isConnected", arg=previous_consumer)
            await expect(deferred).to_be_visible()
            assert len(current_reads) == 2
            assert await page.evaluate("(original) => document === original", document)

            await containers.apply_webui_action(manager, store, "test.consumer", "disable", "1.0.0")
            await expect(deferred).to_be_visible()
            await settings.click()
            await expect(deferred).to_have_count(0)
            assert len(current_reads) == 3
            assert await page.evaluate("(original) => document === original", document)

            await install(_package(tmp_path, "test.reopen", "Reopened sidebar extension"))
            reopened = page.get_by_text("Reopened sidebar extension", exact=True)
            await expect(reopened).to_have_count(0)
            await page.reload()
            await expect(updated).to_be_visible()
            await expect(deferred).to_have_count(0)
            await expect(reopened).to_be_visible()
            assert len(current_reads) == 3
        finally:
            await containers.cancel_retries()
            await browser.close()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_failed_release_read_preserves_workspace_and_retries_on_slot_mount(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    workspace = tmp_path / "workspace"
    manager = ExtensionManager(tmp_path / "store", report_path=tmp_path / "report.yaml")
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    publisher = WebUIPackageManager(workspace)
    monkeypatch.setattr(containers, "_webui_publisher", lambda: publisher)

    async def install(version: str, label: str) -> None:
        source = _package(tmp_path, "test.sidebar", label, version=version)
        outcome, = await containers.install_sources(manager, store, [source], origin="user")
        assert not outcome.error and outcome.overall_status == "enabled"

    await install("1.0.0", "Original sidebar extension")
    unavailable_indexes: set[str] = set()
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(executable_path=os.getenv("CHROMIUM_EXECUTABLE_PATH"))
        try:
            page, _ = await _open_page(browser, workspace, unavailable_indexes=unavailable_indexes)
            original = page.get_by_text("Original sidebar extension", exact=True)
            updated = page.get_by_text("Updated sidebar extension", exact=True)
            await expect(original).to_be_visible()
            settings = page.locator('[data-testid="session-sidebar-nav-item"][data-variant="settings"]')
            chat = page.locator('[data-testid="session-sidebar-nav-item"][data-variant="chat"]')
            await settings.click()
            await expect(page.get_by_test_id("settings-page")).to_be_visible()
            original_element = await original.element_handle()
            await install("2.0.0", "Updated sidebar extension")
            broken = _package(tmp_path, "test.broken", "Broken sidebar extension")
            (broken / "assets" / "index.js").write_text(
                "export function register() { throw new Error('Broken test extension'); }", encoding="utf-8",
            )
            outcome, = await containers.install_sources(manager, store, [broken], origin="user")
            assert outcome.overall_status == "enabled"
            index_url = read_webui_startup(workspace)["indexUrl"]
            unavailable_indexes.add(index_url)

            async with page.expect_response(
                lambda response: urlsplit(response.url).path == index_url and response.status == 503,
            ):
                await chat.click()
            await expect(page.get_by_test_id("chat-panel")).to_be_visible()
            assert await original_element.evaluate("(element) => element.isConnected")
            await expect(updated).to_have_count(0)
            await expect(page.get_by_test_id("web-extensions-startup-error")).to_have_count(0)
            draft = page.get_by_test_id("chat-panel-input")
            await draft.fill("A draft while the extension list is unavailable")
            await expect(draft).to_have_text("A draft while the extension list is unavailable")

            unavailable_indexes.clear()
            await settings.click()
            await expect(page.get_by_test_id("settings-page")).to_be_visible()
            await chat.click()
            await expect(updated).to_be_visible()
            await expect(original).to_have_count(0)
            await expect(page.get_by_text("Broken sidebar extension", exact=True)).to_have_count(0)
            await expect(page.get_by_test_id("web-extensions-registration-warning")).to_have_count(0)

            await settings.click()
            await expect(page.get_by_test_id("settings-page")).to_be_visible()
            for package_id in ("test.sidebar", "test.broken"):
                result = await containers.apply_webui_action(manager, store, package_id, "disable")
                assert result["reports"][0].status == "SUCCESS"
            await chat.click()
            await expect(updated).to_have_count(0)
        finally:
            await browser.close()
            await manager.shutdown()



@pytest.mark.asyncio
async def test_cold_publication_updates_only_changed_packages_on_page_entry(tmp_path, monkeypatch):
    workspace = tmp_path / "workspace"
    install_dir = tmp_path / "store"
    publisher = WebUIPackageManager(workspace)
    monkeypatch.setattr(containers, "_webui_publisher", lambda: publisher)
    provider = _package(install_dir, "test.provider", "Original provider")
    _package(install_dir, "test.child", dependency="test.provider")
    _package(install_dir, "test.leaf", "Dependent view", "test.child")
    for number in range(98):
        _package(install_dir, f"test.other-{number}")

    async def cold_start():
        manager = ExtensionManager(install_dir, report_path=tmp_path / "report.yaml")
        await manager.init(ExtensionEventBus())
        try:
            reports = await manager.load_installed()
            assert len(reports) == 101 and all(report.status == "SUCCESS" for report in reports)
        finally:
            await manager.shutdown()
        index_url = read_webui_startup(workspace)["indexUrl"]
        asset, _ = published_resource(workspace, index_url)
        entries = json.loads(asset)["packages"]
        return index_url, {item["id"]: item["activation"] for item in entries}

    original_index, original = await cold_start()
    affected = {"test.provider", "test.child", "test.leaf"}
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(executable_path=os.getenv("CHROMIUM_EXECUTABLE_PATH"))
        try:
            page, reads = await _open_page(browser, workspace)
            original_label = page.get_by_text("Original provider", exact=True)
            edited_label = page.get_by_text("Edited provider", exact=True)
            await expect(original_label).to_be_visible(timeout=20000)
            await expect(page.get_by_text("Dependent view", exact=True)).to_be_visible()
            document = await page.evaluate_handle("document")

            entry = provider / "assets/index.js"
            entry.write_text(entry.read_text().replace("Original provider", "Edited provider"), encoding="utf-8")
            index_url, edited = await cold_start()
            assert original_index != index_url
            assert {key for key in original if original[key] != edited[key]} == affected
            assert not reads
            await expect(original_label).to_be_visible()

            await page.locator('[data-testid="session-sidebar-nav-item"][data-variant="settings"]').click()
            await expect(edited_label).to_be_visible()
            await expect(original_label).to_have_count(0)
            assert await page.evaluate("(oldDocument) => document === oldDocument", document)

            assert await cold_start() == (index_url, edited)
            manifest = provider / "manifest.json"
            declaration = json.loads(manifest.read_bytes())
            declaration["ui"]["items"][0]["order"] = 7
            manifest.write_text(json.dumps(declaration), encoding="utf-8")
            _, reordered = await cold_start()
            assert {key for key in edited if edited[key] != reordered[key]} == affected
        finally:
            await browser.close()
