# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Tests: register_custom_connector stdio command/args handling + transport normalize.

Two bugs fixed:
  1. A custom stdio MCP typed as "npx -y bing-cn-mcp" in the command field
     (args empty) failed: openjiuwen's StdioServerParameters rejects args=None.
     Now the full invocation is split into command + args; bare commands get [].
  2. A custom remote MCP typed as transport="http" failed because openjiuwen's
     client registry doesn't know "http" (only sse/stdio/streamable-http).
     Now register_custom normalizes http -> streamable-http.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

from tests.unit_tests.agentserver.mcp.manifest_helpers import write_manifest

from jiuwenswarm.server.runtime.mcp import registry


def _patch_state_store(monkeypatch):
    """register_custom writes to state.json; stub it to a no-op."""
    from jiuwenswarm.server.runtime.mcp import state_store
    monkeypatch.setattr(state_store, "upsert_mcp_record", lambda *a, **kw: None)


def test_stdio_full_invocation_split_into_command_and_args(monkeypatch) -> None:
    """User types "npx -y bing-cn-mcp" in command, args empty → split into
    command=npx, args=["-y", "bing-cn-mcp"]."""
    _patch_state_store(monkeypatch)
    captured: dict = {}

    def _capture(n, entry, **kw):
        captured.update(entry)
        return entry

    with patch("jiuwenswarm.server.runtime.mcp.state_store.upsert_mcp_record",
               side_effect=_capture):
        result = registry.register_custom_mcp("test-bing", {
            "transport": "stdio",
            "command": "npx -y bing-cn-mcp",
        })
    assert result["command"] == "npx"
    assert result["args"] == ["-y", "bing-cn-mcp"]


def test_stdio_bare_command_gets_empty_args_list(monkeypatch) -> None:
    """A single-token command (no args) gets args=[] so StdioServerParameters
    doesn't reject args=None."""
    _patch_state_store(monkeypatch)
    captured: dict = {}

    def _capture(n, entry, **kw):
        captured.update(entry)
        return entry

    with patch("jiuwenswarm.server.runtime.mcp.state_store.upsert_mcp_record",
               side_effect=_capture):
        result = registry.register_custom_mcp("bare", {
            "transport": "stdio",
            "command": "my-mcp-server",
        })
    assert result["command"] == "my-mcp-server"
    assert result["args"] == []


def test_stdio_explicit_args_not_overwritten(monkeypatch) -> None:
    """If the user supplied args explicitly, the command is NOT split — args
    is used as-is and command stays verbatim."""
    _patch_state_store(monkeypatch)
    captured: dict = {}

    def _capture(n, entry, **kw):
        captured.update(entry)
        return entry

    with patch("jiuwenswarm.server.runtime.mcp.state_store.upsert_mcp_record",
               side_effect=_capture):
        result = registry.register_custom_mcp("explicit", {
            "transport": "stdio",
            "command": "npx",
            "args": ["-y", "bing-cn-mcp"],
        })
    assert result["command"] == "npx"
    assert result["args"] == ["-y", "bing-cn-mcp"]


def test_http_transport_normalized_to_streamable_http(monkeypatch) -> None:
    """transport="http" normalizes to "streamable-http" (openjiuwen only knows
    sse/stdio/streamable-http)."""
    _patch_state_store(monkeypatch)
    captured: dict = {}

    def _capture(n, entry, **kw):
        captured.update(entry)
        return entry

    with patch("jiuwenswarm.server.runtime.mcp.state_store.upsert_mcp_record",
               side_effect=_capture):
        result = registry.register_custom_mcp("remote", {
            "transport": "http",
            "url": "https://example.com/mcp",
        })
    assert result["transport"] == "streamable-http"
    assert result["url"] == "https://example.com/mcp"


def test_sse_transport_kept_verbatim(monkeypatch) -> None:
    """sse is a real openjiuwen client; normalize leaves it as sse."""
    _patch_state_store(monkeypatch)
    captured: dict = {}

    def _capture(n, entry, **kw):
        captured.update(entry)
        return entry

    with patch("jiuwenswarm.server.runtime.mcp.state_store.upsert_mcp_record",
               side_effect=_capture):
        result = registry.register_custom_mcp("sse-conn", {
            "transport": "sse",
            "url": "https://example.com/sse",
        })
    assert result["transport"] == "sse"


