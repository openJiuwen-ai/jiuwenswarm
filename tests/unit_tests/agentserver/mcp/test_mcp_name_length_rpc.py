# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Regression tests for MCP identifier validation at each storage/lookup boundary.

Covers:
  1. TUI ``command.mcp`` ``add`` persisting a disabled 251-byte connector,
     followed by Web ``mcp.show`` lookup and ``mcp.delete_custom`` deletion.
  2. Local package directory boundary (255 bytes, no ``.json`` suffix): a valid
     251-byte package directory resolves cleanly, while >255-byte or
     ``ENAMETOOLONG`` probes never leak internal paths.
  3. Remote Hub asset ID boundary: a 251-byte Hub asset ID with a shorter
     package name resolves through ``mcp.show``; invalid/overlong remote IDs
     fail with a controlled ``MCP_BAD_REQUEST`` before contacting the Hub.
  4. Credential filename boundary (250 bytes, reserving ``.json``): enforced in
     ``CredentialStore`` without leaking internal paths.
  5. Malformed UTF-8 (lone surrogates) rejected as ``MCP_BAD_REQUEST``.
"""

from __future__ import annotations

import asyncio
import errno
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from jiuwenswarm.common import mcp_package_manifest
from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.server.management.mcp import McpManagement
from jiuwenswarm.server.runtime.marketplace.hub_asset_port import HubAssetDetail
from jiuwenswarm.server.runtime.marketplace.hub_client import HubClient, HubNotFoundError
from jiuwenswarm.server.runtime.mcp import credential, marketplace, registry, state_store

CREDENTIAL_MAX_BYTES = credential._CREDENTIAL_NAME_MAX_BYTES
PACKAGE_DIR_MAX_BYTES = mcp_package_manifest.PACKAGE_DIR_NAME_MAX_BYTES
HUB_ASSET_ID_MAX_BYTES = marketplace._HUB_ASSET_ID_MAX_BYTES
OVER_ALL_LIMITS = "regbound01" + "x" * 1000


def _host() -> SimpleNamespace:
    sent: list = []

    async def _send(_ws, wire) -> None:
        sent.append(wire)

    host = SimpleNamespace(
        services=SimpleNamespace(
            encode_response=lambda resp, response_id=None: resp,
            send=_send,
        ),
        _agent_manager=SimpleNamespace(
            clear_mcp_credentials=MagicMock(),
            apply_mcp_change=AsyncMock(),
            refresh_skill_rails=AsyncMock(),
            probe_mcp_live_connection=AsyncMock(return_value=(True, "")),
            reload_agents_config=AsyncMock(),
        ),
        _mask_sensitive_fields=lambda item: item,
    )

    mgmt = McpManagement(host)
    mgmt._enterprise_connector_manager = lambda: None
    host._normalize_mcp_payload = mgmt._normalize_mcp_payload
    host._normalize_mcp_add_payload = mgmt._normalize_mcp_add_payload
    host._persist_and_probe_mcp = mgmt._persist_and_probe_mcp
    host.mgmt = mgmt
    host.sent = sent
    return host


def _request(method: ReqMethod, params: dict, *, channel_id: str = "web") -> AgentRequest:
    return AgentRequest(
        request_id="mcp-boundary-test",
        session_id="test-session",
        channel_id=channel_id,
        req_method=method,
        params=params,
    )


def _call(handler_name: str, host: SimpleNamespace, request: AgentRequest):
    host.sent.clear()
    asyncio.run(getattr(host.mgmt, handler_name)(object(), request, asyncio.Lock()))
    assert len(host.sent) == 1
    return host.sent[0]


def _patch_workspace(monkeypatch: pytest.MonkeyPatch, workspace: Path) -> None:
    monkeypatch.setattr(registry, "get_workspace_dir", lambda: workspace)
    monkeypatch.setattr(marketplace, "get_workspace_dir", lambda: workspace)
    monkeypatch.setattr(state_store, "get_workspace_dir", lambda: workspace)
    monkeypatch.setattr(credential, "get_workspace_dir", lambda: workspace)
    from jiuwenswarm.server.runtime.mcp import skill_installer

    monkeypatch.setattr(skill_installer, "get_workspace_dir", lambda: workspace)


def test_tui_add_251_byte_disabled_connector_then_web_show_and_delete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """TUI-persisted 251-byte connector remains readable and deletable via Web RPCs."""
    _patch_workspace(monkeypatch, tmp_path)
    (tmp_path / "mcp" / "mcp_builtins").mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(
        "jiuwenswarm.server.management.mcp.get_config_yaml_mcp_servers",
        lambda: [],
    )
    monkeypatch.setattr(
        "jiuwenswarm.server.management.mcp.get_config",
        lambda: {},
    )
    monkeypatch.setattr(
        "jiuwenswarm.common.mcp_config.fill_mcp_tools_fallback",
        AsyncMock(),
    )

    name = "t" * 251
    host = _host()

    add_resp = _call(
        "_handle_command_mcp",
        host,
        _request(
            ReqMethod.COMMAND_MCP,
            {
                "action": "add",
                "name": name,
                "transport": "streamable-http",
                "url": "http://127.0.0.1:59993/mcp",
                "enabled": False,
            },
            channel_id="tui",
        ),
    )
    assert add_resp.ok is True
    assert state_store.get_mcp_record(name) is not None

    show_resp = _call(
        "_handle_mcp_show",
        host,
        _request(ReqMethod.MCP_SHOW, {"name": name}),
    )
    assert show_resp.ok is True
    assert show_resp.payload["type"] == "detail"
    assert show_resp.payload["item"]["name"] == name
    assert show_resp.payload["item"]["source"] == "customize"

    del_resp = _call(
        "_handle_mcp_delete_custom",
        host,
        _request(ReqMethod.MCP_DELETE_CUSTOM, {"name": name}),
    )
    assert del_resp.ok is True
    assert del_resp.payload["type"] == "deleted"
    assert del_resp.payload["name"] == name
    assert state_store.get_mcp_record(name) is None

    # Second delete cleanly reports not found without leaking internal paths.
    second_del = _call(
        "_handle_mcp_delete_custom",
        host,
        _request(ReqMethod.MCP_DELETE_CUSTOM, {"name": name}),
    )
    assert second_del.ok is False
    assert second_del.payload["code"] == "MCP_NOT_FOUND"
    assert "mcp_builtins" not in second_del.payload["error"]


def test_show_returns_detail_for_valid_251_byte_package_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A 251-byte package directory fits NAME_MAX (255) and resolves via mcp.show."""
    _patch_workspace(monkeypatch, tmp_path)
    monkeypatch.setattr(
        "jiuwenswarm.common.mcp_config.fill_mcp_tools_fallback",
        AsyncMock(),
    )

    pkg_name = "p" * 251
    assert mcp_package_manifest.is_valid_package_dir_name(pkg_name) is True
    assert mcp_package_manifest.validate_package_dir_name("p" * PACKAGE_DIR_MAX_BYTES) == (
        "p" * PACKAGE_DIR_MAX_BYTES
    )

    fake_root = tmp_path / "mcp" / "mcp_builtins" / pkg_name
    manifest = mcp_package_manifest.McpPackageManifest(
        root=fake_root,
        package_id=pkg_name,
        version="1.0.0",
        name=pkg_name,
        description="251-byte package",
        integration_type="remote-mcp",
        integration_file=None,
        credentials_type="none",
        credentials_file=None,
        icon_file=None,
        skill_dirs=(),
        server_name=pkg_name,
        server_config={"url": "https://example.test/mcp"},
        raw={"id": pkg_name, "package_type": "mcp", "name": pkg_name},
    )

    original_is_dir = Path.is_dir

    def _patched_is_dir(self: Path) -> bool:
        if self == fake_root:
            return True
        return original_is_dir(self)

    monkeypatch.setattr(Path, "is_dir", _patched_is_dir)
    monkeypatch.setattr(
        mcp_package_manifest,
        "load_mcp_package",
        lambda path, expected_id=None: manifest if path == fake_root else None,
    )

    host = _host()
    resp = _call(
        "_handle_mcp_show",
        host,
        _request(ReqMethod.MCP_SHOW, {"name": pkg_name}),
    )
    assert resp.ok is True
    assert resp.payload["type"] == "detail"
    assert resp.payload["item"]["name"] == pkg_name
    assert resp.payload["item"]["source"] == "built_in"


