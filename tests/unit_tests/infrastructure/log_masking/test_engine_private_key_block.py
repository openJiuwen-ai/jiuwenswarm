"""PEM private key blocks are masked by the built-in log masking rules."""

import logging

import pytest

from jiuwenswarm.common import utils
from jiuwenswarm.infrastructure.config import settings
from jiuwenswarm.infrastructure.log_masking import LogMaskingEngine, SensitiveDataFilter
from jiuwenswarm.infrastructure.log_masking import engine as engine_module


def _pem_marker(kind: str, label: str) -> str:
    """Return a PEM armor marker, e.g. the BEGIN line of a private key block."""
    return f"-----{kind} {label}-----"


def _fake_private_key_block(label: str = "RSA PRIVATE KEY") -> tuple[str, str]:
    """Build a fake PEM block and return it together with its body (not key material)."""
    body = "\n".join(f"fake-body-line-{index}-" + "QUJDREVG" * 4 for index in range(3))
    block = _pem_marker("BEGIN", label) + "\n" + body + "\n" + _pem_marker("END", label) + "\n"
    return block, body


@pytest.fixture
def masking_engine(monkeypatch):
    monkeypatch.setattr(settings, "log_masking_enabled", True)
    LogMaskingEngine.reset_for_tests()
    yield LogMaskingEngine()
    LogMaskingEngine.reset_for_tests()


def test_private_key_rule_is_builtin_and_runs_before_pii_rules():
    rules = {rule.rule_id: rule for rule in LogMaskingEngine.compiled_default_rules()}

    assert rules["builtin_pem_private_key"].with_fingerprint is True
    assert rules["builtin_data_image"].priority < rules["builtin_pem_private_key"].priority
    assert rules["builtin_pem_private_key"].priority < rules["builtin_email"].priority


def test_private_key_rule_pattern_matches_the_shared_sanitizer():
    # The engine keeps its own copy so it stays importable without jiuwenswarm.common.
    assert engine_module._PEM_PRIVATE_KEY_BLOCK_PATTERN.pattern == utils._PEM_PRIVATE_KEY_BLOCK_PATTERN.pattern


@pytest.mark.parametrize("shape", ["multiline", "single_line", "escaped_string", "without_end_marker"])
def test_engine_masks_private_key_block_like_the_shared_sanitizer(masking_engine, shape: str):
    block, body = _fake_private_key_block()
    if shape == "multiline":
        text = "request body:\n" + block + "status=ok"
    elif shape == "single_line":
        text = _pem_marker("BEGIN", "PRIVATE KEY") + body.replace("\n", "")
        text += _pem_marker("END", "PRIVATE KEY") + " tail"
    elif shape == "escaped_string":
        text = "payload=" + repr({"content": block})
    else:
        text = "request body:\n" + block.split("-----END")[0] + "trailing detail"

    sanitized = masking_engine.sanitize(text)

    assert "fake-body-line" not in sanitized
    assert "QUJDREVG" not in sanitized
    assert sanitized == utils.mask_sensitive(text)


@pytest.mark.parametrize("closed", [False, True])
def test_engine_private_key_masking_is_idempotent(masking_engine, closed: bool):
    block, _ = _fake_private_key_block()
    text = "request body:\n" + (block if closed else block.split("-----END")[0] + "trailing")

    once = masking_engine.sanitize(text)

    assert masking_engine.sanitize(once) == once


def test_sensitive_data_filter_masks_private_key_block_in_record(masking_engine):
    block, body = _fake_private_key_block()
    record = logging.LogRecord(
        "jiuwenswarm.gateway", logging.INFO, __file__, 1, "%s", ("request body:\n" + block,), None,
    )

    assert SensitiveDataFilter().filter(record) is True

    assert body not in record.getMessage()
    assert record.getMessage() == (
        "request body:\n" + _pem_marker("BEGIN", "RSA PRIVATE KEY") + "\n"
        + utils._masked_with_fp(body) + "\n" + _pem_marker("END", "RSA PRIVATE KEY") + "\n"
    )