def test_custom_mcp_appears_in_list_after_register(tmp_path: Path, monkeypatch) -> None:
    """A registered custom MCP (no marketplace package) surfaces in
    list_marketplace_mcps as disconnected (registered, not connected) —
    the user clicks connect to activate it. A connected custom MCP shows as
    connected."""
    from jiuwenswarm.server.runtime.mcp import state_store
    monkeypatch.setattr(registry, "get_workspace_dir", lambda: tmp_path)
    monkeypatch.setattr(state_store, "get_workspace_dir", lambda: tmp_path)
    # registered (not connected) — what register_custom produces
    state_store.upsert_mcp_record(
        "my-custom", {
            "name": "my-custom", "transport": "stdio",
            "command": "npx", "args": ["-y", "x"],
            "server_id_scope": "mcp:my-custom",
        },
        state="registered",
        integration_type="stdio-mcp",
    )
    # connected — what connect produces after the user clicks connect
    state_store.upsert_mcp_record(
        "live-custom", {
            "name": "live-custom", "transport": "streamable-http",
            "url": "https://x/mcp", "server_id_scope": "mcp:live-custom",
        },
        state="connected",
        integration_type="remote-mcp",
    )
    summaries = registry.list_marketplace_mcps(mcp_filter="local")
    by_name = {s["name"]: s for s in summaries}
    assert "my-custom" in by_name
    assert by_name["my-custom"]["connection_state"] == "disconnected"
    assert by_name["my-custom"]["integration_type"] == "stdio-mcp"
    assert "live-custom" in by_name
    assert by_name["live-custom"]["connection_state"] == "connected"
    # enabled/connected 已从返回字段删除——会话级启用走 chat.send 的 mcp 字段，
    # 非持久 flag。断言字段不存在，防止残留。
    assert "enabled" not in by_name["my-custom"]
    assert "connected" not in by_name["my-custom"]
    assert "enabled" not in by_name["live-custom"]
    assert "connected" not in by_name["live-custom"]
    # builtin filter 只返回预置目录，不含自定义 MCP。
    builtin_summaries = registry.list_marketplace_mcps(mcp_filter="builtin")
    builtin_names = {s["name"] for s in builtin_summaries}
    assert "my-custom" not in builtin_names
    assert "live-custom" not in builtin_names


def test_get_connector_returns_detail_for_custom_mcp(tmp_path: Path, monkeypatch) -> None:
    """get_mcp (mcp.show) returns a detail for a custom MCP with
    no marketplace package, so the frontend's tools panel (which requires
    detail != null) can render."""
    from jiuwenswarm.server.runtime.mcp import state_store
    monkeypatch.setattr(registry, "get_workspace_dir", lambda: tmp_path)
    monkeypatch.setattr(state_store, "get_workspace_dir", lambda: tmp_path)
    state_store.upsert_mcp_record(
        "remote-custom", {"name": "remote-custom", "transport": "streamable-http",
                          "url": "https://x/mcp", "server_id_scope": "mcp:remote-custom"},
        state="connected",
        integration_type="remote-mcp",
    )
    detail = registry.get_mcp("remote-custom")
    assert detail is not None
    assert detail["name"] == "remote-custom"
    assert detail["connection_state"] == "connected"
    # enabled/connected 已从返回字段删除。
    assert "enabled" not in detail
    assert "connected" not in detail
    # show surfaces skills/tools (empty for a custom MCP with no package).
    assert detail["skills"] == []
    assert detail["tools"] == []


