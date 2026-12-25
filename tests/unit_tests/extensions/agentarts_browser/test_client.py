# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Unit tests for AgentArtsClient REST endpoints, TLS config & redaction."""

from __future__ import annotations

import logging
import re
import ssl
import warnings
from pathlib import Path

import certifi
import httpx
import pytest

from jiuwenswarm.extensions.agentarts_browser.client import (
    AgentArtsAuthError,
    AgentArtsClient,
    AgentArtsCreateTimeoutError,
    AgentArtsIncompleteCreateError,
    AgentArtsQuotaError,
    AgentArtsTakeoverError,
    AgentArtsTransientError,
    build_cloud_session_name,
)
from jiuwenswarm.extensions.agentarts_browser.config import (
    AgentArtsBrowserConfig,
    build_tls_verify,
)

_SECRET_KEY = "ak-super-secret-value-xyz"
_SESSION_UUID = "11111111-2222-3333-4444-555555555555"
_WS_URL = "wss://api.agentarts.test/v1/browsers/demo/automation"


def _make_config(**overrides) -> AgentArtsBrowserConfig:
    base = {
        "endpoint": "api.agentarts.test",
        "browser_name": "demo",
        "api_key": _SECRET_KEY,
    }
    base.update(overrides)
    return AgentArtsBrowserConfig(**base)


@pytest.mark.parametrize(
    "hint",
    [
        "session-abc",
        "tenant:abcd1234:ws:default::sess/with spaces & 中文!!",
        "x" * 200,
        "",
    ],
)
def test_build_cloud_session_name_matches_spec_regex(hint: str) -> None:
    name = build_cloud_session_name(hint)
    assert re.fullmatch(r"^[a-zA-Z0-9_-]{1,128}$", name) is not None
    assert name.startswith("jws-")


def test_tls_verify_builds_without_httpx_deprecation_warning(tmp_path: Path) -> None:
    """verify_ssl True/False & ssl_cert -> SSLContext with zero httpx 0.28 warnings."""
    ca_file = tmp_path / "ca.pem"
    ca_file.write_bytes(Path(certifi.where()).read_bytes())

    cfg_default = _make_config()
    assert build_tls_verify(cfg_default) is True

    cfg_insecure = _make_config(verify_ssl=False)
    assert build_tls_verify(cfg_insecure) is False

    # ssl_cert takes precedence even when verify_ssl=False.
    cfg_cert = _make_config(verify_ssl=False, ssl_cert=str(ca_file))
    ctx = build_tls_verify(cfg_cert)
    assert isinstance(ctx, ssl.SSLContext)

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        client = AgentArtsClient(cfg_cert)
    dep_warnings = [w for w in caught if issubclass(w.category, DeprecationWarning)]
    assert not dep_warnings, f"Unexpected DeprecationWarning: {dep_warnings}"
    assert client.base_url == "https://api.agentarts.test/v1/browsers/demo/"


async def test_start_show_stop_happy_paths_and_rest_only() -> None:
    seen_requests: list[tuple[str, str, dict[str, str]]] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        seen_requests.append((request.method, str(request.url), dict(request.headers)))
        if request.url.path.endswith("/sessions-start"):
            return httpx.Response(
                200,
                json={
                    "session_id": _SESSION_UUID,
                    "streams": {
                        "automation_stream": {
                            "stream_endpoint": _WS_URL,
                            "stream_status": "enabled",
                        }
                    },
                },
            )
        if request.url.path.endswith("/sessions-get"):
            assert (
                request.headers.get("x-hw-agentarts-browser-session-id")
                == _SESSION_UUID
            )
            return httpx.Response(
                200,
                json={
                    "session_id": _SESSION_UUID,
                    "status": "RUNNING",
                    "streams": {
                        "automation_stream": {
                            "stream_endpoint": _WS_URL,
                            "stream_status": "enabled",
                        }
                    },
                },
            )
        if request.url.path.endswith("/sessions-stop"):
            return httpx.Response(204)
        raise AssertionError(f"Unexpected path: {request.url}")

    client = AgentArtsClient(
        _make_config(),
        transport=httpx.MockTransport(_handler),
    )
    try:
        info = await client.start_session("jws-demo-12345678", session_timeout=900)
        assert info.session_id == _SESSION_UUID
        assert info.stream_endpoint == _WS_URL
        assert _WS_URL not in repr(info)

        status = await client.show_session(_SESSION_UUID)
        assert status is not None
        assert status.status == "RUNNING"
        assert status.stream_status == "enabled"

        stopped = await client.stop_session(_SESSION_UUID)
        assert stopped is True
    finally:
        await client.aclose()

    # Strictly REST calls; zero wss:// / automation requests from Python.
    assert [m for m, _, _ in seen_requests] == ["PUT", "GET", "PUT"]
    for _, url, headers in seen_requests:
        assert url.startswith("https://")
        assert "/automation" not in url
        assert headers.get("authorization") == f"Bearer {_SECRET_KEY}"


