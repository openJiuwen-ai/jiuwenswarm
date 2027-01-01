"""Settings declarations and their connection-bound catalog entry."""

import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.extensions_v2.webui.adapter import WebUIDispatchAdapter
from jiuwenswarm.extensions_v2.webui.contributions import WebUICatalogService
from jiuwenswarm.extensions_v2.webui.settings import SETTINGS_SLOT, parse_settings


def test_removed_settings_entry_is_not_a_registered_slot() -> None:
    from jiuwenswarm.extensions_v2.webui.constants import slot_spec
    assert slot_spec("application.settings.content") is None



@pytest.mark.parametrize("kind,location", [("menu", {}), ("section", {"menu": "general"}),
    ("item", {"menu": "general", "section": "display", "after": "old"})])
def test_settings_declarations_accept_three_location_levels(kind, location) -> None:
    raw = {"slot": SETTINGS_SLOT, "id": "demo", "kind": kind, "location": location, "title": {"zh": "示例", "en": "Example"}}
    if kind == "menu":
        raw["icon"] = "settings"
    if kind == "item":
        raw["renderer"] = {"kind": "webui-tree"}
    assert parse_settings(raw)["location"] == location



@pytest.mark.parametrize("change", [
    {"id": "bad::id"}, {"kind": "unknown"}, {"title": {"zh": "示例"}},
    {"slot": "application.settings.content"}, {"location": {"menu": "general"}},
    {"location": {"menu": "general", "section": "display", "before": "one", "after": "two"}},
    {"renderer": {"kind": "html"}}, {"scope": "unknown"}, {"instanceKey": "bad|key"},
    {"kind": "menu", "location": {}, "icon": "settings", "renderer": {}},
    {"kind": "section", "location": {"menu": "general"}, "renderer": None},
])
def test_settings_declarations_reject_ambiguous_or_invalid_metadata(change) -> None:
    raw = {"slot": SETTINGS_SLOT, "id": "demo", "kind": "item", "location": {"menu": "general", "section": "display"},
           "title": {"zh": "示例", "en": "Example"}, "renderer": {"kind": "webui-tree"}}
    with pytest.raises(ValueError):
        parse_settings({**raw, **change})



@pytest.mark.asyncio
async def test_catalog_request_uses_the_bound_web_connection_without_a_conversation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jiuwenswarm.extensions_v2 import assembly

    package_id = "test.settings-catalog"
    manifest = {
        "schemaVersion": 1,
        "package_type": "extension",
        "package": {"domain": "agentserver", "id": package_id, "version": "1.0.0"},
        "ui": {"apiVersion": 1, "items": [{
            "type": "web.slot.contribution",
            "id": "test-settings",
            "slot": SETTINGS_SLOT,
            "scope": "application",
            "location": {"menu": "general", "section": "display"},
            "title": {"zh": "测试设置", "en": "Test settings"},
            "renderer": {"kind": "webui-tree"},
        }]},
    }
    (tmp_path / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    record = SimpleNamespace(root=tmp_path, package_id=package_id, version="1.0.0", generation=1)
    catalog = WebUICatalogService(lambda: (record,))
    monkeypatch.setattr(assembly, "get_webui_runtime", lambda: SimpleNamespace(catalog=lambda: catalog))
    adapter = WebUIDispatchAdapter()
    request = AgentRequest("catalog-1", channel_id="web", req_method=ReqMethod.WEBUI_SETTINGS_CATALOG,
                           metadata={"ws_id": "tab-1"})
    output = await adapter.handle(request)
    assert output.ok
    assert output.payload["errors"] == {}
    assert [item["package_id"] for item in output.payload["items"]] == [package_id]
    assert "install_path" not in json.dumps(output.payload)
    assert not (await adapter.handle(replace(request, params={"path": "/arbitrary"}))).ok
    assert not (await adapter.handle(replace(request, metadata={}))).ok
    assert not (await adapter.handle(replace(request, channel_id="feishu"))).ok


@pytest.mark.parametrize(("entries", "expected"), [
    ([{"slot": SETTINGS_SLOT, "kind": "menu"}], {}),
    ([{"slot": SETTINGS_SLOT, "kind": "section"}], {}),
    ([{"slot": SETTINGS_SLOT}], {"demo": "SESSION_SETTINGS_UNAVAILABLE"}),
    ([{"slot": SETTINGS_SLOT, "scope": "application"}], {"demo": "SETTINGS_UNAVAILABLE"}),
    ([{"slot": "private.invalid"}], {"demo": "PLUGIN_UI_UNAVAILABLE"}),
    ([{"slot": SETTINGS_SLOT}, {"slot": "private.invalid"}], {"demo": "PLUGIN_UI_UNAVAILABLE"}),
    ([{"slot": SETTINGS_SLOT, "scope": "invalid"}], {"demo": "PLUGIN_UI_UNAVAILABLE"}),
    ([{"type": "web.locale"}, {"slot": SETTINGS_SLOT, "kind": "section"}], {}),
    ([{"type": []}], {"demo": "PLUGIN_UI_UNAVAILABLE"}),
    ([{"type": "web.locale", "resources": {"en": "missing.json"}}], {"demo": "PLUGIN_UI_UNAVAILABLE"}),
])
def test_settings_catalog_classifies_rejected_ui_without_exposing_exceptions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, entries: list[dict], expected: dict,
) -> None:
    from jiuwenswarm.extensions_v2.webui import contributions

    record = SimpleNamespace(root=tmp_path, package_id="demo", version="1.0.0", generation=1)
    items = [{"type": "web.slot.contribution", "id": f"entry{i}", **entry} for i, entry in enumerate(entries)]
    monkeypatch.setattr(contributions, "read_manifest_document", lambda root: {"ui": {"apiVersion": 1, "items": items}})
    catalog = WebUICatalogService(lambda: (record,)).current()
    assert "demo" in catalog.errors
    assert catalog.settings_payload()["errors"] == expected
    assert "private.invalid" not in json.dumps(catalog.settings_payload())


