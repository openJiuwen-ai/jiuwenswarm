# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Tests for permission tool-name helpers."""

from jiuwenswarm.common.permission_tools import stricter_permission_level


def test_unknown_level_falls_back_to_ask():
    assert stricter_permission_level("sometimes", "allow") == "ask"
    assert stricter_permission_level("allow", "bogus") == "ask"


def test_known_levels_keep_stricter_one():
    assert stricter_permission_level("allow", "deny") == "deny"
    assert stricter_permission_level("deny", "ask") == "deny"
    assert stricter_permission_level("", "") == "ask"
