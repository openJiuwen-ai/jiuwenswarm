# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Unit tests for permission tool helpers."""

from __future__ import annotations

import pytest

from jiuwenswarm.common.permission_tools import stricter_permission_level


@pytest.mark.parametrize(
    ("left", "right", "expected"),
    [
        ("sometimes", "allow", "ask"),
        ("allow", "bogus", "ask"),
        ("DENY", "unknown", "deny"),
        ("allow", "ask", "ask"),
        ("deny", "allow", "deny"),
    ],
)
def test_stricter_permission_level_normalizes_unknown_levels(
    left: str, right: str, expected: str,
) -> None:
    assert stricter_permission_level(left, right) == expected
