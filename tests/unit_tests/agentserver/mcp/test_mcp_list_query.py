# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""mcp.list query/paging contract (unified list on top of list.query)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from jiuwenswarm.server.runtime.marketplace.listing import CatalogResult
from jiuwenswarm.server.runtime.mcp import marketplace as mcp_marketplace
from jiuwenswarm.server.runtime.mcp import marketplace_ops, registry
from jiuwenswarm.server.runtime.mcp.state_store import get_mcp_record


def _card(name: str, **extra):
    return {
        "id": name,
        "package_name": name,
        "name": name,
        "display_name": name,
        "description": "",
        "category": "Software Development",
        "source": "builtin",
        **extra,
    }


@pytest.fixture
def isolated_workspace(monkeypatch, tmp_path: Path) -> Path:
    """Redirect the workspace so imports never touch the real data root."""
    from jiuwenswarm.server.runtime.mcp import state_store

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    monkeypatch.setattr(registry, "get_workspace_dir", lambda: workspace)
    monkeypatch.setattr(state_store, "get_workspace_dir", lambda: workspace)
    return tmp_path


@pytest.mark.anyio
async def test_execute_list_filters_installed_state(monkeypatch) -> None:
    cards = [
        _card("installed", installed=True),
        _card("available", installed=False),
    ]

    async def fake_list(mcp_filter, **kwargs):  # noqa: ANN001
        return CatalogResult(cards, total=2)

    monkeypatch.setattr(mcp_marketplace, "list_mcps_with_hub", fake_list)
    ok, payload = await marketplace_ops.execute_list(
        {"filter": "plaza", "installed": True}
    )

    assert ok is True
    assert [item["package_name"] for item in payload["items"]] == ["installed"]
    assert payload["total"] == 1


@pytest.mark.anyio
async def test_execute_list_applies_query_sort_and_paging(monkeypatch) -> None:
    calls: list[dict] = []
    cards = [
        _card("alpha", update_time=100),
        _card("beta", update_time=300),
        _card("gamma", update_time=200),
    ]

    async def fake_list(mcp_filter, **kwargs):  # noqa: ANN001
        calls.append({"filter": mcp_filter, **kwargs})
        query = str(kwargs.get("query") or "")
        matched = [card for card in cards if query in card["package_name"]]
        return CatalogResult(matched, total=5)

    monkeypatch.setattr(mcp_marketplace, "list_mcps_with_hub", fake_list)
    ok, payload = await marketplace_ops.execute_list(
        {
            "filter": "plaza",
            "query": "beta",
            "sort_by": "update_time",
            "order": "desc",
            "page": 1,
            "page_size": 2,
        }
    )

    assert ok is True
    assert calls[0]["filter"] == "plaza"
    assert calls[0]["query"] == "beta"
    assert calls[0]["order_by"] == "update_time"
    assert calls[0]["desc"] is True
    # The fake ignores the query; the merged set is still filtered locally.
    assert [item["package_name"] for item in payload["items"]] == ["beta"]
    assert payload["page"] == 1
    assert payload["page_size"] == 2
    assert payload["has_more"] is False


@pytest.mark.anyio
async def test_execute_list_other_category_and_facets(monkeypatch) -> None:
    cards = [
        _card("named", category="Software Development"),
        _card("plain", category=""),
    ]

    async def fake_list(mcp_filter, **kwargs):  # noqa: ANN001
        return CatalogResult(cards)

    monkeypatch.setattr(mcp_marketplace, "list_mcps_with_hub", fake_list)
    ok, payload = await marketplace_ops.execute_list(
        {"filter": "plaza", "category": "other", "page": 1, "page_size": 20}
    )

    assert ok is True
    assert [item["package_name"] for item in payload["items"]] == ["plain"]
    assert {"category": "", "count": 1} in payload["categories"]


