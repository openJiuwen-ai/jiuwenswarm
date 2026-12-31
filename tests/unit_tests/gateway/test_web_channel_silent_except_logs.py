# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Silent except blocks in the web channel must leave an observable debug log."""

from __future__ import annotations

from jiuwenswarm.gateway.channel_manager.web import (
    app_web_handlers,
    file_http,
    web_http_dispatch,
)


class _CaptureLogger:
    def __init__(self) -> None:
        self.messages: list[str] = []

    def debug(self, msg, *args, **kwargs) -> None:
        self.messages.append(msg % args if args else msg)

    warning = debug
    info = debug


def test_values_match_logs_debug_on_non_numeric(monkeypatch):
    capture = _CaptureLogger()
    monkeypatch.setattr(app_web_handlers, "logger", capture)
    assert app_web_handlers._values_match("abc", "abc") is True
    assert any(
        "app_web_handlers._values_match ignored (TypeError, ValueError): ValueError" in msg
        for msg in capture.messages
    )


def test_header_map_logs_debug_on_items_error(monkeypatch):
    class _BrokenHeaders:
        def items(self):
            raise RuntimeError("broken")

    capture = _CaptureLogger()
    monkeypatch.setattr(web_http_dispatch, "logger", capture)
    assert web_http_dispatch._header_map(_BrokenHeaders()) == {}
    assert any(
        "web_http_dispatch._header_map ignored headers iteration error: RuntimeError" in msg
        for msg in capture.messages
    )


def test_resolve_session_title_logs_debug_on_corrupt_metadata(tmp_path, monkeypatch):
    session_dir = tmp_path / "s1"
    session_dir.mkdir()
    (session_dir / "metadata.json").write_text("{not-json", encoding="utf-8")
    capture = _CaptureLogger()
    monkeypatch.setattr(file_http, "logger", capture)
    title = file_http._resolve_session_title(
        session_dir, [{"role": "user", "content": "hello"}]
    )
    assert title == "hello"
    assert any(
        "file_http._resolve_session_title ignored metadata read error: JSONDecodeError" in msg
        for msg in capture.messages
    )
