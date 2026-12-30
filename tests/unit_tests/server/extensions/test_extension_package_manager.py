# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Minimal manager tests: disk model, list/show, gated install, uninstall."""

from __future__ import annotations

import asyncio as _asyncio
import base64
import importlib
import json
import shutil
import stat
import sys
import types
import zipfile
from pathlib import Path

from unittest.mock import AsyncMock, Mock

import pytest
from PIL import Image

import jiuwenswarm.common.utils as utils
from jiuwenswarm.server.runtime import extension_package_manager as catalog
from jiuwenswarm.server.runtime.marketplace.hub_asset_port import (
    HubAssetDetail,
    HubResolvedDownload,
)
from jiuwenswarm.server.runtime.mcp import state_store as mcp_state

from tests.unit_tests.server.extensions.conftest import (
    AGENT_GROUPS,
    AGENT_TEMPLATES,
    PLUGIN_PACKAGES,
    create_package,
    marketplace_entries,
    point_resources_shelf,
    seed_package,
)
from jiuwenswarm.common import paths

_KINDS = (AGENT_TEMPLATES, PLUGIN_PACKAGES)


def _run(coro):
    """Drive an async catalog call from a synchronous test."""
    return _asyncio.run(coro)


def test_marketplace_status_updates_preserve_content_update_time(
    extension_workspace: Path,
) -> None:
    catalog.upsert_plugin_marketplace_entry(
        "demo", installed=False, source="local", update_time=123
    )

    catalog.upsert_plugin_marketplace_entry("demo", installed=True, source="local")
    entry = next(e for e in marketplace_entries(PLUGIN_PACKAGES) if e["id"] == "demo")
    assert entry["update_time"] == 123

    catalog.upsert_plugin_marketplace_entry(
        "demo", installed=True, source="local", update_time=456
    )
    entry = next(e for e in marketplace_entries(PLUGIN_PACKAGES) if e["id"] == "demo")
    assert entry["update_time"] == 456


def test_marketplace_zero_update_time_stays_unknown(extension_workspace: Path) -> None:
    catalog.upsert_plugin_marketplace_entry(
        "demo", installed=True, source="hub", update_time=0
    )
    entry = next(e for e in marketplace_entries(PLUGIN_PACKAGES) if e["id"] == "demo")
    assert entry["update_time"] == 0

    pkg = extension_workspace / "plugins" / "plugin_packages" / "local" / "demo"
    pkg.mkdir(parents=True)
    (pkg / "manifest.json").write_text(
        json.dumps(
            {
                "package_type": "plugin",
                "id": "demo",
                "update_time": 1_700_000_000_000,
            }
        ),
        encoding="utf-8",
    )
    card = next(card for card in catalog.list_plugin_packages({}) if card["id"] == "demo")
    assert card["update_time"] == 1_700_000_000_000


def test_package_avatar_thumbnail_stays_inside_package(tmp_path: Path) -> None:
    package_dir = tmp_path / "expert"
    package_dir.mkdir()
    image = tmp_path / "avatar.png"
    Image.new("RGB", (512, 512), "blue").save(image)
    shutil.copyfile(image, package_dir / "avatar.png")

    thumbnail = catalog.resolve_package_avatar_thumbnail(package_dir, "avatar.png")
    assert thumbnail.startswith("data:image/webp;base64,")
    assert len(thumbnail) < 16 * 1024
    for reference in ("../avatar.png", str(image), "missing.png", "https://example.test/avatar.png"):
        assert catalog.resolve_package_avatar_thumbnail(package_dir, reference) == ""


@pytest.mark.skipif(sys.platform == "win32", reason="Creating a symlink can require Windows developer mode")
def test_package_avatar_thumbnail_rejects_symlink_to_other_directory(tmp_path: Path) -> None:
    package_dir = tmp_path / "expert"
    package_dir.mkdir()
    image = tmp_path / "avatar.png"
    Image.new("RGB", (32, 32), "blue").save(image)
    (package_dir / "outside.png").symlink_to(image)
    assert catalog.resolve_package_avatar_thumbnail(package_dir, "outside.png") == ""


def test_instruction_as_persona_text_prefers_zh_then_en() -> None:
    assert catalog._instruction_as_persona_text("plain") == "plain"
    assert (
        catalog._instruction_as_persona_text(
            {"zh": "中文说明", "en": "English instruction"}
        )
        == "中文说明"
    )
    assert catalog._instruction_as_persona_text({"en": "English only"}) == "English only"
    assert catalog._instruction_as_persona_text({"zh": "", "en": "fallback"}) == "fallback"
    assert catalog._instruction_as_persona_text({"fr": "bonjour"}) == "bonjour"
    assert catalog._instruction_as_persona_text({}) == ""
    assert catalog._instruction_as_persona_text(None) == ""


def test_read_agent_template_persona_prefers_lang_dirs_suffix_then_flat(
    tmp_path: Path,
) -> None:
    """Lock bilingual template persona read: dirs → *.lang.md → flat (skip suffix)."""

    def _pkg(name: str) -> Path:
        root = tmp_path / name
        (root / "persona").mkdir(parents=True)
        return root

    zh_en = _pkg("slot-zh-en")
    (zh_en / "persona" / "zh").mkdir()
    (zh_en / "persona" / "en").mkdir()
    (zh_en / "persona" / "zh" / "a.md").write_text("zh-slot", encoding="utf-8")
    (zh_en / "persona" / "en" / "b.md").write_text("en-slot", encoding="utf-8")
    assert catalog._read_agent_template_persona(zh_en) == "zh-slot"

    cn_only = _pkg("slot-cn")
    (cn_only / "persona" / "cn").mkdir()
    (cn_only / "persona" / "cn" / "x.md").write_text("cn-slot", encoding="utf-8")
    assert catalog._read_agent_template_persona(cn_only) == "cn-slot"

    suffix_over_flat = _pkg("suffix-over-flat")
    (suffix_over_flat / "persona" / "foo.zh.md").write_text(
        "suffix-zh", encoding="utf-8"
    )
    (suffix_over_flat / "persona" / "foo.md").write_text("flat-body", encoding="utf-8")
    assert catalog._read_agent_template_persona(suffix_over_flat) == "suffix-zh"

    suffix_only = _pkg("suffix-only")
    (suffix_only / "persona" / "foo.zh.md").write_text("suffix-only", encoding="utf-8")
    assert catalog._read_agent_template_persona(suffix_only) == "suffix-only"

    flat_only = _pkg("flat-only")
    (flat_only / "persona" / "name.md").write_text("flat-compat", encoding="utf-8")
    assert catalog._read_agent_template_persona(flat_only) == "flat-compat"

    bad_then_ok = _pkg("bad-encoding")
    (bad_then_ok / "persona" / "zh").mkdir()
    # Lexicographically before readable.md so sorted() hits the bad file first.
    (bad_then_ok / "persona" / "zh" / "a-bad.md").write_bytes(b"\xff\xfe\x00not-utf8")
    (bad_then_ok / "persona" / "zh" / "readable.md").write_text(
        "after-bad", encoding="utf-8"
    )
    assert catalog._read_agent_template_persona(bad_then_ok) == "after-bad"


def test_normalize_agent_group_display_identity_preserves_binding_and_asset_id():
    identity = catalog.normalize_agent_group_display_identity(
        {
            "id": "hub-asset-123",
            "name": "group-a",
            "display_name": {"zh": "中文专家团", "en": "Expert Team"},
            "avatar": "https://example.test/group.png",
        },
        binding_name="group-a",
    )

    assert identity == {
        "id": "hub-asset-123",
        "name": "group-a",
        "display_name": "中文专家团",
        "display_name_i18n": {"zh": "中文专家团", "en": "Expert Team"},
        "avatar": "https://example.test/group.png",
    }
    assert catalog.normalize_agent_group_display_identity(
        {"id": "hub-asset-123", "name": "other", "display_name": "Other"},
        binding_name="group-a",
    ) is None


def test_packaged_agent_group_resources_exclude_sample_group():
    resources = catalog.get_equipment_resources_agent_groups_dir()

    assert resources is None or not (resources / "sample-expert-group").exists()


@pytest.mark.asyncio
async def test_agent_group_catalog_queries_only_group_hub_type(monkeypatch):
    from jiuwenswarm.server.runtime.marketplace.hub_asset_port import HubAssetSummary, HubSearchPage

    monkeypatch.setattr(catalog, "list_agent_groups", lambda _params=None: [
        {"id": "built-in-group", "source": "builtin", "installed": False}
    ])
    monkeypatch.setattr(catalog, "hub_install_state_store", lambda _kind: type(
        "Store", (), {"get_by_package_id": lambda _self, _id: None}
    )())

    class Port:
        kinds = []

        async def search_assets(self, request):
            self.kinds.append(request.kind)
            item = HubAssetSummary("agent_group", "group-id", "Hub Group", "desc", "1.0.0", "", (), "group-package")
            return HubSearchPage((item,), 1, 1, 100)

    port = Port()
    cards = await catalog.list_agent_groups_with_hub({"filter": "builtin+hub"}, hub_port=port)
    assert port.kinds == ["agent_group"]
    assert {card["id"] for card in cards} == {"built-in-group", "group-id"}
    assert next(card for card in cards if card["id"] == "group-id")["source"] == "hub"


@pytest.mark.asyncio
async def test_hub_agent_group_installs_and_uninstalls_by_asset_id(extension_workspace, tmp_path):
    from jiuwenswarm.server.runtime.marketplace.hub_asset_port import HubAssetDetail, HubResolvedDownload

    source = _seed_valid_agent_group(extension_workspace, "remote-group", under="local")
    archive_source = tmp_path / "archive-source"
    shutil.move(source, archive_source)

    class Port:
        async def query_asset(self, request):
            return HubAssetDetail("agent_group", request.asset_id, "1.0.0", "Remote Group", "Group", "Group", "", (), "remote-group")

        async def resolve_download(self, request):
            return HubResolvedDownload("agent_group", request.asset_id, request.version, "https://example.test/group.zip", "a" * 64, "remote-group")

    class Downloader:
        async def download_and_extract(self, _artifact, destination):
            shutil.copytree(archive_source, destination / "remote-group")

    await catalog.install_agent_group_with_hub(
        {"id": "group-asset-id"}, hub_port=Port(), downloader=Downloader()
    )
    detail = await catalog.show_agent_group_with_hub("group-asset-id")
    assert detail["id"] == "group-asset-id" and detail["installed"]
    assert detail["source"] == "hub"
    catalog.uninstall_agent_group({"id": "group-asset-id"})
    assert catalog.hub_install_state_store(AGENT_GROUPS).get("group-asset-id") is None


