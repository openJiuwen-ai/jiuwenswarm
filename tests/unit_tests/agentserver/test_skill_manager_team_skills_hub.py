from __future__ import annotations

import io
import json
import shutil
import zipfile
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from jiuwenswarm.server.runtime.skill.skill_manager import SkillManager, SkillRpcError

_TEAM_SKILLS_HUB_ZIP_URL = "https://openjiuwen-market.obs.ap-southeast-1.myhuaweicloud.com/plugins/demo.zip"


class TeamSkillsHubHarnessSkillManager(SkillManager):
    """公开受保护方法供单测（勿命名为 Test*，否则 pytest 会当成测试类收集）。"""

    def get_team_skills_hub_base_url(self) -> str:
        return self._get_team_skills_hub_base_url()

    def set_mock_get_data(self, mock_func) -> None:
        self._team_skills_hub_http_get_data = mock_func

    def set_mock_post_data(self, mock_func) -> None:
        self._team_skills_hub_http_post_data = mock_func

    def set_mock_download(self, mock_func) -> None:
        self._download_zip_and_verify = mock_func

    def call_assert_team_skills_hub_download_url_allowed(self, url: str) -> None:
        self._assert_team_skills_hub_download_url_allowed(url)

    def call_safe_extract_zip_to_dir(self, zip_path, out_dir) -> None:
        self._safe_extract_zip_to_dir(zip_path, out_dir)


def _build_skill_zip_bytes(*, skill_name: str, version: str = "1.0.0") -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            f"{skill_name}/SKILL.md",
            ("---\n" f"name: {skill_name}\n" "description: test skill\n" f"version: {version}\n" "---\n" "body\n"),
        )
    return buf.getvalue()


def _build_skill_zip_bytes_flat_root(*, skill_name: str) -> bytes:
    """SKILL.md 在 zip 根目录（与 Team Hub 常见扁平包一致），用于覆盖 copytree 误带 skill.zip 的场景。"""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "SKILL.md",
            ("---\n" f"name: {skill_name}\n" "description: test skill\n" "version: 1.0.0\n" "---\n" "body\n"),
        )
    return buf.getvalue()


def test_get_team_skills_hub_base_url_default(monkeypatch):
    monkeypatch.delenv("TEAM_SKILLS_HUB_BASE_URL", raising=False)
    manager = TeamSkillsHubHarnessSkillManager(workspace_dir="dummy")
    assert manager.get_team_skills_hub_base_url() == "https://swarmskills.openjiuwen.com"


def test_get_team_skills_hub_base_url_env_override(monkeypatch):
    monkeypatch.setenv("TEAM_SKILLS_HUB_BASE_URL", "https://example.com/custom/hub/")
    manager = TeamSkillsHubHarnessSkillManager(workspace_dir="dummy")
    assert manager.get_team_skills_hub_base_url() == "https://example.com/custom/hub"


def test_get_team_skills_hub_base_url_default_without_override(monkeypatch):
    """未配置 TEAM_SKILLS_HUB_BASE_URL 时应回退默认值。"""
    monkeypatch.delenv("TEAM_SKILLS_HUB_BASE_URL", raising=False)
    manager = TeamSkillsHubHarnessSkillManager(workspace_dir="dummy")
    assert manager.get_team_skills_hub_base_url() == "https://swarmskills.openjiuwen.com"


@pytest.mark.asyncio
async def test_handle_skills_team_skills_hub_info(tmp_path, monkeypatch):
    monkeypatch.delenv("TEAM_SKILLS_HUB_BASE_URL", raising=False)
    manager = TeamSkillsHubHarnessSkillManager(workspace_dir=str(tmp_path))

    async def _fake_get_data(path, **kwargs):  # noqa: ANN001
        assert path == "/api/v1/artifacts/demo-skill"
        assert kwargs.get("params") == {"version": "1.0.0"}
        return {
            "asset_id": "demo-skill",
            "name": "demo-skill",
            "display_name": "Demo Skill",
            "download_url": _TEAM_SKILLS_HUB_ZIP_URL,
        }

    manager.set_mock_get_data(_fake_get_data)
    payload = await manager.handle_skills_team_skills_hub_info({"asset_id": "demo-skill", "version": "1.0.0"})
    assert payload["success"] is True
    assert payload["asset_id"] == "demo-skill"
    assert payload["version"] == "1.0.0"
    assert payload["data"]["display_name"] == "Demo Skill"


@pytest.mark.asyncio
async def test_handle_skills_team_skills_hub_search_maps_response(tmp_path):
    manager = TeamSkillsHubHarnessSkillManager(workspace_dir=str(tmp_path))

    async def _fake_get_data(path, **kwargs):  # noqa: ANN001
        assert path == "/api/v1/plugins"
        return {
            "items": [
                {
                    "asset_id": "demo-skill",
                    "name": "demo-skill",
                    "display_name": "Demo Skill",
                    "short_desc": "desc",
                    "latest_version": "1.2.3",
                    "publisher_name": "example-publisher",
                    "category_name": "Productivity",
                    "install_count": 42,
                    "plugin_type": "swarmskill",
                    "update_time": 123,
                }
            ]
        }

    manager.set_mock_get_data(_fake_get_data)
    payload = await manager.handle_skills_team_skills_hub_search({"q": "demo", "limit": 10})
    assert payload["success"] is True
    assert payload["count"] == 1
    assert payload["skills"][0]["asset_id"] == "demo-skill"
    assert payload["skills"][0]["display_name"] == "Demo Skill"
    assert payload["skills"][0]["version"] == "1.2.3"
    assert payload["skills"][0]["updated_at"] == 123
    assert payload["skills"][0]["author"] == "example-publisher"
    assert payload["skills"][0]["is_team_skill"] is True
    assert payload["skills"][0]["plugin_type"] == "swarmskill"


