from __future__ import annotations

import pytest

from jiuwenswarm.common.request_ext import safe_ext_copy


def test_safe_ext_copy_removes_credentials_and_bounds_values():
    original = {
        "officeace_scen": "research",
        "officeace_client": "pc",
        "X-User-Token": "secret",
        "Authorization": "Bearer secret",
        "Cookie": "a=b",
        "X-Api-Key": "key",
    }
    result = safe_ext_copy(original)
    assert result == {
        "officeace_scen": "research",
        "officeace_client": "pc",
    }


def test_safe_ext_copy_ignores_non_string_and_oversized_fields():
    assert safe_ext_copy({"ok": "yes", "bad": {"nested": 1}, "long": "x" * 9000}) == {
        "ok": "yes",
    }
