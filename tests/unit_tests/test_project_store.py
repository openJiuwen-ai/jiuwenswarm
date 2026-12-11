# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest


@pytest.fixture()
def project_store_dir(tmp_path, monkeypatch):
    root = tmp_path / "agent"
    root.mkdir()
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.session.project_store.get_agent_root_dir",
        lambda: root,
    )
    from jiuwenswarm.server.runtime.session import project_store
    project_store.invalidate_cache()
    return root


def _read_projects(path: Path) -> list[dict]:
    p = path / "projects.json"
    if not p.exists():
        return []
    return json.loads(p.read_text(encoding="utf-8")).get("projects", [])


class TestCreateProject:
    @staticmethod
    def test_create_persists_and_get_by_id(project_store_dir):
        from jiuwenswarm.server.runtime.session.project_store import (
            create_project, get_project_by_id,
        )

        proj = create_project("我的应用", "E:\\projA")
        assert proj.project_id.startswith("proj_")
        assert proj.name == "我的应用"
        assert proj.project_dir == "E:\\projA"
        assert proj.hidden is False
        assert proj.pinned is False
        assert proj.pin_order == 0

        records = _read_projects(project_store_dir)
        assert len(records) == 1
        assert records[0]["project_id"] == proj.project_id

        found = get_project_by_id(proj.project_id, cache_bust=True)
        assert found is not None
        assert found.name == "我的应用"

    @staticmethod
    def test_get_by_id_returns_none_for_missing(project_store_dir):
        from jiuwenswarm.server.runtime.session.project_store import get_project_by_id

        assert get_project_by_id("proj_nope", cache_bust=True) is None

    @staticmethod
    def test_get_by_dir_finds_project(project_store_dir):
        from jiuwenswarm.server.runtime.session.project_store import (
            create_project, save_project, get_project_by_dir,
        )

        proj = create_project("P1", "E:\\path1")
        save_project(proj)

        found = get_project_by_dir("E:\\path1", cache_bust=True)
        assert found is not None
        assert found.project_id == proj.project_id

    @staticmethod
    def test_get_by_dir_returns_none_for_missing(project_store_dir):
        from jiuwenswarm.server.runtime.session.project_store import get_project_by_dir

        assert get_project_by_dir("E:\\nope", cache_bust=True) is None


class TestSaveProject:
    @staticmethod
    def test_update_existing_fields(project_store_dir):
        from jiuwenswarm.server.runtime.session.project_store import (
            create_project, save_project, get_project_by_id,
        )

        proj = create_project("P", "E:\\p")
        proj.name = "renamed"
        proj.pinned = True
        proj.pin_order = 5
        save_project(proj)

        found = get_project_by_id(proj.project_id, cache_bust=True)
        assert found.name == "renamed"
        assert found.pinned is True
        assert found.pin_order == 5

    @staticmethod
    def test_save_appends_when_id_not_found(project_store_dir):
        from jiuwenswarm.server.runtime.session.project_store import (
            save_project, get_project_by_id, Project,
        )

        proj = Project(project_id="proj_manual", name="M", project_dir="E:\\m")
        save_project(proj)

        found = get_project_by_id("proj_manual", cache_bust=True)
        assert found is not None
        assert found.name == "M"
        assert found.project_dir == "E:\\m"


class TestListProjects:
    @staticmethod
    def test_list_includes_all_projects(project_store_dir):
        from jiuwenswarm.server.runtime.session.project_store import (
            create_project, save_project, list_projects,
        )

        p1 = create_project("P1", "E:\\p1")
        p2 = create_project("P2", "E:\\p2")
        save_project(p2)

        visible = list_projects(cache_bust=True)
        ids = [p.project_id for p in visible]
        assert p1.project_id in ids
        assert p2.project_id in ids

    @staticmethod
    def test_legacy_list_flag_does_not_change_results(project_store_dir):
        from jiuwenswarm.server.runtime.session.project_store import (
            create_project, save_project, list_projects,
        )

        p1 = create_project("P1", "E:\\p1")
        p2 = create_project("P2", "E:\\p2")
        save_project(p2)

        all_proj = list_projects(include_hidden=True, cache_bust=True)
        ids = [p.project_id for p in all_proj]
        assert p1.project_id in ids
        assert p2.project_id in ids


class TestCronProjectResolution:
    @staticmethod
    def test_resolve_cron_project_id_bypasses_stale_cache(project_store_dir, tmp_path):
        from jiuwenswarm.server.runtime.session.project_store import (
            list_projects,
            resolve_cron_project_id,
        )

        assert list_projects() == []
        project_dir = str(tmp_path / "project-a")
        projects_file = project_store_dir / "projects.json"
        projects_file.write_text(
            json.dumps(
                {
                    "projects": [
                        {
                            "project_id": "proj_external",
                            "name": "external",
                            "project_dir": project_dir,
                            "hidden": False,
                        }
                    ]
                }
            ),
            encoding="utf-8",
        )

        assert resolve_cron_project_id(project_dir) == "proj_external"


