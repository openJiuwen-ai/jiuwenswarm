# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""The logs panel of the web interface reads ``ws-dev.log`` through ``/file-api/file-content``.

It asks for the file by ``logs/channel/web/ws-dev.log``, a path under the data directory. The place of these
logs can be set in config.yaml (the ``dir`` of the channel log directory), and the request has to name the file
where it is now.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from jiuwenswarm.channels.web import app_web
from tests.unit_tests.channels.web.test_web_file_api_errors import (
    _FileApiHandlerHarness,
    _last,
    _make_handler,
)

_REQUEST = "/file-api/file-content?path=logs%2Fchannel%2Fweb%2Fws-dev.log&tail_bytes=262144"


def _serve(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, logs_root: Path, request: str = _REQUEST):
    monkeypatch.setattr(app_web, "_uses_agentos_routing", lambda: False)
    handler = _make_handler(tmp_path, request)
    # _make_handler sets every allowed root; the one of the logs is replaced with the one of this test.
    _FileApiHandlerHarness.logs_root = logs_root.resolve()
    # A successful request is logged with the address of the client, which the request double does not have.
    handler.client_address = ("127.0.0.1", 12345)
    handler.do_GET()
    return handler


def test_the_logs_panel_file_is_read_from_where_the_channel_logs_are_now(tmp_path, monkeypatch) -> None:
    moved = tmp_path / "elsewhere"
    moved.mkdir()
    (moved / "ws-dev.log").write_text("line of the log panel\n", encoding="utf-8")

    handler = _serve(monkeypatch, tmp_path, moved)

    assert _last(handler)[0] == 200
    assert "line of the log panel" in handler.wfile.getvalue().decode("utf-8")


def test_the_logs_panel_file_is_also_found_at_the_default_place(tmp_path, monkeypatch) -> None:
    default = tmp_path / "logs" / "channel" / "web"
    default.mkdir(parents=True)
    (default / "ws-dev.log").write_text("line of the log panel\n", encoding="utf-8")

    handler = _serve(monkeypatch, tmp_path, default)

    assert _last(handler)[0] == 200


def test_a_path_that_leaves_the_log_directory_is_still_refused(tmp_path, monkeypatch) -> None:
    (tmp_path / "secret.txt").write_text("not a log\n", encoding="utf-8")
    moved = tmp_path / "elsewhere"
    moved.mkdir()
    (moved / "ws-dev.log").write_text("line of the log panel\n", encoding="utf-8")
    request = "/file-api/file-content?path=" + "logs%2Fchannel%2Fweb%2F..%2F..%2F..%2F..%2Fsecret.txt"

    handler = _serve(monkeypatch, tmp_path, moved, request)

    assert _last(handler) == (403, {"error": "forbidden_path"})


def test_a_file_that_is_not_there_is_reported_as_missing(tmp_path, monkeypatch) -> None:
    moved = tmp_path / "elsewhere"
    moved.mkdir()

    handler = _serve(monkeypatch, tmp_path, moved)

    assert _last(handler)[0] == 404
