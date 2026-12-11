# coding: utf-8
"""ppt.rsi.workbench / version / render + HTTP 资源定位。"""

from __future__ import annotations

import json
import math
import re
import shutil
from pathlib import Path
from typing import Any
from urllib.parse import quote

from jiuwenswarm.agents.harness.common.rsi.errors import RsiBadRequest, RsiTaskNotFound


_CLOSED_ISSUE_STATUSES = {"closed", "resolved", "rejected"}


def workbench_get(context: Any, params: dict[str, Any]) -> dict[str, Any]:
    task_id = _required(params, "task_id")
    requested = str(params.get("artifact_id") or "").strip()
    if requested and not re.fullmatch(r"art_v[0-9]+", requested, flags=re.IGNORECASE):
        raise RsiBadRequest("无效的演示文稿产物 ID")
    task = _task(context, task_id)
    _assert_presentation(task)
    workbench = _load_workbench(task) or _bootstrap_from_baseline(task)
    # 优化中途/结束后：把 ppt_flow 全部版本（V0/V1/V2…）同步到工作台 tabs。
    workbench = _sync_flow_versions(task, workbench)
    workbench = _merge_live_flow_evaluation(task, workbench)
    # 同步 token / 分数到 presentation_state，供优化结果条轮询展示。
    try:
        from jiuwenswarm.agents.harness.common.rsi.presentation_provider import _sync_live_metrics

        _sync_live_metrics(Path(task.run_dir).expanduser())
    except Exception:  # noqa: BLE001 - metrics sync is best-effort
        pass
    versions = [
        item for item in (workbench.get("versions") or []) if isinstance(item, dict)
    ]
    artifact_id = requested or str(workbench.get("artifact_id") or "art_v0").strip()
    known_ids = {str(item.get("artifact_id") or "") for item in versions}
    # 仅在「未指定版本」且当前 id 已失效时回落到最新；显式请求的 V0 不能被悄悄改成 V2。
    if versions and artifact_id not in known_ids and not requested:
        artifact_id = str(versions[-1].get("artifact_id") or artifact_id)
    session_id = str(params.get("session_id") or task.config.get("rsi_session_id") or "").strip()
    # 切换版本时按对应 deck 重新取页，避免 tabs 都指向同一份 slides。
    active_deck = _deck_for_artifact(task, workbench, artifact_id)
    slide_source = _slide_entries(active_deck) if active_deck is not None else (workbench.get("slides") or [])
    slides = []
    for item in slide_source:
        if not isinstance(item, dict):
            continue
        index = int(item.get("index", 0) or 0)
        title = str(item.get("title") or f"第 {index + 1} 页")
        slides.append(
            {
                "index": index,
                "title": title,
                "thumb_url": _thumb_url(task_id, artifact_id, index, session_id),
                "preview_url": _preview_url(task_id, artifact_id, index, session_id),
                "locked": bool(item.get("locked")),
            }
        )
    if not versions:
        versions = [{"version": "V0", "artifact_id": artifact_id, "label": "V0", "score": None}]
    compare_from = str(params.get("compare_from_artifact_id") or "").strip()
    evaluation_summary = _evaluation_summary_for_artifact(task, workbench, artifact_id)
    selected = next((item for item in versions if item.get("artifact_id") == artifact_id), None)
    if selected is not None and selected.get("score") is not None:
        evaluation_summary = {**(evaluation_summary or {}), "total_score": selected["score"]}
    report = _evaluation_report_for_artifact(task, artifact_id)
    if report:
        open_issue_count = _count_open_issues(report)
    else:
        open_issue_count = int(workbench.get("open_issue_count") or 0)
    question = str(workbench.get("question") or "").strip() or None
    wait_reason = str(workbench.get("wait_reason") or "").strip() or None
    brief_revision = int(workbench.get("brief_revision") or 0)
    from jiuwenswarm.server.rsi.ppt_brief_confirmation import load_brief_snapshot
    flow_ws = Path(task.run_dir).expanduser() / "ppt_flow"
    flow_task, brief = load_brief_snapshot(flow_ws)
    # Prefer live ppt_flow task snapshot when present.
    if flow_task and str(flow_task.get("status") or "") == "WAIT_USER":
        question = str(flow_task.get("question") or question or "").strip() or None
        wait_reason = str(flow_task.get("wait_reason") or wait_reason or "clarification").strip() or None
        brief_revision = int(flow_task.get("brief_revision") or brief_revision or 0)
    elif flow_task:
        # Brief 已确认并进入后续阶段后，清掉陈旧追问，避免前端弹窗假死。
        question = None
        wait_reason = None
        brief_revision = int(flow_task.get("brief_revision") or brief_revision or 0)
        if workbench.get("question") or workbench.get("wait_reason"):
            cleaned = dict(workbench)
            cleaned.update({"question": None, "wait_reason": None})
            try:
                _write_workbench(task, cleaned)
            except OSError:
                pass
    # 有可下载 deck 时必须 ready，并只在此时暴露 download_url（与 HTTP 定位一致）。
    stored_status = str(workbench.get("render_status") or "").strip().lower()
    if active_deck is not None:
        render_status = "failed" if stored_status == "failed" else "ready"
        download_url = _download_url(task_id, artifact_id, session_id)
    else:
        render_status = stored_status if stored_status in {"pending", "ready", "failed"} else "pending"
        if render_status == "ready":
            render_status = "pending"
        download_url = None
    return {
        "task_id": task_id,
        "ppt_backend": task.config.get("ppt_backend", "html"),
        "host_status": _native_host_status(flow_ws) if task.config.get("ppt_backend") == "relay_native" else None,
        "artifact_id": artifact_id,
        "render_status": render_status,
        "versions": versions,
        "slides": slides,
        "evaluation_summary": evaluation_summary,
        "open_issue_count": open_issue_count,
        "evaluated_open_issue_count": (
            open_issue_count if report and isinstance(report.get("issues"), list) else None
        ),
        **(
            {"comparison_rounds": _comparison_rounds(task, versions, compare_from, artifact_id)}
            if compare_from
            else {}
        ),
        "download_url": download_url,
        "brief_question": question,
        "wait_reason": wait_reason,
        "brief_revision": brief_revision,
        "brief": None if wait_reason in {"brief_questions", "outline", "content"} else _public_brief(brief, flow_task),
        "requirement": (
            task.optimization_instruction
            if (flow_task or {}).get("reference_assets")
            else str((flow_task or {}).get("requirement") or "").strip() or None
        ) if wait_reason == "brief_questions" else None,
        "brief_questions": [
            {
                "id": item["id"],
                "title": item["title"],
                "kind": item.get("kind") if item.get("kind") in {"single", "multiple", "text"} else "single",
                "required": bool(item.get("required")),
                "options": [
                    {"id": option["id"], "label": option["label"], "description": option.get("description", "")}
                    for option in item.get("options", [])
                    if isinstance(option, dict)
                ],
            }
            for item in (flow_task or {}).get("brief_questions", [])
            if isinstance(item, dict) and item.get("id") and item.get("title")
        ],
        "brief_answers": _brief_answers(flow_task),
        "reference_ppts": _reference_ppts(flow_task),
        "reference_edit_suggestion": (flow_task or {}).get("reference_edit_suggestion"),
        "reference_edit_request": (brief or {}).get("edit_request"),
        "original_asset_id": (flow_task or {}).get("original_asset_id"),
        "edit_failure": workbench.get("edit_failure"),
        "outline": _stage_document(flow_ws, "outline.json", "slides"),
        "content_pages": _stage_document(flow_ws, "content.json", "pages"),
        "flow_status": str((flow_task or {}).get("status") or "").strip() or None,
        "stage_thought": _stage_thought(flow_ws, str((flow_task or {}).get("status") or ""), wait_reason),
    }