def test_list_enabled_false_when_disconnected(tmp_path: Path, monkeypatch) -> None:
    """A registered (not connected) custom MCP reports enabled=false — enabled
    mirrors connected, and a disconnected MCP cannot be enabled (session-level
    enable only applies to connected MCPs)."""
    from jiuwenswarm.server.runtime.mcp import state_store
    monkeypatch.setattr(registry, "get_workspace_dir", lambda: tmp_path)
    monkeypatch.setattr(state_store, "get_workspace_dir", lambda: tmp_path)
    state_store.upsert_mcp_record(
        "stale-custom", {
            "name": "stale-custom", "transport": "stdio",
            "command": "npx", "args": ["-y", "x"],
            "server_id_scope": "mcp:stale-custom",
        },
        state="registered",
        integration_type="stdio-mcp",
    )
    summaries = registry.list_marketplace_mcps(mcp_filter="local")
    by_name = {s["name"]: s for s in summaries}
    assert by_name["stale-custom"]["connection_state"] == "disconnected"
    # enabled/connected 已从返回字段删除。
    assert "connected" not in by_name["stale-custom"]
    assert "enabled" not in by_name["stale-custom"]


def test_stale_legacy_marketplace_record_is_filtered(tmp_path: Path, monkeypatch) -> None:
    """A removed builtin's state record must not render as a custom MCP."""
    from jiuwenswarm.server.runtime.mcp import state_store
    monkeypatch.setattr(registry, "get_workspace_dir", lambda: tmp_path)
    monkeypatch.setattr(state_store, "get_workspace_dir", lambda: tmp_path)
    state_store.upsert_mcp_record(
        "harmonyos-mcp",
        {"name": "harmonyos-mcp", "transport": "stdio", "command": "npx",
         "args": ["-y", "harmonyos-mcp"], "server_id_scope": "mcp:harmonyos-mcp"},
        state="connected",
        integration_type="stdio-mcp",
    )

    summaries = registry.list_marketplace_mcps(mcp_filter="local")
    assert "harmonyos-mcp" not in {s["name"] for s in summaries}
    assert registry.get_mcp("harmonyos-mcp") is None


def test_stale_hub_record_is_filtered(tmp_path: Path, monkeypatch) -> None:
    """A removed Hub package's state record must not render as a custom MCP."""
    from jiuwenswarm.server.runtime.marketplace.hub_install_state import (
        HubInstallRecord,
        HubInstallStateStore,
    )
    from jiuwenswarm.server.runtime.mcp import state_store
    monkeypatch.setattr(registry, "get_workspace_dir", lambda: tmp_path)
    monkeypatch.setattr(state_store, "get_workspace_dir", lambda: tmp_path)
    HubInstallStateStore(tmp_path / "mcp").upsert(
        HubInstallRecord(
            asset_id="mcp-asset-uuid",
            package_id="stale-hub-mcp",
            kind="mcp",
            version="1.0.0",
            checksum_sha256="abc123",
            installed_at="2026-09-02T00:00:00Z",
        )
    )
    state_store.upsert_mcp_record(
        "stale-hub-mcp",
        {"name": "stale-hub-mcp", "transport": "stdio", "command": "npx",
         "args": ["-y", "stale-hub-mcp"], "server_id_scope": "mcp:stale-hub-mcp"},
        state="connected",
        integration_type="stdio-mcp",
    )

    summaries = registry.list_marketplace_mcps(mcp_filter="local")
    assert "stale-hub-mcp" not in {s["name"] for s in summaries}
    assert registry.get_mcp("stale-hub-mcp") is None


def test_connect_custom_mcp_writes_connecting_until_handler_promotes(tmp_path: Path, monkeypatch) -> None:
    """connect on a registered custom MCP (no marketplace package) returns the
    definition and persists it as ``connecting`` (NOT connected).

    The MCP server is registered with the agent by the connect handler's
    ``apply_mcp_change(add)`` AFTER connect_mcp returns — so connect_mcp must
    not pre-write ``connected`` (a phantom connected record would survive any
    later apply failure and drive infinite retries on restart). It writes
    ``connecting`` instead: get_mcp_servers merges connecting (so apply can
    read the entry), the frontend shows "connecting" (not the phantom
    "connected"), and a restart re-registers it (like connected). The handler
    flips state to connected once apply succeeds, and rolls back to registered
    on failure. This test pins the connect_mcp half: state is connecting here;
    the handler-side promotion is covered by the handler tests.

    Regression: clicking connect on a registered custom MCP used to fail with
    "mcp not found" because connect_mcp only looked for a package dir."""
    from jiuwenswarm.server.runtime.mcp import state_store
    monkeypatch.setattr(registry, "get_workspace_dir", lambda: tmp_path)
    monkeypatch.setattr(state_store, "get_workspace_dir", lambda: tmp_path)
    state_store.upsert_mcp_record(
        "my-custom", {
            "name": "my-custom", "transport": "stdio",
            "command": "npx", "args": ["-y", "x"],
            "server_id_scope": "mcp:my-custom",
        },
        state="registered",
        integration_type="stdio-mcp",
    )
    result = registry.connect_mcp("my-custom")
    assert result["name"] == "my-custom"
    assert result["integration_type"] == "stdio-mcp"
    rec = state_store.get_mcp_record("my-custom")
    assert rec["state"] == "connecting"


