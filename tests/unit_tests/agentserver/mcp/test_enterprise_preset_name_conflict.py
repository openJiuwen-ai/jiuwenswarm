"""Enterprise preset names cannot be reused by plaza or custom connectors."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from jiuwenswarm.server.runtime.mcp import marketplace
from jiuwenswarm.server.runtime.mcp import marketplace_ops
from jiuwenswarm.server.runtime.mcp.registry import CODE_NAME_CONFLICT, McpRegistryError


PRESET_ENTITY = {
    "enabled": True,
    "template_name": "预置",
    "mcp_entry": {
        "name": "shared",
        "url": "http://example/orders",
        "transport": "streamable-http",
    },
}


@pytest.mark.asyncio
async def test_reject_preset_name_conflict_in_enterprise(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(marketplace, "_is_enterprise_edition", lambda: True)
    monkeypatch.setattr(
        marketplace,
        "_load_enterprise_preset_mcp_entities",
        AsyncMock(return_value=[PRESET_ENTITY]),
    )

    with pytest.raises(McpRegistryError) as exc_info:
        await marketplace.reject_enterprise_preset_name_conflict("shared", object())

    assert exc_info.value.code == CODE_NAME_CONFLICT


@pytest.mark.asyncio
async def test_reject_preset_name_conflict_skips_personal(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(marketplace, "_is_enterprise_edition", lambda: False)
    load = AsyncMock(return_value=[PRESET_ENTITY])
    monkeypatch.setattr(marketplace, "_load_enterprise_preset_mcp_entities", load)

    await marketplace.reject_enterprise_preset_name_conflict("shared", object())

    load.assert_not_called()


@pytest.mark.asyncio
async def test_show_prefers_preset_over_same_name_hub_package(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(marketplace, "_is_enterprise_edition", lambda: True)
    monkeypatch.setattr(
        marketplace,
        "_load_enterprise_preset_mcp_entities",
        AsyncMock(return_value=[PRESET_ENTITY]),
    )
    monkeypatch.setattr(marketplace, "_attach_preset_connector_tools", AsyncMock())
    monkeypatch.setattr(marketplace.registry, "validate_mcp_name_path", lambda name: name)
    monkeypatch.setattr(
        marketplace,
        "_state",
        lambda: SimpleNamespace(get=lambda *args, **kwargs: None),
    )
    monkeypatch.setattr(
        marketplace.registry,
        "get_mcp",
        lambda name: {"name": name, "source": "hub", "url": "http://example/mcp"},
    )

    detail = await marketplace.show_mcp_with_hub("shared", request=object())

    assert detail is not None
    assert detail["source"] == "enterprise"
    assert detail["url"] == "http://example/orders"


@pytest.mark.asyncio
async def test_show_returns_local_when_source_requests_leftover(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(marketplace, "_is_enterprise_edition", lambda: True)
    monkeypatch.setattr(
        marketplace,
        "_load_enterprise_preset_mcp_entities",
        AsyncMock(return_value=[PRESET_ENTITY]),
    )
    monkeypatch.setattr(marketplace, "_attach_preset_connector_tools", AsyncMock())
    monkeypatch.setattr(marketplace.registry, "validate_mcp_name_path", lambda name: name)
    monkeypatch.setattr(
        marketplace,
        "_state",
        lambda: SimpleNamespace(
            get=lambda *args, **kwargs: None,
            get_by_package_id=lambda name: None,
        ),
    )
    monkeypatch.setattr(
        marketplace.registry,
        "get_mcp",
        lambda name: {"name": name, "source": "customize", "url": "http://example/mcp"},
    )

    detail = await marketplace.show_mcp_with_hub(
        "shared", request=object(), source="customize"
    )

    assert detail is not None
    assert detail["source"] == "customize"
    assert detail["url"] == "http://example/mcp"


@pytest.mark.asyncio
async def test_show_returns_hub_when_source_requests_installed_plaza_card(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(marketplace, "_is_enterprise_edition", lambda: True)
    monkeypatch.setattr(
        marketplace,
        "_load_enterprise_preset_mcp_entities",
        AsyncMock(return_value=[PRESET_ENTITY]),
    )
    monkeypatch.setattr(marketplace, "_attach_preset_connector_tools", AsyncMock())
    monkeypatch.setattr(marketplace.registry, "validate_mcp_name_path", lambda name: name)
    monkeypatch.setattr(
        marketplace,
        "_state",
        lambda: SimpleNamespace(
            get=lambda *args, **kwargs: None,
            get_by_package_id=lambda name: None,
        ),
    )
    monkeypatch.setattr(
        marketplace.registry,
        "get_mcp",
        lambda name: {"name": name, "source": "hub", "url": "http://example/mcp"},
    )

    detail = await marketplace.show_mcp_with_hub(
        "shared", request=object(), source="hub"
    )

    assert detail is not None
    assert detail["source"] == "hub"
    assert detail["url"] == "http://example/mcp"


@pytest.mark.asyncio
async def test_show_prefers_preset_when_hub_asset_id_equals_service_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(marketplace, "_is_enterprise_edition", lambda: True)
    monkeypatch.setattr(
        marketplace,
        "_load_enterprise_preset_mcp_entities",
        AsyncMock(return_value=[PRESET_ENTITY]),
    )
    monkeypatch.setattr(marketplace, "_attach_preset_connector_tools", AsyncMock())
    monkeypatch.setattr(marketplace.registry, "validate_mcp_name_path", lambda name: name)
    record = SimpleNamespace(
        asset_id="shared",
        package_id="shared-hub",
        update_time=None,
        source_id="",
        version="",
    )
    monkeypatch.setattr(
        marketplace,
        "_state",
        lambda: SimpleNamespace(
            get=lambda *args, **kwargs: record,
            get_by_package_id=lambda name: None,
        ),
    )
    monkeypatch.setattr(
        marketplace.registry,
        "get_mcp",
        lambda name: {"name": name, "source": "hub", "url": "http://example/mcp"},
    )

    detail = await marketplace.show_mcp_with_hub("shared", request=object())

    assert detail is not None
    assert detail["source"] == "enterprise"
    assert detail["url"] == "http://example/orders"

    leftover = await marketplace.show_mcp_with_hub(
        "shared", request=object(), source="hub"
    )
    assert leftover is not None
    assert leftover["source"] == "hub"
    assert leftover["url"] == "http://example/mcp"


@pytest.mark.asyncio
async def test_uninstall_allows_local_package_when_preset_has_same_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_preset_names(request):  # noqa: ANN001
        return {"shared"}

    monkeypatch.setattr(marketplace_ops, "_enterprise_preset_names", fake_preset_names)
    monkeypatch.setattr(
        marketplace_ops,
        "_apply_remove_after_uninstall",
        AsyncMock(return_value=(True, "")),
    )

    from jiuwenswarm.server.runtime.mcp import registry

    monkeypatch.setattr(
        registry,
        "resolve_package",
        lambda name: SimpleNamespace(package_id=name),
    )
    monkeypatch.setattr(registry, "package_root_source", lambda package: "hub")
    monkeypatch.setattr(
        marketplace,
        "uninstall_hub_mcp",
        lambda name, source_id=None: {"removed": True, "name": name},
    )

    ok, payload = await marketplace_ops.execute_uninstall(
        object(), {"ids": ["shared"]}, request=object()
    )

    assert ok is True
    result = payload["results"][0]
    assert result["ok"] is True
    assert result["source"] == "hub"
