# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
from __future__ import annotations

import json
import os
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
    def test_path_conflict_on_visible(project_store_dir):
        from jiuwenswarm.server.runtime.session.project_store import (
            create_project_checked, ProjectDirConflict,
        )

        create_project_checked("P1", "E:\\p")
        with pytest.raises(ProjectDirConflict):
            create_project_checked("P2", "E:\\p")

    @staticmethod
    def test_name_conflict_on_create(project_store_dir):
        from jiuwenswarm.server.runtime.session.project_store import (
            create_project_checked, ProjectNameConflict,
        )

        create_project_checked("P1", "E:\\p1")
        with pytest.raises(ProjectNameConflict):
            create_project_checked("P1", "E:\\p2")

    @staticmethod
    def test_name_conflict_with_existing_project_on_create(project_store_dir):
        from jiuwenswarm.server.runtime.session.project_store import (
            create_project, save_project, create_project_checked,
            ProjectNameConflict,
        )

        proj = create_project("P", "E:\\p1")
        save_project(proj)
        with pytest.raises(ProjectNameConflict):
            create_project_checked("P", "E:\\p2")


    @staticmethod
    def test_name_conflict_with_duplicate_legacy_records(project_store_dir):
        # 底层可导入旧记录；公开创建接口仍须检查名称冲突。
        from jiuwenswarm.server.runtime.session.project_store import (
            create_project, save_project, create_project_checked,
            ProjectNameConflict,
        )

        proj = create_project("P", "E:\\p")
        save_project(proj)
        create_project("P", "E:\\p2")
        with pytest.raises(ProjectNameConflict):
            create_project_checked("P", "E:\\p")


@pytest.mark.parametrize("suffix", [".", " ", " ."])
def test_project_dir_trailing_suffix_matches_platform_semantics(
    project_store_dir, tmp_path, suffix
):
    from jiuwenswarm.server.runtime.session.project_store import (
        create_project_checked, list_projects, resolve_session_project_binding,
        ProjectDirConflict,
    )

    physical = tmp_path / "alpha"
    physical.mkdir()
    first, _ = create_project_checked("P1", str(physical))
    alias = f"{physical}{suffix}"

    if os.name == "nt":
        with pytest.raises(ProjectDirConflict):
            create_project_checked("P2", alias)
        assert resolve_session_project_binding(first.project_id, alias) == (
            first.project_id, str(physical), None, None,
        )
        expected_count = 1
    else:
        Path(alias).mkdir()
        second, _ = create_project_checked("P2", alias)
        assert second.project_id != first.project_id
        expected_count = 2

    assert len(list_projects(cache_bust=True)) == expected_count


@pytest.mark.skipif(os.name != "nt", reason="Windows extended-path semantics")
@pytest.mark.parametrize("suffix", [".", " "], ids=["trailing-dot", "trailing-space"])
def test_windows_extended_paths_remain_distinct(project_store_dir, tmp_path, suffix):
    from jiuwenswarm.server.runtime.session.project_store import create_project_checked

    root = "\\\\?\\" + str(tmp_path.resolve())
    first_dir = root + "\\alpha"
    second_dir = root + "\\alpha" + suffix
    os.mkdir(first_dir)
    os.mkdir(second_dir)
    try:
        assert not os.path.samefile(first_dir, second_dir)
        first, _ = create_project_checked("P1", first_dir)
        second_input = second_dir + "\\" if suffix == " " else second_dir
        second, _ = create_project_checked("P2", second_input)
        assert second.project_id != first.project_id
    finally:
        os.rmdir(second_dir)
        os.rmdir(first_dir)


@pytest.mark.skipif(os.name != "nt", reason="Windows trailing-dot alias semantics")
@pytest.mark.parametrize(
    "suffix, expected_index",
    [("", 0), (".", 1), (" .", None)],
    ids=["exact", "legacy-dot", "ambiguous-alias"],
)
def test_legacy_alias_lookup_preserves_existing_binding(
    project_store_dir, tmp_path, suffix, expected_index
):
    from jiuwenswarm.server.runtime.session.project_store import (
        create_project, get_project_by_dir_and_mode,
    )

    alpha = str(tmp_path / "alpha")
    Path(alpha).mkdir()
    projects = [
        create_project("P1", alpha),
        create_project("P2", alpha + "."),
    ]
    query = alpha + suffix
    expected_id = projects[expected_index].project_id if expected_index is not None else ""

    found = get_project_by_dir_and_mode(query, "work", cache_bust=True)
    assert (found.project_id if found is not None else "") == expected_id


