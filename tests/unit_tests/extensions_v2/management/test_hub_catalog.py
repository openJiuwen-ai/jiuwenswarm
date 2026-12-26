# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from __future__ import annotations

import io
import json
import tempfile
import zipfile
from pathlib import Path
from shutil import copytree
from types import SimpleNamespace

import pytest

from jiuwenswarm.extensions_v2.management import hub_catalog
from jiuwenswarm.extensions_v2.management.catalog import (
    PackageNotFound,
    build_state_index,
    entry_from_root,
    find_entry,
    list_mine,
    project_detail,
)
from jiuwenswarm.extensions_v2.management.hub_catalog import (
    hub_card,
    hub_detail,
    hub_file_content,
    hub_file_tree,
)
from jiuwenswarm.server.runtime.marketplace.extension_install_state import (
    ActiveInstance,
    ExtensionBundleRecord,
    ExtensionInstallRecord,
    ExtensionInstallState,
)
from jiuwenswarm.server.runtime.marketplace.hub_asset_port import (
    HubAssetDetail,
    HubAssetSummary,
    HubResolvedDownload,
)
from jiuwenswarm.server.runtime.marketplace.hub_asset_type_adapter import (
    get_hub_asset_type_contract,
    resolve_hub_asset_kind,
)
from jiuwenswarm.server.runtime.marketplace.hub_client import HubClient
from jiuwenswarm.server.runtime.marketplace.hub_models import HubVersionDetail

from .support import write_package


def _state() -> SimpleNamespace:
    installed = Path(tempfile.mkdtemp()) / "extension_pkgs" / "webui.login-demo" / "1.0.0"
    installed.mkdir(parents=True)
    return SimpleNamespace(
        active=[SimpleNamespace(package_id="webui.login-demo", root=installed)],
        installed=[installed],
    )


def test_system_plugin_hub_type_contract() -> None:
    assert resolve_hub_asset_kind("system-plugin", "system-plugin") == "system_plugin"
    contract = get_hub_asset_type_contract("system_plugin")
    assert contract.hub_plugin_type == "system-plugin"
    assert contract.local_package_type == "extension"


def test_hub_card_marks_the_matching_package_installed() -> None:
    card = hub_card(
        HubAssetSummary(
            kind="system_plugin",
            asset_id="asset-1",
            display_name="Auth",
            short_description="Sign in",
            public_latest_version="1.0.0",
            icon_uri="https://example.com/icon.png",
            tags=("login",),
            package_name="webui.login-demo",
        ),
        build_state_index(_state()),
    )
    assert card["id"] == "asset-1"
    assert card["installed"] is True
    assert card["active"] is True
    assert card["source"] == "hub"
    assert card["displayName"] == {"zh": "Auth", "en": "Auth"}


@pytest.mark.parametrize(
    ("status", "record_enabled", "expected"),
    [
        ("standby", True, False),
        ("standby", False, False),
        ("failed", True, False),
    ],
)
def test_hub_cards_use_the_record_switch_state(
    tmp_path: Path,
    status: str,
    record_enabled: bool,
    expected: bool,
) -> None:
    package_id = "webui.standby"
    install_dir = tmp_path / "installed"
    installed = install_dir / package_id / "1.0.0"
    installed.mkdir(parents=True)
    store = ExtensionInstallState.for_install_dir(install_dir)
    store.upsert(ExtensionInstallRecord(
        package_id=package_id,
        version="1.0.0",
        origin="hub",
        active=False,
        enabled=record_enabled,
        status=status,
        install_path=str(installed),
    ))
    state = SimpleNamespace(active=[], installed=[])

    card = hub_card(
        HubAssetSummary(
            kind="system_plugin",
            asset_id="asset-standby",
            display_name="Standby",
            short_description="",
            public_latest_version="1.0.0",
            icon_uri="",
            tags=(),
            package_name=package_id,
        ),
        build_state_index(state, store),
        store,
    )
    detail = hub_detail(
        HubAssetDetail(
            kind="system_plugin",
            asset_id="asset-standby",
            version="1.0.0",
            display_name="Standby",
            short_description="",
            detail_description="",
            icon_uri="",
            tags=(),
            package_name=package_id,
        ),
        state,
        store,
    )

    assert card["enabled"] is expected
    assert detail["enabled"] is expected


