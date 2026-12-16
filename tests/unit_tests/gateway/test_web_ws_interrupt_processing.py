# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""定向取消回执不能把 Web 会话置为空闲。"""

from __future__ import annotations

import pytest

from jiuwenswarm.gateway.channel_manager.web.web_ws_transport import (
    _interrupt_result_is_processing,
)


@pytest.mark.parametrize(
    "payload, expected",
    [
        ({"intent": "cancel"}, False),
        ({"intent": "cancel", "success": True}, False),
        ({"intent": "cancel", "code": "TARGET_NOT_RUNNING"}, True),
        ({"intent": "cancel", "has_active_task": True}, True),
        ({"intent": "cancel", "has_active_task": False}, False),
        ({"intent": "pause"}, True),
        ({"intent": "resume"}, True),
        ({"intent": "supplement"}, True),
        (None, False),
    ],
)
def test_interrupt_result_processing_state(payload, expected):
    assert _interrupt_result_is_processing(payload) is expected
