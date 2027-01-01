# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""AS preferred_language 每请求 memo + 点查。"""

from __future__ import annotations

import pytest

from jiuwenswarm.enterprise.config import preferred_language as pref


@pytest.mark.asyncio
async def test_bind_prefills_memo_and_sync_resolve_once(monkeypatch):
    monkeypatch.setattr(
        "jiuwenswarm.enterprise.edition.is_enterprise",
        lambda: True,
    )
    calls: list[str] = []

    async def fake_db_get(user_id: str):
        calls.append(user_id)
        if user_id == "alice":
            return "zh"
        return None

    monkeypatch.setattr(pref, "_db_get_language", fake_db_get)
    monkeypatch.setattr(
        "jiuwenswarm.enterprise.tenant.tenant_identity.extract_triple",
        lambda _req: ("g", "b", "alice"),
    )

    async with pref.bind_preferred_language(object()) as lang:
        assert lang == "zh"
        assert pref.resolve_preferred_language() == "zh"
        assert pref.resolve_preferred_language() == "zh"
        # 同轮只点查用户行一次（miss 后再查 default 的路径不走）
        assert calls == ["alice"]

    # 请求结束后 memo 清空，同步 resolve 回退 yaml/en
    monkeypatch.setattr(pref, "_yaml_or_en", lambda: "en")
    assert pref.resolve_preferred_language() == "en"


@pytest.mark.asyncio
async def test_miss_user_falls_back_to_default(monkeypatch):
    monkeypatch.setattr(
        "jiuwenswarm.enterprise.edition.is_enterprise",
        lambda: True,
    )

    async def fake_db_get(user_id: str):
        if user_id == pref.DEFAULT_USER_ID:
            return "en"
        return None

    monkeypatch.setattr(pref, "_db_get_language", fake_db_get)
    monkeypatch.setattr(
        "jiuwenswarm.enterprise.tenant.tenant_identity.extract_triple",
        lambda _req: ("g", "b", "bob"),
    )

    async with pref.bind_preferred_language(object()) as lang:
        assert lang == "en"
        assert pref.resolve_preferred_language() == "en"


@pytest.mark.asyncio
async def test_async_resolve_without_bind_does_not_leak_memo(monkeypatch):
    """未 bind 时允许本调用内写 memo，但返回后必须 reset，避免 worker 脏缓存。"""
    monkeypatch.setattr(
        "jiuwenswarm.enterprise.edition.is_enterprise",
        lambda: True,
    )
    calls: list[str] = []

    async def fake_db_get(user_id: str):
        calls.append(user_id)
        return "zh" if user_id == "carol" else None

    monkeypatch.setattr(pref, "_db_get_language", fake_db_get)
    monkeypatch.setattr(pref, "_yaml_or_en", lambda: "en")

    assert await pref.resolve_preferred_language_async("carol") == "zh"
    # 无外层 bind：第二次仍应点查，且 ContextVar memo 已清空
    assert pref._MEMO_CV.get() is None
    assert await pref.resolve_preferred_language_async("carol") == "zh"
    assert calls == ["carol", "carol"]
    assert pref.resolve_preferred_language() == "en"


def test_personal_edition_reads_yaml(monkeypatch):
    monkeypatch.setattr(
        "jiuwenswarm.enterprise.edition.is_enterprise",
        lambda: False,
    )
    monkeypatch.setattr(pref, "_yaml_or_en", lambda: "zh")
    assert pref.resolve_preferred_language() == "zh"


def test_personal_edition_ignores_memo_and_keeps_yaml(monkeypatch):
    """个人版语言以 yaml 为准；即使 bind 了 memo 也不覆盖（保留既有分叉）。"""
    monkeypatch.setattr(
        "jiuwenswarm.enterprise.edition.is_enterprise",
        lambda: False,
    )
    monkeypatch.setattr(pref, "_yaml_or_en", lambda: "zh")
    with pref.bind_preferred_language_memo(user_id="alice", language="en"):
        assert pref.resolve_preferred_language() == "zh"


def test_bind_memo_sync_helper(monkeypatch):
    monkeypatch.setattr(
        "jiuwenswarm.enterprise.edition.is_enterprise",
        lambda: True,
    )
    with pref.bind_preferred_language_memo(user_id="u1", language="zh"):
        assert pref.resolve_preferred_language() == "zh"
        assert pref.current_preferred_language_user_id() == "u1"


def test_resolved_turn_language_drives_framework_copy(monkeypatch):
    """framework_language_from_params 已删除；回合语言直接绑定 memo 驱动 t()。"""
    from jiuwenswarm.common.i18n import t

    monkeypatch.setattr(
        "jiuwenswarm.enterprise.edition.is_enterprise",
        lambda: True,
    )
    effective = "en"
    with pref.bind_preferred_language_memo(user_id="alice", language=effective):
        assert pref.resolve_preferred_language() == "en"
        assert "silent mode" in t(
            "tools.send_file.silent_forbidden",
            language=effective,
        ).lower()