class TestPinReindex:
    @staticmethod
    def test_reindex_compact_after_unpin(project_store_dir):
        from jiuwenswarm.server.runtime.session.project_store import (
            create_project, save_project, reindex_project_pin_orders,
            list_projects,
        )

        p1 = create_project("P1", "E:\\p1")
        p2 = create_project("P2", "E:\\p2")
        p3 = create_project("P3", "E:\\p3")
        for p, order in [(p1, 1), (p2, 2), (p3, 3)]:
            p.pinned = True
            p.pin_order = order
            save_project(p)

        p2.pinned = False
        p2.pin_order = 0
        save_project(p2)
        reindex_project_pin_orders()

        all_proj = {p.project_id: p for p in list_projects(include_hidden=True, cache_bust=True)}
        pinned = sorted([p for p in all_proj.values() if p.pinned], key=lambda x: x.pin_order)
        assert [p.pin_order for p in pinned] == [1, 2]
        assert all_proj[p2.project_id].pin_order == 0
        assert all_proj[p2.project_id].pinned is False

    @staticmethod
    def test_reindex_no_gap_on_repeated_toggle(project_store_dir):
        from jiuwenswarm.server.runtime.session.project_store import (
            create_project, save_project, reindex_project_pin_orders,
            list_projects,
        )

        p1 = create_project("P1", "E:\\p1")
        p2 = create_project("P2", "E:\\p2")

        for _ in range(3):
            p1.pinned = True
            p1.pin_order = 0
            save_project(p1)
            p2.pinned = True
            p2.pin_order = 0
            save_project(p2)
            reindex_project_pin_orders()
            p1.pinned = False
            p1.pin_order = 0
            save_project(p1)
            reindex_project_pin_orders()

        all_proj = list_projects(include_hidden=True, cache_bust=True)
        pinned = [p for p in all_proj if p.pinned]
        assert len(pinned) == 1
        assert pinned[0].project_id == p2.project_id
        assert pinned[0].pin_order == 1

    @staticmethod
    def test_reindex_unpinned_gets_zero(project_store_dir):
        from jiuwenswarm.server.runtime.session.project_store import (
            create_project, save_project, reindex_project_pin_orders,
            list_projects,
        )

        p1 = create_project("P1", "E:\\p1")
        p2 = create_project("P2", "E:\\p2")
        p2.pinned = True
        p2.pin_order = 1
        save_project(p2)
        p1.pin_order = 99
        save_project(p1)

        reindex_project_pin_orders()
        all_proj = {p.project_id: p for p in list_projects(include_hidden=True, cache_bust=True)}
        assert all_proj[p1.project_id].pin_order == 0
        assert all_proj[p2.project_id].pin_order == 1


