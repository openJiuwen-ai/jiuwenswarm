"""Read the saved PPT task specification for the workbench."""

import json
from pathlib import Path
from typing import Any

from jiuwenswarm.agents.harness.common.rsi.errors import RsiBadRequest


def load_brief(root: Path) -> dict[str, Any] | None:
    path = root / "brief.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None


def load_brief_snapshot(root: Path) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    from openjiuwen.rsi.artifact_rsi.ppt_opt.flow.state import load_task

    if not (root / "task.json").is_file():
        return None, None
    # run_rounds holds the SDK lock during model calls. Read atomic revision
    # snapshots rather than competing with that lock on every UI poll.
    for _ in range(3):
        task = load_task(root)
        revision_path = root / "briefs" / f"revision-{task.get('brief_revision', 0)}.json"
        brief = json.loads(revision_path.read_text(encoding="utf-8")) if revision_path.exists() else load_brief(root)
        latest = load_task(root)
        if latest.get("brief_revision") == task.get("brief_revision"):
            return latest, brief
    raise RsiBadRequest("需求版本正在更新，请重试")

