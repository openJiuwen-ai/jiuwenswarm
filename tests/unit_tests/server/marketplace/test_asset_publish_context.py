# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
import base64
import json
import time
from types import SimpleNamespace

import pytest
from websockets.datastructures import Headers

from jiuwenswarm.server.runtime.marketplace.asset_publish_context import (
    PublishContextError,
    keycloak_hub_url,
    publish_auth_mode,
    publish_owner,
    publish_token_expired,
)

_GATEWAY_HEADER = "X-Jiuwen-Gateway-Internal"
_GATEWAY_TOKEN = "test-gateway-token"
_IAM_USER_ID = "fuser_0123456789abcdef0123456789abcdef"


@pytest.fixture
def keycloak_params():
    return {"_auth_mode": "keycloak", "_publish_owner": {"iam_user_id": _IAM_USER_ID}}


def test_publish_auth_mode_defaults_to_gitcode(monkeypatch):
    monkeypatch.delenv("AGENTIC_HUB_AUTH_MODE", raising=False)
    monkeypatch.delenv("TEAM_SKILLS_HUB_AUTH_MODE", raising=False)

    assert publish_auth_mode() == "gitcode"


@pytest.mark.parametrize("name", ["AGENTIC_HUB_AUTH_MODE", "TEAM_SKILLS_HUB_AUTH_MODE"])
def test_publish_auth_mode_accepts_keycloak(monkeypatch, name):
    monkeypatch.setenv(name, " keycloak ")

    assert publish_auth_mode() == "keycloak"


def test_publish_auth_mode_rejects_unsupported_value(monkeypatch):
    monkeypatch.setenv("TEAM_SKILLS_HUB_AUTH_MODE", "unknown")

    with pytest.raises(PublishContextError, match="^AUTH_MODE_UNSUPPORTED$"):
        publish_auth_mode()


@pytest.mark.parametrize("field", ["_auth_mode", "_publish_owner"])
def test_gitcode_publish_owner_rejects_gateway_fields(field):
    with pytest.raises(PublishContextError, match="^AUTH_MODE_UNSUPPORTED$"):
        publish_owner(None, {field: None}, mode="gitcode")


def test_gitcode_publish_owner_accepts_plain_params():
    assert publish_owner(None, {}, mode="gitcode") is None


def test_keycloak_publish_owner_accepts_trusted_gateway(monkeypatch, keycloak_params):
    monkeypatch.setenv("JIUWENSWARM_GATEWAY_INTERNAL_TOKEN", _GATEWAY_TOKEN)
    headers = Headers([(_GATEWAY_HEADER, _GATEWAY_TOKEN)])
    socket = SimpleNamespace(request=SimpleNamespace(headers=headers))

    assert publish_owner(socket, keycloak_params, mode="keycloak") == _IAM_USER_ID


@pytest.mark.parametrize(
    ("configured_token", "header_values"),
    [
        (None, [_GATEWAY_TOKEN]),
        ("", [_GATEWAY_TOKEN]),
        (_GATEWAY_TOKEN, []),
        (_GATEWAY_TOKEN, [""]),
        (_GATEWAY_TOKEN, ["incorrect-token"]),
        (_GATEWAY_TOKEN, [_GATEWAY_TOKEN, _GATEWAY_TOKEN]),
    ],
    ids=["unset-secret", "empty-secret", "missing-header", "empty-header", "wrong-header", "duplicate-header"],
)
def test_keycloak_publish_owner_rejects_invalid_gateway_headers(
    monkeypatch, keycloak_params, configured_token, header_values
):
    if configured_token is None:
        monkeypatch.delenv("JIUWENSWARM_GATEWAY_INTERNAL_TOKEN", raising=False)
    else:
        monkeypatch.setenv("JIUWENSWARM_GATEWAY_INTERNAL_TOKEN", configured_token)
    headers = Headers([(_GATEWAY_HEADER, value) for value in header_values])
    socket = SimpleNamespace(request=SimpleNamespace(headers=headers))

    with pytest.raises(PublishContextError, match="^AUTH_REQUIRED$"):
        publish_owner(socket, keycloak_params, mode="keycloak")


def test_keycloak_publish_owner_accepts_trusted_ipc_without_header(keycloak_params):
    assert publish_owner(None, keycloak_params, mode="keycloak", trusted_ipc=True) == _IAM_USER_ID


@pytest.mark.parametrize("owner", [None, {}, {"iam_user_id": "invalid"}])
def test_keycloak_publish_owner_rejects_invalid_iam_identity(keycloak_params, owner):
    keycloak_params["_publish_owner"] = owner

    with pytest.raises(PublishContextError, match="^AUTH_REQUIRED$"):
        publish_owner(None, keycloak_params, mode="keycloak", trusted_ipc=True)


def test_keycloak_hub_url_accepts_configured_https_url(monkeypatch):
    monkeypatch.setenv("TEAM_SKILLS_HUB_BASE_URL", "https://hub.example.test/")

    assert keycloak_hub_url(None) == "https://hub.example.test"


@pytest.mark.parametrize(
    "url",
    [
        "http://hub.example.test",
        "https://user@hub.example.test",
        "https://hub.example.test?option=value",
        "https://hub.example.test#fragment",
        "https://swarmskills.openjiuwen.com",
        "https://agentichub.openjiuwen.com",
    ],
)
def test_keycloak_hub_url_rejects_invalid_configuration(url):
    with pytest.raises(PublishContextError, match="^INVALID_HUB_CONFIGURATION$"):
        keycloak_hub_url(url)


@pytest.mark.parametrize(("lifetime", "expired"), [(-300, True), (300, False)])
def test_publish_token_expired_reads_numeric_expiry(lifetime, expired):
    claims = json.dumps({"exp": time.time() + lifetime}).encode("utf-8")
    payload = base64.urlsafe_b64encode(claims).decode("ascii").rstrip("=")

    assert publish_token_expired(f"header.{payload}.signature") is expired


def test_publish_token_expired_tolerates_malformed_payload():
    assert publish_token_expired("header.invalid-payload.signature") is False