class TestCreateProjectChecked:
    @staticmethod
    def test_create_new_returns_not_restored(project_store_dir):
        from jiuwenswarm.server.runtime.session.project_store import (
            create_project_checked,
        )

        proj, restored = create_project_checked("P", "E:\\p")
        assert proj.project_id.startswith("proj_")
        assert restored is False
        assert proj.name == "P"
        assert proj.project_dir == "E:\\p"


    @staticmethod
    def test_reuse_visible_dir_creates_new_project(project_store_dir):
        # 目录可复用:同目录再次创建 → 新建独立项目,不再抛冲突。
        from jiuwenswarm.server.runtime.session.project_store import (
            create_project_checked, get_project_by_id,
        )

        first, _ = create_project_checked("P1", "E:\\p")
        second, restored = create_project_checked("P2", "E:\\p")
        assert restored is False
        assert second.project_id != first.project_id
        assert second.project_dir == "E:\\p"
        # 原项目不受影响
        kept = get_project_by_id(first.project_id, cache_bust=True)
        assert kept is not None and kept.hidden is False and kept.name == "P1"

    @staticmethod
    def test_same_name_different_dir_allowed(project_store_dir):
        from jiuwenswarm.server.runtime.session.project_store import (
            create_project_checked, list_projects,
        )

        p1, restored1 = create_project_checked("P1", "E:\\p1")
        p2, restored2 = create_project_checked("P1", "E:\\p2")
        assert restored1 is False and restored2 is False
        assert p1.project_id != p2.project_id
        ids = {p.project_id for p in list_projects()}
        assert {p1.project_id, p2.project_id} <= ids

    @staticmethod
    def test_same_name_different_dir_allowed_with_legacy_records(project_store_dir):
        # 旧注册表已有同名不同目录记录时,新目录仍可创建同名项目。
        from jiuwenswarm.server.runtime.session.project_store import (
            create_project, save_project, create_project_checked,
        )

        proj = create_project("P", "E:\\p1")
        save_project(proj)
        created, restored = create_project_checked("P", "E:\\p3")
        assert restored is False
        assert created.project_id != proj.project_id

    @staticmethod
    def test_same_name_same_dir_visible_conflict(project_store_dir):
        # 同名 + 同目录 + 未移除 = 重复创建同一个项目 → 拒绝
        from jiuwenswarm.server.runtime.session.project_store import (
            create_project_checked, ProjectDirConflict,
        )

        create_project_checked("P", "E:\\p")
        with pytest.raises(ProjectDirConflict):
            create_project_checked("P", "E:\\p")

    @staticmethod
    def test_same_name_same_dir_hidden_restored(project_store_dir):
        from jiuwenswarm.server.runtime.session.project_store import (
            create_project_checked, get_project_by_id, hide_project,
        )

        proj, _ = create_project_checked("P", "E:\\p")
        hide_project(proj.project_id)
        restored, was_restored = create_project_checked("P", "E:\\p")
        assert was_restored is True
        assert restored.project_id == proj.project_id
        assert restored.name == "P"
        assert get_project_by_id(proj.project_id, cache_bust=True).hidden is False

    @staticmethod
    def test_same_dir_different_name_hidden_reuses_dir(project_store_dir):
        # 隐藏项目只对「同名重建」保留恢复语义;改名复用同目录则新建项目,
        # 隐藏项目保持隐藏,不被恢复也不阻塞。
        from jiuwenswarm.server.runtime.session.project_store import (
            create_project_checked, get_project_by_id, hide_project,
        )

        proj, _ = create_project_checked("P", "E:\\p")
        hide_project(proj.project_id)
        created, restored = create_project_checked("Other", "E:\\p")
        assert restored is False
        assert created.project_id != proj.project_id
        assert get_project_by_id(proj.project_id, cache_bust=True).hidden is True

    @staticmethod
    def test_same_name_same_dir_hidden_restored_not_new(project_store_dir):
        # 已移除的同名同目录项目 → 恢复原项目而非新建
        from jiuwenswarm.server.runtime.session.project_store import (
            create_project_checked, hide_project, list_projects,
        )

        proj, _ = create_project_checked("P", "E:\\p")
        hide_project(proj.project_id)
        restored, was_restored = create_project_checked("P", "E:\\p")
        assert was_restored is True
        assert restored.project_id == proj.project_id
        assert restored.hidden is False
        assert [p.project_id for p in list_projects()] == [proj.project_id]

    @staticmethod
    def test_same_name_different_dir_does_not_restore_hidden(project_store_dir):
        from jiuwenswarm.server.runtime.session.project_store import (
            create_project_checked, get_project_by_id, hide_project,
        )

        hidden, _ = create_project_checked("P", "E:\\old")
        hide_project(hidden.project_id)
        created, restored = create_project_checked("P", "E:\\new")
        assert restored is False
        assert created.project_id != hidden.project_id
        assert get_project_by_id(hidden.project_id, cache_bust=True).hidden is True

    @staticmethod
    def test_same_dir_multiple_projects_restores_same_name_hidden(project_store_dir):
        # 目录复用后同目录可同时有可见项目 A 和已移除的同名项目 B;
        # 重建 B 必须恢复 B,不能被列表中更靠前的 A 挡掉而新建第三个项目。
        from jiuwenswarm.server.runtime.session.project_store import (
            create_project_checked, get_project_by_id, hide_project, list_projects,
        )

        first, _ = create_project_checked("A", "E:\\p")
        target, _ = create_project_checked("B", "E:\\p")
        hide_project(target.project_id)

        restored, was_restored = create_project_checked("B", "E:\\p")
        assert was_restored is True
        assert restored.project_id == target.project_id
        assert restored.hidden is False
        assert get_project_by_id(first.project_id, cache_bust=True).hidden is False
        # 没有新建第三个项目
        assert {p.project_id for p in list_projects(include_hidden=True)} == {
            first.project_id, target.project_id,
        }

    @staticmethod
    def test_same_dir_multiple_projects_conflicts_on_same_name_visible(project_store_dir):
        # 同目录先有已移除的 A、后有可见的 B;再用 B 重建必须判冲突,
        # 不能因为列表中先命中隐藏的 A 就放行新建第二个可见 B。
        from jiuwenswarm.server.runtime.session.project_store import (
            create_project_checked, hide_project, list_projects, ProjectDirConflict,
        )

        removed, _ = create_project_checked("A", "E:\\p")
        hide_project(removed.project_id)
        visible, _ = create_project_checked("B", "E:\\p")

        with pytest.raises(ProjectDirConflict):
            create_project_checked("B", "E:\\p")
        assert [p.project_id for p in list_projects(include_hidden=True)].count(visible.project_id) == 1
        assert {p.name for p in list_projects()} == {"B"}

    @staticmethod
    def test_get_project_by_dir_and_mode_skips_hidden(project_store_dir):
        # 同目录存在已移除项目和可见项目时,目录解析必须返回可见项目,
        # 否则调用方拿到隐藏项目 ID 会被会话绑定判为 NOT_FOUND。
        from jiuwenswarm.server.runtime.session.project_store import (
            create_project_checked, get_project_by_dir_and_mode, hide_project,
        )

        removed, _ = create_project_checked("Old", "E:\\p", work_mode="code")
        hide_project(removed.project_id)
        visible, _ = create_project_checked("New", "E:\\p", work_mode="code")

        found = get_project_by_dir_and_mode("E:\\p", "code", cache_bust=True)
        assert found is not None and found.project_id == visible.project_id
        # 诊断需要时仍可取到隐藏记录
        found_hidden = get_project_by_dir_and_mode(
            "E:\\p", "code", include_hidden=True, cache_bust=True,
        )
        assert found_hidden is not None and found_hidden.project_id == removed.project_id

    @staticmethod
    def test_shared_directory_resolution_tie_break_is_first_record(project_store_dir):
        # 目录复用后同一 (dir, mode) 可有多条可见项目。TUI 目录解析与 cron 归属
        # 都只拿目录、无法指定项目,必须给出确定的 tie-break:取记录顺序最靠前的
        # 那个(即先创建的项目)。这条新可达路径此前没有任何用例固定。
        from jiuwenswarm.server.runtime.session.project_store import (
            create_project_checked, get_project_by_dir_and_mode,
            resolve_cron_project_id,
        )

        project_dir = str(project_store_dir.parent / "shared")
        Path(project_dir).mkdir()
        first, _ = create_project_checked("App", project_dir, work_mode="code")
        second, _ = create_project_checked("App2", project_dir, work_mode="code")
        assert first.project_id != second.project_id

        found = get_project_by_dir_and_mode(project_dir, "code", cache_bust=True)
        assert found is not None and found.project_id == first.project_id
        assert resolve_cron_project_id(project_dir, work_mode="code") == first.project_id

        # 隐藏记录顺序最靠前的那个后,解析落到仍可见的第二个项目
        from jiuwenswarm.server.runtime.session.project_store import hide_project

        hide_project(first.project_id)
        found_after = get_project_by_dir_and_mode(project_dir, "code", cache_bust=True)
        assert found_after is not None and found_after.project_id == second.project_id
        assert resolve_cron_project_id(project_dir, work_mode="code") == second.project_id


