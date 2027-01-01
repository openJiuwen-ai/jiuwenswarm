# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Tests for jiuwenswarm.common.permission_tools."""

from jiuwenswarm.common.permission_tools import stricter_permission_level


def test_stricter_level_known_inputs():
    assert stricter_permission_level("allow", "ask") == "ask"
    assert stricter_permission_level("ask", "deny") == "deny"
    assert stricter_permission_level("allow", "deny") == "deny"
    assert stricter_permission_level("ask", "allow") == "ask"
    assert stricter_permission_level("deny", "deny") == "deny"


def test_stricter_level_equal_inputs_return_same_level():
    assert stricter_permission_level("allow", "allow") == "allow"
    assert stricter_permission_level("ask", "ask") == "ask"


def test_stricter_level_unknown_inputs_fall_back_to_ask():
    # Unknown levels participate as "ask" and the canonical level is returned,
    # never the raw misspelled string.
    assert stricter_permission_level("sometimes", "allow") == "ask"
    assert stricter_permission_level("allow", "bogus") == "ask"
    assert stricter_permission_level("sometimes", "deny") == "deny"


def test_stricter_level_empty_and_case_normalization():
    assert stricter_permission_level("", "allow") == "ask"
    assert stricter_permission_level("ALLOW", "ask") == "ask"
    assert stricter_permission_level(" Allow ", "Ask ") == "ask"
