# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""HTTP params 里的 service_id / agent_id 必须进入信封顶层再派生身份。"""

from __future__ import annotations

import hashlib
import types

from jiuwenswarm.extensions.runtime_management_extension.invoke_ids import (
    apply_invoke_ids_to_envelope,
)


def _md5(text: str) -> str:
    return hashlib.md5(text.encode("utf-8")).hexdigest()


def _env(*, params: dict | None = None) -> types.SimpleNamespace:
    return types.SimpleNamespace(
        user_id="user",
        channel_context={
            "user_id": "user",
            "routing": {"group_id": "grp", "bot_id": "bot", "user_id": "user"},
        },
        params=params or {},
        service_id=None,
        agent_id=None,
        workspace_key=None,
    )


def test_explicit_params_ids_change_service_and_agent_not_workspace():
    explicit = _env(params={
        "service_id": "issue6696-service",
        "agent_id": "issue6696-agent",
        "workspace_key": "should-not-promote",
    })
    default = _env(params={})

    apply_invoke_ids_to_envelope(explicit)
    apply_invoke_ids_to_envelope(default)

    assert explicit.service_id == _md5("issue6696-service")
    assert explicit.agent_id == _md5("issue6696-agent")
    assert default.service_id == _md5("grpbot")
    assert default.agent_id == _md5("grpbotuser")
    assert explicit.workspace_key == default.workspace_key == _md5("grpbotuser")


def test_blank_params_ids_stay_on_default_identity():
    env = _env(params={"service_id": "  ", "agent_id": ""})
    apply_invoke_ids_to_envelope(env)
    assert env.service_id == _md5("grpbot")
    assert env.agent_id == _md5("grpbotuser")


def test_team_owner_triple_still_overrides_explicit_params():
    env = _env(params={"service_id": "issue6696-service", "agent_id": "issue6696-agent"})
    apply_invoke_ids_to_envelope(env, tenant_triple=("grp", "bot", "owner"))
    assert env.service_id == _md5("grpbot")
    assert env.agent_id == _md5("grpbotowner")
    assert env.user_id == "user"