def _public_brief(brief: dict | None, flow_task: dict | None) -> dict | None:
    paths = {asset["path"]: asset["name"] for asset in (flow_task or {}).get("reference_assets", [])}
    if not brief or not paths:
        return brief
    result = dict(brief)
    for key in ("reference_materials", "templates"):
        if isinstance(result.get(key), list):
            result[key] = [paths.get(item, item) for item in result[key]]
    return result


def _reference_ppts(flow_task: dict | None) -> list[dict[str, Any]]:
    state = flow_task or {}
    suggestions = state.get("reference_suggestions", {})
    choices = state.get("reference_choices", {})
    return [
        {
            "asset_id": asset["asset_id"],
            "filename": asset["name"],
            "suggested_role": suggestions.get(asset["asset_id"]),
            "confirmed_role": choices.get(asset["asset_id"]),
        }
        for asset in state.get("reference_assets", [])
    ]


def _brief_answers(flow_task: dict | None) -> dict[str, Any]:
    raw = (flow_task or {}).get("brief_answers")
    if not isinstance(raw, dict):
        return {}
    answers: dict[str, Any] = {}
    for key, value in raw.items():
        if isinstance(value, str):
            answers[str(key)] = value
        elif isinstance(value, list) and all(isinstance(item, str) for item in value):
            answers[str(key)] = value
    return answers


def _stage_thought(root: Path, flow_status: str, wait_reason: str | None) -> str | None:
    shows_thought = flow_status in {"BRIEF_ALIGN", "OUTLINE", "CONTENT"}
    waiting_for_content = wait_reason in {"brief_questions", "outline", "content"}
    if not shows_thought and not waiting_for_content:
        return None
    path = root / "stage_thought.txt"
    if not path.is_file():
        return None
    try:
        text = path.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return text or None


def _stage_document(root: Path, name: str, key: str) -> list[dict[str, Any]] | None:
    path = root / name
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    value = data.get(key) if isinstance(data, dict) else None
    return value if isinstance(value, list) else None


