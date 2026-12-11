# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""plugin_packages.update / bulk uninstall contract."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from jiuwenswarm.server.runtime import extension_package_manager as catalog


def _plugin_manifest(**extra) -> dict:
    return {"package_type": "plugin", "display_name": "N", **extra}


def test_update_plugin_package_rewrites_mcps_and_touches_update_time(
    extension_workspace: Path,
) -> None:
    catalog.create_plugin_package(
        {"id": "mine", "name": "N", "description": "D", "skills": [], "mcps": ["amap"]}
    )
    pkg = extension_workspace / "plugins" / "plugin_packages" / "local" / "mine"

    result = catalog.update_plugin_package({"id": "mine", "mcps": []})

    assert result["type"] == "updated"
    assert result["item"]["id"] == "mine"
    assert isinstance(result["item"]["update_time"], int)
    manifest = json.loads((pkg / "manifest.json").read_text(encoding="utf-8"))
    assert "mcps" not in manifest


def test_update_plugin_package_edits_name_with_skills_staging_absent(
    extension_workspace: Path,
) -> None:
    catalog.create_plugin_package(
        {"id": "mine", "name": "Old", "description": "Old D", "skills": [], "mcps": []}
    )
    pkg = extension_workspace / "plugins" / "plugin_packages" / "local" / "mine"

    result = catalog.update_plugin_package(
        {"id": "mine", "name": "New", "description": "New D", "skills": []}
    )

    assert result["item"]["id"] == "mine"
    manifest = json.loads((pkg / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["display_name"] == {"zh": "New", "en": "New"}
    assert manifest["description"] == "New D"
    assert not (pkg / ".skills.update").exists()
    assert not (pkg / ".skills.previous").exists()


def test_update_plugin_package_rejects_non_local_package(
    extension_workspace: Path,
) -> None:
    pkg = extension_workspace / "plugins" / "plugin_packages" / "built_in" / "shelf"
    pkg.mkdir(parents=True)
    (pkg / "manifest.json").write_text(json.dumps(_plugin_manifest()), encoding="utf-8")

    with pytest.raises(catalog.PluginNotEditableError):
        catalog.update_plugin_package({"id": "shelf", "mcps": []})


def test_update_validates_mcps_before_touching_skills(
    extension_workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    catalog.create_plugin_package(
        {"id": "mine", "name": "N", "description": "D", "skills": [], "mcps": []}
    )
    pkg = extension_workspace / "plugins" / "plugin_packages" / "local" / "mine"
    before = (pkg / "manifest.json").read_text(encoding="utf-8")
    replaced: list[list[str]] = []
    monkeypatch.setattr(
        catalog,
        "_replace_plugin_skills",
        lambda _pkg_dir, names: replaced.append(list(names)),
    )

    with pytest.raises(ValueError, match="connector is not installed"):
        catalog.update_plugin_package(
            {"id": "mine", "skills": ["demo"], "mcps": ["missing"]}
        )

    assert replaced == []
    assert (pkg / "manifest.json").read_text(encoding="utf-8") == before


def test_update_rolls_back_manifest_when_skills_fail(
    extension_workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    catalog.create_plugin_package(
        {"id": "mine", "name": "Old", "description": "Old D", "skills": [], "mcps": []}
    )
    pkg = extension_workspace / "plugins" / "plugin_packages" / "local" / "mine"
    before = json.loads((pkg / "manifest.json").read_text(encoding="utf-8"))
    monkeypatch.setattr(
        catalog,
        "_replace_plugin_skills",
        lambda *_args: (_ for _ in ()).throw(ValueError("skills failed")),
    )

    with pytest.raises(ValueError, match="skills failed"):
        catalog.update_plugin_package({"id": "mine", "name": "New", "skills": []})

    assert json.loads((pkg / "manifest.json").read_text(encoding="utf-8")) == before


def test_update_plugin_package_updates_identity_and_keeps_package_mcps(
    extension_workspace: Path,
) -> None:
    catalog.create_plugin_package(
        {"id": "mine", "name": "Old", "description": "Old D", "skills": [], "mcps": []}
    )
    local = extension_workspace / "plugins" / "plugin_packages" / "local"
    pkg = local / "mine"
    manifest = json.loads((pkg / "manifest.json").read_text(encoding="utf-8"))
    manifest["mcps"] = [{"file": "mcp.json"}]
    (pkg / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    result = catalog.update_plugin_package(
        {
            "id": "mine",
            "new_id": "renamed",
            "name": "New name",
            "description": "New description",
            "skills": [],
            "mcps": [],
        }
    )

    assert result["item"]["id"] == "renamed"
    assert result["item"]["previous_id"] == "mine"
    assert not pkg.exists()
    renamed = local / "renamed"
    updated = json.loads((renamed / "manifest.json").read_text(encoding="utf-8"))
    assert updated["id"] == "renamed"
    assert updated["name"] == "New name"
    assert updated["display_name"] == {"zh": "New name", "en": "New name"}
    assert updated["description"] == "New description"
    assert updated["mcps"] == [{"file": "mcp.json"}]
    ids = [entry["id"] for entry in catalog.read_plugin_marketplace_entries()]
    assert "mine" not in ids
    assert "renamed" in ids


def test_update_plugin_package_rejects_existing_new_id(extension_workspace: Path) -> None:
    catalog.create_plugin_package(
        {"id": "mine", "name": "Mine", "description": "D", "skills": [], "mcps": []}
    )
    catalog.create_plugin_package(
        {"id": "other", "name": "Other", "description": "D", "skills": [], "mcps": []}
    )

    with pytest.raises(ValueError, match="already exists"):
        catalog.update_plugin_package({"id": "mine", "new_id": "other", "mcps": []})


def test_bulk_uninstall_reports_each_item(
    extension_workspace: Path,
) -> None:
    catalog.create_plugin_package(
        {"id": "mine", "name": "N", "description": "D", "skills": [], "mcps": []}
    )
    shelf = extension_workspace / "plugins" / "plugin_packages" / "built_in" / "shelf"
    shelf.mkdir(parents=True)
    (shelf / "manifest.json").write_text(json.dumps(_plugin_manifest()), encoding="utf-8")

    payload = catalog.uninstall_plugin_packages_bulk({"ids": ["mine", "shelf"]})

    by_id = {item["id"]: item for item in payload["results"]}
    assert by_id["mine"]["ok"] is True
    assert by_id["mine"]["source"] == "local"
    assert by_id["shelf"]["ok"] is True
    assert by_id["shelf"]["source"] == "builtin"
    assert not (extension_workspace / "plugins" / "plugin_packages" / "local" / "mine").exists()
    assert not shelf.exists()


def test_update_plugin_package_rejects_drive_relative_new_id(
    extension_workspace: Path,
) -> None:
    catalog.create_plugin_package(
        {"id": "mine", "name": "N", "description": "D", "skills": [], "mcps": []}
    )
    root = extension_workspace / "plugins" / "plugin_packages" / "local"

    with pytest.raises(ValueError, match="drive"):
        catalog.update_plugin_package({"id": "mine", "new_id": "C:escaped", "mcps": []})

    assert (root / "mine").is_dir()


def test_update_plugin_package_keeps_files_when_the_ledger_write_fails(
    extension_workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    catalog.create_plugin_package(
        {"id": "mine", "name": "N", "description": "D", "skills": [], "mcps": []}
    )
    root = extension_workspace / "plugins" / "plugin_packages" / "local"

    def fail_rename(*_args, **_kwargs):
        raise OSError("ledger unavailable")

    monkeypatch.setattr(catalog, "_rename_marketplace_entry", fail_rename)

    with pytest.raises(OSError, match="ledger unavailable"):
        catalog.update_plugin_package({"id": "mine", "new_id": "renamed", "mcps": []})

    assert (root / "mine").is_dir()
    assert not (root / "renamed").exists()


def _seed_connector(name: str, state: str) -> None:
    from jiuwenswarm.server.runtime.mcp.state_store import upsert_mcp_record

    upsert_mcp_record(name, {"transport": "stdio", "command": "echo"}, state=state)


def test_update_waits_for_an_added_connectors_authentication(
    extension_workspace: Path,
) -> None:
    catalog.create_plugin_package(
        {"id": "mine", "name": "N", "description": "D", "skills": [], "mcps": []}
    )
    pkg = extension_workspace / "plugins" / "plugin_packages" / "local" / "mine"
    before = (pkg / "manifest.json").read_text(encoding="utf-8")
    _seed_connector("amap", "disconnected")

    with pytest.raises(catalog.PluginConnectorNotReadyError) as excinfo:
        catalog.update_plugin_package({"id": "mine", "mcps": ["amap"]})

    assert excinfo.value.pending_connectors == ["amap"]
    # Nothing is written until the connector is connected.
    assert (pkg / "manifest.json").read_text(encoding="utf-8") == before


def test_update_saves_an_added_connector_once_connected(
    extension_workspace: Path,
) -> None:
    catalog.create_plugin_package(
        {"id": "mine", "name": "N", "description": "D", "skills": [], "mcps": []}
    )
    pkg = extension_workspace / "plugins" / "plugin_packages" / "local" / "mine"
    _seed_connector("amap", "connected")

    result = catalog.update_plugin_package({"id": "mine", "mcps": ["amap"]})

    assert result["type"] == "updated"
    manifest = json.loads((pkg / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["mcps"] == [{"connector": "amap"}]


def test_update_keeps_an_offline_binding_editable(
    extension_workspace: Path,
) -> None:
    catalog.create_plugin_package(
        {"id": "mine", "name": "N", "description": "D", "skills": [], "mcps": ["amap"]}
    )
    pkg = extension_workspace / "plugins" / "plugin_packages" / "local" / "mine"
    _seed_connector("amap", "disconnected")

    result = catalog.update_plugin_package(
        {"id": "mine", "name": "New", "mcps": ["amap"]}
    )

    assert result["item"]["id"] == "mine"
    manifest = json.loads((pkg / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["mcps"] == [{"connector": "amap"}]
    assert manifest["display_name"] == {"zh": "New", "en": "New"}


def test_update_removing_a_connector_only_drops_the_reference(
    extension_workspace: Path,
) -> None:
    catalog.create_plugin_package(
        {"id": "mine", "name": "N", "description": "D", "skills": [], "mcps": ["amap"]}
    )
    pkg = extension_workspace / "plugins" / "plugin_packages" / "local" / "mine"
    _seed_connector("amap", "connected")
    from jiuwenswarm.server.runtime.mcp import state_store

    record_before = state_store.get_mcp_record("amap")

    result = catalog.update_plugin_package({"id": "mine", "mcps": []})

    assert result["type"] == "updated"
    manifest = json.loads((pkg / "manifest.json").read_text(encoding="utf-8"))
    assert "mcps" not in manifest
    # The connector and its credentials stay managed from the connector page.
    assert state_store.get_mcp_record("amap") == record_before
