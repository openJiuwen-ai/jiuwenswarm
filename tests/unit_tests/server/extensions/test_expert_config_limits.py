# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Exercise expert limits through the package write boundaries."""

import json
import shutil
from pathlib import Path

import pytest

from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.server.runtime import extension_package_manager as catalog
from jiuwenswarm.server.runtime.agent_adapter.management_requests import ManagementRequests
from jiuwenswarm.server.runtime.assets.adapters import agent
from jiuwenswarm.server.runtime.assets.errors import AssetError, AssetErrorCode


def _expert(name: str) -> dict:
    return {"id": name, "name": name, "description": "D", "persona": "P", "skills": []}


def _group() -> dict:
    return {**_expert("team"), "leaderId": "lead", "memberIds": ["mate"]}


def _skills(count: int) -> list[str]:
    return [f"skill-{i}" for i in range(count)]


def _seed_skills(count: int) -> None:
    for name in _skills(count):
        directory = catalog.get_agent_skills_dir() / name
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "SKILL.md").write_text(
            f"---\nname: {name}\ndescription: Test\n---\nContent", encoding="utf-8",
        )


def test_expert_accepts_inclusive_limits(extension_workspace: Path) -> None:
    _seed_skills(50)
    params = {
        "id": "edge",
        "name": "😀" * 25,
        "description": "a" * 2000,
        "persona": "中" * 10922 + "ab",
        "skills": _skills(50),
        "mcps": _skills(20) + ["skill-0"],
    }
    catalog.create_agent_template(params)
    root = catalog.get_local_root("agent_templates") / "edge"
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    assert len(manifest["skills"]) == 50
    assert len(manifest["mcps"]) == 20
    assert (root / "persona/edge.md").read_text(encoding="utf-8") == params["persona"]


@pytest.mark.parametrize(("field", "value"), [
    ("name", "a" * 51), ("description", "a" * 2001), ("persona", "中" * 10923),
    ("skills", _skills(51)), ("mcps", _skills(21)),
], ids=["name", "description", "persona", "skills", "mcps"])
def test_reject_before_create_or_edit(extension_workspace: Path, field: str, value: object) -> None:
    params = _expert("sample")
    invalid = {**params, field: value}
    root = catalog.get_local_root("agent_templates") / "sample"
    with pytest.raises(catalog.ExpertConfigLimitError) as error:
        catalog.create_agent_template(invalid)
    assert error.value.detail_key == f"agentManagement.limits.{field}"
    assert not root.exists()
    catalog.create_agent_template(params)
    before = (root / "manifest.json").read_bytes()
    with pytest.raises(catalog.ExpertConfigLimitError):
        catalog.update_agent_template(invalid)
    assert (root / "manifest.json").read_bytes() == before
    assert (root / "persona/sample.md").read_text(encoding="utf-8") == "P"


def test_group_counts_leader_and_checks_instruction_before_copy(extension_workspace: Path) -> None:
    params = {**_group(), "memberIds": _skills(19), "persona": "a" * 32768}
    for key in ["lead", *params["memberIds"]]:
        catalog.create_agent_template(_expert(key))
    for changes, field in [({"memberIds": _skills(20)}, "members"), ({"persona": "a" * 32769}, "instruction")]:
        with pytest.raises(catalog.ExpertConfigLimitError) as error:
            catalog.create_agent_group({**params, **changes})
        assert error.value.detail_key.endswith(field)
        assert not (catalog.get_local_root("agent_groups") / "team").exists()
    assert catalog.create_agent_group(params) == {"id": "team"}


def test_group_counts_shared_and_personal_skills(extension_workspace: Path) -> None:
    _seed_skills(51)
    catalog.create_agent_template(_expert("lead"))
    catalog.create_agent_template({**_expert("mate"), "skills": ["skill-50"]})
    with pytest.raises(catalog.ExpertConfigLimitError, match="skills"):
        catalog.create_agent_group({**_group(), "skills": _skills(50)})
    assert not (catalog.get_local_root("agent_groups") / "team").exists()
    assert catalog.create_agent_group({**_group(), "skills": _skills(49)}) == {"id": "team"}


