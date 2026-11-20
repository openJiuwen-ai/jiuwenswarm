"""Persist a user-edited PPT brief before resuming the worker."""

import json
import time
from pathlib import Path
from typing import Any

from jiuwenswarm.agents.harness.common.rsi.errors import RsiBadRequest


def load_brief(root: Path) -> dict[str, Any] | None:
    path = root / "brief.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None


def load_brief_snapshot(root: Path) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    from openjiuwen.rsi.artifact_rsi.ppt_opt.state import load_task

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


def normalize_brief(data: dict[str, Any]) -> dict[str, Any]:
    from openjiuwen.rsi.artifact_rsi.ppt_opt.brief.schema import PptBrief

    payload = dict(data)
    if not str(payload.get("topic") or "").strip():
        raise RsiBadRequest("请填写主题")
    payload.setdefault("input_kind", "topic")
    payload["status"] = "confirmed"
    for key in ("material_paths", "hard_requirements"):
        values = payload.get(key, [])
        if isinstance(values, list) and all(isinstance(value, str) for value in values):
            payload[key] = [value.strip() for value in values if value.strip()]
    if payload["input_kind"] == "edit":
        raise RsiBadRequest("此工作台不支持编辑已有演示文稿")
    if payload["input_kind"] in {"material", "template"} and not payload.get("material_paths"):
        payload["input_kind"] = "topic"
    if payload["input_kind"] != "template":
        payload["template_branch"] = None
        payload["template_reason"] = ""
    elif not payload.get("template_branch"):
        payload["template_branch"] = "adapt"
    try:
        brief = PptBrief.model_validate(payload)
    except ValueError as exc:
        raise RsiBadRequest(f"Brief 字段无效：{exc}") from exc
    if any(not Path(path).is_absolute() for path in brief.material_paths):
        raise RsiBadRequest("素材或模板文件请填写绝对路径")
    return brief.model_dump()


def save_confirmed_brief(root: Path, revision: int, data: dict[str, Any]) -> None:
    from openjiuwen.rsi.artifact_rsi.ppt_opt.state import load_task, task_lock, write_json

    brief = normalize_brief(data)
    with task_lock(root):
        task = load_task(root)
        confirmation = task.get("brief_confirmation") or {}
        if task.get("status") != "WAIT_USER":
            raise RsiBadRequest("任务不在等待确认阶段，请刷新")
        if confirmation:
            if revision in {confirmation.get("source_revision"), task.get("brief_revision")} and load_brief(root) == brief:
                return  # A prior save succeeded but resuming the worker failed.
            raise RsiBadRequest("Brief 已确认，请刷新")
        if revision != int(task.get("brief_revision") or 0):
            raise RsiBadRequest("Brief 版本已过期，请刷新后重新确认")
        next_revision = revision + 1
        task.update(
            brief_revision=next_revision,
            wait_reason="brief_confirmation",
            question="",
            brief_confirmation={"revision": next_revision, "source_revision": revision,
                                "source": "user", "at": time.time()},
        )
        paths = [root / "brief.json", root / "briefs" / f"revision-{next_revision}.json", root / "task.json"]
        before = {path: json.loads(path.read_text(encoding="utf-8")) if path.exists() else None for path in paths}
        try:
            write_json(paths[0], brief)
            write_json(paths[1], brief)
            write_json(paths[2], task)
        except Exception:
            for path, previous in before.items():
                if previous is None:
                    path.unlink(missing_ok=True)
                else:
                    write_json(path, previous)
            raise
