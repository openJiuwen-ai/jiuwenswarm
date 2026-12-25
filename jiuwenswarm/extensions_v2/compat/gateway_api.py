"""仓内兼容实现的 agent_gateway 协议与扩展辅助符号。

用于在 dev-stable 未引入外部 agent-gateway 包时提供 V2 所需的最小语义。
"""

from __future__ import annotations

import re
from typing import Any

SESSION_ID_MAX_LEN = 80
_SESSION_ID_PATTERN = re.compile(r"^[A-Za-z0-9_](?:[A-Za-z0-9_.-]{0,78}[A-Za-z0-9_])?$")


class InvalidProtocolId(ValueError):
    """Externally supplied identifier violates the wire contract."""


def validate_session_id(value: Any) -> str:
    if not isinstance(value, str):
        raise InvalidProtocolId("session_id must be a string")
    if not value or value != value.strip():
        raise InvalidProtocolId("invalid session_id")
    if len(value) > SESSION_ID_MAX_LEN:
        raise InvalidProtocolId(f"session_id exceeds maximum length {SESSION_ID_MAX_LEN}")
    if _SESSION_ID_PATTERN.fullmatch(value) is None:
        raise InvalidProtocolId("invalid session_id")
    return value


def is_valid_session_id(value: Any) -> bool:
    try:
        validate_session_id(value)
    except InvalidProtocolId:
        return False
    return True
