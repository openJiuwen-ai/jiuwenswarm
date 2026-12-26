"""Regressions for credentials embedded in connection-string URLs (issue #8755)."""

import json
import time

import pytest

from jiuwenswarm.common import utils


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (
            "postgresql://private-user:private-password@db/shop",
            "postgresql://private-user:"
            + utils._masked_with_fp("private-password")
            + "@db/shop",
        ),
        (
            "postgresql://private-user:private-password@db.example.com/shop",
            "postgresql://private-user:"
            + utils._masked_with_fp("private-password")
            + "@db.example.com/shop",
        ),
        (
            "jdbc:postgresql://private-user:private-password@db/shop",
            "jdbc:postgresql://private-user:"
            + utils._masked_with_fp("private-password")
            + "@db/shop",
        ),
        (
            "mysql://root:pwd@127.0.0.1:3306/x",
            "mysql://root:" + utils._masked_with_fp("pwd") + "@127.0.0.1:3306/x",
        ),
        (
            "postgresql://svc:p%3Ass:word@db/shop",
            "postgresql://svc:" + utils._masked_with_fp("p%3Ass:word") + "@db/shop",
        ),
        (
            'postgresql://user:p"ss@db/shop',
            "postgresql://user:" + utils._masked_with_fp('p"ss') + "@db/shop",
        ),
        (
            "postgresql://user:p'ss@db/shop",
            "postgresql://user:" + utils._masked_with_fp("p'ss") + "@db/shop",
        ),
        (
            r"postgresql://user:p\ss@db/shop",
            "postgresql://user:" + utils._masked_with_fp(r"p\ss") + "@db/shop",
        ),
        (
            "postgresql://user:p[ss]@db/shop",
            "postgresql://user:" + utils._masked_with_fp("p[ss]") + "@db/shop",
        ),
        (
            "postgresql://user:p{ss}@db/shop",
            "postgresql://user:" + utils._masked_with_fp("p{ss}") + "@db/shop",
        ),
    ],
)
def test_url_embedded_password_is_masked_with_fingerprint(raw: str, expected: str):
    sanitized = utils._sanitize_log_text(raw)

    assert sanitized == expected
    assert "private-password" not in sanitized
    assert "pwd@" not in sanitized


def test_url_credential_inside_json_error_is_masked():
    raw = json.dumps(
        {"error": "connect failed: postgresql://private-user:private-password@db/shop"}
    )

    sanitized = json.loads(utils._sanitize_log_text(raw))

    assert sanitized["error"] == (
        "connect failed: postgresql://private-user:"
        + utils._masked_with_fp("private-password")
        + "@db/shop"
    )
    assert "private-password" not in json.dumps(sanitized)


def test_url_credential_with_json_special_chars_is_masked():
    password = 'p"a\\ss[1]{2}\''
    raw = json.dumps({"dsn": f"postgresql://private-user:{password}@db/shop"})

    sanitized = json.loads(utils._sanitize_log_text(raw))

    assert sanitized["dsn"] == (
        "postgresql://private-user:" + utils._masked_with_fp(password) + "@db/shop"
    )
    assert password not in json.dumps(sanitized)


@pytest.mark.parametrize(
    "password",
    ['p"a\\ss[1]{2}\'', 'p"a[1]ss', r"p\ss[1]", "p'ss[1]"],
)
def test_url_credential_with_json_like_password_in_plain_text_is_masked(password: str):
    raw = f"postgresql://private-user:{password}@db/shop"

    sanitized = utils._sanitize_log_text(raw)

    assert sanitized == (
        "postgresql://private-user:" + utils._masked_with_fp(password) + "@db/shop"
    )


def test_url_like_text_in_separate_json_fields_is_not_cross_masked():
    payload = {"a": "foo://user:pass", "b": "x@y"}
    raw = json.dumps(payload)

    assert json.loads(utils._sanitize_log_text(raw)) == payload


