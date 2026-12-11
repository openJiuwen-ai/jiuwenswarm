# coding: utf-8
"""Presentation artifact Provider：拉起 ppt_opt 生成/优化，供 ppt.rsi workbench 消费。

- 有优化指令：调用 ``ppt_opt.flow.run_rounds`` 真正生成/迭代
- 仅有基线 PPTX：物化为 V0 供预览
"""

from __future__ import annotations

import asyncio
import hashlib
import html
import inspect
import json
import logging
import re
import shutil
import zipfile
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

from openjiuwen.rsi.artifact_rsi.request import ArtifactEngineRequest
from openjiuwen.rsi.events import EventNode, EventProgress, EventStatus, OnEvent
from openjiuwen.rsi.schema import (
    ArtifactRef,
    ArtifactValidationResult,
    EngineReport,
    EngineResult,
    RsiChange,
    RsiTreeNode,
    RsiUsage,
    RsiUsageTokens,
    TreeResponse,
)

if TYPE_CHECKING:
    from openjiuwen.rsi.artifact_rsi.ppt_opt.flow.state import FlowConfig

logger = logging.getLogger(__name__)

_SLIDE_XML = re.compile(r"(?:^|/)ppt/slides/slide(\d+)\.xml$")
_TEXT = re.compile(r"<a:t[^>]*>(.*?)</a:t>")


