# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""session.preview 控制面与网关适配器对设计模式记录的过滤一致性回归测试。"""

from jiuwenswarm.server.control.repositories.session_repository import (
    _build_preview_messages as build_control_preview,
)
from jiuwenswarm.server.runtime.gateway_adapter.session_adapter import (
    _build_preview_messages as build_gateway_preview,
)


def _records() -> list[dict[str, object]]:
    return [
        {"role": "user", "content": "帮我画一张海报", "event_type": "chat.message"},
        {"role": "user", "content": "设计器内部指令", "event_type": "design.user"},
        {"role": "user", "content": "  ", "event_type": "design.user"},
        {"role": "assistant", "content": "已完成", "event_type": "chat.final"},
    ]


def test_control_preview_hides_design_records() -> None:
    messages = build_control_preview(_records(), 10)

    assert [message["content"] for message in messages] == ["帮我画一张海报", "已完成"]


def test_control_and_gateway_preview_agree_on_design_records() -> None:
    assert build_control_preview(_records(), 10) == build_gateway_preview(_records(), 10)
