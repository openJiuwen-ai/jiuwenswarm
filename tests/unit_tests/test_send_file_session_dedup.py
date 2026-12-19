import asyncio
import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from jiuwenswarm.agents.harness.common.tools import send_file_to_user as sfu
from jiuwenswarm.agents.harness.common.tools.web_file_download import (
    build_file_download_info,
    generate_file_download_token,
    validate_file_download_token,
)


@pytest.fixture(autouse=True)
def _clear_dedup_registry():
    sfu._SENT_FILE_PATHS_BY_SESSION.clear()
    yield
    sfu._SENT_FILE_PATHS_BY_SESSION.clear()


def test_partition_and_mark_sent_files():
    new_paths, skipped = sfu._partition_sent_files("s1", [r"C:\tmp\a.md", r"C:\tmp\b.md"])
    assert new_paths == [r"C:\tmp\a.md", r"C:\tmp\b.md"]
    assert skipped == []

    sfu._mark_files_sent("s1", [r"C:\tmp\a.md"])
    new_paths, skipped = sfu._partition_sent_files("s1", [r"C:\tmp\a.md", r"C:\tmp\b.md"])
    assert new_paths == [r"C:\tmp\b.md"]
    assert skipped == [r"C:\tmp\a.md"]

    sfu.clear_sent_files_for_session("s1")
    new_paths, skipped = sfu._partition_sent_files("s1", [r"C:\tmp\a.md"])
    assert new_paths == [r"C:\tmp\a.md"]
    assert skipped == []


def test_partition_resends_when_file_bytes_change(tmp_path):
    file_path = tmp_path / "demo.skill"
    file_path.write_bytes(b"version-1")
    path = str(file_path)

    new_paths, skipped = sfu._partition_sent_files("s-digest", [path])
    assert new_paths == [path]
    assert skipped == []
    sfu._mark_files_sent("s-digest", [path])

    unchanged, skipped = sfu._partition_sent_files("s-digest", [path])
    assert unchanged == []
    assert skipped == [path]

    file_path.write_bytes(b"version-2")
    changed, skipped = sfu._partition_sent_files("s-digest", [path])
    assert changed == [path]
    assert skipped == []


def test_download_token_tracks_file_bytes(tmp_path):
    file_path = tmp_path / "demo.skill"
    file_path.write_bytes(b"version-1")

    first = build_file_download_info(str(file_path), "demo.skill", "session-1")
    file_path.write_bytes(b"version-2")
    second = build_file_download_info(str(file_path), "demo.skill", "session-1")
    legacy = generate_file_download_token(str(file_path), "session-1")

    assert first["download_token"] != second["download_token"]
    first_payload = validate_file_download_token(first["download_token"])
    second_payload = validate_file_download_token(second["download_token"])
    legacy_payload = validate_file_download_token(legacy)
    assert first_payload is not None and second_payload is not None
    assert first_payload["digest"] != second_payload["digest"]
    assert "exp" not in first_payload
    assert legacy_payload is not None
    assert "digest" not in legacy_payload


def test_download_info_includes_agentos_user_id_in_url(tmp_path):
    file_path = tmp_path / "report.txt"
    file_path.write_text("hello", encoding="utf-8")

    info = build_file_download_info(
        str(file_path), "report.txt", "session-1", user_id="user-1"
    )

    assert "user_id=user-1" in info["download_url"]
    payload = validate_file_download_token(info["download_token"])
    assert payload is not None
    assert "exp" not in payload


def test_send_file_skips_duplicate_after_success(tmp_path):
    file_path = tmp_path / "handoff.md"
    file_path.write_text("hello", encoding="utf-8")

    toolkit = sfu.SendFileToolkit(
        request_id="r1",
        session_id="sess-1",
        channel_id="web",
    )
    pushed: list[dict] = []

    async def _push(message: dict) -> bool:
        pushed.append(message)
        return True

    with patch.object(sfu, "send_runtime_push", _push), patch(
        "jiuwenswarm.server.runtime.session.session_history.append_history_record",
    ):
        first = asyncio.run(toolkit.send_file(str(file_path)))
        second = asyncio.run(toolkit.send_file(str(file_path)))

    assert "成功发送" in first
    assert "最终交付文件已位于当前项目目录" not in first
    assert "跳过重复投递" in second
    assert len(pushed) == 1


