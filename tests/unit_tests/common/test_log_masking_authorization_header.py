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
