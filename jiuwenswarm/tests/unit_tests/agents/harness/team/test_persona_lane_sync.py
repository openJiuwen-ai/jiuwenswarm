# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Unit tests for restore-time leader persona lane propagation."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from openjiuwen.agent_teams.team_workspace.frontmatter import (
    body_sha256,
    is_evolved,
    read_frontmatter,
)

from jiuwenswarm.agents.harness.team import persona_lane_sync
from jiuwenswarm.agents.harness.team.persona_lane_sync import (
    OWNER_PROMPT_SEGMENT,
    sync_leader_prompt_lane,
)
from jiuwenswarm.agents.swarm.group_org_bootstrap import (
    _FOLLOWUP_PROMPT_SUFFIX,
    _MEMBER_SILENCE,
    _OWNER_PROMPT_SUFFIX,
)

TEAM = "jiuwen_team_web_demo"
LEADER = "team-leader"


def _spec(prompt: str = "新人设", group: str | None = "agent-group-x") -> SimpleNamespace:
    return SimpleNamespace(
        agent_group_name=group,
        team_name=TEAM,
        leader=SimpleNamespace(member_name=LEADER, prompt=prompt),
    )


def _lane_path(tmp_path):
    return (
        tmp_path
        / TEAM
        / "workspaces"
        / f"{LEADER}_workspace"
        / "prompts"
        / "identity"
        / "member_prompt.md"
    )


def _write_lane(path, body: str, *, baseline: str | None = None, updated_at: int = 1000,
                propagated: str | None = None) -> None:
    meta = {
        "kind": "prompt",
        "name": "member_prompt",
        "baseline_sha256": body_sha256(body) if baseline is None else baseline,
        "evolved": False,
        "updated_at": updated_at,
    }
    if propagated is not None:
        meta["propagated_sha256"] = propagated
    from openjiuwen.agent_teams.team_workspace.frontmatter import write_frontmatter

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(write_frontmatter(meta, body), encoding="utf-8")


def _meta_of(path):
    meta, body = read_frontmatter(path.read_text(encoding="utf-8"))
    return meta, body


@pytest.fixture()
def lane(tmp_path, monkeypatch):
    """Redirect the openjiuwen team-home lookup into tmp_path."""
    monkeypatch.setattr(
        persona_lane_sync,
        "team_member_workspace_dir",
        lambda team_name, member_name: tmp_path / team_name / "workspaces" / f"{member_name}_workspace",
    )
    return _lane_path(tmp_path)


def test_propagates_edited_persona_and_marks_evolved(lane):
    """The core delivery: stale baseline + bumped updated_at + marker."""
    _write_lane(lane, "旧人设")

    assert sync_leader_prompt_lane(_spec("新人设")) is True

    meta, body = _meta_of(lane)
    assert body == "新人设"
    assert meta["updated_at"] > 1000  # delta re-announce probe must move
    assert meta["baseline_sha256"] == body_sha256("旧人设")  # left stale on purpose
    assert is_evolved(meta, body)  # overlay beats the stale DB row
    assert meta["propagated_sha256"] == body_sha256("新人设")


def test_second_sync_is_idempotent(lane):
    _write_lane(lane, "旧人设")
    assert sync_leader_prompt_lane(_spec("新人设")) is True
    meta_before, _ = _meta_of(lane)

    assert sync_leader_prompt_lane(_spec("新人设")) is False

    meta_after, _ = _meta_of(lane)
    assert meta_after["updated_at"] == meta_before["updated_at"]


def test_identical_body_is_skipped_without_touch(lane):
    _write_lane(lane, "新人设")

    assert sync_leader_prompt_lane(_spec("新人设")) is False

    meta, _ = _meta_of(lane)
    assert meta["updated_at"] == 1000


def test_hand_evolved_lane_wins(lane):
    """Divergence without our marker is a hand evolution: never overwrite."""
    _write_lane(lane, "用户手改的人设", baseline=body_sha256("原始人设"))

    assert sync_leader_prompt_lane(_spec("新人设")) is False

    _, body = _meta_of(lane)
    assert body == "用户手改的人设"


