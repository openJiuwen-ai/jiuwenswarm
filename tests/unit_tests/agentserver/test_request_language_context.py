# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Request language survives facade normalization and tenant preference binding."""

import json

import pytest

from jiuwenswarm.common import config
from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.enterprise import edition
from jiuwenswarm.enterprise.config.preferred_language import (
    RequestLanguageContext,
    bind_preferred_language,
    bind_preferred_language_memo,
    bind_turn_language,
)
from jiuwenswarm.server.runtime.agent_adapter import interface


@pytest.fixture
def facade(monkeypatch):
    values = {"preferred_language": "zh", "memory": {"mode": "off"}, "react": {}}
    monkeypatch.setattr(interface, "get_config", lambda: values)
    monkeypatch.setattr(config, "get_config", lambda: values)
    return object.__new__(interface.JiuWenSwarm)


def _language(facade, mode, ui_language):
    request = AgentRequest(
        request_id="language-review", session_id="language-review", channel_id="web",
        req_method=ReqMethod.CHAT_SEND,
        params={"query": "Review input", "mode": mode, "ui_language": ui_language},
    )
    _inputs, _memory, turn = facade._build_inputs(request, render_prompt=False)
    return turn.language


def _resolved_language(facade, mode, ui_language, query, session_id="language-review"):
    """Resolve the turn language the way the request entry does, then build."""
    request = AgentRequest(
        request_id=session_id, session_id=session_id, channel_id="web",
        req_method=ReqMethod.CHAT_SEND,
        params={"query": query, "content": query, "mode": mode, "ui_language": ui_language},
    )
    _inputs, _memory, turn = facade._build_inputs(request, render_prompt=False)
    return turn


@pytest.mark.parametrize("mode", ["agent.work.normal", "code.work.normal", "team.work.normal"])
@pytest.mark.parametrize("ui_language, query, expected", [
    ("en", "请用中文回答这个问题。", "zh"),
    ("zh", "Please answer in English.", "en"),
    ("en", "Please answer in English.", "en"),
    ("zh", "请用中文回答。", "zh"),
])
def test_facade_turn_language_follows_query_not_ui_language(
    facade, monkeypatch, mode, ui_language, query, expected
):
    """界面语言只控制界面；UserTurn.language（lead-in）跟随 query。"""
    monkeypatch.setattr(edition, "is_enterprise", lambda: False)
    # 入口解析只读（固化由 chat 回合的记录写入完成）；用独立会话保持用例相互隔离。
    session_id = f"lang-{mode}-{ui_language}-{expected}"
    with bind_preferred_language_memo(user_id=None, language="zh"):
        turn = _resolved_language(
            facade, mode, ui_language, query, session_id=session_id
        )
    assert turn.language == expected


def test_facade_lead_in_matches_turn_language(facade, monkeypatch):
    """模型可见层回归：lead-in 前缀与 content 语种一致。"""
    monkeypatch.setattr(edition, "is_enterprise", lambda: False)
    with bind_preferred_language_memo(user_id=None, language="en"):
        turn = _resolved_language(
            facade, "agent.work.normal", "en", "请用中文回答。",
            session_id="lang-lead-in",
        )
    rendered = turn.render()
    assert rendered.startswith("你收到一条消息")
    assert "请用中文回答。" in rendered


def test_facade_reads_current_tenant_preference_without_sharing_it(facade, monkeypatch):
    """没有模型语言偏好时，回合语言回落到 memo 偏好。"""
    monkeypatch.setattr(edition, "is_enterprise", lambda: True)
    for user, language in [("user-a", "en"), ("user-b", "zh"), ("user-a", "en")]:
        with bind_preferred_language_memo(user_id=user, language=language):
            turn = _resolved_language(
                facade, "agent.work.normal", None, "911 ...",
                session_id=f"lang-pref-{user}-{language}",
            )
            assert turn.language == language


@pytest.mark.asyncio
async def test_cron_envelope_keeps_configured_preference(facade, monkeypatch):
    """系统回合信封语言跟配置偏好，不被回合语言覆盖（CR-11437-03）。"""
    monkeypatch.setattr(edition, "is_enterprise", lambda: True)
    monkeypatch.setattr(
        "jiuwenswarm.enterprise.tenant.tenant_identity.extract_triple",
        lambda _req: ("g", "b", "alice"),
    )

    async def fake_db_get(user_id: str):
        return "zh" if user_id == "alice" else None

    monkeypatch.setattr(
        "jiuwenswarm.enterprise.config.preferred_language._db_get_language",
        fake_db_get,
    )

    request = AgentRequest(
        request_id="lang-cron-envelope", session_id="lang-cron-envelope",
        channel_id="cron", req_method=ReqMethod.CHAT_SEND,
        params={"query": "Please answer in English.", "mode": "agent.work.normal"},
    )
    async with bind_preferred_language(request) as preferred:
        assert preferred == "zh"
        with bind_preferred_language_memo(user_id="alice", language="en"):
            _inputs, _memory, turn = facade._build_inputs(
                request, render_prompt=False
            )
    assert turn.language == "en"
    assert turn.system_language == "zh"
    rendered = turn.render()
    envelope = json.loads(rendered[rendered.index('{"'):])
    # 模型语言偏好未配置（auto）时，系统回合信封跟随内容语言，不再固定界面语言。
    assert envelope["preferred_response_language"] == "en"


def test_app_role_turn_carries_model_preference_envelope(facade, monkeypatch):
    """app_role 非团队：旧 metadata 锁不再生效，模型语言偏好同时进入框架语和信封。"""
    monkeypatch.setattr(edition, "is_enterprise", lambda: False)
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.session.session_metadata.get_session_metadata",
        lambda _session_id, enable_writeback=True: {
            "execution_profile": "app_role",
            "role_instructions": "You are the village chief.",
            "session_language": "en",
        },
    )
    request = AgentRequest(
        request_id="app-role-lang",
        session_id="app-role-lang",
        channel_id="web",
        req_method=ReqMethod.CHAT_SEND,
        params={
            "query": "Please answer in English.",
            "content": "Please answer in English.",
            "mode": "agent.work.normal",
        },
    )
    context = RequestLanguageContext(
        turn_language="en",
        session_lock=None,
        preference_language="en",
        model_response_language="zh",
    )
    with bind_turn_language(user_id=None, context=context):
        _inputs, _memory, turn = facade._build_inputs(request, render_prompt=False)
    assert turn.language == "zh"
    assert turn.envelope_response_language == "zh"
    rendered = turn.render()
    envelope = json.loads(rendered[rendered.index('{"'):])
    assert envelope["preferred_response_language"] == "zh"
    assert rendered.startswith("你收到一条消息")
