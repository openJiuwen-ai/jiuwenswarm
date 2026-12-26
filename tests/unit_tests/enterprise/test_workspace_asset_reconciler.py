"""Unit tests for stateless agent-server WorkspaceAssetReconciler (E12 + E13)."""

from __future__ import annotations

import hashlib
import io
import stat
import zipfile
from pathlib import Path

import pytest

from jiuwenswarm.enterprise.capabilities.workspace.asset_reconciler import (
    AssetDeclaration,
    ReconcileError,
    WorkspaceAssetReconciler,
)


def _zip_bytes(files: dict[str, str], *, symlink: str | None = None) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, text in files.items():
            zf.writestr(name, text)
        if symlink:
            info = zipfile.ZipInfo(symlink)
            info.external_attr = (stat.S_IFLNK | 0o777) << 16
            zf.writestr(info, "/etc/passwd")
    return buf.getvalue()


@pytest.mark.asyncio
async def test_reconciler_normalizes_layouts_caches_by_sha256_and_prunes(tmp_path: Path) -> None:
    expert_v1 = _zip_bytes({"wrapper/pkg/expert.yaml": "id: analyst\nversion: '1.0.0'\n"})
    skill_v1 = _zip_bytes({"SKILL.md": "---\nid: writer\n---\nhello"})
    expert_v2 = _zip_bytes({"pkg/expert.yaml": "id: analyst\nversion: '2.0.0'\n"})

    blobs = {
        hashlib.sha256(expert_v1).hexdigest(): expert_v1,
        hashlib.sha256(skill_v1).hexdigest(): skill_v1,
        hashlib.sha256(expert_v2).hexdigest(): expert_v2,
    }
    downloads: list[str] = []

    async def _download(_uri: str, sha: str) -> bytes:
        downloads.append(sha)
        return blobs[sha]

    reconciler = WorkspaceAssetReconciler(tmp_path / "tenant-a", downloader=_download)

    # First reconcile syncs both assets (normalizing double-nested & flat layouts)
    d_expert_v1 = AssetDeclaration(
        asset_type="expert",
        asset_id="analyst",
        version="1.0.0",
        source="preset",
        artifact_uri="artifact://sha256/1",
        sha256=hashlib.sha256(expert_v1).hexdigest(),
    )
    d_skill_v1 = AssetDeclaration(
        asset_type="skill",
        asset_id="writer",
        version="1.0.0",
        source="personal",
        artifact_uri="artifact://sha256/2",
        sha256=hashlib.sha256(skill_v1).hexdigest(),
    )
    r1 = await reconciler.reconcile([d_expert_v1, d_skill_v1])
    assert sorted(r1.synced) == ["expert:analyst", "skill:writer"]
    assert (tmp_path / "tenant-a" / "experts" / "analyst" / "expert.yaml").is_file()
    assert (tmp_path / "tenant-a" / "skills" / "writer" / "SKILL.md").is_file()
    assert len(downloads) == 2

    # Second reconcile with identical sha256 skips downloads completely
    r2 = await reconciler.reconcile([d_expert_v1, d_skill_v1])
    assert r2.synced == []
    assert sorted(r2.skipped_cached) == ["expert:analyst", "skill:writer"]
    assert len(downloads) == 2

    # Third reconcile upgrades analyst to v2 and removes writer
    d_expert_v2 = AssetDeclaration(
        asset_type="expert",
        asset_id="analyst",
        version="2.0.0",
        source="preset",
        artifact_uri="artifact://sha256/3",
        sha256=hashlib.sha256(expert_v2).hexdigest(),
    )
    r3 = await reconciler.reconcile([d_expert_v2])
    assert r3.synced == ["expert:analyst"]
    assert r3.removed == ["skill:writer"]
    assert "2.0.0" in (tmp_path / "tenant-a" / "experts" / "analyst" / "expert.yaml").read_text()
    assert not (tmp_path / "tenant-a" / "skills" / "writer").exists()


@pytest.mark.asyncio
async def test_reconciler_rejects_sha256_mismatch_and_symlinks(tmp_path: Path) -> None:
    good = _zip_bytes({"SKILL.md": "---\nid: s1\n---\n"})
    tampered = _zip_bytes({"SKILL.md": "---\nid: s1\n---\ntampered"})

    async def _bad_download(_uri: str, _sha: str) -> bytes:
        return tampered

    rec = WorkspaceAssetReconciler(tmp_path / "t1", downloader=_bad_download)
    with pytest.raises(ReconcileError, match="sha256 mismatch"):
        await rec.reconcile(
            [
                AssetDeclaration(
                    asset_type="skill",
                    asset_id="s1",
                    version="1.0.0",
                    source="preset",
                    artifact_uri="artifact://bad",
                    sha256=hashlib.sha256(good).hexdigest(),
                )
            ]
        )

    sym = _zip_bytes({"SKILL.md": "---\nid: s2\n---\n"}, symlink="link")

    async def _sym_download(_uri: str, _sha: str) -> bytes:
        return sym

    rec2 = WorkspaceAssetReconciler(tmp_path / "t2", downloader=_sym_download)
    with pytest.raises(ReconcileError, match="symlink"):
        await rec2.reconcile(
            [
                AssetDeclaration(
                    asset_type="skill",
                    asset_id="s2",
                    version="1.0.0",
                    source="preset",
                    artifact_uri="artifact://sym",
                    sha256=hashlib.sha256(sym).hexdigest(),
                )
            ]
        )