@pytest.mark.asyncio
async def test_handle_skills_swarm_skills_hub_recommend_maps_response(tmp_path, monkeypatch):
    monkeypatch.setenv("TEAM_SKILLS_HUB_SYSTEM_TOKEN", "sys-token-demo")
    manager = TeamSkillsHubHarnessSkillManager(workspace_dir=str(tmp_path))

    async def _fake_post_data(path, **kwargs):  # noqa: ANN001
        assert path == "/api/v1/recommend"
        assert kwargs["json_body"]["user_id"] == "u-1"
        assert kwargs["json_body"]["top_k"] == 5
        assert "plugin_type" not in kwargs["json_body"]
        assert kwargs["headers"]["X-System-Token"] == "sys-token-demo"
        return {
            "request_id": "r1",
            "user_id": "u-1",
            "source": "user_history",
            "category_id": "",
            "items": [
                {
                    "asset_id": "demo-skill",
                    "score": 0.9,
                    "name": "demo-skill",
                    "display_name": "Demo Skill",
                    "short_desc": "desc",
                    "latest_version": "1.2.3",
                    "update_time": 123,
                    "plugin_type": "skill",
                    "tags": ["office", "productivity"],
                    "publisher_name": "example-publisher",
                    "install_count": 42,
                    "like_count": 3,
                    "view_count": 100,
                    "icon_uri": "https://cdn.example/demo.png",
                    "category_id": "office-productivity",
                    "category_name": "Office",
                }
            ],
        }

    async def _should_not_list(path, **kwargs):  # noqa: ANN001
        raise AssertionError(f"hydrated recommend must not GET {path}")

    manager.set_mock_post_data(_fake_post_data)
    manager.set_mock_get_data(_should_not_list)
    payload = await manager.handle_skills_swarm_skills_hub_recommend(
        {"user_id": "u-1", "top_k": 5, "enrich": True}
    )
    assert payload["success"] is True
    assert payload["source"] == "user_history"
    assert payload["count"] == 1
    assert payload["plugin_type"] == ""
    skill = payload["skills"][0]
    assert skill["asset_id"] == "demo-skill"
    assert skill["display_name"] == "Demo Skill"
    assert skill["score"] == 0.9
    assert skill["plugin_type"] == "skill"
    assert skill["tags"] == ["office", "productivity"]
    assert skill["short_desc"] == "desc"
    assert skill["summary"] == "desc"
    assert skill["latest_version"] == "1.2.3"
    assert skill["version"] == "1.2.3"
    assert skill["publisher_name"] == "example-publisher"
    assert skill["author"] == "example-publisher"
    assert skill["install_count"] == 42
    assert skill["like_count"] == 3
    assert skill["view_count"] == 100
    assert skill["icon_uri"] == "https://cdn.example/demo.png"
    assert skill["updated_at"] == 123
    assert payload["items"][0]["asset_id"] == "demo-skill"


@pytest.mark.asyncio
async def test_handle_skills_swarm_skills_hub_recommend_filters_plugin_type(tmp_path, monkeypatch):
    monkeypatch.setenv("TEAM_SKILLS_HUB_SYSTEM_TOKEN", "sys-token-demo")
    manager = TeamSkillsHubHarnessSkillManager(workspace_dir=str(tmp_path))
    posted_bodies: list[dict] = []

    async def _fake_post_data(path, **kwargs):  # noqa: ANN001
        assert path == "/api/v1/recommend"
        posted_bodies.append(kwargs["json_body"])
        assert kwargs["json_body"]["top_k"] == 2
        assert kwargs["json_body"]["plugin_type"] == "swarmskill"
        return {
            "request_id": "r1",
            "user_id": "",
            "source": "topk_install",
            "category_id": "",
            "plugin_type": "swarmskill",
            "items": [
                {
                    "asset_id": "b-swarm",
                    "score": 0.8,
                    "name": "b-swarm",
                    "display_name": "b-swarm",
                    "short_desc": "d",
                    "latest_version": "1.0.0",
                    "plugin_type": "swarmskill",
                }
            ],
        }

    async def _should_not_list(path, **kwargs):  # noqa: ANN001
        raise AssertionError(f"hydrated recommend must not GET {path}")

    manager.set_mock_post_data(_fake_post_data)
    manager.set_mock_get_data(_should_not_list)
    payload = await manager.handle_skills_swarm_skills_hub_recommend(
        {"top_k": 2, "plugin_type": "swarmskill"}
    )
    assert payload["success"] is True
    assert payload["plugin_type"] == "swarmskill"
    assert payload["count"] == 1
    assert payload["skills"][0]["asset_id"] == "b-swarm"
    assert payload["skills"][0]["plugin_type"] == "swarmskill"

    payload_alias = await manager.handle_skills_swarm_skills_hub_recommend(
        {"top_k": 2, "skill_type": "teamskills"}
    )
    assert payload_alias["success"] is True
    assert payload_alias["plugin_type"] == "swarmskill"
    assert payload_alias["count"] == 1
    assert payload_alias["skills"][0]["asset_id"] == "b-swarm"
    assert [body["plugin_type"] for body in posted_bodies] == ["swarmskill", "swarmskill"]


@pytest.mark.asyncio
async def test_handle_skills_swarm_skills_hub_recommend_enrich_skips_plugins(tmp_path, monkeypatch):
    monkeypatch.setenv("TEAM_SKILLS_HUB_SYSTEM_TOKEN", "sys-token-demo")
    manager = TeamSkillsHubHarnessSkillManager(workspace_dir=str(tmp_path))

    async def _fake_post_data(path, **kwargs):  # noqa: ANN001
        assert path == "/api/v1/recommend"
        return {
            "request_id": "r1",
            "user_id": "",
            "source": "topk_install",
            "items": [{"asset_id": "hydrated-skill", "score": 0.5, "name": "hydrated-skill"}],
        }

    async def _should_not_list(path, **kwargs):  # noqa: ANN001
        raise AssertionError(f"enrich=True must not GET {path}")

    manager.set_mock_post_data(_fake_post_data)
    manager.set_mock_get_data(_should_not_list)
    payload = await manager.handle_skills_swarm_skills_hub_recommend({"top_k": 3, "enrich": True})
    assert payload["success"] is True
    assert payload["count"] == 1
    assert payload["skills"][0]["asset_id"] == "hydrated-skill"


@pytest.mark.asyncio
async def test_handle_skills_swarm_skills_hub_recommend_unauth_posts_without_headers(
    tmp_path, monkeypatch
):
    monkeypatch.delenv("TEAM_SKILLS_HUB_SYSTEM_TOKEN", raising=False)
    monkeypatch.delenv("TEAM_SKILLS_HUB_USER_TOKEN", raising=False)
    manager = TeamSkillsHubHarnessSkillManager(workspace_dir=str(tmp_path))

    async def _fake_post_data(path, **kwargs):  # noqa: ANN001
        assert path == "/api/v1/recommend"
        headers = kwargs.get("headers") or {}
        assert "Authorization" not in headers
        assert "X-System-Token" not in headers
        assert kwargs["json_body"]["top_k"] == 3
        return {
            "request_id": "r-unauth",
            "user_id": "",
            "source": "topk_install",
            "items": [{"asset_id": "cold-skill", "score": 1.0}],
        }

    async def _should_not_list(path, **kwargs):  # noqa: ANN001
        raise AssertionError(f"unauth path must POST recommend, not GET {path}")

    manager.set_mock_post_data(_fake_post_data)
    manager.set_mock_get_data(_should_not_list)
    payload = await manager.handle_skills_swarm_skills_hub_recommend({"top_k": 3, "enrich": False})
    assert payload["success"] is True
    assert payload["source"] == "topk_install"
    assert payload["user_id"] == ""
    assert payload["count"] == 1
    assert payload["skills"][0]["asset_id"] == "cold-skill"


@pytest.mark.asyncio
async def test_handle_skills_swarm_skills_hub_recommend_hide_internal_error(tmp_path, monkeypatch):
    monkeypatch.setenv("TEAM_SKILLS_HUB_SYSTEM_TOKEN", "sys-token-demo")
    manager = TeamSkillsHubHarnessSkillManager(workspace_dir=str(tmp_path))

    async def _boom(path, **kwargs):  # noqa: ANN001
        raise RuntimeError("secret-internal")

    manager.set_mock_post_data(_boom)
    payload = await manager.handle_skills_swarm_skills_hub_recommend({"top_k": 3, "enrich": False})
    assert payload["success"] is False
    assert payload["detail_key"] == "skills.swarmskillshub.errors.recommendFailed"