def test_send_file_resends_when_content_changes(tmp_path):
    file_path = tmp_path / "demo.skill"
    file_path.write_bytes(b"version-1")
    toolkit = sfu.SendFileToolkit(
        request_id="r-digest",
        session_id="sess-digest",
        channel_id="web",
    )
    pushed: list[dict] = []

    async def _push(message: dict) -> bool:
        pushed.append(message)
        return True

    with patch.object(sfu, "send_runtime_push", _push), patch(
        "jiuwenswarm.server.runtime.session.session_history.append_history_record",
    ):
        first = asyncio.run(toolkit.send_file(str(file_path)))
        file_path.write_bytes(b"version-2")
        second = asyncio.run(toolkit.send_file(str(file_path)))

    assert "成功发送" in first
    assert "成功发送" in second
    assert "跳过重复投递" not in second
    assert len(pushed) == 2
    first_token = pushed[0]["payload"]["files"][0]["download_token"]
    second_token = pushed[1]["payload"]["files"][0]["download_token"]
    assert first_token != second_token


def test_history_failure_after_push_does_not_duplicate_delivery(tmp_path):
    file_path = tmp_path / "delivered.md"
    file_path.write_text("hello", encoding="utf-8")
    toolkit = sfu.SendFileToolkit(
        request_id="r-history",
        session_id="sess-history",
        channel_id="web",
    )
    pushed: list[dict] = []

    async def _push(message: dict) -> bool:
        pushed.append(message)
        return True

    with patch.object(sfu, "send_runtime_push", _push), patch(
        "jiuwenswarm.server.runtime.session.session_history.append_history_record",
        side_effect=OSError("history unavailable"),
    ):
        first = asyncio.run(toolkit.send_file(str(file_path)))
        second = asyncio.run(toolkit.send_file(str(file_path)))

    assert "成功发送" in first
    assert "跳过重复投递" in second
    assert len(pushed) == 1


def test_send_file_materializes_team_workspace_files_in_project(tmp_path):
    team_root = tmp_path / "team-workspace"
    project_root = tmp_path / "project"
    source = team_root / "reports" / "poem-gu.txt"
    source.parent.mkdir(parents=True)
    source.write_text("古诗", encoding="utf-8")

    toolkit = sfu.SendFileToolkit(
        request_id="r2",
        session_id="sess-2",
        channel_id="web",
        project_dir=str(project_root),
        team_workspace_root=str(team_root),
    )
    pushed: list[dict] = []

    async def _push(message: dict) -> bool:
        pushed.append(message)
        return True

    with patch.object(sfu, "send_runtime_push", _push), patch(
        "jiuwenswarm.server.runtime.session.session_history.append_history_record",
    ) as append_history:
        result = asyncio.run(toolkit.send_file(str(source)))

    delivered = project_root / "reports" / "poem-gu.txt"
    assert "成功发送" in result
    assert delivered.read_text(encoding="utf-8") == "古诗"
    payload = pushed[0]["payload"]["files"]
    assert payload[0]["path"] == str(delivered)
    history_extra = append_history.call_args.kwargs["extra"]
    assert history_extra["files"][0]["path"] == str(delivered)


def test_send_file_does_not_move_non_team_files(tmp_path):
    team_root = tmp_path / "team-workspace"
    project_root = tmp_path / "project"
    source = tmp_path / "downloads" / "existing.txt"
    source.parent.mkdir(parents=True)
    source.write_text("existing", encoding="utf-8")

    toolkit = sfu.SendFileToolkit(
        request_id="r3",
        session_id="sess-3",
        channel_id="web",
        project_dir=str(project_root),
        team_workspace_root=str(team_root),
    )

    assert toolkit._materialize_team_deliverable(str(source)) == str(source)
    assert not project_root.exists()