def test_connect_custom_mcp_not_in_state_raises_keyerror(tmp_path: Path, monkeypatch) -> None:
    """connect on a name that is neither a marketplace package nor in state.json
    raises KeyError (genuine not found)."""
    from jiuwenswarm.server.runtime.mcp import state_store
    monkeypatch.setattr(registry, "get_workspace_dir", lambda: tmp_path)
    monkeypatch.setattr(state_store, "get_workspace_dir", lambda: tmp_path)
    with pytest.raises(KeyError):
        registry.connect_mcp("ghost-custom")


def test_disconnect_custom_mcp_back_to_registered(tmp_path: Path, monkeypatch) -> None:
    """disconnect on a connected custom MCP flips state back to registered
    (keeps the definition so the user can re-connect without re-registering),
    and wipes the stored credential file."""
    from jiuwenswarm.server.runtime.mcp import state_store
    from jiuwenswarm.server.runtime.mcp import credential as cred_mod
    monkeypatch.setattr(registry, "get_workspace_dir", lambda: tmp_path)
    monkeypatch.setattr(state_store, "get_workspace_dir", lambda: tmp_path)
    monkeypatch.setattr(cred_mod, "get_workspace_dir", lambda: tmp_path)
    state_store.upsert_mcp_record(
        "my-custom", {"name": "my-custom", "transport": "streamable-http",
                      "url": "https://x", "server_id_scope": "mcp:my-custom"},
        state="connected",
        integration_type="remote-mcp",
    )
    # Seed a credential so the disconnect wipe has something to delete.
    cred_mod.CredentialStore(workspace_dir=tmp_path).save_token("my-custom", "TOK", "v")
    result = registry.disconnect_mcp("my-custom")
    assert result["removed"] is True
    rec = state_store.get_mcp_record("my-custom")
    assert rec["state"] == "registered"
    # Disconnect wiped the stored token file.
    assert not (tmp_path / "mcp" / "credentials" / "my-custom.json").is_file()


def test_rollback_failed_connect_custom_wipes_stored_tokens(tmp_path: Path, monkeypatch) -> None:
    """rollback_failed_connect on a custom MCP (no package dir) flips state to
    registered AND wipes the CredentialStore token file — otherwise a bad token
    lingers and every retry re-probes with the same wrong value (permanent
    failure, no re-prompt)."""
    from jiuwenswarm.server.runtime.mcp import state_store
    from jiuwenswarm.server.runtime.mcp import credential as cred_mod
    monkeypatch.setattr(registry, "get_workspace_dir", lambda: tmp_path)
    monkeypatch.setattr(state_store, "get_workspace_dir", lambda: tmp_path)
    monkeypatch.setattr(cred_mod, "get_workspace_dir", lambda: tmp_path)
    state_store.upsert_mcp_record(
        "bad-custom", {"name": "bad-custom", "transport": "streamable-http",
                       "url": "https://x", "server_id_scope": "mcp:bad-custom"},
        state="connecting",
        integration_type="remote-mcp",
    )
    cred_mod.CredentialStore(workspace_dir=tmp_path).save_token("bad-custom", "TOK", "wrong")
    cred_file = tmp_path / "mcp" / "credentials" / "bad-custom.json"
    assert cred_file.is_file()  # seeded
    registry.rollback_failed_connect("bad-custom")
    rec = state_store.get_mcp_record("bad-custom")
    assert rec["state"] == "registered"  # definition kept for edit/retry
    assert not cred_file.is_file()  # bad token wiped so retry re-prompts