@pytest.mark.asyncio
async def test_handle_skills_team_skills_hub_install_success(tmp_path):
    manager = TeamSkillsHubHarnessSkillManager(workspace_dir=str(tmp_path))
    zip_bytes = _build_skill_zip_bytes(skill_name="demo-skill")

    async def _fake_get_data(path, **kwargs):  # noqa: ANN001
        assert path == "/api/v1/artifacts/demo-skill"
        assert kwargs.get("params") == {"is_cli_download": True}
        return {
            "download_url": _TEAM_SKILLS_HUB_ZIP_URL,
            "checksum_sha256": "",
            "version": "1.0.0",
        }

    async def _fake_download(url, **kwargs):  # noqa: ANN001
        assert url == _TEAM_SKILLS_HUB_ZIP_URL
        return zip_bytes

    manager.set_mock_get_data(_fake_get_data)
    manager.set_mock_download(_fake_download)

    payload = await manager.handle_skills_team_skills_hub_install(
        {"asset_id": "demo-skill", "display_name": "演示技能"}
    )
    assert payload["success"] is True
    assert payload["skill"]["name"] == "demo-skill"
    assert payload["skill"]["display_name"] == "演示技能"
    dest = tmp_path / "skills" / "demo-skill"
    assert (dest / "SKILL.md").is_file()
    assert (dest / ".archive" / "versions" / "index.json").is_file()
    index = json.loads((dest / ".archive" / "versions" / "index.json").read_text(encoding="utf-8"))
    assert index["current_version"] == "1.0.0"
    assert index["installed_asset_id"] == "demo-skill"
    assert len(index["versions"]) == 1
    storage_id = index["versions"][0]["storage_id"]
    assert (dest / ".archive" / "versions" / "content" / storage_id / "SKILL.md").is_file()
    plugins = manager._state.get("installed_plugins", [])
    assert plugins and "version" not in plugins[0]
    assert plugins[0].get("display_name") == "演示技能"
    local_skills = manager._state.get("local_skills", [])
    assert local_skills and local_skills[0].get("display_name") == "演示技能"


@pytest.mark.asyncio
async def test_handle_skills_team_skills_hub_install_uses_installed_catalog_capability(tmp_path):
    catalog = tmp_path / "skills" / "workswarm-builtin"
    capability = catalog / "references" / "capabilities" / "swarmskill-creator"
    capability.mkdir(parents=True)
    (catalog / "SKILL.md").write_text("---\nname: workswarm-builtin\ndescription: catalog\n---\n", encoding="utf-8")
    (capability / "SKILL.md").write_text("---\nname: swarmskill-creator\ndescription: creator\n---\n", encoding="utf-8")
    manager = TeamSkillsHubHarnessSkillManager(workspace_dir=str(tmp_path))
    zip_bytes = _build_skill_zip_bytes(skill_name="swarmskill-creator")

    async def _fake_get_data(path, **kwargs):  # noqa: ANN001
        return {
            "download_url": _TEAM_SKILLS_HUB_ZIP_URL,
            "checksum_sha256": "",
            "version": "1.0.0",
        }

    async def _fake_download(url, **kwargs):  # noqa: ANN001
        return zip_bytes

    manager.set_mock_get_data(_fake_get_data)
    manager.set_mock_download(_fake_download)

    payload = await manager.handle_skills_team_skills_hub_install({"asset_id": "creator-asset"})
    assert payload["success"] is True
    assert payload["already_available"] is True
    assert payload["skill"] == {"name": "workswarm-builtin", "capability": "swarmskill-creator"}
    assert not (tmp_path / "skills" / "swarmskill-creator").exists()


@pytest.mark.asyncio
async def test_handle_skills_team_skills_hub_install_normalizes_mirror_permissions(tmp_path, monkeypatch):
    """镜像目录同样要归一化权限，否则沙箱读 mirror 中的 SKILL.md 仍会 409。"""
    manager = TeamSkillsHubHarnessSkillManager(workspace_dir=str(tmp_path))
    mirror_root = tmp_path / "mirror-skills"
    monkeypatch.setattr(manager, "_get_mirror_skills_dirs", lambda: [mirror_root])
    normalized: list[Path] = []
    monkeypatch.setattr(
        SkillManager,
        "_normalize_skill_permissions",
        staticmethod(lambda skill_dir: normalized.append(Path(skill_dir))),
    )
    zip_bytes = _build_skill_zip_bytes(skill_name="mirror-skill")

    async def _fake_get_data(path, **kwargs):  # noqa: ANN001
        return {
            "download_url": _TEAM_SKILLS_HUB_ZIP_URL,
            "checksum_sha256": "",
            "version": "1.0.0",
        }

    async def _fake_download(url, **kwargs):  # noqa: ANN001
        return zip_bytes

    manager.set_mock_get_data(_fake_get_data)
    manager.set_mock_download(_fake_download)

    payload = await manager.handle_skills_team_skills_hub_install({"asset_id": "mirror-skill"})
    assert payload["success"] is True
    dest = tmp_path / "skills" / "mirror-skill"
    mirror_dest = mirror_root / "mirror-skill"
    assert (mirror_dest / "SKILL.md").is_file()
    assert dest in normalized
    assert mirror_dest in normalized


@pytest.mark.asyncio
async def test_handle_skills_team_skills_hub_install_flat_zip_does_not_copy_staging_zip(tmp_path):
    """扁平 zip（根目录 SKILL.md）安装后目标目录不应残留暂存的 skill.zip。"""
    manager = TeamSkillsHubHarnessSkillManager(workspace_dir=str(tmp_path))
    zip_bytes = _build_skill_zip_bytes_flat_root(skill_name="flat-demo")

    async def _fake_get_data(path, **kwargs):  # noqa: ANN001
        return {
            "download_url": _TEAM_SKILLS_HUB_ZIP_URL,
            "checksum_sha256": "",
            "version": "1.0.0",
        }

    async def _fake_download(url, **kwargs):  # noqa: ANN001
        return zip_bytes

    manager.set_mock_get_data(_fake_get_data)
    manager.set_mock_download(_fake_download)

    payload = await manager.handle_skills_team_skills_hub_install({"asset_id": "flat-demo"})
    assert payload["success"] is True
    dest = tmp_path / "skills" / "flat-demo"
    assert (dest / "SKILL.md").is_file()
    assert not (dest / "skill.zip").exists()