def test_hub_detail_exposes_profile_and_preview() -> None:
    detail = HubAssetDetail(
        kind="system_plugin",
        asset_id="asset-1",
        version="1.0.0",
        display_name="Auth",
        short_description="Sign in",
        detail_description="# Auth",
        icon_uri="https://example.com/icon.png",
        tags=("login",),
        package_name="webui.login-demo",
        preview_url="https://example.com/preview.png",
        versions=("0.9.0", "1.0.0"),
        package_profile={
            "package_type": "extension",
            "domain": "gateway",
            "details": "## Features",
            "events": [{"name": "ui.ready", "description": "Page mounted"}],
        },
    )
    card = hub_detail(detail, _state())
    assert card["source"] == "hub"
    assert card["version"] == "1.0.0"
    assert card["versions"] == ["0.9.0", "1.0.0"]
    assert card["preview"] == "https://example.com/preview.png"
    assert card["details"] == {"zh": "## Features", "en": "## Features"}
    assert card["readme"] == {"zh": "# Auth", "en": "# Auth"}
    assert card["events"] == [
        {"name": "ui.ready", "description": {"zh": "Page mounted", "en": "Page mounted"}}
    ]


def test_bundle_detail_includes_member_events(tmp_path: Path) -> None:
    root = tmp_path / "demo.bundle" / "1.0.0"
    member = root / "plugins" / "demo.member"
    member.mkdir(parents=True)
    (member / "extension.py").write_text("def create_extension():\n    return None\n", encoding="utf-8")
    (member / "manifest.json").write_text(
        """
        {
          "schemaVersion": 1,
          "package_type": "extension",
          "package": {"id": "demo.member", "version": "1.0.0", "domain": "agentserver"},
          "display": {
            "events": [
              {"name": "ui.ready", "description": {"zh": "成员", "en": "member"}},
              {"name": "ui.click", "description": {"zh": "点击", "en": "click"}}
            ]
          },
          "extensions": [{"id": "main", "runtime": "backend", "module": "extension.py"}]
        }
        """,
        encoding="utf-8",
    )
    (root / "manifest.json").write_text(
        """
        {
          "schemaVersion": 1,
          "package_type": "extension",
          "is_bundle": true,
          "package": {"id": "demo.bundle", "version": "1.0.0"},
          "display": {
            "events": [{"name": "ui.ready", "description": {"zh": "根", "en": "root"}}]
          },
          "members": [{"path": "plugins/demo.member"}]
        }
        """,
        encoding="utf-8",
    )
    entry = entry_from_root(root)
    assert entry is not None
    detail = project_detail(entry, SimpleNamespace(active=[], installed=[]))
    assert [item["name"] for item in detail["events"]] == ["ui.ready", "ui.click"]
    assert detail["events"][0]["description"]["zh"] == "根"


def test_version_detail_reads_preview_url() -> None:
    detail = HubVersionDetail.from_payload(
        {
            "asset_id": "asset-1",
            "version": "1.0.0",
            "plugin_type": "system-plugin",
            "asset_type": "system-plugin",
            "name": "webui.login-demo",
            "preview_url": "https://example.com/preview.png",
        }
    )
    assert detail.preview_url == "https://example.com/preview.png"


def test_preset_package_detail_is_marked_as_builtin(tmp_path: Path) -> None:
    root = write_package(tmp_path / "examples", package_id="local.pkg")
    entry = entry_from_root(root)
    assert entry is not None

    detail = project_detail(entry, SimpleNamespace(active=[], installed=[]))

    assert detail["source"] == "builtin"


