# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Model-visible copy follows session language, and ``zh`` stays on the Chinese branch."""

from __future__ import annotations


def _has_cjk(text: str) -> bool:
    return any("\u4e00" <= ch <= "\u9fff" for ch in text)


class _PromptBuilder:
    def __init__(self) -> None:
        self.sections: dict = {}

    def add_section(self, section) -> None:
        self.sections[section.name] = section

    def remove_section(self, name: str) -> None:
        self.sections.pop(name, None)


def _load_runtime_prompt_rail():
    """The harness package init can fail once on a circular security import, then succeed."""
    try:
        from jiuwenswarm.agents.harness.common.rails.runtime_prompt_rail import RuntimePromptRail
    except ImportError:
        from jiuwenswarm.agents.harness.common.rails.runtime_prompt_rail import RuntimePromptRail
    return RuntimePromptRail


def test_runtime_prompt_zh_uses_chinese_branch():
    RuntimePromptRail = _load_runtime_prompt_rail()

    rail = RuntimePromptRail(language="zh", channel="cron")
    rail.system_prompt_builder = _PromptBuilder()
    rail._inject_runtime_sections()
    text = rail.system_prompt_builder.sections["shell_and_encoding"].content["cn"]
    assert "运行环境" in text
    assert "Runtime Environment" not in text


def test_runtime_prompt_en_uses_english_branch():
    RuntimePromptRail = _load_runtime_prompt_rail()

    rail = RuntimePromptRail(language="en", channel="cron")
    rail.system_prompt_builder = _PromptBuilder()
    rail._inject_runtime_sections()
    text = rail.system_prompt_builder.sections["shell_and_encoding"].content["en"]
    assert "Runtime Environment" in text
    assert not _has_cjk(text)


def test_avatar_identity_zh_stays_chinese():
    from jiuwenswarm.agents.harness.common.rails.avatar_rail import _build_avatar_prompt

    chinese = _build_avatar_prompt("alice", "zh")
    english = _build_avatar_prompt("alice", "en")
    assert "数字分身" in chinese
    assert "Digital Avatar" not in chinese
    assert "Digital Avatar" in english
    assert not _has_cjk(english)


def test_ask_user_schema_zh_stays_chinese():
    from jiuwenswarm.agents.harness.common.rails.ask_user_rail import StructuredAskUserTool

    chinese = StructuredAskUserTool(language="zh").card.description
    english = StructuredAskUserTool(language="en").card.description
    assert "向用户" in chinese
    assert "Request user input" in english or not _has_cjk(english)
    assert not _has_cjk(english)


def test_session_messaging_and_coding_memory_descriptions_follow_runtime_language():
    from jiuwenswarm.agents.harness.common.tools.session_messaging_toolkit import (
        SessionMessagingToolkit,
    )
    from jiuwenswarm.agents.harness.common.tools.tool_retrieval_toolkits import (
        _TOOL_CATEGORIES,
    )

    english_tools = SessionMessagingToolkit().get_tools("en")
    chinese_tools = SessionMessagingToolkit().get_tools("zh")
    assert english_tools[0].card.description
    assert not _has_cjk(english_tools[0].card.description)
    assert _has_cjk(chinese_tools[0].card.description)

    coding = next(item for item in _TOOL_CATEGORIES if item.path == "coding-memory")
    assert "编码记忆" in coding.description_for("zh")
    assert "编码记忆" in coding.description_for("cn")
    assert "coding memory" in coding.description_for("en").lower()
    assert not _has_cjk(coding.description_for("en"))


def test_send_file_description_follows_runtime_language():
    from jiuwenswarm.agents.harness.common.tools.send_file_to_user import SendFileToolkit

    english = SendFileToolkit("req", "sess", "web").get_tools("en")[0].card.description
    chinese = SendFileToolkit("req", "sess", "web").get_tools("zh")[0].card.description
    assert not _has_cjk(english)
    assert _has_cjk(chinese)


def test_denials_keep_protocol_code_and_localize_the_sentence():
    from jiuwenswarm.agents.harness.common.rails.avatar_rail import _permission_denial
    from jiuwenswarm.agents.harness.common.rails.memory_forbidden_rail import _denial_message

    english_perm = _permission_denial("tools.memory.access_forbidden", "en")
    chinese_perm = _permission_denial("tools.memory.access_forbidden", "zh")
    assert english_perm.startswith("[PERMISSION_DENIED] ")
    assert chinese_perm.startswith("[PERMISSION_DENIED] ")
    assert not _has_cjk(english_perm)
    assert "禁止访问" in chinese_perm

    english_mem = _denial_message("en")
    chinese_mem = _denial_message("cn")
    assert english_mem.startswith("[SENSITIVE_MEMORY_BLOCKED] ")
    assert chinese_mem.startswith("[SENSITIVE_MEMORY_BLOCKED] ")
    assert not _has_cjk(english_mem)
    assert "敏感信息" in chinese_mem


