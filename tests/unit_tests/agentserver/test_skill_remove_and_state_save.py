"""Regression tests for #8020.

Three write paths used to report success while the underlying delete or
persist actually failed:

1. ``handle_skills_marketplace_remove`` set ``cache_removed=True`` whenever
   ``_safe_rmtree`` did not raise, but that helper returns ``False`` on
   failure instead of raising.
2. ``_save_state`` returned ``None`` and swallowed write errors, so callers
   could not tell the ledger never reached disk.
3. ``remove_skill_installation_entity`` dropped the ``_safe_rmtree`` result and
   then removed the ledger entry anyway, so a prebuilt skill whose directory
   was still locked silently vanished from the ledger.

Each test fails on the pre-fix code and passes afterwards.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from jiuwenswarm.server.runtime.skill import skill_manager as sm
from jiuwenswarm.server.runtime.skill.skill_manager import (
    ERROR_SKILL_REMOVE_FAILED,
    ERROR_SKILL_STATE_SAVE_FAILED,
    SkillEntityRemoveError,
    SkillManager,
)


def _write_skill(workspace: Path, name: str) -> Path:
    skill_dir = workspace / "skills" / name
    skill_dir.mkdir(parents=True, exist_ok=True)
    (skill_dir / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: regression\n---\n# {name}\n",
        encoding="utf-8",
    )
    return skill_dir


@pytest.fixture
def manager(tmp_path: Path) -> SkillManager:
    return SkillManager(workspace_dir=str(tmp_path / "workspace"))


# --------------------------------------------------------------------------- #
# 1. marketplace cache removal
# --------------------------------------------------------------------------- #


def test_marketplace_remove_reports_failure_when_cache_rmtree_fails(
    manager: SkillManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A locked cache directory must not be reported as removed."""
    asyncio.run(manager.handle_skills_marketplace_add(
        {"name": "mkt", "url": "https://example.invalid/mkt.git"},
    ))
    # Pretend the cache directory exists and cannot be deleted.
    monkeypatch.setattr(sm, "_exists_long", lambda _p: True)
    monkeypatch.setattr(sm, "_is_dir_long", lambda _p: True)
    monkeypatch.setattr(sm, "_safe_rmtree", lambda _p: False)

    result = asyncio.run(
        manager.handle_skills_marketplace_remove({"name": "mkt", "remove_cache": True})
    )

    assert result["success"] is False
    assert result["cache_removed"] is False
    assert result["error_code"] == ERROR_SKILL_REMOVE_FAILED
    # The record must survive so the user can retry after unlocking the file.
    assert [m["name"] for m in manager._get_marketplaces()] == ["mkt"]