def test_find_entry_uses_the_installed_version_when_a_preset_exists(tmp_path: Path) -> None:
    examples = tmp_path / "examples"
    write_package(examples, package_id="webui.demo", version="1.0.0")
    installed = write_package(tmp_path / "staged", package_id="webui.demo", version="1.0.1")
    store_root = tmp_path / "installed" / "webui.demo" / "1.0.1"
    copytree(installed, store_root)
    state = SimpleNamespace(
        active=[
            SimpleNamespace(package_id="webui.demo", version="1.0.1", root=store_root),
        ],
        installed=[store_root],
    )

    entry = find_entry("webui.demo", examples, state, install_dir=tmp_path / "installed")

    assert entry.version == "1.0.1"


def test_find_entry_does_not_discover_an_unaccepted_store_copy(tmp_path: Path) -> None:
    installed = write_package(tmp_path / "installed", package_id="webui.late")

    with pytest.raises(PackageNotFound):
        find_entry(
            "webui.late",
            tmp_path / "examples",
            SimpleNamespace(active=[], installed=[]),
            install_dir=installed.parent,
        )


def test_install_state_prefers_the_active_record(tmp_path: Path) -> None:
    store = ExtensionInstallState.for_install_dir(tmp_path / "installed")
    store.upsert(
        ExtensionInstallRecord(
            package_id="webui.demo",
            version="1.0.1",
            origin="hub",
            installed_at="2026-01-01T00:00:00+00:00",
        )
    )
    store.upsert(
        ExtensionInstallRecord(
            package_id="webui.demo",
            version="1.0.0",
            origin="hub",
            active=False,
            enabled=False,
            installed_at="2026-01-02T00:00:00+00:00",
        )
    )

    assert store.get("webui.demo").version == "1.0.1"


def test_gateway_detail_uses_the_active_record_version(tmp_path: Path) -> None:
    import json

    from jiuwenswarm.extensions_v2.management.catalog import list_mine

    package_id = "webui.application-forms"
    install_dir = tmp_path / "installed"
    roots: list[Path] = []
    for version in ("1.8.4", "1.8.8", "1.8.9"):
        source = write_package(tmp_path / version, package_id=package_id, version=version)
        document = json.loads((source / "manifest.json").read_text())
        document["package"]["domain"] = "gateway"
        (source / "manifest.json").write_text(json.dumps(document))
        root = install_dir / package_id / version
        copytree(source, root)
        roots.append(root)
    store = ExtensionInstallState.for_install_dir(install_dir)
    store.upsert(ExtensionInstallRecord(
        package_id=package_id, version="1.8.8", origin="user",
        active=True, enabled=True, domain="gateway", status="active",
    ))
    store.upsert(ExtensionInstallRecord(
        package_id=package_id, version="1.8.9", origin="user",
        active=False, enabled=True, domain="gateway", status="standby",
    ))
    state = SimpleNamespace(active=[], installed=roots)

    entry = find_entry(package_id, tmp_path / "examples", state, install_dir=install_dir)
    detail = project_detail(entry, state, install_dir=install_dir)
    card = next(
        item for item in list_mine(tmp_path / "examples", state, install_dir=install_dir)
        if item["id"] == package_id
    )

    assert detail["installedVersion"] == "1.8.8"
    assert detail["active"] is True
    assert card["installedVersion"] == "1.8.8"


def test_hub_detail_uses_the_runtime_active_version(tmp_path: Path) -> None:
    installed_root = write_package(
        tmp_path / "installed" / "webui.login-demo",
        package_id="webui.login-demo",
        version="1.0.1",
    )
    state = SimpleNamespace(
        active=[
            SimpleNamespace(
                package_id="webui.login-demo",
                version="1.0.1",
                root=installed_root,
            ),
        ],
        installed=[installed_root],
    )

    detail = hub_detail(
        HubAssetDetail(
            kind="system_plugin",
            asset_id="asset-1",
            version="1.0.1",
            display_name="Auth",
            short_description="Sign in",
            detail_description="# Auth",
            icon_uri="https://example.com/icon.png",
            tags=("login",),
            package_name="webui.login-demo",
        ),
        state,
    )

    assert detail["installedVersion"] == "1.0.1"
    assert detail["active"] is True
    assert detail["enabled"] is True


