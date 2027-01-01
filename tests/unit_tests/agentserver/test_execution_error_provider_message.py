# -*- coding: utf-8 -*-
"""Round-failure message extraction for wrapped provider errors.

The deep adapter's ``_execution_error_payload`` receives the whole wrapped
model-call failure (``[181001] model call failed, reason: ... RateLimitError:
Error code: 429 - {...}``) verbatim from the Core round layer. The embedded
provider body carries the human-readable ``error.message``; these tests pin
the extraction (and its fallbacks) so users never see the raw SDK dump while
body-less wrapped texts keep the prefix the frontend keys display notices on.
"""
from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
    ERROR_EVENT_TYPE,
    JiuWenSwarmDeepAdapter,
)

WRAPPED_429 = (
    "[181001] model call failed, reason: openAI API async stream error: "
    "RateLimitError: Error code: 429 - "
    "{'error': {'code': 'QUOTA_EXCEEDED', "
    "'message': '使用时段额度已用尽，18:41 后恢复', "
    "'request_id': 'req-mock-429-001'}}"
)

WRAPPED_429_JSON = (
    "[181001] model call failed, reason: Error code: 429 - "
    "{\"error\": {\"message\": \"Rate limit reached: limit 10, window 1m\"}}"
)

WRAPPED_429_RETRY = (
    "[Retry 2/3] [181001] model call failed, reason: Error code: 429 - "
    "{'error': {'message': 'using-period quota exhausted, retry after 18:41'}}"
)


def _run(payload):
    return JiuWenSwarmDeepAdapter._execution_error_payload(payload, session_id=None)


def test_provider_body_message_extracted_over_wrapped_text():
    """repr-style body with a non-final message field still extracts cleanly."""
    payload = {
        "code": "round_execution_error",
        "message": WRAPPED_429,
        "goal": None,
    }
    result = _run(payload)
    assert result["message"] == "使用时段额度已用尽，18:41 后恢复"
    # the rest of the wire contract stays untouched
    assert result["code"] == "round_execution_error"
    assert result["goal"] is None
    assert result["event_type"] == ERROR_EVENT_TYPE


def test_json_body_message_extracted():
    """JSON double-quote bodies parse too, commas inside messages included."""
    payload = {
        "code": "round_execution_error",
        "message": WRAPPED_429_JSON,
        "goal": None,
    }
    result = _run(payload)
    assert result["message"] == "Rate limit reached: limit 10, window 1m"


def test_retry_prefix_still_extracts():
    """[Retry n/m] markers match, same as model_failure_summary conventions."""
    payload = {
        "code": "round_execution_error",
        "message": WRAPPED_429_RETRY,
        "goal": None,
    }
    result = _run(payload)
    assert result["message"] == "using-period quota exhausted, retry after 18:41"


def test_malformed_body_falls_back_to_summary():
    """Unhashable dict keys (TypeError) degrade to the summary, no escape."""
    payload = {
        "code": "round_execution_error",
        "message": "[181001] model call failed, reason: Error code: 429 - {{'k': 1}: 'v'}",
        "goal": None,
    }
    result = _run(payload)
    message = result["message"]
    assert "{" not in message
    assert message


def test_unparseable_body_falls_back_to_summary():
    """A body that literal_eval rejects degrades to the sanitized summary."""
    payload = {
        "code": "round_execution_error",
        "message": "[181001] model call failed, reason: Error code: 500 - {broken: body}",
        "goal": None,
    }
    result = _run(payload)
    message = result["message"]
    # summary truncates before the raw body and stays within one line
    assert "{" not in message
    assert len(message) <= 160
    assert message


def test_wrapped_text_without_body_keeps_original_prefix():
    """Body-less wrapped texts stay verbatim: the frontend display notices
    (e.g. the model output limit key) match on the [181001] prefix."""
    payload = {
        "code": "round_execution_error",
        "message": (
            "[181001] model call failed, reason: model hit its output limit "
            "(finish_reason=length, output_tokens=256) before completing the response"
        ),
        "goal": None,
    }
    result = _run(payload)
    assert result["message"].startswith("[181001] model call failed, reason:")


def test_plain_business_message_untouched():
    """Messages outside the model-failure wrapper keep their original text."""
    payload = {
        "code": "round_execution_error",
        "message": "some business failure",
        "goal": None,
    }
    result = _run(payload)
    assert result["message"] == "some business failure"


def test_placeholder_with_error_field_still_summarized():
    """The existing placeholder branch (message generic + error detail) holds."""
    payload = {
        "code": "round_execution_error",
        "message": "execution error",
        "error": "[181001] model call failed, reason: boom happened here",
        "goal": None,
    }
    result = _run(payload)
    assert result["message"] == "boom happened here"
