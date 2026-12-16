# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Config booleans keep the option's documented default (#8061)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from jiuwenswarm.common.config import coerce_config_bool

_REPO_ROOT = Path(__file__).resolve().parents[3]

#: ``coerce_config_bool(x.get("key", True), False)`` — the option defaults to True,
#: so an unrecognised value must fall back to True, not silently disable it.
_DEFAULT_MISMATCH = re.compile(
    r'coerce_config_bool\([^()]*?\.get\(\s*"[^"]+"\s*,\s*True\s*\)\s*,\s*False\s*\)'
)


@pytest.mark.parametrize("text", ["true", "1", "yes", "on", " TRUE "])
def test_affirmative_strings_are_true(text: str) -> None:
    assert coerce_config_bool(text, False) is True


@pytest.mark.parametrize("text", ["false", "0", "no", "off", ""])
def test_negative_strings_are_false(text: str) -> None:
    assert coerce_config_bool(text, True) is False


@pytest.mark.parametrize("value", ["unknown", "maybe", "2", "true-ish"])
def test_unrecognised_values_keep_the_documented_default(value: str) -> None:
    """A typo must not flip a switch that defaults to on."""
    assert coerce_config_bool(value, True) is True
    assert coerce_config_bool(value, False) is False


@pytest.mark.parametrize(
    ("value", "default", "expected"),
    [(True, False, True), (False, True, False), (None, True, True), (None, False, False),
     (0, True, False), (1, False, True)],
)
def test_native_values_are_unchanged(value: object, default: bool, expected: bool) -> None:
    assert coerce_config_bool(value, default) is expected


def test_no_option_documented_as_default_true_falls_back_to_false() -> None:
    """Guard the boundary: the default passed in must match the option's default."""
    offenders = [
        str(path.relative_to(_REPO_ROOT))
        for path in (_REPO_ROOT / "jiuwenswarm").rglob("*.py")
        if _DEFAULT_MISMATCH.search(path.read_text(encoding="utf-8", errors="ignore"))
    ]

    assert offenders == []