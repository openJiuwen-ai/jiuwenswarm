# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Programmatic Tool Calling (PTC) harness package.

INV-01: Importing this package must NEVER eagerly import ``jiuwenswarm_ptc_v8``
or initialize the V8 platform. Native V8 loading stays strictly lazy inside
``InProcessV8Runtime.create_session()``.
"""

from __future__ import annotations

from jiuwenswarm.agents.harness.ptc.config import (
    PTCConfig,
    PTCRequestGateError,
    PTC_DEFAULT_ENABLED,
    PTC_MODE_DISABLED,
    PTC_NATIVE_RUNTIME_UNAVAILABLE,
    PTC_REQUIRES_FULL_ACCESS,
    PTC_REQUIRES_FULL_ACCESS_ENFORCED,
    PTC_STORE_ENABLED_ENV_VAR,
    is_ptc_enabled,
    is_ptc_permission_satisfied,
    is_ptc_store_enabled,
    load_ptc_config,
    validate_ptc_request_gate,
)

__all__ = [
    "PTCConfig",
    "PTCRequestGateError",
    "PTC_DEFAULT_ENABLED",
    "PTC_MODE_DISABLED",
    "PTC_NATIVE_RUNTIME_UNAVAILABLE",
    "PTC_REQUIRES_FULL_ACCESS",
    "PTC_REQUIRES_FULL_ACCESS_ENFORCED",
    "PTC_STORE_ENABLED_ENV_VAR",
    "is_ptc_enabled",
    "is_ptc_permission_satisfied",
    "is_ptc_store_enabled",
    "load_ptc_config",
    "validate_ptc_request_gate",
]