def test_enterprise_memo_en_overrides_yaml_zh(monkeypatch):
    """UI/user preference memo must win over AS template yaml zh."""
    monkeypatch.setattr(
        "jiuwenswarm.enterprise.edition.is_enterprise",
        lambda: True,
    )
    monkeypatch.setattr(pref, "_yaml_or_en", lambda: "zh")
    with pref.bind_preferred_language_memo(user_id="alice", language="en"):
        assert pref.resolve_preferred_language() == "en"


@pytest.mark.asyncio
async def test_memo_binding_keeps_configured_preference(monkeypatch):
    """memo 绑定不得覆盖配置偏好轨道（系统回合信封语言，CR-11437-03）。"""
    monkeypatch.setattr(
        "jiuwenswarm.enterprise.edition.is_enterprise",
        lambda: True,
    )
    monkeypatch.setattr(
        "jiuwenswarm.enterprise.tenant.tenant_identity.extract_triple",
        lambda _req: ("g", "b", "alice"),
    )

    async def fake_db_get(user_id: str):
        return "zh" if user_id == "alice" else None

    monkeypatch.setattr(pref, "_db_get_language", fake_db_get)

    async with pref.bind_preferred_language(object()) as preferred:
        assert preferred == "zh"
        with pref.bind_preferred_language_memo(user_id="alice", language="en"):
            assert pref.resolve_preferred_language() == "en"
            assert pref.configured_preferred_language() == "zh"


# ---------------------------------------------------------------------------
# resolve_team_notice_language：配额 notice 跟 UI / 偏好，不跟回合 memo
# ---------------------------------------------------------------------------


