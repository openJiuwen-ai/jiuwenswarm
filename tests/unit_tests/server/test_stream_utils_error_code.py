# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Structured error code passthrough on ``chat.error`` frames from stream_utils.

``finish_reason`` / ``error_code`` / ``code`` on an upstream error chunk must be
forwarded as ``code`` so downstream classifiers can map the failure
to a precise error kind instead of falling through to ``unknown`` / OA.05000090.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from jiuwenswarm.server.utils.stream_utils import (
    build_chat_error_event,
    parse_stream_chunk,
)


# ── build_chat_error_event ──────────────────────────────────────────────

def test_forwards_finish_reason_as_code() -> None:
    ev = build_chat_error_event(
        {
            "output": "已达到最大思考轮数",
            "result_type": "error",
            "finish_reason": "max_iterations",
        },
        "已达到最大思考轮数",
    )
    assert ev == {
        "event_type": "chat.error",
        "error": "已达到最大思考轮数",
        "code": "max_iterations",
    }


def test_ignores_placeholder_finish_reason() -> None:
    ev = build_chat_error_event(
        {"output": "x", "result_type": "error", "finish_reason": "null"},
        "x",
    )
    assert "code" not in ev


def test_explicit_code_wins_over_error_code_and_finish_reason() -> None:
    ev = build_chat_error_event(
        {"output": "x", "code": "A", "error_code": "B", "finish_reason": "C"},
        "x",
    )
    assert ev["code"] == "A"


def test_error_code_wins_over_finish_reason() -> None:
    ev = build_chat_error_event(
        {"output": "x", "error_code": "B", "finish_reason": "C"},
        "x",
    )
    assert ev["code"] == "B"


def test_soft_stop_flag_still_sets_code() -> None:
    ev = build_chat_error_event(
        {
            "output": "soft",
            "result_type": "error",
            "finish_reason": "null",
            "soft_stop_recovery_exhausted": True,
        },
        "soft",
    )
    assert ev["code"] == "soft_stop_recovery_exhausted"


def test_no_code_for_plain_error() -> None:
    ev = build_chat_error_event({"output": "x", "result_type": "error"}, "x")
    assert ev == {"event_type": "chat.error", "error": "x"}


def test_non_dict_source_has_no_code() -> None:
    ev = build_chat_error_event("oops", "oops")
    assert ev == {"event_type": "chat.error", "error": "oops"}


# ── parse_stream_chunk (dict / typed / response) ────────────────────────

def test_dict_error_forwards_finish_reason() -> None:
    parsed = parse_stream_chunk(
        {"output": "已达到最大思考轮数", "result_type": "error", "finish_reason": "max_iterations"}
    )
    assert parsed == {
        "event_type": "chat.error",
        "error": "已达到最大思考轮数",
        "code": "max_iterations",
    }


def test_dict_nested_error_forwards_finish_reason() -> None:
    parsed = parse_stream_chunk(
        {
            "output": {
                "output": "已达上限",
                "result_type": "error",
                "finish_reason": "max_iterations",
            }
        }
    )
    assert parsed == {
        "event_type": "chat.error",
        "error": "已达上限",
        "code": "max_iterations",
    }


def test_typed_answer_error_forwards_finish_reason() -> None:
    chunk = SimpleNamespace(
        type="answer",
        payload={
            "output": "已达上限",
            "result_type": "error",
            "finish_reason": "max_iterations",
        },
    )
    assert parse_stream_chunk(chunk) == {
        "event_type": "chat.error",
        "error": "已达上限",
        "code": "max_iterations",
    }


def test_response_error_forwards_finish_reason() -> None:
    chunk = SimpleNamespace(
        request_id="r1",
        payload={
            "output": "已达上限",
            "result_type": "error",
            "finish_reason": "max_iterations",
        },
    )
    assert parse_stream_chunk(chunk) == {
        "event_type": "chat.error",
        "error": "已达上限",
        "code": "max_iterations",
    }


def test_typed_answer_error_without_specific_code_gets_internal_error() -> None:
    chunk = SimpleNamespace(
        type="answer",
        payload={"output": "模型未返回有效内容", "result_type": "error"},
    )
    parsed = parse_stream_chunk(chunk)
    assert parsed == {
        "event_type": "chat.error",
        "error": "模型未返回有效内容",
        "code": "internal_error",
    }