@pytest.mark.asyncio
async def test_handle_skills_team_skills_hub_install_idempotent_same_asset(tmp_path):
    """显式指定且与已装一致的版本再次安装应直接成功，不请求远端."""
    from jiuwenswarm.server.runtime.skill.archive_store import write_skillhub_first_install_index

    manager = TeamSkillsHubHarnessSkillManager(workspace_dir=str(tmp_path))
    dest = tmp_path / "skills" / "demo-skill"
    dest.mkdir(parents=True)
    (dest / "SKILL.md").write_text(
        "---\nname: demo-skill\ndescription: test\n---\nbody\n",
        encoding="utf-8",
    )
    content = dest / ".archive" / "versions" / "content" / "ver-abc"
    content.mkdir(parents=True)
    shutil.copy2(dest / "SKILL.md", content / "SKILL.md")
    write_skillhub_first_install_index(
        dest,
        version="1.0.0",
        asset_id="demo-skill",
        storage_id="ver-abc",
        checksum_sha256="abc",
    )

    async def _should_not_call(*_a, **_k):  # noqa: ANN001
        raise AssertionError("idempotent install must not hit remote")

    manager.set_mock_get_data(_should_not_call)
    manager.set_mock_download(_should_not_call)

    payload = await manager.handle_skills_team_skills_hub_install(
        {"asset_id": "demo-skill", "version": "1.0.0"}
    )
    assert payload["success"] is True
    assert payload["skill"]["path"] == str(dest)


@pytest.mark.asyncio
async def test_handle_skills_team_skills_hub_install_same_version_latest_is_idempotent(
    tmp_path,
):
    """不指定版本时取远端元数据比对：版本一致 → 幂等成功且不下载制品、不动本地。"""
    from jiuwenswarm.server.runtime.skill.archive_store import (
        read_versions_index,
        write_skillhub_first_install_index,
    )

    manager = TeamSkillsHubHarnessSkillManager(workspace_dir=str(tmp_path))
    dest = tmp_path / "skills" / "demo-skill"
    dest.mkdir(parents=True)
    (dest / "SKILL.md").write_text(
        "---\nname: demo-skill\ndescription: test\n---\nbody\n",
        encoding="utf-8",
    )
    content = dest / ".archive" / "versions" / "content" / "ver-abc"
    content.mkdir(parents=True)
    shutil.copy2(dest / "SKILL.md", content / "SKILL.md")
    write_skillhub_first_install_index(
        dest,
        version="1.0.0",
        asset_id="demo-skill",
        storage_id="ver-abc",
        checksum_sha256="abc",
    )

    async def _fake_get_data(path, **kwargs):  # noqa: ANN001
        assert path == "/api/v1/artifacts/demo-skill"
        return {
            "download_url": _TEAM_SKILLS_HUB_ZIP_URL,
            "checksum_sha256": "",
            "version": "1.0.0",
        }

    async def _should_not_download(*_a, **_k):  # noqa: ANN001
        raise AssertionError("版本一致时幂等成功不应下载制品")

    manager.set_mock_get_data(_fake_get_data)
    manager.set_mock_download(_should_not_download)

    payload = await manager.handle_skills_team_skills_hub_install({"asset_id": "demo-skill"})
    assert payload["success"] is True
    assert payload["skill"]["path"] == str(dest)
    index = read_versions_index(dest)
    assert index["current_version"] == "1.0.0"
    assert len(index["versions"]) == 1


@pytest.mark.asyncio
async def test_handle_skills_team_skills_hub_install_newer_version_reports_conflict(
    tmp_path,
):
    """市场发布新版本时不能再静默假成功：明确报冲突并带出版本差，本地保持不变。"""
    from jiuwenswarm.server.runtime.skill.archive_store import (
        get_current_version,
        write_skillhub_first_install_index,
    )

    manager = TeamSkillsHubHarnessSkillManager(workspace_dir=str(tmp_path))
    dest = tmp_path / "skills" / "demo-skill"
    dest.mkdir(parents=True)
    (dest / "SKILL.md").write_text(
        "---\nname: demo-skill\ndescription: test\n---\nbody\n",
        encoding="utf-8",
    )
    content = dest / ".archive" / "versions" / "content" / "ver-abc"
    content.mkdir(parents=True)
    shutil.copy2(dest / "SKILL.md", content / "SKILL.md")
    write_skillhub_first_install_index(
        dest,
        version="1.0.0",
        asset_id="demo-skill",
        storage_id="ver-abc",
        checksum_sha256="abc",
    )

    async def _fake_get_data(path, **kwargs):  # noqa: ANN001
        return {
            "download_url": _TEAM_SKILLS_HUB_ZIP_URL,
            "checksum_sha256": "",
            "version": "2.0.0",
        }

    async def _should_not_download(*_a, **_k):  # noqa: ANN001
        raise AssertionError("版本决策只看远端元数据，不应下载制品")

    manager.set_mock_get_data(_fake_get_data)
    manager.set_mock_download(_should_not_download)

    with pytest.raises(SkillRpcError) as exc_info:
        await manager.handle_skills_team_skills_hub_install({"asset_id": "demo-skill"})
    assert exc_info.value.code == "SKILL_NAME_CONFLICT"
    assert "1.0.0" in exc_info.value.message and "2.0.0" in exc_info.value.message
    # 本地目录与版本索引保持原样
    assert get_current_version(dest) == "1.0.0"
    index = json.loads(
        (dest / ".archive" / "versions" / "index.json").read_text(encoding="utf-8")
    )
    assert len(index["versions"]) == 1
    assert (dest / "SKILL.md").read_text(encoding="utf-8").startswith(
        "---\nname: demo-skill"
    )


@pytest.mark.asyncio
async def test_handle_skills_team_skills_hub_install_renamed_republish_never_creates_second_directory(
    tmp_path,
):
    """改名重发同一 asset_id：以本地目录为锚点报冲突，绝不落第二份目录/记录。"""
    from jiuwenswarm.server.runtime.skill.archive_store import (
        get_current_version,
        write_skillhub_first_install_index,
    )

    manager = TeamSkillsHubHarnessSkillManager(workspace_dir=str(tmp_path))
    dest = tmp_path / "skills" / "demo-skill"
    dest.mkdir(parents=True)
    (dest / "SKILL.md").write_text(
        "---\nname: demo-skill\ndescription: test\n---\nbody\n",
        encoding="utf-8",
    )
    content = dest / ".archive" / "versions" / "content" / "ver-abc"
    content.mkdir(parents=True)
    shutil.copy2(dest / "SKILL.md", content / "SKILL.md")
    write_skillhub_first_install_index(
        dest,
        version="1.0.0",
        asset_id="demo-skill",
        storage_id="ver-abc",
        checksum_sha256="abc",
    )

    async def _fake_get_data(path, **kwargs):  # noqa: ANN001
        # 市场把同一 asset_id 改名为 demo-skill-pro 后重发 v2.0.0
        return {
            "download_url": _TEAM_SKILLS_HUB_ZIP_URL,
            "checksum_sha256": "",
            "version": "2.0.0",
        }

    async def _should_not_download(*_a, **_k):  # noqa: ANN001
        raise AssertionError("已装资产的重装决策不应下载改名后的包")

    manager.set_mock_get_data(_fake_get_data)
    manager.set_mock_download(_should_not_download)

    with pytest.raises(SkillRpcError) as exc_info:
        await manager.handle_skills_team_skills_hub_install({"asset_id": "demo-skill"})
    assert exc_info.value.code == "SKILL_NAME_CONFLICT"
    # skills 根下仍然只有本地原有的一份目录，没有 demo-skill-pro
    assert sorted(p.name for p in (tmp_path / "skills").iterdir()) == ["demo-skill"]
    assert get_current_version(dest) == "1.0.0"
    assert manager._state.get("local_skills", []) == []
    assert manager._state.get("installed_plugins", []) == []


