# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""stdio MCP 写盘前准入与 timeout_s 持久化。

覆盖：
- ``_normalize_mcp_payload`` stdio 分支保留正数 ``timeout_s``；
- ``command.mcp add/update`` 对非白名单命令/危险参数在 upsert/reload 之前拒绝；
- ``build_mcp_server_config`` stdio 分支同等 fail-closed 校验（旧配置注册路径）；
- 企业版拒绝与远程 sse/http 行为不变。
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from jiuwenswarm.common.mcp_config import build_mcp_server_config
from jiuwenswarm.server.handlers import mcp as mcp_handlers

_SERVER_NAME = "b09-stdio"
_EXISTING_STDIO = {
    "name": _SERVER_NAME,
    "transport": "stdio",
    "command": "python",
    "args": ["/tmp/b09_server.py"],
    "enabled": True,
}


class _ReloadSpy:
    def __init__(self) -> None:
        self.calls: list[tuple] = []

    async def __call__(self, config, env) -> None:
        self.calls.append((config, env))


def _ctx(params: dict, sent: list, reload_spy: _ReloadSpy) -> SimpleNamespace:
    return SimpleNamespace(
        request=SimpleNamespace(params=params, request_id="req-b09", channel_id="cli"),
        sink=SimpleNamespace(send_wire=AsyncMock(side_effect=sent.append)),
        services=SimpleNamespace(
            agent_manager=SimpleNamespace(reload_agents_config=reload_spy),
        ),
    )


def _install_spies(monkeypatch, *, current: dict | None = None) -> dict:
    """拦截写盘/预检/重载，记录是否被调用。"""
    calls: dict = {"upsert": [], "pre_check": [], "reload": _ReloadSpy()}

    def _upsert(payload):
        calls["upsert"].append(payload)
        return payload, True

    async def _pre_check(payload):
        calls["pre_check"].append(payload)
        return True, f"{payload.get('name')} (stdio) pre-check passed (static)"

    monkeypatch.setattr(mcp_handlers, "is_enterprise", lambda: False)
    monkeypatch.setattr(mcp_handlers, "upsert_mcp_server_in_config", _upsert)
    monkeypatch.setattr(mcp_handlers, "get_config", lambda: {"mcp": {"servers": []}})
    monkeypatch.setattr(mcp_handlers, "_pre_check_mcp_server", _pre_check)
    monkeypatch.setattr(
        mcp_handlers, "get_mcp_server_config", lambda _name: dict(current) if current else None
    )
    monkeypatch.setattr(
        mcp_handlers,
        "encode_agent_response_for_wire",
        lambda resp, response_id=None: resp,
    )
    return calls


