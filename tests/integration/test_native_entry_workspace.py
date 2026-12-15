# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Install an independent entry ZIP and exercise the production SPA, HTTP handler and native tunnel."""

from __future__ import annotations

import asyncio
import json
import os
from contextlib import ExitStack
from functools import partial
from http import HTTPStatus
from http.server import ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from zipfile import ZipFile

import pytest
from playwright.async_api import async_playwright, expect
from websockets.sync.server import serve

from jiuwenswarm.channels.web import app_web
from jiuwenswarm.extensions_v2.management import containers
from jiuwenswarm.extensions_v2.management.registry import ExtensionManager
from jiuwenswarm.extensions_v2.management.webui_package_manager import WebUIPackageManager
from jiuwenswarm.server.runtime.marketplace.extension_install_state import ExtensionInstallState


PLUGIN = """
const config = CONFIG;
const button = (value, action) => ({component:'Button', props:{value:{en:value,zh:value}},
  events:{'ui.click':{id:action}}});
export function register(r) {
  let round = 0;
  const enter = async (ops) => {
    const account = await ops.localStorage.get('identity') ?? 'A';
    await ops.entry.configureServices({accountId:account, local:{auth:{account}},
      remote:[{id:config.id,host:'127.0.0.1',accountId:account,auth:{account,token:'old'}}],
      visible:['local',config.id],defaultConnection:config.defaultService});
    await ops.entry.close();
  };
  r.entry('login',{});
  r.registerEventHandler('ui.ready',async (_,ops)=>{
    round++;
    if (config.tryAgain && !(await ops.localStorage.get('attempted'))) {
      await ops.localStorage.set('attempted', true);
      throw Error('test-only first frame failure');
    }
    if (round === 1) return enter(ops);
    return ops.ui.render({root:button('Entry '+round, 'login')});
  },{viewId:'login'});
  r.registerEventHandler('ui.click',(_,ops)=>enter(ops),{actionId:'login'});
  r.registerEventHandler('ui.ready',(_,ops)=>ops.ui.render({root:button('Return to entry','return')}),
    {viewId:'control'});
  r.registerEventHandler('ui.click',(_,ops)=>ops.entry.resetConfigureServices(),{actionId:'return'});
  r.registerEventHandler('extension.message', async ({input}, ops)=>{
    console.info('plugin-evidence '+JSON.stringify(input));
    if (config.immediate && input.payload.source === 'host.connection') await ops.entry.resetConfigureServices();
    return null;
  },{sourcePackageId:'workswarm.builtin',name:'webui.service.failed'});
  r.registerEventHandler('extension.message',async ({input},ops)=>{
    console.info('plugin-evidence '+JSON.stringify(input));
    const account = await ops.localStorage.get('identity') ?? 'A';
    await ops.entry.updateServiceAuth(input.payload.serviceId,{account,token:'new'});
    return null;
  },{sourcePackageId:'workswarm.builtin',name:'webui.service.authRejected'});
}
"""


def _start(stack, server, stop):
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    stack.callback(thread.join, 4)
    stack.callback(stop)