def test_send_file_does_not_overwrite_different_project_file(tmp_path):
    team_root = tmp_path / "team-workspace"
    project_root = tmp_path / "project"
    source = team_root / "result.txt"
    destination = project_root / "result.txt"
    source.parent.mkdir(parents=True)
    destination.parent.mkdir(parents=True)
    source.write_text("new", encoding="utf-8")
    destination.write_text("user-owned", encoding="utf-8")

    toolkit = sfu.SendFileToolkit(
        request_id="r4",
        session_id="sess-4",
        channel_id="web",
        project_dir=str(project_root),
        team_workspace_root=str(team_root),
    )

    with pytest.raises(FileExistsError):
        toolkit._materialize_team_deliverable(str(source))
    assert destination.read_text(encoding="utf-8") == "user-owned"


def test_send_file_resolves_project_from_session_and_infers_team_root(tmp_path):
    team_root = tmp_path / ".agent_teams" / "writers" / "team-workspace"
    project_root = tmp_path / "project"
    source = team_root / "poem.txt"
    source.parent.mkdir(parents=True)
    source.write_text("poem", encoding="utf-8")
    toolkit = sfu.SendFileToolkit(
        request_id="r5",
        session_id="sess-5",
        channel_id="web",
    )

    with patch(
        "jiuwenswarm.server.runtime.session.session_metadata.get_session_metadata",
        return_value={"project_dir": str(project_root)},
    ):
        delivered = toolkit._materialize_team_deliverable(str(source))

    assert delivered == str(project_root / "poem.txt")
    assert (project_root / "poem.txt").read_text(encoding="utf-8") == "poem"


def test_send_file_keeps_worktree_file_in_worktree(tmp_path):
    project_root = tmp_path / "project"
    worktree_root = tmp_path / ".worktrees" / "member-1"
    source = worktree_root / "src" / "feature.py"
    source.parent.mkdir(parents=True)
    source.write_text("feature = True", encoding="utf-8")
    toolkit = sfu.SendFileToolkit(
        request_id="r6",
        session_id="sess-6",
        channel_id="web",
        project_dir=str(project_root),
        team_workspace_root=str(tmp_path / ".agent_teams" / "team" / "team-workspace"),
    )

    assert toolkit._materialize_team_deliverable(str(source)) == str(source)
    assert not project_root.exists()


def test_send_file_force_resends_after_duplicate(tmp_path):
    file_path = tmp_path / "ai_chip_report.md"
    file_path.write_text("hello", encoding="utf-8")

    toolkit = sfu.SendFileToolkit(
        request_id="r-resend",
        session_id="sess-resend",
        channel_id="officeclaw",
    )
    pushed: list[dict] = []

    async def _push(message: dict) -> bool:
        pushed.append(message)
        return True

    with patch.object(sfu, "send_runtime_push", _push), patch(
        "jiuwenswarm.server.runtime.session.session_history.append_history_record",
    ):
        first = asyncio.run(toolkit.send_file(str(file_path)))
        second = asyncio.run(toolkit.send_file(str(file_path)))
        third = asyncio.run(toolkit.send_file(str(file_path), force=True))

    assert "成功发送" in first
    assert "跳过重复投递" in second
    assert "成功发送" in third
    assert len(pushed) == 2