@pytest.mark.parametrize("setting", [
    {"kind": "section", "location": {"menu": "general"}, "title": {"zh": "示例", "en": "Example"}},
    {"location": {"menu": "general", "section": "display"}, "renderer": {"kind": "webui-tree"}},
])
def test_missing_locale_resource_is_not_a_settings_only_failure(tmp_path: Path, setting: dict) -> None:
    manifest = {
        "schemaVersion": 1, "package_type": "extension",
        "package": {"domain": "agentserver", "id": "demo", "version": "1.0.0"},
        "ui": {"apiVersion": 1, "items": [
            {"type": "web.slot.contribution", "slot": SETTINGS_SLOT, "id": "main", **setting},
            {"type": "web.locale", "id": "lang", "resources": {"en": "messages.json"}},
        ]},
    }
    (tmp_path / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    record = SimpleNamespace(root=tmp_path, package_id="demo", version="1.0.0", generation=1)
    service = WebUICatalogService(lambda: (record,))
    assert service.current().settings_payload()["errors"] == {"demo": "PLUGIN_UI_UNAVAILABLE"}

    (tmp_path / "messages.json").write_text("{}", encoding="utf-8")
    assert service.current().settings_payload()["errors"] == {"demo": "PLUGIN_UI_UNAVAILABLE"}
    record.generation += 1
    recovered = service.current().settings_payload()
    assert recovered["errors"] == {}
    assert [item["id"] for item in recovered["items"]] == ["main"]


@pytest.mark.parametrize(("content", "code"), [
    (None, "PLUGIN_MANIFEST_MISSING"),
    (b"{bad json", "PLUGIN_MANIFEST_INVALID_JSON"),
    (b"\xff", "PLUGIN_MANIFEST_INVALID_ENCODING"),
    (b"{}", "PLUGIN_MANIFEST_INVALID"),
])
def test_first_manifest_failure_reports_a_safe_reason_without_known_settings(
    tmp_path: Path, content: bytes | None, code: str,
) -> None:
    if content is not None:
        (tmp_path / "manifest.json").write_bytes(content)
    record = SimpleNamespace(root=tmp_path, package_id="demo", version="1.0.0", generation=1)
    service = WebUICatalogService(lambda: (record,))
    public = service.current().settings_payload()
    assert public["items"] == []
    assert public["errors"] == {"demo": code}
    assert str(tmp_path) not in str(public)


def test_manifest_read_failure_is_reported_even_for_a_package_without_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({
        "schemaVersion": 1, "package_type": "extension",
        "package": {"domain": "agentserver", "id": "demo", "version": "1.0.0"},
    }), encoding="utf-8")
    record = SimpleNamespace(root=tmp_path, package_id="demo", version="1.0.0", generation=1)
    service = WebUICatalogService(lambda: (record,))
    assert not service.current().errors and not service.current().items
    read = Path.read_text

    def deny(path: Path, encoding: str) -> str:
        if path == manifest:
            raise PermissionError(str(path))
        return read(path, encoding=encoding)

    monkeypatch.setattr(Path, "read_text", deny)
    record.generation += 1
    public = service.current().settings_payload()
    assert public["errors"] == {"demo": "PLUGIN_MANIFEST_DENIED"}
    assert str(tmp_path) not in str(public)


@pytest.mark.asyncio
async def test_gateway_registers_both_catalog_and_existing_dispatch(monkeypatch) -> None:
    from agent_gateway.channel_manager.web import webui_handlers

    routes = {}
    channel = SimpleNamespace(channel_id="web", register_method=lambda name, handler: routes.update({name: handler}))
    proxy = AsyncMock(return_value=True)
    monkeypatch.setattr(webui_handlers, "proxy_unary_request", proxy)
    webui_handlers.register_webui_handlers(channel, lambda: object())
    assert {ReqMethod.WEBUI_DISPATCH.value, ReqMethod.WEBUI_SETTINGS_CATALOG.value} <= routes.keys()
    await routes[ReqMethod.WEBUI_SETTINGS_CATALOG.value](SimpleNamespace(_jiuwen_ws_id="tab-1"), "q1", {}, None)
    assert proxy.call_args.kwargs["req_method"].value == ReqMethod.WEBUI_SETTINGS_CATALOG.value
    assert proxy.call_args.kwargs["metadata"] == {"ws_id": "tab-1"}
