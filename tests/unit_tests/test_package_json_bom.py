# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Every reader of package manifests and MCP JSON accepts UTF-8 with and without a BOM."""

from __future__ import annotations

import codecs
import importlib.util
import io
import json
import sys
import zipfile
from collections.abc import Callable
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest

from jiuwenswarm.server.runtime import extension_package_manager as catalog

CAPABILITIES = (
    Path(__file__).resolve().parents[2]
    / "jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin/references/capabilities"
)
WriteJson = Callable[[Path, dict[str, Any]], Path]


@pytest.fixture(params=["utf-8", "utf-8-sig"], ids=["no-bom", "bom"])
def encoding(request: pytest.FixtureRequest) -> str:
    return request.param


@pytest.fixture
def write_json(encoding: str) -> WriteJson:
    def write(path: Path, value: dict[str, Any]) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value, ensure_ascii=False), encoding=encoding)
        assert path.read_bytes().startswith(codecs.BOM_UTF8) is (encoding == "utf-8-sig")
        return path

    return write


def _extension_manifest(domain: str = "agentserver") -> dict[str, Any]:
    return {
        "package_type": "extension",
        "schemaVersion": 1,
        "package": {"id": "demo.package", "version": "1.0.0", "domain": domain},
        "display": {"name": "示例"},
        "enable": True,
    }


def _mcp_manifest(integration: dict[str, str], **extra: Any) -> dict[str, Any]:
    return {
        "package_type": "mcp",
        "id": "demo",
        "name": "demo",
        "version": "1.0.0",
        "description": "Demo",
        "display_name": {"zh": "示例", "en": "Demo"},
        "display_description": {"zh": "示例", "en": "Demo"},
        "integration": integration,
        **extra,
    }


def _assert_rewritten_without_bom(path: Path) -> dict[str, Any]:
    raw = path.read_bytes()
    assert not raw.startswith(codecs.BOM_UTF8)
    return json.loads(raw.decode("utf-8"))