def test_team_notice_language_prefers_ui_language_over_turn_memo(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Turn memo may be en while the user-facing Web UI is zh."""
    from types import SimpleNamespace

    from jiuwenswarm.common.i18n import t
    from jiuwenswarm.enterprise.team.member_limits import (
        requested_team_size_user_message,
        teammate_quota_user_message,
    )

    monkeypatch.setattr(
        "jiuwenswarm.enterprise.edition.is_enterprise",
        lambda: True,
    )
    request = SimpleNamespace(params={"ui_language": "zh", "content": "Please run."})
    with pref.bind_preferred_language_memo(
        user_id="alice",
        language="en",
        session_language="en",
    ):
        assert pref.resolve_preferred_language() == "en"
        assert pref.resolve_team_notice_language(request) == "zh"
        assert teammate_quota_user_message(
            3, language=pref.resolve_team_notice_language(request)
        ) == t("enterprise.team.teammate_full", language="zh", limit=3)
        assert requested_team_size_user_message(
            4, 3, language=pref.resolve_team_notice_language(request)
        ) == t(
            "enterprise.team.requested_size_over",
            language="zh",
            requested=4,
            limit=3,
        )


def test_team_notice_language_falls_back_to_configured_preference(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    monkeypatch.setattr(
        "jiuwenswarm.enterprise.edition.is_enterprise",
        lambda: True,
    )
    request = SimpleNamespace(params={"content": "Please run the demo."})
    with pref.bind_preferred_language_memo(
        user_id="alice",
        language="en",
        session_language="en",
        preference_language="zh",
    ):
        assert pref.resolve_preferred_language() == "en"
        assert pref.configured_preferred_language() == "zh"
        assert pref.resolve_team_notice_language(request) == "zh"
        assert pref.resolve_team_notice_language(None) == "zh"


def test_team_notice_language_ignores_invalid_ui_language(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    monkeypatch.setattr(pref, "configured_preferred_language", lambda: "en")
    request = SimpleNamespace(params={"ui_language": "fr"})
    assert pref.resolve_team_notice_language(request) == "en"


# ---------------------------------------------------------------------------
# resolve_turn_language_state：会话语言跟随 query
# ---------------------------------------------------------------------------


def test_resolve_turn_language_model_preference_wins():
    from types import SimpleNamespace

    from jiuwenswarm.enterprise.config.preferred_language import resolve_turn_language_state

    req = SimpleNamespace(params={"content": "hello"})
    state = resolve_turn_language_state(
        req, "en", team_session=False, model_response_language="zh",
    )
    assert state.language == "zh"


def test_resolve_turn_language_follows_query_language():
    from types import SimpleNamespace

    from jiuwenswarm.enterprise.config.preferred_language import resolve_turn_language_state

    en = SimpleNamespace(params={"content": "Please run the ARP demo now."})
    zh = SimpleNamespace(params={"content": "请立即执行 ARP 演示。"})
    assert resolve_turn_language_state(en, "zh", team_session=False).language == "en"
    assert resolve_turn_language_state(zh, "en", team_session=False).language == "zh"


def test_resolve_turn_language_query_is_preferred_over_ui_language():
    """界面语言不再参与会话语言决策：query 检测优先于 ui_language/memo。"""
    from types import SimpleNamespace

    from jiuwenswarm.enterprise.config.preferred_language import resolve_turn_language_state

    req = SimpleNamespace(
        params={"ui_language": "en", "content": "请用中文执行。"}
    )
    assert resolve_turn_language_state(req, "en", team_session=False).language == "zh"


def test_resolve_turn_language_undetectable_falls_back_to_preferred():
    from types import SimpleNamespace

    from jiuwenswarm.enterprise.config.preferred_language import resolve_turn_language_state

    req = SimpleNamespace(params={"content": "911 ...!!!"})
    assert resolve_turn_language_state(req, "en", team_session=False).language == "en"
    assert resolve_turn_language_state(
        SimpleNamespace(params={}), "zh", team_session=False,
    ).language == "zh"


def test_resolve_turn_language_ignores_protocol_headers():
    from types import SimpleNamespace

    from jiuwenswarm.enterprise.config.preferred_language import resolve_turn_language_state

    chinese = SimpleNamespace(params={
        "content": "用一下狐狸\n\n[Referenced assets]\n@fox = C:/a/fox.png (image)",
    })
    assert resolve_turn_language_state(chinese, "en", team_session=False).language == "zh"
    upload_only = SimpleNamespace(params={
        "content": "[Uploaded documents]\n@/uploads/a.pdf",
    })
    assert resolve_turn_language_state(upload_only, "en", team_session=False).language == "en"
    assert resolve_turn_language_state(upload_only, "zh", team_session=False).language == "zh"


def test_resolve_turn_language_does_not_mutate_request_params():
    """回合语言解析必须是只读的：不得写回 request.params。

    retry / control-input 会复制 request.params，写回会把上一轮检测结果
    当成「用户显式指定」继承下去。
    """
    from types import SimpleNamespace

    from jiuwenswarm.enterprise.config.preferred_language import resolve_turn_language_state

    req = SimpleNamespace(params={"content": "please run it"})
    assert resolve_turn_language_state(req, "zh", team_session=False).language == "en"
    assert "preferred_response_language" not in req.params


def test_turn_language_state_locks_language_for_omitted_and_auto():
    """偏好为 auto 时已有会话锁不重检 lead-in；偏好为 zh/en 只改 envelope。"""
    from types import SimpleNamespace

    from jiuwenswarm.enterprise.config.preferred_language import resolve_turn_language_state

    request = SimpleNamespace(params={"content": "hello"})
    forced = resolve_turn_language_state(
        request, "en", team_session=True, session_language="en",
        model_response_language="zh",
    )
    assert (forced.language, forced.session, forced.envelope, forced.source) == (
        "en", "en", "zh", "pref_zh",
    )

    forced_en = resolve_turn_language_state(
        request, "en", team_session=True, session_language="zh",
        model_response_language="en",
    )
    assert (forced_en.language, forced_en.session, forced_en.envelope, forced_en.source) == (
        "zh", "zh", "en", "pref_en",
    )

    for token in (None, "auto"):
        state = resolve_turn_language_state(
            SimpleNamespace(params={"content": "请用中文回答这个问题。"}),
            "en",
            team_session=True,
            session_language="en",
            model_response_language=token,
        )
        assert state.language == "en"
        assert state.session == "en"
        assert state.envelope == "auto"
        assert state.source == "session"

    fresh = resolve_turn_language_state(
        SimpleNamespace(params={"content": "请用中文回答这个问题。"}),
        "en",
        team_session=True,
    )
    assert (fresh.language, fresh.session, fresh.envelope, fresh.source) == (
        "zh", "zh", "auto", "detected",
    )


@pytest.mark.parametrize(
    ("content", "session"),
    [
        ("analysis this text" + ("雨" * 116), "en"),
        ("帮我翻译 agent", "zh"),
    ],
)
def test_unlocked_omitted_language_locks_session_to_instruction_span(content, session):
    """无锁且模型语言偏好为 auto：会话锁跟指令段，信封仍是 auto。"""
    from types import SimpleNamespace

    from jiuwenswarm.enterprise.config.preferred_language import resolve_turn_language_state

    request = SimpleNamespace(params={"content": content})
    preferred = "zh" if session == "en" else "en"
    state = resolve_turn_language_state(request, preferred, team_session=True)
    unlocked = resolve_turn_language_state(request, preferred, team_session=False)
    assert unlocked.session is None
    assert unlocked.language == session
    assert unlocked.envelope == "auto"
    assert state.session == session
    assert state.language == session
    assert state.envelope == "auto"
    assert state.source == "detected"
    assert "preferred_response_language" not in request.params


def test_resolve_turn_language_requires_team_session():
    from types import SimpleNamespace

    from jiuwenswarm.enterprise.config.preferred_language import resolve_turn_language_state

    with pytest.raises(TypeError):
        resolve_turn_language_state(SimpleNamespace(params={"content": "hi"}), "zh")


def test_non_team_preference_does_not_persist_a_lock():
    from types import SimpleNamespace

    from jiuwenswarm.enterprise.config.preferred_language import resolve_turn_language_state

    preferred = resolve_turn_language_state(
        SimpleNamespace(params={"content": "hello"}),
        "en",
        team_session=False,
        model_response_language="zh",
    )
    assert (preferred.language, preferred.session, preferred.envelope, preferred.source) == (
        "zh", None, "zh", "pref_zh",
    )

    auto = resolve_turn_language_state(
        SimpleNamespace(params={"content": "hello"}),
        "zh",
        team_session=False,
        model_response_language="auto",
    )
    assert (auto.language, auto.session, auto.envelope, auto.source) == (
        "en", None, "auto", "detected",
    )


def test_undetectable_turn_uses_interface_language():
    from types import SimpleNamespace

    from jiuwenswarm.enterprise.config.preferred_language import resolve_turn_language_state

    short = SimpleNamespace(params={"content": "911 ...!!!"})
    state = resolve_turn_language_state(short, "zh", team_session=False)
    assert (state.language, state.session, state.envelope, state.source) == (
        "zh", None, "auto", "preference",
    )
    detected = resolve_turn_language_state(
        SimpleNamespace(params={"content": "Please continue the report."}),
        "zh",
        team_session=False,
    )
    assert detected.language == "en"
    assert detected.source == "detected"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("user_row", "default_row", "expected"),
    [
        ({"model_response_language": " ZH "}, None, "zh"),
        ({"model_response_language": "auto"}, {"model_response_language": "zh"}, "auto"),
        ({"model_response_language": "fr"}, {"model_response_language": "en"}, "en"),
        (None, {"model_response_language": "zh"}, "zh"),
        ({"model_response_language": ""}, None, "auto"),
        (None, None, "auto"),
    ],
)
async def test_model_response_language_read_priority(
    monkeypatch, user_row, default_row, expected,
):
    """User row wins (even ``auto``); an illegal row is treated as missing."""
    from jiuwenswarm.enterprise.config.effective import db_queries

    monkeypatch.setattr("jiuwenswarm.enterprise.edition.is_enterprise", lambda: True)

    async def list_records(_table, *, filters):
        row = user_row if filters["user_id"] == "u1" else default_row
        return [row] if row else []

    monkeypatch.setattr(db_queries, "list_records", list_records)

    assert await pref.resolve_model_response_language_async("u1") == expected


def test_work_runtime_language_ignores_turn_lock(monkeypatch):
    monkeypatch.setattr(
        "jiuwenswarm.common.config.get_config",
        lambda: {"preferred_language": "zh", "work_runtime_language": "en"},
    )
    with pref.bind_runtime_mode(mode="agent.work.normal"):
        with pref.bind_preferred_language_memo(
            user_id=None, language="zh", session_language="zh", preference_language="zh",
        ):
            assert pref.resolve_runtime_language() == "en"
            assert pref.resolve_turn_runtime_language() == "cn"


def test_enterprise_team_runtime_language_defaults_to_work_config(monkeypatch):
    monkeypatch.setattr("jiuwenswarm.enterprise.edition.is_enterprise", lambda: True)
    monkeypatch.setattr(
        "jiuwenswarm.common.config.get_config",
        lambda: {"preferred_language": "zh", "work_runtime_language": "en"},
    )
    with pref.bind_runtime_mode(mode="team.work.normal"):
        with pref.bind_preferred_language_memo(
            user_id="alice", language="zh", preference_language="zh",
        ):
            assert pref.resolve_runtime_language() == "en"


def test_personal_team_runtime_language_follows_preference(monkeypatch):
    monkeypatch.setattr("jiuwenswarm.enterprise.edition.is_enterprise", lambda: False)
    monkeypatch.setattr(pref, "_yaml_or_en", lambda: "zh")
    monkeypatch.setattr(
        "jiuwenswarm.common.config.get_config",
        lambda: {"preferred_language": "zh", "work_runtime_language": "en"},
    )
    with pref.bind_runtime_mode(mode="team.work.normal"):
        with pref.bind_preferred_language_memo(user_id=None, language="en"):
            assert pref.resolve_runtime_language() == "cn"