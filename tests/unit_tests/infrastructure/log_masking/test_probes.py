# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Unit tests for log masking probe samples and their environment switch."""

from __future__ import annotations

import logging

import pytest

from jiuwenswarm.infrastructure.log_masking import probes


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("1", True),
        ("true", True),
        ("yes", True),
        ("on", True),
        ("0", False),
        ("false", False),
        ("", False),
    ],
)
def test_probe_switch_reads_current_env_var(
    monkeypatch: pytest.MonkeyPatch,
    value: str,
    expected: bool,
) -> None:
    monkeypatch.delenv("JIUWENCLAW_LOG_MASKING_PROBE", raising=False)
    monkeypatch.setenv("JIUWENSWARM_LOG_MASKING_PROBE", value)

    assert probes.log_masking_probes_enabled() is expected


def test_probe_switch_reads_legacy_env_var(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("JIUWENSWARM_LOG_MASKING_PROBE", raising=False)
    monkeypatch.setenv("JIUWENCLAW_LOG_MASKING_PROBE", "1")

    assert probes.log_masking_probes_enabled() is True


def test_probe_switch_is_off_when_both_vars_are_unset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("JIUWENSWARM_LOG_MASKING_PROBE", raising=False)
    monkeypatch.delenv("JIUWENCLAW_LOG_MASKING_PROBE", raising=False)

    assert probes.log_masking_probes_enabled() is False


def test_emit_writes_header_and_every_sample(caplog: pytest.LogCaptureFixture) -> None:
    logger = logging.getLogger("test.log_masking.probes")
    logger.setLevel(logging.INFO)

    with caplog.at_level(logging.INFO, logger=logger.name):
        probes.emit_log_masking_probe_samples(logger)

    messages = [
        record.getMessage()
        for record in caplog.records
        if record.name == logger.name
    ]

    assert len(messages) == len(probes.LOG_MASKING_PROBE_SAMPLES) + 1
    assert f"emitting {len(probes.LOG_MASKING_PROBE_SAMPLES)} sample line(s)" in (
        messages[0]
    )
    for label, _text in probes.LOG_MASKING_PROBE_SAMPLES:
        assert any(message.startswith(f"[LogMaskingProbe] {label}:") for message in messages)


def test_maybe_emit_is_gated_by_switch(
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    logger = logging.getLogger("test.log_masking.probes.gated")
    logger.setLevel(logging.INFO)
    monkeypatch.delenv("JIUWENSWARM_LOG_MASKING_PROBE", raising=False)
    monkeypatch.delenv("JIUWENCLAW_LOG_MASKING_PROBE", raising=False)

    with caplog.at_level(logging.INFO, logger=logger.name):
        probes.maybe_emit_log_masking_probe_samples(logger)
        assert not caplog.records

        monkeypatch.setenv("JIUWENSWARM_LOG_MASKING_PROBE", "1")
        probes.maybe_emit_log_masking_probe_samples(logger)

    assert len(caplog.records) == len(probes.LOG_MASKING_PROBE_SAMPLES) + 1


def test_probe_samples_have_stable_labels() -> None:
    labels = [label for label, _text in probes.LOG_MASKING_PROBE_SAMPLES]

    assert labels == [f"S{index}" for index in range(1, len(labels) + 1)]