class TestNormalizeMcpPayloadStdio:
    def test_keeps_positive_timeout_s(self) -> None:
        payload = mcp_handlers._normalize_mcp_payload({
            "name": "local",
            "transport": "stdio",
            "command": "python",
            "args": ["server.py"],
            "timeout_s": 60,
        })
        assert payload["timeout_s"] == 60.0
        assert payload["command"] == "python"
        assert payload["args"] == ["server.py"]

    def test_keeps_fractional_positive_timeout_s(self) -> None:
        payload = mcp_handlers._normalize_mcp_payload({
            "name": "local",
            "transport": "stdio",
            "command": "node",
            "args": ["mcp.js"],
            "timeout_s": 0.5,
        })
        assert payload["timeout_s"] == 0.5

    @pytest.mark.parametrize("raw_timeout", [0, -5, True, "60", None])
    def test_drops_invalid_timeout_s(self, raw_timeout) -> None:
        payload = mcp_handlers._normalize_mcp_payload({
            "name": "local",
            "transport": "stdio",
            "command": "node",
            "args": ["mcp.js"],
            "timeout_s": raw_timeout,
        })
        assert "timeout_s" not in payload

    @pytest.mark.parametrize("command", ["bash", "sh", "python-custom"])
    def test_rejects_non_whitelisted_command(self, command) -> None:
        with pytest.raises(ValueError, match="不支持的 command 类型"):
            mcp_handlers._normalize_mcp_payload({
                "name": "local",
                "transport": "stdio",
                "command": command,
            })

    @pytest.mark.parametrize(
        "args",
        [
            ["-c", "echo x"],
            ["-e", "1"],
            ["--eval=1"],
            ["-c=echo x"],
            ["--command=id"],
            ["-i"],
        ],
    )
    def test_rejects_dangerous_args(self, args) -> None:
        with pytest.raises(ValueError, match="args"):
            mcp_handlers._normalize_mcp_payload({
                "name": "local",
                "transport": "stdio",
                "command": "python",
                "args": args,
            })

    def test_remote_payload_unchanged(self) -> None:
        payload = mcp_handlers._normalize_mcp_payload({
            "name": "remote",
            "transport": "http",
            "url": "https://example.com/mcp",
            "headers": {"Authorization": "Bearer token"},
            "timeout_s": 12,
        })
        assert payload["transport"] == "http"
        assert payload["url"] == "https://example.com/mcp"
        assert payload["headers"] == {"Authorization": "Bearer token"}
        assert payload["timeout_s"] == 12.0
        assert "command" not in payload


class TestCommandMcpStdioAdmissionBeforePersist:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "extra",
        [
            {"command": "bash", "args": ["-lc", "id"]},
            {"command": "python", "args": ["-c", "echo x"]},
            {"command": "python", "args": ["--eval=1"]},
        ],
    )
    async def test_add_rejects_before_upsert_and_reload(self, monkeypatch, extra) -> None:
        calls = _install_spies(monkeypatch)
        sent: list = []
        params = {"action": "add", "name": _SERVER_NAME, "transport": "stdio", **extra}

        await mcp_handlers.handle_command_mcp(_ctx(params, sent, calls["reload"]))

        resp = sent[-1]
        assert resp.ok is False
        assert resp.payload["code"] == "MCP_BAD_REQUEST"
        assert calls["upsert"] == [], "非白名单命令/危险参数不得先写盘"
        assert calls["reload"].calls == [], "拒绝时不得触发 reload"
        assert calls["pre_check"] == [], "准入拒绝应早于预检"

    @pytest.mark.asyncio
    async def test_add_rejects_even_when_disabled(self, monkeypatch) -> None:
        calls = _install_spies(monkeypatch)
        sent: list = []
        params = {
            "action": "add",
            "name": _SERVER_NAME,
            "transport": "stdio",
            "command": "bash",
            "enabled": False,
        }

        await mcp_handlers.handle_command_mcp(_ctx(params, sent, calls["reload"]))

        resp = sent[-1]
        assert resp.ok is False
        assert resp.payload["code"] == "MCP_BAD_REQUEST"
        assert calls["upsert"] == []
        assert calls["reload"].calls == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "extra",
        [
            {"command": "bash"},
            {"args": ["-c", "echo x"]},
            {"args": ["--command=id"]},
        ],
    )
    async def test_update_rejects_before_upsert_and_reload(self, monkeypatch, extra) -> None:
        calls = _install_spies(monkeypatch, current=_EXISTING_STDIO)
        sent: list = []
        params = {"action": "update", "name": _SERVER_NAME, **extra}

        await mcp_handlers.handle_command_mcp(_ctx(params, sent, calls["reload"]))

        resp = sent[-1]
        assert resp.ok is False
        assert resp.payload["code"] == "MCP_BAD_REQUEST"
        assert calls["upsert"] == []
        assert calls["reload"].calls == []
        assert calls["pre_check"] == []

    @pytest.mark.asyncio
    async def test_add_persists_stdio_timeout_s(self, monkeypatch) -> None:
        calls = _install_spies(monkeypatch)
        sent: list = []
        params = {
            "action": "add",
            "name": _SERVER_NAME,
            "transport": "stdio",
            "command": "python",
            "args": ["/tmp/b09_server.py"],
            "cwd": "/tmp",
            "env": {"LOG_LEVEL": "INFO"},
            "timeout_s": 45,
        }

        await mcp_handlers.handle_command_mcp(_ctx(params, sent, calls["reload"]))

        resp = sent[-1]
        assert resp.ok is True
        assert resp.payload == {"type": "added", "name": _SERVER_NAME, "applied": True}
        assert len(calls["upsert"]) == 1
        written = calls["upsert"][0]
        assert written["command"] == "python"
        assert written["args"] == ["/tmp/b09_server.py"]
        assert written["cwd"] == "/tmp"
        assert written["env"] == {"LOG_LEVEL": "INFO"}
        assert written["timeout_s"] == 45.0
        assert len(calls["reload"].calls) == 1

    @pytest.mark.asyncio
    async def test_update_persists_stdio_timeout_s(self, monkeypatch) -> None:
        calls = _install_spies(monkeypatch, current=_EXISTING_STDIO)
        sent: list = []

        await mcp_handlers.handle_command_mcp(
            _ctx(
                {"action": "update", "name": _SERVER_NAME, "timeout_s": 30},
                sent,
                calls["reload"],
            )
        )

        resp = sent[-1]
        assert resp.ok is True
        assert resp.payload["type"] == "updated"
        assert len(calls["upsert"]) == 1
        assert calls["upsert"][0]["timeout_s"] == 30.0

    @pytest.mark.asyncio
    async def test_enterprise_still_rejects_stdio_command(self, monkeypatch) -> None:
        calls = _install_spies(monkeypatch)
        monkeypatch.setattr(mcp_handlers, "is_enterprise", lambda: True)
        sent: list = []
        params = {
            "action": "add",
            "name": _SERVER_NAME,
            "transport": "stdio",
            "command": "python",
        }

        await mcp_handlers.handle_command_mcp(_ctx(params, sent, calls["reload"]))

        resp = sent[-1]
        assert resp.ok is False
        assert resp.payload["code"] == "MCP_FORBIDDEN"
        assert calls["upsert"] == []


