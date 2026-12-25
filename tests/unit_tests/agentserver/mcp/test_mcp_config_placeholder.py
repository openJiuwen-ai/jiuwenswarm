# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Tests: ${VAR} placeholder resolution at McpServerConfig build time.

Gap-1 fix (plan B): config.yaml stores placeholders (``${EMAIL_USER}``) —
never real token values. Resolution happens when building the runtime
McpServerConfig: the adapter layer's ``_build_mcp_server_config`` consults
the CredentialStore (keyed by MCP name) + os.environ and substitutes
real values into ``params.env`` / ``headers``, so the spawned stdio process
gets real credentials while config.yaml stays secret-free.

These tests cover the resolution helper + the adapter-layer integration.
"""

from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import patch

import pytest

from jiuwenswarm.common.mcp_config import build_mcp_server_config


# --- build_mcp_server_config with a credential_resolver callback ---

def _make_resolver(store_map: dict[str, str]):
    """A resolver that looks up ${VAR} by name in store_map, then os.environ."""
    def resolver(key: str) -> str | None:
        if key in store_map:
            return store_map[key]
        return os.environ.get(key)
    return resolver


def test_stdio_env_placeholders_resolved_via_resolver() -> None:
    """${VAR} in env is replaced with real values from the resolver."""
    entry = {
        "name": "gmail",
        "transport": "stdio",
        "command": "npx",
        "args": ["-y", "mcp-email"],
        "env": {
            "EMAIL_USER": "${EMAIL_USER}",
            "EMAIL_PASSWORD": "${EMAIL_PASSWORD}",
            "EMAIL_TYPE": "gmail",  # no placeholder, kept as-is
        },
        "enabled": True,
        "server_id_scope": "mcp:gmail",
    }
    resolver = _make_resolver({"EMAIL_USER": "real@gmail.com", "EMAIL_PASSWORD": "secret123"})
    cfg = build_mcp_server_config(entry, credential_resolver=resolver)
    assert cfg is not None
    assert cfg.params["env"]["EMAIL_USER"] == "real@gmail.com"
    assert cfg.params["env"]["EMAIL_PASSWORD"] == "secret123"
    assert cfg.params["env"]["EMAIL_TYPE"] == "gmail"


def test_stdio_env_placeholder_missing_kept_literal(monkeypatch) -> None:
    """A placeholder with no resolver hit stays as ${VAR} (caller can detect)."""
    monkeypatch.delenv("NONEXISTENT_VAR", raising=False)
    entry = {
        "name": "x", "transport": "stdio", "command": "cmd",
        "env": {"K": "${NONEXISTENT_VAR}"}, "enabled": True,
    }
    cfg = build_mcp_server_config(entry, credential_resolver=_make_resolver({}))
    assert cfg.params["env"]["K"] == "${NONEXISTENT_VAR}"


def test_stdio_env_resolves_from_os_environ(monkeypatch) -> None:
    """When resolver has no store entry, falls back to os.environ."""
    monkeypatch.setenv("MY_MCP_TOKEN", "env-token-xyz")
    entry = {
        "name": "x", "transport": "stdio", "command": "cmd",
        "env": {"TOKEN": "${MY_MCP_TOKEN}"}, "enabled": True,
    }
    cfg = build_mcp_server_config(entry, credential_resolver=_make_resolver({}))
    assert cfg.params["env"]["TOKEN"] == "env-token-xyz"


def test_no_resolver_keeps_placeholders(monkeypatch) -> None:
    """Without a resolver, placeholders stay literal (backward compat)."""
    monkeypatch.delenv("EMAIL_USER", raising=False)
    entry = {
        "name": "x", "transport": "stdio", "command": "cmd",
        "env": {"EMAIL_USER": "${EMAIL_USER}"}, "enabled": True,
    }
    cfg = build_mcp_server_config(entry)  # no resolver
    assert cfg.params["env"]["EMAIL_USER"] == "${EMAIL_USER}"


def test_http_headers_placeholders_resolved() -> None:
    """${VAR} in headers is resolved into auth_headers (github Authorization).

    openjiuwen's SseClient / StreamableHttpClient read ``config.auth_headers``
    (not ``params.headers``) — the resolved headers MUST land in auth_headers
    or the remote MCP gets no Authorization and returns 0 tools.
    """
    entry = {
        "name": "github",
        "transport": "streamable-http",
        "url": "https://api.githubcopilot.com/mcp/",
        "headers": {"Authorization": "Bearer ${GITHUB_TOKEN}"},
        "enabled": True,
        "server_id_scope": "mcp:github",
    }
    resolver = _make_resolver({"GITHUB_TOKEN": "ghp_abc123"})
    cfg = build_mcp_server_config(entry, credential_resolver=resolver)
    assert cfg.auth_headers["Authorization"] == "Bearer ghp_abc123"


def test_sse_headers_go_to_auth_headers() -> None:
    """sse transport: resolved headers must populate auth_headers too."""
    entry = {
        "name": "baidu-netdisk",
        "transport": "sse",
        "url": "https://mcp-pan.baidu.com/sse",
        "headers": {"Authorization": "Bearer ${BAIDU_ACCESS_TOKEN}"},
        "enabled": True,
    }
    resolver = _make_resolver({"BAIDU_ACCESS_TOKEN": "tok-xyz"})
    cfg = build_mcp_server_config(entry, credential_resolver=resolver)
    assert cfg.auth_headers["Authorization"] == "Bearer tok-xyz"
    assert cfg.server_path == "https://mcp-pan.baidu.com/sse"


def test_url_placeholder_resolved() -> None:
    """${VAR} in url query is resolved (gildata ?token=${GILDATA_TOKEN})."""
    entry = {
        "name": "gildata", "transport": "http",
        "url": "https://api.gildata.com/mcp?token=${GILDATA_TOKEN}",
        "enabled": True,
    }
    resolver = _make_resolver({"GILDATA_TOKEN": "tok-xyz"})
    cfg = build_mcp_server_config(entry, credential_resolver=resolver)
    assert cfg.server_path == "https://api.gildata.com/mcp?token=tok-xyz"


def test_stdio_args_placeholders_resolved_via_resolver() -> None:
    """${VAR} in args is replaced with real values from the resolver.

    stdio MCPs like ssh-mcp-server pass ``--host ${SSH_HOST}`` in args; the
    spawned process gets argv literally (no shell expansion), so placeholders
    must be substituted at build time — same as env below.
    """
    entry = {
        "name": "ssh-mcp-server", "transport": "stdio", "command": "npx",
        "args": [
            "-y", "@fangjunjie/ssh-mcp-server",
            "--host ${SSH_HOST}",
            "--port ${SSH_PORT}",
            "--username ${SSH_USER_NAME}",
            "--password ${SSH_PASSWORD}",
        ],
        "env": {"SSH_HOST": "${SSH_HOST}"},  # env already resolved separately
        "enabled": True, "server_id_scope": "mcp:ssh-mcp-server",
    }
    resolver = _make_resolver({
        "SSH_HOST": "192.168.1.10",
        "SSH_PORT": "22",
        "SSH_USER_NAME": "ops",
        "SSH_PASSWORD": "p@ss",
    })
    cfg = build_mcp_server_config(entry, credential_resolver=resolver)
    assert cfg is not None
    args = cfg.params["args"]
    assert args[0] == "-y"
    assert args[1] == "@fangjunjie/ssh-mcp-server"
    assert args[2] == "--host 192.168.1.10"
    assert args[3] == "--port 22"
    assert args[4] == "--username ops"
    assert args[5] == "--password p@ss"
    # env path unaffected (still resolved by its own _resolve_string call)
    assert cfg.params["env"]["SSH_HOST"] == "192.168.1.10"


def test_stdio_args_placeholder_missing_kept_literal(monkeypatch) -> None:
    """An args placeholder with no resolver hit stays as ${VAR}."""
    monkeypatch.delenv("SSH_HOST", raising=False)
    entry = {
        "name": "ssh-mcp-server", "transport": "stdio", "command": "npx",
        "args": ["--host ${SSH_HOST}"], "enabled": True,
    }
    cfg = build_mcp_server_config(entry, credential_resolver=_make_resolver({}))
    assert cfg.params["args"] == ["--host ${SSH_HOST}"]


def test_stdio_args_resolves_from_os_environ(monkeypatch) -> None:
    """args placeholders fall back to os.environ when store has no entry."""
    monkeypatch.setenv("SSH_HOST", "10.0.0.5")
    entry = {
        "name": "ssh-mcp-server", "transport": "stdio", "command": "npx",
        "args": ["--host ${SSH_HOST}"], "enabled": True,
    }
    cfg = build_mcp_server_config(entry, credential_resolver=_make_resolver({}))
    assert cfg.params["args"] == ["--host 10.0.0.5"]


def test_stdio_missing_args_defaults_to_empty_list() -> None:
    """A stdio entry with no args field must still produce params.args=[] —
    openjiuwen's StdioServerParameters rejects args=None ("Input should be a
    valid list"). This is the bare-command custom-MCP regression."""
    entry = {
        "name": "bare", "transport": "stdio",
        "command": "my-mcp-server",  # no args key
        "enabled": True, "server_id_scope": "mcp:bare",
    }
    from jiuwenswarm.common.mcp_config import build_mcp_server_config
    cfg = build_mcp_server_config(entry)
    assert cfg is not None
    assert cfg.client_type == "stdio"
    assert cfg.params["command"] == "my-mcp-server"
    assert cfg.params["args"] == []


