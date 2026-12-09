"""Authentication from the Windows internal Box startup path to the SDK transport."""

import asyncio
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from jiuwenswarm.server.sandbox import jiuwenbox_runner
from openjiuwen.extensions.sys_operation.sandbox.providers import jiuwenbox as box_sdk


@pytest.mark.asyncio
async def test_windows_internal_box_auth_without_shell_token(monkeypatch) -> None:
    token_env = "JIUWENBOX_API_TOKEN"
    monkeypatch.delenv(token_env, raising=False)
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("NO_PROXY", "")
    monkeypatch.setattr(jiuwenbox_runner, "sys", SimpleNamespace(platform="win32", executable=sys.executable))
    monkeypatch.setattr(jiuwenbox_runner, "_cleanup_stale_win_proxy_ports", lambda: None)
    monkeypatch.setattr(box_sdk, "_service_token_resolver", None)

    spawned = []

    class BoxHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            self._respond(b'{"status":"ok"}')

        def do_POST(self):
            assert self.path == "/api/v1/sandboxes"
            self.rfile.read(int(self.headers["Content-Length"]))
            self._respond(b'{"id":"fixture-sandbox"}')

        def _respond(self, body):
            supplied = self.headers.get("Authorization")
            expected = f"Bearer {spawned[-1][0]}" if spawned else None
            self.send_response(200 if expected and supplied == expected else 401)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    async def spawn(*args, env, **kwargs):
        token = env[token_env]
        assert token and token_env not in os.environ
        assert all(token not in arg for arg in args)
        proc = SimpleNamespace(returncode=None, stdout=None, stderr=None)
        spawned.append((token, proc))
        return proc

    monkeypatch.setattr(jiuwenbox_runner.asyncio, "create_subprocess_exec", AsyncMock(side_effect=spawn))
    runner = jiuwenbox_runner.JiuwenBoxRunner()
    with ThreadingHTTPServer(("127.0.0.1", 0), BoxHandler) as box:
        worker = Thread(target=box.serve_forever, daemon=True)
        worker.start()
        port = box.server_port
        endpoint = f"http://127.0.0.1:{port}"
        try:
            # Clients can be assembled before the internal service has started.
            with box_sdk.build_jiuwenbox_http_client(endpoint) as client:
                assert await runner.ensure_running(port=port, timeout=2)
                assert await runner.fetch_health() == {"status": "ok"}
                with box_sdk._JiuwenBoxClient(endpoint) as sdk:
                    assert await asyncio.to_thread(sdk.create_sandbox) == "fixture-sandbox"
                token, _ = spawned[-1]
                assert runner._managed_token_for(f"{endpoint}/") == token
                with box_sdk.build_jiuwenbox_http_client(f"{endpoint}/box") as routed_client:
                    assert (await asyncio.to_thread(routed_client.get, "health")).status_code == 200

                other_origin = f"http://localhost:{port}/health"
                assert runner._managed_token_for(other_origin) is None
                assert runner._managed_token_for(f"https://127.0.0.1:{port}") is None
                assert runner._managed_token_for(f"http://127.0.0.1:{port - 1}") is None
                with pytest.raises(httpx.ConnectError):
                    await asyncio.to_thread(client.get, other_origin)

                assert await runner.ensure_running(port=port, startup_mode="external", timeout=2)
                assert len(spawned) == 1
                assert await runner.fetch_health() == {"status": "ok"}
                assert (await asyncio.to_thread(client.get, "/health")).status_code == 200

                assert await runner.ensure_running(port=port, timeout=2)
                assert len(spawned) == 1
                old_token, old_proc = spawned[-1]
                old_proc.returncode = 0
                assert await runner.ensure_running(port=port, timeout=2)
                assert old_token != spawned[-1][0]
                assert (await asyncio.to_thread(client.get, "/health")).status_code == 200

                spawned[-1][1].returncode = 0
                await runner.stop()
                with pytest.raises(httpx.ConnectError):
                    await asyncio.to_thread(client.get, "/health")
                assert token_env not in os.environ

                deployment_token = "external-fixture-credential"
                monkeypatch.setenv(token_env, deployment_token)
                monkeypatch.setenv("NO_PROXY", "127.0.0.1")
                spawned.append((deployment_token, None))
                assert await runner.ensure_running(port=port, startup_mode="external", timeout=2)
                with box_sdk._JiuwenBoxClient(endpoint) as sdk:
                    assert await asyncio.to_thread(sdk.create_sandbox) == "fixture-sandbox"
                assert len(spawned) == 3
        finally:
            if runner.process is not None:
                runner.process.returncode = 0
                await runner.stop()
            await asyncio.to_thread(box.shutdown)
            worker.join()
