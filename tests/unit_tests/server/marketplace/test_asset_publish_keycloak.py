# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from jiuwenswarm.server.runtime.marketplace.asset_publish_context import (
    PublishContextError,
    keycloak_hub_url,
    publish_owner,
)
from jiuwenswarm.server.runtime.marketplace.hub_publish_client import HubPublishClient, PublishUploadError


def test_asset_server_treats_expired_keycloak_credentials_as_a_publish_error(monkeypatch):
    from jiuwenswarm.server.runtime.marketplace import asset_publish_api

    monkeypatch.setattr(asset_publish_api, "publish_token_expired", lambda token: True)
    auth = {"access_token": "synthetic-token", "oauth_provider": "keycloak"}
    with pytest.raises(asset_publish_api.PublishAPIError, match="PUBLISH_CREDENTIAL_REQUIRED"):
        asset_publish_api.AssetPublishAPI._auth(auth, auth_mode="keycloak")
    with pytest.raises(asset_publish_api.PublishAPIError, match="^AUTH_REQUIRED$"):
        asset_publish_api.AssetPublishAPI._auth(auth)


@pytest.mark.parametrize("owner", ["d3284f84-95c3-4388-a29e-d74ec86163b8", "fuser_d3284f8495c34388a29ed74ec86163b8"])
def test_publish_owner_requires_gateway_transport(monkeypatch, owner):
    monkeypatch.setenv("JIUWENSWARM_GATEWAY_INTERNAL_TOKEN", "synthetic-internal-token")
    params = {"_publish_owner": {"iam_user_id": owner}, "_auth_mode": "keycloak"}
    direct = SimpleNamespace(request_headers={"X-Jiuwen-Gateway-Internal": "incorrect"})
    gateway = SimpleNamespace(request_headers={"X-Jiuwen-Gateway-Internal": "synthetic-internal-token"})
    with pytest.raises(PublishContextError, match="AUTH_REQUIRED"):
        publish_owner(direct, params, mode="keycloak")
    with pytest.raises(PublishContextError, match="AUTH_MODE_UNSUPPORTED"):
        publish_owner(gateway, params, mode="gitcode")
    assert publish_owner(gateway, params, mode="keycloak") == owner


@pytest.mark.parametrize(
    "url",
    [
        "http://private.example",
        "https://swarmskills.openjiuwen.com.",
        "https://agentichub.openjiuwen.com.",
        "https://user@example.com",
    ],
)
def test_keycloak_destination_rejects_public_insecure_or_credentialized_url(url):
    with pytest.raises(PublishContextError, match="INVALID_HUB_CONFIGURATION"):
        keycloak_hub_url(url)


