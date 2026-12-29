# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""内置敏感 KV 脱敏规则对认证头（Bearer/Basic/Token）的回归测试。"""

import pytest

from jiuwenswarm.infrastructure.config import settings
from jiuwenswarm.infrastructure.log_masking.engine import LogMaskingEngine

pytestmark = pytest.mark.skipif(
    not settings.log_masking_enabled,
    reason="log masking is disabled in this environment",
)


@pytest.fixture()
def engine() -> LogMaskingEngine:
    return LogMaskingEngine()


@pytest.mark.parametrize(
    "text",
    [
        "Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.payload.sig",
        "authorization=Bearer eyJhbGciOiJIUzI1NiJ9.payload.sig",
        'Authorization: "Bearer eyJhbGciOiJIUzI1NiJ9.payload.sig"',
        'Authorization: Bearer "eyJhbGciOiJIUzI1NiJ9.payload.sig"',
        "Authorization: Basic 'dXNlcjpwYXNzd29yZA=='",
        "Authorization: Basic dXNlcjpwYXNzd29yZA==",
        "Authorization: Token 9f86d081884c7d659a2feaa0c55ad015",
        'Authorization: Digest username="admin", realm="x", response="abcdef123"',
        "Authorization: Negotiate oWRtaW46",
        "Authorization: NTLM TlRMTVNTUAABAAAAB4IIog==",
        "authorization: bearer eyJhbGciOiJIUzI1NiJ9.payload.sig",
    ],
)
def test_auth_scheme_credentials_are_fully_masked(engine: LogMaskingEngine, text: str) -> None:
    masked = engine.sanitize(text)

    assert "******" in masked
    # 认证方案之后的真实凭据不得残留。
    secrets = (
        "eyJhbGciOiJIUzI1NiJ9",
        "dXNlcjpwYXNzd29yZA",
        "9f86d081884c7d659a2feaa0c55ad015",
        "admin",
        "abcdef123",
        "oWRtaW46",
        "TlRMTVNTUAAB",
    )
    for secret in secrets:
        assert secret not in masked


def test_bearer_scheme_word_is_masked_together_with_token(engine: LogMaskingEngine) -> None:
    masked = engine.sanitize("Authorization: Bearer abc.def.ghi")

    assert "Bearer" not in masked
    assert "abc.def.ghi" not in masked


def test_fingerprint_uses_credential_body_only(engine: LogMaskingEngine) -> None:
    """方案词不参与指纹：带方案与裸凭据、大小写不同的方案都得到同一指纹。"""
    with_scheme = engine.sanitize("Authorization: Bearer abc.def.ghi")
    without_scheme = engine.sanitize("Authorization: abc.def.ghi")
    lowercase_scheme = engine.sanitize("Authorization: bearer abc.def.ghi")

    assert with_scheme == without_scheme == lowercase_scheme


def test_plain_sensitive_values_keep_masking(engine: LogMaskingEngine) -> None:
    masked = engine.sanitize("password=hunter2&api_key=sk-live-123")

    assert "hunter2" not in masked
    assert "sk-live-123" not in masked


def test_multiple_comma_separated_credentials_are_masked(engine: LogMaskingEngine) -> None:
    """RFC 7235 多凭据逗号形态：后续凭据不得逃逸掩码。"""
    masked = engine.sanitize("Authorization: Bearer abc, Bearer def")

    assert "******" in masked
    assert "abc" not in masked
    assert "def" not in masked
    assert "Bearer" not in masked


def test_authorization_masking_matches_production_path(engine: LogMaskingEngine) -> None:
    """engine 层与 common/utils 生产层对同一输入输出一致（含指纹）。"""
    from jiuwenswarm.common.utils import mask_sensitive

    for text in (
        "Authorization: Bearer abc, Bearer def",
        "Authorization: Basic dXNl, NTLM TlRMTVNTUAABAAAAB4IIog==",
        'Authorization: Bearer "eyJ.payload.sig"',
        'Authorization: Digest username="admin", realm="x", response="abcdef123"',
        'Authorization: "Bearer abc123"',
        "Authorization: 'Basic dXNlcjpwYXNzd29yZA=='",
        'authorization="Token abc123"',
        "token=Bearer abc123",
        "api_key=Basic dXNlcjpwYXNzd29yZA==",
        'secret=Digest username="admin", response="abcdef123"',
        "Authorization: Bearer\nnext line password=hunter2",
        'Authorization: Bearer "unterminated\nline2 a=1\nline3 b="2"',
        "api_key=sk-123 status=200 duration=5",
        "api_key=sk-123 and token=abc",
        "token=abc def",
        "token:\n  abc123",
        "api_key:\n  sk-123 status=200",
    ):
        assert engine.sanitize(text) == mask_sensitive(text), text