class TestRenameProject:
    @staticmethod
    def test_rename_to_unique(project_store_dir):
        from jiuwenswarm.server.runtime.session.project_store import (
            create_project, rename_project, get_project_by_id,
        )

        proj = create_project("P1", "E:\\p1")
        updated = rename_project(proj.project_id, "新名")
        assert updated is not None
        assert updated.name == "新名"
        assert get_project_by_id(proj.project_id, cache_bust=True).name == "新名"

    @staticmethod
    def test_rename_to_self_name_ok(project_store_dir):
        from jiuwenswarm.server.runtime.session.project_store import (
            create_project, rename_project,
        )

        proj = create_project("P", "E:\\p")
        updated = rename_project(proj.project_id, "P")
        assert updated is not None
        assert updated.name == "P"

    @staticmethod
    def test_rename_to_name_used_by_other_visible(project_store_dir):
        from jiuwenswarm.server.runtime.session.project_store import (
            create_project, rename_project,
        )

        create_project("P1", "E:\\p1")
        p2 = create_project("P2", "E:\\p2")
        updated = rename_project(p2.project_id, "P1")
        assert updated is not None
        assert updated.name == "P1"

    @staticmethod
    def test_rename_to_name_of_existing_project(project_store_dir):
        from jiuwenswarm.server.runtime.session.project_store import (
            create_project, save_project, rename_project,
        )

        p1 = create_project("P", "E:\\p1")
        save_project(p1)
        p2 = create_project("P2", "E:\\p2")
        updated = rename_project(p2.project_id, "P")
        assert updated is not None
        assert updated.name == "P"

    @staticmethod
    def test_rename_not_found_returns_none(project_store_dir):
        from jiuwenswarm.server.runtime.session.project_store import rename_project

        assert rename_project("proj_nope", "X") is None

    @staticmethod
    def test_rename_to_same_name_same_dir_visible_conflicts(project_store_dir):
        # 重命名不能制造创建路径拒绝的「同名同目录可见项目」
        from jiuwenswarm.server.runtime.session.project_store import (
            create_project_checked, get_project_by_id, rename_project, ProjectDirConflict,
        )

        create_project_checked("A", "E:\\p")
        other, _ = create_project_checked("B", "E:\\p")

        with pytest.raises(ProjectDirConflict):
            rename_project(other.project_id, "A")
        assert get_project_by_id(other.project_id, cache_bust=True).name == "B"

    @staticmethod
    def test_restore_conflicts_when_visible_same_name_same_dir(project_store_dir):
        # 已移除项目恢复后若与同目录同名可见项目重复,必须拒绝恢复
        from jiuwenswarm.server.runtime.session.project_store import (
            create_project_checked, get_project_by_id, hide_project,
            rename_project, restore_project, ProjectDirConflict,
        )

        removed, _ = create_project_checked("A", "E:\\p")
        hide_project(removed.project_id)
        visible, _ = create_project_checked("B", "E:\\p")
        # A 已移除,改名为 A 不构成两个可见项目重名,允许
        assert rename_project(visible.project_id, "A") is not None

        with pytest.raises(ProjectDirConflict):
            restore_project(removed.project_id)
        assert get_project_by_id(removed.project_id, cache_bust=True).hidden is True
        assert get_project_by_id(visible.project_id, cache_bust=True).hidden is False