def test_repropagation_after_our_previous_write(lane):
    """Our own marker authorizes the next overwrite (edit → restore → edit)."""
    _write_lane(
        lane, "V1", baseline=body_sha256("V0"), propagated=body_sha256("V1")
    )

    assert sync_leader_prompt_lane(_spec("V2")) is True

    meta, body = _meta_of(lane)
    assert body == "V2"
    assert meta["propagated_sha256"] == body_sha256("V2")


def test_unedited_restore_keeps_runtime_appended_segment(lane):
    """CR-006: a never-edited team cold-restores with spec.prompt = rendered
    text while the lane carries rendered + owner instruction / group-chat
    suffix; the prefix guard must keep the appended segment.
    """
    _write_lane(lane, "新人设\n\n追加的属主指令")

    assert sync_leader_prompt_lane(_spec("新人设")) is False

    _, body = _meta_of(lane)
    assert body == "新人设\n\n追加的属主指令"


def test_runtime_append_after_own_write_is_kept(lane):
    """Same guard when the lane was ours first and the runtime appended later:
    the marker no longer matches the body, so the append wins.
    """
    _write_lane(
        lane,
        "新人设\n\n追加的属主指令",
        baseline=body_sha256("V0"),
        propagated=body_sha256("新人设"),
    )

    assert sync_leader_prompt_lane(_spec("新人设")) is False

    _, body = _meta_of(lane)
    assert body == "新人设\n\n追加的属主指令"


def test_edited_restore_delivers_edit_with_owner_segment(lane):
    """Batch restore appends the owner instruction to the spec BEFORE syncing,
    so an edited persona overwrites the lane with the full prompt: the edit
    lands and the owner segment survives (CR-006).
    """
    _write_lane(lane, "旧人设\n\n属主指令")

    assert sync_leader_prompt_lane(_spec("新人设\n\n属主指令")) is True

    _, body = _meta_of(lane)
    assert body == "新人设\n\n属主指令"


def test_chat_restore_after_batch_sync_keeps_owner_segment(lane):
    """The batch activation synced the full owner prompt (marker = sha(body));
    a later chat-path restore spec carries the bare persona and cannot
    re-derive the owner segment. Our own write must keep the segment instead
    of stripping the leader's owner role.
    """
    body = f"旧人设\n\n{OWNER_PROMPT_SEGMENT}"
    _write_lane(lane, body, baseline=body_sha256("V0"), propagated=body_sha256(body))

    assert sync_leader_prompt_lane(_spec("旧人设")) is False

    _, after = _meta_of(lane)
    assert after == body


def test_chat_restore_edit_after_batch_sync_preserves_owner_segment(lane):
    """An edited persona lands and the owner segment survives the overwrite."""
    body = f"旧人设\n\n{OWNER_PROMPT_SEGMENT}"
    _write_lane(lane, body, baseline=body_sha256("V0"), propagated=body_sha256(body))

    assert sync_leader_prompt_lane(_spec("新人设")) is True

    meta, after = _meta_of(lane)
    assert after == f"新人设\n\n{OWNER_PROMPT_SEGMENT}"
    assert meta["propagated_sha256"] == body_sha256(after)


@pytest.mark.parametrize(
    "suffix", [_OWNER_PROMPT_SUFFIX, _MEMBER_SILENCE, _FOLLOWUP_PROMPT_SUFFIX]
)
def test_build_lane_group_suffix_survives_edit(lane, suffix):
    """A build-written lane carries the group-chat suffix as its only storage;
    an edited cold restore must re-append it instead of dropping it.
    """
    _write_lane(lane, f"旧人设\n{suffix}")

    assert sync_leader_prompt_lane(_spec("新人设")) is True

    meta, body = _meta_of(lane)
    assert body == f"新人设{suffix}"
    assert meta["propagated_sha256"] == body_sha256(body)


