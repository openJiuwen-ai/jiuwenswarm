# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Request language survives facade normalization and tenant preference binding."""

import pytest

from jiuwenswarm.common import config
from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.enterprise import edition
from jiuwenswarm.enterprise.config.preferred_language import bind_preferred_language_memo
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
    # 会话语言按首轮固定，每个用例必须用独立会话，否则会继承上一条的取值。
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
    """preferred_response_language 缺失时，回合语言回落到 memo 偏好。"""
    monkeypatch.setattr(edition, "is_enterprise", lambda: True)
    for user, language in [("user-a", "en"), ("user-b", "zh"), ("user-a", "en")]:
        with bind_preferred_language_memo(user_id=user, language=language):
            turn = _resolved_language(
                facade, "agent.work.normal", None, "911 ...",
                session_id=f"lang-pref-{user}-{language}",
            )
            assert turn.language == language
