# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Agent HTTP 入口从 ``X-*`` 头重建 ``metadata.agent_identity``.

Gateway 到 AgentServer 的 REST 正文只有业务参数，模板引用走独立头；
重建结果供 scope 路由 / 装备包解析 / 技能上传消费。
"""

from __future__ import annotations

import logging
from unittest.mock import MagicMock

import pytest
from starlette.requests import Request

from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.server import agent_http_routes
from jiuwenswarm.server.agent_http_routes import _rebuild_identity_from_headers

_SKILL_FLAG_HEADER = "X-Jiuwenswarm-Allow-Local-Skill-Upload"

_AGENT_ID = "EyMFedy4mZ0b8btF1gxJFjsq4FOl7Pj6m2EYP3Ecmu7"


def _request(headers: dict[str, str]) -> Request:
    return Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/api/v1/chat",
            "headers": [
                (name.lower().encode("latin-1"), value.encode("latin-1"))
                for name, value in headers.items()
            ],
        }
    )


def test_rebuilds_agent_identity_from_template_headers() -> None:
    user_id, metadata = _rebuild_identity_from_headers(
        _request(
            {
                "X-User-Id": "u",
                "X-Group-Id": "g",
                "X-Bot-Id": "b",
                "X-Agent-Identity-Id": _AGENT_ID,
                "X-Runtime-Template-Id": "rt-1",
                "X-Agent-Template-Id": "tpl-1",
            }
        )
    )

    assert user_id == "u"
    assert metadata["agent_identity"] == {
        "runtime_template_id": "rt-1",
        "agent_template_id": "tpl-1",
    }


def test_routing_agent_id_is_not_treated_as_display_identity() -> None:
    """``X-Agent-Id`` 是路由层 Agent id，不能当成展示身份。"""
    _user_id, metadata = _rebuild_identity_from_headers(
        _request({"X-User-Id": "u", "X-Agent-Id": "agent.work.normal"})
    )

    assert "agent_identity" not in (metadata or {})
    assert metadata["agent_id"] == "agent.work.normal"


@pytest.mark.parametrize(("value", "expected"), [("1", True), (" 1 ", True), ("0", False), ("true", False)])
def test_enterprise_rebuilds_skill_upload_flag_from_header(
    monkeypatch: pytest.MonkeyPatch,
    value: str,
    expected: bool,
) -> None:
    monkeypatch.setattr(agent_http_routes.edition, "is_enterprise", lambda: True)
    _user_id, metadata = _rebuild_identity_from_headers(
        _request({"X-User-Id": "u", _SKILL_FLAG_HEADER: value})
    )

    assert metadata["allow_local_skill_upload"] is expected


def test_enterprise_missing_skill_upload_header_leaves_key_absent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(agent_http_routes.edition, "is_enterprise", lambda: True)
    _user_id, metadata = _rebuild_identity_from_headers(_request({"X-User-Id": "u"}))

    assert "allow_local_skill_upload" not in metadata


def test_personal_ignores_skill_upload_header(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(agent_http_routes.edition, "is_enterprise", lambda: False)
    _user_id, metadata = _rebuild_identity_from_headers(
        _request({"X-User-Id": "u", _SKILL_FLAG_HEADER: "1"})
    )

    assert "allow_local_skill_upload" not in (metadata or {})


def _runtime_context(headers: dict[str, str], req_method: ReqMethod):
    return agent_http_routes._context_from_runtime(
        MagicMock(),
        _request(headers),
        {"path": "/tmp/x.zip", "kind": "agent_group"},
        req_method=req_method,
        sink=MagicMock(),
        is_stream=False,
    )


def test_enterprise_import_without_skill_header_warns_and_stays_disabled(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(agent_http_routes.edition, "is_enterprise", lambda: True)
    with caplog.at_level(logging.WARNING, logger=agent_http_routes.logger.name):
        ctx = _runtime_context({"X-User-Id": "u"}, ReqMethod.ASSETS_IMPORT)

    assert "allow_local_skill_upload" not in ctx.request.metadata
    assert any(_SKILL_FLAG_HEADER in record.getMessage() for record in caplog.records)


def test_enterprise_import_with_skill_header_does_not_warn(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(agent_http_routes.edition, "is_enterprise", lambda: True)
    with caplog.at_level(logging.WARNING, logger=agent_http_routes.logger.name):
        ctx = _runtime_context({"X-User-Id": "u", _SKILL_FLAG_HEADER: "1"}, ReqMethod.ASSETS_IMPORT)

    assert ctx.request.metadata["allow_local_skill_upload"] is True
    assert not any(_SKILL_FLAG_HEADER in record.getMessage() for record in caplog.records)