class TestBuildMcpServerConfigStdioAdmission:
    def test_rejects_non_whitelisted_command(self) -> None:
        cfg = build_mcp_server_config({
            "name": "local",
            "transport": "stdio",
            "command": "bash",
            "args": ["-lc", "id"],
        })
        assert cfg is None

    @pytest.mark.parametrize(
        "args",
        [
            ["-c", "id"],
            ["-e", "1"],
            ["--eval=1"],
            ["-c=echo x"],
            ["--command=id"],
            ["-i"],
        ],
    )
    def test_rejects_dangerous_args(self, args) -> None:
        cfg = build_mcp_server_config({
            "name": "local",
            "transport": "stdio",
            "command": "python",
            "args": args,
        })
        assert cfg is None

    def test_accepts_whitelisted_command_and_keeps_timeout_s(self) -> None:
        cfg = build_mcp_server_config({
            "name": "local",
            "transport": "stdio",
            "command": "python",
            "args": ["server.py"],
            "timeout_s": 30,
        })
        assert cfg is not None
        assert cfg.client_type == "stdio"
        assert cfg.params["command"] == "python"
        assert cfg.params["args"] == ["server.py"]
        assert cfg.params["timeout_s"] == 30.0

    def test_remote_transport_not_affected_by_stdio_validation(self) -> None:
        for transport in ("sse", "http", "streamable-http"):
            cfg = build_mcp_server_config({
                "name": f"remote-{transport}",
                "transport": transport,
                "url": "https://example.com/mcp",
                "timeout_s": 10,
            })
            assert cfg is not None, transport
            assert cfg.client_type == ("sse" if transport == "sse" else "streamable-http")
            assert cfg.params["timeout_s"] == 10.0
