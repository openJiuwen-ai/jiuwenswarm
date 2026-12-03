# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Opt-in offline wheel browser test; requires local Chrome and Node, no LLM keys."""

import asyncio
import json
import os
from contextlib import asynccontextmanager

import aiohttp
import psutil
import pytest
from aiohttp import web

from jiuwenswarm.agents.harness.common import session_browser
from jiuwenswarm.common.playwright_mcp_runtime import resolve_playwright_mcp_launch


@asynccontextmanager
async def _cookie_site():
    received = {}

    async def record(request):
        path = request.path
        received[path] = request.cookies.get("chat_login")
        body = f"<title>{path}</title><p>{path}</p>"
        if path == "/attachment":
            body += (
                '<button id="attach" onclick="document.querySelector(\'input\').click()">Attach</button>'
                '<input type="file" hidden onchange="fetch(\'/accepted/\' + this.files[0].name)">'
            )
        response = web.Response(content_type="text/html", text=body)
        if path in ("/login/A", "/login/B"):
            response.set_cookie("chat_login", path[-1], max_age=3600, httponly=True)
        return response

    app = web.Application()
    app.router.add_get("/{tail:.*}", record)
    runner = web.AppRunner(app)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        yield f"http://127.0.0.1:{runner.addresses[0][1]}", received
    finally:
        await runner.cleanup()


async def _debug_url(client, runtime):
    endpoint = runtime.service.mcp_cfg.params["env"]["PLAYWRIGHT_MCP_CDP_ENDPOINT"]
    assert endpoint.startswith("http://127.0.0.1:")
    async with client.get(endpoint + "/json/version") as response:
        response.raise_for_status()
        return (await response.json())["webSocketDebuggerUrl"]


async def _close_test_window(client, ws_url):
    # Browser.close lets Chrome persist the test cookie, just like a user closing the window.
    async with client.ws_connect(ws_url) as ws:
        await ws.send_json({"id": 1, "method": "SystemInfo.getProcessInfo"})
        processes = (await ws.receive_json(timeout=5))["result"]["processInfo"]
        process = psutil.Process(next(p["id"] for p in processes if p["type"] == "browser"))
        await ws.send_json({"id": 2, "method": "Browser.close"})
        await asyncio.to_thread(process.wait, 15)


@pytest.mark.skipif(os.getenv("JIUWENSWARM_TEST_MANAGED_CHROME") != "1", reason="requires real Chrome and Node")
@pytest.mark.asyncio
async def test_parallel_chats_keep_separate_logins_after_close(monkeypatch, tmp_path_factory):
    from openjiuwen.core.runner import Runner
    from openjiuwen.harness.tools.browser_move.playwright_runtime.config import (
        BrowserRunGuardrails, RuntimeSettings, build_playwright_mcp_config,
    )
    from openjiuwen.harness.tools.browser_move.playwright_runtime.runtime import BrowserAgentRuntime

    root = tmp_path_factory.mktemp("chats")
    for name in tuple(os.environ):
        if name.startswith(("BROWSER_", "PLAYWRIGHT_", "JIUWENSWARM_ELECTRON", "JIUWENSWARM_BROWSER_")):
            monkeypatch.delenv(name)
    monkeypatch.setattr(session_browser, "get_workspace_root_dir", lambda: root)
    workspace = root / "original workspace"
    workspace.mkdir()
    allowed = workspace / "receipt.txt"
    denied = root / "outside.txt"
    for attachment in (allowed, denied):
        attachment.write_text("synthetic test attachment", encoding="utf-8")
    monkeypatch.setenv("PLAYWRIGHT_RUNTIME_MCP_CWD", str(workspace))
    monkeypatch.setenv("BROWSER_DRIVER", "managed")
    monkeypatch.setenv("BROWSER_MANAGED_ARGS", "--headless=new --disable-background-networking --disable-sync")
    chrome = os.getenv("JIUWENSWARM_TEST_CHROME_BINARY")
    if chrome:
        monkeypatch.setenv("BROWSER_MANAGED_BINARY", chrome)
    launch = resolve_playwright_mcp_launch(environ={}, user_workspace_dir=root)
    assert launch.source == "bundled", "This test must not install an MCP server from the network"
    monkeypatch.setenv("PLAYWRIGHT_MCP_COMMAND", launch.command)
    monkeypatch.setenv("PLAYWRIGHT_MCP_ARGS", json.dumps(list(launch.args)))
    base = RuntimeSettings("test", "", "", "test", build_playwright_mcp_config(), BrowserRunGuardrails())
    specs = [session_browser.apply_session_browser_settings(base, sid) for sid in ("A", "B")]
    runtimes = []

    def new_task(spec):
        runtime = BrowserAgentRuntime(
            spec.provider, spec.api_key, spec.api_base, spec.model_name, spec.mcp_cfg,
            spec.guardrails, instance=spec.instance,
        )
        runtimes.append(runtime)
        return runtime

    async def start(runtime):
        await runtime.acquire_task_resources()
        await runtime.ensure_runtime_ready()

    async def visit(runtime, url):
        await runtime.call_playwright_tool("browser_navigate", {"url": url})

    await Runner.start()
    try:
        a, b = (new_task(spec) for spec in specs)
        async with _cookie_site() as (site, received), aiohttp.ClientSession() as client:
            async with asyncio.TaskGroup() as group:
                group.create_task(start(a))
                group.create_task(start(b))
            original_a, original_b = await asyncio.gather(_debug_url(client, a), _debug_url(client, b))
            assert original_a != original_b
            await asyncio.gather(visit(a, site + "/login/A"), visit(b, site + "/login/B"))
            assert received["/login/A"] is None and received["/login/B"] is None
            await asyncio.gather(visit(a, site + "/check/A"), visit(b, site + "/check/B"))
            assert (received["/check/A"], received["/check/B"]) == ("A", "B")

            await visit(a, site + "/attachment")
            await a.call_playwright_tool("browser_click", {"target": "#attach"})
            result = await a.call_playwright_tool("browser_file_upload", {"paths": [str(allowed)]})
            assert BrowserAgentRuntime.tool_result_succeeded(result), result
            async with asyncio.timeout(5):
                while "/accepted/receipt.txt" not in received:
                    await asyncio.sleep(0.05)
            assert received["/accepted/receipt.txt"] == "A"
            await a.call_playwright_tool("browser_click", {"target": "#attach"})
            with pytest.raises(RuntimeError, match="File access denied"):
                await a.call_playwright_tool("browser_file_upload", {"paths": [str(denied)]})
            assert "/accepted/outside.txt" not in received

            await a.release_task_resources()
            # A disconnected client must not resolve B's lease as a fallback.
            with pytest.raises(RuntimeError, match="tool not found"):
                await a.resolve_playwright_tool("browser_navigate")
            continued = new_task(specs[0])
            await start(continued)
            assert await _debug_url(client, continued) == original_a
            await continued.release_task_resources()
            await _close_test_window(client, original_a)
            reopened = new_task(specs[0])
            await start(reopened)
            assert await _debug_url(client, reopened) not in (original_a, original_b)
            assert await _debug_url(client, b) == original_b
            await asyncio.gather(visit(reopened, site + "/reopened/A"), visit(b, site + "/unaffected/B"))
            assert (received["/reopened/A"], received["/unaffected/B"]) == ("A", "B")
    finally:
        for runtime in reversed(runtimes):
            if runtime.task_resources_acquired:
                await runtime.release_task_resources()
            await runtime.reset()
        await Runner.stop()
