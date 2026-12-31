# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Silent except blocks in IM/TUI channel code must leave an observable debug log."""

from __future__ import annotations

from types import SimpleNamespace

from jiuwenswarm.gateway.channel_manager.im_platforms.platform_adapter import message


class _CaptureLogger:
    def __init__(self) -> None:
        self.messages: list[str] = []

    def debug(self, msg, *args, **kwargs) -> None:
        self.messages.append(msg % args if args else msg)

    warning = debug
    info = debug
    exception = debug


def test_parse_history_message_content_logs_debug_on_bad_json(monkeypatch):
    capture = _CaptureLogger()
    monkeypatch.setattr(message, "logger", capture)
    item = SimpleNamespace(
        msg_type="text",
        body=SimpleNamespace(content="{bad-json"),
        content="fallback",
    )
    assert message.MessageStore._parse_history_message_content(item) == "fallback"
    assert any(
        "platform_message._parse_history_message_content ignored "
        "(json.JSONDecodeError, AttributeError): JSONDecodeError" in msg
        for msg in capture.messages
    )