class TestCrossModeCoexistence:
    """work/code 双模式隔离:同目录/同名均可在两模式各自独立存在,同模式内目录也可复用。"""

    @staticmethod
    def test_cross_mode_coexist_and_same_mode_dir_reuse(project_store_dir):
        from jiuwenswarm.server.runtime.session.project_store import (
            create_project_checked, list_projects,
        )

        # 同名同路径、不同 work_mode → 两个独立项目
        proj_work, restored_w = create_project_checked("App", "E:\\proj", work_mode="work")
        proj_code, restored_c = create_project_checked("App", "E:\\proj", work_mode="code")
        assert restored_w is False and restored_c is False
        assert proj_work.project_id != proj_code.project_id
        ids = {p.project_id for p in list_projects()}
        assert proj_work.project_id in ids and proj_code.project_id in ids

        # 同模式同路径 → 复用目录新建独立项目(不再冲突);同模式同名不同路径 → 允许
        proj_work2, restored_w2 = create_project_checked("P2", "E:\\proj", work_mode="work")
        assert restored_w2 is False
        assert proj_work2.project_id != proj_work.project_id
        p1, restored1 = create_project_checked("P", "E:\\d1", work_mode="work")
        p2, restored2 = create_project_checked("P", "E:\\d2", work_mode="work")
        assert restored1 is False and restored2 is False
        assert p1.project_id != p2.project_id

    @staticmethod
    def test_mode_isolation_for_get_rename_delete(project_store_dir):
        """按 (dir, mode) 查询 / 重命名 / 删除 均不跨模式影响。"""
        from jiuwenswarm.server.runtime.session.project_store import (
            create_project_checked, get_project_by_dir_and_mode,
            rename_project, get_project_by_id, hide_project,
        )

        proj_work, _ = create_project_checked("App", "E:\\proj", work_mode="work")
        proj_code, _ = create_project_checked("App", "E:\\proj", work_mode="code")

        # get_by_dir_and_mode 各自命中
        assert get_project_by_dir_and_mode("E:\\proj", "work").project_id == proj_work.project_id
        assert get_project_by_dir_and_mode("E:\\proj", "code").project_id == proj_code.project_id

        # rename 不再受名称唯一约束:同名可跨模式/同模式存在
        create_project_checked("AppB", "E:\\wb", work_mode="work")
        assert rename_project(proj_code.project_id, "AppB") is not None
        proj_code_c, _ = create_project_checked("AppC", "E:\\cc", work_mode="code")
        renamed = rename_project(proj_code_c.project_id, "AppB")
        assert renamed is not None and renamed.name == "AppB"

        # Deleting one mode leaves the project in the other mode untouched.
        hide_project(proj_work.project_id)
        assert get_project_by_id(proj_work.project_id, cache_bust=True).hidden is True
        assert get_project_by_id(proj_code.project_id, cache_bust=True) is not None

    @staticmethod
    def test_cron_resolve_project_dir_mode_aware(project_store_dir):
        from jiuwenswarm.server.runtime.session.project_store import (
            create_project_checked, resolve_cron_project_id,
        )

        # 用真实绝对路径,确保 resolve_cron_project_id 的 isabs 校验跨平台通过
        proj_dir = str(project_store_dir.parent / "proj")
        proj_work, _ = create_project_checked("App", proj_dir, work_mode="work")
        proj_code, _ = create_project_checked("App", proj_dir, work_mode="code")

        assert resolve_cron_project_id(proj_dir, work_mode="work") == proj_work.project_id
        assert resolve_cron_project_id(proj_dir, work_mode="code") == proj_code.project_id