def _mark_pending(task: Any, updated: dict[str, Any], label: str) -> None:
    workbench = _load_workbench(task) or {}
    workbench.update(
        {
            "question": updated.get("question"),
            "wait_reason": updated.get("wait_reason"),
            "brief_revision": updated.get("brief_revision"),
            "render_status": "pending",
            "versions": [{"version": "V0", "artifact_id": "art_v0", "label": label, "score": None}],
        }
    )
    _write_workbench(task, workbench)


def brief_answer(context: Any, params: dict[str, Any]) -> dict[str, Any]:
    """Record questionnaire, outline, or content confirmation and resume training."""
    task_id = _required(params, "task_id")
    task = _task(context, task_id)
    _assert_presentation(task)
    if getattr(task, "stop_state", None) is not None:
        raise RsiBadRequest("请先恢复已停止的任务")
    if task.status in {"TERMINATED", "FAILED", "COMPLETED"}:
        raise RsiBadRequest("当前任务未在等待确认")
    flow_ws = Path(task.run_dir).expanduser() / "ppt_flow"
    flow_task = _load_flow_task(task)
    if flow_task is None or not flow_ws.is_dir():
        raise RsiBadRequest("当前任务没有待确认的 Brief")
    # 幂等：Brief 已确认/流程已离开 WAIT_USER 时，清掉陈旧弹窗字段并直接 resume。
    if str(flow_task.get("status") or "") != "WAIT_USER":
        workbench = _load_workbench(task) or {}
        workbench.update({"question": None, "wait_reason": None})
        try:
            _write_workbench(task, workbench)
        except OSError:
            pass
        return context.task_service.resume(params, worker=context.worker)
    revision_param = params.get("brief_revision")
    revision_required = any(key in params for key in ("brief", "question_answers", "outline", "content_pages"))
    if revision_required and revision_param is None:
        raise RsiBadRequest("请提供需求版本号")
    try:
        revision = int(revision_param if revision_param is not None else flow_task.get("brief_revision") or 0)
    except (ValueError, TypeError) as exc:
        raise RsiBadRequest("需求版本号无效") from exc
    wait_reason = str(flow_task.get("wait_reason") or "clarification").strip()
    if "outline" in params:
        from openjiuwen.rsi.artifact_rsi.ppt_opt.flow.pipeline import confirm_outline
        try:
            updated = confirm_outline(flow_ws, revision, params["outline"])
        except ValueError as exc:
            raise RsiBadRequest(str(exc)) from exc
        _mark_pending(task, updated, "梳理内容中")
        return context.task_service.resume(params, worker=context.worker)
    if "content_pages" in params:
        from openjiuwen.rsi.artifact_rsi.ppt_opt.flow.pipeline import confirm_content
        try:
            updated = confirm_content(flow_ws, revision, params["content_pages"])
        except ValueError as exc:
            raise RsiBadRequest(str(exc)) from exc
        _mark_pending(task, updated, "生成中")
        return context.task_service.resume(params, worker=context.worker)
    if "question_answers" in params:
        if not isinstance(params["question_answers"], dict):
            raise RsiBadRequest("question_answers 必须是对象")
        from openjiuwen.rsi.artifact_rsi.ppt_opt.flow.pipeline import answer_questions
        try:
            reference_options = (
                {"reference_choices": params["reference_choices"]} if "reference_choices" in params else {}
            )
            if "reference_edit_request" in params:
                reference_options["reference_edit_request"] = params["reference_edit_request"]
            updated = answer_questions(flow_ws, revision, params["question_answers"], **reference_options)
        except ValueError as exc:
            raise RsiBadRequest(str(exc)) from exc
        _mark_pending(task, updated, "登记原稿中" if updated.get("original_asset_id") else "梳理大纲中")
        return context.task_service.resume(params, worker=context.worker)
    if wait_reason == "brief_questions":
        raise RsiBadRequest("请先确认全部问题")
    raise RsiBadRequest("当前没有可确认的问卷、大纲或内容")


def version_list(context: Any, params: dict[str, Any]) -> dict[str, Any]:
    payload = workbench_get(context, params)
    return {"versions": payload.get("versions") or []}


def workbench_render(context: Any, params: dict[str, Any]) -> dict[str, Any]:
    task_id = _required(params, "task_id")
    task = _task(context, task_id)
    _assert_presentation(task)
    # 渲染在 Provider run 时已物化；此处幂等接受，便于前端重试。
    return {"accepted": True}


def locate_deck(context: Any, task_id: str, artifact_id: str | None = None) -> Path:
    if artifact_id and not re.fullmatch(r"art_v[0-9]+", artifact_id, flags=re.IGNORECASE):
        raise RsiBadRequest("无效的演示文稿产物 ID")
    task = _task(context, task_id)
    _assert_presentation(task)
    workbench = _sync_flow_versions(task, _load_workbench(task) or _bootstrap_from_baseline(task))
    wanted = str(artifact_id or workbench.get("artifact_id") or "art_v0").strip()
    deck = _deck_for_artifact(task, workbench, wanted)
    if deck is not None:
        return deck
    live = _resolve_flow_deck(task)
    if live is not None:
        return live
    baseline = str(task.artifact_path or task.config.get("artifact_path") or "").strip()
    if baseline and Path(baseline).is_file():
        return Path(baseline)
    raise RsiBadRequest(f"未找到演示文稿产物: {task_id}/{wanted}")