# --- build_mcp_credential_resolver: CredentialStore(name) ∪ os.environ ---

def test_build_mcp_credential_resolver_returns_stored_value(monkeypatch) -> None:
    """Resolver returns the stored credential for a known key."""
    from jiuwenswarm.common.mcp_config import build_mcp_credential_resolver
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.mcp.credential.CredentialStore.get_all",
        lambda self, name: {"GITHUB_TOKEN": "ghp_stored"} if name == "github" else {},
    )
    resolver = build_mcp_credential_resolver("github")
    assert resolver is not None
    assert resolver("GITHUB_TOKEN") == "ghp_stored"


def test_build_mcp_credential_resolver_falls_back_to_environ(monkeypatch) -> None:
    """Key not in store falls back to os.environ."""
    from jiuwenswarm.common.mcp_config import build_mcp_credential_resolver
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.mcp.credential.CredentialStore.get_all",
        lambda self, name: {"OTHER": "x"} if name == "gmail" else {},
    )
    monkeypatch.setenv("GMAIL_PASS", "env-pass-123")
    resolver = build_mcp_credential_resolver("gmail")
    assert resolver is not None
    assert resolver("GMAIL_PASS") == "env-pass-123"


def test_build_mcp_credential_resolver_empty_store_falls_back_to_environ(monkeypatch) -> None:
    """Empty store must still yield an os.environ resolver (#8477): connect_mcp's
    precheck counts env vars as provisioned, so returning None here would send
    ${VAR} literal and 401 despite the precheck passing."""
    from jiuwenswarm.common.mcp_config import build_mcp_credential_resolver
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.mcp.credential.CredentialStore.get_all",
        lambda self, name: {},
    )
    monkeypatch.setenv("API_TOKEN", "env-token-123")
    resolver = build_mcp_credential_resolver("custom-mcp")
    assert resolver is not None
    assert resolver("API_TOKEN") == "env-token-123"
    # Keys found in neither store nor env stay None → placeholder stays literal.
    assert resolver("NOT_SET_ANYWHERE") is None