@pytest.mark.parametrize(("status", "code"), [(401, "auth_required"), (403, "publish_forbidden"), (422, "hub_request_failed")])
def test_keycloak_hub_failures_keep_only_safe_codes(status, code):
    raw = bytearray(b'{"detail":{"error":"private_error","message":"synthetic-keycloak-token"}}')
    with pytest.raises(PublishUploadError) as raised:
        HubPublishClient._parse_response(httpx.Response(status), raw, None, keycloak=True)
    assert raised.value.code == code
    assert raised.value.message == ""


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("http_status", "error_code", "guidance", "expected"),
    [
        (401, "auth_required", None, {}),
        (403, "publish_forbidden", None, {}),
        (403, "plugin_type_publish_disabled", "该类型发布已关闭", {}),
        (400, "invalid_plugin_config", "详情描述超过数据库字段上限（最大 65535 字节）",
         {"detail_key": "detailBytes", "detail_params": {"limit": "65535"}}),
        (400, "invalid_skill_md", "SKILL.md frontmatter description 必填且不得为空",
         {"detail_key": "frontmatterDescription", "detail_params": {}}),
        (409, "visibility_immutable", "发布新版本时不能修改 Skill 可见性，请沿用现有设置", {}),
    ],
)
async def test_keycloak_hub_rejection_is_persisted_by_publish_entry(
    tmp_path, monkeypatch, http_status, error_code, guidance, expected
):
    from jiuwenswarm.common.schema.agent import AgentRequest
    from jiuwenswarm.common.schema.message import ReqMethod
    from jiuwenswarm.server.management.assets import AssetsManagement
    from jiuwenswarm.server.runtime.marketplace.asset_publish_api import AssetPublishAPI

    owner = "d3284f84-95c3-4388-a29e-d74ec86163b8"
    trace = "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01"
    monkeypatch.setenv("TEAM_SKILLS_HUB_AUTH_MODE", "keycloak")
    monkeypatch.setenv("JIUWENSWARM_GATEWAY_INTERNAL_TOKEN", "synthetic-internal-token")
    transport = SimpleNamespace(request_headers={"X-Jiuwen-Gateway-Internal": "synthetic-internal-token"})
    resource = tmp_path / "skill"
    resource.mkdir()
    (resource / "SKILL.md").write_text("---\nname: demo\ndescription: Demo skill\n---\nbody\n", encoding="utf-8")

    def reject(request):
        assert request.headers["X-OAuth-Provider"] == "keycloak"
        assert request.headers["traceparent"] == trace
        detail = {"message": "private Hub response"}
        if guidance:
            detail = {"error": error_code, "message": guidance}
        return httpx.Response(http_status, json={"detail": detail})

    hub_url = "https://hub.example.com"
    publisher = HubPublishClient(base_url=hub_url, transport=httpx.MockTransport(reject))
    state = tmp_path / "state"
    server = AssetPublishAPI(
        state, publisher=publisher, resolver=lambda kind, local_id: resource,
        hub_url=hub_url, auth_mode="keycloak",
    )
    host = SimpleNamespace(_get_asset_publish_api=AsyncMock(return_value=server))
    management = AssetsManagement(host)

    async def publish(method, params):
        response = await management.publish(
            AgentRequest(
                request_id="keycloak-request", channel_id="web", user_id=owner,
                req_method=method, metadata={"traceparent": trace},
                params={**params, "_auth_mode": "keycloak", "_publish_owner": {"iam_user_id": owner}},
            ),
            transport,
        )
        assert response.ok, response.payload
        return response.payload

    try:
        draft = await publish(ReqMethod.ASSETS_PUBLISH_PREPARE, {
            "kind": "skill", "local_id": "demo",
            "metadata": {"asset_name": "demo", "version": "1.0.0", "description": "Demo"},
        })
        assert draft["can_submit"]
        operation = await publish(ReqMethod.ASSETS_PUBLISH_COMMIT, {
            "draft_id": draft["draft_id"], "request_id": "keycloak-request",
            "auth": {"oauth_provider": "keycloak", "access_token": "synthetic-keycloak-token"},
        })
        await server.service.wait_idle()
    finally:
        await server.close()

    reopened = AssetPublishAPI(state, hub_url=hub_url, auth_mode="keycloak")
    host._get_asset_publish_api.return_value = reopened
    try:
        record = await publish(ReqMethod.ASSETS_PUBLISH_STATUS, {"operation_id": operation["operation_id"]})
        assert record["execution_status"] == "failed"
        assert record["error"] == {
            "code": error_code, "http_status": http_status, "outcome_unknown": False, "retry_after": None,
            **expected,
        }
    finally:
        await reopened.close()


@pytest.mark.asyncio
async def test_keycloak_supervisor_rejects_untrusted_websocket_before_worker_dispatch(monkeypatch):
    from jiuwenswarm.common.schema.agent import AgentRequest
    from jiuwenswarm.common.schema.message import ReqMethod
    from jiuwenswarm.server.front.event_forwarder import EventForwarder
    from jiuwenswarm.server.lifecycle import Readiness
    from jiuwenswarm.server.supervisor.runtime_supervisor import RuntimeSupervisor

    monkeypatch.setenv("TEAM_SKILLS_HUB_AUTH_MODE", "keycloak")
    monkeypatch.setenv("JIUWENSWARM_GATEWAY_INTERNAL_TOKEN", "synthetic-internal-token")
    supervisor = RuntimeSupervisor(Readiness(), forwarder=EventForwarder())
    supervisor._emit_error = AsyncMock()
    supervisor._dispatch_admitted_request = AsyncMock()
    ws = SimpleNamespace(request_headers={})
    lock = asyncio.Lock()
    request = AgentRequest(
        request_id="r",
        channel_id="web",
        req_method=ReqMethod.ASSETS_PUBLISH_COMMIT,
        params={
            "_auth_mode": "keycloak",
            "_publish_owner": {"iam_user_id": "d3284f84-95c3-4388-a29e-d74ec86163b8"},
        },
    )
    await supervisor.dispatch_parsed_request(ws, request, lock)
    supervisor._emit_error.assert_awaited_once_with(
        ws, request, lock, "AUTH_REQUIRED", code="AUTH_REQUIRED", persist_worker_error=False,
    )
    supervisor._dispatch_admitted_request.assert_not_awaited()


