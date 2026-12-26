# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Exercise the loopback system-plugin recovery sidecar boundary."""

from __future__ import annotations

import io
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from jiuwenswarm.common.system_plugin_recovery import (
    RECOVERY_MAX_BODY_BYTES,
    RecoveryRecordNotFound,
)
from jiuwenswarm.common.system_plugin_recovery_sidecar import _RecoveryHandler


_PORT = 18763
_AUTHORITY = f"127.0.0.1:{_PORT}"
_TOKEN = "test-only-token"


def _request(handler_type, server, method, target, headers, body=b"", client_address="127.0.0.1"):
    lines = [f"{method} {target} HTTP/1.0", *headers, f"Content-Length: {len(body)}", "", ""]
    raw = "\r\n".join(lines).encode("ascii") + body
    output = io.BytesIO()
    connection = SimpleNamespace(makefile=lambda *args: io.BytesIO(raw), sendall=output.write)
    handler_type(connection, (client_address, 49152), server)
    head, payload = output.getvalue().split(b"\r\n\r\n", 1)
    return int(head.split(b" ", 2)[1]), head, payload


def _server(recovery):
    return SimpleNamespace(server_address=("127.0.0.1", _PORT), recovery=recovery, token=_TOKEN)


@pytest.mark.parametrize("method", ["GET", "POST"])
@pytest.mark.parametrize("headers", [
    [],
    [f"Host: attacker.example:{_PORT}"],
    ["Host: 127.0.0.1:1"],
    [f"Host: {_AUTHORITY}", f"Host: {_AUTHORITY}"],
    [f"Host: {_AUTHORITY}", "Origin: https://attacker.example"],
    [f"Host: {_AUTHORITY}", "Origin: null"],
    [f"Host: {_AUTHORITY}", f"Origin: http://{_AUTHORITY}", f"Origin: http://{_AUTHORITY}"],
])
def test_sidecar_rejects_foreign_authority_before_reading_token(method, headers):
    recovery = SimpleNamespace(records=Mock(), restore=Mock())
    suffix = "history" if method == "GET" else "restore"
    status, _, _ = _request(
        _RecoveryHandler, _server(recovery), method,
        f"/system-plugin-recovery/api/{suffix}?token={_TOKEN}",
        [*headers, "Content-Type: application/json"], b'{"record_id":"saved"}',
    )
    assert status == 403
    recovery.records.assert_not_called()
    recovery.restore.assert_not_called()


@pytest.mark.parametrize("authority", [_AUTHORITY, f"localhost:{_PORT}", f"[::1]:{_PORT}"])
@pytest.mark.parametrize("include_origin", [False, True])
def test_sidecar_accepts_local_page_json_restore(authority, include_origin):
    restore = Mock(return_value={"id": "restored"})
    recovery = SimpleNamespace(restore=restore)
    headers = [f"Host: {authority}", "Content-Type: application/json; charset=utf-8"]
    if include_origin:
        headers.append(f"Origin: http://{authority}")
    status, _, payload = _request(
        _RecoveryHandler, _server(recovery), "POST",
        f"/system-plugin-recovery/api/restore?token={_TOKEN}",
        headers, b'{"record_id":"saved"}',
    )
    assert status == 200
    assert json.loads(payload) == {"record": {"id": "restored"}, "restart_requested": True}
    restore.assert_called_once_with("saved")


@pytest.mark.parametrize("content_types", [
    [],
    ["Content-Type: text/plain"],
    ["Content-Type: application/x-www-form-urlencoded"],
    ["Content-Type: application/json", "Content-Type: application/json"],
])
def test_sidecar_restore_requires_one_json_content_type(content_types):
    restore = Mock()
    recovery = SimpleNamespace(restore=restore)
    status, _, _ = _request(
        _RecoveryHandler, _server(recovery), "POST",
        f"/system-plugin-recovery/api/restore?token={_TOKEN}",
        [f"Host: {_AUTHORITY}", *content_types], b'{"record_id":"saved"}',
    )
    assert status == 415
    restore.assert_not_called()


@pytest.mark.parametrize("body", [
    b'not-json',
    b' ' * (RECOVERY_MAX_BODY_BYTES + 1),
])
def test_sidecar_restore_rejects_invalid_or_oversized_body(body):
    restore = Mock()
    recovery = SimpleNamespace(restore=restore)
    status, _, _ = _request(
        _RecoveryHandler, _server(recovery), "POST",
        f"/system-plugin-recovery/api/restore?token={_TOKEN}",
        [f"Host: {_AUTHORITY}", "Content-Type: application/json"], body,
    )
    assert status == 400
    restore.assert_not_called()


def test_sidecar_still_requires_the_private_token():
    restore = Mock()
    recovery = SimpleNamespace(restore=restore)
    for target in (
        "/system-plugin-recovery/api/restore",
        "/system-plugin-recovery/api/restore?token=wrong",
    ):
        status, _, _ = _request(
            _RecoveryHandler, _server(recovery), "POST", target,
            [f"Host: {_AUTHORITY}", "Content-Type: application/json"], b'{"record_id":"saved"}',
        )
        assert status == 403
    restore.assert_not_called()


def test_sidecar_restore_reports_a_missing_record():
    restore = Mock(side_effect=RecoveryRecordNotFound("saved"))
    recovery = SimpleNamespace(restore=restore)
    status, _, payload = _request(
        _RecoveryHandler, _server(recovery), "POST",
        f"/system-plugin-recovery/api/restore?token={_TOKEN}",
        [f"Host: {_AUTHORITY}", "Content-Type: application/json"], b'{"record_id":"saved"}',
    )
    assert status == 404
    assert json.loads(payload) == {"error": "record not found"}
    restore.assert_called_once_with("saved")


def test_sidecar_serves_history_to_its_local_page():
    records = Mock(return_value=[{"id": "saved"}])
    recovery = SimpleNamespace(records=records)
    status, _, payload = _request(
        _RecoveryHandler, _server(recovery), "GET",
        f"/system-plugin-recovery/api/history?token={_TOKEN}",
        [f"Host: {_AUTHORITY}"],
    )
    assert status == 200
    assert json.loads(payload) == {"records": [{"id": "saved"}]}
    records.assert_called_once_with()