def test_marketplace_remove_succeeds_and_removes_record(
    manager: SkillManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The happy path still deletes the cache and the record."""
    asyncio.run(manager.handle_skills_marketplace_add(
        {"name": "mkt", "url": "https://example.invalid/mkt.git"},
    ))
    monkeypatch.setattr(sm, "_exists_long", lambda _p: True)
    monkeypatch.setattr(sm, "_is_dir_long", lambda _p: True)
    monkeypatch.setattr(sm, "_safe_rmtree", lambda _p: True)

    result = asyncio.run(
        manager.handle_skills_marketplace_remove({"name": "mkt", "remove_cache": True})
    )

    assert result["success"] is True
    assert result["cache_removed"] is True
    assert manager._get_marketplaces() == []


def test_marketplace_remove_without_cache_still_removes_record(
    manager: SkillManager,
) -> None:
    """``remove_cache=False`` keeps the old behaviour: record only."""
    asyncio.run(manager.handle_skills_marketplace_add(
        {"name": "mkt", "url": "https://example.invalid/mkt.git"},
    ))

    result = asyncio.run(
        manager.handle_skills_marketplace_remove({"name": "mkt", "remove_cache": False})
    )

    assert result["success"] is True
    assert result["cache_removed"] is False
    assert manager._get_marketplaces() == []


# --------------------------------------------------------------------------- #
# 2. state persistence
# --------------------------------------------------------------------------- #


def test_save_state_returns_false_when_replace_fails(
    manager: SkillManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failed atomic replace must be visible to the caller."""

    def _boom(*_args: object, **_kwargs: object) -> None:
        raise PermissionError("state file is locked")

    monkeypatch.setattr(sm.os, "replace", _boom)

    assert manager._save_state() is False


def test_save_state_returns_true_on_success(manager: SkillManager) -> None:
    assert manager._save_state() is True


def test_set_skill_enabled_reports_persist_failure(
    manager: SkillManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``set_skill_enabled`` must surface a failed write instead of ``None``."""
    monkeypatch.setattr(sm.os, "replace", lambda *_a, **_k: (_ for _ in ()).throw(
        PermissionError("locked")
    ))

    assert manager.set_skill_enabled("demo", True) is False


def test_toggle_skill_returns_error_when_state_cannot_be_persisted(
    manager: SkillManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A toggle whose ledger write failed must not answer ``success=True``."""
    _write_skill(manager._skills_dir.parent, "demo")
    monkeypatch.setattr(sm.os, "replace", lambda *_a, **_k: (_ for _ in ()).throw(
        PermissionError("locked")
    ))

    result = manager._toggle_skill_body({"name": "demo", "enabled": True})

    assert result["success"] is False
    assert result["error_code"] == ERROR_SKILL_STATE_SAVE_FAILED


def test_marketplace_add_reports_error_when_state_cannot_be_persisted(
    manager: SkillManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sm.os, "replace", lambda *_a, **_k: (_ for _ in ()).throw(
        PermissionError("locked")
    ))

    result = asyncio.run(manager.handle_skills_marketplace_add(
        {"name": "mkt", "url": "https://example.invalid/mkt.git"},
    ))

    assert result["success"] is False
    assert result["error_code"] == ERROR_SKILL_STATE_SAVE_FAILED


# --------------------------------------------------------------------------- #
# 3. prebuilt entity removal
# --------------------------------------------------------------------------- #


def test_remove_skill_installation_entity_raises_when_directory_survives(
    manager: SkillManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A locked skill directory must abort before the ledger entry is dropped."""
    workspace = manager._skills_dir.parent
    _write_skill(workspace, "prebuilt-x")
    manager.record_skill_installation(
        name="prebuilt-x",
        source_type="prebuilt",
        origin="builtin:prebuilt-x",
    )
    monkeypatch.setattr(manager, "_remove_skill_copies", lambda _p: False)

    with pytest.raises(SkillEntityRemoveError):
        manager.remove_skill_installation_entity(
            name="prebuilt-x",
            origin="builtin:prebuilt-x",
            expected_source_type="prebuilt",
        )

    # Ledger and directory must both survive so a retry can still work.
    assert (workspace / "skills" / "prebuilt-x").is_dir()
    assert any(
        record.get("name") == "prebuilt-x"
        for record in manager.list_skill_installations()
    )


def test_remove_skill_installation_entity_succeeds_when_directory_removed(
    manager: SkillManager,
) -> None:
    workspace = manager._skills_dir.parent
    _write_skill(workspace, "prebuilt-y")
    manager.record_skill_installation(
        name="prebuilt-y",
        source_type="prebuilt",
        origin="builtin:prebuilt-y",
    )

    assert manager.remove_skill_installation_entity(
        name="prebuilt-y",
        origin="builtin:prebuilt-y",
        expected_source_type="prebuilt",
    ) is True

    assert not (workspace / "skills" / "prebuilt-y").exists()
    assert manager.list_skill_installations() == []


def test_prebuilt_sync_marks_item_failed_when_removal_raises(
    manager: SkillManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The synchronizer must record a failure, not a silent skip."""
    from jiuwenswarm.server.runtime.skill.skill_prebuilt import (
        SkillPrebuiltSynchronizer,
        SkillPrebuiltSyncResult,
    )

    workspace = manager._skills_dir.parent
    _write_skill(workspace, "prebuilt-z")
    manager.record_skill_installation(
        name="prebuilt-z",
        source_type="prebuilt",
        origin="builtin:prebuilt-z",
    )
    # The real ``remove_skill_installation_entity`` must raise because the
    # directory copy cannot be removed.  Stubbing the entity method itself
    # would hide a regression that turns the raise back into ``False``.
    monkeypatch.setattr(manager, "_remove_skill_copies", lambda _p: False)

    sync = SkillPrebuiltSynchronizer(
        workspace,
        service_id="svc",
        agent_id="agent",
        skill_manager=manager,
    )
    result = SkillPrebuiltSyncResult()

    asyncio.run(sync._remove_prebuilt_not_in_template(
        {"prebuilt-z": {"source_type": "prebuilt", "origin": "builtin:prebuilt-z"}},
        set(),
        result,
    ))

    assert [item.get("skill_name") for item in result.failed] == ["prebuilt-z"]
    assert result.failed[0]["error_code"] == "remove_failed"
    assert result.succeeded == []


# --------------------------------------------------------------------------- #
# 4. rollback and retry after persistence failures
# --------------------------------------------------------------------------- #


def test_marketplace_remove_does_not_delete_unregistered_cache(
    manager: SkillManager,
) -> None:
    """An unregistered name must not remove a same-named cache directory."""
    cache_dir = manager._marketplace_dir / "ghost"
    cache_dir.mkdir(parents=True, exist_ok=True)
    marker = cache_dir / "repo"
    marker.mkdir()

    result = asyncio.run(
        manager.handle_skills_marketplace_remove(
            {"name": "ghost", "remove_cache": True}
        )
    )

    assert result["success"] is False
    assert "不存在" in result["detail"]
    assert marker.is_dir()


def test_marketplace_remove_rolls_back_and_can_retry(
    manager: SkillManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failed ledger write must keep the record available for a retry."""
    asyncio.run(manager.handle_skills_marketplace_add(
        {"name": "mkt", "url": "https://example.invalid/mkt.git"},
    ))
    original_replace = sm.os.replace
    monkeypatch.setattr(
        sm.os,
        "replace",
        lambda *_a, **_k: (_ for _ in ()).throw(PermissionError("locked")),
    )

    result = asyncio.run(
        manager.handle_skills_marketplace_remove(
            {"name": "mkt", "remove_cache": False}
        )
    )

    assert result["success"] is False
    assert result["error_code"] == ERROR_SKILL_STATE_SAVE_FAILED
    assert [m["name"] for m in manager._get_marketplaces()] == ["mkt"]

    monkeypatch.setattr(sm.os, "replace", original_replace)
    retry = asyncio.run(
        manager.handle_skills_marketplace_remove(
            {"name": "mkt", "remove_cache": False}
        )
    )

    assert retry["success"] is True
    assert manager._get_marketplaces() == []


def test_marketplace_add_rolls_back_and_can_retry(
    manager: SkillManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failed add must not leave a record that blocks the retry."""
    original_replace = sm.os.replace
    monkeypatch.setattr(
        sm.os,
        "replace",
        lambda *_a, **_k: (_ for _ in ()).throw(PermissionError("locked")),
    )

    result = asyncio.run(manager.handle_skills_marketplace_add(
        {"name": "mkt", "url": "https://example.invalid/mkt.git"},
    ))

    assert result["success"] is False
    assert result["error_code"] == ERROR_SKILL_STATE_SAVE_FAILED
    assert manager._get_marketplaces() == []

    monkeypatch.setattr(sm.os, "replace", original_replace)
    retry = asyncio.run(manager.handle_skills_marketplace_add(
        {"name": "mkt", "url": "https://example.invalid/mkt.git"},
    ))

    assert retry["success"] is True
    assert [m["name"] for m in manager._get_marketplaces()] == ["mkt"]


def test_set_skill_enabled_rolls_back_on_save_failure(
    manager: SkillManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failed toggle must not change the in-memory enabled flag."""
    original_replace = sm.os.replace
    monkeypatch.setattr(
        sm.os,
        "replace",
        lambda *_a, **_k: (_ for _ in ()).throw(PermissionError("locked")),
    )

    assert manager.set_skill_enabled("demo", False) is False
    assert manager.get_skill_enabled("demo") is True
    assert "demo" not in manager._state.get("skill_configs", {})

    monkeypatch.setattr(sm.os, "replace", original_replace)
    assert manager.set_skill_enabled("demo", False) is True
    assert manager.get_skill_enabled("demo") is False


def test_remove_skill_installation_rolls_back_on_save_failure(
    manager: SkillManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failed ledger write must leave the record available for a retry."""
    manager.record_skill_installation(
        name="demo",
        source_type="user",
        origin="local:demo",
    )
    original_replace = sm.os.replace
    monkeypatch.setattr(
        sm.os,
        "replace",
        lambda *_a, **_k: (_ for _ in ()).throw(PermissionError("locked")),
    )

    assert manager.remove_skill_installation(
        name="demo",
        origin="local:demo",
        expected_source_type="user",
    ) is False
    assert any(
        record.get("name") == "demo"
        for record in manager.list_skill_installations()
    )

    monkeypatch.setattr(sm.os, "replace", original_replace)
    assert manager.remove_skill_installation(
        name="demo",
        origin="local:demo",
        expected_source_type="user",
    ) is True
    assert manager.list_skill_installations() == []


def test_remove_skill_installation_entity_raises_when_ledger_save_fails(
    manager: SkillManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A removed directory must not outlive a failed ledger write."""
    workspace = manager._skills_dir.parent
    _write_skill(workspace, "prebuilt-ledger")
    manager.record_skill_installation(
        name="prebuilt-ledger",
        source_type="prebuilt",
        origin="builtin:prebuilt-ledger",
    )
    original_replace = sm.os.replace
    monkeypatch.setattr(
        sm.os,
        "replace",
        lambda *_a, **_k: (_ for _ in ()).throw(PermissionError("locked")),
    )

    with pytest.raises(SkillEntityRemoveError):
        manager.remove_skill_installation_entity(
            name="prebuilt-ledger",
            origin="builtin:prebuilt-ledger",
            expected_source_type="prebuilt",
        )

    assert not (workspace / "skills" / "prebuilt-ledger").exists()
    assert any(
        record.get("name") == "prebuilt-ledger"
        for record in manager.list_skill_installations()
    )

    monkeypatch.setattr(sm.os, "replace", original_replace)
    assert manager.remove_skill_installation_entity(
        name="prebuilt-ledger",
        origin="builtin:prebuilt-ledger",
        expected_source_type="prebuilt",
    ) is True
    assert manager.list_skill_installations() == []


def test_marketplace_toggle_reports_persist_failure_and_rolls_back(
    manager: SkillManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failed ledger write must not leave the toggle flipped in memory."""
    assert manager._add_marketplace(
        {"name": "mkt", "url": "https://example.invalid/mkt.git", "enabled": True}
    ) is True
    original_replace = sm.os.replace
    monkeypatch.setattr(
        sm.os,
        "replace",
        lambda *_a, **_k: (_ for _ in ()).throw(PermissionError("locked")),
    )

    result = asyncio.run(
        manager.handle_skills_marketplace_toggle({"name": "mkt", "enabled": False})
    )

    assert result["success"] is False
    assert result["error_code"] == ERROR_SKILL_STATE_SAVE_FAILED
    assert manager._get_marketplaces()[0]["enabled"] is True

    monkeypatch.setattr(sm.os, "replace", original_replace)
    retry = asyncio.run(
        manager.handle_skills_marketplace_toggle({"name": "mkt", "enabled": False})
    )
    assert retry["success"] is True
    assert manager._get_marketplaces()[0]["enabled"] is False


def test_plugin_disable_reports_save_failure_instead_of_missing(
    manager: SkillManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A save failure for an existing plugin must not say "not found"."""
    manager.record_skill_installation(
        name="plugin-a",
        source_type="user",
        origin="local:plugin-a",
    )
    original_replace = sm.os.replace
    monkeypatch.setattr(
        sm.os,
        "replace",
        lambda *_a, **_k: (_ for _ in ()).throw(PermissionError("locked")),
    )

    result = asyncio.run(manager.handle_plugins_disable({"name": "plugin-a"}))

    assert result["success"] is False
    assert result["error_code"] == ERROR_SKILL_STATE_SAVE_FAILED
    assert "未找到插件" not in result["detail"]
    record = next(
        item for item in manager.list_skill_installations()
        if item.get("name") == "plugin-a"
    )
    assert record.get("enabled") is True

    monkeypatch.setattr(sm.os, "replace", original_replace)
    retry = asyncio.run(manager.handle_plugins_disable({"name": "plugin-a"}))
    assert retry["success"] is True
    record = next(
        item for item in manager.list_skill_installations()
        if item.get("name") == "plugin-a"
    )
    assert record.get("enabled") is False


def test_plugin_enable_missing_still_reports_not_found(
    manager: SkillManager,
) -> None:
    result = asyncio.run(manager.handle_plugins_enable({"name": "missing"}))

    assert result["success"] is False
    assert "未找到插件" in result["detail"]
    assert "error_code" not in result