def _load_script(relative: str, monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    path = CAPABILITIES / relative
    monkeypatch.syspath_prepend(str(path.parent))
    # Both creator skills ship sibling helpers with the same module names.
    # Setting the key first makes monkeypatch drop the helper again on teardown.
    monkeypatch.setitem(sys.modules, "workspace_paths", None)
    monkeypatch.delitem(sys.modules, "workspace_paths")
    spec = importlib.util.spec_from_file_location(f"bom_{path.stem}", path)
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    return module


# System plugins


def test_extension_manifest_document(tmp_path: Path, write_json: WriteJson) -> None:
    from jiuwenswarm.extensions_v2.manifest_io import read_manifest_document

    document = _extension_manifest()
    write_json(tmp_path / "manifest.json", document)

    assert read_manifest_document(tmp_path) == document


def test_webui_package(tmp_path: Path, write_json: WriteJson) -> None:
    from jiuwenswarm.extensions_v2.management.webui_package_manager import read_webui_package

    manifest = _extension_manifest("webui")
    manifest["frontend"] = {"entry": "assets/main.mjs"}
    manifest["ui"] = {"apiVersion": 1, "items": []}
    write_json(tmp_path / "manifest.json", manifest)
    (tmp_path / "assets").mkdir()
    (tmp_path / "assets/main.mjs").write_text("export function register() {}", encoding="utf-8")

    assert read_webui_package(tmp_path).manifest.package_id == "demo.package"


def test_enable_flag_is_persisted_as_plain_utf8(tmp_path: Path, write_json: WriteJson) -> None:
    from jiuwenswarm.extensions_v2.management.containers import set_manifest_enable

    path = write_json(tmp_path / "manifest.json", _extension_manifest())

    set_manifest_enable(tmp_path, False)

    assert _assert_rewritten_without_bom(path) == {**_extension_manifest(), "enable": False}


def test_recovery_scans_and_restores_manifest(tmp_path: Path, write_json: WriteJson) -> None:
    from jiuwenswarm.common.system_plugin_recovery import SystemPluginRecovery

    install_dir = tmp_path / "extension_pkgs"
    path = install_dir / "demo.package/1.0.0/manifest.json"
    write_json(path, _extension_manifest())
    recovery = SystemPluginRecovery(install_dir, tmp_path / "extension")
    startup = recovery.begin_session("session-one")
    write_json(path, {**_extension_manifest(), "enable": False})

    recovery.restore(startup["id"])

    assert _assert_rewritten_without_bom(path)["enable"] is True


@pytest.mark.parametrize("zipped", [False, True], ids=["directory", "zip"])
def test_cli_source_domain(tmp_path: Path, write_json: WriteJson, zipped: bool) -> None:
    from jiuwenswarm.common.extension_cli import source_domain

    source = tmp_path / "source"
    manifest = write_json(source / "manifest.json", _extension_manifest("gateway"))
    if zipped:
        source = tmp_path / "source.zip"
        with zipfile.ZipFile(source, "w") as archive:
            archive.write(manifest, "manifest.json")

    assert source_domain(source) == "gateway"


# MCP packages


def test_mcp_package_reads_every_declaration(tmp_path: Path, write_json: WriteJson) -> None:
    from jiuwenswarm.common.mcp_package_manifest import load_mcp_package

    package = tmp_path / "demo"
    server = {"command": "npx", "args": ["demo"]}
    write_json(package / "mcp.json", {"mcpServers": {"demo": server}})
    write_json(package / "token-schema.json", {"fields": []})
    write_json(
        package / "manifest.json",
        _mcp_manifest(
            {"type": "stdio-mcp", "file": "mcp.json"},
            credentials={"type": "token", "file": "token-schema.json"},
        ),
    )

    assert load_mcp_package(package).server_config == server


def test_mcp_cli_integration(tmp_path: Path, write_json: WriteJson, monkeypatch: pytest.MonkeyPatch) -> None:
    from jiuwenswarm.server.runtime.mcp import cli_driver

    package = tmp_path / "mcp/mcp_builtins/demo"
    write_json(package / "cli.json", {"runtime": {"type": "node", "version": "20"}})
    write_json(package / "manifest.json", _mcp_manifest({"type": "cli", "file": "cli.json"}))
    monkeypatch.setattr(cli_driver, "get_workspace_dir", lambda: tmp_path)

    assert cli_driver.load_cli_manifest("demo").runtime_type == "node"


def test_mcp_token_schema(tmp_path: Path, write_json: WriteJson, monkeypatch: pytest.MonkeyPatch) -> None:
    from jiuwenswarm.server.runtime.mcp import credential

    schema = {"fields": [{"key": "TOKEN", "required": True}]}
    path = write_json(tmp_path / "token-schema.json", schema)
    monkeypatch.setattr(credential, "_resolve_package", lambda _name: SimpleNamespace(credentials_file=path))

    assert credential.required_tokens_from_schema("demo") == ["TOKEN"]


async def test_connector_install_reads_package_id_from_archive(
    tmp_path: Path, write_json: WriteJson, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jiuwenswarm.extensions.sdk.connector_source import (
        ConnectorArtifactDescriptor,
        ConnectorSearchResult,
        ConnectorSourceConfig,
        ConnectorSourceProvider,
    )
    from jiuwenswarm.server.runtime.connector import ConnectorSourceManager
    from jiuwenswarm.server.runtime.mcp import marketplace

    source = tmp_path / "source"
    write_json(source / "manifest.json", _mcp_manifest({"type": "remote-mcp", "file": "mcp.json"}))
    write_json(source / "mcp.json", {"mcpServers": {"demo": {"url": "https://example.test/mcp"}}})
    body = _zip_directory(source)

    class Provider(ConnectorSourceProvider):
        source_id = provider_type = "corp-hub"
        display_name = "Corp Hub"
        capabilities = frozenset({"search", "get_artifact"})
        download_allowed_hosts = ("artifacts.example.test",)

        async def search(self, request, context):
            return ConnectorSearchResult(items=(), total=0)

        async def get_artifact(self, connector_ref, version_id, context):
            return ConnectorArtifactDescriptor(
                source_id=connector_ref.source_id,
                asset_id=connector_ref.asset_id,
                version_id=version_id,
                download_url="https://artifacts.example.test/demo.zip",
            )

        async def download_artifact(self, descriptor, download_policy=None):
            return body

        async def verify_artifact(self, descriptor, content):
            return None

    workspace = tmp_path / "workspace"
    monkeypatch.setattr(marketplace, "get_workspace_dir", lambda: workspace)
    monkeypatch.setattr(marketplace.registry, "get_workspace_dir", lambda: workspace)
    monkeypatch.setattr(marketplace, "_is_enterprise_edition", lambda: True)
    manager = ConnectorSourceManager()
    manager.register_provider(
        ConnectorSourceConfig(
            source_id="corp-hub", provider_type="corp-hub", enabled=True, capabilities=Provider.capabilities,
        ),
        Provider(),
        display_name="Corp Hub",
    )

    installed = await marketplace.install_hub_mcp(
        "asset", source_id="corp-hub", version_id="1.0.0", manager=manager,
    )

    assert installed["name"] == "demo"


async def test_feishu_cli_integration(tmp_path: Path, write_json: WriteJson) -> None:
    from jiuwenswarm.common.mcp_package_manifest import load_mcp_package
    from jiuwenswarm.server.jiuwenmate.lark_cli_runtime import FeishuCliRuntime
    from tests.unit_tests.server.jiuwenmate.test_lark_cli_runtime import config

    platforms = ("windows", "mac", "linux")
    package = tmp_path / "demo"
    write_json(
        package / "cli.json",
        {
            "runtime": {"type": "node"},
            "init": dict.fromkeys(platforms, "npm install -g @larksuite/cli"),
            "versionCheck": {
                "command": dict.fromkeys(platforms, "lark-cli --version"),
                "minVersion": "1.0.94",
            },
        },
    )
    write_json(package / "manifest.json", _mcp_manifest({"type": "cli", "file": "cli.json"}))

    async def acquire(_root: Path):
        return load_mcp_package(package)

    async def run(argv: list[str], _stdin: Any, _env: dict[str, str]) -> str:
        if "install" in argv:
            prefix = Path(argv[argv.index("--prefix") + 1])
            (prefix / "bin").mkdir(parents=True, exist_ok=True)
            (prefix / "bin/lark-cli").touch()
            (prefix / "lark-cli.cmd").touch()
        return "lark-cli version 1.0.94"

    runtime = FeishuCliRuntime(tmp_path / "jm", config_loader=lambda: config(), package_loader=acquire, runner=run)

    assert (await runtime.prepare("local", "agent-a"))["status"] == "ready"


# Plugin, expert and expert-team packages


def _zip_directory(source: Path) -> bytes:
    body = io.BytesIO()
    with zipfile.ZipFile(body, "w") as archive:
        for path in sorted(source.rglob("*")):
            if path.is_file():
                archive.write(path, path.relative_to(source).as_posix())
    return body.getvalue()


@pytest.fixture
def plugin(tmp_path: Path, write_json: WriteJson) -> Path:
    """A plugin that declares MCP servers through both a file and a directory."""
    root = tmp_path / "demo-plugin"
    write_json(
        root / "manifest.json",
        {
            "package_type": "plugin",
            "id": "demo-plugin",
            "name": "demo-plugin",
            "version": "1.0.0",
            "description": "Demo",
            "mcps": [{"file": "config/server.json"}, {"dir": "mcps"}],
        },
    )
    write_json(
        root / "config/server.json",
        {"mcpServers": {"from-file": {"command": "npx", "env": {"API_KEY": "plain-value"}}}},
    )
    write_json(root / "mcps/mcp.json", {"mcpServers": {"from-dir": {"command": "npx"}}})
    return root


def test_installed_package_manifest_and_mcps(plugin: Path) -> None:
    manifest = catalog.read_package_manifest(plugin)

    assert manifest is not None and manifest["id"] == "demo-plugin"
    assert [card["id"] for card in catalog._map_mcps(plugin, manifest)] == ["from-file", "from-dir"]


def test_hub_archive_manifest_and_mcps(plugin: Path) -> None:
    body = _zip_directory(plugin)

    root = catalog._inspect_hub_preview_zip(body, kind_label="plugin", package_type="plugin")
    card = catalog._build_show_card_from_zip(body, root, package_type="plugin", package_id="demo-plugin")

    assert card is not None
    assert [item["id"] for item in card["mcps"]] == ["from-file", "from-dir"]


@pytest.mark.parametrize("zipped", [False, True], ids=["directory", "zip"])
def test_mcp_json_preview_is_parsed_and_redacted(plugin: Path, zipped: bool) -> None:
    if zipped:
        preview = catalog._read_previewable_file_from_zip(_zip_directory(plugin), "", "config/server.json")
    else:
        preview = catalog._read_previewable_file(plugin, "config/server.json")

    server = json.loads(preview["content"])["mcpServers"]["from-file"]
    assert server["command"] == "npx"
    assert server["env"]["API_KEY"] != "plain-value"


def test_agent_group_scan(tmp_path: Path, write_json: WriteJson) -> None:
    from jiuwenswarm.agents.harness.team.expert_org.agent_group_scan import scan_agent_group_dirs

    write_json(tmp_path / "demo/manifest.json", {"name": "demo", "package_type": "agent_group"})

    assert [name for name, _ in scan_agent_group_dirs([("local", tmp_path)])] == ["demo"]


def test_agent_group_archive_root(tmp_path: Path, write_json: WriteJson) -> None:
    from jiuwenswarm.server.runtime.marketplace.hub_asset_installer import _find_package_root

    write_json(tmp_path / "group/manifest.json", {"package_type": "agent_group"})

    assert _find_package_root(tmp_path, "agent_group") == tmp_path / "group"


# Publishing


def test_publish_defaults(plugin: Path) -> None:
    from jiuwenswarm.server.runtime.marketplace.asset_publish_api import _defaults

    assert _defaults("plugin", "demo-plugin", plugin)["version"] == "1.0.0"


def test_publish_validation(tmp_path: Path, write_json: WriteJson) -> None:
    from jiuwenswarm.server.runtime.marketplace.asset_publish_adapters import normalize_and_validate
    from jiuwenswarm.server.runtime.marketplace.asset_publish_models import PublishIdentity

    root = tmp_path / "demo"
    path = write_json(
        root / "manifest.json",
        {"package_type": "plugin", "id": "demo", "name": "demo", "version": "0.1.0", "description": "Example"},
    )

    normalize_and_validate(root, PublishIdentity("plugin", "demo", "1.0.0"), {})

    assert _assert_rewritten_without_bom(path)["version"] == "1.0.0"


def test_publish_skill_document(tmp_path: Path, encoding: str) -> None:
    from jiuwenswarm.server.runtime.marketplace.asset_publish_adapters import normalize_and_validate
    from jiuwenswarm.server.runtime.marketplace.asset_publish_api import _defaults
    from jiuwenswarm.server.runtime.marketplace.asset_publish_models import PublishIdentity

    document = "---\nname: demo\ndescription: Example\nversion: 1.0.0\n---\nDo work.\n"
    (tmp_path / "SKILL.md").write_text(document, encoding=encoding)

    assert _defaults("skill", "demo", tmp_path)["version"] == "1.0.0"
    details = normalize_and_validate(tmp_path, PublishIdentity("skill", "demo", "1.0.0"), {})
    assert details["wrapper"]["name"] == "demo"
    assert (tmp_path / "SKILL.md").read_bytes().startswith(b"---\n")


# RSI Harness packages


def test_rsi_extension_name(plugin: Path) -> None:
    from jiuwenswarm.agents.harness.common.rsi.harness_activation import _read_manifest_extension_name

    assert _read_manifest_extension_name(plugin)[0] == "demo-plugin"


def test_rsi_catalog_export(tmp_path: Path, write_json: WriteJson) -> None:
    from jiuwenswarm.agents.harness.common.rsi.plugin_catalog import _export_manifest

    source = tmp_path / "source"
    destination = tmp_path / "destination"
    destination.mkdir()
    write_json(
        source / "manifest.json",
        {
            "package_type": "plugin",
            "id": "demo",
            "name": "Demo",
            "prompt_sections": [{"name": "demo", "content": {"en": "Demo"}}],
        },
    )

    _export_manifest(source, destination, "rsi-harness-aabbcc")

    assert _assert_rewritten_without_bom(destination / "manifest.json")["id"] == "rsi-harness-aabbcc"


def test_rsi_materializes_files_referenced_by_mcps_json(tmp_path: Path, write_json: WriteJson) -> None:
    from jiuwenswarm.agents.harness.common.rsi.materializer import _materialize_file_harness

    root = tmp_path / "bundle"
    config = {"schema_version": "expert_harness.v1", "id": "bundle", "name": "bundle"}
    # JSON is a YAML subset, so the declared harness config needs no YAML writer here.
    source = write_json(root / "harness_config.yaml", config)
    write_json(root / "mcps/mcps.json", {"servers": []})

    package = _materialize_file_harness(source, config, tmp_path / "target")

    assert (package / "mcps/mcps.json").read_bytes() == (root / "mcps/mcps.json").read_bytes()


def test_rsi_explicit_plugin_selection(
    tmp_path: Path, write_json: WriteJson, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jiuwenswarm.server.management.rsi import RsiManagement

    write_json(tmp_path / "manifest.json", {"package_type": "plugin", "id": "demo"})
    monkeypatch.setattr(catalog, "is_plugin_allowed", lambda _name: True)
    monkeypatch.setattr(catalog, "resolve_plugin_dir", lambda _name: tmp_path)

    assert RsiManagement._rsi_harness_refs_provider({"package_id": "demo"}) == str(tmp_path.resolve())


async def test_rsi_activation_records_package_id(tmp_path: Path, write_json: WriteJson) -> None:
    from tests.unit_tests.agentserver.test_rsi_harness_runtime import FakeDeepAgent, _make_adapter

    write_json(tmp_path / "manifest.json", {"package_type": "plugin", "id": "demo"})
    adapter = _make_adapter(FakeDeepAgent())

    result = await adapter.apply_rsi_harness_install(
        "activate", config_path=str(tmp_path), installation_id="install-a",
    )

    assert result["status"] == "ACTIVE"
    assert adapter._rsi_harness_package_id == "demo"


# Creator skill scripts


@pytest.mark.parametrize(
    ("script", "package_type"),
    [
        ("plugin-creator/scripts/register_plugin.py", "plugin"),
        ("agent-creator/scripts/register_template.py", "agent_template"),
    ],
)
def test_creator_registration(
    tmp_path: Path, write_json: WriteJson, monkeypatch: pytest.MonkeyPatch, script: str, package_type: str,
) -> None:
    module = _load_script(script, monkeypatch)
    package = tmp_path / "local/demo"
    write_json(
        package / "manifest.json",
        {"package_type": package_type, "id": "demo", "name": "demo", "version": "1.0.0"},
    )
    monkeypatch.setattr(module, "get_marketplace_path", lambda _package: tmp_path / "marketplace.json")

    assert module.register_package(package)["id"] == "demo"


@pytest.mark.parametrize(
    "script",
    ["plugin-creator/scripts/validate_plugin.py", "agent-creator/scripts/validate_template.py"],
)
def test_creator_validation(
    tmp_path: Path, write_json: WriteJson, monkeypatch: pytest.MonkeyPatch, script: str,
) -> None:
    module = _load_script(script, monkeypatch)
    path = write_json(tmp_path / "manifest.json", {"id": "demo"})
    layer = module.Layer("static")

    assert module._read_json(path, layer, label="manifest.json") == {"id": "demo"}