def test_rollback_failed_connect_marketplace_wipes_stored_tokens(tmp_path: Path, monkeypatch) -> None:
    """rollback_failed_connect on a marketplace MCP (has package dir) removes
    the record + uninstalls skills AND wipes the CredentialStore token file.
    Marketplace MCPs stay in the builtin list after rollback (they're backed by
    package dirs), so wiping is what lets the next connect re-trigger
    credentials_required instead of re-probing with the stale token."""
    from jiuwenswarm.server.runtime.mcp import state_store
    from jiuwenswarm.server.runtime.mcp import credential as cred_mod
    monkeypatch.setattr(registry, "get_workspace_dir", lambda: tmp_path)
    monkeypatch.setattr(state_store, "get_workspace_dir", lambda: tmp_path)
    monkeypatch.setattr(cred_mod, "get_workspace_dir", lambda: tmp_path)
    # Marketplace package dir exists (ssh-mcp-server-like form-B token MCP).
    pkg_dir = tmp_path / "mcp" / "mcp_builtins" / "ssh-mcp-server"
    pkg_dir.mkdir(parents=True)
    (pkg_dir / "mcp.json").write_text(
        '{"mcpServers":{"ssh-mcp-server":{"command":"npx"}}}', encoding="utf-8"
    )
    (pkg_dir / "token-schema.json").write_text('{"fields":[]}', encoding="utf-8")
    write_manifest(pkg_dir, "stdio-mcp", credentials_type="token")
    state_store.upsert_mcp_record(
        "ssh-mcp-server", {"name": "ssh-mcp-server", "transport": "stdio",
                           "command": "npx", "server_id_scope": "mcp:ssh-mcp-server"},
        state="connecting",
        integration_type="stdio-mcp",
    )
    cred_mod.CredentialStore(workspace_dir=tmp_path).save_token("ssh-mcp-server", "SSH_HOST", "bad")
    cred_file = tmp_path / "mcp" / "credentials" / "ssh-mcp-server.json"
    assert cred_file.is_file()  # seeded
    registry.rollback_failed_connect("ssh-mcp-server")
    assert state_store.get_mcp_record("ssh-mcp-server") is None  # record removed
    assert not cred_file.is_file()  # bad token wiped


def test_register_custom_preserves_connected_state_on_edit(tmp_path: Path, monkeypatch) -> None:
    """Editing a connected custom MCP rewrites it as state=registered and
    returns was_connected=True so the handler removes the old live instance;
    the frontend then calls mcp.connect to activate the new config."""
    from jiuwenswarm.server.runtime.mcp import state_store
    monkeypatch.setattr(registry, "get_workspace_dir", lambda: tmp_path)
    monkeypatch.setattr(state_store, "get_workspace_dir", lambda: tmp_path)
    # Seed a connected custom MCP with an old URL.
    state_store.upsert_mcp_record(
        "live-custom", {"name": "live-custom", "transport": "streamable-http",
                        "url": "https://old.example/mcp",
                        "server_id_scope": "mcp:live-custom"},
        state="connected",
        integration_type="remote-mcp",
    )
    # Re-register with a new URL (the edit path).
    result = registry.register_custom_mcp("live-custom", {
        "transport": "streamable-http",
        "url": "https://new.example/mcp",
    })
    # was_connected flag is returned to the handler (not persisted).
    assert result["was_connected"] is True
    assert result["url"] == "https://new.example/mcp"
    # state.json rewritten as registered (frontend reconnects to activate).
    rec = state_store.get_mcp_record("live-custom")
    assert rec["state"] == "registered"
    assert rec["url"] == "https://new.example/mcp"