class _FilePort:
    def __init__(self, content: str | None) -> None:
        self.content = content
        self.calls: list[tuple[str, str, str | None]] = []

    async def list_version_files(
        self, asset_id: str, version: str, *, with_content: str | None = None
    ) -> dict:
        self.calls.append((asset_id, version, with_content))
        files = [
            {"path": "README.md", "size": 6},
            {"path": "assets/avatar.png", "size": 9},
        ]
        return {"files": files, "content": self.content if with_content else None}


def _hub_detail() -> HubAssetDetail:
    return HubAssetDetail(
        kind="system_plugin",
        asset_id="8c64541f99f540949a70d9d69ec08c92",
        version="1.0.0",
        display_name="Auth",
        short_description="Sign in",
        detail_description="",
        icon_uri="",
        tags=(),
        package_name="webui.login-demo",
    )


@pytest.mark.asyncio
async def test_hub_file_tree_and_content_use_the_skillhub_files_endpoint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    port = _FilePort("# demo")
    monkeypatch.setattr(hub_catalog, "query_system_plugin", _query(_hub_detail()))
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.marketplace.hub_extensions.create_default_hub_asset_port",
        lambda: port,
    )

    tree = await hub_file_tree("8c64541f99f540949a70d9d69ec08c92")
    content = await hub_file_content("8c64541f99f540949a70d9d69ec08c92", "README.md")

    assert tree == [
        {
            "path": "assets/",
            "type": "dir",
            "children": [
                {"path": "assets/avatar.png", "type": "file", "size": 9, "previewable": False},
            ],
        },
        {"path": "README.md", "type": "file", "size": 6, "previewable": True},
    ]
    assert content == {"path": "README.md", "content": "# demo"}
    assert port.calls[-1] == (
        "8c64541f99f540949a70d9d69ec08c92",
        "1.0.0",
        "README.md",
    )


@pytest.mark.asyncio
async def test_hub_file_content_falls_back_to_archive_for_binary_download(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jiuwenswarm.server.runtime import extension_package_manager as catalog

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(
            "webui.login-demo/manifest.json",
            json.dumps(
                {"package_type": "extension", "name": "webui.login-demo"}
            ),
        )
        archive.writestr(
            "webui.login-demo/assets/avatar.png",
            b"\x89PNG\r\n\x1a\n\x00\x01",
        )
    archive_body = buffer.getvalue()
    port = _FilePort(None)

    async def resolve_download(request):
        return HubResolvedDownload(
            kind=request.kind,
            asset_id=request.asset_id,
            version=request.version,
            download_url="https://example.com/archive.zip",
            checksum_sha256="a" * 64,
            package_name="webui.login-demo",
        )

    class _Downloader:
        async def download_bytes(self, artifact: HubResolvedDownload) -> bytes:
            assert artifact.download_url == "https://example.com/archive.zip"
            return archive_body

    port.resolve_download = resolve_download
    monkeypatch.setattr(hub_catalog, "query_system_plugin", _query(_hub_detail()))
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.marketplace.hub_extensions.create_default_hub_asset_port",
        lambda: port,
    )
    monkeypatch.setattr(catalog, "create_package_hub_port", lambda kind: port)
    monkeypatch.setattr(
        catalog,
        "_create_package_hub_downloader",
        lambda kind, **kwargs: _Downloader(),
    )

    content = await hub_file_content(
        "8c64541f99f540949a70d9d69ec08c92", "assets/avatar.png"
    )

    assert content["content"] is None
    assert content["download_url"].startswith("data:application/octet-stream;base64,")


@pytest.mark.asyncio
async def test_hub_file_content_rejects_paths_escaping_the_package() -> None:
    with pytest.raises(ValueError):
        await hub_file_content("8c64541f99f540949a70d9d69ec08c92", "../secret.md")