def locate_slide_placeholder(context: Any, task_id: str, artifact_id: str, index: int) -> tuple[bytes, str, str]:
    """Return a lightweight SVG placeholder until real slide rasterization lands."""
    payload = workbench_get(
        context,
        {"task_id": task_id, "artifact_id": artifact_id},
    )
    title = f"第 {index + 1} 页"
    for slide in payload.get("slides") or []:
        if int(slide.get("index", -1)) == index:
            title = str(slide.get("title") or title)
            break
    safe_title = (
        title.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="1280" height="720" viewBox="0 0 1280 720">'
        '<rect width="1280" height="720" fill="#f5f7fb"/>'
        '<rect x="48" y="48" width="1184" height="624" rx="16" fill="#ffffff" stroke="#d5dfed"/>'
        f'<text x="640" y="340" text-anchor="middle" font-size="42" fill="#142339" '
        f'font-family="Microsoft YaHei, Arial, sans-serif">{safe_title}</text>'
        f'<text x="640" y="400" text-anchor="middle" font-size="22" fill="#64748b" '
        f'font-family="Microsoft YaHei, Arial, sans-serif">Slide {index + 1}</text>'
        "</svg>"
    )
    return svg.encode("utf-8"), "image/svg+xml", f"slide-{index}.svg"


def _bootstrap_from_baseline(task: Any) -> dict[str, Any]:
    """When training has not finished yet, still expose the baseline PPTX."""
    baseline = str(task.artifact_path or (task.config or {}).get("artifact_path") or "").strip()
    slides = [{"index": 0, "title": "封面", "locked": False}]
    if baseline and Path(baseline).is_file():
        try:
            from jiuwenswarm.agents.harness.common.rsi.presentation_provider import _slide_titles

            titles = _slide_titles(baseline)
            slides = [{"index": i, "title": title, "locked": False} for i, title in enumerate(titles)]
        except Exception:  # noqa: BLE001 - best-effort bootstrap
            pass
    has_baseline = bool(baseline and Path(baseline).is_file())
    return {
        "task_id": task.task_id,
        "artifact_id": "art_v0",
        # 基线文件可读即可预览；RUNNING 不应挡住已有 PPTX。
        "render_status": "ready" if has_baseline else "pending",
        "versions": [{"version": "V0", "artifact_id": "art_v0", "label": "基线", "score": None}],
        "slides": slides,
        "evaluation_summary": None,
        "open_issue_count": 0,
        "deck_path": baseline if has_baseline else None,
    }


def _load_workbench(task: Any) -> dict[str, Any] | None:
    path = Path(task.run_dir).expanduser() / "ppt_workbench.json"
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def _write_workbench(task: Any, data: dict[str, Any]) -> None:
    path = Path(task.run_dir).expanduser() / "ppt_workbench.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _load_flow_task(task: Any) -> dict[str, Any] | None:
    path = Path(task.run_dir).expanduser() / "ppt_flow" / "task.json"
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def _resolve_flow_deck(task: Any) -> Path | None:
    """Locate the in-progress ppt_flow artifact (e.g. ppt-v0.pptx) if present."""
    flow = _load_flow_task(task)
    if not flow:
        return None
    current = flow.get("current_artifact")
    if not isinstance(current, dict):
        return None
    flow_ws = Path(task.run_dir).expanduser() / "ppt_flow"
    file_uri = str(current.get("file_uri") or "").strip()
    artifact_id = str(current.get("artifact_id") or "").strip()
    if file_uri.startswith("artifact://"):
        try:
            from openjiuwen.rsi.artifact_rsi.ppt_opt.versions import resolve_artifact

            path = resolve_artifact(flow_ws, file_uri)
            if path.is_file():
                return path
        except Exception:  # noqa: BLE001 - fall through to conventional path
            pass
    if artifact_id:
        candidate = flow_ws / "artifacts" / f"{artifact_id}.pptx"
        if candidate.is_file():
            return candidate
    return None


def _native_host_status(workspace: Path) -> str:
    try:
        return str(json.loads((workspace / "native_host_state.json").read_text(encoding="utf-8"))["status"])
    except (OSError, ValueError, KeyError):
        return "pending"