def test_register_custom_new_mcp_defaults_registered(tmp_path: Path, monkeypatch) -> None:
    """A brand-new custom MCP (no prior record) is written as state=registered,
    was_connected=False — the handler then flips to connected via mcp.connect."""
    from jiuwenswarm.server.runtime.mcp import state_store
    monkeypatch.setattr(registry, "get_workspace_dir", lambda: tmp_path)
    monkeypatch.setattr(state_store, "get_workspace_dir", lambda: tmp_path)
    result = registry.register_custom_mcp("brand-new", {
        "transport": "stdio",
        "command": "my-server",
    })
    assert result["was_connected"] is False
    rec = state_store.get_mcp_record("brand-new")
    assert rec["state"] == "registered"


def test_get_mcp_custom_returns_config_fields_for_edit_prefill(tmp_path: Path, monkeypatch) -> None:
    """get_mcp (mcp.show) echoes transport/command/args/env/url/headers for a
    custom MCP so the edit dialog can pre-fill the form."""
    from jiuwenswarm.server.runtime.mcp import state_store
    monkeypatch.setattr(registry, "get_workspace_dir", lambda: tmp_path)
    monkeypatch.setattr(state_store, "get_workspace_dir", lambda: tmp_path)
    state_store.upsert_mcp_record(
        "remote-custom", {
            "name": "remote-custom", "transport": "streamable-http",
            "url": "https://x/mcp", "server_id_scope": "mcp:remote-custom",
            "headers": {"Authorization": "Bearer abc"},
            "env": {"FOO": "bar"},
            "timeout_s": 30,
        },
        state="connected",
        integration_type="remote-mcp",
    )
    detail = registry.get_mcp("remote-custom")
    assert detail is not None
    assert detail["transport"] == "streamable-http"
    assert detail["url"] == "https://x/mcp"
    assert detail["headers"] == {"Authorization": "Bearer abc"}
    assert detail["env"] == {"FOO": "bar"}
    assert detail["timeout_s"] == 30


def test_register_custom_rejects_name_conflicting_with_builtin(tmp_path: Path, monkeypatch) -> None:
    """A custom MCP whose name collides with a builtin marketplace package dir
    is refused: connect_mcp dispatches by package dir existence, so a custom
    named "feishu" would be silently shadowed by the builtin at connect time.
    Raise McpRegistryError(code=MCP_NAME_CONFLICT) so the frontend can prompt
    the user to rename."""
    from jiuwenswarm.server.runtime.mcp import state_store
    from jiuwenswarm.server.runtime.mcp.registry import (
        CODE_NAME_CONFLICT, McpRegistryError,
    )
    monkeypatch.setattr(registry, "get_workspace_dir", lambda: tmp_path)
    monkeypatch.setattr(state_store, "get_workspace_dir", lambda: tmp_path)
    # Create a builtin package dir so the name collides.
    package = tmp_path / "mcp" / "mcp_builtins" / "feishu"
    package.mkdir(parents=True)
    (package / "cli.json").write_text("{}", encoding="utf-8")
    write_manifest(package, "cli", credentials_type="cli-oauth")
    with pytest.raises(McpRegistryError) as exc_info:
        registry.register_custom_mcp("feishu", {
            "transport": "stdio", "command": "my-feishu",
        })
    assert exc_info.value.code == CODE_NAME_CONFLICT
    # Nothing was written — the builtin record stays untouched.
    assert state_store.get_mcp_record("feishu") is None


def test_register_custom_allows_edit_of_existing_custom_same_name(tmp_path: Path, monkeypatch) -> None:
    """Custom-vs-custom same name is an edit (upsert overwrites the prior
    record), NOT a conflict — only builtin names are reserved. Re-registering
    a custom that already exists must succeed and update the record."""
    from jiuwenswarm.server.runtime.mcp import state_store
    monkeypatch.setattr(registry, "get_workspace_dir", lambda: tmp_path)
    monkeypatch.setattr(state_store, "get_workspace_dir", lambda: tmp_path)
    state_store.upsert_mcp_record(
        "my-custom", {"name": "my-custom", "transport": "stdio",
                      "command": "old", "server_id_scope": "mcp:my-custom"},
        state="connected", integration_type="stdio-mcp",
    )
    result = registry.register_custom_mcp("my-custom", {
        "transport": "stdio", "command": "new",
    })
    assert result["command"] == "new"
    rec = state_store.get_mcp_record("my-custom")
    assert rec["command"] == "new"