@pytest.mark.asyncio
async def test_hub_client_lists_version_files() -> None:
    class Transport:
        def __init__(self) -> None:
            self.requests: list[dict | None] = []

        async def get_data(self, path, *, params=None):
            self.requests.append(params)
            files = [{"path": "README.md", "size": 6}]
            return {"files": files, "content": "# demo" if params else None}

    transport = Transport()
    client = HubClient(transport=transport)

    listing = await client.list_version_files("asset-1", "1.0.0")
    payload = await client.list_version_files("asset-1", "1.0.0", with_content="README.md")

    assert listing["files"] == [{"path": "README.md", "size": 6}]
    assert payload["content"] == "# demo"
    assert transport.requests == [None, {"with_content": "README.md"}]


def _query(detail: HubAssetDetail):
    async def query(asset_id: str, version: str = "") -> HubAssetDetail:
        assert asset_id == detail.asset_id
        assert version in ("", detail.version)
        return detail

    return query


@pytest.mark.parametrize("runtime_active", [False, True])
@pytest.mark.parametrize("origin", ["hub", "user"])
@pytest.mark.parametrize("target_enabled", [False, True])
def test_catalog_uses_restored_manifest_instead_of_install_record(
    tmp_path: Path, origin: str, target_enabled: bool, runtime_active: bool,
) -> None:
    import json

    from jiuwenswarm.common.system_plugin_recovery import SystemPluginRecovery
    from jiuwenswarm.extensions_v2.management.catalog import list_mine

    package_id = "webui.restore-probe"
    install_dir = tmp_path / "installed"
    source = write_package(tmp_path / "source", package_id=package_id, version="1.0.0")
    root = install_dir / package_id / "1.0.0"
    copytree(source, root)
    manifest_path = root / "manifest.json"
    document = json.loads(manifest_path.read_text())
    document["enable"] = target_enabled
    manifest_path.write_text(json.dumps(document))
    recovery = SystemPluginRecovery(install_dir, tmp_path / "recovery")
    point = recovery.begin_session("catalog-test")
    document["enable"] = not target_enabled
    manifest_path.write_text(json.dumps(document))
    store = ExtensionInstallState.for_install_dir(install_dir)
    store.upsert(ExtensionInstallRecord(
        package_id=package_id, version="1.0.0", origin=origin,
        enabled=not target_enabled, active=not target_enabled,
    ))

    recovery.restore(point["id"])
    active = [SimpleNamespace(package_id=package_id, version="1.0.0", root=root)] if runtime_active else []
    state = SimpleNamespace(active=active, installed=[root])
    card = list_mine(tmp_path / "examples", state, install_dir=install_dir)[0]
    entry = entry_from_root(root)
    assert entry is not None
    detail = project_detail(entry, state, install_dir=install_dir)

    assert store.get(package_id).enabled is not target_enabled
    for result in (card, detail):
        assert result["enabled"] is target_enabled
        assert result["active"] is runtime_active
        assert result["origin"] == origin


def test_project_detail_marks_a_version_that_failed_to_load(tmp_path: Path) -> None:
    package_id = "theme.pkg"
    install_dir = tmp_path / "installed"
    roots: list[Path] = []
    for version in ("2.0.0", "2.2.2"):
        source = write_package(tmp_path / version, package_id=package_id, version=version)
        root = install_dir / package_id / version
        copytree(source, root)
        roots.append(root)
    store = ExtensionInstallState.for_install_dir(install_dir)
    store.upsert(ExtensionInstallRecord(
        package_id=package_id, version="2.0.0", origin="hub",
        active=False, enabled=False, status="failed", error="No module named 'demo'",
    ))
    store.upsert(ExtensionInstallRecord(
        package_id=package_id, version="2.2.2", origin="hub",
        active=True, enabled=True, status="active",
    ))
    entry = entry_from_root(roots[1])
    assert entry is not None

    detail = project_detail(
        entry, SimpleNamespace(active=[], installed=roots), install_dir=install_dir,
    )

    states = {item["version"]: item for item in detail["versionStates"]}
    assert states["2.0.0"]["status"] == "failed"
    assert states["2.0.0"]["error"] == "No module named 'demo'"
    assert states["2.2.2"]["status"] == "active"


