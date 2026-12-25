# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Classify failures at the chat boundary, where the model source is known."""

import re
from typing import Any

from jiuwenswarm.common.auth.apig import (
    LOGIN_REQUIRED_CODE,
    QUOTA_EXHAUSTED_CODE,
    RATE_LIMITED_CODE,
    SERVICE_UNAVAILABLE_CODE,
    classify_model_error,
)
from jiuwenswarm.common.auth.login_credentials import session_uses_login_model

FREE_MODEL_ENDPOINT_ERROR = "free_model_endpoint_error"

_HTTP_STATUS = re.compile(
    r"\b(?:http(?:\s+status)?|status(?:[ _-]code)?|error[ _-]code)\s*[:=]?\s*(402|405|429)\b", re.I,
)
_EXHAUSTED = re.compile(
    r"budget[_ ]exceeded|budget has been exceeded|exceededbudget|insufficient[ _-]+(?:balance|quota)"
    r"|balance is exhausted|\barrears\b|quota[_ ](?:has been )?(?:exhausted|used up)|exhausted[_ ]quota"
    r"|exceeded your current quota|out of (?:free )?credits?\b|no (?:free )?credits? (?:left|remaining)"
    r"|(?:免费)?(?:积分|额度|余额)(?:已|已经|都)?(?:用完|用尽|耗尽|不足)|欠费",
    re.I,
)
_MODEL_FAILURE_CODES = ("MODEL_CALL_FAILED", "181001", 181001)
_GENERIC_CODES = (None, "", "execution_error", "round_execution_error", SERVICE_UNAVAILABLE_CODE, *_MODEL_FAILURE_CODES)
_MODEL_FAILURE = re.compile(
    r"^\s*(?:\[Retry \d+/\d+\]\s*)*(?:\[181001\]|model (?:call|invoke) failed\b|模型调用失败[：:])", re.I,
)


def annotate_chat_model_error(payload: dict[str, Any], session_id: str | None) -> None:
    """Refine generic errors from login models while preserving explicit business codes."""
    existing = payload.get("code")
    if payload.get("detail_key") or existing not in _GENERIC_CODES or not session_uses_login_model(session_id):
        return

    diagnostics = [str(payload[key]) for key in ("error", "message", "detail") if payload.get(key)]
    known_model_failure = existing in _MODEL_FAILURE_CODES or (
        existing == SERVICE_UNAVAILABLE_CODE and payload.get("upstream") is True
    )
    if not known_model_failure and not any(_MODEL_FAILURE.match(text) for text in diagnostics):
        return

    diagnostic = "\n".join(diagnostics)
    gateway_code = classify_model_error(diagnostic, login_model=True)
    statuses = set(_HTTP_STATUS.findall(diagnostic))
    exhausted = _EXHAUSTED.search(diagnostic) is not None
    # A payment response with explicit exhaustion evidence can carry a legacy
    # auth code. Otherwise keep APIG authentication failures ahead of status codes.
    if "402" in statuses and exhausted:
        code = QUOTA_EXHAUSTED_CODE
    elif gateway_code == LOGIN_REQUIRED_CODE:
        code = LOGIN_REQUIRED_CODE
    elif "402" in statuses or exhausted:
        code = QUOTA_EXHAUSTED_CODE
    elif "405" in statuses:
        code = FREE_MODEL_ENDPOINT_ERROR
    elif "429" in statuses:
        code = RATE_LIMITED_CODE
    elif gateway_code == QUOTA_EXHAUSTED_CODE:
        # The gateway also matches the bare word "额度". Require exhaustion evidence here.
        return
    else:
        code = gateway_code
    if code:
        payload.update(code=code, upstream=True)