def _plugin_zip(root, config, port, mapped):
    account = {"phase": "ws", "in": "header", "auth": "account", "name": "X-Account"}
    remote = {"transport": "ws", "port": port, "requestBindings": [
        account, {"phase": "ws", "in": "header", "auth": "token", "name": "X-Test-Token"},
    ]}
    if mapped:
        remote["errorMappings"] = [{"source": "ws.handshake", "code": 403, "to": "authRejected"}]
    manifest = {
        "schemaVersion": 1, "package_type": "extension",
        "package": {"id": "acceptance.workspace", "domain": "webui", "version": "1.0.0"},
        "frontend": {"entry": "assets/entry.js", "entryGate": "login", "nativeServices": {
            "local": {"transport": "local", "requestBindings": [account]}, config["id"]: remote,
        }},
        "ui": {"apiVersion": 1, "items": [{"id": "control", "type": "web.slot.contribution",
               "scope": config["scope"], "slot": config["slot"], "renderer": {"kind": "webui-tree"}}]},
    }
    archive = root / "acceptance.workspace.zip"
    with ZipFile(archive, "w") as zip_file:
        zip_file.writestr("manifest.json", json.dumps(manifest))
        zip_file.writestr("assets/entry.js", PLUGIN.replace("CONFIG", json.dumps(config), 1))
    return archive


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["mapped", "unmapped", "reset-now", "reset-later", "history-owner", "retry"])
async def test_installed_entry_controls_recovery(tmp_path, monkeypatch, case):
    dist = Path(os.environ.get("WEBUI_FRONTEND_DIST", Path(__file__).resolve().parents[2] / "jiuwenswarm/channels/web/frontend/dist"))
    assert (dist / "index.html").is_file()
    root = tmp_path / "workspace"
    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(root))
    monkeypatch.setenv("EXTENSION_INSTALL_DIR", str(tmp_path / "store"))
    manager = ExtensionManager(tmp_path / "store", report_path=tmp_path / "report.yaml")
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    monkeypatch.setattr(containers, "_webui_publisher", lambda: WebUIPackageManager(root))
    work = "rnd-lab" if case in ("mapped", "reset-now") else "work"
    remote_default = case in ("mapped", "history-owner", "reset-now")
    config = {"id": work, "defaultService": work if remote_default else "local", "immediate": case == "reset-now",
              "tryAgain": case == "retry", "slot": "conversation.input.below" if remote_default else "application.sidebar.footer",
              "scope": "draft" if remote_default else "application"}
    frames, handshakes, plugin, registrations = [], [], [], []
    refused = case in ("mapped", "unmapped")
    def handshake(connection, request):
        if request.headers.get("Upgrade", "").lower() != "websocket":
            return connection.respond(HTTPStatus.OK, "{}")
        token = request.headers.get("X-Test-Token")
        handshakes.append(token)
        if refused and token == "old":
            return connection.respond(HTTPStatus.FORBIDDEN, "test origin refused the credential")
        return None

    def swarm(ws):
        account = ws.request.headers.get("X-Account")
        ws.send(json.dumps({"type": "event", "event": "connection.ack", "payload": {"agent_ready": True}}))
        for raw in ws:
            frame = json.loads(raw)
            method, rid, params = frame.get("method"), frame.get("id"), frame.get("params", {})
            if not method:
                continue
            frames.append((account, method, params.get("session_id")))
            result = {}
            if method == "config.get":
                result = {"setup_guide_enabled": False}
            elif method == "models.list":
                result = {"models": [], "model_groups": [], "active_model": None}
            elif method == "session.get_metadata":
                result = {"session_id": params.get("session_id"), "mode": "agent", "work_mode": "work"}
            ws.send(json.dumps({"type": "res", "id": rid, "ok": True, "payload": result}))
            if method == "history.get":
                ws.send(json.dumps({"type": "event", "event": "history.message", "payload": {
                    "session_id": params["session_id"], "request_id": rid, "status": "done", "has_more": False}}))

    try:
        with ExitStack() as stack:
            upstream = stack.enter_context(serve(swarm, "127.0.0.1", 0, process_request=handshake))
            _start(stack, upstream, upstream.shutdown)
            port = upstream.socket.getsockname()[1]
            archive = _plugin_zip(tmp_path, config, port, case == "mapped")
            outcome, = await containers.install_sources(manager, store, [archive], origin="user")
            assert not outcome.error and outcome.overall_status == "enabled", outcome

            class Handler(app_web._SpaStaticHandler):
                ws_target = f"ws://127.0.0.1:{port}/ws"
                api_target = f"http://127.0.0.1:{port}"
                project_root = root
                workspace_root = root / "agent"

                def log_message(self, *args):
                    pass

            web = stack.enter_context(ThreadingHTTPServer(("127.0.0.1", 0), partial(Handler, directory=str(dist))))
            _start(stack, web, web.shutdown)
            base = f"http://127.0.0.1:{web.server_port}"
            async with async_playwright() as playwright:
                browser = await playwright.chromium.launch(executable_path=os.getenv("CHROMIUM_EXECUTABLE_PATH"))
                try:
                    context = await browser.new_context()
                    page = await context.new_page()
                    page.on("console", lambda msg: plugin.append(json.loads(msg.text[16:]))
                            if msg.text.startswith("plugin-evidence ") else None)
                    async def register(route):
                        response = await route.fetch()
                        body = await response.json()
                        target = route.request.post_data_json["serviceId"]
                        if target == work and case.startswith("reset-") and work not in registrations:
                            deleted = await context.request.delete(route.request.url + "/" + body["connectionId"])
                            assert deleted.ok
                        registrations.append(target)
                        await route.fulfill(response=response)
                    await context.route("**/ws/webui-service/connections", register)
                    await page.goto(base + "/")
                    if case == "retry":
                        await expect(page.get_by_test_id("web-extensions-entry-warning")).to_be_visible()
                        await expect(page.get_by_test_id("chat-panel")).to_be_visible()
                        assert not registrations
                        await page.reload()
                    control = page.get_by_role("button", name="Return to entry")
                    next_entry = page.get_by_role("button", name="Entry 2")
                    if case != "reset-now":
                        await expect(control).to_be_visible(timeout=15000)
                        await expect(page).to_have_url(base + ("/chat/new/" + work if remote_default else "/chat/new"))
                    if case in ("mapped", "unmapped", "reset-now", "reset-later"):
                        async with asyncio.timeout(10):
                            while not plugin:
                                await asyncio.sleep(0.05)
                        failure = plugin[0]["payload"]
                        if refused:
                            assert failure == {"serviceId": work, "origin": "upstream", "source": "ws.handshake",
                                               "rawCode": 403, **({"mappedCode": "authRejected"} if case == "mapped" else {})}
                            if case == "mapped":
                                async with asyncio.timeout(8):
                                    while "new" not in handshakes:
                                        await asyncio.sleep(0.05)
                            assert sum(event["name"] == "webui.service.authRejected" for event in plugin) == int(case == "mapped")
                        else:
                            assert failure == {"serviceId": work, "origin": "host", "source": "host.connection",
                                               "rawCode": "NATIVE_SERVICE_CONNECTION_UNKNOWN"}
                    if case == "history-owner":
                        key = "web_abcd_123456789012"
                        detail = base + "/chat/" + work + "%3A" + key
                        await page.goto(detail)
                        await page.wait_for_function("JSON.parse(history.state?.nativeWorkspace ?? '[]')[1] === 'A'")
                        async with asyncio.timeout(10):
                            while ("A", "history.get", key) not in frames:
                                await asyncio.sleep(0.05)
                        await page.reload()
                        await page.wait_for_function("JSON.parse(history.state?.nativeWorkspace ?? '[]')[1] === 'A'")
                        await expect(page).to_have_url(detail)
                        async with asyncio.timeout(10):
                            while frames.count(("A", "history.get", key)) < 2:
                                await asyncio.sleep(0.05)
                        other = "web_abcd_123456789013"
                        await page.goto(base + "/chat/" + work + "%3A" + other)
                        async with asyncio.timeout(10):
                            while ("A", "history.get", other) not in frames:
                                await asyncio.sleep(0.05)
                        await page.evaluate("""() => localStorage.setItem('jiuwenswarm.webui.local_storage.v1:'+JSON.stringify(
                          ['acceptance.workspace','identity']), JSON.stringify('B'))""")
                        await page.reload()
                        await expect(page).to_have_url(base + "/chat/new/" + work)
                        assert ("B", "history.get", other) not in frames
                        await page.go_back()
                        await expect(page).to_have_url(base + "/chat/new/" + work)
                        assert ("B", "history.get", key) not in frames
                        fresh = await context.new_page()
                        await fresh.goto(detail)
                        await fresh.wait_for_function("JSON.parse(history.state?.nativeWorkspace ?? '[]')[1] === 'B'")
                        await expect(fresh).to_have_url(detail)
                        async with asyncio.timeout(10):
                            while ("B", "history.get", key) not in frames:
                                await asyncio.sleep(0.05)
                    else:
                        if case != "reset-now":
                            await control.click()
                        await expect(next_entry).to_be_visible(timeout=10000)
                        assert registrations.count(work) == 1
                        if case.startswith("reset-"):
                            await next_entry.click()
                            await expect(control).to_be_visible()
                            assert registrations.count(work) == 2
                    print(json.dumps({"case": case, "default": config["defaultService"], "slot": config["slot"],
                                      "registrations": registrations, "plugin": plugin, "handshakes": handshakes,
                                      "history": [list(f) for f in frames if f[1] == "history.get"]}, ensure_ascii=False))
                finally:
                    await browser.close()
    finally:
        await manager.shutdown()


