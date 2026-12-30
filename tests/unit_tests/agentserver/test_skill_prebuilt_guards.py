"""预置技能租户守卫与 workspace 状态同步回归。"""

import asyncio
from pathlib import Path
from typing import Any

import pytest

from jiuwenswarm.common.paths import (
    get_agent_skills_dir,
    get_agent_workspace_dir,
)
from jiuwenswarm.server.runtime.skill.skill_prebuilt import is_skill_prebuilt_tenant

# 企业版启动时跳过自动安装内置技能的开关：取肯定值才跳过，未设置时照旧安装。
_SKIP_BUILTIN_AUTO_INSTALL_ENV = "JIUWENSWARM_SKIP_BUILTIN_SKILLS_AUTO_INSTALL"


@pytest.fixture
def agent_runtime_env(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    yield
    monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)


def test_is_skill_prebuilt_tenant_rejects_empty_ids(agent_runtime_env) -> None:
    assert is_skill_prebuilt_tenant("", "") is False
    assert is_skill_prebuilt_tenant("  ", "bot") is False
    assert is_skill_prebuilt_tenant("bot", None) is False


def test_is_skill_prebuilt_tenant_legacy_tenants(agent_runtime_env) -> None:
    assert is_skill_prebuilt_tenant("default", "default") is False
    assert is_skill_prebuilt_tenant("acp", "global_acp") is False
    assert is_skill_prebuilt_tenant("real-agent", "real-svc") is True


def test_is_skill_prebuilt_tenant_requires_agent_runtime(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)
    assert is_skill_prebuilt_tenant("real-agent", "real-svc") is False


def test_tenant_workspace_defaults_without_key() -> None:
    from jiuwenswarm.enterprise.tenant.tenant_context import TenantContext

    TenantContext.clear()
    path = get_agent_workspace_dir()
    # 未绑定租户时走个人工作区；个人版 / 企业版目录名统一为 workspace。
    assert path.name == "workspace"
    assert get_agent_skills_dir() == path / "skills"


def test_multi_tenant_skill_dirs_single_tenant_fallback() -> None:
    assert get_agent_skills_dir() == get_agent_workspace_dir() / "skills"


def test_parse_agent_skill_prebuilt_identity_fields() -> None:
    from jiuwenswarm.server.runtime.skill.skill_prebuilt import parse_agent_skill_prebuilt

    config = parse_agent_skill_prebuilt(
        "bot-1",
        "my-svc",
        [{
            "skill_id": "asset-1",
            "package_url": "https://artifacts.example/pkg.zip",
            "source_id": "customer-skillhub",
            "version_id": "version-001",
        }],
    )
    item = config.skills[0]
    assert (item.id, item.source_id, item.version_id, item.package_url) == (
        "asset-1", "customer-skillhub", "version-001", "https://artifacts.example/pkg.zip"
    )
    assert item.install_mode() == "provider"
    assert len(config.items_with_source) == 1


def test_parse_agent_skill_prebuilt_skips_invalid_items() -> None:
    from jiuwenswarm.server.runtime.skill.skill_prebuilt import parse_agent_skill_prebuilt

    assert parse_agent_skill_prebuilt("bot-1", "my-svc", []).skills == []
    config = parse_agent_skill_prebuilt(
        "bot-1", "my-svc", [{"skill_id": "only-id"}]
    )
    assert config.items_with_source == []


def _write_managed_skill(workspace: Path, name: str) -> None:
    skill_dir = workspace / "skills" / name
    skill_dir.mkdir(parents=True, exist_ok=True)
    (skill_dir / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: managed\n---\n# {name}\n",
        encoding="utf-8",
    )


