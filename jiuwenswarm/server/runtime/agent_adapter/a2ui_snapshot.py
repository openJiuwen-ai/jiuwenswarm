# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Load enterprise A2UI snapshot services only for an enterprise request."""
from typing import Any

from jiuwenswarm.enterprise.edition import is_enterprise


def begin_enterprise_a2ui(adapter: Any) -> Any:
    if not is_enterprise():
        return None
    from jiuwenswarm.server.runtime.a2ui.integration import begin_enterprise_a2ui as begin

    return begin(adapter)


def refresh_enterprise_a2ui(adapter: Any) -> Any:
    if not is_enterprise():
        return None
    from jiuwenswarm.server.runtime.a2ui.integration import refresh_enterprise_a2ui as refresh

    return refresh(adapter)


def end_enterprise_a2ui(snapshot: Any) -> None:
    if snapshot is None:
        return
    from jiuwenswarm.server.runtime.a2ui.integration import end_enterprise_a2ui as end

    end(snapshot)