def test_hub_cards_follow_a_disabled_bundle_container(tmp_path: Path) -> None:
    install_dir = tmp_path / "installed"
    store = ExtensionInstallState.for_install_dir(install_dir)
    store.upsert_bundle(ExtensionBundleRecord(
        bundle_id="harness.switch", version="1.0.0", origin="hub",
        asset_id="asset-bundle", status="disabled", active=False,
    ))
    state = SimpleNamespace(active=[], installed=[])

    card = hub_card(
        HubAssetSummary(
            kind="system_plugin",
            asset_id="asset-bundle",
            display_name="Harness",
            short_description="",
            public_latest_version="1.0.0",
            icon_uri="",
            tags=(),
            package_name="harness.switch",
        ),
        build_state_index(state, store),
        store,
    )
    detail = hub_detail(
        HubAssetDetail(
            kind="system_plugin",
            asset_id="asset-bundle",
            version="1.0.0",
            display_name="Harness",
            short_description="",
            detail_description="",
            icon_uri="",
            tags=(),
            package_name="harness.switch",
        ),
        state,
        store,
    )

    for result in (card, detail):
        assert result["installed"] is True
        assert result["active"] is False
        assert result["enabled"] is False
        assert result["overallStatus"] == "disabled"


def test_missing_copy_drops_runtime_facts(tmp_path: Path) -> None:
    package_id = "webui.gone"
    install_dir = tmp_path / "installed"
    missing = install_dir / package_id / "1.0.0"
    store = ExtensionInstallState.for_install_dir(install_dir)
    store.upsert(ExtensionInstallRecord(
        package_id=package_id, version="1.0.0", origin="hub",
        active=True, enabled=True, domain="agentserver", status="active",
        install_path=str(missing),
    ))
    state = SimpleNamespace(
        active=[SimpleNamespace(package_id=package_id, root=missing)],
        installed=[missing],
    )

    card = hub_card(
        HubAssetSummary(
            kind="system_plugin",
            asset_id="asset-gone",
            display_name="Gone",
            short_description="",
            public_latest_version="1.0.0",
            icon_uri="",
            tags=(),
            package_name=package_id,
        ),
        build_state_index(state, store),
        store,
        install_dir,
    )
    mine = list_mine(tmp_path / "examples", state, install_dir=install_dir)

    assert card["installed"] is False
    assert mine == []


def test_standby_copy_leaves_the_switch_off(tmp_path: Path) -> None:
    package_id = "webui.application-forms"
    install_dir = tmp_path / "installed"
    source = write_package(tmp_path / "source", package_id=package_id, version="1.8.8")
    document = json.loads((source / "manifest.json").read_text(encoding="utf-8"))
    document["package"]["domain"] = "gateway"
    (source / "manifest.json").write_text(json.dumps(document), encoding="utf-8")
    installed = install_dir / package_id / "1.8.8"
    copytree(source, installed)
    store = ExtensionInstallState.for_install_dir(install_dir)
    store.upsert(ExtensionInstallRecord(
        package_id=package_id, version="1.8.8", origin="hub",
        active=False, enabled=True, domain="gateway", status="standby",
        install_path=str(installed),
    ))
    state = SimpleNamespace(active=[], installed=[installed])

    card = next(
        item for item in list_mine(tmp_path / "examples", state, install_dir=install_dir)
        if item["id"] == package_id
    )
    hub = hub_card(
        HubAssetSummary(
            kind="system_plugin",
            asset_id="asset-forms",
            display_name="Forms",
            short_description="",
            public_latest_version="1.8.8",
            icon_uri="",
            tags=(),
            package_name=package_id,
        ),
        build_state_index(state, store),
        store,
        install_dir,
    )
    detail = project_detail(
        find_entry(package_id, tmp_path / "examples", state, install_dir=install_dir),
        state,
        install_dir=install_dir,
    )

    assert card["enabled"] is False
    assert hub["enabled"] is False
    assert detail["enabled"] is False