SWITCH_PLUGIN = """
// A draft view names the source of the draft and starts the draft on the other one.
export function register(r) {
  const view = (services) => ({ component: 'Box', props: { direction: 'row', gap: 4 }, children: [
    { component: 'Text', props: { value: 'source:' + services.current + ':' + services.visible.join(',') } },
    { component: 'Button', props: { value: 'Start on ' + (services.current === 'local' ? 'work' : 'local') },
      events: { 'ui.click': { id: 'switch' } } },
  ] });
  r.entry('login', {});
  r.registerEventHandler('ui.ready', async (_, ops) => {
    await ops.entry.configureServices({ accountId: 'A', remote: [{
      id: 'work', host: '127.0.0.1', accountId: 'A', auth: { account: 'A' } }],
      visible: ['local', 'work'], defaultConnection: 'local' });
    await ops.entry.close();
  }, { viewId: 'login' });
  r.registerEventHandler('ui.ready', (_, ops) => ops.ui.render({ root: view(ops.conversation.services()) }),
    { viewId: 'switcher' });
  r.registerEventHandler('ui.click', (_, ops) => {
    const { current } = ops.conversation.services();
    return ops.conversation.setService(current === 'local' ? 'work' : 'local');
  }, { actionId: 'switch' });
}
"""


def _switch_plugin_zip(root: Path, port: int, slot: str) -> Path:
    manifest = {
        "schemaVersion": 1, "package_type": "extension",
        "package": {"id": "acceptance.switch", "domain": "webui", "version": "1.0.0"},
        "frontend": {"entry": "assets/entry.js", "entryGate": "login", "nativeServices": {
            "local": {"transport": "local"},
            "work": {"transport": "ws", "port": port, "requestBindings": [
                {"phase": "ws", "in": "header", "auth": "account", "name": "X-Account"}]},
        }},
        "ui": {"apiVersion": 1, "items": [{"id": "switcher", "type": "web.slot.contribution",
               "scope": "draft", "slot": slot, "renderer": {"kind": "webui-tree"}}]},
    }
    archive = root / "acceptance.switch.zip"
    with ZipFile(archive, "w") as zip_file:
        zip_file.writestr("manifest.json", json.dumps(manifest))
        zip_file.writestr("assets/entry.js", SWITCH_PLUGIN)
    return archive


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.parametrize("slot", ["conversation.input.footer.actions", "conversation.input.below"])
async def test_draft_view_switches_the_source_of_a_new_conversation(tmp_path, monkeypatch, slot):
    """A control from either draft slot moves the draft, and its first request follows."""
    dist = Path(os.environ.get("WEBUI_FRONTEND_DIST", Path(__file__).resolve().parents[2] / "jiuwenswarm/channels/web/frontend/dist"))
    assert (dist / "index.html").is_file()
    root = tmp_path / "workspace"
    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(root))
    monkeypatch.setenv("EXTENSION_INSTALL_DIR", str(tmp_path / "store"))
    manager = ExtensionManager(tmp_path / "store", report_path=tmp_path / "report.yaml")
    store = ExtensionInstallState.for_install_dir(manager.install_dir)
    monkeypatch.setattr(containers, "_webui_publisher", lambda: WebUIPackageManager(root))
    frames, sends = [], []

    def plain_http(connection, request):
        # The web server also forwards ordinary API requests here; they are not part of this test.
        if request.headers.get("Upgrade", "").lower() != "websocket":
            return connection.respond(HTTPStatus.OK, "{}")
        return None

    def swarm(ws):
        # Requests of the registered `work` connection carry the bound account; local ones carry none.
        account = ws.request.headers.get("X-Account")
        ws.send(json.dumps({"type": "event", "event": "connection.ack", "payload": {"agent_ready": True}}))
        for raw in ws:
            frame = json.loads(raw)
            method, rid, params = frame.get("method"), frame.get("id"), frame.get("params", {})
            if not method:
                continue
            frames.append((account, method, params.get("session_id")))
            if method in ("session.create", "chat.send"):
                sends.append((account, params))
            result = {}
            if method == "config.get":
                result = {"setup_guide_enabled": False}
            elif method == "models.list":
                result = {"models": [], "model_groups": [], "active_model": None}
                if account:
                    # The appliance offers a model of its own, so a draft on it can send.
                    result = {"models": [{"model_name": "appliance-model", "model_id": "appliance-model", "is_default": True}],
                              "model_groups": [], "active_model": "appliance-model"}
            elif method == "session.get_metadata":
                result = {"session_id": params.get("session_id"), "mode": "agent", "work_mode": "work"}
            ws.send(json.dumps({"type": "res", "id": rid, "ok": True, "payload": result}))
            if method == "history.get":
                ws.send(json.dumps({"type": "event", "event": "history.message", "payload": {
                    "session_id": params["session_id"], "request_id": rid, "status": "done", "has_more": False}}))

    try:
        with ExitStack() as stack:
            upstream = stack.enter_context(serve(swarm, "127.0.0.1", 0, process_request=plain_http))
            _start(stack, upstream, upstream.shutdown)
            port = upstream.socket.getsockname()[1]
            archive = _switch_plugin_zip(tmp_path, port, slot)
            outcome, = await containers.install_sources(manager, store, [archive], origin="user")
            assert not outcome.error and outcome.overall_status == "enabled", outcome

            class Handler(app_web._SpaStaticHandler):
                ws_target = f"ws://127.0.0.1:{port}/ws"
                api_target = f"http://127.0.0.1:{port}"
                project_root = root
                workspace_root = root / "agent"

                def log_message(self, *args):
                    pass

            web = stack.enter_context(ThreadingHTTPServer(("127.0.0.1", 0), partial(Handler, directory=str(dist))))
            _start(stack, web, web.shutdown)
            base = f"http://127.0.0.1:{web.server_port}"

            async def reached(frame, timeout=15):
                async with asyncio.timeout(timeout):
                    while frame not in frames:
                        await asyncio.sleep(0.05)

            async with async_playwright() as playwright:
                browser = await playwright.chromium.launch(executable_path=os.getenv("CHROMIUM_EXECUTABLE_PATH"))
                try:
                    page = await browser.new_page()
                    await page.goto(base + "/")
                    local_source = page.get_by_text("source:local:local,work", exact=True)
                    work_source = page.get_by_text("source:work:local,work", exact=True)
                    await expect(local_source).to_be_visible(timeout=15000)
                    if slot == "conversation.input.footer.actions":
                        await expect(page.get_by_test_id("chat-panel-work-context-actions")).to_contain_text(
                            "source:local:local,work")
                    await expect(page).to_have_url(base + "/chat/new")
                    assert await page.get_by_test_id("chat-panel-native-service").count() == 0

                    await page.get_by_role("button", name="Start on work").click()
                    await expect(page).to_have_url(base + "/chat/new/work")
                    await expect(work_source).to_be_visible()
                    # The host asks the appliance for the catalog of the draft now on it.
                    await reached(("A", "models.list", None))

                    await page.get_by_test_id("chat-panel-input").type("hello appliance")
                    await page.get_by_test_id("chat-panel-input-send").click()
                    # The conversation starts on the appliance, with the text typed after the switch.
                    await reached(("A", "session.create", None))
                    assert (None, "session.create", None) not in frames
                    assert "hello appliance" in json.dumps([params for account, params in sends if account == "A"])
                    # Requests of this draft reach the appliance under its raw draft id.
                    assert ("A", "topic_starters.get", "new") in frames

                    # A refresh keeps the chosen source, read back from the draft's address.
                    await page.reload()
                    await expect(page).to_have_url(base + "/chat/new/work")
                    await expect(work_source).to_be_visible(timeout=15000)

                    await page.get_by_role("button", name="Start on local").click()
                    await expect(page).to_have_url(base + "/chat/new")
                    await expect(local_source).to_be_visible()
                    print(json.dumps({"frames": [list(f) for f in frames
                                                  if f[1] in ("session.create", "chat.send", "models.list", "topic_starters.get")]}))
                finally:
                    await browser.close()
    finally:
        await manager.shutdown()