@pytest.mark.asyncio
async def test_runtime_http_publish_requires_gateway_matching_owner_and_web_channel(monkeypatch):
    from jiuwenswarm.common.schema.message import ReqMethod
    from jiuwenswarm.server.agent_http_routes import build_http_app
    from jiuwenswarm.server.app_services import AppServices
    from jiuwenswarm.server.management.assets import AssetsManagement

    owner = "d3284f84-95c3-4388-a29e-d74ec86163b8"
    trace = "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01"
    monkeypatch.setenv("TEAM_SKILLS_HUB_AUTH_MODE", "keycloak")
    monkeypatch.setenv("JIUWENSWARM_GATEWAY_INTERNAL_TOKEN", "synthetic-internal-token")
    services = AppServices()
    record = {"execution_status": "completed", "result": {"asset_id": "hub-demo"}}
    api = SimpleNamespace(auth_mode="keycloak", call=AsyncMock(return_value=record))
    host = SimpleNamespace(_get_asset_publish_api=AsyncMock(return_value=api))
    services.asset_publish = AsyncMock(wraps=AssetsManagement(host).publish)
    body = {"_auth_mode": "keycloak", "_publish_owner": {"iam_user_id": owner}}
    headers = {"X-Request-Id": "runtime-publish", "X-Channel-Id": "web", "X-User-Id": owner, "traceparent": trace}
    path = "/api/v1/marketplace/asset-publish/status"
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=build_http_app(services)), base_url="http://test") as client:
        response = await client.post(path, json=body, headers=headers)
        assert response.json()["error"]["code"] == "AUTH_REQUIRED"
        headers["X-Jiuwen-Gateway-Internal"] = "synthetic-internal-token"
        response = await client.post(path, json=body, headers={**headers, "X-User-Id": "different-user"})
        assert response.json()["error"]["code"] == "IDENTITY_MISMATCH"
        services.asset_publish.assert_not_awaited()

        channel_headers = {name: value for name, value in headers.items() if name != "X-Channel-Id"}
        for invalid_headers in (channel_headers, {**channel_headers, "X-Channel-Id": "tui"}):
            response = await client.post(path, json=body, headers=invalid_headers)
            assert response.json()["error"]["code"] == "WEB_CHANNEL_REQUIRED"
        host._get_asset_publish_api.assert_not_awaited()

        response = await client.post(path, json=body, headers=headers)

    assert response.json() == {"request_id": "runtime-publish", "ok": True, "data": {"result": record}}
    api.call.assert_awaited_once_with("status", {}, gateway_user=owner, iam_owner=owner)
    request, _ = services.asset_publish.await_args.args
    assert request.req_method == ReqMethod.ASSETS_PUBLISH_STATUS
    assert request.user_id == owner
    assert request.metadata["traceparent"] == trace
    assert request.is_stream is False


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["describe", "prepare", "commit", "status", "records", "local-status"])
async def test_front_http_publish_preserves_gateway_auth_until_supervisor(monkeypatch, operation):
    from jiuwenswarm.common.schema.agent import AgentResponse
    from jiuwenswarm.server.agent_http_routes import build_http_app
    from jiuwenswarm.server.front.http import FrontHTTPServices
    from jiuwenswarm.server.front.protocol import encode_response
    from jiuwenswarm.server.front.server import AgentServerFront
    from jiuwenswarm.server.supervisor.runtime_supervisor import RuntimeSupervisor

    monkeypatch.setenv("TEAM_SKILLS_HUB_AUTH_MODE", "keycloak")
    monkeypatch.setenv("JIUWENSWARM_GATEWAY_INTERNAL_TOKEN", "synthetic-internal-token")
    front = AgentServerFront()
    supervisor = RuntimeSupervisor(front.readiness, forwarder=front.forwarder)
    front.attach_runtime_backend(supervisor)
    front.readiness.mark_agent_ready()
    owner = "fuser_" + "a" * 32
    body = {"_auth_mode": "keycloak", "_publish_owner": {"iam_user_id": owner}}
    headers = {"X-User-Id": owner, "X-Channel-Id": "web", "Authorization": "Bearer synthetic-user-token"}
    internal = "X-Jiuwen-Gateway-Internal"
    url = f"/api/v1/marketplace/asset-publish/{operation}"

    async def dispatch(reply, request, lock, payload):
        assert request.user_id == owner
        assert request.req_method.value == "assets.publish." + operation.replace("-", "_")
        assert reply.headers == {internal: "synthetic-internal-token"}
        assert "synthetic-internal-token" not in str(payload)
        response = AgentResponse(request_id=request.request_id, channel_id="web", ok=True, payload={"accepted": True})
        wire = encode_response(response, response_id=request.request_id)
        await front.forwarder.send(wire, ws=reply, send_lock=lock)

    admitted = AsyncMock(side_effect=dispatch)
    monkeypatch.setattr(supervisor, "_dispatch_admitted_request", admitted)
    transport = httpx.ASGITransport(app=build_http_app(FrontHTTPServices(front.router)))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        valid = {**headers, internal: "synthetic-internal-token"}
        response = await client.post(url, json=body, headers=valid)
        assert response.json()["ok"] is True
        assert response.json()["data"]["result"] == {"accepted": True}

        for invalid in (headers, {**valid, internal: "incorrect"}, [*valid.items(), (internal, valid[internal])]):
            response = await client.post(url, json=body, headers=invalid)
            assert response.json()["error"]["code"] == "AUTH_REQUIRED"
        response = await client.post(url, json=body, headers={**valid, "X-User-Id": "different-user"})
        assert response.json()["error"]["code"] == "IDENTITY_MISMATCH"
    admitted.assert_awaited_once()