def test_show_returns_detail_for_valid_251_byte_hub_asset_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A 251-byte remote Hub asset ID with a shorter package name resolves cleanly."""
    _patch_workspace(monkeypatch, tmp_path)
    (tmp_path / "mcp" / "mcp_builtins").mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(
        "jiuwenswarm.common.mcp_config.fill_mcp_tools_fallback",
        AsyncMock(),
    )

    asset_id = "h" * 251

    class _StubHubPort:
        async def query_asset(self, query):
            assert query.asset_id == asset_id
            return HubAssetDetail(
                kind="mcp",
                asset_id=asset_id,
                version="1.2.3",
                display_name="Short Pkg",
                short_description="Hub package with long asset id",
                detail_description="Detailed description",
                icon_uri="",
                tags=("hub",),
                package_name="short-pkg",
            )

    monkeypatch.setattr(
        marketplace,
        "create_default_hub_asset_port",
        lambda: _StubHubPort(),
    )

    host = _host()
    resp = _call(
        "_handle_mcp_show",
        host,
        _request(ReqMethod.MCP_SHOW, {"id": asset_id}),
    )
    assert resp.ok is True
    assert resp.payload["type"] == "detail"
    assert resp.payload["item"]["id"] == asset_id
    assert resp.payload["item"]["package_name"] == "short-pkg"
    assert resp.payload["item"]["source"] == "hub"


def test_resolve_mcp_package_handles_enametoolong_without_leaking_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Path boundary catches ENAMETOOLONG and never leaks workspace directories."""
    root = tmp_path / "mcp" / "mcp_builtins"
    root.mkdir(parents=True, exist_ok=True)

    # Names > 255 bytes are skipped before any stat/is_dir call.
    def _boom(self: Path) -> bool:
        raise OSError(errno.ENAMETOOLONG, "File name too long", str(self))

    monkeypatch.setattr(Path, "is_dir", _boom)

    assert mcp_package_manifest.resolve_mcp_package("a" * 256, root) is None
    assert mcp_package_manifest.resolve_mcp_package("a" * 200, root) is None
    assert mcp_package_manifest.is_existing_package_dir(root, "a" * 200) is False

    with pytest.raises(mcp_package_manifest.McpPackageError) as exc_info:
        mcp_package_manifest.load_mcp_package(root / ("a" * 200))
    assert "mcp_builtins" not in str(exc_info.value)
    assert str(tmp_path) not in str(exc_info.value)


