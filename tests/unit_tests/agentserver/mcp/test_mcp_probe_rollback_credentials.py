# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""JW-79 regression tests: probe-failure rollback must not wipe credentials
unless the failure proves the tokens were rejected (auth 401/403).

A network-class probe failure (timeout / unreachable / 5xx) never reaches the
server's auth layer, so the stored tokens were never validated. Rolling back
every probe failure through ``_wipe_stored_credentials`` would turn a transient
outage into "token deleted + connector reset". These tests pin the rollback
branches directly on the CredentialStore side effect.

Handler-level classification/code coverage lives in
``test_mcp_probe_failure_codes.py``, ``test_mcp_host_oauth_probe_failure.py``
and ``test_command_mcp_handler.py``; this file stays focused on what rollback
keeps or deletes.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from jiuwenswarm.server.runtime.mcp import registry
from tests.unit_tests.agentserver.mcp.manifest_helpers import write_manifest


def _seed_custom(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str = "net-custom"
) -> Path:
    from jiuwenswarm.server.runtime.mcp import credential as cred_mod
    from jiuwenswarm.server.runtime.mcp import state_store

    monkeypatch.setattr(registry, "get_workspace_dir", lambda: tmp_path)
    monkeypatch.setattr(state_store, "get_workspace_dir", lambda: tmp_path)
    monkeypatch.setattr(cred_mod, "get_workspace_dir", lambda: tmp_path)
    state_store.upsert_mcp_record(
        name,
        {
            "name": name,
            "transport": "streamable-http",
            "url": "https://x",
            "server_id_scope": f"mcp:{name}",
        },
        state="connecting",
        integration_type="remote-mcp",
    )
    cred_mod.CredentialStore(workspace_dir=tmp_path).save_token(name, "TOK", "user-secret")
    return tmp_path / "mcp" / "credentials" / f"{name}.json"


def test_rollback_network_failure_keeps_stored_tokens(tmp_path: Path, monkeypatch) -> None:
    """JW-79 core: wipe_credentials=False (network-class probe failure) rolls
    the state back but keeps the stored token file, so the next connect
    reuses the saved token instead of re-prompting."""
    from jiuwenswarm.server.runtime.mcp import state_store

    cred_file = _seed_custom(tmp_path, monkeypatch)
    assert cred_file.is_file()  # seeded

    registry.rollback_failed_connect("net-custom", wipe_credentials=False)

    rec = state_store.get_mcp_record("net-custom")
    assert rec["state"] == "registered"  # definition kept for retry
    assert cred_file.is_file()  # token survives the transient outage


def test_rollback_auth_rejection_wipes_stored_tokens(tmp_path: Path, monkeypatch) -> None:
    """401/403 means the tokens are proven bad: wipe them (legacy behavior)
    so the next connect re-prompts for credentials."""
    from jiuwenswarm.server.runtime.mcp import state_store

    cred_file = _seed_custom(tmp_path, monkeypatch)
    assert cred_file.is_file()

    registry.rollback_failed_connect("net-custom", wipe_credentials=True)

    rec = state_store.get_mcp_record("net-custom")
    assert rec["state"] == "registered"
    assert not cred_file.is_file()  # bad token wiped


def test_rollback_default_wipes_stored_tokens(tmp_path: Path, monkeypatch) -> None:
    """Default (no kwarg) keeps the legacy contract for unclassified callers
    (e.g. cancel_connect's rollback of a connecting record)."""
    cred_file = _seed_custom(tmp_path, monkeypatch)

    registry.rollback_failed_connect("net-custom")

    assert not cred_file.is_file()


def test_rollback_marketplace_network_failure_keeps_credentials(
    tmp_path: Path, monkeypatch
) -> None:
    """Marketplace branch (package dir): a network-class failure rolls back
    skills + record but keeps the token file."""
    from jiuwenswarm.server.runtime.mcp import credential as cred_mod
    from jiuwenswarm.server.runtime.mcp import state_store

    monkeypatch.setattr(registry, "get_workspace_dir", lambda: tmp_path)
    monkeypatch.setattr(state_store, "get_workspace_dir", lambda: tmp_path)
    monkeypatch.setattr(cred_mod, "get_workspace_dir", lambda: tmp_path)
    pkg_dir = tmp_path / "mcp" / "mcp_builtins" / "ssh-mcp-server"
    pkg_dir.mkdir(parents=True)
    (pkg_dir / "mcp.json").write_text(
        '{"mcpServers":{"ssh-mcp-server":{"command":"npx"}}}', encoding="utf-8"
    )
    (pkg_dir / "token-schema.json").write_text('{"fields":[]}', encoding="utf-8")
    write_manifest(pkg_dir, "stdio-mcp", credentials_type="token")
    state_store.upsert_mcp_record(
        "ssh-mcp-server",
        {
            "name": "ssh-mcp-server",
            "transport": "stdio",
            "command": "npx",
            "server_id_scope": "mcp:ssh-mcp-server",
        },
        state="connecting",
        integration_type="stdio-mcp",
    )
    cred_mod.CredentialStore(workspace_dir=tmp_path).save_token(
        "ssh-mcp-server", "SSH_HOST", "user-secret"
    )
    cred_file = tmp_path / "mcp" / "credentials" / "ssh-mcp-server.json"
    assert cred_file.is_file()

    registry.rollback_failed_connect("ssh-mcp-server", wipe_credentials=False)

    assert state_store.get_mcp_record("ssh-mcp-server") is None  # record removed
    assert cred_file.is_file()  # token kept for retry


def test_rollback_empty_name_is_noop() -> None:
    """Guard: empty/whitespace name is a no-op (no raise)."""
    registry.rollback_failed_connect("")
    registry.rollback_failed_connect("   ")