def test_group_suffix_sync_is_idempotent(lane):
    """The rewritten lane (persona + suffix) matches the next sync's output:
    no second rewrite, no updated_at churn.
    """
    _write_lane(lane, f"旧人设\n{_OWNER_PROMPT_SUFFIX}")
    assert sync_leader_prompt_lane(_spec("新人设")) is True
    meta_before, _ = _meta_of(lane)

    assert sync_leader_prompt_lane(_spec("新人设")) is False

    meta_after, body_after = _meta_of(lane)
    assert body_after == f"新人设{_OWNER_PROMPT_SUFFIX}"
    assert meta_after["updated_at"] == meta_before["updated_at"]


def test_batch_spec_keeps_group_suffix(lane):
    """Stacked segments: the batch spec already carries the owner segment, so
    only the lane's group-chat suffix is preserved on top of the new prompt.
    """
    _write_lane(lane, f"旧人设\n{_OWNER_PROMPT_SUFFIX}")

    spec_prompt = f"新人设\n\n{OWNER_PROMPT_SEGMENT}"
    assert sync_leader_prompt_lane(_spec(spec_prompt)) is True

    _, body = _meta_of(lane)
    assert body == f"{spec_prompt}{_OWNER_PROMPT_SUFFIX}"


def test_own_write_with_group_suffix_repropagates(lane):
    """Our previous write carried a group suffix (marker match): the next
    edited restore re-delivers the persona and keeps the suffix.
    """
    body = f"旧人设{_MEMBER_SILENCE}"
    _write_lane(lane, body, baseline=body_sha256("V0"), propagated=body_sha256(body))

    assert sync_leader_prompt_lane(_spec("新人设")) is True

    meta, after = _meta_of(lane)
    assert after == f"新人设{_MEMBER_SILENCE}"
    assert meta["propagated_sha256"] == body_sha256(after)


def test_revert_to_prefix_of_own_previous_write_is_delivered(lane):
    """A shortened persona that is a prefix of the lane body still lands when
    the body is our own previous write (marker match), not a runtime append.
    """
    _write_lane(
        lane,
        "新人设V2",
        baseline=body_sha256("V0"),
        propagated=body_sha256("新人设V2"),
    )

    assert sync_leader_prompt_lane(_spec("新人设")) is True

    _, body = _meta_of(lane)
    assert body == "新人设"


def test_missing_lane_file_is_never_created(lane):
    assert sync_leader_prompt_lane(_spec("新人设")) is False
    assert not lane.exists()


def test_symlinked_member_workspace_is_skipped(tmp_path, lane):
    """Predefined-member workspaces link into a shared home: no cross-team leak."""
    shared = tmp_path / "shared_members" / "content-writer"
    link = tmp_path / TEAM / "workspaces" / f"{LEADER}_workspace"
    link.parent.mkdir(parents=True)
    link.symlink_to(shared)
    real_lane = shared / "prompts" / "identity" / "member_prompt.md"
    _write_lane(real_lane, "旧人设")

    assert sync_leader_prompt_lane(_spec("新人设")) is False

    # Read through the resolver's own path: the guard must stop the write
    # before it follows the link into the shared home.
    _, body = _meta_of(lane)
    assert body == "旧人设"


@pytest.mark.parametrize(
    "spec",
    [
        _spec(group=None),  # not an AgentGroup team
        _spec(prompt=""),  # nothing to deliver
        SimpleNamespace(agent_group_name="g", team_name=TEAM, leader=None),
    ],
)
def test_guard_shapes_noop(lane, spec):
    _write_lane(lane, "旧人设")
    assert sync_leader_prompt_lane(spec) is False
    _, body = _meta_of(lane)
    assert body == "旧人设"


def test_malformed_frontmatter_never_raises(lane):
    lane.parent.mkdir(parents=True)
    lane.write_text("---\n{broken: [yaml\n---\n旧人设", encoding="utf-8")

    assert sync_leader_prompt_lane(_spec("新人设")) is False

    assert lane.read_text(encoding="utf-8").startswith("---\n{broken")


def test_hand_written_file_without_frontmatter_wins(lane):
    """No frontmatter = hand-written body, always evolved: leave it alone."""
    lane.parent.mkdir(parents=True)
    lane.write_text("手写人设", encoding="utf-8")

    assert sync_leader_prompt_lane(_spec("新人设")) is False

    assert lane.read_text(encoding="utf-8") == "手写人设"