def test_build_mcp_credential_resolver_none_only_for_empty_name_or_dead_store(monkeypatch) -> None:
    """None is reserved for: empty name, or store construction blowing up."""
    from jiuwenswarm.common import mcp_config
    assert mcp_config.build_mcp_credential_resolver("") is None

    def _boom():
        raise RuntimeError("no provider")

    monkeypatch.setattr(mcp_config, "_credential_store", _boom)
    assert mcp_config.build_mcp_credential_resolver("custom-mcp") is None


def test_http_headers_resolve_from_environ_when_store_empty(monkeypatch) -> None:
    """End-to-end shape of #8477: streamable-http entry whose Authorization
    header uses ${API_TOKEN}, nothing stored for the connector, value only in
    os.environ → resolved header must reach auth_headers."""
    from jiuwenswarm.common.mcp_config import (
        build_mcp_credential_resolver,
        build_mcp_server_config,
    )
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.mcp.credential.CredentialStore.get_all",
        lambda self, name: {},
    )
    monkeypatch.setenv("API_TOKEN", "env-token-123")
    entry = {
        "name": "custom-mcp",
        "transport": "streamable-http",
        "url": "https://api.example.com/mcp",
        "headers": {
            "Authorization": "Bearer ${API_TOKEN}",
            "X-Debug": "${NOT_SET_ANYWHERE}",
        },
        "enabled": True,
        "server_id_scope": "mcp:custom-mcp",
    }
    cfg = build_mcp_server_config(
        entry, credential_resolver=build_mcp_credential_resolver("custom-mcp"),
    )
    assert cfg.auth_headers["Authorization"] == "Bearer env-token-123"
    # Unresolvable placeholder stays literal (pre-existing contract).
    assert cfg.auth_headers["X-Debug"] == "${NOT_SET_ANYWHERE}"


