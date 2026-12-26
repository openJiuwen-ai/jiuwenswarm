# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Reasoning text loses its secrets on the way to a display surface."""

from __future__ import annotations

import random

import pytest

from jiuwenswarm.common.config import (
    REASONING_SECRET_MASK_ENABLED_ENV_VAR,
    get_reasoning_secret_mask_enabled,
)
from jiuwenswarm.common.reasoning_secret_mask import (
    MASK_STARS,
    ReasoningSecretStreamMasker,
    mask_reasoning_record,
    mask_reasoning_text,
    reasoning_secret_mask_enabled,
    reset_reasoning_secret_mask_cache,
)

JWT = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dBjftJeZ4CVPmB92KZuh"
GITHUB_TOKEN = "ghp_" + "abcdefghijklmnopqrstuvwxyz0123456789"
GOOGLE_KEY = "AIza" + "SyA1234567890abcdefghijklmnopqrstuv"
PRIVATE_KEY = (
    "-----BEGIN RSA PRIVATE KEY-----\nMIIEowIBAAKCAQEA0Z3VS5Jcd2lu\n"
    "k0wJzP3hlr0Xhg1WwE5Bh2/yrTZRqIq1\n-----END RSA PRIVATE KEY-----"
)

SECRET_CASES = [
    ("password: Abc12345xy", "password: " + MASK_STARS),
    ("password：zAbc123 也要用", "password：" + MASK_STARS + " 也要用"),
    ("db_password=hunter2;", "db_password=" + MASK_STARS + ";"),
    ("--password=secret-value", "--password=" + MASK_STARS),
    ('"password": "P@ss w0rd!", "next": 1', '"password": "' + MASK_STARS + '", "next": 1'),
    ("client_secret: Abc12345xy", "client_secret: " + MASK_STARS),
    ("x-api-key: abc123def456", "x-api-key: " + MASK_STARS),
    ("登录密码是 Abc12345xy，开始。", "登录密码是 " + MASK_STARS + "，开始。"),
    ("口令: 123456 生效。", "口令: " + MASK_STARS + " 生效。"),
    ("Authorization: Bearer " + JWT, "Authorization: Bearer " + MASK_STARS),
    ("Authorization: Basic dXNlcjpwYXNzd29yZA==", "Authorization: Basic " + MASK_STARS),
    ("mysql://root:pw@db.example.com:3306/db", "mysql://root:" + MASK_STARS + "@db.example.com:3306/db"),
    ("redis://:Abc123456@redis-host:6379/0", "redis://:" + MASK_STARS + "@redis-host:6379/0"),
    ("https://" + "t" * 40 + "@api.example.com/v1", "https://" + MASK_STARS + "@api.example.com/v1"),
    ("key file:\n" + PRIVATE_KEY + "\nend", "key file:\n" + MASK_STARS + "\nend"),
    ("-----BEGIN PRIVATE KEY-----", MASK_STARS),
    # Credentials and PII keep a short head and tail.
    ("值 sk-abcdefghijklmnop1234 结束", "值 sk-" + MASK_STARS + "1234 结束"),
    ("值 " + JWT + " 结束", "值 eyJ" + MASK_STARS + "KZuh 结束"),
    ("值 AKIAIOSFODNN7EXAMPLE 结束", "值 AKI" + MASK_STARS + "MPLE 结束"),
    ("值 LTAI5tExample123456 结束", "值 LTA" + MASK_STARS + "3456 结束"),
    ("值 " + GITHUB_TOKEN + " 结束", "值 ghp" + MASK_STARS + "6789 结束"),
    ("值 xoxb-123456789-abcdefghij 结束", "值 xox" + MASK_STARS + "ghij 结束"),
    ("值 " + GOOGLE_KEY + " 结束", "值 AIz" + MASK_STARS + "stuv 结束"),
    ("联系 ops@example.com 确认。", "联系 ops" + MASK_STARS + ".com 确认。"),
    ("手机 13812345678，联系他。", "手机 138" + MASK_STARS + "5678，联系他。"),
    ("身份证 110101199003074258 录入。", "身份证 110" + MASK_STARS + "4258 录入。"),
]
PLAIN_CASES = [
    "mysql://root:pw",
    "https://localhost:8080/path",
    "token_count: 42",
    "password_policy: strong",
    "pwd: /home/user/project",
    "password = getpass()",
    "password: DB_PASSWORD",
    "password: ${DB_PASSWORD}",
    "password: <your-password>",
    "password: null",
    "密码是用于登录的，不是别的。",
    "basic authentication is supported",
    "138123456789012",
]