class PresentationArtifactProvider:
    """Materialize a baseline PPTX as V0 and expose Provider snapshots."""

    artifact_type = "presentation"
    supports_pause = False
    supports_resume = True

    def __init__(self, tasks_root: str | Path | None = None) -> None:
        self.tasks_root = Path(tasks_root).expanduser() if tasks_root else None

    @staticmethod
    def validate_input(artifact_path: str | None) -> ArtifactValidationResult:
        if not artifact_path:
            # Instruction-only create is allowed; AgentServer enforces
            # instruction-or-path before calling validate_input.
            return ArtifactValidationResult(valid=True, errors=[])
        path = Path(artifact_path).expanduser()
        if not path.is_file():
            return ArtifactValidationResult(
                valid=False,
                errors=[{"code": "PATH_INVALID", "message": f"基线 PPTX 不存在: {path}"}],
            )
        if path.suffix.lower() != ".pptx":
            return ArtifactValidationResult(
                valid=False,
                errors=[{"code": "PATH_INVALID", "message": f"演示文稿基线必须是 .pptx: {path}"}],
            )
        try:
            with zipfile.ZipFile(path) as package:
                if "ppt/presentation.xml" not in package.namelist():
                    return ArtifactValidationResult(
                        valid=False,
                        errors=[{"code": "PATH_INVALID", "message": "不是有效的 PPTX 文件"}],
                    )
        except (OSError, zipfile.BadZipFile) as exc:
            return ArtifactValidationResult(
                valid=False,
                errors=[{"code": "PATH_INVALID", "message": f"无法读取 PPTX: {exc}"}],
            )
        return ArtifactValidationResult(valid=True, errors=[])

    async def run(self, request: ArtifactEngineRequest, on_event: OnEvent | None = None) -> EngineResult:
        run_dir = Path(request.run_dir).expanduser().resolve()
        run_dir.mkdir(parents=True, exist_ok=True)
        (run_dir / "artifacts").mkdir(parents=True, exist_ok=True)

        instruction = str(request.optimization_instruction or "").strip()
        if not instruction and getattr(request, "reference_assets", None):
            instruction = "用户提供了参考 PPT。请确认文件用途，并询问尚未明确的演示文稿主题。"
        baseline = str(request.artifact_path or "").strip() or None

        await _emit(on_event, EventStatus(status="running"))
        _persist_pending(run_dir, request, instruction=instruction, baseline=baseline)
        await _emit(
            on_event,
            EventProgress(
                iteration=0,
                total_iterations=request.max_iterations,
                score=None,
                baseline=None,
                usage=RsiUsage(
                    tokens=RsiUsageTokens(input=0, output=0, cache_hit=0),
                    cost_estimate=0.0,
                    call_count=0,
                ),
            ),
        )

        deck_path: Path | None = None
        artifact_id = "art_v0"
        version_label = "基线"
        summary = "基线演示文稿"
        terminal_status = "completed"
        error_code: str | None = None
        error_message: str | None = None
        edit_failure: str | None = None

        if instruction and request.model is not None:
            try:
                from openjiuwen.rsi.artifact_rsi.ppt_opt.flow import resolve_model_name, run_rounds
                from openjiuwen.rsi.artifact_rsi.ppt_opt.flow.state import FlowConfig
                from openjiuwen.rsi.artifact_rsi.ppt_opt.versions import resolve_artifact

                flow_ws = run_dir / "ppt_flow"
                flow_ws.mkdir(parents=True, exist_ok=True)
                # Evaluation probes must use the same provider model id as generation;
                # defaulting to gpt-5.5 with the task key causes 403 on model-scoped keys.
                flow_config_kwargs: dict[str, Any] = {"brief_questionnaire_enabled": True}
                raw_runtime = getattr(request, "max_runtime_seconds", None)
                if raw_runtime is not None and raw_runtime != "":
                    try:
                        runtime = float(raw_runtime)
                    except (TypeError, ValueError):
                        runtime = None
                    if runtime is not None and runtime > 0:
                        flow_config_kwargs["max_runtime_seconds"] = runtime
                flow = await _run_rounds_with_progress(
                    run_dir,
                    request,
                    on_event,
                    instruction=instruction,
                    flow_ws=flow_ws,
                    rounds=max(1, int(request.max_iterations or 1)),
                    model=request.model,
                    model_name=resolve_model_name(request.model),
                    run_rounds=run_rounds,
                    config=FlowConfig(**flow_config_kwargs),
                )
                if flow.status == "WAIT_USER":
                    terminal_status = "paused"
                    error_message = flow.question or flow.stop_reason or "需要确认 Brief"
                    _write_json(
                        run_dir / "ppt_workbench.json",
                        {
                            "task_id": request.task_id,
                            "artifact_id": artifact_id,
                            "render_status": "pending",
                            "versions": [
                                {
                                    "version": "V0",
                                    "artifact_id": artifact_id,
                                    "label": "待确认",
                                    "score": None,
                                }
                            ],
                            "slides": [],
                            "evaluation_summary": None,
                            "open_issue_count": 0,
                            "deck_path": None,
                            "instruction": instruction,
                            "question": error_message,
                            "wait_reason": getattr(flow, "wait_reason", None) or "clarification",
                            "brief_revision": int(getattr(flow, "brief_revision", 0) or 0),
                        },
                    )
                elif (
                    flow.artifact is not None
                    and flow.artifact.artifact is not None
                    and flow.artifact.status == "success"
                ):
                    produced = resolve_artifact(flow_ws, flow.artifact.artifact.file_uri)
                    if produced.is_file():
                        # 把 ppt_flow 全部版本落到 artifacts/art_vN，供工作台 V0/V1/V2 tabs。
                        try:
                            from jiuwenswarm.server.rsi.ppt_workbench import _sync_flow_versions

                            synced = _sync_flow_versions(
                                type("T", (), {"run_dir": str(run_dir), "task_id": request.task_id})(),
                                {
                                    "task_id": request.task_id,
                                    "artifact_id": "art_v0",
                                    "render_status": "pending",
                                    "versions": [],
                                    "slides": [],
                                    "evaluation_summary": None,
                                    "open_issue_count": 0,
                                    "deck_path": None,
                                    "instruction": instruction,
                                },
                            )
                            artifact_id = str(synced.get("artifact_id") or "art_v1")
                            version_label = "V1"
                            for item in synced.get("versions") or []:
                                if isinstance(item, dict) and str(item.get("artifact_id") or "") == artifact_id:
                                    version_label = str(item.get("label") or item.get("version") or "V1")
                                    break
                            deck_path = Path(str(synced.get("deck_path") or "")).expanduser()
                            if not deck_path.is_file():
                                deck_path = run_dir / "artifacts" / artifact_id / "deck.pptx"
                                deck_path.parent.mkdir(parents=True, exist_ok=True)
                                shutil.copy2(produced, deck_path)
                        except Exception:  # noqa: BLE001 - fall back to single published deck
                            flow_artifact_id = str(getattr(flow.artifact.artifact, "artifact_id", "") or "")
                            match = re.search(r"ppt-v(\d+)", flow_artifact_id, re.I)
                            num = match.group(1) if match else "1"
                            artifact_id = f"art_v{num}"
                            version_label = f"V{num}"
                            deck_path = run_dir / "artifacts" / artifact_id / "deck.pptx"
                            deck_path.parent.mkdir(parents=True, exist_ok=True)
                            shutil.copy2(produced, deck_path)
                        summary = flow.stop_reason or "演示文稿已生成"
                    if flow.status == "STOPPED" and str(flow.stop_reason or "").startswith("执行失败"):
                        terminal_status = "failed"
                        error_code = "PPT_FLOW_FAILED"
                        error_message = flow.stop_reason or "演示文稿生成失败"
                    flow_task = getattr(flow, "task", {})
                    if flow_task.get("original_asset_id") and (
                        not flow_task.get("current_iteration") or terminal_status == "failed"
                    ):
                        terminal_status = "failed"
                        error_code = "PPT_EDIT_FAILED"
                        edit_failure = flow.stop_reason or "本轮未生成改后稿"
                        error_message = edit_failure
                else:
                    terminal_status = "failed"
                    error_code = "PPT_FLOW_FAILED"
                    error_message = flow.stop_reason or "演示文稿生成失败"
            except Exception as exc:  # noqa: BLE001 - surface to task failure_reason
                terminal_status = "failed"
                error_code = "PPT_FLOW_ERROR"
                error_message = str(exc)

        if deck_path is None and baseline and Path(baseline).expanduser().is_file():
            artifact_id = "art_v0"
            version_label = "基线"
            summary = "基线演示文稿"
            deck_path = run_dir / "artifacts" / artifact_id / "deck.pptx"
            deck_path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(Path(baseline).expanduser(), deck_path)
            if terminal_status == "failed":
                # Keep baseline previewable even if optimize failed.
                terminal_status = "completed"
                error_code = None
                error_message = None
                summary = "已回落基线 PPTX"

        if deck_path is None:
            if terminal_status != "paused":
                terminal_status = "failed"
                error_code = error_code or "PPT_INPUT_REQUIRED"
                error_message = error_message or "需要优化指令或基线 PPTX，且生成未产出文件"
            return await _finalize(
                run_dir,
                request,
                on_event=on_event,
                artifact_id=artifact_id,
                version_label=version_label,
                summary=summary,
                deck_path=None,
                status=terminal_status,
                error_code=error_code,
                error_message=error_message,
                instruction=instruction,
                edit_failure=edit_failure,
            )

        return await _finalize(
            run_dir,
            request,
            on_event=on_event,
            artifact_id=artifact_id,
            version_label=version_label,
            summary=summary,
            deck_path=deck_path,
            status=terminal_status,
            error_code=error_code,
            error_message=error_message,
            instruction=instruction,
            edit_failure=edit_failure,
        )

    async def pause(self, task_id: str, on_event: OnEvent | None = None) -> EngineResult:
        return EngineResult(
            task_id=task_id,
            status="created",
            final_node_id=None,
            error_code="SCENARIO_NOT_SUPPORTED",
            error_message="presentation artifact optimization does not support pause",
        )

    async def resume(self, request: ArtifactEngineRequest, on_event: OnEvent | None = None) -> EngineResult:
        # Brief 回答已由 ppt.rsi.brief.answer 写入 ppt_flow；续跑同一 workspace。
        return await self.run(request, on_event=on_event)

    async def terminate(self, task_id: str, on_event: OnEvent | None = None) -> EngineResult:
        state = self._load_json(task_id, "presentation_state.json")
        if state is None:
            return EngineResult(
                task_id=task_id,
                status="terminated",
                final_node_id=None,
                error_code=None,
                error_message=None,
            )
        if state.get("status") in {"completed", "failed", "terminated"}:
            return EngineResult(
                task_id=task_id,
                status=str(state["status"]),
                final_node_id=state.get("best_node_id"),
                error_code=None,
                error_message=None,
            )
        state["status"] = "terminated"
        self._save_json(task_id, "presentation_state.json", state)
        report = self._load_json(task_id, "presentation_report.json")
        if report is not None:
            report["status"] = "terminated"
            self._save_json(task_id, "presentation_report.json", report)
        await _emit(on_event, EventStatus(status="terminated"))
        return EngineResult(
            task_id=task_id,
            status="terminated",
            final_node_id=state.get("best_node_id"),
            error_code=None,
            error_message=None,
        )

    def read_state(self, task_id: str) -> Any:
        run_dir = self._run_dir(task_id)
        metrics = _sync_live_metrics(run_dir)
        state = self._load_json(task_id, "presentation_state.json")
        if state is None:
            raise FileNotFoundError(f"presentation state not found: {task_id}")
        # Use SimpleNamespace so generate_started_at survives progress projection.
        # EngineState has fixed slots and would drop the field.
        return SimpleNamespace(
            task_id=task_id,
            status=str(state.get("status") or "created"),
            iteration=int(state.get("iteration", 0) or 0),
            total_iterations=int(state.get("total_iterations", 0) or 0),
            best_node_id=metrics["best_ref"].node_id if metrics["best_ref"] else state.get("best_node_id"),
            score=metrics["best_score"] if metrics["best_ref"] else state.get("score"),
            baseline=state.get("baseline"),
            usage=_usage_from_dict(state.get("usage")),
            updated_at=str(state.get("updated_at") or ""),
            error_code=state.get("error_code"),
            error_message=state.get("error_message"),
            generate_started_at=(str(state.get("generate_started_at") or "").strip() or None),
        )

    def read_analysis(self, task_id: str) -> dict | None:
        return self._load_json(task_id, "presentation_analysis.json")

    def read_report(self, task_id: str) -> EngineReport:
        run_dir = self._run_dir(task_id)
        metrics = _sync_live_metrics(run_dir)
        report = self._load_json(task_id, "presentation_report.json")
        if report is None:
            raise FileNotFoundError(f"presentation report not found: {task_id}")
        refs = metrics["flow_refs"] or [ArtifactRef(**item) for item in report.get("artifact_index") or []]
        best = metrics["best_ref"]
        summary = report.get("summary")
        if best and isinstance(summary, dict):
            summary = {**summary, "version": best.name, "best_artifact": best.name}
        return EngineReport(
            task_id=task_id,
            status=str(report.get("status") or "created"),
            best_node_id=best.node_id if best else report.get("best_node_id"),
            usage=_usage_from_dict(report.get("usage")),
            artifact_index=refs,
            summary=summary,
            best_score=metrics["best_score"] if best else report.get("best_score"),
            baseline=report.get("baseline"),
        )

    def get_tree(self, task_id: str) -> TreeResponse:
        tree = self._load_json(task_id, "presentation_tree.json")
        if tree is None:
            raise FileNotFoundError(f"presentation tree not found: {task_id}")
        nodes = [_node_from_dict(item) for item in tree.get("nodes") or []]
        return TreeResponse(
            nodes=nodes,
            depth=int(tree.get("depth", 0) or 0),
            iteration=int(tree.get("iteration", 0) or 0),
        )

    def locate_artifact(self, task_id: str, artifact_id: str | None = None) -> ArtifactRef:
        report = self.read_report(task_id)
        if artifact_id is None:
            for ref in reversed(report.artifact_index):
                if ref.node_id == report.best_node_id:
                    return ref
            if report.artifact_index:
                return report.artifact_index[-1]
        else:
            for ref in report.artifact_index:
                if ref.artifact_id == artifact_id:
                    return ref
        raise FileNotFoundError(f"presentation artifact not found: {task_id}/{artifact_id or '<best>'}")

    def _run_dir(self, task_id: str) -> Path:
        if self.tasks_root is not None:
            return self.tasks_root / task_id / "run"
        raise FileNotFoundError(f"presentation tasks_root unset for {task_id}")

    def _load_json(self, task_id: str, name: str) -> dict[str, Any] | None:
        path = self._run_dir(task_id) / name
        if not path.is_file():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        return data if isinstance(data, dict) else None

    def _save_json(self, task_id: str, name: str, data: dict[str, Any]) -> None:
        path = self._run_dir(task_id) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _epoch_to_iso(value: Any) -> str | None:
    try:
        ts = float(value)
    except (TypeError, ValueError):
        return None
    if ts <= 0:
        return None
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()


