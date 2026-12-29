# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""A Bearer credential must be masked together with its scheme (#8583)."""

from __future__ import annotations

import pytest

from jiuwenswarm.infrastructure.log_masking import engine as masking

TOKEN = "eyJhbGciOiJIUzI1NiJ9.payload.sig"


@pytest.fixture(autouse=True)
def _masking_enabled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(masking.settings, "log_masking_enabled", True, raising=False)


def test_authorization_bearer_token_is_masked() -> None:
    sanitized = masking.LogMaskingEngine().sanitize(f"Authorization: Bearer {TOKEN}")

    assert TOKEN not in sanitized
    assert "eyJhbGciOi" not in sanitized
    assert "******" in sanitized


def test_plain_authorization_value_is_still_masked() -> None:
    sanitized = masking.LogMaskingEngine().sanitize("Authorization: Basic dXNlcjpwYXNz")

    assert "dXNlcjpwYXNz" not in sanitized
    assert "******" in sanitized
