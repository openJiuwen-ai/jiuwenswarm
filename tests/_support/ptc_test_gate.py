# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Shared switch semantics for PTC unit-test collection."""

from __future__ import annotations

import os
from collections.abc import Mapping


PTC_ENABLED_ENV_VAR = "JIUWENSWARM_PTC_ENABLED"
_TRUE_VALUES = frozenset({"1", "true", "yes", "on"})


def ptc_tests_enabled(environ: Mapping[str, str] | None = None) -> bool:
    """Return whether the PTC unit-test suite was explicitly enabled."""
    values = os.environ if environ is None else environ
    return values.get(PTC_ENABLED_ENV_VAR, "").strip().lower() in _TRUE_VALUES