# ── canonical model codes from agent-core ─────────────────────────────────

@pytest.mark.parametrize(
    "canonical_code",
    [
        "model_auth_failed",
        "model_permission_denied",
        "model_content_blocked",
        "model_rate_limited",
        "model_daily_quota_exhausted",
        "model_balance_insufficient",
        "model_usage_quota_exhausted",
        "model_context_length",
        "request_too_large",
        "model_not_found",
        "model_bad_request",
        "model_upstream_unavailable",
        "model_call_failed",
    ],
)
def test_canonical_model_code_passes_through_build_chat_error_event(
    canonical_code: str,
) -> None:
    ev = build_chat_error_event(
        {"output": "模型调用失败", "result_type": "error", "code": canonical_code},
        "模型调用失败",
    )
    assert ev["code"] == canonical_code


def test_canonical_model_code_passes_through_typed_answer_error() -> None:
    chunk = SimpleNamespace(
        type="answer",
        payload={
            "output": "Error code: 401 - invalid token",
            "result_type": "error",
            "code": "model_auth_failed",
        },
    )
    parsed = parse_stream_chunk(chunk)
    assert parsed == {
        "event_type": "chat.error",
        "error": "Error code: 401 - invalid token",
        "code": "model_auth_failed",
    }


def test_deep_stream_parse_passes_canonical_model_code() -> None:
    from jiuwenswarm.server.runtime.agent_adapter.deep.stream_parse import (
        _parse_stream_chunk,
    )

    chunk = SimpleNamespace(
        type="answer",
        payload={
            "output": "Error code: 429 - too many requests",
            "result_type": "error",
            "code": "model_rate_limited",
        },
    )
    parsed = _parse_stream_chunk(chunk)
    assert parsed == {
        "event_type": "chat.error",
        "error": "Error code: 429 - too many requests",
        "code": "model_rate_limited",
    }


def test_exception_with_canonical_details_code_passes_through() -> None:
    class _ModelFailure(Exception):
        def __init__(self) -> None:
            super().__init__("Error code: 403 - forbidden")
            self.details = {"code": "model_permission_denied"}

    ev = build_chat_error_event(
        _ModelFailure(),
        "Error code: 403 - forbidden",
        default_code="internal_error",
    )
    assert ev["code"] == "model_permission_denied"


# ── image_url unsafe 兜底分类 ──────────────────────────────────────────────

_IMAGE_UNSAFE_MSG = (
    "[181001] model call failed, reason: openAI API async stream error: "
    "BadRequestError: Error code: 400 - the content of image_url.url field is unsafe"
)


def test_build_chat_error_event_attaches_image_unsafe_code() -> None:
    ev = build_chat_error_event({}, _IMAGE_UNSAFE_MSG)
    assert ev == {
        "event_type": "chat.error",
        "error": _IMAGE_UNSAFE_MSG,
        "code": "image_url_unsafe",
    }


def test_build_chat_error_event_no_code_for_unrelated_error() -> None:
    ev = build_chat_error_event({}, "some other error")
    assert ev == {"event_type": "chat.error", "error": "some other error"}


def test_remote_service_oom_is_not_classified_as_local_memory() -> None:
    """远端 vLLM / 兼容网关返回 OOM 时不得命中本机内存不足兜底。

    远端 500 的错误正文会原样嵌入模型调用失败的包装文本；若词法兜底泛化匹配
    ``out of memory``，会把远端服务 OOM 误标为 ``local_memory_exhausted`` 并改写
    正文为“清理本机 C 盘”，误导用户与下游分类器。
    """
    msg = (
        "[181001] model call failed, reason: openAI API async stream error: "
        "InternalServerError: Error code: 500 - CUDA out of memory"
    )
    ev = build_chat_error_event({}, msg)
    assert ev == {"event_type": "chat.error", "error": msg}


def _patch_preferred_language(monkeypatch, language: str) -> None:
    monkeypatch.setattr(
        "jiuwenswarm.common.config.get_config",
        lambda: {"preferred_language": language},
    )