def _generate_started_at(flow: dict[str, Any]) -> str | None:
    """PPT 生成/渲染开始时间：history 首次进入 GENERATE，否则首次 RENDER。"""
    history = flow.get("history") if isinstance(flow.get("history"), list) else []
    generate_at = None
    render_at = None
    for item in history:
        if not isinstance(item, dict):
            continue
        to_status = str(item.get("to") or "").strip().upper()
        iso = _epoch_to_iso(item.get("at"))
        if not iso:
            continue
        if to_status == "GENERATE" and generate_at is None:
            generate_at = iso
        elif to_status == "RENDER" and render_at is None:
            render_at = iso
    return generate_at or render_at


def _flow_result_metrics(run_dir: Path) -> dict[str, Any]:
    """Pull best/baseline scores, iterations and cumulative tokens from ppt_flow."""
    flow_path = run_dir / "ppt_flow" / "task.json"
    flow: dict[str, Any] = {}
    if flow_path.is_file():
        try:
            loaded = json.loads(flow_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                flow = loaded
        except (OSError, json.JSONDecodeError):
            flow = {}
    from jiuwenswarm.server.rsi.ppt_workbench import _preferred_flow_version, _scored_flow_versions

    entries = _scored_flow_versions(SimpleNamespace(run_dir=run_dir), flow)
    best = _preferred_flow_version(entries, flow)
    refs = [
        ArtifactRef(
            artifact_id=entry["artifact_id"], node_id=f"node-{entry['artifact_id']}", name=entry["label"],
            kind="artifact_package", path=str(entry["source"]), sha256=None, download_url=None,
        )
        for entry in entries
    ]
    best_ref = next((ref for ref in refs if best and ref.artifact_id == best["artifact_id"]), None)
    scores = [entry["score"] for entry in entries if entry["score"] is not None]
    baseline = scores[0] if scores else None
    iteration = int(flow.get("current_iteration") or 0)
    if iteration <= 0 and scores:
        iteration = max(1, len(scores) - 1)
    max_iterations = int(flow.get("max_iterations") or 0)
    used_tokens = 0
    budget = flow.get("budget") if isinstance(flow.get("budget"), dict) else {}
    if isinstance(budget.get("used_tokens"), (int, float)):
        used_tokens = int(budget["used_tokens"])
    ledger = run_dir / "ppt_flow" / "budget" / "ledger.json"
    if ledger.is_file():
        try:
            data = json.loads(ledger.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("used_tokens"), (int, float)):
                # ledger 是累计用量；task.budget 可能被阶段重置，取较大值。
                used_tokens = max(used_tokens, int(data["used_tokens"]))
        except (OSError, json.JSONDecodeError):
            pass
    return {
        "baseline": baseline,
        "best_score": best["score"] if best else None,
        "best_ref": best_ref,
        "flow_refs": refs,
        "iteration": iteration,
        "max_iterations": max_iterations,
        "used_tokens": used_tokens,
        "generate_started_at": _generate_started_at(flow),
    }


def _usage_from_metrics(metrics: dict[str, Any]) -> RsiUsage:
    return RsiUsage(
        tokens=RsiUsageTokens(input=int(metrics.get("used_tokens") or 0), output=0, cache_hit=0),
        cost_estimate=0.0,
        call_count=0,
    )


def _sync_live_metrics(run_dir: Path) -> dict[str, Any]:
    """Write latest ppt_flow tokens/scores into presentation_state/report for polling."""
    metrics = _flow_result_metrics(run_dir)
    usage = _usage_dict(_usage_from_metrics(metrics))
    state_path = run_dir / "presentation_state.json"
    report_path = run_dir / "presentation_report.json"
    if state_path.is_file():
        try:
            state = json.loads(state_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            state = {}
        if isinstance(state, dict):
            if metrics.get("best_score") is not None:
                state["score"] = metrics.get("best_score")
            if metrics.get("baseline") is not None:
                state["baseline"] = metrics.get("baseline")
            if int(metrics.get("iteration") or 0) > 0:
                state["iteration"] = int(metrics["iteration"])
            if int(metrics.get("max_iterations") or 0) > 0:
                state["total_iterations"] = int(metrics["max_iterations"])
            if metrics.get("generate_started_at"):
                state["generate_started_at"] = metrics.get("generate_started_at")
            state["usage"] = usage
            state["updated_at"] = _utcnow()
            try:
                state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            except OSError:
                pass
    if report_path.is_file():
        try:
            report = json.loads(report_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            report = {}
        if isinstance(report, dict):
            if metrics.get("best_score") is not None:
                report["best_score"] = metrics.get("best_score")
            if metrics.get("baseline") is not None:
                report["baseline"] = metrics.get("baseline")
            report["usage"] = usage
            report_metrics = report.get("metrics") if isinstance(report.get("metrics"), dict) else {}
            report_metrics["iterations"] = int(metrics.get("iteration") or report_metrics.get("iterations") or 0)
            report["metrics"] = report_metrics
            try:
                report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            except OSError:
                pass
    return metrics


async def _run_rounds_with_progress(
    run_dir: Path,
    request: ArtifactEngineRequest,
    on_event: OnEvent | None,
    *,
    instruction: str,
    flow_ws: Path,
    rounds: int,
    model: Any,
    model_name: str | None,
    run_rounds: Any,
    config: FlowConfig,
) -> Any:
    """Run ppt_opt rounds while periodically pushing token/score progress."""
    stop = asyncio.Event()

    async def _tick() -> None:
        while not stop.is_set():
            try:
                metrics = _sync_live_metrics(run_dir)
                await _emit(
                    on_event,
                    EventProgress(
                        iteration=int(metrics.get("iteration") or 0),
                        total_iterations=int(metrics.get("max_iterations") or request.max_iterations or 0),
                        score=metrics.get("best_score"),
                        baseline=metrics.get("baseline"),
                        usage=_usage_from_metrics(metrics),
                    ),
                )
            except Exception:  # noqa: BLE001 - progress is best-effort
                pass
            try:
                await asyncio.wait_for(stop.wait(), timeout=3.0)
            except asyncio.TimeoutError:
                continue

    ticker = asyncio.create_task(_tick())
    try:
        materials = str(getattr(request, "materials_path", None) or "").strip()
        templates = str(getattr(request, "template_path", None) or "").strip()
        recovery = {"recover_interrupted": True} if "recover_interrupted" in inspect.signature(run_rounds).parameters else {}
        reference_assets = getattr(request, "reference_assets", None)
        if reference_assets:
            recovery["reference_assets"] = reference_assets
        backend_name = getattr(request, "ppt_backend", "html")
        if backend_name != "html":
            from jiuwenswarm.server.rsi.relay_ppt_backend import make_ppt_backend
            recovery["artifact_backend"] = make_ppt_backend(backend_name)
        return await run_rounds(
            instruction,
            workspace=flow_ws,
            rounds=rounds,
            model=model,
            model_name=model_name,
            config=config,
            materials=[materials] if materials else None,
            templates=[templates] if templates else None,
            **recovery,
        )
    finally:
        stop.set()
        try:
            await ticker
        except Exception:  # noqa: BLE001
            pass
        _sync_live_metrics(run_dir)


def _persist_pending(
    run_dir: Path,
    request: ArtifactEngineRequest,
    *,
    instruction: str,
    baseline: str | None,
) -> None:
    if (run_dir / "ppt_flow" / "task.json").is_file():
        try:
            state_path = run_dir / "presentation_state.json"
            report_path = run_dir / "presentation_report.json"
            state = json.loads(state_path.read_text(encoding="utf-8"))
            report = json.loads(report_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
        else:
            state.update(status="running", error_code=None, error_message=None, updated_at=_utcnow())
            report["status"] = "running"
            _write_json(state_path, state)
            _write_json(report_path, report)
            return
    usage = _usage_dict(
        RsiUsage(
            tokens=RsiUsageTokens(input=0, output=0, cache_hit=0),
            cost_estimate=0.0,
            call_count=0,
        )
    )
    _write_json(
        run_dir / "ppt_workbench.json",
        {
            "task_id": request.task_id,
            "artifact_id": "art_v0",
            "render_status": "pending",
            "versions": [{"version": "V0", "artifact_id": "art_v0", "label": "生成中", "score": None}],
            "slides": [],
            "evaluation_summary": None,
            "open_issue_count": 0,
            "deck_path": baseline,
            "instruction": instruction or None,
        },
    )
    _write_json(
        run_dir / "presentation_state.json",
        {
            "task_id": request.task_id,
            "status": "running",
            "iteration": 0,
            "total_iterations": request.max_iterations,
            "best_node_id": None,
            "score": None,
            "baseline": None,
            "usage": usage,
            "updated_at": _utcnow(),
            "error_code": None,
            "error_message": None,
        },
    )
    _write_json(
        run_dir / "presentation_report.json",
        {
            "task_id": request.task_id,
            "status": "running",
            "best_node_id": None,
            "usage": usage,
            "artifact_index": [],
            "summary": {"phase": "generating"},
            "best_score": None,
            "baseline": None,
        },
    )
    _write_json(run_dir / "presentation_tree.json", {"nodes": [], "depth": 0, "iteration": 0})


async def _finalize(
    run_dir: Path,
    request: ArtifactEngineRequest,
    *,
    on_event: OnEvent | None,
    artifact_id: str,
    version_label: str,
    summary: str,
    deck_path: Path | None,
    status: str,
    error_code: str | None,
    error_message: str | None,
    instruction: str,
    edit_failure: str | None = None,
) -> EngineResult:
    from jiuwenswarm.server.rsi.ppt_workbench import (
        _count_open_issues,
        _evaluation_report_for_artifact,
        _evaluation_summary_from_report,
        _latest_evaluation_report,
        _publish_flow_deck,
    )

    metrics = _sync_live_metrics(run_dir)
    usage = _usage_from_metrics(metrics)
    best_score = metrics.get("best_score")
    baseline = metrics.get("baseline")
    iteration = int(metrics.get("iteration") or (0 if str(artifact_id).endswith("v0") else 1))
    total_iterations = int(metrics.get("max_iterations") or request.max_iterations or iteration)
    best = metrics["best_ref"]
    if deck_path is not None and best is not None and best.artifact_id != artifact_id:
        artifact_id = best.artifact_id
        version_label = best.name
        deck_path = _publish_flow_deck(SimpleNamespace(run_dir=run_dir), Path(best.path), artifact_id)
    best_label = version_label
    preferred_artifact = artifact_id
    slides = _slide_titles(str(deck_path) if deck_path else None) if deck_path else []
    node_id = f"node-{preferred_artifact}"
    root = RsiTreeNode(
        node_id=node_id,
        iteration=iteration,
        parent_id=None,
        type="ROOT" if preferred_artifact.endswith("v0") else "ADOPTED",
        adopted=True,
        score=best_score,
        summary=summary,
        snapshot_artifact_id=preferred_artifact if deck_path else None,
        reason=error_message,
        failure_class=error_code,
        changes=[],
        extra={"presentation": {"version": best_label}},
    )
    refs: list[ArtifactRef] = []
    if deck_path is not None and deck_path.is_file():
        refs.append(
            ArtifactRef(
                artifact_id=artifact_id,
                node_id=node_id,
                name=version_label,
                kind="artifact_package",
                path=str(deck_path),
                sha256=_sha256(deck_path),
                download_url=None,
            )
        )
    evaluation_summary = None
    open_issue_count = 0
    version_score = None
    try:
        task = SimpleNamespace(run_dir=run_dir)
        report = _evaluation_report_for_artifact(task, artifact_id) or _latest_evaluation_report(task)
    except OSError:
        report = None
    if report:
        evaluation_summary = _evaluation_summary_from_report(report)
        version_score = evaluation_summary.get("total_score")
        open_issue_count = _count_open_issues(report)

    # Prefer multi-version tabs already synced from ppt_flow (V0/V1/V2…).
    wb_path = run_dir / "ppt_workbench.json"
    try:
        loaded = json.loads(await asyncio.to_thread(wb_path.read_text, encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        loaded = None
    existing_wb = loaded if isinstance(loaded, dict) else {}
    versions = [
        item for item in (existing_wb.get("versions") or []) if isinstance(item, dict)
    ]
    if not versions:
        versions = [
            {
                "version": "V0" if artifact_id.endswith("v0") else version_label or "V1",
                "artifact_id": artifact_id,
                "label": version_label,
                "score": version_score,
            }
        ]
    elif version_score is not None:
        for item in versions:
            if str(item.get("artifact_id") or "") == artifact_id and item.get("score") is None:
                item["score"] = version_score
    workbench = {
        "task_id": request.task_id,
        "artifact_id": artifact_id,
        "render_status": "ready" if deck_path else ("pending" if status == "paused" else "failed"),
        "versions": versions,
        "slides": [{"index": index, "title": title, "locked": False} for index, title in enumerate(slides)],
        "evaluation_summary": evaluation_summary or existing_wb.get("evaluation_summary"),
        "open_issue_count": open_issue_count,
        "deck_path": str(deck_path) if deck_path else None,
        "instruction": instruction or None,
        "question": error_message if status == "paused" else None,
        "edit_failure": edit_failure,
    }
    _write_json(run_dir / "ppt_workbench.json", workbench)
    _write_json(
        run_dir / "presentation_tree.json",
        {"nodes": [_node_dict(root)], "depth": 0, "iteration": root.iteration},
    )
    _write_json(
        run_dir / "presentation_report.json",
        {
            "task_id": request.task_id,
            "status": status,
            "best_node_id": node_id if refs else None,
            "usage": _usage_dict(usage),
            "artifact_index": [_artifact_dict(item) for item in refs],
            "summary": {
                "slide_count": len(slides),
                "version": best_label,
                "message": error_message,
                "best_artifact": best_label,
            },
            "best_score": best_score,
            "baseline": baseline,
            "metrics": {
                "iterations": iteration,
                "eval_passed": 0,
                "eval_total": 0,
                "pruned_count": None,
                "best_artifact_id": preferred_artifact if refs else None,
            },
        },
    )
    _write_json(
        run_dir / "presentation_state.json",
        {
            "task_id": request.task_id,
            "status": status,
            "iteration": iteration,
            "total_iterations": total_iterations,
            "best_node_id": node_id if refs else None,
            "score": best_score,
            "baseline": baseline,
            "usage": _usage_dict(usage),
            "updated_at": _utcnow(),
            "error_code": error_code,
            "error_message": error_message,
        },
    )
    if status == "completed":
        try:
            from openjiuwen.rsi.artifact_rsi.ppt_opt.analysis import read_analysis
            from openjiuwen.rsi.artifact_rsi.ppt_opt.flow.state import write_json

            analysis = read_analysis(run_dir / "ppt_flow" / "budget")
            if analysis is not None:
                write_json(run_dir / "presentation_analysis.json", analysis)
        except (ImportError, OSError, ValueError, TypeError, KeyError) as error:
            logger.warning("PPT stage analysis unavailable for %s: %s", request.task_id, error)
    if refs:
        await _emit(
            on_event,
            EventNode(
                node=root,
                artifacts=[
                    {
                        "artifact_id": preferred_artifact,
                        "path": str(deck_path),
                        "name": best_label,
                        "kind": "artifact_package",
                    }
                ],
            ),
        )
    await _emit(
        on_event,
        EventProgress(
            iteration=iteration,
            total_iterations=total_iterations,
            score=best_score,
            baseline=baseline,
            usage=usage,
        ),
    )
    await _emit(on_event, EventStatus(status=status))  # type: ignore[arg-type]
    return EngineResult(
        task_id=request.task_id,
        status=status,  # type: ignore[arg-type]
        final_node_id=node_id if refs else None,
        error_code=error_code,
        error_message=error_message,
    )


def _slide_titles(artifact_path: str | None) -> list[str]:
    if not artifact_path:
        return ["封面"]
    try:
        path = Path(artifact_path).expanduser().resolve()
        stat = path.stat()
        return list(_cached_slide_titles(path, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns))
    except (OSError, zipfile.BadZipFile):
        return ["封面"]


@lru_cache(maxsize=256)
def _cached_slide_titles(path: Path, size: int, mtime_ns: int, ctime_ns: int) -> tuple[str, ...]:
    """文件状态用于缓存失效，损坏或尚未写完的文件不缓存。"""
    found: list[tuple[int, str]] = []
    with zipfile.ZipFile(path) as package:
        for name in package.namelist():
            match = _SLIDE_XML.search(name.replace("\\", "/"))
            if match is None:
                continue
            raw = package.read(name).decode("utf-8", errors="replace")
            parts = [html.unescape(item) for item in _TEXT.findall(raw)]
            text = "\n".join(part.strip() for part in parts if part.strip())
            title = _first_line(text) or f"第 {int(match.group(1))} 页"
            found.append((int(match.group(1)), title))
    found.sort(key=lambda item: item[0])
    return tuple(title for _, title in found) or ("封面",)


def _first_line(text: str) -> str:
    for line in text.splitlines():
        cleaned = line.strip()
        if cleaned:
            return cleaned[:80]
    return ""


def _write_placeholder_pptx(path: Path, title: str) -> None:
    """Minimal valid PPTX so download/workbench have a file to point at."""
    slide_title = (title or "演示文稿").strip()[:80] or "演示文稿"
    presentation_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<p:presentation xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
        'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">'
        "<p:sldIdLst><p:sldId id=\"256\" r:id=\"rId1\"/></p:sldIdLst>"
        "<p:sldSz cx=\"12192000\" cy=\"6858000\"/>"
        "<p:notesSz cx=\"6858000\" cy=\"9144000\"/>"
        "</p:presentation>"
    )
    slide_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<p:sld xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
        'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">'
        "<p:cSld><p:spTree>"
        '<p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>'
        "<p:grpSpPr/>"
        '<p:sp><p:nvSpPr><p:cNvPr id="2" name="Title"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr>'
        "<p:spPr/><p:txBody><a:bodyPr/><a:lstStyle/><a:p>"
        f"<a:r><a:t>{html.escape(slide_title)}</a:t></a:r>"
        "</a:p></p:txBody></p:sp>"
        "</p:spTree></p:cSld><p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr></p:sld>"
    )
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/ppt/presentation.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml"/>'
        '<Override PartName="/ppt/slides/slide1.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.presentationml.slide+xml"/>'
        "</Types>"
    )
    root_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="ppt/presentation.xml"/>'
        "</Relationships>"
    )
    pres_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide" '
        'Target="slides/slide1.xml"/>'
        "</Relationships>"
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as package:
        package.writestr("[Content_Types].xml", content_types)
        package.writestr("_rels/.rels", root_rels)
        package.writestr("ppt/presentation.xml", presentation_xml)
        package.writestr("ppt/_rels/presentation.xml.rels", pres_rels)
        package.writestr("ppt/slides/slide1.xml", slide_xml)


def _write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


async def _emit(on_event: OnEvent | None, event: Any) -> None:
    if on_event is not None:
        await on_event(event)


def _usage_dict(usage: RsiUsage) -> dict[str, Any]:
    return {
        "tokens": {
            "input": usage.tokens.input,
            "output": usage.tokens.output,
            "cache_hit": usage.tokens.cache_hit,
        },
        "cost_estimate": usage.cost_estimate,
        "call_count": usage.call_count,
    }


def _usage_from_dict(raw: Any) -> RsiUsage | None:
    if not isinstance(raw, dict):
        return None
    tokens = raw.get("tokens") if isinstance(raw.get("tokens"), dict) else {}
    return RsiUsage(
        tokens=RsiUsageTokens(
            input=tokens.get("input"),
            output=tokens.get("output"),
            cache_hit=tokens.get("cache_hit"),
        ),
        cost_estimate=raw.get("cost_estimate"),
        call_count=int(raw.get("call_count") or 0),
    )


def _artifact_dict(ref: ArtifactRef) -> dict[str, Any]:
    return {
        "artifact_id": ref.artifact_id,
        "node_id": ref.node_id,
        "name": ref.name,
        "kind": ref.kind,
        "path": ref.path,
        "sha256": ref.sha256,
        "download_url": ref.download_url,
    }


def _node_dict(node: RsiTreeNode) -> dict[str, Any]:
    return {
        "node_id": node.node_id,
        "iteration": node.iteration,
        "parent_id": node.parent_id,
        "type": node.type,
        "adopted": node.adopted,
        "score": node.score,
        "summary": node.summary,
        "snapshot_artifact_id": node.snapshot_artifact_id,
        "reason": node.reason,
        "failure_class": node.failure_class,
        "changes": [
            {
                "group": change.group,
                "operation": change.operation,
                "function": change.function,
                "target": change.target,
                "summary": change.summary,
            }
            for change in node.changes
        ],
        "extra": node.extra,
    }


def _node_from_dict(raw: dict[str, Any]) -> RsiTreeNode:
    changes = []
    for item in raw.get("changes") or []:
        if not isinstance(item, dict):
            continue
        changes.append(
            RsiChange(
                group=str(item.get("group") or ""),
                operation=str(item.get("operation") or ""),
                function=item.get("function"),
                target=item.get("target"),
                summary=str(item.get("summary") or ""),
            )
        )
    return RsiTreeNode(
        node_id=str(raw.get("node_id") or ""),
        iteration=int(raw.get("iteration", 0) or 0),
        parent_id=raw.get("parent_id"),
        type=str(raw.get("type") or "ROOT"),
        adopted=bool(raw.get("adopted")),
        score=raw.get("score"),
        summary=raw.get("summary"),
        snapshot_artifact_id=raw.get("snapshot_artifact_id"),
        reason=raw.get("reason"),
        failure_class=raw.get("failure_class"),
        changes=changes,
        extra=dict(raw.get("extra") or {}),
    )


__all__ = ["PresentationArtifactProvider"]