@pytest.mark.parametrize(
    "name",
    [OVER_ALL_LIMITS, "连" * 200],  # > 512 bytes
)
def test_show_and_delete_overlong_unknown_names_never_leak_internal_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    """Over-long unknown names return controlled errors with no internal paths."""
    _patch_workspace(monkeypatch, tmp_path)
    (tmp_path / "mcp" / "mcp_builtins").mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(marketplace, "_is_enterprise_edition", lambda: False)

    hub_called = {"count": 0}

    class _FailIfCalledHubPort:
        async def query_asset(self, query):
            hub_called["count"] += 1
            raise HubNotFoundError(query.asset_id)

    monkeypatch.setattr(
        marketplace,
        "create_default_hub_asset_port",
        lambda: _FailIfCalledHubPort(),
    )

    host = _host()
    show_resp = _call(
        "_handle_mcp_show",
        host,
        _request(ReqMethod.MCP_SHOW, {"name": name}),
    )
    assert show_resp.ok is False
    assert show_resp.payload["code"] == "MCP_BAD_REQUEST"
    assert "mcp_builtins" not in show_resp.payload["error"]
    assert str(tmp_path) not in show_resp.payload["error"]
    assert hub_called["count"] == 0

    del_resp = _call(
        "_handle_mcp_delete_custom",
        host,
        _request(ReqMethod.MCP_DELETE_CUSTOM, {"name": name}),
    )
    assert del_resp.ok is False
    assert del_resp.payload["code"] == "MCP_NOT_FOUND"
    assert "mcp_builtins" not in del_resp.payload["error"]
    assert str(tmp_path) not in del_resp.payload["error"]


