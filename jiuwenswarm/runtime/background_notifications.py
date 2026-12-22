# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Worker-owned route for native background completion streams."""

from contextvars import ContextVar
from typing import Any


class BackgroundOutputAttachError(Exception):
    """Background attachment failed while the SDK still had no output reader."""


BACKGROUND_NOTIFICATION = "background_tool_notification"
# The binding is installed by WorkerExecutionHost, never from request params.
background_output_dispatcher: ContextVar[Any] = ContextVar("background_output_dispatcher", default=None)