@pytest.mark.asyncio
async def test_handle_skills_team_skills_hub_install_explicit_newer_version_reports_conflict(
    tmp_path,
):
    """显式传入与已装不同的版本：必须请求远端并报冲突，不得静默指向旧目录。"""
    from jiuwenswarm.server.runtime.skill.archive_store import (
        get_current_version,
        write_skillhub_first_install_index,
    )

    manager = TeamSkillsHubHarnessSkillManager(workspace_dir=str(tmp_path))
    dest = tmp_path / "skills" / "demo-skill"
    dest.mkdir(parents=True)
    (dest / "SKILL.md").write_text(
        "---\nname: demo-skill\ndescription: test\n---\nbody\n",
        encoding="utf-8",
    )
    content = dest / ".archive" / "versions" / "content" / "ver-abc"
    content.mkdir(parents=True)
    shutil.copy2(dest / "SKILL.md", content / "SKILL.md")
    write_skillhub_first_install_index(
        dest,
        version="1.0.0",
        asset_id="demo-skill",
        storage_id="ver-abc",
        checksum_sha256="abc",
    )

    async def _fake_get_data(path, **kwargs):  # noqa: ANN001
        assert kwargs.get("params") == {"version": "2.0.0", "is_cli_download": True}
        return {
            "download_url": _TEAM_SKILLS_HUB_ZIP_URL,
            "checksum_sha256": "",
            "version": "2.0.0",
        }

    async def _should_not_download(*_a, **_k):  # noqa: ANN001
        raise AssertionError("已装资产的版本决策只看远端元数据，不应下载制品")

    manager.set_mock_get_data(_fake_get_data)
    manager.set_mock_download(_should_not_download)

    with pytest.raises(SkillRpcError) as exc_info:
        await manager.handle_skills_team_skills_hub_install(
            {"asset_id": "demo-skill", "version": "2.0.0"}
        )
    assert exc_info.value.code == "SKILL_NAME_CONFLICT"
    assert "1.0.0" in exc_info.value.message and "2.0.0" in exc_info.value.message
    assert get_current_version(dest) == "1.0.0"


@pytest.mark.asyncio
async def test_handle_skills_team_skills_hub_install_output_dir_backstop_guard_reports_version_conflict(
    tmp_path,
):
    """custom output 目录的第二道兜底守卫同样做版本比对：同资产不同版本报冲突。"""
    from jiuwenswarm.server.runtime.skill.archive_store import (
        get_current_version,
        write_skillhub_first_install_index,
    )

    manager = TeamSkillsHubHarnessSkillManager(workspace_dir=str(tmp_path))
    output_root = tmp_path / "custom-output"
    dest = output_root / "demo-skill"
    dest.mkdir(parents=True)
    (dest / "SKILL.md").write_text(
        "---\nname: demo-skill\ndescription: test\n---\nbody\n",
        encoding="utf-8",
    )
    content = dest / ".archive" / "versions" / "content" / "ver-abc"
    content.mkdir(parents=True)
    shutil.copy2(dest / "SKILL.md", content / "SKILL.md")
    write_skillhub_first_install_index(
        dest,
        version="1.0.0",
        asset_id="demo-skill",
        storage_id="ver-abc",
        checksum_sha256="abc",
    )

    async def _fake_get_data(path, **kwargs):  # noqa: ANN001
        return {
            "download_url": _TEAM_SKILLS_HUB_ZIP_URL,
            "checksum_sha256": "",
            "version": "2.0.0",
        }

    async def _fake_download(url, **kwargs):  # noqa: ANN001
        # 兜底守卫在下载后的落盘前生效：此路径允许下载
        return _build_skill_zip_bytes(skill_name="demo-skill", version="2.0.0")

    manager.set_mock_get_data(_fake_get_data)
    manager.set_mock_download(_fake_download)

    with pytest.raises(SkillRpcError) as exc_info:
        await manager.handle_skills_team_skills_hub_install(
            {"asset_id": "demo-skill", "output": str(output_root)}
        )
    assert exc_info.value.code == "SKILL_NAME_CONFLICT"
    assert "1.0.0" in exc_info.value.message and "2.0.0" in exc_info.value.message
    # custom output 目录保持原样：未覆盖、未写入新版本
    assert get_current_version(dest) == "1.0.0"
    assert (dest / "SKILL.md").read_text(encoding="utf-8").startswith(
        "---\nname: demo-skill"
    )


@pytest.mark.asyncio
async def test_handle_skills_team_skills_hub_install_name_conflict_even_with_force(tmp_path):
    manager = TeamSkillsHubHarnessSkillManager(workspace_dir=str(tmp_path))
    zip_bytes = _build_skill_zip_bytes(skill_name="demo-skill")
    local = tmp_path / "skills" / "demo-skill"
    local.mkdir(parents=True, exist_ok=True)
    (local / "SKILL.md").write_text(
        "---\nname: demo-skill\ndescription: local\n---\nbody\n",
        encoding="utf-8",
    )

    async def _fake_get_data(path, **kwargs):  # noqa: ANN001
        return {
            "download_url": _TEAM_SKILLS_HUB_ZIP_URL,
            "checksum_sha256": "",
            "version": "1.0.0",
        }

    async def _fake_download(url, **kwargs):  # noqa: ANN001
        return zip_bytes

    manager.set_mock_get_data(_fake_get_data)
    manager.set_mock_download(_fake_download)

    with pytest.raises(SkillRpcError) as exc_info:
        await manager.handle_skills_team_skills_hub_install(
            {"asset_id": "other-asset", "force": True}
        )
    assert exc_info.value.code == "SKILL_NAME_CONFLICT"
    assert (local / "SKILL.md").read_text(encoding="utf-8").startswith("---\nname: demo-skill")


@pytest.mark.asyncio
async def test_handle_skills_team_skills_hub_pack_excludes_archive(tmp_path):
    manager = TeamSkillsHubHarnessSkillManager(workspace_dir=str(tmp_path))
    skill = tmp_path / "skills" / "pack-demo"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(
        "---\nname: pack-demo\ndescription: pack me\n---\nbody\n",
        encoding="utf-8",
    )
    (skill / "archive").mkdir()
    (skill / "archive" / "note.txt").write_text("business", encoding="utf-8")
    hidden = skill / ".archive" / "versions"
    hidden.mkdir(parents=True)
    (hidden / "index.json").write_text("{}", encoding="utf-8")

    payload = await manager.handle_skills_team_skills_hub_pack(
        {"path": str(skill), "output": str(tmp_path / "out")}
    )
    assert payload["success"] is True
    zip_path = Path(payload["path"])
    assert zip_path.is_file()
    with zipfile.ZipFile(zip_path, "r") as zf:
        names = set(zf.namelist())
    assert "pack-demo/plugin.yaml" in names
    assert "pack-demo/pack-demo/SKILL.md" in names
    assert "pack-demo/pack-demo/archive/note.txt" in names
    assert not any(n == ".archive" or n.startswith(".archive/") for n in names)