@pytest.fixture(autouse=True)
def fresh_switch_cache(monkeypatch):
    monkeypatch.delenv(REASONING_SECRET_MASK_ENABLED_ENV_VAR, raising=False)
    reset_reasoning_secret_mask_cache()
    yield
    reset_reasoning_secret_mask_cache()


def stream(text: str, sizes: list[int]) -> str:
    """Feed ``text`` through a stream masker in chunks of the given sizes."""
    masker = ReasoningSecretStreamMasker()
    released: list[str] = []
    index = 0
    step = 0
    while index < len(text):
        size = sizes[step % len(sizes)]
        released.append(masker.push(text[index:index + size]))
        index += size
        step += 1
    released.append(masker.finish())
    return "".join(released)


@pytest.mark.parametrize(
    "source, expected",
    SECRET_CASES + [(case, case) for case in PLAIN_CASES],
)
def test_complete_text_hides_secrets_and_keeps_plain_text(source, expected):
    assert mask_reasoning_text(source) == expected
    assert mask_reasoning_text(None) is None


# Rejected while complete, but a prefix of them looks like a real secret.
NEAR_SECRET_CASES = []
for _case in PLAIN_CASES:
    if _case.startswith(("password", "pwd", "密码")):
        NEAR_SECRET_CASES.append(_case + " 结束")


@pytest.mark.parametrize(
    "text",
    [source for source, _expected in SECRET_CASES]
    + NEAR_SECRET_CASES
    + ["-----BEGIN " + name + "\nMIIEow" for name in ("", "RSA", "OPENSSH ")]
    + ["password: Abc", "sk-", "mysql://root:pw@"]
    + ["普通文本没有秘密，只用来确认分块输出与整段输出完全一致。" * 8],
)
@pytest.mark.parametrize("sizes", [[1], [3], [13], [40], [48], [49], [200], [48, 1, 40], [7, 33, 2]])
def test_streamed_masking_equals_complete_masking(text, sizes):
    assert stream(text, sizes) == mask_reasoning_text(text)


# The part of each secret that no display rule ever shows.
HIDDEN_MARKERS = (
    "Abc12345xy", "zXc987vbn", "Root123456", "abcdefgh", "hbGciOiJIUzI1NiJ9",
    "abcdefghijklm", "MIIEowIBAAKCAQEA", "example", "2345",
)


def test_streamed_masking_equals_complete_masking_for_random_text():
    rng = random.Random(1226)
    fragments = [
        "password: Abc12345xy", "密码是 zXc987vbn", "password: ${DB_PASSWORD}", "password = getpass()",
        "token_count: 42", "mysql://root:Root123456@db.internal:3306/app", "http://localhost:8080/health",
        "ops@example.com", "13812345678", "sk-abcdefghijklmnop1234", JWT, GITHUB_TOKEN, PRIVATE_KEY,
        "先读取配置文件", "然后调用接口", "the model reasons about the task",
    ]
    for separators in ([" ", "，", "\n", "；", " and ", " - "], [" ", ""]):
        for _ in range(300):
            text = "".join(
                fragment + rng.choice(separators) for fragment in rng.sample(fragments, rng.randint(1, 8))
            )
            sizes = [rng.randint(1, 70) for _ in range(6)]
            expected = mask_reasoning_text(text)
            actual = stream(text, sizes)
            if "" not in separators:
                assert actual == expected, (text, sizes)
            # Whatever the complete text hides never shows up while streaming.
            for marker in HIDDEN_MARKERS:
                if marker not in expected:
                    assert marker not in actual, (text, sizes, marker)


