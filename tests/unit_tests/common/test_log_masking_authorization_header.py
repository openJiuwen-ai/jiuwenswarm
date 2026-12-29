# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""生产日志脱敏路径（common.utils.mask_sensitive）对 authorization 头的回归测试。"""

import pytest

from jiuwenswarm.common.utils import mask_sensitive

_SECRETS = (
    "eyJhbGciOiJIUzI1NiJ9",
    "dXNlcjpwYXNzd29yZA",
    "9f86d081884c7d659a2feaa0c55ad015",
    "abcdef123",
    "oWRtaW46",
)


@pytest.mark.parametrize(
    "text",
    [
        "Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.payload.sig",
        "Authorization: Bearer 9f86d081884c7d659a2feaa0c55ad015a3bf4f1b",
        "authorization=Basic dXNlcjpwYXNzd29yZA==",
        "Authorization: Token 9f86d081884c7d659a2feaa0c55ad015",
        'Authorization: Digest username="admin", realm="x", response="abcdef123"',
        "Authorization: Negotiate oWRtaW46",
        'Authorization: Bearer "eyJhbGciOiJIUzI1NiJ9.payload.sig"',
    ],
)
def test_authorization_credentials_are_masked(text: str) -> None:
    masked = mask_sensitive(text)

    assert "******" in masked
    for secret in _SECRETS:
        assert secret not in masked


def test_authorization_fingerprint_uses_credential_body() -> None:
    """方案词不参与指纹：带方案与裸凭据得到同一指纹。"""
    with_scheme = mask_sensitive("Authorization: Bearer abc.def.ghi")
    without_scheme = mask_sensitive("Authorization: abc.def.ghi")

    assert with_scheme == without_scheme


def test_quoted_authorization_value_keeps_same_fingerprint() -> None:
    with_scheme = mask_sensitive('{"authorization":"Bearer abc.def.ghi"}')
    without_scheme = mask_sensitive('{"authorization":"abc.def.ghi"}')

    assert with_scheme == without_scheme


def test_authorization_outcome_stays_readable() -> None:
    masked = mask_sensitive('{"authorization_outcome":"allow","authorization":"Bearer abc.def.ghi"}')

    assert '"authorization_outcome":"allow"' in masked
    assert "abc.def.ghi" not in masked


@pytest.mark.parametrize(
    "text",
    [
        'Authorization: "Bearer abc123"',
        "Authorization: 'Basic dXNlcjpwYXNzd29yZA=='",
        'authorization="Token abc123"',
    ],
)
def test_whole_quoted_authorization_value_is_masked(text: str) -> None:
    """整值加引号的 authorization 头不能只掩码方案词而残留凭据。"""
    masked = mask_sensitive(text)

    assert "******" in masked
    for secret in ("abc123", "dXNlcjpwYXNzd29yZA"):
        assert secret not in masked


@pytest.mark.parametrize(
    "text",
    [
        "token=Bearer abc123",
        "api_key=Basic dXNlcjpwYXNzd29yZA==",
        'secret=Digest username="admin", response="abcdef123"',
    ],
)
def test_non_authorization_scheme_values_are_masked(text: str) -> None:
    """非 authorization 敏感键的「方案 + 凭据」也要整体掩码。"""
    masked = mask_sensitive(text)

    assert "******" in masked
    for secret in ("abc123", "dXNlcjpwYXNzd29yZA", "admin", "abcdef123"):
        assert secret not in masked


@pytest.mark.parametrize(
    ("text", "kept_lines"),
    [
        ("Authorization: Bearer\nnext line password=hunter2", ["next line password=******"]),
        (
            'Authorization: Bearer "unterminated\nline2 a=1\nline3 b="2"',
            ["line2 a=1", 'line3 b="2"'],
        ),
    ],
)
def test_multiline_authorization_input_preserves_line_structure(text: str, kept_lines: list[str]) -> None:
    """未闭合引号或方案词后换行时只掩码到行尾，不跨行吞掉后续日志。"""
    masked = mask_sensitive(text)

    assert masked.count("\n") == text.count("\n")
    for line in kept_lines:
        assert line in masked
    assert "hunter2" not in masked


@pytest.mark.parametrize(
    ("text", "expected_kept"),
    [
        ("api_key=sk-123 status=200 duration=5", "status=200 duration=5"),
        ("api_key=sk-123 and token=abc", " and "),
        ("token=abc def", "def"),
    ],
)
def test_kv_scheme_branch_does_not_swallow_adjacent_fields(text: str, expected_kept: str) -> None:
    """普通值后的相邻字段不能被误判为「方案 + 凭据」一并吞掉。"""
    masked = mask_sensitive(text)

    assert expected_kept in masked


@pytest.mark.parametrize(
    ("text", "secret", "expected_kept"),
    [
        ("token:\n  abc123", "abc123", "token:"),
        ("api_key:\n  sk-123 status=200", "sk-123", "status=200"),
    ],
)
def test_cross_line_sensitive_kv_is_masked(text: str, secret: str, expected_kept: str) -> None:
    """键与值跨行（多行日志中的 ``token:\\n  abc123``）时值仍要掩码，换行与相邻字段保持不变。"""
    masked = mask_sensitive(text)

    assert secret not in masked
    assert "******" in masked
    assert masked.count("\n") == text.count("\n")
    assert expected_kept in masked