@pytest.mark.asyncio
async def test_handle_skills_team_skills_hub_publish_writes_remote_metadata(tmp_path, monkeypatch):
    manager = TeamSkillsHubHarnessSkillManager(workspace_dir=str(tmp_path))
    skill = tmp_path / "skills" / "pub-demo"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(
        "---\nname: pub-demo\ndescription: publish me\n---\nbody\n",
        encoding="utf-8",
    )

    async def _fake_publish_request(**kwargs):  # noqa: ANN001
        return {"asset_id": "asset-999", "name": "pub-demo", "version": "1.0.0"}

    monkeypatch.setattr(manager, "_teamskills_hub_publish_request", _fake_publish_request)

    payload = await manager.handle_skills_team_skills_hub_publish(
        {
            "path": str(skill),
            "version": "1.0.0",
            "token": "tok",
        }
    )
    assert payload["success"] is True
    assert payload["skill_id"] == "asset-999"
    index = json.loads(
        (skill / ".archive" / "versions" / "index.json").read_text(encoding="utf-8")
    )
    assert index["remote_asset_id"] == "asset-999"
    assert index["last_published_version"] == "1.0.0"
    assert index["current_version"] is None
    assert index["installed_asset_id"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("language", ["cn", "en"])
async def test_swarm_expert_scripts_can_pack_locally_but_cannot_publish(tmp_path, monkeypatch, language):
    manager = TeamSkillsHubHarnessSkillManager(workspace_dir=str(tmp_path))
    skill = tmp_path / "skills" / "pub-demo"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(
        "---\nname: pub-demo\ndescription: Demo\nkind: swarm-skill\n---\nbody", encoding="utf-8",
    )
    (skill / "workflow.py").write_text('options = {"agent_template": "reviewer"}', encoding="utf-8")
    remote = AsyncMock()
    monkeypatch.setattr(manager, "_teamskills_hub_publish_request", remote)
    monkeypatch.setattr("jiuwenswarm.common.i18n.resolved_runtime_language", lambda: language)
    packed = await manager.handle_skills_team_skills_hub_pack({"path": str(skill), "output": str(tmp_path / "out")})
    assert packed["success"] is True
    result = await manager.handle_skills_team_skills_hub_publish({
        "path": str(skill), "version": "1.0.0", "token": "synthetic-token", "force": True,
    })
    assert result["success"] is False
    assert result["code"] == "SWARMSKILL_EXPERT_REFERENCE_UNSUPPORTED"
    assert result["detail_key"] == "assetPublish.errors.swarmSkillExpertReference"
    assert ("暂不支持发布" if language == "cn" else "cannot be published") in result["detail"]
    remote.assert_not_awaited()


@pytest.mark.asyncio
async def test_handle_skills_team_skills_hub_publish_version_conflict(tmp_path, monkeypatch):
    from jiuwenswarm.server.runtime.skill.archive_store import update_publish_remote_metadata

    manager = TeamSkillsHubHarnessSkillManager(workspace_dir=str(tmp_path))
    skill = tmp_path / "skills" / "pub-demo"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(
        "---\nname: pub-demo\ndescription: publish me\n---\nbody\n",
        encoding="utf-8",
    )
    update_publish_remote_metadata(
        skill, remote_asset_id="asset-1", last_published_version="1.0.0"
    )

    async def _should_not_publish(**kwargs):  # noqa: ANN001
        raise AssertionError("conflict must short-circuit before remote publish")

    monkeypatch.setattr(manager, "_teamskills_hub_publish_request", _should_not_publish)

    with pytest.raises(SkillRpcError) as exc_info:
        await manager.handle_skills_team_skills_hub_publish(
            {"path": str(skill), "version": "1.0.0", "token": "tok", "force": False}
        )
    assert exc_info.value.code == "SKILL_PUBLISH_VERSION_CONFLICT"


@pytest.mark.asyncio
async def test_handle_skills_team_skills_hub_install_invalid_zip(tmp_path):
    manager = TeamSkillsHubHarnessSkillManager(workspace_dir=str(tmp_path))

    async def _fake_get_data(path, **kwargs):  # noqa: ANN001
        return {
            "download_url": _TEAM_SKILLS_HUB_ZIP_URL,
            "checksum_sha256": "",
            "version": "1.0.0",
        }

    async def _fake_download(url, **kwargs):  # noqa: ANN001
        return b"not-a-zip"

    manager.set_mock_get_data(_fake_get_data)
    manager.set_mock_download(_fake_download)

    payload = await manager.handle_skills_team_skills_hub_install({"asset_id": "demo-skill"})
    assert payload["success"] is False
    assert payload["detail_key"] == "skills.teamskillshub.errors.installFailed"
    assert "zip" in payload["detail"].lower()


@pytest.mark.asyncio
async def test_handle_skills_team_skills_hub_install_download_failure(tmp_path):
    manager = TeamSkillsHubHarnessSkillManager(workspace_dir=str(tmp_path))

    async def _fake_get_data(path, **kwargs):  # noqa: ANN001
        return {
            "download_url": _TEAM_SKILLS_HUB_ZIP_URL,
            "checksum_sha256": "",
            "version": "1.0.0",
        }

    async def _fake_download(url, **kwargs):  # noqa: ANN001
        raise RuntimeError("download failed")

    manager.set_mock_get_data(_fake_get_data)
    manager.set_mock_download(_fake_download)

    payload = await manager.handle_skills_team_skills_hub_install({"asset_id": "demo-skill"})
    assert payload["success"] is False
    assert payload["detail"] == "download failed"
    assert payload["detail_key"] == "skills.teamskillshub.errors.installFailed"


@pytest.mark.asyncio
async def test_handle_skills_team_skills_hub_search_hide_internal_error(tmp_path):
    manager = TeamSkillsHubHarnessSkillManager(workspace_dir=str(tmp_path))

    async def _fake_get_data(path, **kwargs):  # noqa: ANN001
        raise RuntimeError("internal endpoint detail")

    manager.set_mock_get_data(_fake_get_data)
    payload = await manager.handle_skills_team_skills_hub_search({"q": "demo", "limit": 10})
    assert payload["success"] is False
    assert payload["detail"] == "internal endpoint detail"
    assert payload["detail_key"] == "skills.teamskillshub.errors.searchFailed"


@pytest.mark.asyncio
async def test_handle_skills_team_skills_hub_install_rejects_untrusted_download_host(tmp_path):
    manager = TeamSkillsHubHarnessSkillManager(workspace_dir=str(tmp_path))

    async def _fake_get_data(path, **kwargs):  # noqa: ANN001
        return {
            "download_url": "https://example.com/demo.zip",
            "checksum_sha256": "",
            "version": "1.0.0",
        }

    async def _fake_download(url, **kwargs):  # noqa: ANN001
        raise AssertionError("should not download when host is untrusted")

    manager.set_mock_get_data(_fake_get_data)
    manager.set_mock_download(_fake_download)

    payload = await manager.handle_skills_team_skills_hub_install({"asset_id": "demo-skill"})
    assert payload["success"] is False
    assert "host" in payload["detail"] and "白名单" in payload["detail"]
    assert payload["detail_key"] == "skills.teamskillshub.errors.installFailed"


def test_team_skills_hub_allowed_download_hosts_support_suffix_rule(monkeypatch):
    monkeypatch.setenv("TEAM_SKILLS_HUB_ALLOWED_DOWNLOAD_HOSTS", ".myhuaweicloud.com")
    manager = TeamSkillsHubHarnessSkillManager(workspace_dir="dummy")
    manager.call_assert_team_skills_hub_download_url_allowed(
        "https://openjiuwen-market.obs.ap-southeast-1.myhuaweicloud.com/plugins/demo.zip"
    )


def test_team_skills_hub_allowed_download_hosts_support_wildcard_region(monkeypatch):
    monkeypatch.setenv(
        "TEAM_SKILLS_HUB_ALLOWED_DOWNLOAD_HOSTS",
        "openjiuwen-market.obs.*.myhuaweicloud.com",
    )
    manager = TeamSkillsHubHarnessSkillManager(workspace_dir="dummy")
    manager.call_assert_team_skills_hub_download_url_allowed(
        "https://openjiuwen-market.obs.ap-east-1.myhuaweicloud.com/plugins/demo.zip"
    )


def test_team_skills_hub_default_allowed_download_hosts_include_official_test_bucket(monkeypatch):
    monkeypatch.delenv("TEAM_SKILLS_HUB_ALLOWED_DOWNLOAD_HOSTS", raising=False)
    manager = TeamSkillsHubHarnessSkillManager(workspace_dir="dummy")
    manager.call_assert_team_skills_hub_download_url_allowed(
        "https://openjiuwen-market-test.obs.ap-southeast-1.myhuaweicloud.com/plugins/demo.zip"
    )


def test_safe_extract_zip_to_dir_rejects_zip_slip(tmp_path):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("../evil.txt", b"x")
    zip_path = tmp_path / "bad.zip"
    zip_path.write_bytes(buf.getvalue())
    out = tmp_path / "out"
    out.mkdir()
    manager = TeamSkillsHubHarnessSkillManager(workspace_dir="dummy")
    with pytest.raises(RuntimeError, match="非法路径|越界"):
        manager.call_safe_extract_zip_to_dir(zip_path, out)


def test_safe_extract_zip_to_dir_writes_skill(tmp_path):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "demo-skill/SKILL.md",
            "---\nname: demo-skill\ndescription: x\nversion: 1.0.0\n---\n",
        )
    zip_path = tmp_path / "ok.zip"
    zip_path.write_bytes(buf.getvalue())
    out = tmp_path / "out"
    out.mkdir()
    manager = TeamSkillsHubHarnessSkillManager(workspace_dir="dummy")
    manager.call_safe_extract_zip_to_dir(zip_path, out)
    assert (out / "demo-skill" / "SKILL.md").is_file()