@pytest.mark.skipif(os.name != "nt", reason="Windows trailing-space separator semantics")
@pytest.mark.parametrize("separator_count", [1, 2], ids=["one-separator", "two-separators"])
def test_windows_trailing_space_with_separator_remains_distinct(
    project_store_dir, tmp_path, separator_count
):
    from jiuwenswarm.server.runtime.session.project_store import create_project_checked

    normal = str(tmp_path / "alpha")
    trailing = normal + " "
    extended_trailing = "\\\\?\\" + trailing
    os.mkdir(normal)
    os.mkdir(extended_trailing)
    try:
        trailing_input = trailing + "\\" * separator_count
        assert not os.path.samefile(normal, trailing_input)
        first, _ = create_project_checked("P1", normal)
        second, _ = create_project_checked("P2", trailing_input)
        assert second.project_id != first.project_id
    finally:
        os.rmdir(extended_trailing)
        os.rmdir(normal)


@pytest.mark.skipif(os.name != "nt", reason="Windows parent alias and trailing-space semantics")
def test_windows_parent_alias_with_trailing_space_leaf_conflicts(
    project_store_dir, tmp_path
):
    from jiuwenswarm.server.runtime.session.project_store import (
        create_project_checked, ProjectDirConflict,
    )

    parent = tmp_path / "alpha"
    parent.mkdir()
    leaf = parent / "leaf "
    extended_leaf = "\\\\?\\" + str(leaf)
    os.mkdir(extended_leaf)
    try:
        first_input = str(parent) + "\\leaf \\"
        alias_input = str(parent) + ".\\leaf \\"
        assert os.path.samefile(first_input, alias_input)
        create_project_checked("P1", first_input)
        with pytest.raises(ProjectDirConflict):
            create_project_checked("P2", alias_input)
    finally:
        os.rmdir(extended_leaf)


@pytest.mark.skipif(os.name != "nt", reason="Windows trailing-space dot alias semantics")
def test_windows_trailing_space_dot_alias_conflicts(project_store_dir, tmp_path):
    from jiuwenswarm.server.runtime.session.project_store import (
        create_project_checked, get_project_by_dir_and_mode,
        resolve_session_project_binding, ProjectDirConflict,
    )

    trailing = str(tmp_path / "alpha ")
    extended_trailing = "\\\\?\\" + trailing
    os.mkdir(extended_trailing)
    try:
        first_input = trailing + "\\"
        alias_input = str(tmp_path / "alpha") + " .\\"
        assert os.path.samefile(first_input, alias_input)
        first, _ = create_project_checked("P1", first_input)
        with pytest.raises(ProjectDirConflict):
            create_project_checked("P2", alias_input)
        assert resolve_session_project_binding(first.project_id, alias_input) == (
            first.project_id, first_input, None, None,
        )
        found = get_project_by_dir_and_mode(alias_input, "work", cache_bust=True)
        assert found is not None and found.project_id == first.project_id
    finally:
        os.rmdir(extended_trailing)


