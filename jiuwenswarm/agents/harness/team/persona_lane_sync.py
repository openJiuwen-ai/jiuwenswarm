# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Restore-time propagation of edited AgentGroup personas into the team lane.

A cold-restored team never re-runs ``build_team``: its leader keeps serving
the persona snapshotted at build time, because the group-package content
lives only in the ``member_prompt`` lane file / member DB row, and the
identity channel re-announces a lane body only when the frontmatter
``updated_at`` moves past the stamp recorded in session state. Rewriting the
lane here — through the official evolution frontmatter, leaving
``baseline_sha256`` stale so the new body counts as evolved and wins over the
stale DB row — is what makes "edits take effect on next launch/restore" hold
for restore as well.

Cold-restore call sites only: a pool-resident (live) team must keep running
its in-memory old config. Predefined members are deliberately out of scope —
their workspaces are symlinks into a member home shared across teams, so a
file write there would leak one team's package render into every other team
using the same member; only the leader's in-team real workspace is safe.
"""

from __future__ import annotations

import logging
import time
from typing import Any

from openjiuwen.agent_teams.paths import team_member_workspace_dir
from openjiuwen.agent_teams.team_workspace.frontmatter import (
    atomic_write,
    body_sha256,
    is_evolved,
    read_frontmatter,
    write_frontmatter,
)
from openjiuwen.agent_teams.team_workspace.layout import WorkspaceLayout

logger = logging.getLogger(__name__)

# Frontmatter key recording the body this hook last propagated. A divergence
# from baseline carrying this marker is ours to overwrite; any other
# divergence is a hand evolution and always wins (framework rule).
_PROPAGATED_KEY = "propagated_sha256"

# Owner segment the expert-team batch activation appends to the leader prompt
# (server/runtime/expert_team_batch.py imports it from here). Defined here
# because restore sync must recognize and preserve it: a chat-path restore
# spec carries the bare package persona and cannot re-derive the segment.
OWNER_PROMPT_SEGMENT = (
    "You also own this team organization. Keep your expert role, receive the user's requests, "
    "coordinate the other invited expert teams, and deliver the final result to the user. "
    "Do not create a separate coordinator team to take over this responsibility."
)
_OWNER_SUFFIX = f"\n\n{OWNER_PROMPT_SEGMENT}"

# Cap on stacked trailing segments recognized in one lane body.
_MAX_PRESERVED_SEGMENTS = 3


def _known_runtime_segments() -> tuple[str, ...]:
    """Instruction blocks the runtime appends to a leader prompt.

    A restore spec can never re-derive them, so a lane rewrite must carry
    them over. Imported lazily: the swarm bootstrap module sits outside
    this package's import cone.
    """
    try:
        from jiuwenswarm.agents.swarm.group_org_bootstrap import (
            _FOLLOWUP_PROMPT_SUFFIX,
            _MEMBER_SILENCE,
            _OWNER_PROMPT_SUFFIX,
        )
    except ImportError:
        # Keep the owner-segment preservation working on its own.
        return (_OWNER_SUFFIX,)
    return (
        _OWNER_SUFFIX,
        _OWNER_PROMPT_SUFFIX,
        _MEMBER_SILENCE,
        _FOLLOWUP_PROMPT_SUFFIX,
    )


def _preserved_runtime_tail(body: str, prompt: str) -> str:
    """Trailing runtime segments in ``body`` that ``prompt`` does not carry."""
    segments = _known_runtime_segments()
    tail: list[str] = []
    rest = body
    for _ in range(_MAX_PRESERVED_SEGMENTS):
        matched = ""
        for seg in segments:
            if rest.endswith(seg) and not prompt.endswith(seg):
                matched = seg
                break
        if not matched:
            break
        tail.append(matched)
        rest = rest[: -len(matched)]
    return "".join(reversed(tail))


def sync_leader_prompt_lane(spec: Any) -> bool:
    """Refresh the leader ``member_prompt`` lane from a freshly enriched spec.

    Returns True when the lane file was rewritten. Deliberately conservative:
    any unexpected shape (non-AgentGroup spec, missing lane, symlinked member
    workspace, unreadable frontmatter, hand-evolved body, identical body)
    leaves the file untouched and returns False. Never raises — a cosmetic
    sync must not be able to fail a restore.
    """
    try:
        return _sync(spec)
    except Exception:  # noqa: BLE001 - restore robustness beats sync success
        logger.warning("[persona-lane-sync] leader lane sync failed", exc_info=True)
        return False


def _sync(spec: Any) -> bool:
    group_name = str(getattr(spec, "agent_group_name", "") or "").strip()
    team_name = str(getattr(spec, "team_name", "") or "").strip()
    leader = getattr(spec, "leader", None)
    leader_name = str(getattr(leader, "member_name", "") or "").strip()
    prompt = getattr(leader, "prompt", "") or ""
    if not (group_name and team_name and leader_name and prompt):
        return False
    member_dir = team_member_workspace_dir(team_name, leader_name)
    if member_dir.is_symlink():
        return False
    path = WorkspaceLayout.member_prompt_file(member_dir)
    if not path.is_file():
        # No lane file: the team was never built with evolution on, or this
        # is a fresh launch where build_team writes the file itself later.
        return False
    meta, body = read_frontmatter(path.read_text(encoding="utf-8"))
    if body == prompt:
        return False
    ours = meta.get(_PROPAGATED_KEY) == body_sha256(body)
    # Runtime-appended instruction blocks (batch owner segment, group-chat
    # suffixes) live only in this lane: carry them across the overwrite.
    preserved = _preserved_runtime_tail(body, prompt)
    if not ours:
        if body.startswith(prompt):
            # The lane carries the prompt plus a runtime-appended segment (owner
            # instruction, group-chat suffix) that the spec cannot re-derive:
            # leave it alone. Our own previous write (marker match) stays
            # overwritable so a revert to a shorter persona is still delivered.
            return False
        if is_evolved(meta, body):
            return False
    new_body = prompt + preserved
    if new_body == body:
        return False
    new_meta = {
        **meta,
        "updated_at": int(round(time.time() * 1000)),
        _PROPAGATED_KEY: body_sha256(new_body),
    }
    atomic_write(path, write_frontmatter(new_meta, new_body))
    logger.info(
        "[persona-lane-sync] leader lane refreshed team=%s member=%s group=%s",
        team_name,
        leader_name,
        group_name,
    )
    return True