def test_build_chat_error_event_localizes_memory_error_to_zh(monkeypatch) -> None:
    _patch_preferred_language(monkeypatch, "cn")
    ev = build_chat_error_event({}, "MemoryError")
    assert ev["code"] == "local_memory_exhausted"
    assert "内存" in ev["error"]
    assert "磁盘空间" in ev["error"]
    assert "C 盘" not in ev["error"]
    assert "C盘" not in ev["error"]


def test_build_chat_error_event_localizes_memory_error_to_en(monkeypatch) -> None:
    _patch_preferred_language(monkeypatch, "en")
    ev = build_chat_error_event({}, "MemoryError")
    assert ev["code"] == "local_memory_exhausted"
    assert "memory" in ev["error"].lower()
    assert "disk" in ev["error"].lower()
    assert "内存" not in ev["error"]
    assert "C 盘" not in ev["error"]


def test_build_chat_error_event_does_not_double_localize_memory_error(
    monkeypatch,
) -> None:
    _patch_preferred_language(monkeypatch, "en")
    first = build_chat_error_event({}, "MemoryError")
    second = build_chat_error_event(
        {"code": "local_memory_exhausted"},
        first["error"],
    )
    assert second["error"] == first["error"]


def test_task_failed_chunk_attaches_image_unsafe_code() -> None:
    chunk = SimpleNamespace(
        type="controller_output",
        payload={"type": "task_failed", "data": [{"text": _IMAGE_UNSAFE_MSG}]},
    )
    parsed = parse_stream_chunk(chunk)
    assert parsed == {
        "event_type": "chat.error",
        "error": _IMAGE_UNSAFE_MSG,
        "code": "image_url_unsafe",
    }


# ── 请求体超限（413）兜底分类 ──────────────────────────────────────────────

# OfficeAce 2026-12-01 E-1201-1113-c19e：8 张幻灯片 PNG base64 后约 16MB，
# 模型网关 413。该帧此前没有结构化 code，host 只能按 errorKind=stream_error
# 归为 OA.05000010「响应中断，可能因为电脑休眠或网络不稳定」。
_REQUEST_TOO_LARGE_MSG = (
    "[181001] model call failed, reason: openAI API async stream error: "
    "APIStatusError: Error code: 413"
)


def test_build_chat_error_event_attaches_request_too_large_code() -> None:
    ev = build_chat_error_event({}, _REQUEST_TOO_LARGE_MSG)
    assert ev == {
        "event_type": "chat.error",
        "error": _REQUEST_TOO_LARGE_MSG,
        "code": "request_too_large",
    }


def test_task_failed_chunk_attaches_request_too_large_code() -> None:
    chunk = SimpleNamespace(
        type="controller_output",
        payload={"type": "task_failed", "data": [{"text": _REQUEST_TOO_LARGE_MSG}]},
    )
    parsed = parse_stream_chunk(chunk)
    assert parsed == {
        "event_type": "chat.error",
        "error": _REQUEST_TOO_LARGE_MSG,
        "code": "request_too_large",
    }


def test_request_too_large_lexical_fallback_does_not_over_reach() -> None:
    """只认 413 / 明确的请求体超限词法；其它 4xx 与普通报错不误判。"""

    assert "code" not in build_chat_error_event({}, "Error code: 400 - bad request")
    assert "code" not in build_chat_error_event({}, "Error code: 429 - rate limited")
    assert "code" not in build_chat_error_event({}, "some other error")


# ── 模型空响应（model_empty_response）兜底分类 ─────────────────────────────

_EMPTY_RESPONSE_TEXT = "模型未返回有效内容（空响应），请重试或检查上下文。"


def test_build_chat_error_event_attaches_model_empty_response_code() -> None:
    ev = build_chat_error_event({}, _EMPTY_RESPONSE_TEXT)
    assert ev == {
        "event_type": "chat.error",
        "error": _EMPTY_RESPONSE_TEXT,
        "code": "model_empty_response",
    }