@pytest.mark.skipif(os.name != "nt", reason="Windows multi-dot parent semantics")
def test_windows_multi_dot_parent_remains_distinct(project_store_dir, tmp_path):
    from jiuwenswarm.server.runtime.session.project_store import (
        create_project_checked, get_project_by_dir_and_mode,
        resolve_session_project_binding,
    )

    parent = tmp_path / "alpha"
    multi_dot_parent = str(parent) + ".."
    extended_root = "\\\\?\\" + str(tmp_path)
    parent.mkdir()
    os.mkdir("\\\\?\\" + multi_dot_parent)
    os.mkdir(extended_root + "\\alpha\\leaf ")
    os.mkdir(extended_root + "\\alpha..\\leaf ")
    try:
        first_input = str(parent) + "\\leaf \\"
        second_input = multi_dot_parent + "\\leaf \\"
        assert not os.path.samefile(first_input, second_input)
        first, _ = create_project_checked("P1", first_input)
        second, _ = create_project_checked("P2", second_input)
        assert second.project_id != first.project_id
        assert resolve_session_project_binding(first.project_id, second_input)[2:] == (
            "project_dir does not match the project's bound path", "BAD_REQUEST",
        )
        found = get_project_by_dir_and_mode(second_input, "work", cache_bust=True)
        assert found is not None and found.project_id == second.project_id
    finally:
        os.rmdir(extended_root + "\\alpha\\leaf ")
        os.rmdir(extended_root + "\\alpha..\\leaf ")
        os.rmdir("\\\\?\\" + multi_dot_parent)


@pytest.mark.skipif(os.name != "nt", reason="Windows trailing-dot alias semantics")
@pytest.mark.parametrize("hidden", [False, True], ids=["reuse-visible", "restore-hidden"])
def test_tui_alias_reuses_or_restores_project(project_store_dir, tmp_path, monkeypatch, hidden):
    from jiuwenswarm.server.runtime.session import project_git
    from jiuwenswarm.server.runtime.session.project_store import (
        create_project, find_or_create_code_project_for_dir, hide_project,
    )

    class FakeGitService:
        @staticmethod
        def probe(_project):
            return None

    monkeypatch.setattr(project_git, "get_project_git_service", lambda: FakeGitService())
    alpha = str(tmp_path / "alpha")
    Path(alpha).mkdir()
    project = create_project("project", alpha, "code")
    if hidden:
        hide_project(project.project_id)

    restored = find_or_create_code_project_for_dir(alpha + ".")
    assert restored is not None
    assert restored.project_id == project.project_id
    assert restored.hidden is False


def test_directory_query_ignores_invalid_unrelated_project(project_store_dir, tmp_path):
    from jiuwenswarm.server.runtime.session.project_store import (
        create_project, get_project_by_dir_and_mode, invalidate_cache,
    )

    project_dir = str(tmp_path / "normal")
    Path(project_dir).mkdir()
    expected = create_project("normal", project_dir)
    projects_path = project_store_dir / "projects.json"
    payload = json.loads(projects_path.read_text(encoding="utf-8"))
    payload["projects"].append({
        "project_id": "unrelated-invalid",
        "name": "unrelated",
        "project_dir": str(tmp_path / "other"),
        "work_mode": "work",
        "pin_order": "invalid",
    })
    projects_path.write_text(json.dumps(payload), encoding="utf-8")
    invalidate_cache()

    found = get_project_by_dir_and_mode(project_dir, "work", cache_bust=True)
    assert found is not None and found.project_id == expected.project_id


@pytest.mark.skipif(os.name != "nt", reason="Windows trailing-dot alias semantics")
def test_visible_alias_conflicts_instead_of_restoring_hidden_project(
    project_store_dir, tmp_path
):
    from jiuwenswarm.server.runtime.session.project_store import (
        create_project, create_project_checked, get_project_by_id, hide_project,
        list_projects, ProjectDirConflict,
    )

    alpha = str(tmp_path / "alpha")
    Path(alpha).mkdir()
    hidden = create_project("P1", alpha)
    visible = create_project("P2", alpha + ".")
    hide_project(hidden.project_id)

    with pytest.raises(ProjectDirConflict):
        create_project_checked("P3", alpha + ".")

    assert get_project_by_id(hidden.project_id, cache_bust=True).hidden is True
    assert [p.project_id for p in list_projects(cache_bust=True)] == [visible.project_id]


