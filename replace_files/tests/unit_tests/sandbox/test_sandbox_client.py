# Copyright (c) Huawei Technologies Co., Ltd. 2025. All rights reserved.

import io
import json
import logging
from unittest.mock import Mock

import httpx
import pytest
from jiuwenclaw.sandbox import sandbox_client

LIFECYCLE_PATH = "/sandbox/v1/lifecycle/sandboxes"
PROXY_PATH = "/sandbox/v1/proxy/sandboxes/sb-1"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("operation", "args", "response_json", "expected_output"),
    [
        ("create_sandbox", (), {"sandboxId": "sb-1"}, "sb-1"),
        ("delete_sandbox", ("sb-1",), None, ""),
        ("refresh_duration", ("sb-1",), None, ""),
        ("exec_command", ("sb-1", "echo ok"), {"exitStatus": 0, "stdout": "ok"}, "ok"),
        ("exec_code", ("sb-1", "print('ok')"), {"exitStatus": 0, "stdout": "ok"}, "ok"),
        ("upload_file", ("{local_path}", "remote.bin", "sb-1"), None, ""),
    ],
)
async def test_sandbox_successful_response(operation, args, response_json, expected_output, tmp_path, monkeypatch):
    monkeypatch.setattr(sandbox_client, "build_headers", Mock(return_value={}))
    local_path = tmp_path / "local.bin"
    local_path.write_bytes(b"test")
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json=response_json))
    client = sandbox_client.SandboxClient(
        sandbox_client.SandboxConfig(api_base="https://sandbox.example", template_id="tpl-1"),
    )
    async with httpx.AsyncClient(transport=transport) as http_client:
        client._client = http_client
        result = await getattr(client, operation)(*(arg.format(local_path=local_path) for arg in args))
    assert result.success
    assert result.output == expected_output


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("operation", "args", "interface_name", "http_url", "status", "severity", "error"),
    [
        (
            "create_sandbox", (), "SandboxCreate", f"POST {LIFECYCLE_PATH}",
            500, "ERROR", httpx.HTTPStatusError,
        ),
        (
            "delete_sandbox", ("sb-1",), "SandboxDelete", f"DELETE {LIFECYCLE_PATH}/sb-1",
            500, "ERROR", httpx.HTTPStatusError,
        ),
        (
            "refresh_duration", ("sb-1",), "SandboxRefresh", f"POST {LIFECYCLE_PATH}/sb-1/refreshes",
            500, "ERROR", httpx.HTTPStatusError,
        ),
        (
            "exec_command", ("sb-1", "echo ok"), "SandboxExecCommand",
            f"POST {PROXY_PATH}/command-executions/", 500, "ERROR", httpx.HTTPStatusError,
        ),
        (
            "exec_code", ("sb-1", "print('ok')"), "SandboxExecCode",
            f"POST {PROXY_PATH}/code-executions/", 500, "ERROR", httpx.HTTPStatusError,
        ),
        (
            "upload_file", ("{local_path}", "remote.bin", "sb-1"), "SandboxUpload",
            f"POST {PROXY_PATH}/files", 500, "ERROR", httpx.HTTPStatusError,
        ),
        (
            "download_file", ("remote.bin", "sb-1"), "SandboxDownload",
            f"GET {PROXY_PATH}/files", 500, "ERROR", httpx.HTTPStatusError,
        ),
        (
            "download_file", ("remote.bin", "sb-1"), "SandboxDownload",
            f"GET {PROXY_PATH}/files", 404, "WARN", httpx.HTTPStatusError,
        ),
        (
            "delete_sandbox", ("sb-1",), "SandboxDelete", f"DELETE {LIFECYCLE_PATH}/sb-1",
            404, "WARN", None,
        ),
        (
            "create_sandbox", (), "SandboxCreate", f"POST {LIFECYCLE_PATH}",
            200, "INFO", json.JSONDecodeError,
        ),
        (
            "download_file", ("remote.bin", "sb-1"), "SandboxDownload",
            f"GET {PROXY_PATH}/files", 200, "INFO", None,
        ),
    ],
)
async def test_sandbox_http_response_is_logged(
    tmp_path, monkeypatch, operation, args, interface_name, http_url, status, severity, error,
):
    log_output = io.StringIO()
    interface_logger = sandbox_client.interface_info.interface_logger
    monkeypatch.setattr(interface_logger, "handlers", [logging.StreamHandler(log_output)])
    monkeypatch.setattr(interface_logger, "propagate", False)
    monkeypatch.setattr(interface_logger, "level", logging.INFO)
    monkeypatch.setattr(sandbox_client, "build_headers", Mock(return_value={}))
    local_path = tmp_path / "local.bin"
    local_path.write_bytes(b"\xff")

    client = sandbox_client.SandboxClient(
        sandbox_client.SandboxConfig(api_base="https://sandbox.example/api", template_id="tpl-1"),
    )
    content = b"\xff" if operation == "download_file" and status == 200 else b"not JSON"
    transport = httpx.MockTransport(lambda request: httpx.Response(status, content=content))
    async with httpx.AsyncClient(transport=transport) as http_client:
        client._client = http_client
        call = getattr(client, operation)
        call_args = tuple(arg.format(local_path=local_path) for arg in args)
        if error is not None:
            with pytest.raises(error) as exc_info:
                await call(*call_args)
            if isinstance(exc_info.value, httpx.HTTPStatusError):
                assert exc_info.value.response.status_code == status
        else:
            result = await call(*call_args)
            assert result.success
            assert result.output == ("/w==" if operation == "download_file" else "")

    row, = log_output.getvalue().splitlines()
    assert row.split("|")[1:9] == [
        severity, "", "SkillCreator", "SandboxManager", "HTTP",
        interface_name, http_url, str(status),
    ]
