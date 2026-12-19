# Copyright (c) Huawei Technologies Co., Ltd. 2025. All rights reserved.

import json

from jiuwenswarm.common.acp.stdio_client import (
    AcpStdioClient,
    _consume_one_json,
    _extract_session_update_text,
)


class _FakeStdin:
    def __init__(self) -> None:
        self.data = b""

    def write(self, payload: bytes) -> None:
        self.data += payload

    async def drain(self) -> None:
        return None


async def test_fs_write_text_file_preserves_lf_line_endings(tmp_path):
    # Text mode without newline="" translates \n to \r\n on Windows, silently
    # corrupting LF-sensitive files the ACP agent asked us to write.
    client = AcpStdioClient("unused", cwd=str(tmp_path))
    client._proc = type("P", (), {"stdin": _FakeStdin()})()
    body = "#!/bin/sh\necho hi\necho done\n"
    await client._handle_peer_request({
        "jsonrpc": "2.0",
        "id": 7,
        "method": "fs/write_text_file",
        "params": {"path": str(tmp_path / "script.sh"), "content": body},
    })
    assert (tmp_path / "script.sh").read_bytes() == body.encode("utf-8")
    assert b"\r\n" not in (tmp_path / "script.sh").read_bytes()


async def test_fs_read_text_file_preserves_crlf_line_endings(tmp_path):
    # 默认 text 模式（newline=None）读取会把 \r\n 统一转成 \n：ACP 对同一个
    # CRLF 文件做「读—改—写」时写回的仍是 LF，换行被静默改写（.bat 等
    # CRLF 敏感文件受影响），与写侧 newline="" 的 byte-exact 目标不一致。
    # 读侧同样用 newline=""，返回与磁盘一致的原始行尾。
    client = AcpStdioClient("unused", cwd=str(tmp_path))
    stdin = _FakeStdin()
    client._proc = type("P", (), {"stdin": stdin})()
    body = "@echo off\r\necho hi\r\necho done\r\n"
    (tmp_path / "report.bat").write_bytes(body.encode("utf-8"))
    await client._handle_peer_request({
        "jsonrpc": "2.0",
        "id": 11,
        "method": "fs/read_text_file",
        "params": {"path": str(tmp_path / "report.bat")},
    })
    payload = json.loads(stdin.data.decode("utf-8"))
    assert payload["result"]["content"] == body, (
        "fs/read_text_file 不得静默改写 CRLF 行尾"
    )


async def test_fs_write_text_file_reports_write_errors(tmp_path):
    # A directory target makes open() inside _save raise IsADirectoryError, so
    # the real OSError branch answers (-32000), not the path-denied guard.
    client = AcpStdioClient("unused", cwd=str(tmp_path))
    stdin = _FakeStdin()
    client._proc = type("P", (), {"stdin": stdin})()
    (tmp_path / "occupied").mkdir()
    await client._handle_peer_request({
        "jsonrpc": "2.0",
        "id": 8,
        "method": "fs/write_text_file",
        "params": {"path": str(tmp_path / "occupied"), "content": "x"},
    })
    assert b'"error"' in stdin.data
    assert b"-32000" in stdin.data


async def test_fs_write_text_file_resolves_relative_paths_against_session_root(tmp_path):
    # ACP agents address files relative to the session root they were launched
    # with, not this process's cwd.
    client = AcpStdioClient("unused", cwd=str(tmp_path))
    stdin = _FakeStdin()
    client._proc = type("P", (), {"stdin": stdin})()
    await client._handle_peer_request({
        "jsonrpc": "2.0",
        "id": 9,
        "method": "fs/write_text_file",
        "params": {"path": "deep/relative.txt", "content": "x"},
    })
    assert (tmp_path / "deep" / "relative.txt").read_bytes() == b"x"
    assert b'"error"' not in stdin.data


def test_consume_one_json_multiline_whitespace_between():
    buf = '{"a": 1}\n\n{"jsonrpc":"2.0","id":1}\n'
    first, buf2 = _consume_one_json(buf)
    assert first == {"a": 1}
    second, buf3 = _consume_one_json(buf2)
    assert second == {"jsonrpc": "2.0", "id": 1}
    assert buf3 == ""


def test_consume_one_json_incomplete_then_complete():
    part1 = '{\n  "method":'
    obj, tail = _consume_one_json(part1)
    assert obj is None and tail == part1
    buf = part1 + ' "session/update"\n}\n{"x":true}'
    obj, tail = _consume_one_json(buf)
    assert obj == {"method": "session/update"}
    obj2, tail2 = _consume_one_json(tail)
    assert obj2 == {"x": True}
    assert tail2 == ""


def test_extract_session_update_text_accepts_nested_update():
    msg = {
        "jsonrpc": "2.0",
        "method": "session/update",
        "params": {
            "sessionId": "s1",
            "update": {
                "sessionUpdate": "agent_message_chunk",
                "messageId": "m1",
                "content": {"type": "text", "text": "hello"},
            },
        },
    }
    assert _extract_session_update_text(msg) == "hello"