def test_build_chat_error_event_ignores_stop_finish_reason_for_empty_response() -> None:
    ev = build_chat_error_event({"finish_reason": "stop"}, _EMPTY_RESPONSE_TEXT)
    assert ev == {
        "event_type": "chat.error",
        "error": _EMPTY_RESPONSE_TEXT,
        "code": "model_empty_response",
    }


@pytest.mark.parametrize("finish_reason", ["sensitive", "content_filter"])
def test_build_chat_error_event_preserves_moderation_finish_reason_over_empty_response(
    finish_reason: str,
) -> None:
    ev = build_chat_error_event({"finish_reason": finish_reason}, _EMPTY_RESPONSE_TEXT)
    assert ev == {
        "event_type": "chat.error",
        "error": _EMPTY_RESPONSE_TEXT,
        "code": finish_reason,
    }


def test_build_chat_error_event_drops_stop_finish_reason_on_generic_error() -> None:
    ev = build_chat_error_event({"finish_reason": "stop"}, "some other error")
    assert ev == {"event_type": "chat.error", "error": "some other error"}
    assert "code" not in ev


def test_build_chat_error_event_recognizes_agent_core_empty_response_msg() -> None:
    react_agent_mod = pytest.importorskip("openjiuwen.core.single_agent.agents.react_agent")
    ev = build_chat_error_event({}, react_agent_mod.EMPTY_RESPONSE_MSG)
    assert ev["code"] == "model_empty_response"


# ── 模型 401 不做词法分类 ──────────────────────────────────────────────────
# 未映射的结构化码会覆盖电脑端 relay-claw 对裸 401 的既有分类（OA.05002008 /
# 凭证自愈），所以模型 401 的 chat.error 只保留正文，不附 auth_failed_401。

_MODEL_401_MSG = (
    "[181001] model call failed, reason: openAI API async stream error: "
    "AuthenticationError: Error code: 401"
)


def test_build_chat_error_event_does_not_attach_auth_failed_401_code() -> None:
    ev = build_chat_error_event({}, _MODEL_401_MSG)
    assert ev == {
        "event_type": "chat.error",
        "error": _MODEL_401_MSG,
    }


def test_task_failed_chunk_without_code_gets_internal_error() -> None:
    chunk = SimpleNamespace(
        type="controller_output",
        payload={"type": "task_failed", "data": [{"text": "model invocation failed"}]},
    )
    parsed = parse_stream_chunk(chunk)
    assert parsed == {
        "event_type": "chat.error",
        "error": "model invocation failed",
        "code": "internal_error",
    }


def test_task_failed_chunk_does_not_attach_auth_failed_401_code() -> None:
    chunk = SimpleNamespace(
        type="controller_output",
        payload={"type": "task_failed", "data": [{"text": _MODEL_401_MSG}]},
    )
    parsed = parse_stream_chunk(chunk)
    assert parsed == {
        "event_type": "chat.error",
        "error": _MODEL_401_MSG,
    }


def test_no_auth_failed_401_lexical_fallback_for_non_401_errors() -> None:
    """模型 401 也不加码；400/403/429 和工具侧 unauthorized 仍不加码。"""

    assert "code" not in build_chat_error_event({}, _MODEL_401_MSG)
    assert "code" not in build_chat_error_event({}, "Error code: 400 - bad request")
    assert "code" not in build_chat_error_event({}, "Error code: 403 - forbidden")
    assert "code" not in build_chat_error_event({}, "Error code: 429 - rate limited")
    assert "code" not in build_chat_error_event({}, "some other error")
    # 工具 / MCP / 浏览器返回的 401 会以裸 unauthorized 冒泡到顶层 chat.error，
    # 不能据此把非模型失败归成鉴权失败。
    assert "code" not in build_chat_error_event(
        {}, "MCP tool unauthorized: access denied"
    )
    assert "code" not in build_chat_error_event(
        {}, "Unauthorized access to /tmp/report.csv"
    )


# ── 结构化异常 / 载荷兜底补强 ─────────────────────────────────────────────

class _StructuredError(Exception):
    def __init__(self, message: str, *, details=None, cause=None) -> None:
        super().__init__(message)
        self.details = details
        self.cause = cause