@pytest.mark.anyio
async def test_execute_list_accepts_category_id(monkeypatch) -> None:
    calls: list[dict] = []
    cards = [
        _card("alpha", category="Software Development"),
        _card("beta", category="Lifestyle & Health"),
    ]

    async def fake_list(mcp_filter, **kwargs):  # noqa: ANN001
        calls.append({"filter": mcp_filter, **kwargs})
        return CatalogResult(cards)

    monkeypatch.setattr(mcp_marketplace, "list_mcps_with_hub", fake_list)
    ok, payload = await marketplace_ops.execute_list(
        {
            "filter": "plaza",
            "category_id": "software-development",
            "page": 1,
            "page_size": 20,
        }
    )

    assert ok is True
    assert [item["package_name"] for item in payload["items"]] == ["alpha"]
    assert calls[0]["category_id"] == "software-development"


@pytest.mark.anyio
async def test_execute_uninstall_forwards_source_id(monkeypatch) -> None:
    seen: dict = {}

    def fake_uninstall(identifier, *, source_id=None):  # noqa: ANN001
        seen.update(identifier=identifier, source_id=source_id)
        return {"id": "asset", "name": "pkg", "removed": True}

    monkeypatch.setattr(mcp_marketplace, "uninstall_hub_mcp", fake_uninstall)
    monkeypatch.setattr(registry, "resolve_package", lambda name: None)

    ok, payload = await marketplace_ops.execute_uninstall(
        object(),
        {"ids": ["asset"], "source_id": "corp-hub"},
    )

    assert ok is True
    assert seen == {"identifier": "asset", "source_id": "corp-hub"}
    assert payload["results"][0]["source"] == "hub"
    assert payload["results"][0]["package_name"] == "pkg"


@pytest.mark.anyio
async def test_execute_uninstall_cleans_leftover_package_dir(monkeypatch) -> None:
    discarded: list[str] = []

    def fake_uninstall(identifier, *, source_id=None):  # noqa: ANN001
        return {
            "id": identifier, "name": "pkg", "removed": True, "dir_pending": True,
        }

    async def fake_discard(name):  # noqa: ANN001
        discarded.append(name)

    monkeypatch.setattr(mcp_marketplace, "uninstall_hub_mcp", fake_uninstall)
    monkeypatch.setattr(
        mcp_marketplace, "cleanup_hub_mcp_package_dir", lambda name: True
    )
    monkeypatch.setattr(
        "jiuwenswarm.common.mcp_config.discard_probed_mcp", fake_discard
    )
    monkeypatch.setattr(registry, "resolve_package", lambda name: None)

    ok, payload = await marketplace_ops.execute_uninstall(object(), {"ids": ["asset"]})

    assert ok is True
    result = payload["results"][0]
    assert result["ok"] is True
    assert "applied" not in result
    assert discarded == ["pkg"]


@pytest.mark.anyio
async def test_execute_uninstall_reports_package_dir_in_use(monkeypatch) -> None:
    def fake_uninstall(identifier, *, source_id=None):  # noqa: ANN001
        return {
            "id": identifier, "name": "pkg", "removed": True, "dir_pending": True,
        }

    async def fake_discard(_name):  # noqa: ANN001
        return None

    monkeypatch.setattr(mcp_marketplace, "uninstall_hub_mcp", fake_uninstall)
    monkeypatch.setattr(
        mcp_marketplace, "cleanup_hub_mcp_package_dir", lambda name: False
    )
    monkeypatch.setattr(
        "jiuwenswarm.common.mcp_config.discard_probed_mcp", fake_discard
    )
    monkeypatch.setattr(registry, "resolve_package", lambda name: None)

    ok, payload = await marketplace_ops.execute_uninstall(object(), {"ids": ["asset"]})

    assert ok is True
    result = payload["results"][0]
    assert result["applied"] is False
    assert "still in use" in result["error"]