class TestTuiCodeProjectResolution:
    @staticmethod
    def test_registering_empty_directory_only_probes_git(project_store_dir, tmp_path, monkeypatch):
        from jiuwenswarm.server.runtime.session import project_git
        from jiuwenswarm.server.runtime.session.project_store import (
            find_or_create_code_project_for_dir,
        )

        project_dir = tmp_path / "empty-project"
        project_dir.mkdir()
        calls = []

        class FakeGitService:
            @staticmethod
            def probe(project):
                calls.append(("probe", project.project_dir))

            @staticmethod
            def ensure_on_project_create(_project):
                pytest.fail("TUI directory registration must not initialize Git")

        monkeypatch.setattr(
            project_git,
            "get_project_git_service",
            lambda: FakeGitService(),
        )

        project = find_or_create_code_project_for_dir(str(project_dir))

        assert project is not None
        assert project.work_mode == "code"
        assert calls == [("probe", str(project_dir))]
        assert not (project_dir / ".git").exists()

    @staticmethod
    def test_shared_directory_resolves_visible_not_hidden(project_store_dir, tmp_path, monkeypatch):
        # 目录被已移除项目和可见项目共用时,TUI 解析必须拿到可见项目,
        # 否则后续 session 绑定会以 NOT_FOUND 拒绝隐藏项目的 ID。
        from jiuwenswarm.server.runtime.session import project_git
        from jiuwenswarm.server.runtime.session.project_store import (
            create_project_checked,
            find_or_create_code_project_for_dir,
            hide_project,
            resolve_session_project_binding,
        )

        project_dir = str(tmp_path / "repo")
        removed, _ = create_project_checked("Old", project_dir, work_mode="code")
        hide_project(removed.project_id)
        visible, _ = create_project_checked("New", project_dir, work_mode="code")

        monkeypatch.setattr(
            project_git,
            "get_project_git_service",
            lambda: type("G", (), {"probe": staticmethod(lambda _p: None)})(),
        )

        project = find_or_create_code_project_for_dir(project_dir)
        assert project is not None
        assert project.project_id == visible.project_id
        assert project.hidden is False

        _, _, error, code = resolve_session_project_binding(project.project_id, project_dir)
        assert error is None and code is None


# ===========================================================================
# Project 惰性迁移:list_projects 读取时为缺/非法 work_mode 的老项目推断并写回磁盘
# 替代原 migrate_legacy_projects_at_startup 启动迁移(Project 原无启动迁移,
# 但 _load_cache 内的惰性迁移逻辑与 session/cron 对齐)
# ===========================================================================
class TestProjectLazyMigration:
    """_load_cache 读取老项目时按需推断 work_mode 并写回磁盘。"""

    @staticmethod
    def test_legacy_project_without_work_mode_inferred_and_written_back(project_store_dir):
        """缺 work_mode 的老项目,读取时推断为默认值 "work" 并写盘。"""
        from jiuwenswarm.server.runtime.session.project_store import (
            list_projects, invalidate_cache,
        )

        # 直接写磁盘:模拟老数据(缺 work_mode 字段)
        projects_file = project_store_dir / "projects.json"
        projects_file.write_text(
            json.dumps({"projects": [
                {
                    "project_id": "p1",
                    "name": "LegacyApp",
                    "project_dir": "E:\\legacy",
                    "created_at": 1000.0,
                    "updated_at": 1000.0,
                    # 缺 work_mode
                }
            ]}),
            encoding="utf-8",
        )
        invalidate_cache()

        projects = list_projects(cache_bust=True)
        assert len(projects) == 1
        assert projects[0].work_mode == "work"

        # 磁盘写回 work_mode
        disk = _read_projects(project_store_dir)
        assert disk[0]["work_mode"] == "work"

    @staticmethod
    def test_legacy_project_with_invalid_work_mode_replaced(project_store_dir):
        """非法 work_mode 值被推断替换为 "work"。"""
        from jiuwenswarm.server.runtime.session.project_store import (
            list_projects, invalidate_cache,
        )

        projects_file = project_store_dir / "projects.json"
        projects_file.write_text(
            json.dumps({"projects": [
                {
                    "project_id": "p1",
                    "name": "BadMode",
                    "project_dir": "E:\\bad",
                    "created_at": 1000.0,
                    "updated_at": 1000.0,
                    "work_mode": "invalid_mode",  # 非法值
                }
            ]}),
            encoding="utf-8",
        )
        invalidate_cache()

        projects = list_projects(cache_bust=True)
        assert projects[0].work_mode == "work"
        # 磁盘写回合法值
        assert _read_projects(project_store_dir)[0]["work_mode"] == "work"

    @staticmethod
    def test_valid_work_mode_not_overwritten(project_store_dir):
        """已有合法 work_mode 的项目不被迁移覆盖。"""
        from jiuwenswarm.server.runtime.session.project_store import (
            list_projects, invalidate_cache,
        )

        projects_file = project_store_dir / "projects.json"
        projects_file.write_text(
            json.dumps({"projects": [
                {
                    "project_id": "p1",
                    "name": "CodeApp",
                    "project_dir": "E:\\code",
                    "created_at": 1000.0,
                    "updated_at": 1000.0,
                    "work_mode": "code",  # 合法值
                },
                {
                    "project_id": "p2",
                    "name": "WorkApp",
                    "project_dir": "E:\\work",
                    "created_at": 1000.0,
                    "updated_at": 1000.0,
                    "work_mode": "work",  # 合法值
                }
            ]}),
            encoding="utf-8",
        )
        invalidate_cache()

        original_mtime = projects_file.stat().st_mtime
        projects = list_projects(cache_bust=True)
        by_id = {p.project_id: p for p in projects}

        assert by_id["p1"].work_mode == "code"
        assert by_id["p2"].work_mode == "work"

        # 文件未被改写(所有 work_mode 都合法,无需写回)
        assert projects_file.stat().st_mtime == original_mtime

    @staticmethod
    def test_mixed_legacy_and_valid_projects(project_store_dir):
        """混合场景:老项目迁移、新项目不动,只写回有变更的部分。"""
        from jiuwenswarm.server.runtime.session.project_store import (
            list_projects, invalidate_cache,
        )

        projects_file = project_store_dir / "projects.json"
        projects_file.write_text(
            json.dumps({"projects": [
                {
                    "project_id": "p1",
                    "name": "Legacy",
                    "project_dir": "E:\\legacy",
                    "created_at": 1000.0,
                    "updated_at": 1000.0,
                    # 缺 work_mode
                },
                {
                    "project_id": "p2",
                    "name": "CodeApp",
                    "project_dir": "E:\\code",
                    "created_at": 1000.0,
                    "updated_at": 1000.0,
                    "work_mode": "code",  # 合法
                },
                {
                    "project_id": "p3",
                    "name": "Invalid",
                    "project_dir": "E:\\invalid",
                    "created_at": 1000.0,
                    "updated_at": 1000.0,
                    "work_mode": "bad",  # 非法
                }
            ]}),
            encoding="utf-8",
        )
        invalidate_cache()

        projects = list_projects(cache_bust=True)
        by_id = {p.project_id: p for p in projects}

        assert by_id["p1"].work_mode == "work"  # 缺失 → 默认 work
        assert by_id["p2"].work_mode == "code"  # 合法,不动
        assert by_id["p3"].work_mode == "work"  # 非法 → 替换为 work

        # 磁盘写回 p1 和 p3 的 work_mode
        disk = {p["project_id"]: p for p in _read_projects(project_store_dir)}
        assert disk["p1"]["work_mode"] == "work"
        assert disk["p2"]["work_mode"] == "code"
        assert disk["p3"]["work_mode"] == "work"

    @staticmethod
    def test_uppercase_work_mode_normalized_on_read(project_store_dir):
        """大写 work_mode 值在读取时被 from_dict 规范化为小写。

        注:大写值 strip().lower() 已是合法值,_load_cache 惰性迁移不触发写回
        (语义已合法,仅大小写不规范,运行期 normalize 已覆盖)。
        """
        from jiuwenswarm.server.runtime.session.project_store import (
            list_projects, invalidate_cache,
        )

        projects_file = project_store_dir / "projects.json"
        projects_file.write_text(
            json.dumps({"projects": [
                {
                    "project_id": "p1",
                    "name": "UpperCase",
                    "project_dir": "E:\\upper",
                    "created_at": 1000.0,
                    "updated_at": 1000.0,
                    "work_mode": "CODE",  # 大写,strip().lower() 后合法
                }
            ]}),
            encoding="utf-8",
        )
        invalidate_cache()

        projects = list_projects(cache_bust=True)
        # from_dict 已规范化为小写
        assert projects[0].work_mode == "code"


