"""Behavior tests for packaged PTC marker environment defaults."""

from __future__ import annotations

from jiuwenswarm.common.ptc_config import (
    PTC_ENABLED_ENV_VAR,
    PTC_STORE_ENABLED_ENV_VAR,
    apply_ptc_bundle_marker,
)


def test_ptc_bundle_marker_enables_both_switches(tmp_path):
    executable = tmp_path / "WorkSwarm"
    executable.touch()
    (tmp_path / ".ptc-enabled").write_text("PTC native runtime enabled\n", encoding="ascii")
    environ = {PTC_ENABLED_ENV_VAR: "  ", PTC_STORE_ENABLED_ENV_VAR: "\t"}

    assert apply_ptc_bundle_marker(executable, environ) is True
    assert environ == {
        PTC_ENABLED_ENV_VAR: "true",
        PTC_STORE_ENABLED_ENV_VAR: "true",
    }


def test_ptc_bundle_marker_preserves_explicit_overrides(tmp_path):
    executable = tmp_path / "WorkSwarm"
    executable.touch()
    (tmp_path / ".ptc-enabled").write_text("true\n", encoding="utf-8")
    environ = {
        PTC_ENABLED_ENV_VAR: "false",
        PTC_STORE_ENABLED_ENV_VAR: "false",
    }

    assert apply_ptc_bundle_marker(executable, environ) is True
    assert environ == {
        PTC_ENABLED_ENV_VAR: "false",
        PTC_STORE_ENABLED_ENV_VAR: "false",
    }


def test_ptc_bundle_marker_is_fail_closed_when_missing_or_disabled(tmp_path):
    executable = tmp_path / "WorkSwarm"
    executable.touch()
    environ = {}

    assert apply_ptc_bundle_marker(executable, environ) is False
    assert environ == {}

    (tmp_path / ".ptc-enabled").write_bytes(b"\xff\xfe")
    assert apply_ptc_bundle_marker(executable, environ) is False
    assert environ == {}

    (tmp_path / ".ptc-enabled").write_text("false\n", encoding="utf-8")
    assert apply_ptc_bundle_marker(executable, environ) is False
    assert environ == {}