def test_cards_and_detail_open_the_last_active_version(tmp_path: Path) -> None:
    package_id = "webui.application-forms"
    install_dir = tmp_path / "installed"
    roots: list[Path] = []
    for version in ("1.8.8", "1.8.9"):
        source = write_package(tmp_path / version, package_id=package_id, version=version)
        document = json.loads((source / "manifest.json").read_text(encoding="utf-8"))
        document["package"]["domain"] = "gateway"
        (source / "manifest.json").write_text(json.dumps(document), encoding="utf-8")
        root = install_dir / package_id / version
        copytree(source, root)
        roots.append(root)
    store = ExtensionInstallState.for_install_dir(install_dir)
    for version in ("1.8.8", "1.8.9"):
        store.upsert(ExtensionInstallRecord(
            package_id=package_id, version=version, origin="hub",
            active=False, enabled=False, domain="gateway", status="disabled",
            install_path=str(install_dir / package_id / version),
        ))
    store.switch_active_instance(ActiveInstance(package_id, "1.8.8", "standalone"))
    store.disable_instance(package_id, kind="standalone")
    state = SimpleNamespace(active=[], installed=list(roots))

    card = next(
        item for item in list_mine(tmp_path / "examples", state, install_dir=install_dir)
        if item["id"] == package_id
    )
    detail = project_detail(
        find_entry(package_id, tmp_path / "examples", state, install_dir=install_dir),
        state,
        install_dir=install_dir,
    )
    hub = hub_card(
        HubAssetSummary(
            kind="system_plugin",
            asset_id="asset-forms",
            display_name="Forms",
            short_description="",
            public_latest_version="1.8.9",
            icon_uri="",
            tags=(),
            package_name=package_id,
        ),
        build_state_index(state, store),
        store,
        install_dir,
    )
    hub_view = hub_detail(
        HubAssetDetail(
            kind="system_plugin",
            asset_id="asset-forms",
            version="1.8.9",
            display_name="Forms",
            short_description="",
            detail_description="",
            icon_uri="",
            tags=(),
            package_name=package_id,
        ),
        state,
        store,
        install_dir,
    )

    assert card["installedVersion"] == "1.8.8"
    assert detail["installedVersion"] == "1.8.8"
    assert hub["installedVersion"] == "1.8.8"
    assert hub_view["installedVersion"] == "1.8.8"


def test_stale_active_record_does_not_override_the_surviving_version(tmp_path: Path) -> None:
    package_id = "webui.application-forms"
    install_dir = tmp_path / "installed"
    source = write_package(tmp_path / "source", package_id=package_id, version="1.8.8")
    document = json.loads((source / "manifest.json").read_text(encoding="utf-8"))
    document["package"]["domain"] = "gateway"
    (source / "manifest.json").write_text(json.dumps(document), encoding="utf-8")
    root = install_dir / package_id / "1.8.8"
    copytree(source, root)
    missing = install_dir / package_id / "1.8.9"
    store = ExtensionInstallState.for_install_dir(install_dir)
    store.upsert(ExtensionInstallRecord(
        package_id=package_id, version="1.8.8", origin="hub",
        active=False, enabled=False, domain="gateway", status="disabled",
        install_path=str(root),
    ))
    store.upsert(ExtensionInstallRecord(
        package_id=package_id, version="1.8.9", origin="hub",
        active=True, enabled=True, domain="gateway", status="active",
        install_path=str(missing),
    ))
    state = SimpleNamespace(
        active=[SimpleNamespace(package_id=package_id, root=missing)],
        installed=[root],
    )

    card = next(
        item for item in list_mine(tmp_path / "examples", state, install_dir=install_dir)
        if item["id"] == package_id
    )
    detail = project_detail(
        find_entry(package_id, tmp_path / "examples", state, install_dir=install_dir),
        state,
        install_dir=install_dir,
    )

    assert card["installedVersion"] == "1.8.8"
    assert card["enabled"] is False
    assert detail["installedVersion"] == "1.8.8"
    assert detail["enabled"] is False
