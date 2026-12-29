# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from jiuwenswarm.common.execution_guard_messages import (
    localize_execution_guard_user_error,
    localize_parsed_guard_payload,
)
from jiuwenswarm.common.i18n.translate import reset_catalog_cache_for_tests
from jiuwenswarm.enterprise.config.preferred_language import bind_preferred_language_memo


def setup_function() -> None:
    reset_catalog_cache_for_tests()


def test_tool_loop_abort_follows_ui_language():
    english = (
        "[153001] context execution error, reason: "
        "Detected that the model fell into repeated tool calls; "
        "this task has been automatically aborted."
    )
    with bind_preferred_language_memo(user_id=None, language="zh", preference_language="zh"):
        localized = localize_execution_guard_user_error(english)
    assert localized.startswith("[153001] ")
    assert "检测到模型陷入重复工具调用，已自动中止本次任务。" in localized

    chinese = "[153001] 上下文执行错误，原因: 检测到模型陷入重复工具调用，已自动中止本次任务。"
    with bind_preferred_language_memo(user_id=None, language="en", preference_language="en"):
        localized = localize_execution_guard_user_error(chinese)
    assert "Detected that the model fell into repeated tool calls" in localized


def test_repeat_and_timeout_errors_follow_ui_language():
    repeat = (
        "[181001] model call failed, reason: LLM repeated stream output detected: "
        "field=content, unit='abc', repeat_count=54"
    )
    timeout = "[181001] model call failed, reason: LLM stream timeout: stream frame timeout: stage=idle"
    with bind_preferred_language_memo(user_id=None, language="zh", preference_language="zh"):
        assert localize_execution_guard_user_error(repeat) == (
            "[181001] 模型调用失败，原因: 检测到模型重复输出，已停止重试。"
        )
        assert localize_execution_guard_user_error(timeout) == (
            "[181001] 模型调用失败，原因: 模型流式输出超时，已停止重试。"
        )


def test_unrelated_context_execution_error_is_not_rewritten():
    other = (
        "[153001] context execution error, reason: "
        "some other context failure"
    )
    with bind_preferred_language_memo(user_id=None, language="zh", preference_language="zh"):
        assert localize_execution_guard_user_error(other) == other


def test_model_call_failed_without_reason_uses_plain_copy():
    with bind_preferred_language_memo(user_id=None, language="zh", preference_language="zh"):
        assert localize_execution_guard_user_error("[181001] model call failed") == (
            "[181001] 模型调用失败"
        )
        assert localize_execution_guard_user_error("Model call failed") == "模型调用失败"
        assert localize_execution_guard_user_error("模型调用失败") == "模型调用失败"
        assert localize_execution_guard_user_error("[181001] model call failed:") == (
            "[181001] 模型调用失败"
        )

    with bind_preferred_language_memo(user_id=None, language="en", preference_language="en"):
        assert localize_execution_guard_user_error("[181001] model call failed") == (
            "[181001] model call failed"
        )
        assert localize_execution_guard_user_error("模型调用失败") == "model call failed"


def test_chat_error_payload_is_localized():
    payload = {
        "event_type": "chat.error",
        "error": "[181001] model call failed, reason: LLM stream timeout: stream frame timeout",
    }
    with bind_preferred_language_memo(user_id=None, language="zh", preference_language="zh"):
        localized = localize_parsed_guard_payload(payload)
    assert localized["error"] == "[181001] 模型调用失败，原因: 模型流式输出超时，已停止重试。"
    assert payload["error"].startswith("[181001] model call failed")