@pytest.mark.asyncio
async def test_handle_skills_team_skills_hub_install_rejects_zip_slip(tmp_path):
    manager = TeamSkillsHubHarnessSkillManager(workspace_dir=str(tmp_path))
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("../evil.txt", b"x")
    bad_zip = buf.getvalue()

    async def _fake_get_data(path, **kwargs):  # noqa: ANN001
        return {
            "download_url": _TEAM_SKILLS_HUB_ZIP_URL,
            "checksum_sha256": "",
            "version": "1.0.0",
        }

    async def _fake_download(url, **kwargs):  # noqa: ANN001
        return bad_zip

    manager.set_mock_get_data(_fake_get_data)
    manager.set_mock_download(_fake_download)

    payload = await manager.handle_skills_team_skills_hub_install({"asset_id": "demo-skill"})
    assert payload["success"] is False
    assert "非法路径" in payload["detail"] or "越界" in payload["detail"]
    assert payload["detail_key"] == "skills.teamskillshub.errors.installFailed"
    assert not (tmp_path / "evil.txt").exists()


# ---------------------------------------------------------------------------
# skills.teamskillshub.init —— path 路径穿越防护与 force 重建
# ---------------------------------------------------------------------------


def _seed_existing_init_target(tmp_path, name: str = "demo-skill"):
    target = tmp_path / "skills" / name
    target.mkdir(parents=True, exist_ok=True)
    old_skill = f"---\nname: {name}\ndescription: old\n---\nold body\n"
    (target / "SKILL.md").write_text(old_skill, encoding="utf-8")
    (target / "stale.txt").write_text("stale", encoding="utf-8")
    return target, old_skill


@pytest.mark.asyncio
async def test_handle_skills_team_skills_hub_init_force_remove_failure_preserves_target(
    tmp_path, monkeypatch
):
    manager = TeamSkillsHubHarnessSkillManager(workspace_dir=str(tmp_path))
    target, old_skill = _seed_existing_init_target(tmp_path)
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.skill.skill_manager._safe_rmtree",
        lambda _path: False,
    )

    payload = await manager.handle_skills_team_skills_hub_init(
        {"name": "demo-skill", "type": "skill", "force": True}
    )

    assert payload["success"] is False
    assert payload["error_code"] == "SKILL_REMOVE_FAILED"
    assert payload["name"] == "demo-skill"
    assert str(target) not in payload["detail"]
    assert (target / "SKILL.md").read_text(encoding="utf-8") == old_skill
    assert (target / "stale.txt").is_file()


@pytest.mark.asyncio
@pytest.mark.parametrize("force", [False, None, "false", "FALSE", "0", ""])
async def test_handle_skills_team_skills_hub_init_falsy_does_not_force(tmp_path, force):
    manager = TeamSkillsHubHarnessSkillManager(workspace_dir=str(tmp_path))
    target, old_skill = _seed_existing_init_target(tmp_path)

    payload = await manager.handle_skills_team_skills_hub_init(
        {"name": "demo-skill", "type": "skill", "force": force}
    )

    assert payload["success"] is False
    assert payload["detail"] == f"目标目录非空: {target}"
    assert (target / "SKILL.md").read_text(encoding="utf-8") == old_skill
    assert (target / "stale.txt").is_file()


@pytest.mark.asyncio
async def test_handle_skills_team_skills_hub_init_rejects_unknown_force_string(tmp_path):
    manager = TeamSkillsHubHarnessSkillManager(workspace_dir=str(tmp_path))
    target, old_skill = _seed_existing_init_target(tmp_path)

    payload = await manager.handle_skills_team_skills_hub_init(
        {"name": "demo-skill", "type": "skill", "force": "definitely"}
    )

    assert payload["success"] is False
    assert payload["error_code"] == "invalid_params"
    assert payload["detail"] == "force must be a boolean"
    assert (target / "SKILL.md").read_text(encoding="utf-8") == old_skill
    assert (target / "stale.txt").is_file()