def _publish_flow_deck(task: Any, source: Path, artifact_id: str = "art_v0") -> Path:
    """Copy live ppt_flow deck into the HTTP-facing artifacts tree."""
    dest = Path(task.run_dir).expanduser() / "artifacts" / artifact_id / "deck.pptx"
    dest.parent.mkdir(parents=True, exist_ok=True)
    native = source.with_suffix("") / "native-evidence"
    if (
        dest.is_file()
        and dest.stat().st_size == source.stat().st_size
        and dest.stat().st_mtime >= source.stat().st_mtime
    ):
        if native.is_dir():
            shutil.copytree(native, dest.with_suffix("") / "native-evidence", dirs_exist_ok=True)
        return dest
    shutil.copy2(source, dest)
    if native.is_dir():
        shutil.copytree(native, dest.with_suffix("") / "native-evidence", dirs_exist_ok=True)
    metadata = source.with_suffix("") / "native.json"
    if metadata.is_file():
        dest.with_suffix("").mkdir(exist_ok=True)
        shutil.copyfile(metadata, dest.with_suffix("") / "native.json")
    return dest


def _slide_entries(deck: Path) -> list[dict[str, Any]]:
    try:
        from jiuwenswarm.agents.harness.common.rsi.presentation_provider import _slide_titles

        titles = _slide_titles(str(deck))
    except Exception:  # noqa: BLE001
        titles = ["封面"]
    if not titles:
        titles = ["封面"]
    return [{"index": index, "title": title, "locked": False} for index, title in enumerate(titles)]


