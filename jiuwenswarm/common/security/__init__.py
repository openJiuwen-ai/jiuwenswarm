# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Security helpers shared by configuration and runtime code."""

from jiuwenswarm.common.security.security_gateway import (
    get_secret,
    is_secret_reference,
    resolve_secret_reference,
)

__all__ = ["get_secret", "is_secret_reference", "resolve_secret_reference"]
