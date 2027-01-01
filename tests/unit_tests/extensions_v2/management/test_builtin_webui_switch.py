"""A built-in WebUI package follows an application switch: it can be viewed and switched off."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from jiuwenswarm.common.schema.agent import AgentRef, AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.extensions_v2 import builtin_webui, webui_loading
from jiuwenswarm.extensions_v2.management import adapter as adapter_module
from jiuwenswarm.extensions_v2.management import containers as containers_module
from jiuwenswarm.extensions_v2.management.adapter import PackageManagementAdapter, _installed_system_packages
from jiuwenswarm.extensions_v2.management.registry import ExtensionManager

from .support import make_bus

PACKAGE_ID = "demo.navigator"


def _request(method: ReqMethod, params: Any) -> AgentRequest:
    return AgentRequest(
        request_id="builtin-webui-1", channel_id="web", req_method=method, params=params,
        metadata={"trace": "trace-1"}, agent_ref=AgentRef.default(),
    )


def _write_builtin_webui(root: Path) -> Path:
    (root / "assets").mkdir(parents=True)
    manifest = {
        "schemaVersion": 1, "package_type": "extension",
        "package": {"id": PACKAGE_ID, "version": "1.0.0", "domain": "webui"},
        "display": {"name": {"zh": "对话定位", "en": "Navigator"}},
        "frontend": {"entry": "assets/index.js"},
    }
    (root / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    (root / "assets" / "index.js").write_text("export function register() {}", encoding="utf-8")
    (root / "README.md").write_text("# Navigator\n", encoding="utf-8")
    return root


async def _manager(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, builtin_root: Path) -> ExtensionManager:
    manager = ExtensionManager(tmp_path / "store", report_path=tmp_path / "report.yaml")
    await manager.init(make_bus(), host_version="0.2.10")
    monkeypatch.setattr(adapter_module, "get_extension_manager", lambda: manager)
    monkeypatch.setattr(adapter_module, "resolve_install_dir", lambda: manager.install_dir)
    # The launcher's record of the built-in copy: reserved, and outside the managed roots.
    manager.prepared_packages.roots = (
        (builtin_root, {"package_id": PACKAGE_ID, "version": "1.0.0", "domain": "webui"}),
    )
    manager.prepared_packages.reserved = frozenset({PACKAGE_ID})
    return manager


def test_the_switch_is_kept_in_the_user_configuration(monkeypatch: pytest.MonkeyPatch) -> None:
    config: dict[str, Any] = {}
    monkeypatch.setattr("jiuwenswarm.common.config.update_config", lambda mutate: mutate(config))

    assert builtin_webui.builtin_webui_enabled(PACKAGE_ID, config) is True
    builtin_webui.save_builtin_webui_enabled(PACKAGE_ID, False)
    assert config["extensions"]["builtin_webui_disabled"] == [PACKAGE_ID]
    assert builtin_webui.disabled_builtin_webui(config) == frozenset({PACKAGE_ID})
    builtin_webui.save_builtin_webui_enabled(" other.demo ", False)
    assert config["extensions"]["builtin_webui_disabled"] == [PACKAGE_ID, "other.demo"]
    builtin_webui.save_builtin_webui_enabled(PACKAGE_ID, True)
    assert config["extensions"]["builtin_webui_disabled"] == ["other.demo"]
    # Anything but a list leaves every built-in package on.
    assert builtin_webui.disabled_builtin_webui({"extensions": {"builtin_webui_disabled": PACKAGE_ID}}) == frozenset()
    assert builtin_webui.disabled_builtin_webui({"extensions": {}}) == frozenset()
    # A value of another shape is refused instead of being overwritten silently.
    config["extensions"]["builtin_webui_disabled"] = PACKAGE_ID
    with pytest.raises(ValueError):
        builtin_webui.save_builtin_webui_enabled(PACKAGE_ID, True)


def test_a_switched_off_builtin_leaves_the_startup_selection(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    builtin_root = tmp_path / "builtin" / PACKAGE_ID / "1.0.0"
    user_root = tmp_path / "store" / "demo.browser" / "2.0.0"
    data = {
        "packages": [{"package_id": "demo.browser", "version": "2.0.0", "domain": "webui"}],
        "builtins": [
            {"package_id": PACKAGE_ID, "version": "1.0.0", "domain": "webui", "install_path": str(builtin_root)},
            {"package_id": "agent-memory", "version": "2.0.0", "domain": "agentserver", "install_path": str(tmp_path)},
        ],
    }
    monkeypatch.setattr(webui_loading, "builtin_webui_enabled", lambda package_id: package_id != PACKAGE_ID)
    assert webui_loading.webui_package_roots(data, tmp_path / "store") == [user_root]
    monkeypatch.setattr(webui_loading, "builtin_webui_enabled", lambda package_id: True)
    assert webui_loading.webui_package_roots(data, tmp_path / "store") == [user_root, builtin_root]


@pytest.mark.asyncio
async def test_a_builtin_webui_package_can_be_viewed_and_switched(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    builtin_root = _write_builtin_webui(tmp_path / "builtin" / PACKAGE_ID / "1.0.0")
    manager = await _manager(tmp_path, monkeypatch, builtin_root)
    switches: list[tuple[str, bool]] = []
    republished: list[str] = []
    monkeypatch.setattr(adapter_module, "save_builtin_webui_enabled", lambda *args: switches.append(args))
    monkeypatch.setattr(adapter_module, "builtin_webui_enabled", lambda package_id: package_id not in {s[0] for s in switches if not s[1]})

    async def republish(store, package_id):
        republished.append(package_id)

    monkeypatch.setattr(containers_module, "republish_builtin_webui", republish)
    adapter = PackageManagementAdapter()
    try:
        shown = await adapter.handle(_request(ReqMethod.EXTENSIONS_V2_SHOW, {"package_id": PACKAGE_ID}))
        assert shown.ok, shown.payload
        detail = shown.payload["package"]
        assert detail["packageId"] == PACKAGE_ID
        assert detail["source"] == "builtin" and detail["installed"] is True
        assert detail["canToggle"] is True and detail["enabled"] is True and detail["overallStatus"] == "enabled"

        disabled = await adapter.handle(_request(
            ReqMethod.EXTENSIONS_V2_SET_ENABLED, {"package_id": PACKAGE_ID, "enable": False},
        ))
        assert disabled.ok, disabled.payload
        assert disabled.payload["reports"][0]["status"] == "SUCCESS"
        assert switches == [(PACKAGE_ID, False)]
        assert republished == [PACKAGE_ID], "the publication follows the switch at once"

        shown = await adapter.handle(_request(ReqMethod.EXTENSIONS_V2_SHOW, {"package_id": PACKAGE_ID}))
        detail = shown.payload["package"]
        assert detail["enabled"] is False and detail["active"] is False and detail["overallStatus"] == "disabled"
        assert detail["canToggle"] is True, "a switched-off package can be switched on again"

        cards = {
            card["packageId"]: card
            for card in _installed_system_packages(manager, await manager.query(), manager.install_dir)
        }
        assert cards[PACKAGE_ID]["canToggle"] is True and cards[PACKAGE_ID]["overallStatus"] == "disabled"

        enabled = await adapter.handle(_request(
            ReqMethod.EXTENSIONS_V2_SET_ENABLED, {"package_id": PACKAGE_ID, "enable": True},
        ))
        assert enabled.ok and switches[-1] == (PACKAGE_ID, True)

        # The launcher owns the copy: it is not reloaded, removed or read as files from the extension page.
        for method in (ReqMethod.EXTENSIONS_V2_RELOAD, ReqMethod.EXTENSIONS_V2_UNINSTALL,
                       ReqMethod.EXTENSIONS_V2_FILE_LIST):
            response = await adapter.handle(_request(method, {"package_id": PACKAGE_ID}))
            assert not response.ok and response.payload["code"] == "PACKAGE_NOT_FOUND"
    finally:
        await manager.shutdown()
