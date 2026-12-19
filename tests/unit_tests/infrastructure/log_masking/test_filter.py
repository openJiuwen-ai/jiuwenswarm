# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Unit tests for ``SensitiveDataFilter``.

The filter must never block logging, must stay idempotent, and must mask
message, identity, and traceback text on the enterprise path.
"""

from __future__ import annotations

import logging
import sys

import pytest

from jiuwenswarm.infrastructure import config as config_mod
from jiuwenswarm.infrastructure.log_masking import filter as filter_mod
from jiuwenswarm.infrastructure.log_masking.engine import LogMaskingEngine
from jiuwenswarm.infrastructure.log_masking.filter import SensitiveDataFilter
from jiuwenswarm.infrastructure.utils import fingerprint, masked_with_fp


@pytest.fixture(autouse=True)
def _reset_singleton(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(config_mod.settings, "log_masking_enabled", True)
    LogMaskingEngine.reset_for_tests()
    yield
    LogMaskingEngine.reset_for_tests()


def _record(
    msg: str,
    args: tuple[object, ...] = (),
    *,
    exc_info=None,
    level: int = logging.INFO,
) -> logging.LogRecord:
    return logging.LogRecord(
        "test.log_masking", level, __file__, 1, msg, args, exc_info
    )


def _raised_exc_info() -> tuple:
    try:
        raise ValueError("password=topsecret")
    except ValueError:
        return sys.exc_info()


def test_filter_masks_message_and_clears_args() -> None:
    record = _record("password=%s user=%s", ("mySecret", "alice"))

    assert SensitiveDataFilter().filter(record) is True
    assert record.msg == f"password={masked_with_fp('mySecret')} user=alice"
    assert record.args == ()


def test_filter_is_idempotent() -> None:
    engine = LogMaskingEngine.get_instance()
    calls: list[str] = []
    original = engine.sanitize
    engine.sanitize = lambda text: calls.append(text) or original(text)

    try:
        record = _record("password=abc")
        sensitive_filter = SensitiveDataFilter()

        assert sensitive_filter.filter(record) is True
        assert sensitive_filter.filter(record) is True
    finally:
        engine.sanitize = original

    assert len(calls) == 1


def test_filter_never_blocks_logging_when_sanitize_fails() -> None:
    engine = LogMaskingEngine.get_instance()
    original = engine.sanitize

    def _boom(_text: str) -> str:
        raise RuntimeError("sanitize failed")

    engine.sanitize = _boom
    try:
        record = _record("password=abc")
        assert SensitiveDataFilter().filter(record) is True
    finally:
        engine.sanitize = original

    assert record.msg == "password=abc"


def test_filter_keeps_identity_in_community(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(filter_mod, "is_enterprise", lambda: False)
    record = _record("hello")
    record.identity = "user=alice token=abc"
    record.user_id = "alice"

    SensitiveDataFilter().filter(record)

    assert record.identity == "user=alice token=abc"
    assert record.user_id == "alice"


def test_filter_sanitizes_identity_in_enterprise(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(filter_mod, "is_enterprise", lambda: True)
    record = _record("hello")
    record.identity = "user=alice token=abc"
    record.user_id = "alice"

    SensitiveDataFilter().filter(record)

    assert record.identity == f"user=alice token={masked_with_fp('abc')}"
    assert record.user_id == masked_with_fp("alice")


def test_filter_sanitizes_traceback() -> None:
    record = _record("boom", exc_info=_raised_exc_info(), level=logging.ERROR)

    SensitiveDataFilter().filter(record)

    assert record.exc_text is not None
    assert "topsecret" not in record.exc_text
    assert f"(fp:{fingerprint('topsecret')})" in record.exc_text
    assert record.exc_info is None


def test_filter_sanitizes_preexisting_exc_text() -> None:
    record = _record("boom", level=logging.ERROR)
    record.exc_text = "ValueError: password=topsecret"

    SensitiveDataFilter().filter(record)

    assert "topsecret" not in record.exc_text
    assert f"(fp:{fingerprint('topsecret')})" in record.exc_text


def test_filter_skips_already_processed_record() -> None:
    record = _record("password=abc")
    record._jiuwenswarm_log_masking_done = True

    assert SensitiveDataFilter().filter(record) is True
    assert record.msg == "password=abc"


def test_filter_keeps_identity_when_identity_sanitize_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(filter_mod, "is_enterprise", lambda: True)
    engine = LogMaskingEngine.get_instance()
    original = engine.sanitize

    def _boom(_text: str) -> str:
        raise RuntimeError("sanitize failed")

    engine.sanitize = _boom
    try:
        record = _record("hello")
        record.identity = "user=alice token=abc"
        record.user_id = "alice"
        assert SensitiveDataFilter().filter(record) is True
    finally:
        engine.sanitize = original

    assert record.identity == "user=alice token=abc"
    assert record.user_id == "alice"


def test_filter_keeps_traceback_when_traceback_sanitize_fails() -> None:
    engine = LogMaskingEngine.get_instance()
    original = engine.sanitize

    def _boom(_text: str) -> str:
        raise RuntimeError("sanitize failed")

    engine.sanitize = _boom
    try:
        record = _record("boom", exc_info=_raised_exc_info(), level=logging.ERROR)
        assert SensitiveDataFilter().filter(record) is True
    finally:
        engine.sanitize = original

    assert record.exc_text is None
    assert record.exc_info is not None