def test_register_custom_rejects_overlong_name_before_path_lookup(monkeypatch) -> None:
    """A name over the credential-safe limit must fail as bad_request before
    _resolve_package stats the path, instead of leaking OSError [Errno 36]."""
    _patch_state_store(monkeypatch)
    with patch("jiuwenswarm.server.runtime.mcp.registry._resolve_package") as resolve:
        with pytest.raises(ValueError, match="250 bytes"):
            registry.register_custom_mcp("x" * 251, {
                "transport": "streamable-http",
                "url": "http://127.0.0.1:59993/mcp",
            })
    resolve.assert_not_called()


@pytest.mark.parametrize("name", ["../escape", "a/b", "a\\b", "a:b", ".."])
def test_register_custom_rejects_unsafe_path_name(name: str, monkeypatch) -> None:
    """The name is used as a package/credential path component; separators and
    dot segments must be rejected before any filesystem access."""
    _patch_state_store(monkeypatch)
    with patch("jiuwenswarm.server.runtime.mcp.registry._resolve_package") as resolve:
        with pytest.raises(ValueError, match="invalid path characters"):
            registry.register_custom_mcp(name, {
                "transport": "streamable-http",
                "url": "http://127.0.0.1:59993/mcp",
            })
    resolve.assert_not_called()


def test_register_custom_accepts_credential_safe_max_name(monkeypatch) -> None:
    """The max name plus the credential ".json" suffix must fit NAME_MAX."""
    _patch_state_store(monkeypatch)
    name = "a" * registry._CUSTOM_MCP_NAME_MAX_BYTES
    assert len(f"{name}.json".encode("utf-8")) <= 255
    with patch("jiuwenswarm.server.runtime.mcp.registry._resolve_package", return_value=None):
        result = registry.register_custom_mcp(name, {
            "transport": "streamable-http",
            "url": "http://127.0.0.1:59993/mcp",
        })
    assert result["name"] == name


async def test_show_rejects_overlong_name_before_path_lookup() -> None:
    """mcp.show rejects an over-long name before any package lookup."""
    from jiuwenswarm.server.runtime.mcp import marketplace

    with patch.object(registry, "get_mcp") as get:
        with pytest.raises(ValueError, match="250 bytes"):
            await marketplace.show_mcp_with_hub("x" * 1010)
    get.assert_not_called()


@pytest.mark.parametrize("name", ["../escape", "a/b", "a\\b", "a\0b", ".."])
async def test_show_rejects_unsafe_path_name(name: str) -> None:
    """Separators and dot segments are rejected before any filesystem access."""
    from jiuwenswarm.server.runtime.mcp import marketplace

    with patch.object(registry, "get_mcp") as get:
        with pytest.raises(ValueError, match="invalid path characters"):
            await marketplace.show_mcp_with_hub(name)
    get.assert_not_called()


def test_show_accepts_credential_safe_max_name(monkeypatch) -> None:
    """The max name is still looked up normally (None when nothing matches)."""
    from jiuwenswarm.server.runtime.mcp import state_store
    name = "a" * registry._CUSTOM_MCP_NAME_MAX_BYTES
    monkeypatch.setattr(state_store, "get_mcp_record", lambda *a, **kw: None)
    with patch("jiuwenswarm.server.runtime.mcp.registry._resolve_package", return_value=None):
        assert registry.get_mcp(name) is None


def test_shared_name_validation_rejects_colon() -> None:
    """Names used as filesystem path components must reject the colon character."""
    with pytest.raises(ValueError, match="invalid path characters"):
        registry.validate_mcp_name_path("hub:name")
    with patch("jiuwenswarm.server.runtime.mcp.registry._resolve_package", return_value=None), \
         patch(
             "jiuwenswarm.server.runtime.mcp.state_store.get_mcp_record",
             return_value=None,
         ):
        assert registry.get_mcp("hub:name") is None