@pytest.mark.asyncio
async def test_control_plane_sync_pulls_throttles_and_degrades_gracefully(
    tmp_path: Path,
) -> None:
    import httpx
    from jiuwenswarm.enterprise.capabilities.workspace.asset_reconciler import (
        ControlPlaneAssetSync,
    )

    skill_zip = _zip_bytes({"my-skill/SKILL.md": "---\nid: sync-skill\nversion: '1.0.0'\n---\n# Hi\n"})
    sha = hashlib.sha256(skill_zip).hexdigest()
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers.get("X-Workspace-Asset-Internal-Key") == "secret-k"
        calls.append(request.url.path)
        if request.url.path == "/api/v1/internal/workspace-assets/declarations":
            assert request.url.params["tenant_id"] == "org-a"
            assert request.url.params["user_id"] == "alice"
            assert request.url.params["assistant_id"] == "bot-1"
            return httpx.Response(
                200,
                json={
                    "declarations": [
                        {
                            "asset_type": "skill",
                            "asset_id": "sync-skill",
                            "version": "1.0.0",
                            "source": "preset",
                            "artifact_uri": f"artifact://sha256/{sha}",
                            "sha256": sha,
                            "enabled": True,
                        }
                    ]
                },
            )
        if request.url.path == f"/api/v1/internal/workspace-assets/artifacts/{sha}":
            return httpx.Response(200, content=skill_zip)
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    sync = ControlPlaneAssetSync(
        control_plane_url="http://manager-server.test",
        internal_key="secret-k",
        ttl_seconds=60.0,
        client_factory=lambda: httpx.AsyncClient(transport=transport),
    )

    ws = tmp_path / "ws"
    r1 = await sync.reconcile_workspace(
        ws, tenant_id="org-a", user_id="alice", assistant_id="bot-1"
    )
    assert r1 is not None
    assert r1.synced == ["skill:sync-skill"]
    assert (ws / "skills" / "sync-skill" / "SKILL.md").is_file()
    assert len(calls) == 2

    # Second call within TTL is throttled (zero HTTP calls)
    r2 = await sync.reconcile_workspace(
        ws, tenant_id="org-a", user_id="alice", assistant_id="bot-1"
    )
    assert r2 is None
    assert len(calls) == 2

    # Forced sync re-checks declarations, sees matching sha256 -> zero artifact re-download
    r3 = await sync.reconcile_workspace(
        ws, tenant_id="org-a", user_id="alice", assistant_id="bot-1", force=True
    )
    assert r3 is not None
    assert r3.synced == []
    assert r3.skipped_cached == ["skill:sync-skill"]
    assert len(calls) == 3

    # Outage degrades gracefully to None without deleting cached files
    def failing_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(503)

    sync_down = ControlPlaneAssetSync(
        control_plane_url="http://manager-server.test",
        internal_key="secret-k",
        ttl_seconds=0.0,
        client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(failing_handler)),
    )
    assert (
        await sync_down.reconcile_workspace(
            ws, tenant_id="org-a", user_id="alice", assistant_id="bot-1", force=True
        )
        is None
    )
    assert (ws / "skills" / "sync-skill" / "SKILL.md").is_file()


@pytest.mark.asyncio
async def test_tenant_agent_pool_reconciles_workspace_on_scope_entry(
    tmp_path: Path, monkeypatch
) -> None:
    from types import SimpleNamespace
    import httpx
    from jiuwenswarm.enterprise.capabilities.workspace.asset_reconciler import (
        ControlPlaneAssetSync,
    )
    from jiuwenswarm.enterprise.tenant import tenant_agent_pool as pool_mod

    expert_zip = _zip_bytes({"expert.yaml": "id: auto-expert\nversion: '1.0.0'\n"})
    sha = hashlib.sha256(expert_zip).hexdigest()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/internal/workspace-assets/declarations":
            assert request.url.params["tenant_id"] == "org-a"
            assert request.url.params["assistant_id"] == "assistant-1"
            assert request.url.params["user_id"] == "alice"
            return httpx.Response(
                200,
                json={
                    "declarations": [
                        {
                            "asset_type": "expert",
                            "asset_id": "auto-expert",
                            "version": "1.0.0",
                            "source": "preset",
                            "artifact_uri": f"artifact://sha256/{sha}",
                            "sha256": sha,
                            "enabled": True,
                        }
                    ]
                },
            )
        if request.url.path == f"/api/v1/internal/workspace-assets/artifacts/{sha}":
            return httpx.Response(200, content=expert_zip)
        return httpx.Response(404)

    monkeypatch.setattr(pool_mod, "is_enterprise", lambda: True)
    monkeypatch.setattr(
        pool_mod,
        "get_multi_tenant_user_workspace_dir",
        lambda tenant_key: tmp_path / f"ws_{tenant_key}",
    )
    monkeypatch.setattr(
        pool_mod,
        "seed_tenant_agent_workspace",
        lambda root: (root / "agent" / "workspace").mkdir(parents=True, exist_ok=True),
    )

    class _FakeManager:
        async def cleanup(self) -> None:
            return None

    monkeypatch.setattr(pool_mod, "AgentManager", _FakeManager)

    pool = pool_mod.TenantAgentPool(cache_max_size=10, cache_ttl=60)
    pool._asset_sync = ControlPlaneAssetSync(
        control_plane_url="http://manager-server.test",
        internal_key="secret-k",
        ttl_seconds=60.0,
        client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )

    req = SimpleNamespace(
        group_id="org-a",
        bot_id="assistant-1",
        user_id="alice",
        metadata={},
    )
    async with pool.tenant_scope(req) as manager:
        assert isinstance(manager, _FakeManager)

    tenant_key = pool.extract_tenant_key(req)
    synced_file = (
        tmp_path
        / f"ws_{tenant_key}"
        / "agent"
        / "workspace"
        / "experts"
        / "auto-expert"
        / "expert.yaml"
    )
    assert synced_file.is_file()
    assert "auto-expert" in synced_file.read_text(encoding="utf-8")