async def test_error_classification_and_secret_redaction(
    caplog: pytest.LogCaptureFixture,
) -> None:
    responses: list[httpx.Response | Exception] = [
        httpx.Response(401, json={"error_code": "AUTH.01", "error_msg": "bad key"}),
        httpx.Response(403, json={"error_code": "AUTH.03", "error_msg": "forbidden"}),
        httpx.Response(
            403,
            json={"error_code": "AgentArts.04020003", "error_msg": "manual takeover"},
        ),
        httpx.Response(429, json={"error_code": "QUOTA.01", "error_msg": "limit"}),
        httpx.Response(500, json={"error_code": "SRV.500", "error_msg": "boom"}),
        httpx.PoolTimeout("pool exhausted"),
        httpx.ConnectTimeout("connect timed out"),
        httpx.ReadTimeout("timed out"),
        httpx.Response(200, json={"session_id": _SESSION_UUID}),
        httpx.Response(200, json={}),
    ]

    def _handler(_request: httpx.Request) -> httpx.Response:
        item = responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    client = AgentArtsClient(_make_config(), transport=httpx.MockTransport(_handler))
    try:
        with caplog.at_level(logging.DEBUG):
            with pytest.raises(AgentArtsAuthError) as exc_401:
                await client.start_session("jws-1")
            with pytest.raises(AgentArtsAuthError) as exc_403:
                await client.start_session("jws-2")
            with pytest.raises(AgentArtsTakeoverError) as exc_takeover:
                await client.show_session(_SESSION_UUID)
            with pytest.raises(AgentArtsQuotaError) as exc_429:
                await client.start_session("jws-4")
            with pytest.raises(AgentArtsTransientError) as exc_500:
                await client.start_session("jws-5")
            with pytest.raises(AgentArtsTransientError) as exc_pool:
                await client.start_session("jws-pool")
            with pytest.raises(AgentArtsTransientError) as exc_conn:
                await client.start_session("jws-conn")
            with pytest.raises(AgentArtsCreateTimeoutError) as exc_to:
                await client.start_session("jws-6")
            with pytest.raises(AgentArtsIncompleteCreateError) as exc_inc:
                await client.start_session("jws-inc")
            assert exc_inc.value.session_id == _SESSION_UUID
            with pytest.raises(AgentArtsCreateTimeoutError) as exc_noid:
                await client.start_session("jws-noid")

        for exc in (
            exc_401,
            exc_403,
            exc_takeover,
            exc_429,
            exc_500,
            exc_pool,
            exc_conn,
            exc_to,
            exc_inc,
            exc_noid,
        ):
            assert _SECRET_KEY not in str(exc.value)
        assert _SECRET_KEY not in caplog.text
        assert "Authorization" not in caplog.text
    finally:
        await client.aclose()


async def test_show_session_404_distinguishes_session_vs_gateway_and_disabled() -> None:
    responses = [
        # Confirmed session not found by error_code -> None
        httpx.Response(
            404,
            json={
                "error_code": "AgentArts.04020004",
                "error_msg": "session not found",
            },
        ),
        # Non-session gateway 404 -> transient error (must NOT unbind)
        httpx.Response(
            404,
            json={"error_code": "APIG.0101", "error_msg": "The API does not exist"},
        ),
        # Terminal status -> None
        httpx.Response(200, json={"session_id": _SESSION_UUID, "status": "EXPIRED"}),
        # Manual takeover disabled automation stream -> returned with stream_status
        httpx.Response(
            200,
            json={
                "session_id": _SESSION_UUID,
                "status": "RUNNING",
                "streams": {
                    "automation_stream": {
                        "stream_endpoint": _WS_URL,
                        "stream_status": "disabled",
                    }
                },
            },
        ),
    ]

    client = AgentArtsClient(
        _make_config(),
        transport=httpx.MockTransport(lambda _req: responses.pop(0)),
    )
    try:
        assert await client.show_session(_SESSION_UUID) is None
        with pytest.raises(AgentArtsTransientError):
            await client.show_session(_SESSION_UUID)
        assert await client.show_session(_SESSION_UUID) is None
        st = await client.show_session(_SESSION_UUID)
        assert st is not None and st.stream_status == "disabled"
    finally:
        await client.aclose()


async def test_stop_session_timeout_probes_show_session() -> None:
    """Timeout on stop_session probes show_session (404 -> True, alive -> False)."""
    calls: list[str] = []
    probe_outcomes = [
        httpx.Response(
            404,
            json={
                "error_code": "AgentArts.04020004",
                "error_msg": "session not found",
            },
        ),
        httpx.Response(
            200,
            json={
                "session_id": _SESSION_UUID,
                "status": "RUNNING",
                "streams": {
                    "automation_stream": {
                        "stream_endpoint": _WS_URL,
                        "stream_status": "enabled",
                    }
                },
            },
        ),
    ]

    def _handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if request.url.path.endswith("/sessions-stop"):
            raise httpx.ReadTimeout("stop timeout")
        if request.url.path.endswith("/sessions-get"):
            return probe_outcomes.pop(0)
        raise AssertionError(request.url)

    client = AgentArtsClient(_make_config(), transport=httpx.MockTransport(_handler))
    try:
        assert await client.stop_session(_SESSION_UUID, timeout_s=5.0) is True
        assert await client.stop_session(_SESSION_UUID, timeout_s=5.0) is False
    finally:
        await client.aclose()

    assert len(calls) == 4