def test_credential_store_enforces_250_byte_limit_without_leaking_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Credential filename boundary enforces 250 bytes (NAME_MAX - len('.json'))."""
    store = credential.CredentialStore(workspace_dir=tmp_path)

    with pytest.raises(ValueError, match=f"at most {CREDENTIAL_MAX_BYTES} bytes") as exc_info:
        store.save_token("c" * (CREDENTIAL_MAX_BYTES + 1), "API_KEY", "secret")
    assert "credentials" not in str(exc_info.value)
    assert str(tmp_path) not in str(exc_info.value)

    def _enametoolong(self: Path) -> bool:
        raise OSError(errno.ENAMETOOLONG, "File name too long", str(self))

    monkeypatch.setattr(Path, "is_symlink", _enametoolong)
    with pytest.raises(ValueError, match="filesystem limit") as fs_exc:
        store.save_token("c" * 100, "API_KEY", "secret")
    assert str(tmp_path) not in str(fs_exc.value)


def test_package_dir_and_hub_asset_boundaries_are_validated_independently() -> None:
    """Package dir (255 B), credential (250 B), and Hub asset ID (512 B) each own their limit."""
    assert PACKAGE_DIR_MAX_BYTES == 255
    assert CREDENTIAL_MAX_BYTES == 250
    assert HUB_ASSET_ID_MAX_BYTES == 512

    # 251 bytes: valid for package dir and Hub asset ID, rejected for custom registration.
    name_251 = "a" * 251
    assert mcp_package_manifest.validate_package_dir_name(name_251) == name_251
    assert marketplace._validate_hub_package_name(name_251) == name_251
    assert marketplace._validate_remote_asset_id(name_251) == name_251
    with pytest.raises(ValueError, match=f"at most {CREDENTIAL_MAX_BYTES} bytes"):
        registry._validate_custom_name(name_251)

    # 256 bytes: rejected for package dir, still valid for Hub asset ID.
    name_256 = "a" * 256
    with pytest.raises(ValueError, match=f"at most {PACKAGE_DIR_MAX_BYTES} bytes"):
        mcp_package_manifest.validate_package_dir_name(name_256)
    with pytest.raises(ValueError, match=f"at most {PACKAGE_DIR_MAX_BYTES} bytes"):
        marketplace._validate_hub_package_name(name_256)
    assert marketplace._validate_remote_asset_id(name_256) == name_256

    # 513 bytes: rejected at Hub client boundary.
    client = HubClient(transport=MagicMock())
    with pytest.raises(ValueError, match=f"at most {HUB_ASSET_ID_MAX_BYTES} bytes"):
        asyncio.run(client.get_plugin("a" * (HUB_ASSET_ID_MAX_BYTES + 1)))


@pytest.mark.parametrize(
    ("handler_name", "method", "params"),
    [
        ("_handle_mcp_show", ReqMethod.MCP_SHOW, {"name": "bad\ud800name"}),
        ("_handle_mcp_delete_custom", ReqMethod.MCP_DELETE_CUSTOM, {"name": "bad\ud800name"}),
    ],
)
def test_lone_surrogate_is_bad_request_not_internal_error(
    handler_name: str, method: ReqMethod, params: dict
) -> None:
    host = _host()
    resp = _call(handler_name, host, _request(method, params))
    assert resp.ok is False
    assert resp.payload["code"] == "MCP_BAD_REQUEST"
    assert "valid UTF-8" in resp.payload["error"]