class TestResolveCronProjectBinding:
    """Issue #2653：手动空串 vs 对话默认 ID 的共享绑定语义。"""

    @staticmethod
    @pytest.mark.parametrize(
        "work_mode, expected_pid, expected_wm",
        [
            ("work", "default", "work"),
            ("code", "default_code", "code"),
        ],
    )
    def test_empty_project_id_and_dir_resolves_to_mode_default(
        project_store_dir, work_mode, expected_pid, expected_wm
    ):
        from jiuwenswarm.server.runtime.session.project_store import (
            resolve_cron_project_binding,
        )

        binding = resolve_cron_project_binding("", "", work_mode)
        assert binding.error is None
        assert binding.project_id == expected_pid
        assert binding.work_mode == expected_wm

    @staticmethod
    @pytest.mark.parametrize(
        "raw_pid, expected_wm",
        [
            ("default", "work"),
            ("default_code", "code"),
        ],
    )
    def test_explicit_default_ids_are_preserved(project_store_dir, raw_pid, expected_wm):
        from jiuwenswarm.server.runtime.session.project_store import (
            resolve_cron_project_binding,
        )

        binding = resolve_cron_project_binding(raw_pid, "", "work")
        assert binding.error is None
        assert binding.project_id == raw_pid
        assert binding.work_mode == expected_wm

    @staticmethod
    def test_real_project_id_injects_stored_work_mode(project_store_dir, tmp_path):
        from jiuwenswarm.server.runtime.session.project_store import (
            create_project_checked,
            resolve_cron_project_binding,
        )

        pd = tmp_path / "real-proj"
        pd.mkdir()
        proj, _ = create_project_checked("Real", str(pd), work_mode="code")
        binding = resolve_cron_project_binding(proj.project_id, "", "work")
        assert binding.error is None
        assert binding.project_id == proj.project_id
        assert binding.work_mode == "code"

    @staticmethod
    def test_unknown_project_id_returns_error(project_store_dir):
        from jiuwenswarm.server.runtime.session.project_store import (
            resolve_cron_project_binding,
        )

        binding = resolve_cron_project_binding("proj_missing", "", "work")
        assert binding.error is not None
        assert "project not found" in binding.error
        assert binding.code == "NOT_FOUND"

    @staticmethod
    def test_design_mode_is_not_cron_eligible(project_store_dir):
        from jiuwenswarm.server.runtime.session.project_store import (
            resolve_cron_project_binding,
        )

        binding = resolve_cron_project_binding("", "", "design")
        assert binding.code == "BAD_REQUEST"
        assert binding.error == "cron is not supported for work_mode: 'design'"

    @staticmethod
    def test_design_project_is_not_cron_eligible(project_store_dir, tmp_path):
        from jiuwenswarm.server.runtime.session.project_store import (
            create_project_checked,
            resolve_cron_project_binding,
        )

        project_dir = tmp_path / "design-project"
        project_dir.mkdir()
        project, _ = create_project_checked(
            "Design",
            str(project_dir),
            work_mode="design",
        )
        binding = resolve_cron_project_binding(project.project_id, "", "work")
        assert binding.code == "BAD_REQUEST"
        assert binding.error == "cron is not supported for work_mode: 'design'"