@pytest.mark.parametrize("entry", [registry.connect_mcp, registry.disconnect_mcp])
def test_connect_disconnect_reject_overlong_name_before_path_lookup(entry) -> None:
    """connect/disconnect reject an over-long name before the path lookup."""
    with patch("jiuwenswarm.server.runtime.mcp.registry._resolve_package") as resolve:
        with pytest.raises(ValueError, match="250 bytes"):
            entry("x" * 1010)
    resolve.assert_not_called()


def _patch_custom_workspace(tmp_path: Path, monkeypatch) -> None:
    from jiuwenswarm.server.runtime.mcp import credential as cred_mod
    from jiuwenswarm.server.runtime.mcp import state_store
    monkeypatch.setattr(registry, "get_workspace_dir", lambda: tmp_path)
    monkeypatch.setattr(state_store, "get_workspace_dir", lambda: tmp_path)
    monkeypatch.setattr(cred_mod, "get_workspace_dir", lambda: tmp_path)


def test_connect_custom_prompts_for_missing_placeholder_tokens(
    tmp_path: Path, monkeypatch,
) -> None:
    """A custom MCP with ${VAR} placeholders prompts before probing — a
    literal placeholder would only earn a 401 from the server."""
    from jiuwenswarm.server.runtime.mcp import state_store
    _patch_custom_workspace(tmp_path, monkeypatch)
    monkeypatch.delenv("QICHACHA_API_KEY", raising=False)
    state_store.upsert_mcp_record(
        "qcc", {"name": "qcc", "transport": "streamable-http",
                "url": "https://agent.qcc.com/mcp/company/stream",
                "headers": {"Authorization": "${QICHACHA_API_KEY}"},
                "server_id_scope": "mcp:qcc"},
        state="registered",
        integration_type="remote-mcp",
    )
    result = registry.connect_mcp("qcc")
    assert result["credentials_required"] is True
    assert result["required_tokens"] == ["QICHACHA_API_KEY"]
    # Not flipped to connecting: the flow stops at the prompt.
    assert state_store.get_mcp_record("qcc")["state"] == "registered"


def test_connect_custom_proceeds_when_placeholder_token_stored(
    tmp_path: Path, monkeypatch,
) -> None:
    from jiuwenswarm.server.runtime.mcp import credential as cred_mod
    from jiuwenswarm.server.runtime.mcp import state_store
    _patch_custom_workspace(tmp_path, monkeypatch)
    state_store.upsert_mcp_record(
        "qcc", {"name": "qcc", "transport": "streamable-http",
                "url": "https://agent.qcc.com/mcp/company/stream",
                "headers": {"Authorization": "${QICHACHA_API_KEY}"},
                "server_id_scope": "mcp:qcc"},
        state="registered",
        integration_type="remote-mcp",
    )
    cred_mod.CredentialStore(workspace_dir=tmp_path).save_token(
        "qcc", "QICHACHA_API_KEY", "k",
    )
    result = registry.connect_mcp("qcc")
    assert not result.get("credentials_required")
    assert result["auth_required"] is False
    assert state_store.get_mcp_record("qcc")["state"] == "connecting"


def test_rollback_without_wiping_keeps_stored_tokens(
    tmp_path: Path, monkeypatch,
) -> None:
    """A transient probe failure (timeout/unreachable) must not destroy a
    correct token; only an auth rejection wipes it."""
    from jiuwenswarm.server.runtime.mcp import credential as cred_mod
    from jiuwenswarm.server.runtime.mcp import state_store
    _patch_custom_workspace(tmp_path, monkeypatch)
    state_store.upsert_mcp_record(
        "net-custom", {"name": "net-custom", "transport": "streamable-http",
                       "url": "https://x", "server_id_scope": "mcp:net-custom"},
        state="connecting",
        integration_type="remote-mcp",
    )
    cred_mod.CredentialStore(workspace_dir=tmp_path).save_token(
        "net-custom", "TOK", "good",
    )
    cred_file = tmp_path / "mcp" / "credentials" / "net-custom.json"
    assert cred_file.is_file()
    registry.rollback_failed_connect("net-custom", wipe_credentials=False)
    assert state_store.get_mcp_record("net-custom")["state"] == "registered"
    assert cred_file.is_file()