def test_stream_holds_a_secret_until_it_is_complete():
    masker = ReasoningSecretStreamMasker()

    assert masker.push("先登录，password: Abc") == ""
    assert masker.push("c12345xy，再查询。") == ""
    assert masker.finish() == "先登录，password: " + MASK_STARS + "，再查询。"


def test_stream_closes_an_oversized_secret_by_force():
    masker = ReasoningSecretStreamMasker()

    assert masker.push("password: " + "p" * 2100) == "password: " + MASK_STARS
    assert masker.push("p" * 900) == ""
    assert masker.push(" 结束") == ""
    assert masker.finish() == " 结束"


def test_record_is_masked_on_a_copy_and_only_where_reasoning_lives(monkeypatch):
    monkeypatch.setenv(REASONING_SECRET_MASK_ENABLED_ENV_VAR, "1")
    record = {
        "event_type": "chat.final", "content": "密码是 Abc12345xy。",
        "reasoning_content": "密码是 Abc12345xy。",
    }

    masked = mask_reasoning_record(record)

    assert masked["content"] == "密码是 Abc12345xy。"
    assert masked["reasoning_content"] == "密码是 " + MASK_STARS + "。"
    assert record["reasoning_content"] == "密码是 Abc12345xy。"
    user = {"role": "user", "event_type": "chat.reasoning", "content": "password: Abc12345xy"}
    assert mask_reasoning_record(user) is user
    plain = {"event_type": "chat.reasoning", "content": "普通思考"}
    assert mask_reasoning_record(plain) is plain
    assert mask_reasoning_record(masked) == masked


@pytest.mark.parametrize(
    "env, config, expected",
    [
        (None, None, False),
        (None, {"reasoning_secret_mask": None}, False),
        (None, {"reasoning_secret_mask": {"enabled": True}}, True),
        (None, {"reasoning_secret_mask": {"enabled": "false"}}, False),
        # A blank value hands the decision back to the configuration.
        ("", {"reasoning_secret_mask": {"enabled": False}}, False),
        ("", {"reasoning_secret_mask": {"enabled": True}}, True),
        # The environment wins over the configuration.
        ("1", {"reasoning_secret_mask": {"enabled": False}}, True),
        ("0", {"reasoning_secret_mask": {"enabled": True}}, False),
        ("maybe", {"reasoning_secret_mask": {"enabled": True}}, False),
    ],
)
def test_switch_is_off_unless_turned_on_and_the_environment_wins(monkeypatch, env, config, expected):
    if env is None:
        monkeypatch.delenv(REASONING_SECRET_MASK_ENABLED_ENV_VAR, raising=False)
    else:
        monkeypatch.setenv(REASONING_SECRET_MASK_ENABLED_ENV_VAR, env)
    assert get_reasoning_secret_mask_enabled(config) is expected


def test_switch_reads_no_config_while_the_environment_decides(monkeypatch):
    def unexpected():
        raise AssertionError("the config must not be read while the environment decides")

    monkeypatch.setenv(REASONING_SECRET_MASK_ENABLED_ENV_VAR, "true")
    monkeypatch.setattr("jiuwenswarm.common.config.get_config", unexpected)
    assert get_reasoning_secret_mask_enabled() is True
    monkeypatch.delenv(REASONING_SECRET_MASK_ENABLED_ENV_VAR)
    monkeypatch.setattr(
        "jiuwenswarm.common.config.get_config", lambda: {"reasoning_secret_mask": {"enabled": True}}
    )
    assert get_reasoning_secret_mask_enabled() is True


def test_unreadable_config_keeps_masking_off(monkeypatch):
    def broken_config():
        raise OSError("config unavailable")

    monkeypatch.setattr("jiuwenswarm.common.config.get_config", broken_config)
    record = {"event_type": "chat.reasoning", "content": "password: Abc12345xy"}

    assert reasoning_secret_mask_enabled() is False
    assert mask_reasoning_record(record) is record