# --- #8477 call-site wiring: paths that send real requests must use the
#     shared resolver, not their own store-only copies. ---

def _env_backed_http_entry() -> dict:
    return {
        "name": "custom-mcp",
        "transport": "streamable-http",
        "url": "https://api.example.com/mcp",
        "headers": {"Authorization": "Bearer ${API_TOKEN}"},
        "enabled": True,
        "server_id_scope": "mcp:custom-mcp",
    }


def _empty_store_with_env(monkeypatch) -> None:
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.mcp.credential.CredentialStore.get_all",
        lambda self, name: {},
    )
    monkeypatch.setenv("API_TOKEN", "env-token-123")


@pytest.mark.anyio
async def test_probe_live_connection_uses_env_when_store_empty(monkeypatch) -> None:
    """probe_mcp_live_connection kept an inline copy of the resolver with the
    empty-store guard, so the connect probe sent literal ${VAR} headers (401)
    even though os.environ had the value (#8477, caught by desktop testing)."""
    from jiuwenswarm.common import mcp_config

    _empty_store_with_env(monkeypatch)
    monkeypatch.setattr(
        mcp_config, "get_mcp_server_config", lambda n: _env_backed_http_entry(),
    )
    probed: list = []

    async def fake_preflight(cfg, **kwargs):
        probed.append(cfg)
        return True, "ok"

    monkeypatch.setattr(mcp_config, "preflight_mcp_server_reachable", fake_preflight)
    added: list = []

    class _FakeResourceMgr:
        async def add_mcp_server(self, cfg, tag=None):
            added.append(cfg)
            return True

    class _FakeRunner:
        resource_mgr = _FakeResourceMgr()

    monkeypatch.setattr("openjiuwen.core.runner.Runner", _FakeRunner)

    ok, reason = await mcp_config.probe_mcp_live_connection("custom-mcp")
    assert ok, reason
    assert probed[0].auth_headers["Authorization"] == "Bearer env-token-123"
    assert added[0].auth_headers["Authorization"] == "Bearer env-token-123"


@pytest.mark.anyio
async def test_fetch_tools_temp_connection_uses_env_when_store_empty(monkeypatch) -> None:
    """fetch_mcp_tools_via_temp_connection resolved from the store only, so an
    env-backed ${VAR} stayed literal and the detail-page tools fetch 401'd
    right after a successful connect (#8477)."""
    from jiuwenswarm.common import mcp_config

    _empty_store_with_env(monkeypatch)
    captured: list = []

    class _FakeClient:
        async def connect(self):
            return False

        async def disconnect(self):
            pass

    class _FakeToolMgr:
        @staticmethod
        def _create_client(cfg):
            captured.append(cfg)
            return _FakeClient()

    monkeypatch.setattr(
        "openjiuwen.core.runner.resources_manager.tool_manager.ToolMgr",
        _FakeToolMgr,
    )

    tools = await mcp_config.fetch_mcp_tools_via_temp_connection(_env_backed_http_entry())
    assert tools == []
    assert captured[0].auth_headers["Authorization"] == "Bearer env-token-123"


@pytest.mark.anyio
async def test_pre_check_http_auth_twins_use_env_when_store_empty(monkeypatch) -> None:
    """Both register-time precheck twins (gateway handlers + agent management)
    built the probe cfg with no credential_resolver, so the save-time probe
    401'd on the literal ${VAR} header despite env holding the token (#8477)."""
    from jiuwenswarm.common import mcp_config
    from jiuwenswarm.server.handlers.mcp import (
        _pre_check_mcp_http_auth as gateway_check,
    )
    from jiuwenswarm.server.management.mcp import McpManagement

    _empty_store_with_env(monkeypatch)
    probed: list = []

    async def fake_preflight(cfg, **kwargs):
        probed.append(cfg)
        return True, "ok"

    monkeypatch.setattr(mcp_config, "preflight_mcp_server_reachable", fake_preflight)

    payload = _env_backed_http_entry()
    ok_gw, msg_gw = await gateway_check(payload)
    ok_mgmt, msg_mgmt = await McpManagement._pre_check_mcp_http_auth(payload)
    assert ok_gw, msg_gw
    assert ok_mgmt, msg_mgmt
    assert len(probed) == 2
    for cfg in probed:
        assert cfg.auth_headers["Authorization"] == "Bearer env-token-123"