def test_import_checks_all_persona_files_and_reports_limit(extension_workspace: Path, tmp_path: Path) -> None:
    source = tmp_path / "outside" / "big"
    persona = source / "persona"
    persona.mkdir(parents=True)
    manifest = {"package_type": "agent_template", "name": "big", "persona": {"dir": "./persona"}}
    (source / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    (source / "README.md").write_text("test", encoding="utf-8")
    (persona / "a.md").write_text("a" * 16384, encoding="utf-8")
    (persona / "b.md").write_text("b" * 16384, encoding="utf-8")
    archive = shutil.make_archive(str(tmp_path / "big"), "zip", source.parent)
    with pytest.raises(catalog.ExpertConfigLimitError, match="persona"):
        catalog.import_agent_template({"path": archive})
    with pytest.raises(AssetError) as error:
        agent.AgentTemplateAdapter.import_package(source)
    assert error.value.code == AssetErrorCode.INVALID_PACKAGE
    assert error.value.details == {"detail_key": "agentManagement.limits.persona", "detail_params": {"limit": 32768}}
    assert not (catalog.get_local_root("agent_templates") / "big").exists()


def test_group_import_checks_nested_persona_and_translated_fields(extension_workspace: Path, tmp_path: Path) -> None:
    for name in ("lead", "mate"):
        catalog.create_agent_template(_expert(name))
    catalog.create_agent_group(_group())
    root = catalog.get_local_root("agent_groups")
    source = tmp_path / "incoming"
    shutil.copytree(root / "team", source)
    path = source / "manifest.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    manifest.update(name="incoming", display_name={"zh": "new", "en": "new"})
    for changes, field in [
        ({"agents": ["leader", *_skills(20)]}, "members"),
        ({"instruction": {"zh": "ok", "en": "a" * 32769}}, "instruction"),
        ({"display_description": {"zh": "a" * 2001}}, "description"),
    ]:
        path.write_text(json.dumps({**manifest, **changes}), encoding="utf-8")
        with pytest.raises(catalog.ExpertConfigLimitError, match=field):
            catalog.import_agent_group_definition({"path": str(source)})
    path.write_text(json.dumps(manifest), encoding="utf-8")
    (source / "agents/mate/persona/mate.md").write_text("a" * 32769, encoding="utf-8")
    with pytest.raises(catalog.ExpertConfigLimitError, match="persona"):
        catalog.import_agent_group_definition({"path": str(source)})
    assert not (root / "incoming").exists()



@pytest.mark.asyncio
@pytest.mark.parametrize(("method", "params", "field", "limit"), [
    (ReqMethod.AGENT_TEMPLATES_CREATE, {**_expert("item"), "skills": _skills(100)}, "skills", 50),
    (ReqMethod.AGENT_TEMPLATES_UPDATE, {**_expert("item"), "persona": "x" * 50000}, "persona", 32768),
    (ReqMethod.AGENT_GROUPS_CREATE, {**_group(), "memberIds": _skills(50)}, "members", 20),
], ids=["create", "update", "group"])
async def test_direct_rpc_rejects_oversize(
    extension_workspace: Path, method: ReqMethod, params: dict, field: str, limit: int,
) -> None:
    request = AgentRequest(request_id="limits", channel_id="web", req_method=method, params=params)
    response = await ManagementRequests(None)._handle_package_catalog_request(request)
    assert response is not None and not response.ok
    assert response.payload["code"] == "EXPERT_CONFIG_LIMIT_EXCEEDED"
    assert response.payload["detail_key"] == f"agentManagement.limits.{field}"
    assert response.payload["detail_params"] == {"limit": limit}


def test_plugin_does_not_inherit_expert_limits(extension_workspace: Path) -> None:
    catalog.create_plugin_package({
        "id": "plugin-test", "name": "plugin", "description": "D", "skills": [], "mcps": _skills(21),
    })
    root = catalog.get_local_root("plugin_packages") / "plugin-test"
    assert len(json.loads((root / "manifest.json").read_text(encoding="utf-8"))["mcps"]) == 21