def _load_evaluation_report(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def _latest_evaluation_report(task: Any) -> dict[str, Any] | None:
    """Load the newest evaluation report under ppt_flow/rounds.

    Prefer trial-scoped files (rounds/*/trials/ppt-vN/evaluation_report.json);
    round-level copies may keep a stale artifact_id (often ppt-v0).
    """
    rounds_dir = Path(task.run_dir).expanduser() / "ppt_flow" / "rounds"
    if not rounds_dir.is_dir():
        return None
    reports: list[tuple[int, int, Path]] = []
    for child in rounds_dir.iterdir():
        if not child.is_dir() or not child.name.isdigit():
            continue
        round_num = int(child.name)
        trials = child / "trials"
        if trials.is_dir():
            for trial in trials.iterdir():
                path = trial / "evaluation_report.json"
                if path.is_file():
                    # Prefer trial reports over the round-level copy.
                    reports.append((round_num, 1, path))
        path = child / "evaluation_report.json"
        if path.is_file():
            reports.append((round_num, 0, path))
    if not reports:
        return None
    path = max(reports, key=lambda item: (item[0], item[1]))[2]
    return _load_evaluation_report(path)


def _evaluation_summary_from_report(report: dict[str, Any]) -> dict[str, Any]:
    """Expose the probe pass-rate total. Dimension scores stay in the report file."""
    overall = report.get("overall") if isinstance(report.get("overall"), dict) else {}
    total = report.get("total_score")
    if not isinstance(total, (int, float)):
        total = overall.get("total_score")
    return {"total_score": total if isinstance(total, (int, float)) else None}


def _count_open_issues(report: dict[str, Any]) -> int:
    issues = report.get("issues")
    if not isinstance(issues, list):
        return 0
    count = 0
    for issue in issues:
        if not isinstance(issue, dict):
            continue
        status = str(issue.get("status") or "open").strip().lower()
        if status not in _CLOSED_ISSUE_STATUSES:
            count += 1
    return count


def _merge_live_flow_evaluation(task: Any, workbench: dict[str, Any]) -> dict[str, Any]:
    """Attach latest ppt_flow evaluation scores/issues onto the workbench payload."""
    active_id = str(workbench.get("artifact_id") or "")
    report = _evaluation_report_for_artifact(task, active_id) or _latest_evaluation_report(task)
    flow = _load_flow_task(task) or {}
    versions_meta = flow.get("versions") if isinstance(flow.get("versions"), dict) else {}
    summary = workbench.get("evaluation_summary") if isinstance(workbench.get("evaluation_summary"), dict) else None
    open_issues = int(workbench.get("open_issue_count") or 0)
    changed = False
    merged = dict(workbench)

    if report:
        mapped = _evaluation_summary_from_report(report)
        if mapped.get("total_score") is not None and (
            not summary or summary.get("total_score") is None
        ):
            merged["evaluation_summary"] = mapped
            changed = True
            summary = mapped
        open_count = _count_open_issues(report)
        if open_count != open_issues:
            merged["open_issue_count"] = open_count
            changed = True

    # Fill per-version scores from ppt_flow.versions (ppt-vN → art_vN).
    current_versions = [
        dict(item) for item in (merged.get("versions") or []) if isinstance(item, dict)
    ]
    if current_versions and versions_meta:
        for item in current_versions:
            if item.get("score") is not None:
                continue
            art_id = str(item.get("artifact_id") or "")
            match = re.fullmatch(r"art_v(\d+)", art_id, flags=re.IGNORECASE)
            ppt_id = f"ppt-v{match.group(1)}" if match else ""
            meta = versions_meta.get(ppt_id) if ppt_id else None
            if isinstance(meta, dict) and isinstance(meta.get("score"), (int, float)):
                item["score"] = meta.get("score")
                changed = True
        if changed:
            merged["versions"] = current_versions
        active_id = str(merged.get("artifact_id") or "")
        active_score = None
        for item in current_versions:
            score = item.get("score")
            if str(item.get("artifact_id") or "") == active_id and isinstance(score, (int, float)):
                active_score = score
                break
        if active_score is not None and (not summary or summary.get("total_score") is None):
            merged["evaluation_summary"] = {
                **(summary or {}),
                "total_score": active_score,
            }
            changed = True

    if changed:
        try:
            _write_workbench(task, merged)
        except OSError:
            pass
    return merged


def _flow_version_entries(task: Any, flow: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Collect ordered ppt-vN entries from flow task.json + artifacts directory."""
    if flow is None:
        flow = _load_flow_task(task) or {}
    flow_ws = Path(task.run_dir).expanduser() / "ppt_flow"
    versions_meta = flow.get("versions") if isinstance(flow.get("versions"), dict) else {}
    by_num: dict[int, dict[str, Any]] = {}

    def _register(ppt_id: str, meta: dict[str, Any] | None = None) -> None:
        match = re.fullmatch(r"ppt-v(\d+)", str(ppt_id or "").strip(), flags=re.IGNORECASE)
        if not match:
            return
        num = int(match.group(1))
        source = flow_ws / "artifacts" / f"ppt-v{num}.pptx"
        if not source.is_file():
            art = (meta or {}).get("artifact") if isinstance(meta, dict) else None
            file_uri = str((art or {}).get("file_uri") or "").strip() if isinstance(art, dict) else ""
            if file_uri.startswith("artifact://"):
                try:
                    from openjiuwen.rsi.artifact_rsi.ppt_opt.versions import resolve_artifact

                    resolved = resolve_artifact(flow_ws, file_uri)
                    if resolved.is_file():
                        source = resolved
                except Exception:  # noqa: BLE001
                    pass
        if not source.is_file():
            return
        score = None
        version_label = f"V{num}"
        if isinstance(meta, dict):
            if isinstance(meta.get("score"), (int, float)):
                score = meta.get("score")
            art = meta.get("artifact") if isinstance(meta.get("artifact"), dict) else None
            if isinstance(art, dict) and art.get("version"):
                version_label = str(art.get("version"))
        by_num[num] = {
            "num": num,
            "ppt_id": f"ppt-v{num}",
            "artifact_id": f"art_v{num}",
            "version": version_label,
            "label": version_label,
            "score": score,
            "source": source,
        }

    for ppt_id, meta in versions_meta.items():
        _register(str(ppt_id), meta if isinstance(meta, dict) else None)

    arts_dir = flow_ws / "artifacts"
    if arts_dir.is_dir():
        for path in arts_dir.glob("ppt-v*.pptx"):
            if path.name.startswith("~$"):
                continue
            _register(path.stem, versions_meta.get(path.stem) if isinstance(versions_meta, dict) else None)

    # Fallback: only current_artifact known (mid GENERATE before review recorded).
    if not by_num:
        current = flow.get("current_artifact") if isinstance(flow.get("current_artifact"), dict) else {}
        ppt_id = str(current.get("artifact_id") or "").strip()
        if ppt_id:
            _register(ppt_id, {"artifact": current})

    return [by_num[key] for key in sorted(by_num)]


def _scored_flow_versions(task: Any, flow: dict[str, Any]) -> list[dict[str, Any]]:
    """Attribute each usable deck's score to that version alone."""
    entries = _flow_version_entries(task, flow)
    for entry in entries:
        score = entry["score"]
        if not _is_version_score(score):
            report = _evaluation_report_for_artifact(task, entry["artifact_id"])
            score = _evaluation_summary_from_report(report)["total_score"] if report else None
        entry["score"] = score if _is_version_score(score) else None
    return entries


def _is_version_score(score: Any) -> bool:
    return isinstance(score, (int, float)) and not isinstance(score, bool) and math.isfinite(score)


def _preferred_flow_version(entries: list[dict[str, Any]], flow: dict[str, Any]) -> dict[str, Any] | None:
    """Choose the highest scored available version, keeping the earlier one on ties."""
    scored = (item for item in entries if item["score"] is not None)
    best = max(scored, key=lambda item: item["score"], default=None)
    if best is not None or not entries:
        return best
    current = flow.get("current_artifact") or {}
    return next((item for item in entries if item["ppt_id"] == current.get("artifact_id")), entries[-1])


def _deck_for_artifact(task: Any, workbench: dict[str, Any], artifact_id: str) -> Path | None:
    """Locate the PPTX for an artifact; keep parity with HTTP `_locate_deck`."""
    run_dir = Path(task.run_dir).expanduser()
    wanted = str(artifact_id or "").strip()
    if wanted:
        deck = run_dir / "artifacts" / wanted / "deck.pptx"
        if deck.is_file():
            return deck
        # art_vN → ppt_flow/artifacts/ppt-vN.pptx（尚未 publish 到 HTTP 树时）
        match = re.fullmatch(r"art_v(\d+)", wanted, flags=re.IGNORECASE)
        if match:
            live = run_dir / "ppt_flow" / "artifacts" / f"ppt-v{match.group(1)}.pptx"
            if live.is_file():
                return live
    deck_path = str(workbench.get("deck_path") or "").strip()
    matches_workbench = not wanted or wanted == str(workbench.get("artifact_id") or "")
    if matches_workbench and deck_path and Path(deck_path).is_file():
        deck = Path(deck_path).resolve()
        if deck.is_relative_to(run_dir.resolve()):
            return deck
        # 基线可来自用户选取的文件，先发布任务副本供 HTTP 下载。
        if wanted == "art_v0":
            return _publish_flow_deck(task, deck, wanted)
    # 未指定/未匹配时回落当前 flow 产物，避免有文件却一直 pending。
    if not wanted or wanted == str(workbench.get("artifact_id") or "art_v0"):
        return _resolve_flow_deck(task)
    return None


def _evaluation_report_for_artifact(task: Any, artifact_id: str) -> dict[str, Any] | None:
    """Find the evaluation_report whose artifact_id matches ppt-vN / art_vN.

    Prefer rounds/*/trials/ppt-vN/evaluation_report.json — the round-level
    evaluation_report.json is often a stale ppt-v0 copy across later rounds.
    """
    wanted = str(artifact_id or "").strip()
    ppt_id = wanted
    match = re.fullmatch(r"art_v(\d+)", wanted, flags=re.IGNORECASE)
    if match:
        ppt_id = f"ppt-v{match.group(1)}"
    rounds_dir = Path(task.run_dir).expanduser() / "ppt_flow" / "rounds"
    if not rounds_dir.is_dir():
        return None
    reports: list[tuple[int, int, dict[str, Any]]] = []
    for child in rounds_dir.iterdir():
        if not child.is_dir() or not child.name.isdigit():
            continue
        round_num = int(child.name)
        candidates = [
            (1, child / "trials" / ppt_id / "evaluation_report.json"),
            (0, child / "evaluation_report.json"),
        ]
        for rank, path in candidates:
            if not path.is_file():
                continue
            data = _load_evaluation_report(path)
            if data and str(data.get("artifact_id") or "") == ppt_id:
                reports.append((round_num, rank, data))
                break
    if not reports:
        return None
    return max(reports, key=lambda item: (item[0], item[1]))[2]


def _comparison_rounds(
    task: Any, versions: list[dict[str, Any]], before: str, after: str, *, model_evidence: bool = False
) -> list[dict[str, Any]]:
    """Return recorded issue transitions after the earlier version through the later version."""
    artifact_ids = [item.get("artifact_id") for item in versions]
    if before not in artifact_ids or after not in artifact_ids:
        raise RsiBadRequest("对比版本不存在")
    start, end = artifact_ids.index(before), artifact_ids.index(after)
    if start >= end:
        raise RsiBadRequest("请选择两个不同版本，并将较早版本作为对比起点")
    rounds = []
    for version in versions[start + 1:end + 1]:
        report = _evaluation_report_for_artifact(task, version["artifact_id"]) or {}
        issues = report.get("issues")
        tracked = report.get("tracking_version") is not None and isinstance(issues, list)
        changes = dict.fromkeys(("new", "resolved", "reopened"), 0)
        excerpts: dict[str, list[str]] = {change: [] for change in changes}
        excerpt_limit = 6 if model_evidence else 2
        excerpt_length = 500 if model_evidence else 400
        if tracked:
            for issue in issues:
                if not isinstance(issue, dict):
                    continue
                change = issue.get("change")
                if not isinstance(change, str) or change not in changes:
                    continue
                changes[change] += 1
                description = issue.get("description")
                if isinstance(description, str) and description.strip() and len(excerpts[change]) < excerpt_limit:
                    evidence = description.strip()[:excerpt_length]
                    verification = issue.get("verification")
                    verification_text = verification.strip() if isinstance(verification, str) else ""
                    if model_evidence and change == "resolved" and verification_text:
                        evidence += "\n复核记录：" + verification_text[:excerpt_length]
                    excerpts[change].append(evidence)
        rounds.append({
            "artifact_id": version["artifact_id"],
            "version": version.get("version") or version.get("label") or version["artifact_id"],
            "new_count": changes["new"] if tracked else None,
            "resolved_count": changes["resolved"] if tracked else None,
            "reopened_count": changes["reopened"] if tracked else None,
            "coverage_incomplete": report.get("coverage_complete") is False,
            "highlights": [
                {"change": change, "description": description}
                for change, descriptions in excerpts.items()
                for description in descriptions
            ],
        })
    return rounds


def _evaluation_summary_for_artifact(
    task: Any, workbench: dict[str, Any], artifact_id: str
) -> dict[str, Any] | None:
    """Only return scores for this artifact's own evaluation report.

    Do not fall back to workbench-level / previous-version summary — otherwise an
    unevaluated V1 inherits V0's total_score while still in EVALUATE.
    """
    _ = workbench  # kept for call-site compatibility
    report = _evaluation_report_for_artifact(task, artifact_id)
    if report:
        return _evaluation_summary_from_report(report)
    return None


def _sync_flow_versions(task: Any, workbench: dict[str, Any]) -> dict[str, Any]:
    """Publish every ppt-vN deck as art_vN and expose V0/V1/V2… version tabs."""
    flow = _load_flow_task(task) or {}
    entries = _scored_flow_versions(task, flow)
    if not entries:
        # Keep prior mid-flight single-draft merge behavior when flow has one live file only.
        live = _resolve_flow_deck(task)
        if live is None:
            return workbench
        dest = _publish_flow_deck(task, live, "art_v0")
        merged = dict(workbench)
        merged.update(
            {
                "artifact_id": "art_v0",
                "render_status": "ready",
                "deck_path": str(dest),
                "slides": _slide_entries(dest),
                "versions": [
                    {"version": "V0", "artifact_id": "art_v0", "label": "V0", "score": None}
                ],
            }
        )
        try:
            _write_workbench(task, merged)
        except OSError:
            pass
        return merged

    version_rows: list[dict[str, Any]] = []
    published: dict[str, Path] = {}
    for entry in entries:
        dest = _publish_flow_deck(task, entry["source"], entry["artifact_id"])
        published[entry["artifact_id"]] = dest
        summary = _evaluation_summary_for_artifact(task, workbench, entry["artifact_id"])
        # 分数只认本版本自己的评估：flow.versions 元数据或本版 evaluation_report。
        # 未评估版本保持 score=None，前端显示「—」，避免借用上一版分数。
        score = entry["score"]
        if score is not None:
            summary = {**(summary or {}), "total_score": score}
        version_rows.append(
            {
                "version": entry["version"],
                "artifact_id": entry["artifact_id"],
                "label": "原稿 V0" if flow.get("original_asset_id") and entry["version"] == "V0" else entry["label"],
                "score": score,
                "evaluation_summary": summary,
            }
        )

    preferred_version = _preferred_flow_version(entries, flow)
    preferred = preferred_version["artifact_id"] if preferred_version else version_rows[-1]["artifact_id"]

    active_deck = published[preferred]
    preferred_summary = next(
        (
            item.get("evaluation_summary")
            for item in version_rows
            if str(item.get("artifact_id") or "") == preferred
        ),
        None,
    )
    merged = dict(workbench)
    merged.update(
        {
            "artifact_id": preferred,
            "render_status": "ready",
            "deck_path": str(active_deck),
            "slides": _slide_entries(active_deck),
            "versions": version_rows,
            # 与当前 preferred 版本对齐；未评估时清空，避免顶层残留上一版总分。
            "evaluation_summary": preferred_summary if isinstance(preferred_summary, dict) else None,
        }
    )
    try:
        _write_workbench(task, merged)
    except OSError:
        pass
    return merged


def _task(context: Any, task_id: str) -> Any:
    try:
        return context.store.get(task_id)
    except Exception as exc:  # noqa: BLE001
        raise RsiTaskNotFound(f"任务不存在: {task_id}") from exc


def _assert_presentation(task: Any) -> None:
    if str(task.scenario or "").upper() != "ARTIFACT":
        raise RsiBadRequest("ppt.rsi 仅支持 ARTIFACT 任务")
    if str(task.artifact_type or "").upper() != "PRESENTATION":
        raise RsiBadRequest("ppt.rsi 仅支持 PRESENTATION 产物类型")


def _required(params: dict[str, Any], key: str) -> str:
    value = str(params.get(key) or "").strip()
    if not value:
        raise RsiBadRequest(f"{key} 必填")
    return value


def _thumb_url(task_id: str, artifact_id: str, index: int, session_id: str) -> str:
    session = f"?session_id={quote(session_id)}" if session_id else ""
    return (
        f"/api/ppt-rsi/{quote(task_id, safe='')}/artifacts/{quote(artifact_id, safe='')}"
        f"/slides/{index}/thumb{session}"
    )


def _preview_url(task_id: str, artifact_id: str, index: int, session_id: str) -> str:
    session = f"?session_id={quote(session_id)}" if session_id else ""
    return (
        f"/api/ppt-rsi/{quote(task_id, safe='')}/artifacts/{quote(artifact_id, safe='')}"
        f"/slides/{index}/preview{session}"
    )


def _download_url(task_id: str, artifact_id: str, session_id: str) -> str:
    session = f"session_id={quote(session_id)}" if session_id else ""
    art = f"artifact_id={quote(artifact_id)}"
    query = "&".join(part for part in (art, session) if part)
    return f"/api/ppt-rsi/{quote(task_id, safe='')}/download" + (f"?{query}" if query else "")