@pytest.mark.skipif(os.name != "nt", reason="Windows trailing-dot alias semantics")
def test_ambiguous_hidden_aliases_conflict_without_restore(project_store_dir, tmp_path):
    from jiuwenswarm.server.runtime.session.project_store import (
        create_project, create_project_checked, get_project_by_id, hide_project,
        list_projects, ProjectDirConflict,
    )

    alpha = str(tmp_path / "alpha")
    Path(alpha).mkdir()
    first = create_project("P1", alpha)
    second = create_project("P2", alpha + ".")
    hide_project(first.project_id)
    hide_project(second.project_id)

    with pytest.raises(ProjectDirConflict):
        create_project_checked("P3", alpha + " .")

    assert get_project_by_id(first.project_id, cache_bust=True).hidden is True
    assert get_project_by_id(second.project_id, cache_bust=True).hidden is True
    assert list_projects(cache_bust=True) == []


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
    def test_rename_conflict_with_other_visible(project_store_dir):
        from jiuwenswarm.server.runtime.session.project_store import (
            create_project, rename_project, ProjectNameConflict,
        )

        create_project("P1", "E:\\p1")
        p2 = create_project("P2", "E:\\p2")
        with pytest.raises(ProjectNameConflict):
            rename_project(p2.project_id, "P1")

    @staticmethod
    def test_rename_conflicts_with_existing_project(project_store_dir):
        from jiuwenswarm.server.runtime.session.project_store import (
            create_project, save_project, rename_project, ProjectNameConflict,
        )

        p1 = create_project("P", "E:\\p1")
        save_project(p1)
        p2 = create_project("P2", "E:\\p2")
        with pytest.raises(ProjectNameConflict):
            rename_project(p2.project_id, "P")

    @staticmethod
    def test_rename_not_found_returns_none(project_store_dir):
        from jiuwenswarm.server.runtime.session.project_store import rename_project

        assert rename_project("proj_nope", "X") is None


class TestCrossModeCoexistence:
    """work/code 双模式隔离:同名同路径可在两模式各自独立存在,同模式内仍冲突。"""

    @staticmethod
    def test_cross_mode_coexist_and_same_mode_conflict(project_store_dir):
        from jiuwenswarm.server.runtime.session.project_store import (
            create_project_checked, list_projects,
            ProjectDirConflict, ProjectNameConflict,
        )

        # 同名同路径、不同 work_mode → 两个独立项目
        proj_work, restored_w = create_project_checked("App", "E:\\proj", work_mode="work")
        proj_code, restored_c = create_project_checked("App", "E:\\proj", work_mode="code")
        assert restored_w is False and restored_c is False
        assert proj_work.project_id != proj_code.project_id
        ids = {p.project_id for p in list_projects()}
        assert proj_work.project_id in ids and proj_code.project_id in ids

        # 同模式同路径 → 冲突;同模式同名不同路径 → 冲突
        with pytest.raises(ProjectDirConflict):
            create_project_checked("P2", "E:\\proj", work_mode="work")
        create_project_checked("P", "E:\\d1", work_mode="work")
        with pytest.raises(ProjectNameConflict):
            create_project_checked("P", "E:\\d2", work_mode="work")

    @staticmethod
    def test_mode_isolation_for_get_rename_delete(project_store_dir):
        """按 (dir, mode) 查询 / 重命名 / 删除 均不跨模式影响。"""
        from jiuwenswarm.server.runtime.session.project_store import (
            create_project_checked, get_project_by_dir_and_mode,
            rename_project, get_project_by_id, hide_project,
            save_project, create_project, ProjectNameConflict,
        )

        proj_work, _ = create_project_checked("App", "E:\\proj", work_mode="work")
        proj_code, _ = create_project_checked("App", "E:\\proj", work_mode="code")

        # get_by_dir_and_mode 各自命中
        assert get_project_by_dir_and_mode("E:\\proj", "work").project_id == proj_work.project_id
        assert get_project_by_dir_and_mode("E:\\proj", "code").project_id == proj_code.project_id

        # rename 跨模式不冲突:work 已有 "AppB",code 改名 "AppB" 应成功
        create_project_checked("AppB", "E:\\wb", work_mode="work")
        assert rename_project(proj_code.project_id, "AppB") is not None
        # 同模式内冲突:再创建一个 code 项目,改名为 "AppB" → 冲突
        proj_code_c, _ = create_project_checked("AppC", "E:\\cc", work_mode="code")
        with pytest.raises(ProjectNameConflict):
            rename_project(proj_code_c.project_id, "AppB")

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