def _seed_valid_agent_group(
    workspace: Path,
    package_id: str,
    *,
    under: str,
) -> Path:
    package = (
        workspace.parent.parent
        / ".agent_teams"
        / AGENT_GROUPS
        / under
        / package_id
    )
    package.mkdir(parents=True)
    (package / "manifest.json").write_text(
        json.dumps(
            {
                "name": package_id,
                "package_type": "agent_group",
                "instruction": "Leader 负责汇总，reviewer 负责独立复核。",
                "agents": ["leader", "reviewer"],
                "skills": ["shared-review"],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    leader = package / "agents" / "leader"
    leader.mkdir(parents=True)
    (leader / "manifest.json").write_text(
        json.dumps(
            {
                "package_type": "agent_template",
                "name": "评审主席",
                "description": "负责组织评审并汇总结论",
                "persona": {"dir": "."},
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (leader / "AGENT.md").write_text("# 评审主席\n", encoding="utf-8")

    reviewer = package / "agents" / "reviewer"
    persona = reviewer / "persona"
    persona.mkdir(parents=True)
    (reviewer / "manifest.json").write_text(
        json.dumps(
            {
                "package_type": "agent_template",
                "name": "风险复核专家",
                "description": "负责独立风险复核",
                "persona": {"dir": "./persona"},
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (persona / "reviewer.md").write_text("# 风险复核专家\n", encoding="utf-8")

    skill = package / "skills" / "shared-review"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(
        "---\n"
        "name: 共享评审规范\n"
        "description: 统一证据、风险和建议的输出结构\n"
        "---\n\n"
        "# 共享评审规范\n",
        encoding="utf-8",
    )
    (package / "README.md").write_text(
        f"# {package_id}\n\n用于验证专家团详情接口。\n",
        encoding="utf-8",
    )
    return package


def test_group_list_externalizes_large_inline_avatars(
    extension_workspace: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from urllib.parse import parse_qs, urlsplit

    from e2a.wire_codec import encode_agent_response_for_wire

    from jiuwenswarm.common.file_download_token import WebFileDownloadManager
    from jiuwenswarm.common.schema.agent import AgentResponse
    from jiuwenswarm.server.ws_send import send_wire_payload

    monkeypatch.setattr(WebFileDownloadManager, "_instance", WebFileDownloadManager(secret="avatar-test-secret"))
    image = b"x" * (1024 * 1024)
    inline = "data:image/png;base64," + base64.b64encode(image).decode("ascii")
    for index in range(5):
        package = _seed_valid_agent_group(extension_workspace, f"large-group-{index}", under="local")
        manifest_path = package / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["avatar"] = inline
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    cards = _run(catalog.list_agent_groups_with_hub({"filter": "local"}))

    assert len(cards) == 5
    assert len(json.dumps(cards).encode("utf-8")) < 32 * 1024
    for card in cards:
        assert card["avatar"].startswith("/file-api/download?")
        token = parse_qs(urlsplit(card["avatar"]).query)["token"][0]
        claims = WebFileDownloadManager.get_instance().validate_token(token)
        assert claims is not None
        assert Path(claims["path"]).read_bytes() == image
    assert len(list((extension_workspace / ".cache" / "package-avatars").iterdir())) == 1
    wire = encode_agent_response_for_wire(
        AgentResponse(request_id="large-groups", channel_id="web", ok=True, payload={"agentGroups": cards}),
        response_id="large-groups",
    )
    socket = types.SimpleNamespace(send=AsyncMock())
    assert _run(send_wire_payload(socket, wire)) is True
    socket.send.assert_awaited_once()


def test_uninstall_snapshot_survives_previously_queued_metadata(
    extension_workspace: Path,
) -> None:
    from jiuwenswarm.server.runtime.session import session_metadata as metadata

    group_name = "queued-display-group"
    _seed_valid_agent_group(extension_workspace, group_name, under="local")
    catalog.install_agent_group({"id": group_name})
    sid = "queued-legacy-group"
    queued = {
        "session_id": sid,
        "agent_group_name": group_name,
        "message_count": 7,
    }
    metadata._write_metadata_sync(sid, queued)
    identity = catalog.resolve_agent_group_display_identity(group_name)

    catalog.uninstall_agent_group({"id": group_name})
    metadata._write_metadata_sync(
        sid,
        {**queued, "message_count": 8},
        metadata._MetadataWriteOptions(preserve_pin_fields=True),
    )

    restored = metadata.get_session_metadata(sid, cache_bust=True)
    assert restored["team_group_identity"] == identity
    assert restored["message_count"] == 8


class TestPrepareWorkspaceAndMarketplace:
    """Lazy-install disk: prepare does not seed; marketplace is installed source of truth."""

    def test_prepare_creates_dirs_without_seeding(self, tmp_path: Path) -> None:
        result = utils.prepare_workspace(overwrite=True, workspace_dir=tmp_path)
        assert result is not None
        plugins = tmp_path / "agent" / "workspace" / "plugins"
        for kind in _KINDS:
            assert (plugins / kind / "built_in").is_dir()
            assert (plugins / kind / "local").is_dir()
            assert not (plugins / kind / "marketplace.json").exists()
            assert not any((plugins / kind / "built_in").iterdir())
            assert not any((plugins / kind / "local").iterdir())
        groups = tmp_path / ".agent_teams" / AGENT_GROUPS
        assert (groups / "built_in").is_dir()
        assert (groups / "local").is_dir()

    def test_prepare_overwrite_true_resets_false_keeps_built_in(self, tmp_path: Path) -> None:
        utils.prepare_workspace(overwrite=True, workspace_dir=tmp_path)
        kind_root = tmp_path / "agent" / "workspace" / "plugins" / AGENT_TEMPLATES
        built_in = kind_root / "built_in" / "kept"
        built_in.mkdir(parents=True)
        (built_in / "manifest.json").write_text(
            json.dumps({"package_type": "agent_template"}), encoding="utf-8"
        )
        marker = built_in / "_keep.txt"
        marker.write_text("keep", encoding="utf-8")
        utils.prepare_workspace(overwrite=False, workspace_dir=tmp_path)
        assert marker.is_file()

        local = kind_root / "local" / "mine"
        local.mkdir(parents=True)
        (local / "manifest.json").write_text(
            json.dumps({"package_type": "agent_template"}), encoding="utf-8"
        )
        (kind_root / "marketplace.json").write_text(
            json.dumps({"plugins": [{"id": "kept", "installed": True}]}),
            encoding="utf-8",
        )
        utils.prepare_workspace(overwrite=True, workspace_dir=tmp_path)
        assert not local.exists()
        assert not built_in.exists()
        assert not (kind_root / "marketplace.json").exists()
        assert (kind_root / "built_in").is_dir()
        assert (kind_root / "local").is_dir()

    def test_disk_package_without_marketplace_is_not_installed(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, extension_workspace: Path
    ) -> None:
        point_resources_shelf(monkeypatch, tmp_path, experts=["preset"])
        seed_package(extension_workspace, AGENT_TEMPLATES, "preset", under="built_in")
        assert catalog.read_agent_template_marketplace_entries() == []
        card = next(c for c in _run(catalog.list_agent_templates()) if c["id"] == "preset")
        assert card["installed"] is False
        assert "enabled" not in card

    def test_agentserver_import_does_not_reconcile_equipment(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        workspace_root = tmp_path / ".jiuwenswarm"
        (workspace_root / "config").mkdir(parents=True)
        (workspace_root / "config" / "config.yaml").write_text("{}", encoding="utf-8")
        monkeypatch.setattr("jiuwenswarm.common.paths._workspace_base_dir", workspace_root)

        def _fail() -> None:
            raise AssertionError("AgentServer startup must not initialize equipment workspace")

        monkeypatch.setattr(catalog, "initialize_equipment_workspace", _fail, raising=False)
        from jiuwenswarm.server import app_agentserver

        importlib.reload(app_agentserver)


class TestAgentGroupResolution:
    def test_list_agent_groups_orders_latest_create_or_install_first(
        self,
        extension_workspace: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _seed_valid_agent_group(extension_workspace, "older-group", under="local")
        _seed_valid_agent_group(extension_workspace, "newer-group", under="local")
        timestamps = iter((100, 200, 300))
        monkeypatch.setattr(catalog.time, "time_ns", lambda: next(timestamps))

        catalog.upsert_agent_group_marketplace_entry(
            "older-group", installed=True, source="local"
        )
        catalog.upsert_agent_group_marketplace_entry(
            "newer-group", installed=True, source="local"
        )
        assert [card["name"] for card in catalog.list_agent_groups()] == [
            "newer-group",
            "older-group",
        ]

        catalog.upsert_agent_group_marketplace_entry(
            "older-group", installed=True, source="local"
        )
        assert [card["name"] for card in catalog.list_agent_groups()] == [
            "older-group",
            "newer-group",
        ]

    def test_list_agent_groups_returns_only_loadable_selection_cards(
        self,
        extension_workspace: Path,
    ) -> None:
        _seed_valid_agent_group(
            extension_workspace,
            "local-review",
            under="local",
        )
        _seed_valid_agent_group(
            extension_workspace,
            "builtin-review",
            under="built_in",
        )
        invalid = (
            extension_workspace.parent.parent
            / ".agent_teams"
            / AGENT_GROUPS
            / "local"
            / "invalid-group"
        )
        invalid.mkdir(parents=True)
        (invalid / "manifest.json").write_text("{}", encoding="utf-8")

        cards = catalog.list_agent_groups()

        assert [card["name"] for card in cards] == [
            "builtin-review",
            "local-review",
        ]
        built_in = cards[0]
        assert built_in["name"] == "builtin-review"
        assert built_in["source"] == "builtin"
        assert built_in["memberCount"] == 2
        assert [member["id"] for member in built_in["members"]] == [
            "leader",
            "reviewer",
        ]
        assert built_in["members"][0]["role"] == "leader"
        assert built_in["members"][1]["role"] == "member"
        assert built_in["skills"] == [
            {
                "id": "shared-review",
                "displayName": {"zh": "共享评审规范", "en": "共享评审规范"},
                "displayDescription": {
                    "zh": "统一证据、风险和建议的输出结构",
                    "en": "统一证据、风险和建议的输出结构",
                },
                "avatar": "",
            }
        ]
        assert str(extension_workspace) not in json.dumps(cards, ensure_ascii=False)
        assert [card["name"] for card in catalog.list_agent_groups({"filter": "local"})] == [
            "local-review"
        ]
        assert [
            card["name"] for card in catalog.list_agent_groups({"filter": "builtin"})
        ] == ["builtin-review"]

    def test_show_agent_group_returns_readme_detail_without_mcp_contract(
        self,
        extension_workspace: Path,
    ) -> None:
        _seed_valid_agent_group(
            extension_workspace,
            "local-review",
            under="local",
        )

        card = catalog.show_agent_group("local-review")

        assert card is not None
        assert card["name"] == "local-review"
        assert card["source"] == "local"
        assert card["memberCount"] == 2
        assert card["details"].startswith("# local-review")
        assert "mcps" not in card
        assert "connection_state" not in card
        assert "path" not in json.dumps(card, ensure_ascii=False)

    def test_group_card_uses_manifest_display_name_and_resolves_package_avatars(
        self,
        extension_workspace: Path,
    ) -> None:
        package = _seed_valid_agent_group(
            extension_workspace,
            "localized-review",
            under="local",
        )
        group_manifest_path = package / "manifest.json"
        group_manifest = json.loads(group_manifest_path.read_text(encoding="utf-8"))
        group_manifest["avatar"] = "avatars/group.png"
        group_manifest_path.write_text(
            json.dumps(group_manifest, ensure_ascii=False),
            encoding="utf-8",
        )
        (package / "avatars").mkdir()
        (package / "avatars" / "group.png").write_bytes(b"group-avatar")

        member_manifest_path = package / "agents" / "reviewer" / "manifest.json"
        member_manifest = json.loads(member_manifest_path.read_text(encoding="utf-8"))
        member_manifest["display_name"] = {
            "zh": "质量复核专家",
            "en": "Quality Reviewer",
        }
        member_manifest["avatar"] = "avatars/member.png"
        member_manifest_path.write_text(
            json.dumps(member_manifest, ensure_ascii=False),
            encoding="utf-8",
        )
        (package / "agents" / "reviewer" / "avatars").mkdir()
        (package / "agents" / "reviewer" / "avatars" / "member.png").write_bytes(
            b"member-avatar"
        )

        card = catalog.show_agent_group("localized-review")

        assert card is not None
        assert card["avatar"].startswith("/file-api/download?")
        reviewer = next(member for member in card["members"] if member["id"] == "reviewer")
        assert reviewer["displayName"] == {
            "zh": "质量复核专家",
            "en": "Quality Reviewer",
        }
        assert reviewer["avatar"].startswith("/file-api/download?")

    def test_show_agent_group_returns_none_when_missing(
        self,
        extension_workspace: Path,
    ) -> None:
        assert catalog.show_agent_group("missing-group") is None

    def test_resolve_local_agent_group(
        self,
        extension_workspace: Path,
    ) -> None:
        package = (
            extension_workspace.parent.parent
            / ".agent_teams"
            / AGENT_GROUPS
            / "local"
            / "finance-group"
        )
        package.mkdir(parents=True)
        (package / "manifest.json").write_text(
            json.dumps(
                {
                    "name": "finance-group",
                    "package_type": "agent_group",
                    "agents": ["leader"],
                }
            ),
            encoding="utf-8",
        )

        catalog.upsert_agent_group_marketplace_entry(
            "finance-group", installed=True, source="local"
        )
        assert catalog.resolve_agent_group_dir("finance-group") == package.resolve()

    def test_resolve_agent_group_rejects_conflict(
        self,
        extension_workspace: Path,
    ) -> None:
        for source in ("local", "built_in"):
            package = (
                extension_workspace.parent.parent
                / ".agent_teams"
                / AGENT_GROUPS
                / source
                / "duplicate"
            )
            package.mkdir(parents=True)
            (package / "manifest.json").write_text(
                json.dumps(
                    {
                        "name": "duplicate",
                        "package_type": "agent_group",
                        "agents": ["leader"],
                    }
                ),
                encoding="utf-8",
            )
        catalog.upsert_agent_group_marketplace_entry(
            "duplicate", installed=True, source="local"
        )

        with pytest.raises(ValueError, match="package conflict"):
            catalog.resolve_agent_group_dir("duplicate")
        with pytest.raises(ValueError, match="package conflict"):
            catalog.list_agent_groups()


@pytest.mark.asyncio
@pytest.mark.parametrize("manual_install", [False, True])
async def test_builtin_shelf_defers_pending_connectors_and_respects_uninstall(
    monkeypatch: pytest.MonkeyPatch,
    extension_workspace: Path,
    tmp_path: Path,
    manual_install: bool,
) -> None:
    workspace = tmp_path / "resource-home" / "agent" / "workspace"
    group = _seed_valid_agent_group(workspace, "review", under="resources")
    _seed_valid_agent_group(workspace, "designer", under="resources")
    monkeypatch.setattr(catalog, "get_equipment_resources_agent_groups_dir", lambda: group.parent)
    manifest = group / "agents" / "reviewer" / "manifest.json"
    member = json.loads(manifest.read_text(encoding="utf-8"))
    member["mcps"] = [{"connector": "demo-crm"}]
    manifest.write_text(json.dumps(member), encoding="utf-8")
    records = {"demo-crm": {"state": "disconnected"}}
    monkeypatch.setattr(catalog, "get_mcp_record", records.get)

    assert catalog.ensure_builtin_agent_groups_installed() == ["designer"]
    assert not catalog.is_agent_group_installed("review")
    assert not catalog.builtin_package_seeded(AGENT_GROUPS, "review")

    records["demo-crm"]["state"] = "connected"
    if manual_install:
        await catalog.install_agent_group_with_hub({"id": "review"})
    else:
        assert catalog.ensure_builtin_agent_groups_installed() == ["review"]
    assert catalog.is_agent_group_installed("review")
    assert catalog.builtin_package_seeded(AGENT_GROUPS, "review")
    catalog.uninstall_agent_group({"id": "review"})
    assert catalog.ensure_builtin_agent_groups_installed() == []
    assert not catalog.is_agent_group_installed("review")


@pytest.mark.asyncio
async def test_created_group_can_retry_install_after_member_reconnects(
    monkeypatch: pytest.MonkeyPatch,
    extension_workspace: Path,
) -> None:
    records = {"demo-crm": {"state": "connected"}}
    monkeypatch.setattr(catalog, "get_mcp_record", records.get)
    for name in ("lead", "worker"):
        catalog.create_agent_template({
            "id": name,
            "name": name,
            "description": "Review expert",
            "persona": "Review the proposal.",
            "skills": [],
            "mcps": ["demo-crm"] if name == "worker" else [],
        })
        assert catalog.install_equipment_gated(AGENT_TEMPLATES, {"id": name})[0]

    records["demo-crm"]["state"] = "disconnected"
    group = catalog.create_agent_group({
        "id": "review-team",
        "name": "Review team",
        "description": "Proposal review",
        "persona": "Review the proposal together.",
        "leaderId": "lead",
        "memberIds": ["worker"],
        "skills": [],
    })
    with pytest.raises(catalog.AgentGroupConnectorsPending) as error:
        await catalog.install_agent_group_with_hub(group)
    assert error.value.pending_connectors == ["demo-crm"]
    local = catalog.list_agent_groups({"filter": "local"})
    assert [(item["id"], item["installed"]) for item in local] == [(group["id"], False)]

    records["demo-crm"]["state"] = "connected"
    await catalog.install_agent_group_with_hub(group)
    assert catalog.is_agent_group_installed(group["id"])
    assert not catalog.builtin_package_seeded(AGENT_GROUPS, group["id"])


class TestAgentGroupLifecycle:
    def _create_expert(self, package_id: str) -> None:
        catalog.create_agent_template(
            {
                "id": package_id,
                "name": package_id,
                "description": f"{package_id} description",
                "persona": f"# {package_id}\n",
                "skills": [],
            }
        )

    def _create_group(self) -> dict:
        self._create_expert("planning-expert")
        self._create_expert("review-expert")
        return catalog.create_agent_group(
            {
                "id": "delivery-review-team",
                "name": "交付评审专家团",
                "description": "规划与风险复核协作。",
                "persona": "先独立分析，再由 Leader 汇总结论。",
                "category": "engineering",
                "tags": [
                    {
                        "id": "technical-review",
                        "zh": "技术评审",
                        "en": "Technical Review",
                    }
                ],
                "leaderId": "planning-expert",
                "memberIds": ["review-expert"],
                "skills": [],
                "quickInputs": ["评审这个技术方案"],
            }
        )

    def test_create_writes_team_storage_and_round_trips(
        self, extension_workspace: Path
    ) -> None:
        assert self._create_group() == {"id": "delivery-review-team"}
        home = extension_workspace.parent.parent
        package = (
            home
            / ".agent_teams"
            / AGENT_GROUPS
            / "local"
            / "delivery-review-team"
        )
        assert package.is_dir()
        assert not (
            extension_workspace
            / "plugins"
            / AGENT_GROUPS
            / "local"
            / "delivery-review-team"
        ).exists()

        card = catalog.show_agent_group("delivery-review-team")
        assert card is not None
        assert card["id"] == "delivery-review-team"
        assert card["name"] == "delivery-review-team"
        assert card["displayName"] == {
            "zh": "交付评审专家团",
            "en": "交付评审专家团",
        }
        assert card["installed"] is False
        assert card["capabilities"]["canPublish"] is False
        assert card["persona"] == "先独立分析，再由 Leader 汇总结论。"
        assert card["tags"] == [
            {
                "id": "technical-review",
                "zh": "技术评审",
                "en": "Technical Review",
            }
        ]
        assert card["leaderId"] == "leader"
        assert [member["agentTemplateId"] for member in card["members"]] == [
            "planning-expert",
            "review-expert",
        ]
        assert card["quickInputs"] == [
            {"zh": "评审这个技术方案", "en": "评审这个技术方案"}
        ]
        assert card["capabilities"]["canUse"] is False
        assert str(home) not in json.dumps(card, ensure_ascii=False)

        (package / "guide.pdf").write_bytes(b"%PDF-1.4")
        (package / "sensitive.json").write_text(
            json.dumps(
                {
                    "api_key": "sk-preview-secret-12345678",
                    "nested": {"contact": "owner@example.com"},
                    "safe": "visible",
                }
            ),
            encoding="utf-8",
        )
        (package / "notes.md").write_text(
            "Authorization: Bearer preview-secret-token\n"
            "-----BEGIN PRIVATE KEY-----\nprivate-material\n"
            "-----END PRIVATE KEY-----\n",
            encoding="utf-8",
        )
        tree = catalog.list_agent_group_files("delivery-review-team")
        assert any(item["path"] == "README.md" for item in tree)
        pdf = next(item for item in tree if item["path"] == "guide.pdf")
        assert pdf["previewable"] is True
        pdf_preview = catalog.read_agent_group_file(
            "delivery-review-team", "guide.pdf"
        )
        assert pdf_preview["content"] is None
        assert pdf_preview["download_url"].startswith("/file-api/download?")
        agents = next(item for item in tree if item["path"] == "agents/")
        leader = next(
            item for item in agents["children"] if item["path"] == "agents/leader/"
        )
        manifest = next(
            item
            for item in leader["children"]
            if item["path"] == "agents/leader/manifest.json"
        )
        assert manifest["previewable"] is True
        assert catalog.read_agent_group_file(
            "delivery-review-team", "agents/leader/manifest.json"
        )["content"]
        content = catalog.read_agent_group_file(
            "delivery-review-team", "agents/leader/AGENT.zh.md"
        )
        assert "专家团 Leader" in content["content"]
        en_content = catalog.read_agent_group_file(
            "delivery-review-team", "agents/leader/AGENT.en.md"
        )
        assert "expert-group Leader" in en_content["content"]
        json_preview = json.loads(
            catalog.read_agent_group_file(
                "delivery-review-team", "sensitive.json"
            )["content"]
        )
        assert json_preview == {
            "api_key": "******",
            "nested": {"contact": "******"},
            "safe": "visible",
        }
        notes_preview = catalog.read_agent_group_file(
            "delivery-review-team", "notes.md"
        )["content"]
        assert "preview-secret-token" not in notes_preview
        assert "private-material" not in notes_preview
        assert "******" in notes_preview

    def test_install_enables_runtime_and_uninstall_removes_local(
        self, extension_workspace: Path
    ) -> None:
        self._create_group()
        with pytest.raises(catalog.AgentGroupPackageError, match="not installed") as exc_info:
            catalog.resolve_agent_group_dir("delivery-review-team")
        assert exc_info.value.code == "AGENT_GROUP_NOT_INSTALLED"

        catalog.install_agent_group({"id": "delivery-review-team"})
        resolved = catalog.resolve_agent_group_dir("delivery-review-team")
        assert resolved == (
            extension_workspace.parent.parent
            / ".agent_teams"
            / AGENT_GROUPS
            / "local"
            / "delivery-review-team"
        ).resolve()
        assert catalog.is_agent_group_installed("delivery-review-team") is True
        card = catalog.show_agent_group("delivery-review-team")
        assert card is not None and card["capabilities"]["canUse"] is True
        assert card["capabilities"]["canPublish"] is True

        catalog.uninstall_agent_group({"id": "delivery-review-team"})
        assert catalog.show_agent_group("delivery-review-team") is None
        assert catalog.is_agent_group_installed("delivery-review-team") is False

    def test_uninstall_preserves_legacy_session_group_identity(
        self, extension_workspace: Path
    ) -> None:
        from jiuwenswarm.server.runtime.session import session_metadata as metadata

        self._create_group()
        catalog.install_agent_group({"id": "delivery-review-team"})
        identity = catalog.resolve_agent_group_display_identity("delivery-review-team")
        original = {
            "session_id": "legacy-bound",
            "agent_group_name": "delivery-review-team",
            "message_count": 7,
            "last_message_at": 1234.0,
            "pinned": True,
        }
        saved = {
            **original,
            "session_id": "already-saved",
            "team_group_identity": {**identity, "display_name": "Historical name"},
        }
        other = {**original, "session_id": "other-group", "agent_group_name": "other"}
        for value in (original, saved, other):
            metadata._write_metadata_sync(value["session_id"], value)

        catalog.uninstall_agent_group({"id": "delivery-review-team"})

        sessions = paths.get_agent_sessions_dir()
        def read(sid):
            return json.loads((sessions / sid / "metadata.json").read_text())
        assert read("legacy-bound") == {**original, "team_group_identity": identity}
        assert read("already-saved") == saved
        assert read("other-group") == other
        assert catalog.show_agent_group("delivery-review-team") is None

    def test_uninstall_preserves_archived_identity_without_relaxing_fences(
        self, extension_workspace: Path
    ) -> None:
        from jiuwenswarm.server.runtime.session import lifecycle as lc
        from jiuwenswarm.server.runtime.session import session_metadata as metadata

        self._create_group()
        catalog.install_agent_group({"id": "delivery-review-team"})
        identity = catalog.resolve_agent_group_display_identity("delivery-review-team")
        sid = "archived-legacy-group"
        original = {
            "session_id": sid,
            "agent_group_name": "delivery-review-team",
            "archived": True,
            "archived_at": 1234.0,
            "message_count": 7,
        }
        metadata._write_metadata_sync(sid, original)
        active, archived = lc.session_paths(sid)
        archived.parent.mkdir(parents=True, exist_ok=True)
        lc.begin("session", sid, "archive")
        active.rename(archived)
        lc.complete("session", sid, archived=True)
        fence = lc.state("session", sid)

        catalog.uninstall_agent_group({"id": "delivery-review-team"})

        assert lc.raw_metadata(sid) == {**original, "team_group_identity": identity}
        assert lc.state("session", sid) == fence
        assert not active.exists()
        with pytest.raises(lc.LifecycleError, match="writes are isolated"):
            metadata.update_session_metadata(session_id=sid, title="forbidden", sync_write=True)

    def test_uninstall_keeps_package_during_archived_lifecycle_operation(
        self, extension_workspace: Path
    ) -> None:
        from jiuwenswarm.server.runtime.session import lifecycle as lc
        from jiuwenswarm.server.runtime.session import session_metadata as metadata

        self._create_group()
        catalog.install_agent_group({"id": "delivery-review-team"})
        sid = "restoring-legacy-group"
        metadata._write_metadata_sync(sid, {
            "session_id": sid,
            "agent_group_name": "delivery-review-team",
        })
        active, archived = lc.session_paths(sid)
        archived.parent.mkdir(parents=True, exist_ok=True)
        lc.begin("session", sid, "archive")
        active.rename(archived)
        lc.complete("session", sid, archived=True)
        lc.begin("session", sid, "unarchive")

        with pytest.raises(lc.LifecycleError, match="lifecycle operation in progress"):
            catalog.uninstall_agent_group({"id": "delivery-review-team"})
        assert "team_group_identity" not in lc.raw_metadata(sid)
        assert catalog.resolve_agent_group_dir("delivery-review-team").is_dir()

    def test_uninstall_keeps_package_if_snapshot_write_fails(
        self, extension_workspace: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from jiuwenswarm.server.runtime.session import session_metadata as metadata

        self._create_group()
        catalog.install_agent_group({"id": "delivery-review-team"})
        metadata._write_metadata_sync("legacy-write-failure", {
            "session_id": "legacy-write-failure",
            "agent_group_name": "delivery-review-team",
        })

        def fail_write(*_args):
            raise OSError("snapshot write failed")

        monkeypatch.setattr(metadata, "_write_metadata_sync", fail_write)
        with pytest.raises(OSError, match="snapshot write failed"):
            catalog.uninstall_agent_group({"id": "delivery-review-team"})
        assert catalog.resolve_agent_group_dir("delivery-review-team").is_dir()

    def test_create_rejects_invalid_member_without_partial_package(
        self, extension_workspace: Path
    ) -> None:
        self._create_expert("planning-expert")
        with pytest.raises(ValueError, match="not found"):
            catalog.create_agent_group(
                {
                    "id": "broken-team",
                    "name": "Broken",
                    "description": "Broken",
                    "persona": "Broken",
                    "leaderId": "planning-expert",
                    "memberIds": ["missing-expert"],
                    "skills": [],
                }
            )
        assert not (
            extension_workspace.parent.parent
            / ".agent_teams"
            / AGENT_GROUPS
            / "local"
            / "broken-team"
        ).exists()

    def test_create_rejects_duplicate_display_name(
        self, extension_workspace: Path
    ) -> None:
        self._create_group()

        with pytest.raises(catalog.AgentGroupPackageError) as exc_info:
            catalog.create_agent_group(
                {
                    "id": "another-delivery-review-team",
                    "name": "交付评审专家团",
                    "description": "另一个专家团。",
                    "persona": "独立分析后汇总结论。",
                    "leaderId": "planning-expert",
                    "memberIds": ["review-expert"],
                    "skills": [],
                }
            )

        assert exc_info.value.code == "AGENT_GROUP_DUPLICATE"
        assert not (
            extension_workspace.parent.parent
            / ".agent_teams"
            / AGENT_GROUPS
            / "local"
            / "another-delivery-review-team"
        ).exists()

    def test_create_keeps_leader_bilingual_agent_rules(
        self, extension_workspace: Path
    ) -> None:
        self._create_expert("planning-expert")
        self._create_expert("review-expert")
        leader_src = catalog.resolve_agent_template_dir("planning-expert")
        assert leader_src is not None
        (leader_src / "AGENT.zh.md").write_text("# 已有中文规则\n", encoding="utf-8")
        (leader_src / "AGENT.en.md").write_text("# Existing English rules\n", encoding="utf-8")

        catalog.create_agent_group(
            {
                "id": "bilingual-leader-team",
                "name": "双语 Leader 专家团",
                "description": "保留模板分语种 AGENT 规则。",
                "persona": "先独立分析，再汇总结论。",
                "leaderId": "planning-expert",
                "memberIds": ["review-expert"],
                "skills": [],
            }
        )
        leader_dir = (
            extension_workspace.parent.parent
            / ".agent_teams"
            / AGENT_GROUPS
            / "local"
            / "bilingual-leader-team"
            / "agents"
            / "leader"
        )
        assert (leader_dir / "AGENT.zh.md").is_file()
        assert (leader_dir / "AGENT.en.md").is_file()
        assert not (leader_dir / "AGENT.md").exists()

    def test_create_seeds_bilingual_agent_rules_when_leader_has_none(
        self, extension_workspace: Path
    ) -> None:
        self._create_expert("planning-expert")
        self._create_expert("review-expert")

        catalog.create_agent_group(
            {
                "id": "seed-bilingual-rules-team",
                "name": "默认双语规则专家团",
                "description": "无模板规则时写入 AGENT.zh/en.md。",
                "persona": "先独立分析，再汇总结论。",
                "leaderId": "planning-expert",
                "memberIds": ["review-expert"],
                "skills": [],
            }
        )
        leader_dir = (
            extension_workspace.parent.parent
            / ".agent_teams"
            / AGENT_GROUPS
            / "local"
            / "seed-bilingual-rules-team"
            / "agents"
            / "leader"
        )
        assert (leader_dir / "AGENT.zh.md").is_file()
        assert (leader_dir / "AGENT.en.md").is_file()
        assert not (leader_dir / "AGENT.md").exists()
        zh_text = (leader_dir / "AGENT.zh.md").read_text(encoding="utf-8")
        en_text = (leader_dir / "AGENT.en.md").read_text(encoding="utf-8")
        assert "专家团 Leader" in zh_text
        assert "expert-group Leader" in en_text

    def test_create_rejects_member_with_bilingual_agent_rules(
        self, extension_workspace: Path
    ) -> None:
        self._create_expert("planning-expert")
        self._create_expert("review-expert")
        member_src = catalog.resolve_agent_template_dir("review-expert")
        assert member_src is not None
        (member_src / "AGENT.zh.md").write_text("# 成员不应有规则\n", encoding="utf-8")

        with pytest.raises(catalog.AgentGroupPackageError) as exc_info:
            catalog.create_agent_group(
                {
                    "id": "member-agent-md-team",
                    "name": "非法成员专家团",
                    "description": "成员带 AGENT 规则应失败。",
                    "persona": "先独立分析，再汇总结论。",
                    "leaderId": "planning-expert",
                    "memberIds": ["review-expert"],
                    "skills": [],
                }
            )
        assert exc_info.value.code == "AGENT_GROUP_MEMBER_AGENT_MD"
        assert "AGENT.*.md" in str(exc_info.value)

    def test_import_valid_group_installs_local_group(
        self, extension_workspace: Path, tmp_path: Path
    ) -> None:
        source_workspace = tmp_path / "source-home" / "agent" / "workspace"
        source = _seed_valid_agent_group(
            source_workspace,
            "imported-review",
            under="local",
        )
        result = catalog.import_agent_group({"path": str(source)})
        assert result == {"id": "imported-review"}
        imported = (
            extension_workspace.parent.parent
            / ".agent_teams"
            / AGENT_GROUPS
            / "local"
            / "imported-review"
        )
        assert imported.is_dir()
        assert catalog.is_agent_group_installed("imported-review") is True
        assert catalog.resolve_agent_group_dir("imported-review") == imported.resolve()

    def test_import_builtin_shelf_group_id_reports_read_only_not_display_name(
        self,
        monkeypatch: pytest.MonkeyPatch,
        extension_workspace: Path,
        tmp_path: Path,
    ) -> None:
        # An export of a built-in group keeps its id and display name. Re-importing
        # it must hit the id check against the shelf (built-in read-only), not the
        # display-name check, which would otherwise shadow it as ALREADY_EXISTS.
        shelf_source = _seed_valid_agent_group(
            tmp_path / "shelf" / "agent" / "workspace",
            "designer",
            under="resources",
        )
        monkeypatch.setattr(
            catalog,
            "get_equipment_resources_agent_groups_dir",
            lambda: shelf_source.parent,
        )
        source = _seed_valid_agent_group(
            tmp_path / "source-home" / "agent" / "workspace",
            "designer",
            under="local",
        )

        with pytest.raises(catalog.AgentGroupPackageError) as exc_info:
            catalog.import_agent_group({"path": str(source)})

        assert "already exists in resources" in str(exc_info.value)
        assert "display name already exists" not in str(exc_info.value)
        assert not (
            extension_workspace.parent.parent
            / ".agent_teams"
            / AGENT_GROUPS
            / "local"
            / "designer"
        ).exists()

    def test_import_rejects_duplicate_display_name(
        self, extension_workspace: Path, tmp_path: Path
    ) -> None:
        existing = _seed_valid_agent_group(
            extension_workspace,
            "existing-review",
            under="local",
        )
        existing_manifest = json.loads(
            (existing / "manifest.json").read_text(encoding="utf-8")
        )
        existing_manifest["display_name"] = {
            "zh": "交付评审专家团",
            "en": "Delivery Review Team",
        }
        (existing / "manifest.json").write_text(
            json.dumps(existing_manifest, ensure_ascii=False),
            encoding="utf-8",
        )

        source_workspace = tmp_path / "source-home" / "agent" / "workspace"
        source = _seed_valid_agent_group(
            source_workspace,
            "another-review",
            under="local",
        )
        source_manifest = json.loads(
            (source / "manifest.json").read_text(encoding="utf-8")
        )
        source_manifest["display_name"] = {
            "zh": "交付评审专家团",
            "en": "Another Review Team",
        }
        (source / "manifest.json").write_text(
            json.dumps(source_manifest, ensure_ascii=False),
            encoding="utf-8",
        )

        with pytest.raises(catalog.AgentGroupPackageError) as exc_info:
            catalog.import_agent_group({"path": str(source)})

        assert exc_info.value.code == "AGENT_GROUP_DUPLICATE"
        assert "existing-review" in str(exc_info.value)
        assert not (
            extension_workspace.parent.parent
            / ".agent_teams"
            / AGENT_GROUPS
            / "local"
            / "another-review"
        ).exists()

    def test_import_rootless_hub_group_archive_writes_local_installed(
        self, extension_workspace: Path, tmp_path: Path
    ) -> None:
        source_workspace = tmp_path / "source-home" / "agent" / "workspace"
        source = _seed_valid_agent_group(
            source_workspace,
            "hub-review",
            under="local",
        )
        archive = tmp_path / "hub-review.zip"
        with zipfile.ZipFile(archive, "w") as zf:
            for path in source.rglob("*"):
                if path.is_file():
                    zf.write(path, path.relative_to(source))

        result = catalog.import_agent_group({"path": str(archive)})

        assert result == {"id": "hub-review"}
        imported = (
            extension_workspace.parent.parent
            / ".agent_teams"
            / AGENT_GROUPS
            / "local"
            / "hub-review"
        )
        assert imported.is_dir()
        assert catalog.is_agent_group_installed("hub-review") is True

    def test_resource_group_install_and_uninstall_preserves_shelf_card(
        self,
        monkeypatch: pytest.MonkeyPatch,
        extension_workspace: Path,
        tmp_path: Path,
    ) -> None:
        source_workspace = tmp_path / "resource-home" / "agent" / "workspace"
        resource_package = _seed_valid_agent_group(
            source_workspace,
            "resource-review",
            under="resources",
        )
        monkeypatch.setattr(
            catalog,
            "get_equipment_resources_agent_groups_dir",
            lambda: resource_package.parent,
        )

        before = catalog.show_agent_group("resource-review")
        assert before is not None
        assert before["source"] == "builtin"
        assert before["installed"] is False

        catalog.install_agent_group({"id": "resource-review"})
        installed_copy = (
            extension_workspace.parent.parent
            / ".agent_teams"
            / AGENT_GROUPS
            / "built_in"
            / "resource-review"
        )
        assert installed_copy.is_dir()
        assert catalog.resolve_agent_group_dir("resource-review") == installed_copy.resolve()

        catalog.uninstall_agent_group({"id": "resource-review"})
        assert not installed_copy.exists()
        after = catalog.show_agent_group("resource-review")
        assert after is not None
        assert after["source"] == "builtin"
        assert after["installed"] is False

    @pytest.mark.asyncio
    @pytest.mark.parametrize("offline_install", [False, True], ids=["online", "offline"])
    async def test_reinstalled_group_recalls_previous_team_memory(
        self, extension_workspace, tmp_path, monkeypatch, offline_install, caplog,
    ):
        from jiuwenswarm.agents.harness.common.memory import jiuwen_rail_builder, team_memory_members
        from jiuwenswarm.agents.swarm.context import SwarmBuildContext
        from jiuwenswarm.common.team_memory_binding import team_memory_key
        from jiuwenswarm.server.runtime import managed_memory_http as managed
        from jiuwenswarm.server.runtime.organization_packages import uninstall_organization_agent_group

        if not team_memory_members.supports_team_memory_membership():
            pytest.skip("Requires JiuwenMemory collective membership support")
        from jiuwen_memory.api import Dimension
        from jiuwen_memory.common.llm.llm_impl.echo_llm import EchoLLM

        group = "review"
        source = _seed_valid_agent_group(tmp_path / "shelf/agent/workspace", group, under="resources")
        monkeypatch.setattr(catalog, "get_equipment_resources_agent_groups_dir", lambda: source.parent)
        config = {"memory": {"builtin": {"provider": "jiuwen"}}}
        options = {"sdk": {"embedder": {"default": "hashing"}, "globals": {"embedder_dim": 64},
                           "llm": {"default": "echo"}, "extractor": {"default": "keyword"}}}
        fact = "Code review requires one approval before merge."

        def chat(_model, messages, **_kwargs):
            if len(messages) == 2 and "source_segments" in messages[1].content:
                return json.dumps([{"source_id": "tool", "evidence": fact, "content": fact,
                                    "kind": "experience", "destination": "team"}])
            return messages[-1].content

        monkeypatch.setattr(EchoLLM, "chat", chat)
        manager = managed.ManagedMemoryHttp()
        monkeypatch.setenv("JIUWENSWARM_EDITION", "personal")
        monkeypatch.setattr(managed, "managed_memory_http", manager)
        monkeypatch.setattr(managed, "get_agent_root_dir", lambda: tmp_path)
        monkeypatch.setattr(managed, "bundled_memory_http_config", lambda: (config, options))
        monkeypatch.setattr(jiuwen_rail_builder, "load_memory_config", lambda: config)
        team = team_memory_key("local", "", "developer", group)
        dimension = Dimension("local", "", "team", team)
        admin = team_memory_members._admin_context("local")

        def active_agents():
            return {row.scope.agent for row in manager.call_collective_management(
                "list_collective_members", dimension, status="active", security=admin,
            )}

        def new_session():
            return SwarmBuildContext(config=config, mode="team.code.normal", memory_group=group,
                                     memory_team=team, memory_project="project", memory_experts=("leader", "reviewer"))

        async def leader_tool(name, args):
            connection = {"mode": "http", **manager.connection_options()}
            rail = jiuwen_rail_builder.build_jiuwen_memory_rail(
                {"memory": {"builtin": {"jiuwen": connection}}}, scene="team", project="project",
                team_binding={"team": team}, collective_agent="review:leader",
            )
            try:
                await rail._provider.initialize(**rail._identity)
                return json.loads(await rail._provider.handle_tool_call(name, args))
            finally:
                await rail._provider.shutdown()

        catalog.install_agent_group({"id": group})
        manager.start(config, options)
        try:
            ctx = new_session()
            assert await team_memory_members.prepare_team_memory(ctx)
            written = await leader_tool("team_memory_write", {"content": fact})
            assert written == {"success": True}, written
            # A contributor from the old runtime is absent from the reinstalled package.
            await ctx.extras["team.on_explicit_member_change"]("old", {"group": group, "name": "old"}, True)
            assert "review:old" in active_agents()
            await uninstall_organization_agent_group({"id": group})
            assert not active_agents()
            if not offline_install:
                with monkeypatch.context() as patch:
                    patch.setattr(team_memory_members, "apply_membership_change", Mock(side_effect=RuntimeError))
                    catalog.install_agent_group({"id": group})
                assert "group review is queued for retry" in caplog.text
                assert not active_agents()
        finally:
            manager.stop()

        if offline_install:
            catalog.install_agent_group({"id": group})
        manager.start(config, options)
        try:
            ctx = new_session()
            assert await team_memory_members.prepare_team_memory(ctx)
            assert active_agents() == {"main_agent", "review:leader", "review:reviewer"}
            result = await leader_tool("team_memory_search", {"query": "code review", "target": "team"})
            assert any(fact in hit["content"] for hit in result["hits"]), result
            await ctx.extras["team.on_explicit_member_change"]("reviewer", {"group": group, "name": "reviewer"}, False)
            catalog.install_agent_group({"id": group})
            assert await team_memory_members.prepare_team_memory(new_session())
            assert "review:reviewer" not in active_agents()
        finally:
            manager.stop()

    def test_builtin_shelf_groups_install_once_on_startup(
        self,
        monkeypatch: pytest.MonkeyPatch,
        extension_workspace: Path,
        tmp_path: Path,
    ) -> None:
        source_workspace = tmp_path / "resource-home" / "agent" / "workspace"
        resource_package = _seed_valid_agent_group(
            source_workspace, "designer", under="resources"
        )
        monkeypatch.setattr(
            catalog,
            "get_equipment_resources_agent_groups_dir",
            lambda: resource_package.parent,
        )

        assert catalog.ensure_builtin_agent_groups_installed() == ["designer"]
        installed_copy = (
            extension_workspace.parent.parent
            / ".agent_teams"
            / AGENT_GROUPS
            / "built_in"
            / "designer"
        )
        assert installed_copy.is_dir()
        assert catalog.resolve_agent_group_dir("designer").samefile(installed_copy)
        assert catalog.show_agent_group("designer")["installed"] is True

        # Second start: already seeded, user edits preserved, nothing re-copied.
        marker = installed_copy / "USER_EDIT.md"
        marker.write_text("keep", encoding="utf-8")
        assert catalog.ensure_builtin_agent_groups_installed() == []
        assert marker.read_text(encoding="utf-8") == "keep"

    def test_builtin_shelf_uninstall_is_respected_on_next_start(
        self,
        monkeypatch: pytest.MonkeyPatch,
        extension_workspace: Path,
        tmp_path: Path,
    ) -> None:
        source_workspace = tmp_path / "resource-home" / "agent" / "workspace"
        resource_package = _seed_valid_agent_group(
            source_workspace, "designer", under="resources"
        )
        monkeypatch.setattr(
            catalog,
            "get_equipment_resources_agent_groups_dir",
            lambda: resource_package.parent,
        )

        from jiuwenswarm.server.runtime.managed_memory_http import managed_memory_http

        monkeypatch.setattr(managed_memory_http, "restore_group_members", Mock(side_effect=ValueError))
        assert catalog.ensure_builtin_agent_groups_installed() == ["designer"]
        installed_copy = (
            extension_workspace.parent.parent
            / ".agent_teams"
            / AGENT_GROUPS
            / "built_in"
            / "designer"
        )
        assert installed_copy.is_dir()

        catalog.uninstall_agent_group({"id": "designer"})
        assert catalog.ensure_builtin_agent_groups_installed() == []
        assert not installed_copy.exists()

    def test_builtin_shelf_install_skips_broken_package_without_raising(
        self,
        monkeypatch: pytest.MonkeyPatch,
        extension_workspace: Path,
        tmp_path: Path,
    ) -> None:
        shelf = tmp_path / "shelf"
        (shelf / "broken").mkdir(parents=True)
        (shelf / "broken" / "manifest.json").write_text("{not json", encoding="utf-8")
        monkeypatch.setattr(
            catalog, "get_equipment_resources_agent_groups_dir", lambda: shelf
        )

        assert catalog.ensure_builtin_agent_groups_installed() == []
        assert not (
            extension_workspace.parent.parent
            / ".agent_teams"
            / AGENT_GROUPS
            / "built_in"
            / "broken"
        ).exists()

    @pytest.mark.parametrize("unsafe_kind", ["traversal", "symlink"])
    def test_import_group_archive_rejects_unsafe_members(
        self,
        extension_workspace: Path,
        tmp_path: Path,
        unsafe_kind: str,
    ) -> None:
        archive = tmp_path / f"unsafe-{unsafe_kind}.zip"
        with zipfile.ZipFile(archive, "w") as zf:
            if unsafe_kind == "traversal":
                zf.writestr("../escaped.txt", "unsafe")
            else:
                link = zipfile.ZipInfo("unsafe-team/link")
                link.create_system = 3
                link.external_attr = (stat.S_IFLNK | 0o777) << 16
                zf.writestr(link, "manifest.json")

        with pytest.raises(ValueError, match="illegal path|symbolic links"):
            catalog.import_agent_group({"path": str(archive)})
        assert not (
            extension_workspace.parent.parent
            / ".agent_teams"
            / AGENT_GROUPS
            / "local"
            / "unsafe-team"
        ).exists()


class TestCreateInstallUninstall:
    """create → local/; install copy or flip flags; uninstall deletes user copy."""

    def test_install_external_runtime_preserves_typed_manifest(
        self, extension_workspace: Path
    ) -> None:
        package = seed_package(
            extension_workspace,
            AGENT_TEMPLATES,
            "codex-expert",
            extra_manifest={
                "name": "codex-expert",
                "description": "External Codex expert.",
                "runtime": {
                    "provider_name": "codex",
                    "provider_version": "1.2.3",
                    "sdk_paths": ["sdk/codex"],
                    "config": {"model": "test-model"},
                },
            },
        )
        sdk_file = package / "sdk" / "codex"
        sdk_file.parent.mkdir(parents=True, exist_ok=True)
        sdk_file.write_text("", encoding="utf-8")

        catalog.install_agent_template({"id": "codex-expert"})

        from openjiuwen.harness.resources import load_agent_template_package

        spec = load_agent_template_package(package / "manifest.json")
        runtime = catalog.agent_template_runtime(spec)
        assert runtime is not None
        assert runtime.provider_name == "codex"
        assert runtime.provider_version == "1.2.3"
        assert runtime.sdk_paths == [str(sdk_file.resolve())]
        assert runtime.config == {"model": "test-model"}
        assert next(
            entry
            for entry in catalog.read_agent_template_marketplace_entries()
            if entry["id"] == "codex-expert"
        )["installed"] is True

    @pytest.mark.parametrize("provider_name", ["", "claude-code", "deepseek-harness", "native"])
    def test_install_external_runtime_rejects_provider_outside_allowlist(
        self, extension_workspace: Path, provider_name: str
    ) -> None:
        seed_package(
            extension_workspace,
            AGENT_TEMPLATES,
            "invalid-runtime",
            extra_manifest={
                "name": "invalid-runtime",
                "description": "External expert with an invalid provider.",
                "runtime": {"provider_name": provider_name},
            },
        )

        with pytest.raises(ValueError, match="provider_name.*claudecode.*codex;"):
            catalog.install_agent_template({"id": "invalid-runtime"})

        assert catalog.read_agent_template_marketplace_entries() == []

    @pytest.mark.parametrize("unsupported_field", ["tools", "rails", "subagents"])
    def test_install_external_runtime_rejects_native_agent_capabilities(
        self, extension_workspace: Path, unsupported_field: str
    ) -> None:
        seed_package(
            extension_workspace,
            AGENT_TEMPLATES,
            "unsupported-runtime",
            extra_manifest={
                "name": "unsupported-runtime",
                "description": "External expert with unsupported native capabilities.",
                "runtime": {"provider_name": "codex"},
                unsupported_field: [{"file": "unsupported.py"}],
            },
        )

        with pytest.raises(ValueError, match=unsupported_field):
            catalog.install_agent_template({"id": "unsupported-runtime"})

        assert catalog.read_agent_template_marketplace_entries() == []

    @pytest.mark.parametrize(
        ("runtime", "error_field"),
        [
            ({"provider_name": "codex", "sdk_paths": ["missing/sdk"]}, "missing"),
            ({"provider_name": "codex", "provider_version": 3}, "provider_version"),
            ({"provider_name": "codex", "config": []}, "config"),
        ],
    )
    def test_install_external_runtime_rejects_invalid_structure(
        self,
        extension_workspace: Path,
        runtime: dict[str, object],
        error_field: str,
    ) -> None:
        seed_package(
            extension_workspace,
            AGENT_TEMPLATES,
            "malformed-runtime",
            extra_manifest={
                "name": "malformed-runtime",
                "description": "External expert with malformed runtime metadata.",
                "runtime": runtime,
            },
        )

        if error_field == "missing":
            with pytest.raises(FileNotFoundError):
                catalog.install_agent_template({"id": "malformed-runtime"})
        else:
            with pytest.raises(ValueError, match=error_field):
                catalog.install_agent_template({"id": "malformed-runtime"})

        assert catalog.read_agent_template_marketplace_entries() == []

    @pytest.mark.parametrize("kind", _KINDS)
    def test_create_writes_local_uninstalled(
        self, extension_workspace: Path, kind: str
    ) -> None:
        create_package(kind, "mine")
        pkg = extension_workspace / "plugins" / kind / "local" / "mine"
        assert pkg.is_dir()
        assert not (extension_workspace / "plugins" / kind / "built_in" / "mine").exists()
        manifest = json.loads((pkg / "manifest.json").read_text(encoding="utf-8"))
        if kind == AGENT_TEMPLATES:
            from openjiuwen.harness.resources import load_agent_template_package

            assert manifest["package_type"] == "agent_template"
            assert "persona" in manifest
            assert manifest["name"] == "mine"
            assert manifest["description"] == "D"
            assert "agentCard" not in manifest
            template = load_agent_template_package(pkg / "manifest.json")
            assert template.agent_card.name == "mine"
        else:
            from openjiuwen.harness.resources import load_plugin_package

            assert manifest["package_type"] == "plugin"
            assert "persona" not in manifest
            assert "agentCard" not in manifest
            plugin = load_plugin_package(pkg / "manifest.json")
            assert plugin.id == "mine"
        entry = next(e for e in marketplace_entries(kind) if e["id"] == "mine")
        assert entry["installed"] is False
        assert entry["source"] == "local"
        assert set(entry) == {"id", "source", "installed", "updated_at_ns", "update_time"}
        assert "mcps" not in manifest

    @pytest.mark.parametrize("kind", _KINDS)
    def test_create_writes_mcp_connectors(
        self, extension_workspace: Path, kind: str
    ) -> None:
        params = {
            "id": "mine",
            "name": "N",
            "description": "D",
            "skills": [],
            "mcps": ["amap", "feishu"],
        }
        if kind == AGENT_TEMPLATES:
            catalog.create_agent_template({**params, "persona": "P"})
        else:
            catalog.create_plugin_package(params)
        pkg = extension_workspace / "plugins" / kind / "local" / "mine"
        manifest = json.loads((pkg / "manifest.json").read_text(encoding="utf-8"))
        assert manifest["mcps"] == [
            {"connector": "amap"},
            {"connector": "feishu"},
        ]

    def test_create_writes_and_reads_tags_and_quick_inputs(
        self, extension_workspace: Path
    ) -> None:
        catalog.create_agent_template(
            {
                "id": "mine",
                "name": "N",
                "description": "D",
                "persona": "P",
                "skills": [],
                "quickInputs": ["问题一", "问题二"],
                "tags": [
                    {"zh": "产品研发", "en": "Product Development"},
                    {"zh": "自定义领域", "en": "自定义领域"},
                    {"zh": "产品研发", "en": "Product Development"},
                ],
            }
        )
        pkg = extension_workspace / "plugins" / AGENT_TEMPLATES / "local" / "mine"
        manifest = json.loads((pkg / "manifest.json").read_text(encoding="utf-8"))
        # name 是包标识（与目录名一致），显示名只写 display_name
        assert manifest["name"] == "mine"
        assert manifest["display_name"] == {"zh": "N", "en": "N"}
        assert manifest["tags"] == [
            {"zh": "产品研发", "en": "Product Development"},
            {"zh": "自定义领域", "en": "自定义领域"},
        ]
        assert manifest["quick_inputs"] == [
            {"zh": "问题一", "en": "问题一"},
            {"zh": "问题二", "en": "问题二"},
        ]
        shown = catalog.show_agent_template("mine")
        assert shown is not None
        assert shown["tags"] == manifest["tags"]
        assert shown["quickInputs"] == manifest["quick_inputs"]

    def test_create_external_harness_writes_runtime_and_tag(
        self, extension_workspace: Path
    ) -> None:
        catalog.create_agent_template(
            {
                "id": "mine",
                "name": "N",
                "description": "D",
                "persona": "P",
                "skills": [],
                "tags": [{"zh": "产品研发", "en": "Product Development"}],
                "runtime": {"provider_name": "claudecode", "config": {}},
            }
        )
        pkg = extension_workspace / "plugins" / AGENT_TEMPLATES / "local" / "mine"
        manifest = json.loads((pkg / "manifest.json").read_text(encoding="utf-8"))
        assert manifest["runtime"] == {"provider_name": "claudecode", "config": {}}
        assert "mcps" not in manifest
        assert manifest["tags"] == [
            {"zh": "产品研发", "en": "Product Development"},
            {"zh": "三方Harness", "en": "External Harness"},
        ]
        shown = catalog.show_agent_template("mine")
        assert shown is not None
        assert shown["runtime"] == manifest["runtime"]

        with pytest.raises(ValueError, match="does not support connectors"):
            catalog.create_agent_template(
                {
                    "id": "other",
                    "name": "N",
                    "description": "D",
                    "persona": "P",
                    "skills": [],
                    "mcps": ["amap"],
                    "runtime": {"provider_name": "codex", "config": {}},
                }
            )

        catalog.update_agent_template(
            {
                "id": "mine",
                "name": "N",
                "description": "D",
                "persona": "P",
                "skills": [],
            }
        )
        updated = json.loads((pkg / "manifest.json").read_text(encoding="utf-8"))
        assert "runtime" not in updated

    @pytest.mark.parametrize("kind", _KINDS)
    @pytest.mark.parametrize("conflict", ["local", "built_in", "resources"])
    def test_create_rejects_same_id(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
        extension_workspace: Path,
        kind: str,
        conflict: str,
    ) -> None:
        if conflict == "resources":
            kwargs = (
                {"experts": ["dup"]} if kind == AGENT_TEMPLATES else {"plugins": ["dup"]}
            )
            point_resources_shelf(monkeypatch, tmp_path, **kwargs)
        else:
            seed_package(extension_workspace, kind, "dup", under=conflict)
        with pytest.raises(ValueError, match="already exists"):
            create_package(kind, "dup")
        if conflict != "local":
            assert not (extension_workspace / "plugins" / kind / "local" / "dup").exists()

    @pytest.mark.parametrize("kind", _KINDS)
    @pytest.mark.parametrize("origin", ["preset", "local"])
    def test_install_copies_preset_or_flips_local(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
        extension_workspace: Path,
        kind: str,
        origin: str,
    ) -> None:
        package_id = "preset-pkg" if origin == "preset" else "my-local"
        if origin == "preset":
            kwargs = (
                {"experts": [package_id]}
                if kind == AGENT_TEMPLATES
                else {"plugins": [package_id]}
            )
            point_resources_shelf(monkeypatch, tmp_path, **kwargs)
        else:
            seed_package(extension_workspace, kind, package_id, under="local")
        if kind == AGENT_TEMPLATES:
            catalog.install_agent_template({"id": package_id})
        else:
            catalog.install_plugin_package({"id": package_id})
        built_in = extension_workspace / "plugins" / kind / "built_in" / package_id
        local = extension_workspace / "plugins" / kind / "local" / package_id
        if origin == "preset":
            assert built_in.is_dir()
            assert not local.exists()
            source = "builtin"
        else:
            assert local.is_dir()
            assert not built_in.exists()
            source = "local"
        entry = next(e for e in marketplace_entries(kind) if e["id"] == package_id)
        assert entry["installed"] is True
        assert entry["source"] == source
        assert "enabled" not in entry

    def test_install_missing_does_not_write_marketplace(
        self, extension_workspace: Path
    ) -> None:
        with pytest.raises(ValueError, match="not found"):
            catalog.install_agent_template({"id": "ghost"})
        assert catalog.read_agent_template_marketplace_entries() == []

    @pytest.mark.parametrize("origin", ["preset", "local"])
    def test_uninstall_deletes_agent_definition(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
        extension_workspace: Path,
        origin: str,
    ) -> None:
        """Expert uninstall removes the definition (SkillHub semantics)."""
        package_id = "preset-pkg" if origin == "preset" else "my-local"
        if origin == "preset":
            point_resources_shelf(monkeypatch, tmp_path, experts=[package_id])
        else:
            seed_package(extension_workspace, AGENT_TEMPLATES, package_id)
        catalog.install_agent_template({"id": package_id})
        catalog.uninstall_agent_template({"id": package_id})
        cards = _run(catalog.list_agent_templates())
        # SkillHub uninstall removes the package body from the workspace.
        local = extension_workspace / "plugins" / AGENT_TEMPLATES / "local" / package_id
        built_in = extension_workspace / "plugins" / AGENT_TEMPLATES / "built_in" / package_id
        assert not local.is_dir()
        assert not built_in.is_dir()
        ids = {c["id"] for c in cards}
        if origin == "preset":
            # Preset packages still surface from the resources shelf, uninstalled.
            assert package_id in ids
            assert next(c for c in cards if c["id"] == package_id)["installed"] is False
        else:
            assert package_id not in ids

    @pytest.mark.parametrize("origin", ["preset", "local"])
    def test_uninstall_plugin_still_deletes(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
        extension_workspace: Path,
        origin: str,
    ) -> None:
        """Plugin uninstall keeps the legacy destructive behavior."""
        package_id = "preset-pkg" if origin == "preset" else "my-local"
        if origin == "preset":
            point_resources_shelf(monkeypatch, tmp_path, plugins=[package_id])
        else:
            seed_package(extension_workspace, PLUGIN_PACKAGES, package_id)
        catalog.install_plugin_package({"id": package_id})
        catalog.uninstall_plugin_package({"id": package_id})
        cards = catalog.list_plugin_packages()
        assert not (
            extension_workspace / "plugins" / PLUGIN_PACKAGES / "built_in" / package_id
        ).exists()
        assert not (
            extension_workspace / "plugins" / PLUGIN_PACKAGES / "local" / package_id
        ).exists()
        ids = {c["id"] for c in cards}
        if origin == "preset":
            assert package_id in ids
            assert next(c for c in cards if c["id"] == package_id)["installed"] is False
        else:
            assert package_id not in ids

    def test_uninstall_leaves_connector_state_and_notice(
        self, monkeypatch: pytest.MonkeyPatch, extension_workspace: Path
    ) -> None:
        pkg = seed_package(
            extension_workspace,
            AGENT_TEMPLATES,
            "with-conn",
            installed=True,
            connectors=["feishu"],
        )
        monkeypatch.setattr(mcp_state, "get_workspace_dir", lambda: extension_workspace)
        mcp_state.upsert_mcp_record(
            "feishu", {"transport": "stdio", "command": "echo"}, state="connected"
        )
        payload = catalog.uninstall_equipment_with_notice(
            AGENT_TEMPLATES, {"id": "with-conn"}
        )
        assert "notice" in payload
        # SkillHub uninstall removes the package body.
        assert not pkg.exists()
        # Marketplace entry is dropped on uninstall.
        assert all(e["id"] != "with-conn" for e in marketplace_entries(AGENT_TEMPLATES))
        rec = mcp_state.get_mcp_record("feishu")
        assert rec is not None
        assert rec.get("state") == "connected"


def _import_package(kind: str, params: dict) -> dict:
    if kind == AGENT_TEMPLATES:
        return catalog.import_agent_template(params)
    return catalog.import_plugin_package(params)


def _src_manifest(kind: str, package_id: str) -> dict:
    if kind == AGENT_TEMPLATES:
        return {
            "package_type": "agent_template",
            "name": package_id,
            "description": "Imported expert package.",
            "persona": {"dir": "./persona"},
        }
    return {"package_type": "plugin", "id": package_id}


def _write_src_dir(root: Path, kind: str, package_id: str) -> Path:
    src = root / package_id
    src.mkdir(parents=True)
    (src / "manifest.json").write_text(
        json.dumps(_src_manifest(kind, package_id)), encoding="utf-8"
    )
    (src / "README.md").write_text("Imported package.", encoding="utf-8")
    if kind == AGENT_TEMPLATES:
        persona_dir = src / "persona"
        persona_dir.mkdir()
        (persona_dir / f"{package_id}.md").write_text("# Persona\n", encoding="utf-8")
    return src


def _write_src_zip(root: Path, kind: str, package_id: str) -> Path:
    src = _write_src_dir(root, kind, package_id)
    zip_path = root / f"{package_id}.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        for path in src.rglob("*"):
            if path.is_file():
                zf.write(path, Path(src.name) / path.relative_to(src))
    return zip_path


def _write_plugin_zip_with_mcps(
    root: Path, package_id: str, mcps: list
) -> Path:
    manifest = {"package_type": "plugin", "id": package_id, "mcps": mcps}
    zip_path = root / f"{package_id}.zip"
    with zipfile.ZipFile(zip_path, "w") as archive:
        archive.writestr(f"{package_id}/manifest.json", json.dumps(manifest))
        archive.writestr(f"{package_id}/README.md", "Connector plugin.")
    return zip_path


def _write_plugin_zip_with_connector(
    root: Path, package_id: str, connector: str
) -> Path:
    return _write_plugin_zip_with_mcps(
        root, package_id, [{"connector": connector}]
    )


@pytest.mark.parametrize("provider_name", ["gemini", "dsh"])
def test_install_imported_expert_lists_only_supported_providers(
    extension_workspace: Path, tmp_path: Path, provider_name: str
) -> None:
    package_id = "external-expert"
    manifest = _src_manifest(AGENT_TEMPLATES, package_id)
    manifest["runtime"] = {"provider_name": provider_name}
    zip_path = tmp_path / f"{package_id}.zip"
    with zipfile.ZipFile(zip_path, "w") as archive:
        archive.writestr(f"{package_id}/manifest.json", json.dumps(manifest))
        archive.writestr(f"{package_id}/README.md", "External expert.")
        archive.writestr(f"{package_id}/persona/{package_id}.md", "# Persona")

    imported = catalog.import_agent_template({"path": str(zip_path)})
    with pytest.raises(ValueError) as error:
        catalog.install_agent_template(imported)

    assert str(error.value) == (
        f"runtime.provider_name must be one of: claudecode, codex; got {provider_name!r}"
    )
    assert marketplace_entries(AGENT_TEMPLATES)[0]["installed"] is False


class TestBuiltinMemoryPluginSeeding:
    """Bundled memory plugin: seeded once per home, uninstall respected (JW-91)."""

    def _shelf_with_memory_plugin(self, monkeypatch, tmp_path):
        root = point_resources_shelf(monkeypatch, tmp_path, plugins=["agent-memory-plugin"])
        shelf = root / PLUGIN_PACKAGES / "agent-memory-plugin"
        (shelf / "manifest.json").write_text(
            json.dumps({"package_type": "plugin", "id": "agent-memory-plugin"}),
            encoding="utf-8",
        )
        return shelf

    def test_shelf_install_seeds_once_and_keeps_user_edits(
        self, monkeypatch, extension_workspace, tmp_path
    ) -> None:
        from jiuwenswarm.agents.harness.common.memory import plugin as memory_plugin

        self._shelf_with_memory_plugin(monkeypatch, tmp_path)
        memory_plugin.ensure_memory_plugin_installed()
        built_in = (
            extension_workspace / "plugins" / PLUGIN_PACKAGES / "built_in" / "agent-memory-plugin"
        )
        assert built_in.is_dir()
        assert catalog.is_plugin_allowed("agent-memory-plugin") is True

        # Second start: already seeded — user edits under built_in are preserved.
        marker = built_in / "USER_EDIT.md"
        marker.write_text("keep", encoding="utf-8")
        memory_plugin.ensure_memory_plugin_installed()
        assert marker.read_text(encoding="utf-8") == "keep"
        assert catalog.is_plugin_allowed("agent-memory-plugin") is True

    def test_uninstall_is_respected_on_next_start(
        self, monkeypatch, extension_workspace, tmp_path
    ) -> None:
        from jiuwenswarm.agents.harness.common.memory import plugin as memory_plugin

        self._shelf_with_memory_plugin(monkeypatch, tmp_path)
        memory_plugin.ensure_memory_plugin_installed()
        catalog.uninstall_plugin_package({"id": "agent-memory-plugin"})

        # Restart runs the same startup seeding path; the plugin stays away.
        memory_plugin.ensure_memory_plugin_installed()
        assert catalog.plugin_package_exists("agent-memory-plugin") is False
        assert catalog.is_plugin_allowed("agent-memory-plugin") is False
        assert not (
            extension_workspace / "plugins" / PLUGIN_PACKAGES / "built_in" / "agent-memory-plugin"
        ).exists()

    def test_uninstall_records_seed_without_startup(
        self, monkeypatch, extension_workspace, tmp_path
    ) -> None:
        from jiuwenswarm.agents.harness.common.memory import plugin as memory_plugin

        self._shelf_with_memory_plugin(monkeypatch, tmp_path)
        # Install without the startup seeding path, so the marker is absent.
        catalog.install_plugin_package({"id": "agent-memory-plugin"})
        assert memory_plugin.memory_plugin_builtin_seeded() is False

        catalog.uninstall_plugin_package({"id": "agent-memory-plugin"})
        assert memory_plugin.memory_plugin_builtin_seeded() is True

        memory_plugin.ensure_memory_plugin_installed()
        assert catalog.plugin_package_exists("agent-memory-plugin") is False

    def test_manual_reinstall_after_uninstall_survives_restart(
        self, monkeypatch, extension_workspace, tmp_path
    ) -> None:
        from jiuwenswarm.agents.harness.common.memory import plugin as memory_plugin

        self._shelf_with_memory_plugin(monkeypatch, tmp_path)
        memory_plugin.ensure_memory_plugin_installed()
        catalog.uninstall_plugin_package({"id": "agent-memory-plugin"})
        memory_plugin.ensure_memory_plugin_installed()

        # The user reinstalls from the marketplace, then restarts the service.
        catalog.install_plugin_package({"id": "agent-memory-plugin"})
        memory_plugin.ensure_memory_plugin_installed()
        assert catalog.plugin_package_exists("agent-memory-plugin") is True
        assert catalog.is_plugin_allowed("agent-memory-plugin") is True


class TestImportLocal:
    """import_local: path → local/{id}/ + marketplace installed=false."""

    @pytest.mark.parametrize("kind", _KINDS)
    def test_import_zip_writes_local_uninstalled(
        self, extension_workspace: Path, tmp_path: Path, kind: str
    ) -> None:
        zip_path = _write_src_zip(tmp_path, kind, "office-kit")
        result = _import_package(kind, {"path": str(zip_path)})
        assert result == {"id": "office-kit"}
        dest = extension_workspace / "plugins" / kind / "local" / "office-kit"
        assert dest.is_dir()
        assert (dest / "manifest.json").is_file()
        entry = next(e for e in marketplace_entries(kind) if e["id"] == "office-kit")
        assert entry["installed"] is False
        assert entry["source"] == "local"

    @pytest.mark.parametrize("kind", _KINDS)
    def test_import_dir_writes_local_uninstalled(
        self, extension_workspace: Path, tmp_path: Path, kind: str
    ) -> None:
        src = _write_src_dir(tmp_path, kind, "from-dir")
        result = _import_package(kind, {"path": str(src)})
        assert result == {"id": "from-dir"}
        dest = extension_workspace / "plugins" / kind / "local" / "from-dir"
        assert dest.is_dir()
        entry = next(e for e in marketplace_entries(kind) if e["id"] == "from-dir")
        assert entry["installed"] is False
        assert entry["source"] == "local"

    def test_import_dir_uses_package_id_over_legacy_display_name(
        self, extension_workspace: Path, tmp_path: Path
    ) -> None:
        # 旧版本把显示名写进 manifest.name；包根目录仍是原包 ID。导入按
        # 目录名落库，避免标识漂移到显示名（显示名可能含非法路径字符）。
        src = _write_src_dir(tmp_path, AGENT_TEMPLATES, "expert-legacy-2f9a")
        manifest = json.loads((src / "manifest.json").read_text(encoding="utf-8"))
        manifest["name"] = "示例: 专家"
        manifest["display_name"] = {"zh": "示例: 专家", "en": "Demo Expert"}
        (src / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False), encoding="utf-8"
        )

        result = catalog.import_agent_template({"path": str(src)})

        assert result == {"id": "expert-legacy-2f9a"}
        dest = (
            extension_workspace
            / "plugins"
            / AGENT_TEMPLATES
            / "local"
            / "expert-legacy-2f9a"
        )
        installed_manifest = json.loads(
            (dest / "manifest.json").read_text(encoding="utf-8")
        )
        # 落库后 manifest.name 与目录、市场 id 一致；显示名保持原值
        assert installed_manifest["name"] == "expert-legacy-2f9a"
        assert installed_manifest["display_name"] == {
            "zh": "示例: 专家",
            "en": "Demo Expert",
        }
        entry = next(
            e
            for e in marketplace_entries(AGENT_TEMPLATES)
            if e["id"] == "expert-legacy-2f9a"
        )
        assert entry["installed"] is False
        assert entry["source"] == "local"

    def test_import_zip_uses_archive_root_id_over_legacy_display_name(
        self, extension_workspace: Path, tmp_path: Path
    ) -> None:
        src = _write_src_dir(tmp_path, AGENT_TEMPLATES, "expert-zip-1a2b")
        manifest = json.loads((src / "manifest.json").read_text(encoding="utf-8"))
        manifest["name"] = "示例: 专家"
        manifest["display_name"] = {"zh": "示例: 专家", "en": "Demo Expert"}
        (src / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False), encoding="utf-8"
        )
        zip_path = tmp_path / "export.zip"
        with zipfile.ZipFile(zip_path, "w") as zf:
            for path in src.rglob("*"):
                if path.is_file():
                    zf.write(path, Path(src.name) / path.relative_to(src))

        result = catalog.import_agent_template({"path": str(zip_path)})

        assert result == {"id": "expert-zip-1a2b"}
        dest = (
            extension_workspace
            / "plugins"
            / AGENT_TEMPLATES
            / "local"
            / "expert-zip-1a2b"
        )
        installed_manifest = json.loads(
            (dest / "manifest.json").read_text(encoding="utf-8")
        )
        assert installed_manifest["name"] == "expert-zip-1a2b"
        assert installed_manifest["display_name"] == {
            "zh": "示例: 专家",
            "en": "Demo Expert",
        }

    @pytest.mark.parametrize(
        "display_name",
        [
            None,
            "",
            {},
            {"zh": "", "en": ""},
            {"zh": None},
            {"zh": "   "},
            {"en": " "},
        ],
        ids=[
            "missing",
            "empty-string",
            "empty-dict",
            "blank-both",
            "null-zh",
            "blank-zh",
            "blank-en",
        ],
    )
    def test_import_preserves_legacy_name_as_display_name_when_unusable(
        self, extension_workspace: Path, tmp_path: Path, display_name: object
    ) -> None:
        # 旧包没有可用 display_name 时，manifest.name 是唯一可读标签；
        # 同步包 ID 后把它保留为显示名，避免界面退化为内部目录名。
        src = _write_src_dir(tmp_path, AGENT_TEMPLATES, "expert-label-3c4d")
        manifest = json.loads((src / "manifest.json").read_text(encoding="utf-8"))
        manifest["name"] = "旧显示名"
        if display_name is None:
            manifest.pop("display_name", None)
        else:
            manifest["display_name"] = display_name
        (src / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False), encoding="utf-8"
        )

        result = catalog.import_agent_template({"path": str(src)})

        assert result == {"id": "expert-label-3c4d"}
        dest = (
            extension_workspace
            / "plugins"
            / AGENT_TEMPLATES
            / "local"
            / "expert-label-3c4d"
            / "manifest.json"
        )
        installed_manifest = json.loads(dest.read_text(encoding="utf-8"))
        assert installed_manifest["name"] == "expert-label-3c4d"
        assert installed_manifest["display_name"] == {
            "zh": "旧显示名",
            "en": "旧显示名",
        }

    def test_import_keeps_partially_usable_display_name(
        self, extension_workspace: Path, tmp_path: Path
    ) -> None:
        # 任一语言有可用文本时保持原显示名，不被旧 name 覆盖。
        src = _write_src_dir(tmp_path, AGENT_TEMPLATES, "expert-label-5e6f")
        manifest = json.loads((src / "manifest.json").read_text(encoding="utf-8"))
        manifest["name"] = "旧显示名"
        manifest["display_name"] = {"zh": "", "en": "Demo Expert"}
        (src / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False), encoding="utf-8"
        )

        result = catalog.import_agent_template({"path": str(src)})

        assert result == {"id": "expert-label-5e6f"}
        dest = (
            extension_workspace
            / "plugins"
            / AGENT_TEMPLATES
            / "local"
            / "expert-label-5e6f"
            / "manifest.json"
        )
        installed_manifest = json.loads(dest.read_text(encoding="utf-8"))
        assert installed_manifest["name"] == "expert-label-5e6f"
        assert installed_manifest["display_name"] == {
            "zh": "",
            "en": "Demo Expert",
        }

    @pytest.mark.parametrize("manifest_name", ["", None, 3], ids=["empty", "null", "number"])
    def test_import_rejects_unusable_manifest_name_even_with_directory_id(
        self, extension_workspace: Path, tmp_path: Path, manifest_name: object
    ) -> None:
        # 目录名可作为落库 ID 时，manifest.name 仍须是非空字符串；
        # 其余路径形态由后续改写消除，不再作为拒绝条件。
        src = _write_src_dir(tmp_path, AGENT_TEMPLATES, "expert-safe")
        manifest = json.loads((src / "manifest.json").read_text(encoding="utf-8"))
        manifest["name"] = manifest_name
        (src / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False), encoding="utf-8"
        )

        with pytest.raises(ValueError):
            catalog.import_agent_template({"path": str(src)})

        local_root = extension_workspace / "plugins" / AGENT_TEMPLATES / "local"
        assert not (local_root / "expert-safe").exists()
        assert marketplace_entries(AGENT_TEMPLATES) == []

    @pytest.mark.parametrize(
        "legacy_name", ["前端/后端 专家", ".NET 专家", ".."]
    )
    def test_import_accepts_legacy_display_name_with_path_characters(
        self, extension_workspace: Path, tmp_path: Path, legacy_name: str
    ) -> None:
        # 旧包 name 存的是显示名，斜杠、点开头等字符合法但不可作目录名；
        # 有合法包根目录时按目录名落库并改写 name，不应被旧标签卡住。
        src = _write_src_dir(tmp_path, AGENT_TEMPLATES, "expert-legacy-7a8b")
        manifest = json.loads((src / "manifest.json").read_text(encoding="utf-8"))
        manifest["name"] = legacy_name
        (src / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False), encoding="utf-8"
        )

        result = catalog.import_agent_template({"path": str(src)})

        assert result == {"id": "expert-legacy-7a8b"}
        installed_manifest = json.loads(
            (
                extension_workspace
                / "plugins"
                / AGENT_TEMPLATES
                / "local"
                / "expert-legacy-7a8b"
                / "manifest.json"
            ).read_text(encoding="utf-8")
        )
        assert installed_manifest["name"] == "expert-legacy-7a8b"
        assert installed_manifest["display_name"] == {
            "zh": legacy_name,
            "en": legacy_name,
        }

    def test_import_flat_zip_falls_back_to_manifest_name(
        self, extension_workspace: Path, tmp_path: Path
    ) -> None:
        # 无包根目录的扁平压缩包没有可用目录名，仍按 manifest.name 落库。
        zip_path = tmp_path / "flat.zip"
        manifest = {
            "package_type": "agent_template",
            "name": "flat-expert",
            "description": "Imported expert package.",
            "persona": {"dir": "./persona"},
        }
        with zipfile.ZipFile(zip_path, "w") as zf:
            zf.writestr("manifest.json", json.dumps(manifest))
            zf.writestr("README.md", "Flat package.")
            zf.writestr("persona/flat-expert.md", "# Persona")

        result = catalog.import_agent_template({"path": str(zip_path)})

        assert result == {"id": "flat-expert"}
        dest = (
            extension_workspace / "plugins" / AGENT_TEMPLATES / "local" / "flat-expert"
        )
        assert (dest / "manifest.json").is_file()

    def test_create_export_import_roundtrip_keeps_package_id(
        self, extension_workspace: Path, tmp_path: Path
    ) -> None:
        catalog.create_agent_template(
            {
                "id": "expert-7c31",
                "name": "示例专家",
                "description": "D",
                "persona": "P",
                "skills": [],
            }
        )
        pkg = (
            extension_workspace
            / "plugins"
            / AGENT_TEMPLATES
            / "local"
            / "expert-7c31"
        )
        manifest = json.loads((pkg / "manifest.json").read_text(encoding="utf-8"))
        assert manifest["name"] == "expert-7c31"
        assert manifest["display_name"] == {"zh": "示例专家", "en": "示例专家"}

        # 模拟导出：zip 根目录为包 ID，导入时不得退化为显示名
        exported = tmp_path / "expert-7c31"
        shutil.copytree(pkg, exported)
        (exported / "README.md").write_text("# 示例专家\n", encoding="utf-8")
        catalog.delete_agent_template({"id": "expert-7c31"})

        result = catalog.import_agent_template({"path": str(exported)})

        assert result == {"id": "expert-7c31"}
        imported = (
            extension_workspace
            / "plugins"
            / AGENT_TEMPLATES
            / "local"
            / "expert-7c31"
        )
        assert (imported / "manifest.json").is_file()
        card = catalog.show_agent_template("expert-7c31")
        assert card is not None
        assert card["displayName"] == {"zh": "示例专家", "en": "示例专家"}

    @pytest.mark.parametrize("kind", _KINDS)
    def test_import_rejects_existing_id(
        self, extension_workspace: Path, tmp_path: Path, kind: str
    ) -> None:
        create_package(kind, "mine")
        pkg = extension_workspace / "plugins" / kind / "local" / "mine"
        marker = pkg / "_keep.txt"
        marker.write_text("keep", encoding="utf-8")
        src = _write_src_dir(tmp_path, kind, "mine")
        with pytest.raises(ValueError, match="already exists") as excinfo:
            _import_package(kind, {"path": str(src)})
        if kind == AGENT_TEMPLATES:
            # 同 id 必须命中 id 判重，而不是被显示名判重抢先报「与自己冲突」。
            assert "display name conflict" not in str(excinfo.value)
        assert marker.read_text(encoding="utf-8") == "keep"
        manifest = json.loads((pkg / "manifest.json").read_text(encoding="utf-8"))
        if kind == AGENT_TEMPLATES:
            assert manifest["name"] == "mine"
            assert "agent_card" not in manifest
            assert (pkg / "persona" / "mine.md").is_file()
        else:
            assert manifest["id"] == "mine"

    @pytest.mark.parametrize("kind", _KINDS)
    def test_import_rejects_relative_path(
        self, extension_workspace: Path, kind: str
    ) -> None:
        with pytest.raises(ValueError):
            _import_package(kind, {"path": "packs/office-kit"})
        local_root = extension_workspace / "plugins" / kind / "local"
        assert not local_root.exists() or not any(local_root.iterdir())

    @pytest.mark.parametrize("kind", _KINDS)
    def test_import_rejects_missing_manifest(
        self, extension_workspace: Path, tmp_path: Path, kind: str
    ) -> None:
        src = tmp_path / "no-manifest"
        src.mkdir()
        (src / "README.md").write_text("x", encoding="utf-8")
        with pytest.raises(ValueError):
            _import_package(kind, {"path": str(src)})
        dest = extension_workspace / "plugins" / kind / "local"
        assert not dest.exists() or not any(dest.iterdir())

    @pytest.mark.parametrize("kind", _KINDS)
    def test_import_rejects_missing_readme(
        self, extension_workspace: Path, tmp_path: Path, kind: str
    ) -> None:
        src = _write_src_dir(tmp_path, kind, "no-readme")
        (src / "README.md").unlink()
        with pytest.raises(ValueError, match="missing README.md"):
            _import_package(kind, {"path": str(src)})
        dest = extension_workspace / "plugins" / kind / "local"
        assert not dest.exists() or not any(dest.iterdir())
        assert marketplace_entries(kind) == []

    def test_import_rolls_back_when_a_connector_is_unknown(
        self, monkeypatch: pytest.MonkeyPatch, extension_workspace: Path, tmp_path: Path
    ) -> None:
        from jiuwenswarm.server.runtime.marketplace.hub_client import HubNotFoundError
        from jiuwenswarm.server.runtime.mcp import marketplace as mcp_marketplace
        from jiuwenswarm.server.runtime.mcp import registry as mcp_registry

        async def missing(name: str, **_kwargs) -> dict:
            raise HubNotFoundError(f"mcp '{name}' not found")

        monkeypatch.setattr(mcp_registry, "get_mcp", lambda name: None)
        monkeypatch.setattr(mcp_marketplace, "show_mcp_with_hub", missing)
        zip_path = _write_plugin_zip_with_connector(tmp_path, "needs-ghost", "ghost-mcp")

        with pytest.raises(ValueError, match="mcp 'ghost-mcp' not found"):
            _run(catalog.import_plugin_package_checked({"path": str(zip_path)}))

        dest = extension_workspace / "plugins" / PLUGIN_PACKAGES / "local" / "needs-ghost"
        assert not dest.exists()
        assert all(
            entry["id"] != "needs-ghost" for entry in marketplace_entries(PLUGIN_PACKAGES)
        )

    def test_import_keeps_a_package_whose_connector_resolves_on_the_hub(
        self, monkeypatch: pytest.MonkeyPatch, extension_workspace: Path, tmp_path: Path
    ) -> None:
        from jiuwenswarm.server.runtime.mcp import marketplace as mcp_marketplace
        from jiuwenswarm.server.runtime.mcp import registry as mcp_registry

        async def found(name: str, **_kwargs) -> dict:
            return {"name": name, "source": "hub"}

        monkeypatch.setattr(mcp_registry, "get_mcp", lambda name: None)
        monkeypatch.setattr(mcp_marketplace, "show_mcp_with_hub", found)
        zip_path = _write_plugin_zip_with_connector(tmp_path, "needs-hub", "hub-mcp")

        assert _run(
            catalog.import_plugin_package_checked({"path": str(zip_path)})
        ) == {"id": "needs-hub"}
        dest = extension_workspace / "plugins" / PLUGIN_PACKAGES / "local" / "needs-hub"
        assert dest.is_dir()
        entry = next(
            entry for entry in marketplace_entries(PLUGIN_PACKAGES) if entry["id"] == "needs-hub"
        )
        assert entry["installed"] is False

    def test_import_trusts_a_connector_known_to_the_local_registry(
        self, monkeypatch: pytest.MonkeyPatch, extension_workspace: Path, tmp_path: Path
    ) -> None:
        from jiuwenswarm.server.runtime.mcp import marketplace as mcp_marketplace
        from jiuwenswarm.server.runtime.mcp import registry as mcp_registry

        async def unexpected(name: str, **_kwargs) -> dict:
            raise AssertionError(f"hub must not be queried for {name}")

        monkeypatch.setattr(mcp_registry, "get_mcp", lambda name: {"name": name})
        monkeypatch.setattr(mcp_marketplace, "show_mcp_with_hub", unexpected)
        zip_path = _write_plugin_zip_with_connector(tmp_path, "needs-local", "local-mcp")

        assert _run(
            catalog.import_plugin_package_checked({"path": str(zip_path)})
        ) == {"id": "needs-local"}
        assert (
            extension_workspace / "plugins" / PLUGIN_PACKAGES / "local" / "needs-local"
        ).is_dir()

    def test_import_survives_an_unavailable_connector_catalog(
        self, monkeypatch: pytest.MonkeyPatch, extension_workspace: Path, tmp_path: Path
    ) -> None:
        from jiuwenswarm.server.runtime.mcp import marketplace as mcp_marketplace
        from jiuwenswarm.server.runtime.mcp import registry as mcp_registry

        async def broken(name: str, **_kwargs) -> dict:
            raise RuntimeError("hub unreachable")

        monkeypatch.setattr(mcp_registry, "get_mcp", lambda name: None)
        monkeypatch.setattr(mcp_marketplace, "show_mcp_with_hub", broken)
        zip_path = _write_plugin_zip_with_connector(tmp_path, "needs-offline", "offline-mcp")

        assert _run(
            catalog.import_plugin_package_checked({"path": str(zip_path)})
        ) == {"id": "needs-offline"}
        assert (
            extension_workspace / "plugins" / PLUGIN_PACKAGES / "local" / "needs-offline"
        ).is_dir()

    def test_import_rolls_back_when_connector_entries_are_malformed(
        self, monkeypatch: pytest.MonkeyPatch, extension_workspace: Path, tmp_path: Path
    ) -> None:
        zip_path = _write_plugin_zip_with_mcps(
            tmp_path, "bad-connector", [{"connector": 123}]
        )

        with pytest.raises(ValueError, match="connector entry must be"):
            _run(catalog.import_plugin_package_checked({"path": str(zip_path)}))

        dest = extension_workspace / "plugins" / PLUGIN_PACKAGES / "local" / "bad-connector"
        assert not dest.exists()
        assert all(
            entry["id"] != "bad-connector" for entry in marketplace_entries(PLUGIN_PACKAGES)
        )

    def test_import_keeps_the_package_when_the_hub_probe_times_out(
        self, monkeypatch: pytest.MonkeyPatch, extension_workspace: Path, tmp_path: Path
    ) -> None:
        from jiuwenswarm.server.runtime.mcp import marketplace as mcp_marketplace
        from jiuwenswarm.server.runtime.mcp import registry as mcp_registry

        async def slow(name: str, **_kwargs) -> dict:
            await _asyncio.sleep(0.2)
            return {"name": name}

        monkeypatch.setattr(mcp_registry, "get_mcp", lambda name: None)
        monkeypatch.setattr(mcp_marketplace, "show_mcp_with_hub", slow)
        monkeypatch.setattr(catalog, "_CONNECTOR_PROBE_BUDGET_S", 0.05)
        zip_path = _write_plugin_zip_with_connector(tmp_path, "slow-hub", "slow-mcp")

        assert _run(
            catalog.import_plugin_package_checked({"path": str(zip_path)})
        ) == {"id": "slow-hub"}
        assert (
            extension_workspace / "plugins" / PLUGIN_PACKAGES / "local" / "slow-hub"
        ).is_dir()

    def test_import_rolls_back_when_the_probe_is_cancelled(
        self, monkeypatch: pytest.MonkeyPatch, extension_workspace: Path, tmp_path: Path
    ) -> None:
        from jiuwenswarm.server.runtime.mcp import marketplace as mcp_marketplace
        from jiuwenswarm.server.runtime.mcp import registry as mcp_registry

        async def cancelled(name: str, **_kwargs) -> dict:
            raise _asyncio.CancelledError

        monkeypatch.setattr(mcp_registry, "get_mcp", lambda name: None)
        monkeypatch.setattr(mcp_marketplace, "show_mcp_with_hub", cancelled)
        zip_path = _write_plugin_zip_with_connector(tmp_path, "cancelled-probe", "some-mcp")

        with pytest.raises(_asyncio.CancelledError):
            _run(catalog.import_plugin_package_checked({"path": str(zip_path)}))

        dest = extension_workspace / "plugins" / PLUGIN_PACKAGES / "local" / "cancelled-probe"
        assert not dest.exists()
        assert all(
            entry["id"] != "cancelled-probe" for entry in marketplace_entries(PLUGIN_PACKAGES)
        )

    def test_import_rejects_missing_persona(
        self, extension_workspace: Path, tmp_path: Path
    ) -> None:
        src = _write_src_dir(tmp_path, AGENT_TEMPLATES, "no-persona")
        shutil.rmtree(src / "persona")
        with pytest.raises(ValueError, match="persona dir not found"):
            catalog.import_agent_template({"path": str(src)})
        dest = extension_workspace / "plugins" / AGENT_TEMPLATES / "local"
        assert not dest.exists() or not any(dest.iterdir())
        assert marketplace_entries(AGENT_TEMPLATES) == []

    @pytest.mark.parametrize("persona_dir", [".", "./", "persona/.."])
    def test_import_rejects_persona_dir_collapsed_to_package_root(
        self, extension_workspace: Path, tmp_path: Path, persona_dir: str
    ) -> None:
        src = _write_src_dir(tmp_path, AGENT_TEMPLATES, "collapsed-persona")
        shutil.rmtree(src / "persona")
        manifest = json.loads((src / "manifest.json").read_text(encoding="utf-8"))
        manifest["persona"] = {"dir": persona_dir}
        (src / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        with pytest.raises(ValueError, match="persona dir escapes package root"):
            catalog.import_agent_template({"path": str(src)})
        dest = extension_workspace / "plugins" / AGENT_TEMPLATES / "local"
        assert not dest.exists() or not any(dest.iterdir())
        assert marketplace_entries(AGENT_TEMPLATES) == []

    def test_import_rejects_persona_without_markdown(
        self, extension_workspace: Path, tmp_path: Path
    ) -> None:
        src = _write_src_dir(tmp_path, AGENT_TEMPLATES, "empty-persona")
        for md_file in (src / "persona").glob("*.md"):
            md_file.unlink()
        with pytest.raises(ValueError, match="no markdown files"):
            catalog.import_agent_template({"path": str(src)})
        dest = extension_workspace / "plugins" / AGENT_TEMPLATES / "local"
        assert not dest.exists() or not any(dest.iterdir())
        assert marketplace_entries(AGENT_TEMPLATES) == []

    def test_import_rejects_wrong_package_type(
        self, extension_workspace: Path, tmp_path: Path
    ) -> None:
        zip_path = _write_src_zip(tmp_path, PLUGIN_PACKAGES, "office-kit")
        with pytest.raises(ValueError):
            catalog.import_agent_template({"path": str(zip_path)})
        assert not (
            extension_workspace / "plugins" / AGENT_TEMPLATES / "local" / "office-kit"
        ).exists()
        assert not (
            extension_workspace / "plugins" / PLUGIN_PACKAGES / "local" / "office-kit"
        ).exists()


class TestAgentTemplateNameUniqueness:
    """Display-name uniqueness on agent_template create/import (mirrors groups)."""

    def test_create_rejects_duplicate_display_name(
        self, extension_workspace: Path
    ) -> None:
        create_package(AGENT_TEMPLATES, "demo-expert")

        with pytest.raises(ValueError, match="already exists in local: DEMO-EXPERT"):
            catalog.create_agent_template(
                {
                    "id": "demo-expert-2",
                    "name": "DEMO-EXPERT",
                    "description": "D",
                    "persona": "P",
                    "skills": [],
                }
            )

        local_root = extension_workspace / "plugins" / AGENT_TEMPLATES / "local"
        assert not (local_root / "demo-expert-2").exists()
        assert len(marketplace_entries(AGENT_TEMPLATES)) == 1

    def test_import_rejects_exported_copy_of_created_package(
        self, extension_workspace: Path, tmp_path: Path
    ) -> None:
        # Created packages live under a uuid-suffixed directory id. A copy
        # exported by an older version carries the display name in ``name``
        # and a different root directory, so only the display-name check can
        # catch the duplicate.
        seed_package(
            extension_workspace,
            AGENT_TEMPLATES,
            "demo-expert-9f1c2ab4",
            extra_manifest={
                "name": "demo-expert",
                "display_name": {"zh": "demo-expert", "en": "demo-expert"},
                "persona": {"dir": "./persona"},
            },
        )
        src = _write_src_dir(tmp_path, AGENT_TEMPLATES, "demo-expert-copy")
        manifest = json.loads((src / "manifest.json").read_text(encoding="utf-8"))
        manifest["name"] = "demo-expert"
        manifest["display_name"] = {"zh": "demo-expert", "en": "demo-expert"}
        (src / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False), encoding="utf-8"
        )

        with pytest.raises(ValueError, match="already exists in local: demo-expert"):
            catalog.import_agent_template({"path": str(src)})

        local_root = extension_workspace / "plugins" / AGENT_TEMPLATES / "local"
        assert not (local_root / "demo-expert-copy").exists()
        assert (local_root / "demo-expert-9f1c2ab4" / "manifest.json").is_file()
        assert marketplace_entries(AGENT_TEMPLATES) == []

    def test_import_rejects_duplicate_display_name_other_language(
        self, extension_workspace: Path, tmp_path: Path
    ) -> None:
        seed_package(
            extension_workspace,
            AGENT_TEMPLATES,
            "first-expert",
            extra_manifest={
                "name": "first-expert",
                "display_name": {"zh": "示例专家", "en": "Demo Expert"},
            },
        )
        src = _write_src_dir(tmp_path, AGENT_TEMPLATES, "second-expert")
        manifest = json.loads((src / "manifest.json").read_text(encoding="utf-8"))
        manifest["display_name"] = {"zh": "另一个名字", "en": "demo expert"}
        (src / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False), encoding="utf-8"
        )

        with pytest.raises(ValueError, match="already exists in local: demo expert"):
            catalog.import_agent_template({"path": str(src)})

        assert not (
            extension_workspace
            / "plugins"
            / AGENT_TEMPLATES
            / "local"
            / "second-expert"
        ).exists()

    def test_import_rejects_display_name_claimed_by_built_in(
        self, extension_workspace: Path, tmp_path: Path
    ) -> None:
        seed_package(
            extension_workspace,
            AGENT_TEMPLATES,
            "builtin-expert",
            under="built_in",
            extra_manifest={
                "name": "builtin-expert",
                "display_name": {"zh": "builtin-expert", "en": "builtin-expert"},
            },
        )
        src = _write_src_dir(tmp_path, AGENT_TEMPLATES, "copy-expert")
        manifest = json.loads((src / "manifest.json").read_text(encoding="utf-8"))
        manifest["display_name"] = {"zh": "builtin-expert", "en": "builtin-expert"}
        (src / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

        with pytest.raises(ValueError, match="already exists in built_in"):
            catalog.import_agent_template({"path": str(src)})

        assert not (
            extension_workspace / "plugins" / AGENT_TEMPLATES / "local" / "copy-expert"
        ).exists()

    def test_import_allows_distinct_display_name(
        self, extension_workspace: Path, tmp_path: Path
    ) -> None:
        seed_package(
            extension_workspace,
            AGENT_TEMPLATES,
            "first-expert",
            extra_manifest={
                "name": "first-expert",
                "display_name": {"zh": "示例专家", "en": "Demo Expert"},
            },
        )
        src = _write_src_dir(tmp_path, AGENT_TEMPLATES, "second-expert")

        result = catalog.import_agent_template({"path": str(src)})

        assert result == {"id": "second-expert"}
        dest = (
            extension_workspace / "plugins" / AGENT_TEMPLATES / "local" / "second-expert"
        )
        assert dest.is_dir()

    def test_update_rejects_display_name_of_other_package(
        self, extension_workspace: Path
    ) -> None:
        create_package(AGENT_TEMPLATES, "demo-expert")
        create_package(AGENT_TEMPLATES, "other-expert")

        with pytest.raises(ValueError, match="already exists in local: DEMO-EXPERT"):
            catalog.update_agent_template(
                {
                    "id": "other-expert",
                    "name": "DEMO-EXPERT",
                    "description": "D",
                    "persona": "P",
                    "skills": [],
                }
            )

        manifest = json.loads(
            (
                extension_workspace
                / "plugins"
                / AGENT_TEMPLATES
                / "local"
                / "other-expert"
                / "manifest.json"
            ).read_text(encoding="utf-8")
        )
        assert manifest["name"] == "other-expert"

    def test_update_allows_keeping_or_recasing_own_name(
        self, extension_workspace: Path
    ) -> None:
        create_package(AGENT_TEMPLATES, "demo-expert")

        catalog.update_agent_template(
            {
                "id": "demo-expert",
                "name": "Demo-Expert",
                "description": "D2",
                "persona": "P2",
                "skills": [],
            }
        )

        manifest = json.loads(
            (
                extension_workspace
                / "plugins"
                / AGENT_TEMPLATES
                / "local"
                / "demo-expert"
                / "manifest.json"
            ).read_text(encoding="utf-8")
        )
        assert manifest["name"] == "demo-expert"
        assert manifest["display_name"] == {"zh": "Demo-Expert", "en": "Demo-Expert"}
        assert manifest["description"] == "D2"

    def test_update_allows_unchanged_name_despite_legacy_duplicate(
        self, extension_workspace: Path
    ) -> None:
        """存量同名数据不追溯：未改名的普通编辑（仅改描述）仍可保存。"""
        create_package(AGENT_TEMPLATES, "demo-expert")
        create_package(AGENT_TEMPLATES, "other-expert")
        # 人为构造判重上线前的存量同名：other-expert 的显示名与 demo-expert 相同。
        other_manifest_path = (
            extension_workspace
            / "plugins"
            / AGENT_TEMPLATES
            / "local"
            / "other-expert"
            / "manifest.json"
        )
        other_manifest = json.loads(other_manifest_path.read_text(encoding="utf-8"))
        other_manifest["display_name"] = {"zh": "demo-expert", "en": "demo-expert"}
        other_manifest["name"] = "demo-expert"
        other_manifest_path.write_text(
            json.dumps(other_manifest, ensure_ascii=False), encoding="utf-8"
        )

        catalog.update_agent_template(
            {
                "id": "other-expert",
                "name": "demo-expert",
                "description": "D3",
                "persona": "P3",
                "skills": [],
            }
        )

        updated = json.loads(other_manifest_path.read_text(encoding="utf-8"))
        assert updated["description"] == "D3"


class TestInstallPendingConnectorsGate:
    """Two-phase install: read-only gate, no connect_mcp, pending then retry."""

    @pytest.mark.parametrize("state", [None, "connecting", "disconnected"])
    def test_unready_returns_pending_without_writing(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
        extension_workspace: Path,
        state: str | None,
    ) -> None:
        point_resources_shelf(monkeypatch, tmp_path, experts=["preset-conn"])
        manifest = tmp_path / "fake_resources_plugins" / AGENT_TEMPLATES / "preset-conn" / "manifest.json"
        manifest.write_text(
            json.dumps(
                {
                    "package_type": "agent_template",
                    "mcps": [{"connector": "feishu"}],
                }
            ),
            encoding="utf-8",
        )
        monkeypatch.setattr(
            catalog,
            "get_mcp_record",
            lambda _n: None if state is None else {"state": state},
        )
        ok, payload = catalog.install_equipment_gated(
            AGENT_TEMPLATES, {"id": "preset-conn"}
        )
        assert ok is False
        assert payload["pending_connectors"] == ["feishu"]
        assert "connector not connected" in payload["error"]
        assert catalog.read_agent_template_marketplace_entries() == []
        assert not (
            extension_workspace / "plugins" / AGENT_TEMPLATES / "built_in" / "preset-conn"
        ).exists()

    def test_pending_then_connected_retry_does_not_call_connect_mcp(
        self, monkeypatch: pytest.MonkeyPatch, extension_workspace: Path
    ) -> None:
        seed_package(
            extension_workspace,
            AGENT_TEMPLATES,
            "retry-me",
            connectors=["feishu"],
        )
        records: dict[str, dict | None] = {"feishu": {"state": "connected", "enabled": False}}
        monkeypatch.setattr(catalog, "get_mcp_record", lambda name: records.get(name))
        connect_calls: list[str] = []

        def _boom(*_a, **_k):
            connect_calls.append("connect_mcp")
            raise AssertionError("connect_mcp must not run during install gate")

        monkeypatch.setattr(
            "jiuwenswarm.server.runtime.mcp.registry.connect_mcp",
            _boom,
            raising=False,
        )
        def _list_connected_boom():
            raise AssertionError("list_connected_mcps must not be used")

        monkeypatch.setattr(
            "jiuwenswarm.server.runtime.mcp.state_store.list_connected_mcps",
            _list_connected_boom,
        )

        records["feishu"] = None
        ok, payload = catalog.install_equipment_gated(
            AGENT_TEMPLATES, {"id": "retry-me"}
        )
        assert ok is False
        assert payload["pending_connectors"] == ["feishu"]
        assert catalog.read_agent_template_marketplace_entries() == []

        records["feishu"] = {"state": "connected", "enabled": False}
        ok, payload = catalog.install_equipment_gated(
            AGENT_TEMPLATES, {"id": "retry-me"}
        )
        assert ok is True
        assert payload == {}
        assert connect_calls == []
        entry = next(
            e
            for e in catalog.read_agent_template_marketplace_entries()
            if e["id"] == "retry-me"
        )
        assert entry["installed"] is True


class TestListShowAndFileRead:
    """list/show contract, filter, connection_state, file.read user-disk only."""

    def test_list_show_keep_camel_case_card_fields(
        self, extension_workspace: Path
    ) -> None:
        seed_package(
            extension_workspace,
            AGENT_TEMPLATES,
            "named",
            extra_manifest={
                "display_name": {"zh": "专家", "en": "Expert"},
                "display_description": {"zh": "简介", "en": "Desc"},
                "description": "Manifest detail",
                "quick_inputs": [{"zh": "问我", "en": "Ask me"}],
                "tools": [
                    {
                        "class": "DemoTool",
                        "display_name": {"zh": "工具", "en": "Tool"},
                        "display_description": {"zh": "做某事", "en": "Does a thing"},
                    }
                ],
            },
        )
        listed = next(c for c in _run(catalog.list_agent_templates()) if c["id"] == "named")
        assert listed["displayName"] == {"zh": "专家", "en": "Expert"}
        assert listed["displayDescription"] == {"zh": "简介", "en": "Desc"}
        assert "display_name" not in listed
        shown = catalog.show_agent_template("named")
        assert shown is not None
        assert shown["displayName"] == {"zh": "专家", "en": "Expert"}
        assert shown["details"] == "Manifest detail"
        assert shown["quickInputs"] == [{"zh": "问我", "en": "Ask me"}]
        assert "quick_inputs" not in shown
        assert shown["tools"] == [
            {
                "id": "DemoTool",
                "displayName": {"zh": "工具", "en": "Tool"},
                "displayDescription": {"zh": "做某事", "en": "Does a thing"},
            }
        ]

    def test_show_plugin_keeps_readme_details(
        self, extension_workspace: Path
    ) -> None:
        pkg = seed_package(
            extension_workspace,
            PLUGIN_PACKAGES,
            "plugin-details",
            extra_manifest={"description": "Manifest detail"},
        )
        (pkg / "README.md").write_text("README detail", encoding="utf-8")
        shown = catalog.show_plugin_package("plugin-details")
        assert shown is not None
        assert shown["details"] == "README detail"

    def test_plugin_list_and_show_inline_manifest_avatar(
        self, extension_workspace: Path
    ) -> None:
        pkg = seed_package(
            extension_workspace,
            PLUGIN_PACKAGES,
            "avatar-plugin",
            extra_manifest={
                "display_name": {"zh": "头像插件", "en": "Avatar Plugin"},
                "avatar": "avatars/avatar.png",
            },
        )
        avatar_dir = pkg / "avatars"
        avatar_dir.mkdir()
        png = bytes.fromhex(
            "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
            "0000000a49444154789c63000100000500010d0a2db40000000049454e44ae426082"
        )
        (avatar_dir / "avatar.png").write_bytes(png)
        listed = next(
            card for card in catalog.list_plugin_packages() if card["id"] == "avatar-plugin"
        )
        assert listed["avatar"].startswith("data:image/png;base64,")
        shown = catalog.show_plugin_package("avatar-plugin")
        assert shown is not None
        assert shown["avatar"] == listed["avatar"]

    def test_plugin_list_empty_avatar_when_manifest_omits_it(
        self, extension_workspace: Path
    ) -> None:
        seed_package(extension_workspace, PLUGIN_PACKAGES, "plain-plugin")
        listed = next(
            card for card in catalog.list_plugin_packages() if card["id"] == "plain-plugin"
        )
        assert listed["avatar"] == ""

    def test_show_plugin_without_readme_keeps_empty_details(
        self, extension_workspace: Path
    ) -> None:
        seed_package(
            extension_workspace,
            PLUGIN_PACKAGES,
            "plugin-without-readme",
            extra_manifest={"description": "Manifest detail"},
        )
        shown = catalog.show_plugin_package("plugin-without-readme")
        assert shown is not None
        assert shown["details"] == ""

    def test_list_resources_filter_and_card_fields(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, extension_workspace: Path
    ) -> None:
        point_resources_shelf(monkeypatch, tmp_path, experts=["preset"], plugins=["preset-pl"])
        seed_package(extension_workspace, AGENT_TEMPLATES, "mine")
        seed_package(extension_workspace, PLUGIN_PACKAGES, "mine-pl")
        experts = _run(catalog.list_agent_templates())
        assert {c["id"] for c in experts} == {"preset", "mine"}
        preset = next(c for c in experts if c["id"] == "preset")
        assert preset["installed"] is False
        assert preset["source"] == "builtin"
        assert "enabled" not in preset
        assert "pending_connectors" not in preset
        assert preset["connection_state"] == "disconnected"
        assert [c["id"] for c in _run(catalog.list_agent_templates({"filter": "builtin"}))] == [
            "preset"
        ]
        assert [c["id"] for c in _run(catalog.list_agent_templates({"filter": "local"}))] == [
            "mine"
        ]
        assert [c["id"] for c in catalog.list_plugin_packages({"filter": "builtin"})] == [
            "preset-pl"
        ]

    def test_agent_template_team_compatibility_is_opt_in(
        self, monkeypatch: pytest.MonkeyPatch, extension_workspace: Path
    ) -> None:
        seed_package(extension_workspace, AGENT_TEMPLATES, "mine")
        calls: list[Path] = []
        monkeypatch.setattr(
            catalog,
            "_agent_template_team_compatibility",
            AsyncMock(side_effect=lambda package_dir: calls.append(package_dir) or {"leader": True, "member": True}),
        )

        default_card = next(
            card for card in _run(catalog.list_agent_templates()) if card["id"] == "mine"
        )
        assert "teamCompatible" not in default_card
        assert calls == []

        group_cards = _run(catalog.list_agent_templates({"include_team_compatibility": True}))
        group_card = next(card for card in group_cards if card["id"] == "mine")
        assert group_card["teamCompatible"] == {"leader": True, "member": True}
        assert len(calls) == 1

    def test_agent_template_team_compatibility_recognizes_bilingual_agent_rules(
        self, extension_workspace: Path
    ) -> None:
        catalog.create_agent_template(
            {
                "id": "bilingual-leader",
                "name": "bilingual-leader",
                "description": "leader rules compatibility",
                "persona": "# bilingual-leader\n",
                "skills": [],
            }
        )
        pkg = catalog.resolve_agent_template_dir("bilingual-leader")
        assert _run(
            catalog._agent_template_team_compatibility(pkg)
        ) == {"leader": True, "member": True}

        (pkg / "AGENT.zh.md").write_text("# leader rules\n", encoding="utf-8")
        assert _run(
            catalog._agent_template_team_compatibility(pkg)
        ) == {"leader": True, "member": False}

    def test_agent_template_team_compatibility_recognizes_cased_agent_rules(
        self, extension_workspace: Path
    ) -> None:
        catalog.create_agent_template(
            {
                "id": "cased-agent-rules",
                "name": "cased-agent-rules",
                "description": "case-insensitive AGENT.*.md",
                "persona": "# cased-agent-rules\n",
                "skills": [],
            }
        )
        pkg = catalog.resolve_agent_template_dir("cased-agent-rules")
        (pkg / "AGENT.ZH.md").write_text("# UPPER zh\n", encoding="utf-8")
        assert _run(
            catalog._agent_template_team_compatibility(pkg)
        ) == {"leader": True, "member": False}
        (pkg / "AGENT.ZH.md").unlink()
        (pkg / "AGENT.En.md").write_text("# Mixed en\n", encoding="utf-8")
        assert _run(
            catalog._agent_template_team_compatibility(pkg)
        ) == {"leader": True, "member": False}

    def test_show_pending_connectors_and_resources_shelf(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, extension_workspace: Path
    ) -> None:
        point_resources_shelf(monkeypatch, tmp_path, experts=["preset"])
        shown_shelf = catalog.show_agent_template("preset")
        assert shown_shelf is not None
        assert shown_shelf["installed"] is False
        assert shown_shelf["source"] == "builtin"
        assert shown_shelf["pending_connectors"] == []

        seed_package(
            extension_workspace,
            AGENT_TEMPLATES,
            "needs-auth",
            installed=True,
            connectors=["feishu", "amap"],
        )
        records = {"feishu": {"state": "connected"}, "amap": {"state": "connecting"}}
        monkeypatch.setattr(catalog, "get_mcp_record", lambda name: records.get(name))
        shown = catalog.show_agent_template("needs-auth")
        listed = _run(catalog.list_agent_templates())
        assert shown is not None
        assert shown["pending_connectors"] == ["amap"]
        assert shown["connection_state"] == "connecting"
        listed_card = next(c for c in listed if c["id"] == "needs-auth")
        assert listed_card["connection_state"] == "connecting"
        assert "pending_connectors" not in listed_card
        assert "enabled" not in shown

    def test_file_read_uninstalled_shelf_and_local(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, extension_workspace: Path
    ) -> None:
        point_resources_shelf(monkeypatch, tmp_path, experts=["preset"])
        shelf_tree = catalog.list_agent_template_files("preset")
        assert any(node["path"] == "manifest.json" for node in shelf_tree)
        shelf_read = catalog.read_agent_template_file("preset", "manifest.json")
        assert shelf_read["path"] == "manifest.json"

        pkg = seed_package(extension_workspace, AGENT_TEMPLATES, "alpha")
        (pkg / "README.md").write_text("body", encoding="utf-8")
        (pkg / "model.json").write_text("{}", encoding="utf-8")
        tree = catalog.list_agent_template_files("alpha")
        paths = {n["path"] for n in tree}
        assert "README.md" in paths
        model = next(node for node in tree if node["path"] == "model.json")
        assert model["previewable"] is True
        read = catalog.read_agent_template_file("alpha", "README.md")
        assert read["content"] == "body"
        with pytest.raises((ValueError, RuntimeError)):
            catalog.read_agent_template_file("alpha", "../secret.txt")
        assert catalog.read_agent_template_file("alpha", "model.json")["content"] == "{}"


class TestUpdateAndDeleteAgentTemplate:
    """Update / delete semantics for user-created (local) expert packages.

    ``update_agent_template`` rewrites a local package in place and preserves
    its marketplace installed/source state. ``delete_agent_template``
    physically removes a local package and its marketplace entry. Both reject
    non-local (hub/builtin) sources to keep hub install state and upgrade
    semantics intact; ``uninstall_agent_template`` is the path for hub/builtin
    packages (it locates via ``_locate_user_package_dir`` and clears the hub
    install state store).
    """

    def _create(self, package_id: str = "mine") -> None:
        catalog.create_agent_template(
            {
                "id": package_id,
                "name": "Old Name",
                "description": "Old description",
                "persona": "Old persona",
                "skills": [],
            }
        )

    def _manifest(self, extension_workspace: Path, package_id: str) -> dict:
        pkg = extension_workspace / "plugins" / AGENT_TEMPLATES / "local" / package_id
        return json.loads((pkg / "manifest.json").read_text(encoding="utf-8"))

    def test_update_rewrites_definition_in_place(
        self, extension_workspace: Path
    ) -> None:
        self._create("mine")
        catalog.update_agent_template(
            {
                "id": "mine",
                "name": "New Name",
                "description": "New description",
                "persona": "New persona",
                "skills": [],
            }
        )
        manifest = self._manifest(extension_workspace, "mine")
        # 包标识保持目录名不变，改名只更新显示名
        assert manifest["name"] == "mine"
        assert manifest["description"] == "New description"
        assert manifest["display_name"] == {"zh": "New Name", "en": "New Name"}
        persona = (
            extension_workspace
            / "plugins"
            / AGENT_TEMPLATES
            / "local"
            / "mine"
            / "persona"
            / "mine.md"
        )
        assert persona.read_text(encoding="utf-8") == "New persona"
        # id / package_type stay stable across an update.
        assert manifest["package_type"] == "agent_template"
        entry = next(e for e in marketplace_entries(AGENT_TEMPLATES) if e["id"] == "mine")
        assert entry["installed"] is False
        assert entry["source"] == "local"

    def test_update_preserves_installed_state(self, extension_workspace: Path) -> None:
        self._create("mine")
        catalog.install_agent_template({"id": "mine"})
        catalog.update_agent_template(
            {
                "id": "mine",
                "name": "Renamed",
                "description": "D2",
                "persona": "P2",
                "skills": [],
            }
        )
        entry = next(e for e in marketplace_entries(AGENT_TEMPLATES) if e["id"] == "mine")
        assert entry["installed"] is True
        assert entry["source"] == "local"

    def test_update_replaces_stale_skills(self, monkeypatch, extension_workspace: Path) -> None:
        skills_root = extension_workspace.parent / "fake-skills"
        (skills_root / "keep").mkdir(parents=True)
        (skills_root / "keep" / "SKILL.md").write_text("keep", encoding="utf-8")
        monkeypatch.setattr(catalog, "get_agent_skills_dir", lambda: skills_root)
        catalog.create_agent_template(
            {
                "id": "mine",
                "name": "N",
                "description": "D",
                "persona": "P",
                "skills": ["keep"],
            }
        )
        # Update drops the skill: the previously copied skills/ tree is removed.
        catalog.update_agent_template(
            {"id": "mine", "name": "N2", "description": "D2", "persona": "P2", "skills": []}
        )
        skills_dir = extension_workspace / "plugins" / AGENT_TEMPLATES / "local" / "mine" / "skills"
        assert not skills_dir.exists()

    def test_update_rejects_missing_package(self, extension_workspace: Path) -> None:
        with pytest.raises(ValueError, match="agent_template not found: ghost"):
            catalog.update_agent_template(
                {"id": "ghost", "name": "N", "description": "D", "persona": "P", "skills": []}
            )

    def test_update_validates_fields(self, extension_workspace: Path) -> None:
        self._create("mine")
        with pytest.raises(ValueError, match="missing or invalid name"):
            catalog.update_agent_template(
                {"id": "mine", "name": "", "description": "D", "persona": "P", "skills": []}
            )

    def test_delete_removes_package_and_marketplace(self, extension_workspace: Path) -> None:
        self._create("mine")
        pkg = extension_workspace / "plugins" / AGENT_TEMPLATES / "local" / "mine"
        assert pkg.is_dir()
        catalog.delete_agent_template({"id": "mine"})
        assert not pkg.exists()
        assert all(e["id"] != "mine" for e in marketplace_entries(AGENT_TEMPLATES))

    def test_delete_rejects_missing_package(self, extension_workspace: Path) -> None:
        with pytest.raises(ValueError, match="agent_template not found: ghost"):
            catalog.delete_agent_template({"id": "ghost"})

    def test_update_rejects_non_local_source(self, extension_workspace: Path) -> None:
        """hub/builtin 包不可编辑：避免覆写 hub 资产或篡改 source。"""
        self._create("mine")
        catalog.upsert_agent_template_marketplace_entry("mine", installed=True, source="hub")
        with pytest.raises(ValueError, match="only local packages can be edited"):
            catalog.update_agent_template(
                {"id": "mine", "name": "N2", "description": "D2", "persona": "P2", "skills": []}
            )
        # source 未被篡改
        entry = next(e for e in marketplace_entries(AGENT_TEMPLATES) if e["id"] == "mine")
        assert entry["source"] == "hub"

    def test_delete_rejects_non_local_source(self, extension_workspace: Path) -> None:
        """hub/builtin 包不可删除：应走 uninstall_agent_template。"""
        self._create("mine")
        catalog.upsert_agent_template_marketplace_entry("mine", installed=True, source="hub")
        with pytest.raises(ValueError, match="only local packages can be deleted"):
            catalog.delete_agent_template({"id": "mine"})
        # 包目录与 marketplace 条目仍保留
        assert (extension_workspace / "plugins" / AGENT_TEMPLATES / "local" / "mine").is_dir()
        assert any(e["id"] == "mine" for e in marketplace_entries(AGENT_TEMPLATES))

    def test_uninstall_removes_definition(self, extension_workspace: Path) -> None:
        """SkillHub uninstall removes the package body and marketplace entry."""
        self._create("mine")
        pkg = extension_workspace / "plugins" / AGENT_TEMPLATES / "local" / "mine"
        catalog.install_agent_template({"id": "mine"})
        catalog.uninstall_agent_template({"id": "mine"})
        assert not pkg.exists()
        assert all(e["id"] != "mine" for e in marketplace_entries(AGENT_TEMPLATES))


@pytest.mark.parametrize("as_archive", [False, True])
@pytest.mark.parametrize("as_mapping", [False, True])
@pytest.mark.parametrize("skill_path", [
    "/tmp/docx-pro",
    r"C:\Users\Administrator\skills\docx-pro",
    r"\\server\share\docx-pro",
    r"C:skills\docx-pro",
    r"\Users\Administrator\skills\docx-pro",
])
def test_import_group_rejects_absolute_skill_paths(
    extension_workspace: Path, tmp_path: Path,
    skill_path: str, as_mapping: bool, as_archive: bool,
) -> None:
    source = _seed_valid_agent_group(
        tmp_path / "source-home" / "agent" / "workspace",
        "invalid-skills", under="local",
    )
    manifest_path = source / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["skills"] = [{"dir": skill_path}] if as_mapping else [skill_path]
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    upload = source
    if as_archive:
        upload = tmp_path / "invalid-skills.zip"
        with zipfile.ZipFile(upload, "w") as archive:
            for path in source.rglob("*"):
                if path.is_file():
                    archive.write(path, Path(source.name) / path.relative_to(source))
    with pytest.raises(ValueError, match="package-relative"):
        catalog.import_agent_group({"path": str(upload)})
    destination = (
        extension_workspace.parent.parent / ".agent_teams"
        / AGENT_GROUPS / "local" / "invalid-skills"
    )
    assert not destination.exists()
    assert not catalog.is_agent_group_installed("invalid-skills")

def test_hub_package_id_resolver_reuses_record_and_skips_claimed_ids(
    extension_workspace: Path,
) -> None:
    """Same asset keeps its id; another asset lands on the next free suffix."""
    from jiuwenswarm.server.runtime.marketplace.hub_install_state import (
        HubInstallRecord,
    )

    local_root = catalog.get_local_root(AGENT_TEMPLATES)
    (local_root / "sales-expert").mkdir(parents=True)
    (local_root / "sales-expert-2").mkdir(parents=True)
    catalog.hub_install_state_store(AGENT_TEMPLATES).upsert(
        HubInstallRecord(
            asset_id="asset-alpha",
            package_id="sales-expert-2",
            kind="agent_template",
            version="1.0.0",
            checksum_sha256="a" * 64,
            installed_at="2026-10-01T00:00:00Z",
        )
    )
    resolver = catalog._hub_package_id_resolver(AGENT_TEMPLATES)

    assert resolver("sales-expert", "asset-alpha") == "sales-expert-2"
    assert resolver("sales-expert", "asset-beta") == "sales-expert-3"
    assert resolver("brand-new", "asset-gamma") == "brand-new"


def _write_identity_manifest(
    package_root: Path, package_type: str, identity: str | None
) -> dict:
    """Write a minimal manifest and return the payload stored on disk."""
    identity_key = "id" if package_type == "plugin" else "name"
    manifest: dict = {
        "package_type": package_type,
        "display_name": {"zh": "商业策划专家团", "en": "Business Planning Team"},
    }
    if identity is not None:
        manifest[identity_key] = identity
    (package_root / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False), encoding="utf-8"
    )
    return manifest


@pytest.mark.parametrize(
    ("package_type", "identity_key"),
    (("agent_template", "name"), ("agent_group", "name"), ("plugin", "id")),
)
def test_rename_hub_package_identity_rewrites_only_the_alias(
    tmp_path: Path, package_type: str, identity_key: str
) -> None:
    """An alias moves the identity; unrelated or missing ids stay for validation."""
    aliased = tmp_path / "aliased"
    aliased.mkdir()
    _write_identity_manifest(aliased, package_type, "hub-id")

    catalog._rename_hub_package_identity(aliased, "hub-id-2", package_type)

    manifest = json.loads((aliased / "manifest.json").read_text(encoding="utf-8"))
    assert manifest[identity_key] == "hub-id-2"
    assert manifest["display_name"] == {
        "zh": "商业策划专家团",
        "en": "Business Planning Team",
    }

    for index, identity in enumerate(("different-expert", None)):
        untouched = tmp_path / f"untouched-{index}"
        untouched.mkdir()
        original = _write_identity_manifest(untouched, package_type, identity)

        catalog._rename_hub_package_identity(untouched, "hub-id-2", package_type)

        assert (
            json.loads((untouched / "manifest.json").read_text(encoding="utf-8"))
            == original
        )


class _SameNamedHubPort:
    """Serve several Hub assets that all carry the same package name."""

    VERSIONS = {"asset-1.2.0": "1.2.0", "asset-1.3.0": "1.3.0"}

    def __init__(self, package_name: str, display_name: str) -> None:
        self.package_name = package_name
        self.display_name = display_name

    async def query_asset(self, request):
        return HubAssetDetail(
            kind=request.kind,
            asset_id=request.asset_id,
            version=self.VERSIONS[request.asset_id],
            display_name=self.display_name,
            short_description=self.display_name,
            detail_description=self.display_name,
            icon_uri="",
            tags=(),
            package_name=self.package_name,
        )

    async def resolve_download(self, request):
        return HubResolvedDownload(
            kind=request.kind,
            asset_id=request.asset_id,
            version=request.version,
            download_url="https://example.test/package.zip",
            checksum_sha256="a" * 64,
            package_name=self.package_name,
        )


class _SameNamedDownloader:
    """Extract one Hub package; expert teams reuse a seeded real package tree."""

    def __init__(
        self, kind: str, package_name: str, display_name: str, archive: Path | None
    ) -> None:
        self.kind = kind
        self.package_name = package_name
        self.display_name = display_name
        self.archive = archive
        self.calls = 0

    def _manifest(self) -> dict:
        if self.kind == AGENT_TEMPLATES:
            return {
                "package_type": "agent_template",
                "name": self.package_name,
                "description": self.display_name,
                "display_name": {"zh": self.display_name, "en": self.display_name},
            }
        return {
            "package_type": "plugin",
            "id": self.package_name,
            "name": self.display_name,
            "display_name": {"zh": self.display_name, "en": self.display_name},
        }

    async def download_and_extract(self, artifact, destination: Path) -> None:
        self.calls += 1
        if self.archive is not None:
            shutil.copytree(self.archive, destination / artifact.package_name)
            return
        package = destination / artifact.package_name
        package.mkdir(parents=True)
        (package / "manifest.json").write_text(
            json.dumps(self._manifest(), ensure_ascii=False), encoding="utf-8"
        )


def _stub_openjiuwen_group_loader(monkeypatch: pytest.MonkeyPatch) -> None:
    """The loader lives in-tree here; the local openjiuwen checkout may be incomplete."""
    group_module = types.ModuleType("jiuwenswarm.agents.swarm.agent_group")
    group_module.load_agent_group_package = lambda _path: {}
    monkeypatch.setitem(
        sys.modules, "jiuwenswarm.agents.swarm.agent_group", group_module
    )


def _stub_openjiuwen_harness_resources(monkeypatch: pytest.MonkeyPatch) -> None:
    """Same for harness.resources: this test only checks the install layout."""
    resources_module = types.ModuleType("openjiuwen.harness.resources")
    resources_module.AgentTemplateCard = type("AgentTemplateCard", (), {})
    resources_module.AgentTemplateSpec = type("AgentTemplateSpec", (), {})
    resources_module.RuntimeSpec = type("RuntimeSpec", (), {})
    monkeypatch.setitem(sys.modules, "openjiuwen.harness.resources", resources_module)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kind", "package_name", "display_name"),
    (
        (AGENT_TEMPLATES, "sales-expert", "销售专家"),
        (PLUGIN_PACKAGES, "report-tool", "报表工具"),
        (AGENT_GROUPS, "business-planning", "商业策划专家团"),
    ),
)
async def test_hub_packages_sharing_a_package_name_install_as_siblings(
    extension_workspace: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
    package_name: str,
    display_name: str,
) -> None:
    """Hub keys assets by asset_id, so same-named packages must coexist locally."""
    archive: Path | None = None
    if kind == AGENT_GROUPS:
        _stub_openjiuwen_group_loader(monkeypatch)
        source = _seed_valid_agent_group(extension_workspace, package_name, under="local")
        manifest_path = source / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["display_name"] = {"zh": display_name, "en": display_name}
        manifest_path.write_text(
            json.dumps(manifest, ensure_ascii=False), encoding="utf-8"
        )
        archive = tmp_path / "archive-source"
        shutil.move(str(source), str(archive))
    elif kind == AGENT_TEMPLATES:
        _stub_openjiuwen_harness_resources(monkeypatch)

    port = _SameNamedHubPort(package_name, display_name)
    downloader = _SameNamedDownloader(kind, package_name, display_name, archive)

    async def install(asset_id: str) -> None:
        if kind == AGENT_GROUPS:
            await catalog.install_agent_group_with_hub(
                {"id": asset_id}, hub_port=port, downloader=downloader
            )
            return
        ok, payload = await catalog.install_equipment_from_hub_gated(
            kind, {"id": asset_id}, hub_port=port, downloader=downloader
        )
        assert ok, payload

    # Install both assets, then reinstall the second one to prove idempotence.
    for asset_id in ("asset-1.2.0", "asset-1.3.0", "asset-1.3.0"):
        await install(asset_id)

    local_root = catalog.get_local_root(kind)
    assert (local_root / package_name).is_dir()
    assert (local_root / f"{package_name}-2").is_dir()
    assert not (local_root / f"{package_name}-3").exists()
    assert downloader.calls == 2

    store = catalog.hub_install_state_store(kind)
    assert store.get("asset-1.2.0").package_id == package_name
    assert store.get("asset-1.3.0").package_id == f"{package_name}-2"

    identity_key = "id" if kind == PLUGIN_PACKAGES else "name"
    second_manifest = json.loads(
        (local_root / f"{package_name}-2" / "manifest.json").read_text(encoding="utf-8")
    )
    assert second_manifest[identity_key] == f"{package_name}-2"
    assert second_manifest["display_name"]["zh"] == display_name

    if kind == AGENT_GROUPS:
        assert catalog.is_agent_group_installed(f"{package_name}-2")
        catalog.uninstall_agent_group({"id": "asset-1.3.0"})
        assert not (local_root / f"{package_name}-2").exists()
        assert (local_root / package_name).is_dir()