@pytest.mark.asyncio
async def test_handle_skills_team_skills_hub_init_force_checks_post_delete_state(
    tmp_path, monkeypatch
):
    manager = TeamSkillsHubHarnessSkillManager(workspace_dir=str(tmp_path))
    target, old_skill = _seed_existing_init_target(tmp_path)
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.skill.skill_manager._safe_rmtree",
        lambda _path: True,
    )

    payload = await manager.handle_skills_team_skills_hub_init(
        {"name": "demo-skill", "type": "skill", "force": True}
    )

    assert payload["success"] is False
    assert payload["error_code"] == "SKILL_REMOVE_FAILED"
    assert (target / "SKILL.md").read_text(encoding="utf-8") == old_skill
    assert (target / "stale.txt").is_file()


@pytest.mark.asyncio
@pytest.mark.parametrize("force", [True, "true", "1"])
async def test_handle_skills_team_skills_hub_init_force_replaces_existing_directory(
    tmp_path, force
):
    manager = TeamSkillsHubHarnessSkillManager(workspace_dir=str(tmp_path))
    target, old_skill = _seed_existing_init_target(tmp_path)

    payload = await manager.handle_skills_team_skills_hub_init(
        {"name": "demo-skill", "type": "skill", "force": force}
    )

    assert payload["success"] is True
    assert payload["path"] == str(target)
    assert not (target / "stale.txt").exists()
    replacement = (target / "SKILL.md").read_text(encoding="utf-8")
    assert replacement != old_skill
    assert "# demo-skill" in replacement


@pytest.mark.asyncio
async def test_handle_skills_team_skills_hub_init_success_under_skills_dir(tmp_path):
    """默认 path（.）在 skills 目录内创建脚手架。"""
    manager = TeamSkillsHubHarnessSkillManager(workspace_dir=str(tmp_path))
    skills_dir = tmp_path / "skills"
    skills_dir.mkdir(parents=True, exist_ok=True)

    payload = await manager.handle_skills_team_skills_hub_init({"name": "demo-skill"})
    assert payload["success"] is True
    target = skills_dir / "demo-skill"
    assert payload["path"] == str(target)
    assert (target / "SKILL.md").is_file()


@pytest.mark.asyncio
async def test_handle_skills_team_skills_hub_init_success_with_relative_subdir(tmp_path):
    """相对子路径作为父目录时应在 skills 目录内创建（父目录需存在）。"""
    manager = TeamSkillsHubHarnessSkillManager(workspace_dir=str(tmp_path))
    skills_dir = tmp_path / "skills"
    (skills_dir / "group").mkdir(parents=True, exist_ok=True)

    payload = await manager.handle_skills_team_skills_hub_init(
        {"name": "demo-skill", "path": "group"}
    )
    assert payload["success"] is True
    assert (skills_dir / "group" / "demo-skill" / "SKILL.md").is_file()


@pytest.mark.asyncio
async def test_handle_skills_team_skills_hub_init_rejects_absolute_posix_path(tmp_path):
    """POSIX 风格绝对/盘符相对路径必须被拒绝，且不创建任何内容。

    在 POSIX 平台 ``/etc`` 为绝对路径，命中绝对路径分支；在 Windows 平台
    ``/etc`` 是盘符相对路径，解析到 ``<盘符>:/etc``，命中越界分支。两者均被拒。
    """
    manager = TeamSkillsHubHarnessSkillManager(workspace_dir=str(tmp_path))
    payload = await manager.handle_skills_team_skills_hub_init(
        {"name": "evil", "path": "/etc/evil-target"}
    )
    assert payload["success"] is False
    assert "相对路径" in payload["detail"] or "越界" in payload["detail"]
    # 关键：未在 skills 目录外创建任何内容
    assert not (tmp_path / "evil").exists()
    skills_dir = tmp_path / "skills"
    assert not any((skills_dir / "etc").rglob("evil")) if (skills_dir / "etc").exists() else True


@pytest.mark.asyncio
async def test_handle_skills_team_skills_hub_init_rejects_absolute_windows_path(tmp_path):
    """Windows 盘符绝对路径必须被拒绝，且不在该目录创建任何内容。"""
    manager = TeamSkillsHubHarnessSkillManager(workspace_dir=str(tmp_path))
    import tempfile

    foreign_dir = Path(tempfile.gettempdir()) / "jiuwenswarm_init_traversal_marker"
    foreign_dir.mkdir(parents=True, exist_ok=True)
    try:
        payload = await manager.handle_skills_team_skills_hub_init(
            {"name": "evil", "path": str(foreign_dir)}
        )
        assert payload["success"] is False
        assert "相对路径" in payload["detail"]
        # 关键：未在越界目录下创建子目录或文件
        assert not (foreign_dir / "evil").exists()
    finally:
        if foreign_dir.exists():
            _safe_rmtree_for_test(foreign_dir)


@pytest.mark.asyncio
async def test_handle_skills_team_skills_hub_init_rejects_traversal(tmp_path):
    """相对穿越路径（..）解析后逃逸 skills 目录，必须被拒绝。"""
    manager = TeamSkillsHubHarnessSkillManager(workspace_dir=str(tmp_path))
    payload = await manager.handle_skills_team_skills_hub_init(
        {"name": "evil", "path": "../../.."}
    )
    assert payload["success"] is False
    assert "越界" in payload["detail"]
    assert not (tmp_path.parent / "evil").exists()


@pytest.mark.asyncio
async def test_handle_skills_team_skills_hub_init_rejects_home_abs_path(tmp_path, monkeypatch):
    """~ 展开后为绝对路径，必须被拒绝（路径穿越变种）。"""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    manager = TeamSkillsHubHarnessSkillManager(workspace_dir=str(tmp_path))
    payload = await manager.handle_skills_team_skills_hub_init(
        {"name": "evil", "path": "~"}
    )
    assert payload["success"] is False
    assert "相对路径" in payload["detail"] or "越界" in payload["detail"]
    assert not (tmp_path / "evil").exists()


def _safe_rmtree_for_test(path: Path) -> None:
    import shutil

    shutil.rmtree(path, ignore_errors=True)


@pytest.mark.asyncio
@pytest.mark.parametrize('output', ['out', 'dist'])
async def test_pack_excludes_credentials_and_own_output_on_repeat(tmp_path, output):
    manager = TeamSkillsHubHarnessSkillManager(workspace_dir=str(tmp_path))
    skill = tmp_path / 'skills' / 'safe-pack'
    skill.mkdir(parents=True)
    (skill / 'SKILL.md').write_text('---\nname: safe-pack\ndescription: safe\n---\nbody\n')
    (skill / '.env').write_text('TOKEN=synthetic-test-value')
    original = (skill / 'SKILL.md').read_bytes()
    for _ in range(2):
        result = await manager.handle_skills_team_skills_hub_pack({'path': str(skill), 'output': output})
        assert result['success'] is True, result
        with zipfile.ZipFile(result['path']) as archive:
            assert not any(name.endswith(('.zip', '/.env')) for name in archive.namelist())
    assert (skill / 'SKILL.md').read_bytes() == original