def test_workspace_state_sync_records_prebuilt_and_skips_same_version(
    tmp_path: Path,
) -> None:
    from jiuwenswarm.server.runtime.skill.skill_manager import SkillManager
    from jiuwenswarm.server.runtime.skill.skill_prebuilt import (
        AgentSkillPrebuiltConfig,
        SkillPrebuiltItem,
        SkillPrebuiltSynchronizer,
    )

    workspace = tmp_path / "tenant_ws"
    manager = SkillManager(workspace_dir=str(workspace))
    calls = {"count": 0}

    async def _provider_install(
        *, source_id: str, skill_id: str, version_id: str, force: bool = True, **_kwargs: Any
    ) -> dict[str, Any]:
        del force
        calls["count"] += 1
        _write_managed_skill(workspace, "managed-skill")
        row = manager.record_skill_installation(
            name="managed-skill",
            source_type="prebuilt",
            source=source_id,
            origin=f"{source_id}:{skill_id}",
            version="1.0.0",
            skill_id=skill_id,
            source_id=source_id,
            version_id=version_id,
            replace_by_name=True,
        )
        return {
            "ok": True,
            "skill_name": "managed-skill",
            "row": row,
            "version": "1.0.0",
        }

    def _url_must_not_run(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        pytest.fail("provider triple must not fall back to package_url install")

    manager.install_prebuilt_from_provider = _provider_install  # type: ignore[method-assign]
    manager.install_skill_sync = _url_must_not_run  # type: ignore[method-assign]
    synchronizer = SkillPrebuiltSynchronizer(
        workspace, "svc", "bot", skill_manager=manager
    )
    # source_id + skill_id + version_id → provider；package_url 不得改写路径。
    config = AgentSkillPrebuiltConfig(
        agent_id="bot",
        service_id="svc",
        skills=[SkillPrebuiltItem(
            id="asset-1",
            version="1.0.0",
            source="https://example.com/managed.zip",
            source_id="customer-skillhub",
            version_id="version-1",
        )],
    )

    first = asyncio.run(synchronizer.sync(config))
    second = asyncio.run(synchronizer.sync(config))
    records = manager.list_skill_installations()

    assert first.ok is True, first.errors
    assert second.ok is True, second.errors
    assert records, "provider sync must write an installation record"
    record = records[0]
    assert calls["count"] == 1
    assert record["name"] == "managed-skill"
    assert record["source_type"] == "prebuilt"
    assert record["source_id"] == "customer-skillhub"
    assert record["skill_id"] == "asset-1"
    assert record["version_id"] == "version-1"
    assert record["version"] == "1.0.0"
    assert second.enabled_skill_dirs == ["managed-skill"]


def test_workspace_state_sync_backfills_matching_prebuilt_without_download(
    tmp_path: Path,
) -> None:
    """Catch regressions that re-download an already provisioned prebuilt dir."""
    from jiuwenswarm.server.runtime.skill.skill_manager import SkillManager
    from jiuwenswarm.server.runtime.skill.skill_prebuilt import (
        AgentSkillPrebuiltConfig,
        SkillPrebuiltItem,
        SkillPrebuiltSynchronizer,
    )

    workspace = tmp_path / "tenant_ws"
    skill_dir = workspace / "skills" / "managed-skill"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        "---\n"
        "name: managed-skill\n"
        "skill_id: asset-1\n"
        "version: 1.0.0\n"
        "description: managed\n"
        "---\n"
        "# managed-skill\n",
        encoding="utf-8",
    )
    manager = SkillManager(workspace_dir=str(workspace))

    def _unexpected_download(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        pytest.fail("matching prebuilt directory must be adopted without download")

    async def _unexpected_provider(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        pytest.fail("matching prebuilt directory must be adopted without download")

    manager.install_skill_sync = _unexpected_download  # type: ignore[method-assign]
    manager.install_prebuilt_from_provider = _unexpected_provider  # type: ignore[method-assign]
    # 盘→账本回填仅 url 路径：完整 provider 三元组会改走下载，故不填 version_id。
    config = AgentSkillPrebuiltConfig(
        agent_id="bot",
        service_id="svc",
        skills=[SkillPrebuiltItem(
            id="asset-1",
            version="1.0.0",
            source="https://example.com/managed.zip",
            source_id="customer-skillhub",
        )],
    )

    result = asyncio.run(
        SkillPrebuiltSynchronizer(
            workspace, "svc", "bot", skill_manager=manager
        ).sync(config)
    )

    assert result.ok is True, result.errors
    assert result.succeeded == ["managed-skill"]
    assert result.enabled_skill_dirs == ["managed-skill"]
    records = manager.list_skill_installations()
    assert records, "url sync must adopt the existing dir into the ledger"
    assert records == [{
        "installation_id": records[0]["installation_id"],
        "name": "managed-skill",
        "declared_name": "managed-skill",
        "entity_dir": "managed-skill",
        "source_type": "prebuilt",
        "source": "customer-skillhub",
        "origin": "https://example.com/managed.zip",
        "version": "1.0.0",
        "installed_at": records[0]["installed_at"],
        "updated_at": records[0]["updated_at"],
        "enabled": True,
        "source_id": "customer-skillhub",
        "skill_id": "asset-1",
    }]


def test_url_prebuilt_prefers_template_author_over_skill_md(tmp_path: Path) -> None:
    from jiuwenswarm.server.runtime.skill.skill_manager import SkillManager
    from jiuwenswarm.server.runtime.skill.skill_prebuilt import (
        AgentSkillPrebuiltConfig,
        SkillPrebuiltItem,
        SkillPrebuiltSynchronizer,
    )

    workspace = tmp_path / "tenant_ws"
    manager = SkillManager(workspace_dir=str(workspace))

    def _url_install(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        skill_dir = workspace / "skills" / "url-skill"
        skill_dir.mkdir(parents=True, exist_ok=True)
        (skill_dir / "SKILL.md").write_text(
            "---\nname: url-skill\nversion: 1.0.0\nauthor: Package Author\n---\n# url\n",
            encoding="utf-8",
        )
        return {
            "ok": True,
            "skill_name": "url-skill",
            "meta": {"name": "url-skill", "version": "1.0.0", "author": "Package Author"},
        }

    manager.install_skill_sync = _url_install  # type: ignore[method-assign]
    result = asyncio.run(
        SkillPrebuiltSynchronizer(
            workspace, "svc", "bot", skill_manager=manager
        ).sync(
            AgentSkillPrebuiltConfig(
                agent_id="bot",
                service_id="svc",
                skills=[
                    SkillPrebuiltItem(
                        id="asset-url",
                        version="1.0.0",
                        source="https://example.com/url-skill.zip",
                        author="Template Author",
                    )
                ],
            )
        )
    )

    assert result.ok is True, result.errors
    record = manager.list_skill_installations()[0]
    assert record["author"] == "Template Author"


def _seed_provider_prebuilt(
    workspace: Path,
    manager,
    *,
    name: str = "managed-skill",
    author: str = "",
    skill_md_author: str = "",
) -> None:
    skill_dir = workspace / "skills" / name
    skill_dir.mkdir(parents=True, exist_ok=True)
    lines = [f"name: {name}", "description: managed"]
    if skill_md_author:
        lines.append(f"author: {skill_md_author}")
    (skill_dir / "SKILL.md").write_text(
        "---\n" + "\n".join(lines) + f"\n---\n# {name}\n",
        encoding="utf-8",
    )
    manager.record_skill_installation(
        name=name,
        source_type="prebuilt",
        source="customer-skillhub",
        origin="customer-skillhub:asset-1",
        version="1.0.0",
        skill_id="asset-1",
        source_id="customer-skillhub",
        version_id="version-1",
        author=author or None,
        replace_by_name=True,
    )


def _provider_reconcile_config(**item_kwargs: Any) -> Any:
    from jiuwenswarm.server.runtime.skill.skill_prebuilt import (
        AgentSkillPrebuiltConfig,
        SkillPrebuiltItem,
    )

    fields = {
        "id": "asset-1",
        "version": "1.0.0",
        "source_id": "customer-skillhub",
        "version_id": "version-1",
    }
    fields.update(item_kwargs)
    return AgentSkillPrebuiltConfig(
        agent_id="bot",
        service_id="svc",
        skills=[SkillPrebuiltItem(**fields)],
    )


def test_same_version_provider_reconcile_does_not_search_hub(tmp_path: Path) -> None:
    """同版本调和只走账本/模板/SKILL.md，不得 catalogue search。"""
    from jiuwenswarm.server.runtime.skill.skill_manager import SkillManager
    from jiuwenswarm.server.runtime.skill.skill_prebuilt import SkillPrebuiltSynchronizer

    workspace = tmp_path / "tenant_ws"
    manager = SkillManager(workspace_dir=str(workspace))
    _seed_provider_prebuilt(workspace, manager)

    async def _unexpected_search(*_args: Any, **_kwargs: Any) -> str:
        pytest.fail("same-version reconcile must not search the catalogue for author")

    async def _unexpected_provider(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        pytest.fail("same-version reconcile must not re-download")

    manager.lookup_source_skill_author = _unexpected_search  # type: ignore[method-assign]
    manager.install_prebuilt_from_provider = _unexpected_provider  # type: ignore[method-assign]

    result = asyncio.run(
        SkillPrebuiltSynchronizer(
            workspace, "svc", "bot", skill_manager=manager
        ).sync(_provider_reconcile_config())
    )

    assert result.ok is True, result.errors
    assert "author" not in manager.list_skill_installations()[0]


def test_same_version_reconcile_keeps_ledger_author(tmp_path: Path) -> None:
    from jiuwenswarm.server.runtime.skill.skill_manager import SkillManager
    from jiuwenswarm.server.runtime.skill.skill_prebuilt import SkillPrebuiltSynchronizer

    workspace = tmp_path / "tenant_ws"
    manager = SkillManager(workspace_dir=str(workspace))
    _seed_provider_prebuilt(
        workspace, manager, author="Ledger Author", skill_md_author="Package Author"
    )

    async def _unexpected_search(*_args: Any, **_kwargs: Any) -> str:
        pytest.fail("same-version reconcile must not search the catalogue for author")

    manager.lookup_source_skill_author = _unexpected_search  # type: ignore[method-assign]

    result = asyncio.run(
        SkillPrebuiltSynchronizer(
            workspace, "svc", "bot", skill_manager=manager
        ).sync(_provider_reconcile_config(author="Template Author"))
    )

    assert result.ok is True, result.errors
    assert manager.list_skill_installations()[0]["author"] == "Ledger Author"


def test_same_version_reconcile_backfills_template_then_skill_md(tmp_path: Path) -> None:
    from jiuwenswarm.server.runtime.skill.skill_manager import SkillManager
    from jiuwenswarm.server.runtime.skill.skill_prebuilt import SkillPrebuiltSynchronizer

    workspace = tmp_path / "tenant_ws"
    manager = SkillManager(workspace_dir=str(workspace))
    _seed_provider_prebuilt(workspace, manager, skill_md_author="Package Author")

    async def _unexpected_search(*_args: Any, **_kwargs: Any) -> str:
        pytest.fail("same-version reconcile must not search the catalogue for author")

    manager.lookup_source_skill_author = _unexpected_search  # type: ignore[method-assign]
    synchronizer = SkillPrebuiltSynchronizer(
        workspace, "svc", "bot", skill_manager=manager
    )

    templated = asyncio.run(
        synchronizer.sync(_provider_reconcile_config(author="Template Author"))
    )
    assert templated.ok is True, templated.errors
    assert manager.list_skill_installations()[0]["author"] == "Template Author"

    workspace_b = tmp_path / "tenant_ws_md"
    manager_b = SkillManager(workspace_dir=str(workspace_b))
    _seed_provider_prebuilt(workspace_b, manager_b, skill_md_author="Package Author")
    manager_b.lookup_source_skill_author = _unexpected_search  # type: ignore[method-assign]
    md_only = asyncio.run(
        SkillPrebuiltSynchronizer(
            workspace_b, "svc", "bot", skill_manager=manager_b
        ).sync(_provider_reconcile_config())
    )
    assert md_only.ok is True, md_only.errors
    assert manager_b.list_skill_installations()[0]["author"] == "Package Author"


def test_workspace_state_failed_refresh_preserves_previous_record(
    tmp_path: Path,
) -> None:
    from jiuwenswarm.server.runtime.skill.skill_manager import SkillManager
    from jiuwenswarm.server.runtime.skill.skill_prebuilt import (
        AgentSkillPrebuiltConfig,
        SkillPrebuiltItem,
        SkillPrebuiltSynchronizer,
    )

    workspace = tmp_path / "tenant_ws"
    manager = SkillManager(workspace_dir=str(workspace))
    _write_managed_skill(workspace, "managed-skill")
    old = manager.record_skill_installation(
        name="managed-skill",
        source_type="prebuilt",
        origin="https://example.com/managed.zip",
        skill_id="asset-1",
        version="1.0.0",
    )
    manager.install_skill_sync = lambda *_args: {  # type: ignore[method-assign]
        "ok": False, "detail": "network failed"
    }
    # url 路径按 origin/package_url 决定是否刷新，同 URL 不会因 version 字段重下。
    config = AgentSkillPrebuiltConfig(
        agent_id="bot",
        service_id="svc",
        skills=[SkillPrebuiltItem(
            id="asset-1",
            version="2.0.0",
            source="https://example.com/managed-v2.zip",
        )],
    )

    result = asyncio.run(
        SkillPrebuiltSynchronizer(
            workspace, "svc", "bot", skill_manager=manager
        ).sync(config)
    )

    assert result.ok is False
    assert (workspace / "skills" / "managed-skill" / "SKILL.md").is_file()
    assert manager.list_skill_installations() == [old]
    assert result.enabled_skill_dirs == ["managed-skill"]


# ---------------------------------------------------------------------------
# 管理面 enabled 字段 + builtin 只填真空（不改写 prebuilt/user）
# ---------------------------------------------------------------------------

def test_parse_agent_skill_prebuilt_skips_disabled_items() -> None:
    """管理面禁用的模板项不得下发到租户；缺省 enabled 视为启用."""
    from jiuwenswarm.server.runtime.skill.skill_prebuilt import parse_agent_skill_prebuilt

    config = parse_agent_skill_prebuilt(
        "bot-1",
        "my-svc",
        [
            {
                "skill_id": "asset-disabled",
                "package_url": "https://example.com/disabled.zip",
                "enabled": False,
            },
            {
                "skill_id": "asset-enabled",
                "package_url": "https://example.com/enabled.zip",
                "enabled": True,
            },
            {
                "skill_id": "asset-default",
                "package_url": "https://example.com/default.zip",
            },
        ],
    )

    assert [item.id for item in config.skills] == ["asset-enabled", "asset-default"]
    assert [item.id for item in config.items_with_source] == [
        "asset-enabled",
        "asset-default",
    ]


def _prepare_builtin_repo(tmp_path: Path, name: str) -> Path:
    """构造仓库内置技能目录，返回可作 ``get_builtin_skills_dir()`` 的根路径."""
    builtin_root = tmp_path / "builtin_repo"
    skill_dir = builtin_root / name
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: builtin copy\n---\n# {name}\n",
        encoding="utf-8",
    )
    return builtin_root


def test_register_builtin_skills_does_not_flip_prebuilt(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """白名单 sync 已落 prebuilt 后，重启跑 builtin 登记不得改写其类型与实体."""
    from jiuwenswarm.server.runtime.skill import skill_manager as sm
    from jiuwenswarm.server.runtime.skill.skill_manager import SkillManager

    builtin_root = _prepare_builtin_repo(tmp_path, "shared-skill")
    monkeypatch.setattr(sm, "get_builtin_skills_dir", lambda: builtin_root)
    # 第一阶段：个人模式构造（builtin 登记不生效），模拟白名单 sync 落 prebuilt。
    monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)
    workspace = tmp_path / "tenant_ws"
    manager = SkillManager(workspace_dir=str(workspace))
    _write_managed_skill(workspace, "shared-skill")
    record = manager.record_skill_installation(
        name="shared-skill",
        source_type="prebuilt",
        origin="https://example.com/shared.zip",
        source="customer-skillhub",
        skill_id="asset-9",
        version="2.0.0",
    )

    # 第二阶段：企业模式重启（AgentManager 重建 → 新 SkillManager 构造）。
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    reloaded = SkillManager(workspace_dir=str(workspace))

    records = reloaded.list_skill_installations()
    assert len(records) == 1
    assert records[0]["source_type"] == "prebuilt"
    assert records[0]["skill_id"] == "asset-9"
    assert records[0]["installation_id"] == record["installation_id"]
    # 内置副本不得覆盖管理面下发的实体内容。
    skill_md = (workspace / "skills" / "shared-skill" / "SKILL.md").read_text(
        encoding="utf-8"
    )
    assert "description: managed" in skill_md
    assert "builtin copy" not in skill_md


def test_enterprise_startup_removes_only_builtin_installations(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """企业升级清理非白名单 builtin 时必须保留 prebuilt/user/未登记本地技能。"""
    from jiuwenswarm.server.runtime.skill import skill_manager as sm
    from jiuwenswarm.server.runtime.skill.skill_manager import SkillManager

    # 空内置目录：避免仓库真实的内置技能目录影响本用例。
    empty_builtin = tmp_path / "empty_builtin"
    empty_builtin.mkdir()
    monkeypatch.setattr(sm, "get_builtin_skills_dir", lambda: empty_builtin)

    monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)
    workspace = tmp_path / "tenant_ws"
    manager = SkillManager(workspace_dir=str(workspace))
    for name, source_type in (
        ("builtin-only", "builtin"),
        ("managed-skill", "prebuilt"),
        ("user-skill", "user"),
    ):
        _write_managed_skill(workspace, name)
        manager.record_skill_installation(
            name=name,
            source_type=source_type,
            source=source_type,
            origin=f"{source_type}:{name}",
        )
    # 改 frontmatter name 模拟「目录仍在、账本已清」后的未托管本地技能；
    # 登记身份以目录名为准，不能用 frontmatter name 覆盖目录名。
    (workspace / "skills" / "builtin-only" / "SKILL.md").write_text(
        "---\nname: manually-copied\ndescription: local\n---\n",
        encoding="utf-8",
    )

    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    reloaded = SkillManager(workspace_dir=str(workspace))

    records = {
        row["name"]: row["source_type"]
        for row in reloaded.list_skill_installations()
    }
    assert records == {"managed-skill": "prebuilt", "user-skill": "user"}
    assert {
        row["name"] for row in reloaded.get_local_skills()
    } == {"builtin-only"}
    assert (workspace / "skills" / "builtin-only" / "SKILL.md").is_file()
    assert (workspace / "skills" / "managed-skill" / "SKILL.md").is_file()
    assert (workspace / "skills" / "user-skill" / "SKILL.md").is_file()
    payload = asyncio.run(reloaded.handle_skills_list({}))
    assert all(
        item.get("source_type") != "builtin" and item.get("source") != "builtin"
        for item in payload["skills"]
    )


def test_enterprise_startup_installs_whitelist_builtins(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """企业启动时将自动安装名单内置复制进租户工作区，且不覆盖 prebuilt 同名技能。"""
    from jiuwenswarm.server.runtime.skill import skill_manager as sm
    from jiuwenswarm.server.runtime.skill.skill_manager import (
        SkillManager,
        _ENTERPRISE_BUILTIN_AUTO_INSTALL,
        _ENTERPRISE_CREATOR_BUILTIN_SKILLS,
        _ENTERPRISE_KNOWLEDGE_BUILTIN_SKILLS,
        _ENTERPRISE_OFFICE_BUILTIN_SKILLS,
    )

    creator_name = next(iter(_ENTERPRISE_CREATOR_BUILTIN_SKILLS))
    office_name = next(iter(_ENTERPRISE_OFFICE_BUILTIN_SKILLS))
    knowledge_name = next(iter(_ENTERPRISE_KNOWLEDGE_BUILTIN_SKILLS))
    other_auto = next(
        name
        for name in _ENTERPRISE_BUILTIN_AUTO_INSTALL
        if name not in {creator_name, office_name, knowledge_name}
    )
    builtin_root = tmp_path / "builtin_repo"
    for name in (
        creator_name,
        office_name,
        knowledge_name,
        other_auto,
        "not-whitelisted",
    ):
        skill_dir = builtin_root / name
        skill_dir.mkdir(parents=True)
        (skill_dir / "SKILL.md").write_text(
            f"---\nname: {name}\ndescription: builtin copy\n---\n# {name}\n",
            encoding="utf-8",
        )
    monkeypatch.setattr(sm, "get_builtin_skills_dir", lambda: builtin_root)

    monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)
    workspace = tmp_path / "tenant_ws"
    manager = SkillManager(workspace_dir=str(workspace))
    _write_managed_skill(workspace, creator_name)
    manager.record_skill_installation(
        name=creator_name,
        source_type="prebuilt",
        origin="https://example.com/prebuilt.zip",
        source="customer-skillhub",
    )

    # 未设置开关：保持默认的自动安装。
    monkeypatch.delenv(_SKIP_BUILTIN_AUTO_INSTALL_ENV, raising=False)
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    reloaded = SkillManager(workspace_dir=str(workspace))

    records = {
        row["name"]: row["source_type"]
        for row in reloaded.list_skill_installations()
    }
    assert records[creator_name] == "prebuilt"
    assert records[office_name] == "builtin"
    assert records[knowledge_name] == "builtin"
    assert records[other_auto] == "builtin"
    assert "not-whitelisted" not in records
    assert (workspace / "skills" / office_name / "SKILL.md").is_file()
    assert "builtin copy" in (
        workspace / "skills" / office_name / "SKILL.md"
    ).read_text(encoding="utf-8")
    assert "description: managed" in (
        workspace / "skills" / creator_name / "SKILL.md"
    ).read_text(encoding="utf-8")

    payload = asyncio.run(reloaded.handle_skills_list({}))
    by_name = {item["name"]: item for item in payload["skills"]}
    assert by_name[office_name]["source_type"] == "builtin"
    assert by_name[knowledge_name]["source_type"] == "builtin"
    assert by_name[creator_name]["source_type"] == "prebuilt"


def test_enterprise_startup_keeps_installed_whitelist_builtins(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """设置开关后企业启动时不再自动安装名单内置；已装的保留，且不覆盖 prebuilt 同名技能。"""
    from jiuwenswarm.server.runtime.skill import skill_manager as sm
    from jiuwenswarm.server.runtime.skill.skill_manager import (
        SkillManager,
        _ENTERPRISE_BUILTIN_AUTO_INSTALL,
        _ENTERPRISE_CREATOR_BUILTIN_SKILLS,
        _ENTERPRISE_KNOWLEDGE_BUILTIN_SKILLS,
        _ENTERPRISE_OFFICE_BUILTIN_SKILLS,
    )

    creator_name = next(iter(_ENTERPRISE_CREATOR_BUILTIN_SKILLS))
    office_name = next(iter(_ENTERPRISE_OFFICE_BUILTIN_SKILLS))
    knowledge_name = next(iter(_ENTERPRISE_KNOWLEDGE_BUILTIN_SKILLS))
    other_auto = next(
        name
        for name in _ENTERPRISE_BUILTIN_AUTO_INSTALL
        if name not in {creator_name, office_name, knowledge_name}
    )
    builtin_root = tmp_path / "builtin_repo"
    for name in (
        creator_name,
        office_name,
        knowledge_name,
        other_auto,
        "not-whitelisted",
    ):
        skill_dir = builtin_root / name
        skill_dir.mkdir(parents=True)
        (skill_dir / "SKILL.md").write_text(
            f"---\nname: {name}\ndescription: builtin copy\n---\n# {name}\n",
            encoding="utf-8",
        )
    monkeypatch.setattr(sm, "get_builtin_skills_dir", lambda: builtin_root)

    monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)
    workspace = tmp_path / "tenant_ws"
    manager = SkillManager(workspace_dir=str(workspace))
    _write_managed_skill(workspace, creator_name)
    manager.record_skill_installation(
        name=creator_name,
        source_type="prebuilt",
        origin="https://example.com/prebuilt.zip",
        source="customer-skillhub",
    )
    # 旧版本自动安装留下的两份名单内置副本。
    for name in (office_name, knowledge_name):
        _write_managed_skill(workspace, name)
        manager.record_skill_installation(
            name=name,
            source_type="builtin",
            source="builtin",
            origin=f"builtin:{name}",
        )

    monkeypatch.setenv(_SKIP_BUILTIN_AUTO_INSTALL_ENV, "1")
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    reloaded = SkillManager(workspace_dir=str(workspace))

    records = {
        row["name"]: row["source_type"]
        for row in reloaded.list_skill_installations()
    }
    assert records[creator_name] == "prebuilt"
    assert records[office_name] == "builtin"
    assert records[knowledge_name] == "builtin"
    assert other_auto not in records
    assert "not-whitelisted" not in records
    assert not (workspace / "skills" / other_auto).exists()
    assert (workspace / "skills" / office_name / "SKILL.md").is_file()
    assert "description: managed" in (
        workspace / "skills" / creator_name / "SKILL.md"
    ).read_text(encoding="utf-8")

    payload = asyncio.run(reloaded.handle_skills_list({}))
    by_name = {item["name"]: item for item in payload["skills"]}
    assert by_name[office_name]["source_type"] == "builtin"
    assert by_name[knowledge_name]["source_type"] == "builtin"
    assert by_name[creator_name]["source_type"] == "prebuilt"


def test_enterprise_startup_installs_whitelist_from_catalog_capabilities(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """真实包布局：内置技能在 workswarm-builtin/references/capabilities/ 下。"""
    from jiuwenswarm.server.runtime.skill import skill_manager as sm
    from jiuwenswarm.server.runtime.skill.skill_manager import (
        SkillManager,
        _BUILTIN_CATALOG_CAPABILITIES,
        _BUILTIN_CATALOG_NAME,
        _ENTERPRISE_BUILTIN_AUTO_INSTALL,
        _ENTERPRISE_CREATOR_BUILTIN_SKILLS,
        _ENTERPRISE_KNOWLEDGE_BUILTIN_SKILLS,
        _ENTERPRISE_OFFICE_BUILTIN_SKILLS,
    )

    # 固定抽样，避免 frozenset 迭代顺序导致断言名不稳定。
    creator_name = "skill-creator"
    office_name = "docx-pro"
    knowledge_name = "llm-wiki"
    assert creator_name in _ENTERPRISE_CREATOR_BUILTIN_SKILLS
    assert office_name in _ENTERPRISE_OFFICE_BUILTIN_SKILLS
    assert knowledge_name in _ENTERPRISE_KNOWLEDGE_BUILTIN_SKILLS
    caps_root = (
        tmp_path / "builtin_repo" / _BUILTIN_CATALOG_NAME
    ).joinpath(*_BUILTIN_CATALOG_CAPABILITIES)
    # 写入完整自动安装名单，覆盖 sync 循环；另加非白名单对照。
    for name in sorted(_ENTERPRISE_BUILTIN_AUTO_INSTALL | {"not-whitelisted"}):
        skill_dir = caps_root / name
        skill_dir.mkdir(parents=True)
        (skill_dir / "SKILL.md").write_text(
            f"---\nname: {name}\ndescription: catalog capability\n---\n# {name}\n",
            encoding="utf-8",
        )
    # 目录 Skill 本体也要有 SKILL.md，模拟真实 catalog。
    catalog = tmp_path / "builtin_repo" / _BUILTIN_CATALOG_NAME
    (catalog / "SKILL.md").write_text(
        "---\nname: workswarm-builtin\ndescription: catalog\n---\n# catalog\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(sm, "get_builtin_skills_dir", lambda: tmp_path / "builtin_repo")
    # 未设置开关：保持默认的自动安装。
    monkeypatch.delenv(_SKIP_BUILTIN_AUTO_INSTALL_ENV, raising=False)
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")

    workspace = tmp_path / "tenant_ws"
    manager = SkillManager(workspace_dir=str(workspace))

    records = {
        row["name"]: row["source_type"]
        for row in manager.list_skill_installations()
    }
    assert records[creator_name] == "builtin"
    assert records[office_name] == "builtin"
    assert records[knowledge_name] == "builtin"
    assert "not-whitelisted" not in records
    assert _BUILTIN_CATALOG_NAME not in records
    assert (workspace / "skills" / office_name / "SKILL.md").is_file()
    assert "catalog capability" in (
        workspace / "skills" / office_name / "SKILL.md"
    ).read_text(encoding="utf-8")

    payload = asyncio.run(manager.handle_skills_list({}))
    by_name = {item["name"]: item for item in payload["skills"]}
    assert by_name[office_name]["source_type"] == "builtin"
    assert by_name[creator_name]["source_type"] == "builtin"


@pytest.mark.parametrize(
    ("switch_value", "auto_install"),
    [
        (None, True),
        ("", True),
        ("0", True),
        ("false", True),
        ("no", True),
        ("off", True),
        ("1", False),
        ("true", False),
        ("yes", False),
        ("on", False),
        ("enabled", False),
    ],
    ids=["unset", "empty", "0", "false", "no", "off", "1", "true", "yes", "on", "enabled"],
)
def test_enterprise_startup_builtin_auto_install_switch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    switch_value: str | None,
    auto_install: bool,
) -> None:
    """真实包布局：开关取肯定值时启动不拷内置；未设置或其他取值与默认一致，照旧拷进工作区。"""
    from jiuwenswarm.server.runtime.skill import skill_manager as sm
    from jiuwenswarm.server.runtime.skill.skill_manager import (
        SkillManager,
        _BUILTIN_CATALOG_CAPABILITIES,
        _BUILTIN_CATALOG_NAME,
        _ENTERPRISE_BUILTIN_AUTO_INSTALL,
    )

    # 固定抽样，避免 frozenset 迭代顺序导致断言名不稳定。
    sampled = ("skill-creator", "docx-pro", "llm-wiki")
    assert set(sampled) <= _ENTERPRISE_BUILTIN_AUTO_INSTALL
    caps_root = (
        tmp_path / "builtin_repo" / _BUILTIN_CATALOG_NAME
    ).joinpath(*_BUILTIN_CATALOG_CAPABILITIES)
    # 写入完整名单，另加一个非名单技能作对照。
    for name in sorted(_ENTERPRISE_BUILTIN_AUTO_INSTALL | {"not-whitelisted"}):
        skill_dir = caps_root / name
        skill_dir.mkdir(parents=True)
        (skill_dir / "SKILL.md").write_text(
            f"---\nname: {name}\ndescription: catalog capability\n---\n# {name}\n",
            encoding="utf-8",
        )
    # 目录 Skill 本体也要有 SKILL.md，模拟真实 catalog。
    catalog = tmp_path / "builtin_repo" / _BUILTIN_CATALOG_NAME
    (catalog / "SKILL.md").write_text(
        "---\nname: workswarm-builtin\ndescription: catalog\n---\n# catalog\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(sm, "get_builtin_skills_dir", lambda: tmp_path / "builtin_repo")
    if switch_value is None:
        monkeypatch.delenv(_SKIP_BUILTIN_AUTO_INSTALL_ENV, raising=False)
    else:
        monkeypatch.setenv(_SKIP_BUILTIN_AUTO_INSTALL_ENV, switch_value)
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")

    workspace = tmp_path / "tenant_ws"
    manager = SkillManager(workspace_dir=str(workspace))

    assert bool(manager.list_skill_installations()) is auto_install
    for name in sampled:
        assert (workspace / "skills" / name).exists() is auto_install, name
    assert not (workspace / "skills" / "not-whitelisted").exists()
    assert bool(asyncio.run(manager.handle_skills_list({}))["skills"]) is auto_install


def test_workspace_state_cleanup_removes_only_prebuilt(tmp_path: Path) -> None:
    from jiuwenswarm.server.runtime.skill.skill_manager import SkillManager
    from jiuwenswarm.server.runtime.skill.skill_prebuilt import (
        AgentSkillPrebuiltConfig,
        SkillPrebuiltSynchronizer,
    )

    workspace = tmp_path / "tenant_ws"
    manager = SkillManager(workspace_dir=str(workspace))
    for name, source_type in (("managed-skill", "prebuilt"), ("user-skill", "user")):
        _write_managed_skill(workspace, name)
        manager.record_skill_installation(
            name=name,
            source_type=source_type,
            origin=f"https://example.com/{name}.zip",
        )

    result = asyncio.run(
        SkillPrebuiltSynchronizer(
            workspace, "svc", "bot", skill_manager=manager
        ).sync(AgentSkillPrebuiltConfig(agent_id="bot", service_id="svc"))
    )

    assert result.ok is True
    assert not (workspace / "skills" / "managed-skill").exists()
    assert (workspace / "skills" / "user-skill" / "SKILL.md").is_file()
    assert [row["name"] for row in manager.list_skill_installations()] == ["user-skill"]
    assert result.enabled_skill_dirs == ["user-skill"]
