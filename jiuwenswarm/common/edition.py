# Copyright (c) Huawei Technologies Co., Ltd. 2025-2026. All rights reserved.
"""Product edition detection, safe to import during early startup."""

import os


def is_enterprise() -> bool:
    """Return whether JIUWENSWARM_EDITION selects the enterprise edition."""
    return os.getenv("JIUWENSWARM_EDITION", "").strip().lower() == "enterprise"