def test_build_chat_error_event_reads_details_code_from_exception() -> None:
    exc = _StructuredError(
        "context loop aborted",
        details={"code": "context_loop_guard_aborted"},
    )
    ev = build_chat_error_event(exc, str(exc))
    assert ev["code"] == "context_loop_guard_aborted"


def test_build_chat_error_event_uses_default_code_when_no_specific_match() -> None:
    ev = build_chat_error_event(
        {}, "model timeout", default_code="skill_turbo_execution_error"
    )
    assert ev == {
        "event_type": "chat.error",
        "error": "model timeout",
        "code": "skill_turbo_execution_error",
    }


def test_build_chat_error_event_recognizes_repeated_output_text() -> None:
    ev = build_chat_error_event(
        {}, "LLM repeated stream output detected: field=content"
    )
    assert ev["code"] == "model_repeated_output"


def test_error_chunk_with_message_payload_keeps_message_and_structured_code() -> None:
    chunk = SimpleNamespace(
        type="error",
        payload={
            "error_type": "context_overflow_circuit_break",
            "message": "上下文持续溢出，自动压缩恢复失败",
            "code": "context_overflow_circuit_break",
        },
    )
    parsed = parse_stream_chunk(chunk)
    assert parsed == {
        "event_type": "chat.error",
        "error": "上下文持续溢出，自动压缩恢复失败",
        "code": "context_overflow_circuit_break",
    }


def test_error_chunk_without_error_key_does_not_stringify_dict() -> None:
    chunk = SimpleNamespace(
        type="error",
        payload={"message": "旧版上游只有 message", "error_details": {"stage": "idle_chunk"}},
    )
    parsed = parse_stream_chunk(chunk)
    assert parsed["error"] == "旧版上游只有 message"
    assert isinstance(parsed["error"], str)
    assert parsed["code"] == "llm_idle_chunk_timeout"


def test_error_chunk_without_any_code_gets_internal_error() -> None:
    chunk = SimpleNamespace(
        type="error",
        payload={"error": "TypeError: unexpected keyword argument"},
    )
    parsed = parse_stream_chunk(chunk)
    assert parsed == {
        "event_type": "chat.error",
        "error": "TypeError: unexpected keyword argument",
        "code": "internal_error",
    }


def test_error_chunk_401_keeps_no_code() -> None:
    message = "Error code: 401 - invalid api key"
    chunk = SimpleNamespace(type="error", payload={"error": message})
    parsed = parse_stream_chunk(chunk)
    assert parsed == {"event_type": "chat.error", "error": message}
    assert "code" not in parsed


def test_default_code_keeps_401_exception_but_lexical_match_wins() -> None:
    from jiuwenswarm.server.utils.stream_utils import default_internal_error_code

    unsafe = "Error code: 400 - image_url content unsafe: flagged by content policy"
    assert build_chat_error_event(
        {},
        unsafe,
        default_code=default_internal_error_code(unsafe),
    )["code"] == "image_url_unsafe"
    generic = build_chat_error_event(
        {},
        "model failed",
        default_code=default_internal_error_code("model failed"),
    )
    assert generic["code"] == "internal_error"
    unauthorized = "Error code: 401 - invalid api key"
    assert "code" not in build_chat_error_event(
        {},
        unauthorized,
        default_code=default_internal_error_code(unauthorized),
    )


def test_legacy_error_type_only_mapping_on_error_chunk_and_exception() -> None:
    chunk = SimpleNamespace(
        type="error",
        payload={"error": "turn stalled", "error_type": "TurnStalled"},
    )
    assert parse_stream_chunk(chunk) == {
        "event_type": "chat.error",
        "error": "turn stalled",
        "code": "turn_stalled",
    }
    overflow_chunk = SimpleNamespace(
        type="error",
        payload={
            "error": "上下文持续溢出",
            "error_type": "context_overflow_circuit_break",
        },
    )
    assert parse_stream_chunk(overflow_chunk)["code"] == "context_overflow_circuit_break"

    class _LegacyTypeError(Exception):
        error_type = "TurnStalled"

    exc = _LegacyTypeError("turn stalled")
    assert build_chat_error_event(exc, str(exc))["code"] == "turn_stalled"