class TestResolveCronBindingErrorCode:
    """相对路径属于入参校验失败，适配器必须回 BAD_REQUEST 而非 INTERNAL_ERROR。"""

    @staticmethod
    def test_relative_project_dir_returns_bad_request(project_store_dir):
        from jiuwenswarm.server.control.store.project_queries import (
            resolve_cron_binding,
        )

        payload, error, code = resolve_cron_binding(
            {"project_dir": "relative/dir"}, "web"
        )
        assert payload is None
        assert error == "project_dir must be an absolute path"
        assert code == "BAD_REQUEST"

    @staticmethod
    def test_unknown_project_id_returns_not_found(project_store_dir):
        from jiuwenswarm.server.control.store.project_queries import (
            resolve_cron_binding,
        )

        payload, error, code = resolve_cron_binding(
            {"project_id": "proj_nonexistent_404"}, "web"
        )
        assert payload is None
        assert error == "project not found: 'proj_nonexistent_404'"
        assert code == "NOT_FOUND"


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX release notifications")
def test_local_file_unlock_wakes_contender(tmp_path, monkeypatch):
    import threading
    from concurrent.futures import ThreadPoolExecutor
    from jiuwenswarm.server.runtime.session import project_store

    path = tmp_path / "resource"
    waiting = threading.Event()
    with ThreadPoolExecutor(max_workers=1) as pool:
        with project_store.file_lock(path):
            inode = path.with_suffix(".lock").stat().st_ino
            notices = project_store._release_notices
            notice = notices[inode % len(notices)]
            original_wait = notice.wait

            def wait_for_release(timeout):
                waiting.set()
                # A timeout here would mean that release missed the waiter.
                assert original_wait(2)

            def contend():
                with project_store.file_lock(path):
                    return True

            monkeypatch.setattr(notice, "wait", wait_for_release)
            result = pool.submit(contend)
            assert waiting.wait(2)
        assert result.result(timeout=2)


def test_file_lock_recovers_after_external_holder_is_killed(tmp_path):
    import subprocess
    from concurrent.futures import ThreadPoolExecutor
    from jiuwenswarm.server.runtime.session import project_store

    path = tmp_path / "crash-recovery"
    holder = subprocess.Popen(
        [sys.executable, "-c", """
import sys, time
from pathlib import Path
from jiuwenswarm.server.runtime.session.project_store import file_lock
with file_lock(Path(sys.argv[1])):
    print("locked", flush=True)
    time.sleep(20)
""", str(path)],
        stdout=subprocess.PIPE, text=True,
    )
    try:
        assert holder.stdout.readline().strip() == "locked"
        with pytest.raises(BlockingIOError), project_store.file_lock(path, blocking=False):
            pass

        def contend():
            with project_store.file_lock(path):
                return True

        with ThreadPoolExecutor(max_workers=1) as pool:
            result = pool.submit(contend)
            holder.kill()
            assert result.result(timeout=5)
    finally:
        if holder.poll() is None:
            holder.kill()
        holder.wait(timeout=5)
        holder.stdout.close()


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX release notifications")
def test_nonblocking_conflict_does_not_wait_for_notification_mutex(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from jiuwenswarm.server.runtime.session import project_store

    path = tmp_path / "resource"

    def contend():
        with pytest.raises(BlockingIOError), project_store.file_lock(path, blocking=False):
            pass

    with ThreadPoolExecutor(max_workers=1) as pool, project_store.file_lock(path):
        notices = project_store._release_notices
        with notices[path.with_suffix(".lock").stat().st_ino % len(notices)]:
            pool.submit(contend).result(timeout=2)