@pytest.mark.anyio
async def test_execute_uninstall_source_mismatch_is_not_found(monkeypatch) -> None:
    def fake_uninstall(identifier, *, source_id=None):  # noqa: ANN001
        return {"id": identifier, "name": identifier, "removed": False}

    monkeypatch.setattr(mcp_marketplace, "uninstall_hub_mcp", fake_uninstall)
    monkeypatch.setattr(registry, "resolve_package", lambda name: None)
    monkeypatch.setattr(
        registry,
        "delete_custom_mcp",
        lambda name: pytest.fail("must not fall back to a custom record"),
    )

    ok, payload = await marketplace_ops.execute_uninstall(
        object(), {"ids": ["asset"], "source_id": "corp-hub"}
    )

    assert ok is True
    result = payload["results"][0]
    assert result["ok"] is False
    assert result["code"] == "MCP_NOT_FOUND"


@pytest.mark.anyio
async def test_execute_uninstall_refuses_enterprise_preset(monkeypatch) -> None:
    async def fake_preset_names(request):  # noqa: ANN001
        return {"preset-connector"}

    monkeypatch.setattr(marketplace_ops, "_enterprise_preset_names", fake_preset_names)
    from jiuwenswarm.server.runtime.mcp import registry
    from jiuwenswarm.server.runtime.mcp import state_store

    monkeypatch.setattr(registry, "resolve_package", lambda name: None)
    monkeypatch.setattr(state_store, "get_mcp_record", lambda name: None)

    ok, payload = await marketplace_ops.execute_uninstall(
        object(), {"ids": ["preset-connector"]}, request=object()
    )

    assert ok is True
    result = payload["results"][0]
    assert result["ok"] is False
    assert result["source"] == "enterprise"
    assert result["code"] == "MCP_BUILTIN_NOT_REMOVABLE"


@pytest.mark.anyio
async def test_execute_list_rejects_unknown_sort() -> None:
    ok, payload = await marketplace_ops.execute_list({"sort_by": "hot"})

    assert not ok
    assert payload["code"] == "MCP_BAD_REQUEST"


@pytest.mark.anyio
async def test_execute_list_maps_value_error_to_bad_request(monkeypatch) -> None:
    async def fake_list(mcp_filter, **kwargs):  # noqa: ANN001
        raise ValueError("source_id is required")

    monkeypatch.setattr(mcp_marketplace, "list_mcps_with_hub", fake_list)
    ok, payload = await marketplace_ops.execute_list({"filter": "hub"})

    assert ok is False
    assert payload["type"] == "bad_request"
    assert payload["code"] == "MCP_BAD_REQUEST"
    assert "source_id" in payload["error"]


def test_import_local_mcp_flat_archive_uses_archive_stem(
    isolated_workspace: Path, tmp_path: Path
) -> None:
    import zipfile

    archive = tmp_path / "demo-mcp.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr(
            "manifest.json",
            json.dumps(
                {
                    "package_type": "mcp",
                    "id": "demo-mcp",
                    "name": "Demo MCP",
                    "description": "",
                    "integration": {"type": "skill-only"},
                }
            ),
        )

    imported = mcp_marketplace.import_local_mcp(str(archive))

    assert imported == {"id": "demo-mcp", "package_name": "demo-mcp"}
    assert (registry._local_packages_dir() / "demo-mcp" / "manifest.json").is_file()


def test_import_local_mcp_copies_package_and_registers(    isolated_workspace: Path, tmp_path: Path
) -> None:
    source = tmp_path / "demo-mcp"
    source.mkdir()
    (source / "manifest.json").write_text(
        json.dumps({"package_type": "mcp", "integration": {"type": "skill-only"}}),
        encoding="utf-8",
    )

    imported = mcp_marketplace.import_local_mcp(str(source))

    assert imported == {"id": "demo-mcp", "package_name": "demo-mcp"}
    assert (registry._local_packages_dir() / "demo-mcp" / "manifest.json").is_file()
    assert get_mcp_record("demo-mcp") is not None
    with pytest.raises(ValueError, match="already exists"):
        mcp_marketplace.import_local_mcp(str(source))