def test_catalog_runtime_language_matches_zh_and_en():
    from jiuwenswarm.common.i18n import resolved_runtime_language, t, to_runtime_language
    from jiuwenswarm.enterprise.config.preferred_language import bind_preferred_language_memo

    chinese = t("plan.approval.rejected", language=to_runtime_language("zh"))
    assert chinese == t("plan.approval.rejected", language="cn")
    assert "用户拒绝" in chinese
    english = t("plan.approval.rejected", language="en")
    assert english == "The user rejected this"
    assert not _has_cjk(english)

    with bind_preferred_language_memo(user_id=None, language="zh", session_language="en"):
        from jiuwenswarm.common.i18n import resolved_turn_language

        assert resolved_turn_language() == "en"
        assert t("plan.approval.rejected", language=resolved_turn_language()) == english


def test_plan_approval_feedback_follows_session_then_preference():
    """Session lock wins over the preference memo."""
    from jiuwenswarm.common.i18n import resolved_turn_language, t
    from jiuwenswarm.enterprise.config.preferred_language import bind_preferred_language_memo

    def feedback(message_id: str) -> str:
        return t(message_id, language=resolved_turn_language())

    with bind_preferred_language_memo(user_id=None, language="en", session_language="zh"):
        assert "用户拒绝" in feedback("plan.approval.rejected")
    with bind_preferred_language_memo(user_id=None, language="zh", session_language="en"):
        assert feedback("plan.approval.rejected") == "The user rejected this"


def test_resolved_runtime_language_ignores_session_lock(monkeypatch):
    """Model runtime language no longer follows the turn / session lock."""
    from jiuwenswarm.common.i18n import resolved_runtime_language, resolved_turn_language
    from jiuwenswarm.enterprise.config.preferred_language import (
        bind_preferred_language_memo,
        bind_runtime_mode,
    )

    monkeypatch.setattr(
        "jiuwenswarm.common.config.get_config",
        lambda: {"preferred_language": "zh", "work_runtime_language": "en"},
    )
    with bind_runtime_mode(mode="agent.work.normal"):
        with bind_preferred_language_memo(user_id=None, language="zh", session_language="zh"):
            assert resolved_runtime_language() == "en"
            assert resolved_turn_language() == "cn"


def test_resolved_ui_language_follows_preference_not_session():
    """User-facing copy stays on the interface language when the turn is locked."""
    from jiuwenswarm.common.execution_guard_messages import (
        localize_execution_guard_user_error,
    )
    from jiuwenswarm.common.i18n import resolved_runtime_language, resolved_ui_language
    from jiuwenswarm.common.model_retry import resolve_ui_runtime_language
    from jiuwenswarm.enterprise.config.preferred_language import (
        bind_preferred_language_memo,
        bind_runtime_mode,
    )

    english = (
        "[153001] context execution error, reason: "
        "Detected that the model fell into repeated tool calls; "
        "this task has been automatically aborted."
    )
    with bind_runtime_mode(mode="agent.work.normal"):
        with bind_preferred_language_memo(
            user_id=None,
            language="en",
            session_language="en",
            preference_language="zh",
        ):
            assert resolved_ui_language() == "zh"
            assert resolved_runtime_language() == "en"
            assert resolve_ui_runtime_language() == "cn"
            localized = localize_execution_guard_user_error(english)
    assert "检测到模型陷入重复工具调用，已自动中止本次任务。" in localized


def test_prefer_mcp_does_not_pin_chinese_when_turn_language_is_missing():
    from jiuwenswarm.server.runtime.agent_adapter.user_turn import UserTurn

    english = UserTurn(
        text="hi",
        channel="web",
        language="",
        files={},
        system_language="en",
        metadata={"prefer_mcp": {"id": "demo"}},
    )._prefer_mcp_field()["prefer_mcp"]
    chinese = UserTurn(
        text="你好",
        channel="web",
        language="zh",
        files={},
        system_language="en",
        metadata={"prefer_mcp": {"id": "demo"}},
    )._prefer_mcp_field()["prefer_mcp"]
    assert "prefer tools" in english
    assert not _has_cjk(english)
    assert "本次任务" in chinese
