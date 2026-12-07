"""The performance suite must report a dead server instead of waiting quietly."""

from __future__ import annotations

import httpx
import pytest

from tests.performance import conftest as perf_conf


def _connect_error(message: str) -> httpx.ConnectError:
    request = httpx.Request("GET", "http://jiuwenbox/health")
    return httpx.ConnectError(message, request=request)


@pytest.mark.asyncio
async def test_ready_wait_fails_when_the_server_refuses_connections(monkeypatch) -> None:
    async def probe(_endpoint: str) -> httpx.Response:
        raise _connect_error("[Errno 111] Connection refused")

    monkeypatch.setattr(perf_conf, "_probe_health", probe)
    with pytest.raises(pytest.fail.Exception, match="not accepting connections"):
        await perf_conf._wait_until_server_ready(
            "unix:///tmp/jiuwenbox.sock",
            timeout_s=5.0,
            refused_timeout_s=0,
        )


@pytest.mark.asyncio
async def test_ready_wait_keeps_waiting_while_the_socket_is_missing(monkeypatch) -> None:
    async def probe(_endpoint: str) -> httpx.Response:
        raise _connect_error("[Errno 2] No such file or directory")

    monkeypatch.setattr(perf_conf, "_probe_health", probe)
    with pytest.raises(pytest.fail.Exception, match="did not become ready") as caught:
        await perf_conf._wait_until_server_ready(
            "unix:///tmp/jiuwenbox.sock",
            timeout_s=0.15,
            refused_timeout_s=0,
        )
    assert "not accepting connections" not in str(caught.value)


@pytest.mark.asyncio
async def test_ready_wait_treats_http_503_as_still_starting(monkeypatch) -> None:
    calls = {"n": 0}

    async def probe(_endpoint: str) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] < 3:
            return httpx.Response(503, text="starting")
        return httpx.Response(200, text="ok")

    monkeypatch.setattr(perf_conf, "_probe_health", probe)
    await perf_conf._wait_until_server_ready(
        "unix:///tmp/jiuwenbox.sock",
        timeout_s=2.0,
        refused_timeout_s=0,
    )
    assert calls["n"] == 3