def test_url_like_text_in_nested_json_string_is_not_cross_masked():
    nested = {"a": "foo://user:pass", "b": "x@y"}
    raw = json.dumps({"message": json.dumps(nested)})

    sanitized = json.loads(utils._sanitize_log_text(raw))

    assert json.loads(sanitized["message"]) == nested


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (
            "redis://:private-password@cache-host:6379/0",
            "redis://:" + utils._masked_with_fp("private-password") + "@cache-host:6379/0",
        ),
        (
            "jdbc:postgresql://:private-password@db/shop",
            "jdbc:postgresql://:" + utils._masked_with_fp("private-password") + "@db/shop",
        ),
    ],
)
def test_url_credential_without_username_is_masked(raw: str, expected: str):
    sanitized = utils._sanitize_log_text(raw)

    assert sanitized == expected
    assert "private-password" not in sanitized


def test_multiple_url_credentials_and_kv_are_masked():
    raw = (
        "主库 postgresql://alice:db-secret@db:5432/shop "
        "备库 mysql://root:backup-secret@127.0.0.1:3306/shop "
        "api_key=local-secret"
    )

    sanitized = utils._sanitize_log_text(raw)

    assert sanitized == (
        "主库 postgresql://alice:" + utils._masked_with_fp("db-secret") + "@db:5432/shop "
        "备库 mysql://root:" + utils._masked_with_fp("backup-secret") + "@127.0.0.1:3306/shop "
        "api_key=" + utils._masked_with_fp("local-secret")
    )
    assert "db-secret" not in sanitized
    assert "backup-secret" not in sanitized
    assert "local-secret" not in sanitized


def test_url_credential_masking_is_idempotent():
    raw = "postgresql://private-user:private-password@db/shop"

    once = utils._sanitize_log_text(raw)

    assert utils._sanitize_log_text(once) == once


@pytest.mark.parametrize(
    "raw",
    [
        "redis://readonly@cache-host:6379/0",
        "https://example.invalid/docs?next=1",
        "会议纪要：10:30 在 @team 频道同步，链接 https://example.invalid/docs",
    ],
)
def test_url_without_password_and_plain_text_are_unchanged(raw: str):
    assert utils._sanitize_log_text(raw) == raw


@pytest.mark.parametrize(
    ("scheme", "username", "password", "masked"),
    [
        ("a" * 32, "u", "pw", True),
        ("a" * 33, "u", "pw", False),
        ("pg", "u" * 256, "pw", True),
        ("pg", "u" * 257, "pw", False),
        ("pg", "u", "p" * 512, True),
        ("pg", "u", "p" * 513, False),
    ],
)
def test_url_credential_segment_length_caps(
    scheme: str, username: str, password: str, masked: bool
):
    raw = f"{scheme}://{username}:{password}@db/shop"

    sanitized = utils._sanitize_log_text(raw)

    if masked:
        assert sanitized == (
            f"{scheme}://{username}:{utils._masked_with_fp(password)}@db/shop"
        )
    else:
        assert sanitized == raw


def test_url_credential_masking_scales_linearly_on_long_segments():
    def build(size: int) -> str:
        return " ".join(
            [
                "postgresql://user:" + "p" * size + "@db/shop",
                "postgresql://" + "u" * size + ":password@db/shop",
                "s" * size + "://user:password@db/shop",
            ]
        )

    def cpu_seconds(raw: str) -> float:
        started = time.process_time()
        for _ in range(3):
            assert utils._sanitize_log_text(raw) == raw
        return time.process_time() - started

    small_cpu = cpu_seconds(build(10_000))
    large_cpu = cpu_seconds(build(100_000))

    # 10x input should stay roughly 10x linear work; quadratic backtracking is ~100x.
    # Use process CPU time instead of wall-clock timeout so busy CI hosts do not flake.
    assert large_cpu < max(small_cpu, 0.01) * 40, (
        f"URL credential masking scaled superlinearly: {small_cpu:.4f}s -> {large_cpu:.4f}s"
    )