def test_duplicate_skip_returns_a_usable_file_reference(tmp_path):
    file_path = tmp_path / "ai_chip_report.html"
    file_path.write_text("<html></html>", encoding="utf-8")

    toolkit = sfu.SendFileToolkit(
        request_id="r-skip",
        session_id="sess-skip",
        channel_id="officeclaw",
    )
    pushed: list[dict] = []

    async def _push(message: dict) -> bool:
        pushed.append(message)
        return True

    fake_build = MagicMock(
        return_value={"download_url": "https://example.test/file", "size": 13}
    )
    # The skip-link helper reads the builder from file_download_token; the
    # delivery payload builder reads it through the web_file_download
    # re-export. Patch both views for a deterministic run.
    with patch.object(sfu, "send_runtime_push", _push), patch(
        "jiuwenswarm.server.runtime.session.session_history.append_history_record",
    ), patch(
        "jiuwenswarm.common.file_download_token.build_file_download_info",
        fake_build,
    ), patch(
        "jiuwenswarm.agents.harness.common.tools.web_file_download."
        "build_file_download_info",
        fake_build,
    ):
        asyncio.run(toolkit.send_file(str(file_path)))
        fake_build.reset_mock()
        skipped = asyncio.run(toolkit.send_file(str(file_path)))

    assert "跳过重复投递" in skipped
    assert "可直接使用以下链接下载" in skipped
    assert "https://example.test/file" in skipped
    assert fake_build.call_count == 1


def test_all_missing_files_return_non_retryable_contract(tmp_path):
    toolkit = sfu.SendFileToolkit(
        request_id="r-contract",
        session_id="sess-contract",
        channel_id="officeclaw",
    )
    pushed: list[dict] = []

    async def _push(message: dict) -> bool:
        pushed.append(message)
        return True

    with patch.object(sfu, "send_runtime_push", _push):
        result = asyncio.run(
            toolkit.send_file(str(tmp_path / "does_not_exist.md"))
        )

    payload = json.loads(result)
    assert payload["contract"] == "jiuwenswarm.non_retryable.v1"
    assert payload["retryable"] is False
    assert payload["suggested_tool"] == "read_file"
    assert "does_not_exist.md" in payload["error"]
    assert pushed == []


def test_duplicate_skip_enterprise_authorized_uses_obs_link(tmp_path):
    """企业 + 授权会话组合：skip-link 分支顺序镜像投递路径（企业 obs 优先），
    不因 asset_owner 缺失回退纯路径文本（检视 SF-12818-R2-001 回归）。"""
    file_path = tmp_path / "ent_report.md"
    file_path.write_text("ent", encoding="utf-8")

    toolkit = sfu.SendFileToolkit(
        request_id="r-skip-ent",
        session_id="sess-skip-ent",
        channel_id="officeclaw",
    )
    pushed: list[dict] = []

    async def _push(message: dict) -> bool:
        pushed.append(message)
        return True

    fake_obs = MagicMock(
        return_value={"download_url": "https://obs.example/file", "size": 3}
    )
    fake_verified = MagicMock(
        side_effect=AssertionError("verified builder must not run in enterprise branch")
    )
    real_snapshot = toolkit._snapshot_runtime_envelope

    def _fake_snapshot():
        import dataclasses

        env = real_snapshot()
        # 企业 + 授权组合：asset_owner 恒 None（快照层注入规则）。
        return dataclasses.replace(
            env, require_execution_authorization=True, asset_owner=None
        )

    with patch.object(sfu, "send_runtime_push", _push), patch(
        "jiuwenswarm.server.runtime.session.session_history.append_history_record",
    ), patch(
        "jiuwenswarm.enterprise.is_enterprise", return_value=True,
    ), patch.object(
        toolkit, "_snapshot_runtime_envelope", _fake_snapshot,
    ), patch.object(
        sfu.SendFileToolkit,
        "_consume_execution_authorization",
        staticmethod(lambda **kwargs: (SimpleNamespace(resolved_path=file_path),)),
    ), patch(
        "jiuwenswarm.agents.harness.common.tools.obs_file_delivery."
        "build_object_file_download_info",
        fake_obs,
    ), patch(
        "jiuwenswarm.agents.harness.common.tools.web_file_download."
        "build_verified_asset_download_info",
        fake_verified,
    ):
        asyncio.run(toolkit.send_file(str(file_path)))
        skipped = asyncio.run(toolkit.send_file(str(file_path)))

    # 第二次（去重跳过）必须给 obs 下载链接，而不是回退纯路径文本。
    assert "https://obs.example/file" in skipped
    fake_obs.assert_called()
    fake_verified.assert_not_called()
