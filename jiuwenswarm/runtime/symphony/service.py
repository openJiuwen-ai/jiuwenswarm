"""Process-local JiuwenSwarm integration for public Symphony orchestration."""

from __future__ import annotations

import asyncio
from collections import OrderedDict
from concurrent.futures import Future as ConcurrentFuture
from contextlib import nullcontext
from copy import deepcopy
import hashlib
import inspect
import json
import logging
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock
from typing import Any, Callable, TypeAlias

import openjiuwen.symphony as core_symphony  # type: ignore[import-untyped]

from jiuwenswarm.common.legacy_graph_migration import is_legacy_skill_graph
from jiuwenswarm.common.model_error_messages import user_facing_model_error
from jiuwenswarm.enterprise.config.preferred_language import resolve_preferred_language
from jiuwenswarm.server.runtime.skill import load_execution_disabled_skills
from jiuwenswarm.server.runtime.skill.skillpack import (
    load_skillpack,
    read_skillpack_section,
    scan_skillpacks,
)
from jiuwenswarm.server.runtime.skill.skillpack_install import inventory_mutex
from jiuwenswarm.runtime.symphony.skillpack_candidates import (
    CandidateEvidenceScope,
    CandidateScopeStore,
    ScopedCandidateStore,
    annotate_member_types,
    candidate_members,
    candidate_request_id,
    installed_candidate_structures,
    member_snapshot,
    trusted_session_user,
)
from jiuwenswarm.runtime.symphony.adapter import (
    llm_config_signature,
    model_from_config,
    normalize_candidate_ids,
)
from jiuwenswarm.runtime.symphony.capabilities import expert_candidates
from jiuwenswarm.runtime.symphony.llm import LLMConfig, probe_model_connection
from jiuwenswarm.common.symphony_config import (
    SymphonyConfig,
    configured_skill_roots,
    load_symphony_config,
    require_graph_skill_root,
)
from jiuwenswarm.runtime.symphony.build import build_graph as service_build_graph
from jiuwenswarm.runtime.symphony.build import graph_status
from jiuwenswarm.runtime.symphony.graph_storage import (
    resolve_graph_artifact_dir,
)

logger = logging.getLogger(__name__)

CombinationCandidateType: TypeAlias = Any
SymphonyRuntimeType: TypeAlias = Any
SymphonyRuntime = core_symphony.SymphonyRuntime
normalize_name_key = core_symphony.normalize_name_key
CapabilityPackager = core_symphony.flow.CapabilityPackager
SkillPackAdapter = core_symphony.flow.SkillPackAdapter
VERDICT_APPROVED = core_symphony.flow.VERDICT_APPROVED


ProgressCallback = Callable[[dict[str, Any]], Any]


def experience_request_id(recipe_id: str, version: int) -> str:
    """Return the stable Host request id for one immutable Recipe version."""

    digest = hashlib.sha256(f"{recipe_id}:{version}".encode()).hexdigest()[:20]
    return f"symphony_experience_{digest}"


def _unique_candidates(
    candidates: tuple[CombinationCandidateType, ...],
) -> tuple[CombinationCandidateType, ...]:
    output: list[CombinationCandidateType] = []
    seen: set[tuple[str, int]] = set()
    for candidate in candidates:
        key = (candidate.recipe_id, candidate.version)
        if key not in seen:
            seen.add(key)
            output.append(candidate)
    return tuple(output)


def _candidate_question(
    candidate: CombinationCandidateType,
    *,
    request_id: str,
    display_name: str | None = None,
) -> dict[str, Any]:
    structure = (
        "\n".join(
            f"`{source}` → `{target}`"
            for source, target, _relation in candidate.structure
        )
        or "根据任务需要组合使用"
    )
    package_name = display_name or candidate.name or "组合技能包"
    applicability = candidate.applicability or "适合需要多个技能配合完成的类似任务。"
    question = "\n".join(
        (
            "系统发现这套能力组合在类似任务中表现稳定，可以保存为技能包，"
            "以后遇到类似任务时直接使用。",
            "",
            "**技能包名称**",
            package_name,
            "",
            "**适用场景**",
            applicability,
            "",
            "**包含的技能及执行顺序**",
            structure,
        )
    )
    return {
        "event_type": "chat.ask_user_question",
        "request_id": request_id,
        "questions": [
            {
                "header": "发现可复用的技能包",
                "question": question,
                "options": [
                    {
                        "label": "创建技能包",
                        "value": "install",
                        "description": "保存这套能力组合，供以后直接使用。",
                    },
                    {
                        "label": "暂不创建",
                        "value": "defer",
                        "description": "保留这条推荐，本次不创建技能包。",
                    },
                ],
                "multi_select": False,
            }
        ],
        "evolution_meta": {
            "event_kind": "approval",
            "rail_kind": "symphony_experience",
            "approval_kind": "install",
            "request_id": request_id,
            "recipe_id": candidate.recipe_id,
            "recipe_version": candidate.version,
        },
    }


def _trace_member_snapshot(
    skills_root: Path,
    session_id: str,
    members: list[str],
) -> tuple[dict[str, str], str]:
    """Hash a trace's member skills and resolve its owner (blocking read-only I/O)."""

    snapshot = member_snapshot(
        skills_root,
        members,
        load_execution_disabled_skills(skills_dir=skills_root),
    )
    return snapshot, trusted_session_user(session_id)


def _candidate_payload(candidate: CombinationCandidateType) -> dict[str, Any]:
    return {
        "recipe_id": candidate.recipe_id,
        "recipe_version": candidate.version,
        "name": candidate.name,
        "applicability": candidate.applicability,
        "structure": [list(item) for item in candidate.structure],
        "execution_count": candidate.execution_count,
        "success_count": candidate.success_count,
        "success_rate": candidate.success_rate,
    }


def _read_install_receipt(flow_root: Path, request_id: str) -> dict[str, Any] | None:
    path = flow_root / "install_receipts" / f"{request_id}.json"
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(payload, dict) or payload.get("request_id") != request_id:
        return None
    return payload if isinstance(payload.get("installed"), bool) else None


def _save_install_receipt(flow_root: Path, receipt: dict[str, Any]) -> None:
    directory = flow_root / "install_receipts"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{receipt['request_id']}.json"
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=directory)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(receipt, handle, ensure_ascii=False, sort_keys=True)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def _build_log_path(graph_dir: Path) -> Path:
    # Job logs precede Core artifact binding and live outside the versioned runtime layout.
    return graph_dir.parent.parent / "runtime_jobs" / "graph" / "build_log.jsonl"


class _PlanningPreparationError(RuntimeError):
    """Carry a host graph preparation failure through the Core callback."""

    def __init__(self, payload: dict[str, Any]) -> None:
        super().__init__(payload["detail"])
        self.payload = payload


class SwarmSymphonyService:
    """Own the process-local Symphony runtime used by all Agent tools."""

    def __init__(self) -> None:
        self._build_guard = asyncio.Lock()
        self._active_build_task: asyncio.Task | None = None
        self._runtime: SymphonyRuntimeType | None = None
        self._runtime_key: tuple[Any, ...] | None = None
        self._flow_started = False
        self._flow_start_task: asyncio.Task | None = None
        self._flow_start_runtime: Any = None
        self._close_task: asyncio.Task | None = None
        self._recovered_candidates: tuple[CombinationCandidateType, ...] = ()
        self._candidate_locks: dict[tuple[str, int], asyncio.Lock] = {}
        self._notified_candidates: set[tuple[str, int] | tuple[str, int, str]] = set()
        self._install_lock = asyncio.Lock()
        self._install_receipts: dict[str, dict[str, Any]] = {}
        self._skillpack_candidate_lock = asyncio.Lock()
        self._skillpack_candidate_flows: OrderedDict[tuple[str, str], Any] = OrderedDict()
        self._retired_runtime_tasks: set[asyncio.Task[None]] = set()
        self._closing = False
        self._active_build_progress: _OrderedProgressDispatcher | None = None

    async def graph_build_progress(self) -> dict[str, Any]:
        """Read live build progress without scanning the capability inventory."""
        config = load_symphony_config()
        graph_dir = Path(config.storage.artifact_root) / "graph"
        await self._repair_interrupted_build_state(graph_dir)
        return await asyncio.to_thread(_compose_graph_status_payload, {"success": True}, graph_dir)

    async def graph_status(self) -> dict[str, Any]:
        config = load_symphony_config()
        graph_dir = Path(config.storage.artifact_root) / "graph"
        await self._repair_interrupted_build_state(graph_dir)
        try:
            status = await asyncio.to_thread(graph_status, config, llm_config=None)
            graph_payload = status.to_dict()
        except (OSError, ValueError) as exc:
            graph_payload = {"success": False, "exists": False, "stale": True,
                             "graph_dir": str(graph_dir), "detail": str(exc)}
        return await asyncio.to_thread(_compose_graph_status_payload, graph_payload, graph_dir)

    async def refresh_graph(
        self,
        *,
        force: bool = False,
        progress: ProgressCallback | None = None,
    ) -> dict[str, Any]:
        return await self._build_graph(
            force=force,
            progress=progress,
        )

    async def start_refresh_graph(
        self,
        *,
        force: bool = False,
    ) -> dict[str, Any]:
        """Start or reuse a process-local background graph build."""

        config = load_symphony_config()
        skills_root = require_graph_skill_root(config)
        graph_dir = (Path(config.storage.artifact_root) / "graph")
        async with self._build_guard:
            if self._closing:
                return {"success": False, "reason": "service_closing", "detail": "Symphony 服务正在关闭。"}
            task = self._active_build_task
            if task is not None and not task.done():
                payload = {
                    "success": True,
                    "background": True,
                    "build_status": "running",
                    "graph_dir": str(graph_dir),
                    "detail": "技能总谱已在后台构建中。",
                }
                payload.update(_build_log_payload(graph_dir))
                build_progress = payload.get("build_progress")
                if (
                    not isinstance(build_progress, dict)
                    or build_progress.get("status") != "running"
                ):
                    payload.update({"build_progress": _starting_build_progress()})
                return payload
            if task is not None:
                self._active_build_task = None
            build_logger = _BuildProcessLogger(_build_log_path(graph_dir))
            build_logger.reset()
            build_logger.record(
                "update.start",
                skills_root=str(skills_root),
                out_dir=str(graph_dir),
                force=force,
            )
            task = asyncio.create_task(
                self._build_graph(
                    force=force,
                    progress=None,
                    prestarted=True,
                    config=config,
                ),
                name="symphony-graph-build",
            )
            self._active_build_task = task
            task.add_done_callback(self._consume_background_build_result)

        payload = {
            "success": True,
            "background": True,
            "build_status": "running",
            "graph_dir": str(graph_dir),
            "detail": "技能总谱后台构建已启动。",
        }
        payload.update(_build_log_payload(graph_dir))
        return payload

    async def cancel_build(
        self,
    ) -> dict[str, Any]:
        config = load_symphony_config()
        graph_dir = (Path(config.storage.artifact_root) / "graph")
        build_logger = _BuildProcessLogger(_build_log_path(graph_dir))
        async with self._build_guard:
            task = self._active_build_task
            if task is None or task.done():
                if task is not None:
                    self._active_build_task = None
                _repair_interrupted_build_log(graph_dir)
                payload = {
                    "success": False,
                    "graph_dir": str(graph_dir),
                    "cancelled": False,
                    "build_status": "idle",
                    "detail": "当前没有正在运行的技能总谱构建。",
                }
                payload.update(_build_log_payload(graph_dir))
                payload["build_status"] = "idle"
                return payload
            entries = _read_build_log(graph_dir)
            committed = any(entry.get("stage") in {"build_published", "build_reused", "update.done"}
                            and entry.get("success") is not False for entry in entries)
            dispatcher = self._active_build_progress
            if not committed:
                build_logger.record("update.cancel_requested")
            task.cancel("skills.graph.finish_notifications" if committed else "skills.graph.cancel")
        # Publication has already committed: stop only a slow UI callback.
        # Keep the build's successful result and published version intact.
        if committed and dispatcher is not None:
            await dispatcher.abort()
        result = None
        try:
            result = await task
        except asyncio.CancelledError:
            pass
        completed = committed or (isinstance(result, dict) and result.get("success") is True)
        if not completed and _build_progress(_read_build_log(graph_dir)).get("status") != "cancelled":
            build_logger.record("update.cancelled")
        payload = {
            "success": True,
            "graph_dir": str(graph_dir),
            "cancelled": not completed,
            "build_status": "completed" if completed else "cancelled",
            "detail": "技能总谱已发布，本次未取消。" if completed else "已取消技能总谱构建，上一可用版本和缓存保留。",
        }
        payload.update(_build_log_payload(graph_dir))
        return payload

    async def graph(self) -> dict[str, Any]:
        """Return the public graph artifact in the shape consumed by the Web UI."""

        config = load_symphony_config()
        skills_root = require_graph_skill_root(config)
        graph_dir = (Path(config.storage.artifact_root) / "graph")
        await self._repair_interrupted_build_state(graph_dir)
        try:
            artifact = self._read_graph_artifact(graph_dir)
        except (FileNotFoundError, ValueError) as exc:
            payload = {
                "success": False,
                "graph_dir": str(graph_dir),
                "detail": "技能总谱不存在或不完整，请先构建总谱。",
                "error": str(exc),
            }
        else:
            # Imported graphs preserve the last display until a Core build replaces them.
            installed_skills = None
            if not is_legacy_skill_graph(artifact):
                installed_skills = await asyncio.to_thread(_scan_graph_skills, config, skills_root)
            payload = _web_graph_payload(
                artifact,
                graph_dir=graph_dir,
                min_edge_confidence=config.orchestration.min_edge_confidence,
                disabled_skill_names=load_execution_disabled_skills(skills_dir=skills_root),
                skills_root=skills_root,
                installed_skills=installed_skills,
            )
        payload.update(_build_log_payload(graph_dir))
        _prefer_build_failure_detail(payload)
        return payload

    async def plan(
        self,
        query: str,
        mode: str | None = None,
        candidate_skill_ids: list[str] | None = None,
        *,
        capability_type: str = "auto",
        candidate_ids: list[str] | None = None,
        inputs: list[dict[str, str]] | None = None,
        progress: ProgressCallback | None = None,
        llm_config: LLMConfig | None = None,
        context: dict[str, Any] | None = None,
        defer_planning: bool = False,
        prepared_route: Any = None,
    ) -> dict[str, Any]:
        query = str(query or "").strip()
        if not query:
            return {"success": False, "detail": "query is required"}
        if capability_type not in {"auto", "skill", "expert"}:
            return {"success": False, "detail": "type must be auto, skill or expert"}
        if defer_planning and (capability_type != "auto" or not hasattr(core_symphony, "PreparedRoute")):
            return {"success": False, "reason": "experience_routing_unsupported"}
        if candidate_skill_ids is not None and (capability_type != "skill" or candidate_ids is not None):
            return {"success": False, "detail": "candidate_skill_ids is a Skill-only alias for candidate_ids"}
        candidate_ids = normalize_candidate_ids(candidate_ids if candidate_ids is not None else candidate_skill_ids)
        language = _resolve_orchestration_language(resolve_preferred_language())
        config = load_symphony_config()
        if defer_planning and not config.orchestration.enabled:
            return {"success": False, "reason": "orchestration_disabled"}
        experiences = (context or {}).get("experiences")
        if experiences and (not defer_planning or not config.orchestration.experience.enabled):
            return {"success": False, "reason": "experience_routing_disabled"}
        requested_mode = str(mode or config.orchestration.plan.mode).strip()
        try:
            type(config.orchestration.plan).model_validate(
                {**config.orchestration.plan.model_dump(), "mode": requested_mode},
            )
        except ValueError as exc:
            return {
                "success": False,
                "detail": str(exc),
            }

        graph_build = None
        status = {"success": True}

        async def prepare_skill_graph():
            nonlocal graph_build, status
            status = await self.graph_status()
            if not status.get("success"):
                raise _PlanningPreparationError({"success": False, "detail": "Skill graph status check failed",
                                                 "graph_status": status})
            if not _graph_needs_build(status):
                return
            graph_build = await self.refresh_graph(progress=progress)
            if not graph_build.get("success"):
                failure = {"success": False, "detail": "Skill graph build failed before planning",
                           "graph_status": status, "graph_build": graph_build}
                if graph_build.get("reason") == "graph_preparing":
                    failure.update(reason="graph_preparing", retryable=False, build_status="running",
                                   operation="plan", detail=graph_build.get("detail") or failure["detail"])
                raise _PlanningPreparationError(failure)
            graph_build["rebuilt"] = True

        transient_runtime = llm_config is not None
        runtime = None
        try:
            if capability_type == "skill":
                await prepare_skill_graph()
            runtime = (self._runtime_for(config, llm_config=llm_config)
                       if llm_config is not None else self._runtime_for(config))
            plan_options: dict[str, Any] = {}
            if capability_type in {"auto", "expert"}:
                has_experts = any(source.type == "expert" for source in config.capability.sources)
                installed = await expert_candidates(config) if has_experts else ()
                plan_options["expert_manifest_paths"] = [
                    item.manifest_path for item in installed
                    if item.descriptor.available and item.manifest_path is not None
                ]
            if capability_type in {"auto", "skill"}:
                disabled = set()
                for root in configured_skill_roots(config):
                    disabled.update(await asyncio.to_thread(load_execution_disabled_skills, skills_dir=root))
                    if capability_type == "auto" and context is None:
                        # Without the session view, exclude Pack roots from the SDK's inventory fallback.
                        disabled.update(pack.name for pack in await asyncio.to_thread(scan_skillpacks, root))
                plan_options["disabled_capability_ids"] = disabled
            if capability_type == "auto":
                if defer_planning and context and context.get("experiences"):
                    # A member can be disabled between local recall and entering the runtime.
                    # With no usable experience, leave ordinary planning on demand.
                    eligible = []
                    for item in context["experiences"]:
                        experience = core_symphony.RoutingExperience.model_validate(item)
                        if (experience.id not in disabled and disabled.isdisjoint(experience.members)
                                and experience.fits_routing_budget()):
                            eligible.append(experience)
                    if not eligible:
                        return {"success": False, "reason": "no_visible_experience"}
                    context = {**context, "experiences": eligible}
                plan_options.update(context=context, prepare_skill_graph=prepare_skill_graph)
                if defer_planning:
                    plan_options["defer_planning"] = True
                elif prepared_route is not None and hasattr(core_symphony, "PreparedRoute"):
                    plan_options["prepared_route"] = prepared_route
            if inputs:
                plan_options["inputs"] = inputs
            public_payload = await runtime.orchestration.plan(
                query, type=capability_type, candidate_ids=candidate_ids, language=language,
                progress=progress, mode=requested_mode, **plan_options,
            )
            payload = public_payload.to_dict()
        except _PlanningPreparationError as exc:
            return exc.payload
        except Exception as exc:  # noqa: BLE001
            logger.exception("Symphony planning failed")
            return {"success": False, "detail": str(exc)}
        finally:
            if transient_runtime and runtime is not None:
                await self._close_transient_runtime(runtime)
        if not isinstance(payload, dict):
            return {"success": False, "detail": "Symphony orchestration returned an invalid payload"}
        if payload.get("success") is False:
            return payload
        route = payload.get("execution_route")
        planned_graph = payload.get("planned_graph")
        if defer_planning:
            if not isinstance(route, dict) or planned_graph is not None:
                return {"success": False, "reason": "invalid_deferred_route"}
            # Only the request-local Rail sees this object. It is never a public tool argument or result.
            return {"success": True, "execution_route": route, "_prepared_route": public_payload.prepared_route}
        if isinstance(route, dict) and route.get("strategy") == "compose_experience":
            return {"success": False, "reason": "unexpected_experience_route"}
        if not isinstance(planned_graph, dict) and not (
            isinstance(route, dict) and route.get("requires_planning") is False
        ):
            return {"success": False, "detail": "Symphony orchestration returned no planned_graph"}
        result = {"success": True}
        if isinstance(route, dict):
            result["execution_route"] = route
            result["_planning_inputs"] = payload.get("planning_inputs", inputs or [])
        if isinstance(planned_graph, dict):
            result["planned_graph"] = planned_graph
        if graph_build is not None:
            result["graph_build"] = graph_build
        return result

    async def _build_graph(
        self,
        *,
        force: bool,
        progress: ProgressCallback | None,
        prestarted: bool = False,
        config: SymphonyConfig | None = None,
    ) -> dict[str, Any]:
        config = config or load_symphony_config()
        skills_root = require_graph_skill_root(config)
        graph_dir = (Path(config.storage.artifact_root) / "graph")
        current_task = asyncio.current_task()
        async with self._build_guard:
            if self._closing:
                return {"success": False, "reason": "service_closing", "detail": "Symphony 服务正在关闭。"}
            active_task = self._active_build_task
            if (
                active_task is not None
                and active_task is not current_task
                and not active_task.done()
            ):
                payload = {
                    "success": False,
                    "graph_dir": str(graph_dir),
                    "reason": "graph_preparing",
                    "retryable": False,
                    "build_status": "running",
                    "detail": "已有技能总谱构建正在运行，请等待完成或先取消当前构建。",
                }
                payload.update(_build_log_payload(graph_dir))
                return payload
            self._active_build_task = current_task
        progress_dispatcher = _OrderedProgressDispatcher(progress)
        progress_dispatcher.start()
        self._active_build_progress = progress_dispatcher
        result: dict[str, Any] | None = None
        build_logger = _BuildProcessLogger(
            _build_log_path(graph_dir),
            progress=progress_dispatcher,
        )
        abort_progress = False
        try:
            if not prestarted:
                build_logger.reset()
                build_logger.record(
                    "update.start",
                    skills_root=str(skills_root),
                    out_dir=str(graph_dir),
                    force=force,
                )
            try:
                try:
                    llm_config = LLMConfig.from_default_model()
                    model_name = str(getattr(llm_config, "model", "") or "")
                    build_logger.record(
                        "model.probe.start",
                        model=model_name,
                    )
                    await probe_model_connection(llm_config)
                    build_logger.record("model.probe.done", model=model_name)
                except Exception as exc:  # noqa: BLE001
                    # 日志/诊断保留原始异常，用户可见的 detail 与 error 走友好提示。
                    raw_error = str(exc).strip() or type(exc).__name__
                    error = user_facing_model_error(exc, fallback=raw_error)
                    detail = f"主模型连接测试未通过：{error}"
                    build_logger.record(
                        "update.failed",
                        error=raw_error,
                        detail=detail,
                        failure_stage="model.probe",
                    )
                    payload = {
                        "success": False,
                        "graph_dir": str(graph_dir),
                        "detail": detail,
                        "error": error,
                    }
                    payload.update(_build_log_payload(graph_dir))
                    return payload
                result = (
                    await service_build_graph(
                        config,
                        llm_config,
                        force=force,
                        build_log=build_logger.record,
                    )
                ).to_dict()
            except asyncio.CancelledError:
                abort_progress = True
                if (
                    _build_progress(_read_build_log(graph_dir)).get("status")
                    != "cancelled"
                ):
                    build_logger.record("update.cancelled")
                payload = {
                    "success": False,
                    "graph_dir": str(graph_dir),
                    "cancelled": True,
                    "build_status": "cancelled",
                    "detail": "技能总谱构建已取消，可再次执行增量构建继续。",
                }
                payload.update(_build_log_payload(graph_dir))
                return payload
            except Exception as exc:  # noqa: BLE001
                error = str(exc).strip() or type(exc).__name__
                detail = f"Symphony 总谱构建失败: {error}"
                build_logger.record(
                    "update.failed",
                    error=error,
                    detail=detail,
                )
                payload = {
                    "success": False,
                    "graph_dir": str(graph_dir),
                    "detail": detail,
                    "error": error,
                }
                payload.update(_build_log_payload(graph_dir))
                return payload
            if result.get("success") is not True:
                result["success"] = False
                build_logger.record("update.failed", **result)
                result.update(_build_log_payload(graph_dir))
                return result
            build_logger.record("update.done", **result)
            result.update(_build_log_payload(graph_dir))
            return result
        finally:
            try:
                if abort_progress:
                    await progress_dispatcher.abort()
                else:
                    try:
                        await progress_dispatcher.close()
                    except asyncio.CancelledError:
                        await progress_dispatcher.abort()
                        if result is None or result.get("success") is not True:
                            raise
            finally:
                await self._clear_active_build_task(current_task)

    def _runtime_for(
        self,
        config,
        *,
        llm_config: LLMConfig | None = None,
    ) -> SymphonyRuntimeType:
        if self._closing:
            raise RuntimeError("Symphony service is closing")
        if llm_config is not None:
            return self._create_runtime(config, llm_config, with_experience=False)
        llm_config = LLMConfig.from_default_model()
        llm_signature = llm_config_signature(llm_config)
        key = (config.model_dump_json(), llm_signature)
        if self._runtime is None or self._runtime_key != key:
            previous_runtime = self._runtime
            if (
                previous_runtime is not None
                and previous_runtime.flow.status()["started"]
            ):
                # A Flow store has exactly one process owner. Configuration
                # changes take effect after orderly service restart.
                return previous_runtime
            if previous_runtime is not None:
                self._retire_runtime(previous_runtime)
            self._runtime = self._create_runtime(config, llm_config, with_experience=True)
            self._runtime_key = key
            self._flow_started = False
            self._notified_candidates.clear()
        return self._runtime

    @staticmethod
    def _create_runtime(
        config: Any,
        llm_config: LLMConfig,
        *,
        with_experience: bool,
    ) -> SymphonyRuntimeType:
        if not with_experience:
            orchestration = config.orchestration
            experience = orchestration.experience.model_copy(update={"enabled": False})
            config = config.model_copy(update={
                "orchestration": orchestration.model_copy(update={"experience": experience}),
            })
        return SymphonyRuntime(model=model_from_config(llm_config), config=config)

    @staticmethod
    async def _close_transient_runtime(runtime: SymphonyRuntimeType) -> None:
        await runtime.aclose()

    def _retire_runtime(self, runtime: SymphonyRuntimeType) -> None:
        """Close a replaced Runtime without blocking synchronous Rail assembly."""

        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            asyncio.run(runtime.aclose())
            return
        task = loop.create_task(runtime.aclose(), name="symphony-runtime-retire")
        self._retired_runtime_tasks.add(task)
        task.add_done_callback(self._consume_retired_runtime_result)

    def _consume_retired_runtime_result(self, task: asyncio.Task[None]) -> None:
        self._retired_runtime_tasks.discard(task)
        try:
            task.result()
        except asyncio.CancelledError:
            return
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "Retired Symphony runtime close failed (%s)",
                type(exc).__name__,
            )

    def runtime(self) -> SymphonyRuntimeType:
        """Return the process-local Core runtime for Rail assembly."""

        return self._runtime_for(load_symphony_config())

    async def submit_evolution_and_notify(
        self,
        planned_graph: dict[str, Any] | None,
        execution_graph: dict[str, Any],
        *,
        session_id: str,
        capture_mode: str,
        channel_id: str | None,
    ) -> None:
        """Submit one Rail graph pair and deliver any new install candidates."""

        config = load_symphony_config()
        if not config.orchestration.experience_enabled or len(configured_skill_roots(config)) != 1:
            return
        runtime = self._runtime_for(config)
        # A first run can finish without a published graph. Never bind that
        # execution to a later revision or claim an earlier trace's evidence.
        trace_id = ""
        if execution_graph.get("graph_snapshot") is None and (planned_graph or {}).get("graph_snapshot") is None:
            logger.info("Skipping Symphony observation without an invoke-start graph snapshot")
        else:
            if isinstance(execution_graph.get("graph"), dict):
                execution_graph = await asyncio.to_thread(
                    annotate_member_types, execution_graph, require_graph_skill_root(config),
                )
            await runtime.submit_evolution(
                planned_graph,
                execution_graph,
                session_id=session_id,
                capture_mode=capture_mode,
            )
            trace_id = str(execution_graph.get("trace_id") or "")
        flow = runtime.flow
        evidence = flow.store.find_evidence(trace_id) if flow is not None and trace_id else None
        trace_recorded = False
        trace_user = ""
        if evidence is not None and session_id:
            try:
                # Hashing reads every member file; keep it off the event loop.
                # The small ownership write stays on the loop so in-process
                # writers remain serialized against the fail-fast file lock.
                snapshot, trace_user = await asyncio.to_thread(
                    _trace_member_snapshot,
                    require_graph_skill_root(config),
                    session_id,
                    list(evidence.graph.get("nodes", {})),
                )
                CandidateScopeStore(flow.store.root).record_trace(trace_id, session_id, snapshot, trace_user)
                trace_recorded = True
            except (OSError, ValueError):
                logger.info("SkillPack evidence has no eligible local member snapshot")
        recovered = ()
        try:
            started_candidates = await self._start_flow(runtime)
            # Background recovery may finish while this caller awaits the same
            # single-flight. Read its retained candidates after that await.
            recovered = (*self._recovered_candidates, *started_candidates)
            if execution_graph.get("outcome") == "success":
                self._recovered_candidates = ()
            else:
                # Startup recovery has no originating session. Keep those
                # candidates queued until a successful task provides an
                # appropriate conversation context; a cancelled/partial run
                # must not surface an unrelated historical recommendation.
                self._recovered_candidates = _unique_candidates(recovered)
                recovered = ()
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "Symphony Flow startup recovery failed (%s)",
                type(exc).__name__,
            )
        if trace_recorded and execution_graph.get("outcome") == "success":
            try:
                # Automatic discovery and the conversation Tool share the same
                # owner-scoped review and server-owned confirmation receipts.
                async with self._skillpack_candidate_lock:
                    # Offer under the owner the trace was recorded for, read once above.
                    identity = CandidateEvidenceScope.resolve(
                        session_id, trace_user, "current_user", None,
                        flow_root=flow.store.root,
                    )
                    prepared = await self._prepare_skillpack_candidates(session_id=session_id, automatic=True)
                    for preview in prepared.get("candidates", []):
                        await self._offer_reviewed_skillpack_candidate(
                            preview, identity, session_id=session_id, channel_id=channel_id, force=False,
                        )
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "Symphony candidate delivery failed (%s)",
                    type(exc).__name__,
                )

    async def _start_flow(
        self,
        runtime: SymphonyRuntimeType,
    ) -> tuple[CombinationCandidateType, ...]:
        if self._closing:
            raise RuntimeError("Symphony service is closing")
        if not runtime.flow.enabled or self._flow_started:
            return ()
        task = self._flow_start_task
        if task is not None and self._flow_start_runtime is not runtime:
            if not task.done():
                raise RuntimeError("Symphony Flow is preparing for another runtime")
            task = None
        retry = task is None
        if task is not None:
            retry = task.cancelled() or (task.done() and task.exception() is not None)
        if retry:
            task = asyncio.create_task(runtime.flow.start(), name="symphony-flow-start")
            self._flow_start_task = task
            self._flow_start_runtime = runtime
            task.add_done_callback(self._consume_flow_start_result)
        candidates = await asyncio.shield(task)
        if self._closing:
            raise RuntimeError("Symphony service is closing")
        # The recovered candidates have exactly one claimant. Other callers
        # consume the shared retained queue through submit_evolution_and_notify.
        if self._flow_started:
            return ()
        self._flow_started = True
        return tuple(candidates)

    async def start(self) -> None:
        """Start Flow recovery when the feature is enabled."""

        config = load_symphony_config()
        if not config.orchestration.experience_enabled:
            return
        runtime = self._runtime_for(config)
        recovered = await self._start_flow(runtime)
        if recovered:
            self._recovered_candidates = _unique_candidates(
                (*self._recovered_candidates, *recovered)
            )

    async def _notify_candidate(
        self,
        candidate: CombinationCandidateType,
        *,
        session_id: str,
        channel_id: str | None,
        force: bool = False,
        request_id_override: str | None = None,
        preview: dict[str, Any] | None = None,
    ) -> None:
        key = (candidate.recipe_id, candidate.version)
        lock = self._candidate_locks.setdefault(key, asyncio.Lock())
        async with lock:
            notification_key = (*key, request_id_override) if request_id_override else key
            if notification_key in self._notified_candidates and not force:
                return
            request_id = request_id_override or experience_request_id(*key)
            payload = _candidate_question(
                candidate, request_id=request_id,
                display_name=str(preview.get("name") or "") if preview is not None else None,
            )
            if preview is not None:
                payload["skillpack_candidate"] = preview
                payload["questions"][0]["question"] += (
                    "\n\n**检查结果**\n已通过本地评审，成员均为可用的普通 Skill。"
                    "\n\n**风险与权限**\n安装只保存组合说明；使用时仍需遵守每个成员的权限和副作用确认。"
                )
                payload["questions"][0]["question"] += "\n\n**执行说明**\n" + str(preview.get("execution_process") or "")
            from jiuwenswarm.runtime.host_services import RuntimeHostPushTransport
            from jiuwenswarm.server.runtime.agent_adapter.evolution_helpers import (
                EvolutionPushContext,
                push_evolution_event,
            )
            from jiuwenswarm.server.runtime.session.session_metadata import (
                build_server_push_message,
            )

            await push_evolution_event(
                EvolutionPushContext(
                    transport=RuntimeHostPushTransport(),
                    channel_id=channel_id,
                    session_id=session_id,
                ),
                request_id,
                payload,
                build_server_push_message,
            )
            # Delivery succeeded. Keep the process-local guard even if the
            # user has not answered yet; otherwise concurrent submissions can
            # show the same prompt again.
            self._notified_candidates.add(notification_key)

    def defer_candidate(self, recipe_id: str, version: int) -> None:
        """Allow a deferred candidate to be offered by a later successful run."""

        key = (recipe_id, version)
        self._notified_candidates.difference_update(
            item for item in tuple(self._notified_candidates) if item[:2] == key
        )
        runtime = self._runtime
        if runtime is None or not runtime.flow.enabled:
            return
        try:
            runtime.flow.release_candidate(*key)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "Symphony deferred candidate release failed (%s)",
                type(exc).__name__,
            )

    @staticmethod
    def _acknowledge_installed_candidate(
        flow: Any,
        recipe_id: str,
        recipe_version: int,
        *,
        shared_storage: bool,
    ) -> None:
        if shared_storage:
            # The request's persisted receipt acknowledges only its own session.
            return
        try:
            flow.acknowledge_candidate(recipe_id, recipe_version)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "Symphony installed candidate acknowledgement failed (%s)",
                type(exc).__name__,
            )

    @staticmethod
    def list_experience_candidates() -> dict[str, Any]:
        """Return installable Recipe versions retained by the Core Flow store."""

        config = load_symphony_config()
        if not config.orchestration.experience_enabled:
            return {"success": True, "enabled": False, "candidates": []}
        return {"success": False, "reason": "scoped_skillpack_tool_required", "candidates": []}

    async def _skillpack_candidate_flow(
        self, source: Any, config: Any, scope: CandidateEvidenceScope, *, storage_key: str | None = None,
    ) -> Any | None:
        """Reuse at most eight idle/active scope workers under the candidate lock."""
        if self._closing:
            raise RuntimeError("Symphony service is closing")
        skills_root = require_graph_skill_root(config)
        source_store = source.store
        storage_key = storage_key if storage_key is not None else scope.storage_key
        key = (str(source_store.root.resolve()), storage_key)
        cached = self._skillpack_candidate_flows.get(key)
        if cached is not None:
            self._skillpack_candidate_flows.move_to_end(key)
            return cached
        candidate_root = source_store.root / "skillpack_candidates" / storage_key

        def disabled_for() -> list[str]:
            return load_execution_disabled_skills(skills_dir=skills_root)

        initial_evidence = None
        try:
            if not candidate_root.is_dir():
                initial_evidence = await asyncio.to_thread(
                    ScopedCandidateStore.read_eligible_evidence, source_store, scope, skills_root, disabled_for,
                )
                if not initial_evidence:
                    return None
        except (OSError, ValueError) as exc:
            logger.info("SkillPack candidate preflight evidence read failed (%s)", type(exc).__name__)
            return None
        if len(self._skillpack_candidate_flows) >= 8:
            retired_key = next(iter(self._skillpack_candidate_flows))
            retired = self._skillpack_candidate_flows[retired_key]
            await retired.close()
            del self._skillpack_candidate_flows[retired_key]
        store = ScopedCandidateStore(
            source_store, scope, skills_root, disabled_for, root=candidate_root, initial_evidence=initial_evidence,
        )
        flow = source.create_scope(store=store)
        self._skillpack_candidate_flows[key] = flow
        return flow

    async def prepare_skillpack_candidates(
        self, *, session_id: str, scope: str = "current_user", source_refs: list[str] | None = None,
    ) -> dict[str, Any]:
        """Serialize scope worker use with confirmation and installation."""
        async with self._skillpack_candidate_lock:
            return await self._prepare_skillpack_candidates(
                session_id=session_id, scope=scope, source_refs=source_refs,
            )

    async def _prepare_skillpack_candidates(
        self, *, session_id: str, scope: str = "current_user", source_refs: list[str] | None = None,
        automatic: bool = False,
    ) -> dict[str, Any]:
        """Review persisted evidence in a Host-authenticated user/session scope."""
        config = load_symphony_config()
        if not config.orchestration.experience.enabled:
            return {"success": False, "reason": "skillpack_disabled"}
        if not callable(getattr(SkillPackAdapter, "validate_members", None)):
            return {"success": False, "reason": "core_skillpack_contract_missing"}
        if not session_id or not config.orchestration.experience_enabled:
            return {"success": False, "reason": "flow_or_session_unavailable"}
        if scope not in {"current_user", "current_session"}:
            return {"success": False, "reason": "invalid_scope"}
        skills_root = require_graph_skill_root(config)
        user_id = trusted_session_user(session_id)
        source = self._runtime_for(config).flow
        if source is None:
            return {"success": False, "reason": "flow_disabled"}
        identity = CandidateEvidenceScope.resolve(session_id, user_id, scope, source_refs, flow_root=source.store.root)
        effective_scope = identity.scope
        flow = await self._skillpack_candidate_flow(source, config, identity)
        if flow is None:
            return {"success": True, "candidates": [], "scope": effective_scope}
        await flow.start()
        scope_store = CandidateScopeStore(source.store.root)
        previews: list[dict[str, Any]] = []
        candidates = flow.list_candidates()
        if automatic and candidates:
            installed_structures = await asyncio.to_thread(
                installed_candidate_structures, skills_root,
            )
            installed_count = sum(tuple(sorted(item.structure)) in installed_structures for item in candidates)
            if installed_count:
                logger.info("SkillPack automatic discovery suppressed %s installed combinations", installed_count)
            storage_key = identity.storage_key
            shared_storage = storage_key != identity.key
            pending_candidates = []
            for item in candidates:
                if tuple(sorted(item.structure)) in installed_structures:
                    continue
                request_id = candidate_request_id(item.recipe_id, item.version, session_id, storage_key)
                if (item.recipe_id, item.version, request_id) in self._notified_candidates:
                    continue
                if shared_storage:
                    receipt = _read_install_receipt(flow.store.root, request_id)
                    if receipt is not None and receipt["installed"]:
                        continue
                elif flow.store.is_candidate_acknowledged(item.recipe_id, item.version):
                    continue
                pending_candidates.append(item)
            candidates = tuple(pending_candidates)
        # One preview batch must not rescan all evidence for every candidate.
        # Confirmation and installation still read fresh ownership/evidence.
        evidence_ids: set[str] = set()
        if candidates:
            try:
                evidence_ids = {
                    item.trace_id for item in await asyncio.to_thread(flow.store.read_evidence)
                }
            except (OSError, ValueError):
                candidates = ()
        for candidate in candidates[:20]:
            recipe = flow.get_recipe(candidate.recipe_id)
            if recipe is None:
                continue
            try:
                snapshot = await asyncio.to_thread(
                    member_snapshot,
                    skills_root, candidate_members(recipe), load_execution_disabled_skills(skills_dir=skills_root),
                )
                traces = await asyncio.to_thread(
                    scope_store.scoped_evidence,
                    recipe, session_id, snapshot, user_id=user_id, scope=effective_scope, source_refs=source_refs,
                )
                if not traces or not set(traces).issubset(evidence_ids):
                    continue
                prepared = await flow.review_and_prepare_install(
                    candidate.recipe_id, recipe_version=candidate.version,
                )
                if prepared.verdict != VERDICT_APPROVED or not prepared.artifact_dir:
                    continue
                definition = load_skillpack(Path(prepared.artifact_dir))
                package = prepared.package or {}
                preview = _candidate_payload(candidate)
                preview.update({
                    "name": definition.name,
                    "members": list(definition.members),
                    "evidence_count": len(traces),
                    "evidence_trace_ids": traces,
                    "review": "approved",
                    "root_document": (Path(prepared.artifact_dir) / "SKILL.md").read_text(encoding="utf-8"),
                    "execution_process": read_skillpack_section(Path(prepared.artifact_dir), "Execution Process"),
                    "risk": "成员权限与副作用确认保持不变；这里只创建本地组合说明。",
                    "package_id": package.get("package_id"),
                    "integrity": package.get("integrity"),
                    "member_snapshot": snapshot,
                })
                previews.append(preview)
            except (OSError, ValueError):
                continue
        if not load_symphony_config().orchestration.experience.enabled:
            return {"success": False, "reason": "skillpack_disabled", "candidates": []}
        return {"success": True, "candidates": previews, "scope": effective_scope}

    async def request_skillpack_candidate(
        self, *, recipe_id: str, recipe_version: int, session_id: str, channel_id: str | None,
        scope: str = "current_user", source_refs: list[str] | None = None,
    ) -> dict[str, Any]:
        async with self._skillpack_candidate_lock:
            return await self._request_skillpack_candidate(
                recipe_id=recipe_id, recipe_version=recipe_version, session_id=session_id,
                channel_id=channel_id, scope=scope, source_refs=source_refs,
            )

    async def _request_skillpack_candidate(
        self, *, recipe_id: str, recipe_version: int, session_id: str, channel_id: str | None,
        scope: str = "current_user", source_refs: list[str] | None = None, force: bool = True,
    ) -> dict[str, Any]:
        """Offer one reviewed candidate; only the Host answer may install it."""
        user_before_review = trusted_session_user(session_id)
        prepared = await self._prepare_skillpack_candidates(session_id=session_id, scope=scope, source_refs=source_refs)
        if not prepared.get("success"):
            return prepared
        if not load_symphony_config().orchestration.experience.enabled:
            return {"success": False, "reason": "skillpack_disabled"}
        source = self.runtime().flow
        if source is None:
            return {"success": False, "reason": "flow_disabled"}
        identity = CandidateEvidenceScope.resolve(
            session_id, user_before_review, scope, source_refs, flow_root=source.store.root,
        )
        preview = next((
            item for item in prepared["candidates"]
            if item["recipe_id"] == recipe_id and item["recipe_version"] == recipe_version
        ), None)
        if preview is None:
            return {"success": False, "reason": "candidate_not_available_in_session"}
        return await self._offer_reviewed_skillpack_candidate(
            preview, identity, session_id=session_id, channel_id=channel_id, force=force,
        )

    async def _offer_reviewed_skillpack_candidate(
        self, preview: dict[str, Any], identity: CandidateEvidenceScope, *,
        session_id: str, channel_id: str | None, force: bool = True,
    ) -> dict[str, Any]:
        """Offer this lock-protected review result without reviewing it again."""
        if not load_symphony_config().orchestration.experience.enabled:
            return {"success": False, "reason": "skillpack_disabled"}
        source = self.runtime().flow
        if source is None:
            return {"success": False, "reason": "flow_disabled"}
        recipe_id, recipe_version = preview["recipe_id"], preview["recipe_version"]
        flow = await self._skillpack_candidate_flow(source, load_symphony_config(), identity)
        if flow is None:
            return {"success": False, "reason": "candidate_not_available_in_session"}
        # Review validates the current recipe version. Its grade can advance
        # from draft to verified without replacing the historical snapshot.
        candidate = flow.get_candidate(recipe_id)
        if candidate is None or candidate.version != recipe_version:
            return {"success": False, "reason": "candidate_not_available_in_session"}
        if not force:
            # Review awaited external work; a different session may have
            # installed this combination meanwhile. Do not issue another card.
            installed_structures = await asyncio.to_thread(
                installed_candidate_structures, require_graph_skill_root(load_symphony_config()),
            )
            if tuple(sorted(candidate.structure)) in installed_structures:
                logger.info("SkillPack automatic offer suppressed after concurrent installation")
                return {"success": True, "already_installed": True, "awaiting_user_confirmation": False}
        # Check ownership after every await, including the inventory read,
        # before persisting an approval or disclosing its preview to the UI.
        current_identity = CandidateEvidenceScope.resolve(
            session_id, trusted_session_user(session_id), identity.scope,
            list(identity.source_refs) if identity.source_refs is not None else None,
            flow_root=source.store.root,
        )
        if identity.key != current_identity.key:
            return {"success": False, "reason": "evidence_scope_changed_reconfirm"}
        storage_key = identity.storage_key
        request_id = candidate_request_id(recipe_id, recipe_version, session_id, storage_key)
        if not force and (recipe_id, recipe_version, request_id) in self._notified_candidates:
            return {"success": True, "request_id": request_id, "awaiting_user_confirmation": True}
        if not load_symphony_config().orchestration.experience.enabled:
            return {"success": False, "reason": "skillpack_disabled"}
        approval = dict(preview)
        approval["session_id"] = session_id
        approval["evidence_scope"] = identity.to_dict()
        approval["evidence_scope_key"] = identity.key
        approval["candidate_store_key"] = storage_key
        CandidateScopeStore(source.store.root).grant(request_id, approval)
        await self._notify_candidate(
            candidate,
            session_id=session_id, channel_id=channel_id, force=force,
            request_id_override=request_id, preview=preview,
        )
        return {"success": True, "request_id": request_id, "awaiting_user_confirmation": True}

    @staticmethod
    async def request_experience_candidate(
        *,
        recipe_id: str,
        recipe_version: int,
        session_id: str,
        channel_id: str | None,
    ) -> dict[str, Any]:
        """Reject unscoped confirmation requests through the legacy entry point."""

        config = load_symphony_config()
        if not config.orchestration.experience_enabled:
            return {"success": False, "reason": "flow_disabled"}
        return {"success": False, "reason": "scoped_skillpack_tool_required"}

    async def install_candidate(
        self, *, request_id: str, recipe_id: str, recipe_version: int,
        package_id: str | None, integrity: str | None, skill_manager: Any, session_id: str = "",
    ) -> dict[str, Any]:
        async with self._skillpack_candidate_lock:
            return await self._install_candidate(
                request_id=request_id, recipe_id=recipe_id, recipe_version=recipe_version,
                package_id=package_id, integrity=integrity, skill_manager=skill_manager, session_id=session_id,
            )

    async def _install_candidate(
        self,
        *,
        request_id: str,
        recipe_id: str,
        recipe_version: int,
        package_id: str | None,
        integrity: str | None,
        skill_manager: Any,
        session_id: str = "",
    ) -> dict[str, Any]:
        """Prepare, validate, and install one server-owned Skill artifact."""

        config = load_symphony_config()
        if not config.orchestration.experience_enabled:
            return {"installed": False, "reason": "flow_disabled"}
        from_tool = request_id.startswith("symphony_experience_tool_")
        if not from_tool:
            return {"installed": False, "reason": "scoped_skillpack_tool_required"}
        async with self._install_lock:
            # The host accepted this install under the candidate lock. Finish
            # against this snapshot even if discovery is switched off later.
            flow = self._runtime_for(config).flow
            if flow is None:
                return {"installed": False, "reason": "flow_disabled"}
            source_flow = flow
            shared_storage = False
            if from_tool:
                skills_root = require_graph_skill_root(config)
                approval = CandidateScopeStore(flow.store.root).approval(request_id)
                if not approval or approval.get("session_id") != session_id:
                    return {"installed": False, "reason": "invalid_request_id"}
                members = approval.get("members")
                if any(not isinstance(approval.get(key), str) or not approval[key].strip()
                       for key in ("package_id", "integrity")):
                    return {"installed": False, "reason": "invalid_request_id"}
                if not isinstance(members, list) or len(members) < 2:
                    return {"installed": False, "reason": "invalid_request_id"}
                if any(not isinstance(name, str) or not name.strip() for name in members):
                    return {"installed": False, "reason": "invalid_request_id"}
                if len(set(members)) != len(members):
                    return {"installed": False, "reason": "invalid_request_id"}
                saved_scope = approval.get("evidence_scope")
                if not isinstance(saved_scope, dict):
                    return {"installed": False, "reason": "evidence_scope_changed_reconfirm"}
                try:
                    identity = CandidateEvidenceScope.resolve(
                        session_id, trusted_session_user(session_id), saved_scope.get("scope", ""),
                        saved_scope.get("source_refs"), flow_root=flow.store.root,
                    )
                except (TypeError, ValueError):
                    return {"installed": False, "reason": "evidence_scope_changed_reconfirm"}
                if identity.key != approval.get("evidence_scope_key"):
                    return {"installed": False, "reason": "evidence_scope_changed_reconfirm"}
                # Approvals written before sharing use the original session directory.
                storage_key = identity.key
                if "candidate_store_key" in approval:
                    storage_key = identity.storage_key
                    if approval["candidate_store_key"] != storage_key:
                        return {"installed": False, "reason": "evidence_scope_changed_reconfirm"}
                    shared_storage = storage_key != identity.key
                if request_id != candidate_request_id(recipe_id, recipe_version, session_id, storage_key):
                    return {"installed": False, "reason": "invalid_request_id"}
                try:
                    snapshot = member_snapshot(
                        skills_root, approval["members"], load_execution_disabled_skills(skills_dir=skills_root),
                    )
                except (OSError, ValueError):
                    return {"installed": False, "reason": "members_changed_reconfirm"}
                if snapshot != approval.get("member_snapshot"):
                    return {"installed": False, "reason": "members_changed_reconfirm"}
                package_id = approval["package_id"]
                integrity = approval["integrity"]
                flow = await self._skillpack_candidate_flow(flow, config, identity, storage_key=storage_key)
                if flow is None:
                    return {"installed": False, "reason": "evidence_changed_reconfirm"}
                await flow.start()
                if not flow.store.contains_evidence(approval.get("evidence_trace_ids", [])):
                    return {"installed": False, "reason": "evidence_changed_reconfirm"}
            previous = self._install_receipts.get(request_id)
            if previous is not None and previous.get("installed") is True:
                if flow is not None:
                    self._acknowledge_installed_candidate(
                        flow, recipe_id, recipe_version, shared_storage=shared_storage,
                    )
                return {**previous, "newly_installed": False, "replayed": True}
            self._install_receipts.pop(request_id, None)
            persisted = _read_install_receipt(flow.store.root.resolve(), request_id)
            if persisted is not None and persisted.get("installed") is True:
                self._install_receipts[request_id] = dict(persisted)
                self._acknowledge_installed_candidate(
                    flow, recipe_id, recipe_version, shared_storage=shared_storage,
                )
                return {**persisted, "newly_installed": False, "replayed": True}
            preparation = await flow.review_and_prepare_install(
                recipe_id,
                recipe_version=recipe_version,
            )
            package = preparation.package or {}
            actual_package_id = str(package.get("package_id") or "")
            actual_integrity = str(package.get("integrity") or "")
            if preparation.verdict != VERDICT_APPROVED:
                result = {
                    "installed": False,
                    "newly_installed": False,
                    "replayed": False,
                    "reason": preparation.verdict,
                    "details": list(preparation.reasons),
                    "recipe_id": recipe_id,
                    "recipe_version": recipe_version,
                    "request_id": request_id,
                }
                return result
            if package_id and package_id != actual_package_id:
                return {"installed": False, "reason": "package_id_mismatch"}
            if integrity and integrity != actual_integrity:
                return {"installed": False, "reason": "integrity_mismatch"}
            if not CapabilityPackager.verify_package_integrity(package):
                return {"installed": False, "reason": "invalid_integrity"}
            flow_root = flow.store.root.resolve()
            artifact_value = preparation.artifact_dir
            if not artifact_value:
                return {"installed": False, "reason": "missing_artifact"}
            artifact_path = Path(artifact_value)
            artifact_dir = artifact_path.resolve()
            expected_artifact_dir = (
                flow_root / "packages" / actual_package_id / "skill"
            ).resolve()
            if (
                artifact_dir != expected_artifact_dir
                or not artifact_dir.is_dir()
                or artifact_path.is_symlink()
            ):
                return {"installed": False, "reason": "invalid_artifact"}
            # Review awaits external work. Revalidate after it, under the same
            # inventory lock as all installation writers, before any recovery
            # or install can commit the user's previously confirmed candidate.
            with inventory_mutex(skills_root) if from_tool else nullcontext():
                if from_tool:
                    try:
                        current_identity = CandidateEvidenceScope.resolve(
                            session_id, trusted_session_user(session_id), saved_scope.get("scope", ""),
                            saved_scope.get("source_refs"), flow_root=source_flow.store.root,
                        )
                    except (TypeError, ValueError):
                        return {"installed": False, "reason": "evidence_scope_changed_reconfirm"}
                    if identity.key != current_identity.key:
                        return {"installed": False, "reason": "evidence_scope_changed_reconfirm"}
                    try:
                        snapshot = member_snapshot(
                            skills_root, approval["members"], load_execution_disabled_skills(skills_dir=skills_root),
                        )
                    except (OSError, ValueError):
                        return {"installed": False, "reason": "members_changed_reconfirm"}
                    if snapshot != approval.get("member_snapshot"):
                        return {"installed": False, "reason": "members_changed_reconfirm"}
                    if not flow.store.contains_evidence(approval.get("evidence_trace_ids", [])):
                        return {"installed": False, "reason": "evidence_changed_reconfirm"}
                recover = getattr(skill_manager, "recover_symphony_skill_install", None)
                installed = (
                    recover(
                        artifact_dir,
                        package_id=actual_package_id,
                        integrity=actual_integrity,
                    )
                    if callable(recover)
                    else None
                )
                if installed is None:
                    try:
                        installed = skill_manager.install_symphony_skill_artifact(
                            artifact_dir,
                            expected_root=flow_root,
                            package_id=actual_package_id,
                            integrity=actual_integrity,
                        )
                    except Exception as exc:  # noqa: BLE001
                        logger.warning(
                            "Symphony Skill install failed (%s)",
                            type(exc).__name__,
                        )
                        if getattr(exc, "code", "") == "SKILL_ALREADY_EXISTS":
                            return {"installed": False, "reason": "skill_already_exists"}
                        if getattr(exc, "code", "") in {
                            "SKILL_INVALID_METADATA",
                            "SKILL_INVALID_PACKAGE",
                        }:
                            return {
                                "installed": False,
                                "reason": "not_installable",
                                "details": [str(exc)],
                            }
                        return {"installed": False, "reason": "install_failed"}
            receipt = {
                "installed": bool(installed.get("success")),
                "newly_installed": bool(installed.get("success")),
                "replayed": False,
                "recipe_id": recipe_id,
                "recipe_version": recipe_version,
                "package_id": actual_package_id,
                "integrity": actual_integrity,
                "request_id": request_id,
                "skill": installed.get("skill"),
            }
            if receipt["installed"]:
                _save_install_receipt(flow_root, receipt)
                self._install_receipts[request_id] = dict(receipt)
                self._acknowledge_installed_candidate(
                    flow, recipe_id, recipe_version, shared_storage=shared_storage,
                )
            return receipt

    async def close(self) -> None:
        """Drain Flow and Graph workers and release the process runtime."""

        if self._close_task is None or self._close_task.done():
            self._closing = True
            self._close_task = asyncio.create_task(self._close_owned(), name="symphony-service-close")
            self._close_task.add_done_callback(self._consume_close_result)
        await asyncio.shield(self._close_task)

    async def _close_owned(self) -> None:
        from jiuwenswarm.runtime.symphony.skill_retrieval import SkillTaxonomyRuntime
        await SkillTaxonomyRuntime.cancel_all()
        build_task = self._active_build_task
        if build_task is not None and build_task is not asyncio.current_task() and not build_task.done():
            build_task.cancel()
            await asyncio.gather(build_task, return_exceptions=True)
        preparation, self._flow_start_task = self._flow_start_task, None
        self._flow_start_runtime = None
        if preparation is not None and not preparation.done():
            preparation.cancel()
            await asyncio.gather(preparation, return_exceptions=True)
        runtime, self._runtime = self._runtime, None
        self._runtime_key = None
        self._flow_started = False
        self._recovered_candidates = ()
        self._candidate_locks.clear()
        self._notified_candidates.clear()
        runtime_error: BaseException | None = None
        try:
            async with self._skillpack_candidate_lock:
                scopes = tuple(self._skillpack_candidate_flows.values())
                self._skillpack_candidate_flows.clear()
            operations = [flow.close() for flow in scopes]
            if runtime is not None:
                operations.append(runtime.aclose())
            results = await asyncio.gather(*operations, return_exceptions=True)
            runtime_error = next((result for result in results if isinstance(result, BaseException)), None)
        except BaseException as exc:
            runtime_error = exc
        finally:
            retired = tuple(self._retired_runtime_tasks)
            if retired:
                await asyncio.gather(*retired, return_exceptions=True)
            self._retired_runtime_tasks.clear()
            self._closing = False
        if runtime_error is not None:
            raise runtime_error

    @staticmethod
    def _consume_flow_start_result(task: asyncio.Task) -> None:
        if not task.cancelled() and task.exception() is not None:
            logger.warning("Symphony Flow preparation failed", exc_info=task.exception())

    @staticmethod
    def _consume_close_result(task: asyncio.Task) -> None:
        if not task.cancelled() and task.exception() is not None:
            logger.warning("Symphony service close failed", exc_info=task.exception())

    @staticmethod
    def _read_graph_artifact(graph_dir: Path) -> dict[str, Any]:
        """Read an existing graph without requiring an LLM client configuration."""

        config = load_symphony_config()
        if Path(config.storage.artifact_root) / "graph" != graph_dir:
            raise ValueError("Graph directory does not match the configured Symphony runtime")
        return SymphonyRuntime(None, config).orchestration.read().to_dict()

    async def _clear_active_build_task(self, task: asyncio.Task | None) -> None:
        async with self._build_guard:
            if self._active_build_task is task:
                self._active_build_task = None
                self._active_build_progress = None

    @staticmethod
    def _consume_background_build_result(task: asyncio.Task) -> None:
        """Consume unexpected task failures so background builds never leak them."""

        try:
            task.result()
        except asyncio.CancelledError:
            return
        except Exception:  # noqa: BLE001
            logger.exception("Background Skill Graph build failed")

    async def _repair_interrupted_build_state(self, graph_dir: Path) -> bool:
        async with self._build_guard:
            task = self._active_build_task
            if task is not None and not task.done():
                return False
            if task is not None:
                self._active_build_task = None
            repaired = await asyncio.to_thread(_repair_interrupted_build_log, graph_dir)
            return repaired


_SHARED_SERVICE: SwarmSymphonyService | None = None


def get_swarm_symphony_service() -> SwarmSymphonyService:
    global _SHARED_SERVICE
    if _SHARED_SERVICE is None:
        _SHARED_SERVICE = SwarmSymphonyService()
    return _SHARED_SERVICE


def set_swarm_symphony_service(service: SwarmSymphonyService | None) -> None:
    """Override/reset the process service for tests and controlled embedding."""

    global _SHARED_SERVICE
    _SHARED_SERVICE = service


def _graph_needs_build(status: dict[str, Any]) -> bool:
    if not bool(status.get("exists", False)):
        return True
    # A cancelled refresh must not be revived implicitly by the next ordinary
    # task.  Keep using the last atomically published graph until the user (or
    # an explicit refresh action) starts a new build.
    build_progress = status.get("build_progress")
    if isinstance(build_progress, dict) and build_progress.get("status") == "cancelled":
        return False
    if bool(status.get("stale", False)):
        return True
    for key in ("added_count", "changed_count", "removed_count"):
        try:
            if int(status.get(key) or 0) > 0:
                return True
        except (TypeError, ValueError):
            continue
    return False


def _scan_graph_skills(config: SymphonyConfig, skills_root: Path) -> dict[str, Path] | None:
    # Match the scanner options in Core's DirectoryInventory._scan_source.
    scan = config.capability.scan
    manifest = scan.manifest
    limits = scan.limits
    try:
        result = core_symphony.SkillFolderScanner(
            skills_root,
            parser=core_symphony.SkillManifestParser(
                max_manifest_bytes=manifest.max_manifest_bytes,
                max_frontmatter_depth=manifest.max_frontmatter_depth,
                max_frontmatter_items=manifest.max_frontmatter_items,
            ),
            max_depth=scan.max_depth,
            max_asset_files=limits.max_asset_files,
            max_asset_file_bytes=limits.max_asset_file_bytes,
            max_total_asset_bytes=limits.max_total_asset_bytes,
            max_scan_directories=limits.max_scan_directories,
            max_directory_entries=limits.max_directory_entries,
            max_entrypoints=limits.max_entrypoints,
            max_scan_asset_files=limits.max_scan_asset_files,
            max_scan_asset_bytes=limits.max_scan_asset_bytes,
            excluded_paths=(Path(config.storage.artifact_root),),
        ).scan()
    except Exception as exc:  # noqa: BLE001 - a failed scan cannot establish absence.
        code = getattr(exc, "code", None) or getattr(exc, "errno", None)
        logger.warning("Failed to scan installed skills for the web graph: %s (code=%s)", type(exc).__name__, code)
        return None
    error = next((item for item in result.diagnostics if item.severity == "error"), None)
    if error is not None:
        logger.warning("Incomplete skill inventory for the web graph: %s", error.code)
        return None
    return {skill.capability_id: Path(skill.metadata["entrypoint"]) for skill in result.capabilities}


def _web_graph_payload(
    artifact: dict[str, Any],
    *,
    graph_dir: Path,
    min_edge_confidence: float,
    disabled_skill_names: set[str] | list[str] | tuple[str, ...],
    skills_root: Path | None = None,
    installed_skills: dict[str, Path] | None = None,
) -> dict[str, Any]:
    """Adapt the public capability graph for the existing Skill Graph panel."""

    mixed = str(artifact.get("schema_version", "")).split(".", 1)[0] == "2"

    def artifact_ref(value: Any) -> str:
        return str(value or "") if mixed else _capability_id(value)

    skills_dir = Path(skills_root) if skills_root is not None else graph_dir.parent.parent / "skills"
    try:
        skillpacks = scan_skillpacks(skills_dir)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Failed to scan skillpacks for the web graph: %s", type(exc).__name__)
        skillpacks = []
    skillpack_ids = {definition.name for definition in skillpacks}

    skills = []
    web_skill_refs: dict[str, str] = {}
    web_node_refs: dict[str, str] = {}
    web_node_types: dict[str, str] = {}
    disabled_refs = {
        _normalize_capability_ref(value)
        for value in disabled_skill_names
        if _normalize_capability_ref(value)
    }
    excluded_ids: set[str] = set()
    for raw_capability in artifact.get("capabilities") or []:
        if not isinstance(raw_capability, dict):
            continue
        capability = dict(raw_capability)
        capability_id = artifact_ref(capability.get("capability_id") or capability.get("id"))
        if not capability_id:
            continue
        capability["id"] = capability_id
        capability_type = str(
            capability.get("capability_type") or capability.get("type") or "skill"
        )
        capability["type"] = capability_type
        layer = "expert" if capability_type == "expert" else "skill"
        artifact_id = f"{layer}:{capability_id}" if mixed else capability_id
        is_disabled = (
            _normalize_capability_ref(capability_id) in disabled_refs
            or _normalize_capability_ref(capability.get("name")) in disabled_refs
        )
        is_uninstalled = (
            installed_skills is not None
            and capability_type == "skill"
            and capability_id not in installed_skills
        )
        is_hidden = is_uninstalled or is_disabled or capability_id in skillpack_ids
        if capability_type != "expert" and is_hidden:
            excluded_ids.add(artifact_id)
            continue
        web_type = capability_type if capability_type in {"skill", "expert"} else "capability"
        web_ref = f"{web_type}:{capability_id}"
        web_node_refs[artifact_id] = web_ref
        web_node_types[artifact_id] = capability_type
        if capability_type != "expert":
            skills.append(capability)
            web_skill_refs[capability_id] = web_ref

    nodes: list[dict[str, Any]] = []
    for node in artifact.get("nodes") or []:
        if not isinstance(node, dict):
            continue
        capability_id = artifact_ref(node.get("id"))
        if capability_id in excluded_ids:
            continue
        web_node = dict(node)
        if capability_id in web_node_refs:
            web_node["id"] = web_node_refs[capability_id]
            web_node["type"] = web_node_types[capability_id]
        nodes.append(web_node)

    edges: list[dict[str, Any]] = []
    for edge in artifact.get("edges") or []:
        if not isinstance(edge, dict):
            continue
        source_id = artifact_ref(edge.get("source"))
        target_id = artifact_ref(edge.get("target"))
        if source_id in excluded_ids or target_id in excluded_ids:
            continue
        web_edge = dict(edge)
        web_edge["source"] = web_node_refs.get(
            source_id,
            str(edge.get("source") or ""),
        )
        web_edge["target"] = web_node_refs.get(
            target_id,
            str(edge.get("target") or ""),
        )
        edges.append(web_edge)

    graph = {"nodes": nodes, "edges": edges}

    # SkillPacks reference installed directory names, which can differ from graph IDs.
    skill_ids_by_directory = {
        entrypoint.parent.name: capability_id
        for capability_id, entrypoint in (installed_skills or {}).items()
        if len(entrypoint.parts) == 2
    }
    skillpack_nodes = []
    skillpack_edges = []
    skillpack_member_nodes = []
    for definition in skillpacks:
        skillpack_id = definition.name
        member_ids = list(definition.members)
        skillpack_node_id = f"pack:{skillpack_id}"
        description = definition.description or skillpack_id
        label_source = definition.display_name or skillpack_id
        label = label_source[:50] + "..." if len(label_source) > 50 else label_source
        try:
            execution_narrative = read_skillpack_section(skills_dir / skillpack_id, "Execution Process")
        except Exception as exc:  # noqa: BLE001
            logger.warning("Failed to read execution narrative for skillpack %s: %s", skillpack_id, type(exc).__name__)
            execution_narrative = ""
        skillpack_nodes.append({
            "id": skillpack_node_id,
            "type": "skill_pack",
            "label": label,
            "properties": {
                "pack_id": skillpack_id,
                "member_ids": member_ids,
                "description": description,
                "task_description": description,
                "execution_narrative": execution_narrative,
            },
        })
        for member_id in member_ids:
            if member_id in skillpack_ids:
                continue
            member_skill_id = member_id if installed_skills is None else skill_ids_by_directory.get(member_id)
            if member_skill_id is None:
                continue
            member_ref = web_skill_refs.get(member_skill_id)
            if not member_ref:
                member_ref = f"skill:{member_skill_id}"
                skillpack_member_nodes.append({
                    "id": member_ref,
                    "type": "skill",
                    "label": member_id,
                    "properties": {"id": member_skill_id, "name": member_id},
                })
            skillpack_edges.append({
                "source": skillpack_node_id,
                "target": member_ref,
                "type": "contains",
                "confidence": 1.0,
            })

    # Add member skills that are missing from the ordinary graph.
    existing_node_ids = {node.get("id") for node in nodes}
    for member_node in skillpack_member_nodes:
        if member_node["id"] not in existing_node_ids:
            nodes.append(member_node)
            existing_node_ids.add(member_node["id"])

    graph["pack_nodes"] = skillpack_nodes
    graph["pack_edges"] = skillpack_edges

    return {
        "success": True,
        "graph_dir": str(graph_dir),
        "graph_manifest": dict(artifact.get("config") or {}),
        "orchestration_min_edge_confidence": min_edge_confidence,
        "skills": skills,
        "graph": graph,
        "diagnostics": {"diagnostics": list(artifact.get("diagnostics") or [])},
    }


def _capability_id(value: Any) -> str:
    return str(value or "").removeprefix("skill:").removeprefix("capability:")


def _normalize_capability_ref(value: Any) -> str:
    return normalize_name_key(_capability_id(value))


def _resolve_orchestration_language(value: Any = None) -> str:
    language = str(value or "").strip().lower()
    if language == "zh":
        language = "cn"
    return language if language in {"cn", "en"} else "cn"


_BUILD_STAGE_LABELS = {
    "build_started": "构建技能关系图",
    "build_published": "技能关系图已发布",
    "build_reused": "复用现有技能关系图",
    "fingerprint.extract.progress": "提取技能指纹",
    "update.start": "开始构建技能总谱",
    "model.probe.start": "测试主模型连接",
    "model.probe.done": "主模型连接测试通过",
    "update.cancel_requested": "正在取消技能总谱构建",
    "update.cancelled": "技能总谱构建已取消",
    "scan.start": "扫描技能目录",
    "scan.done": "技能目录扫描完成",
    "diff.done": "计算技能变更",
    "fingerprint.reuse": "复用技能指纹",
    "fingerprint.parse.start": "解析技能指纹",
    "fingerprint.extract.start": "提取技能指纹",
    "fingerprint.normalize.start": "规范化技能指纹",
    "fingerprint.done": "技能指纹处理完成",
    "artifact.fingerprints.write.start": "写入技能指纹文件",
    "artifact.fingerprints.write.done": "技能指纹文件写入完成",
    "graph.build.start": "构建技能关系图",
    "graph.registry.start": "注册技能节点",
    "graph.registry.done": "技能节点注册完成",
    "graph.candidates.start": "生成候选关系",
    "graph.candidates.done": "候选关系生成完成",
    "graph.resolve.start": "解析候选关系",
    "graph.resolve.progress": "解析候选关系",
    "graph.resolve.done": "候选关系解析完成",
    "graph.materialize.start": "生成总谱结构",
    "graph.materialize.done": "总谱结构生成完成",
    "graph.lookup.start": "构建总谱检索结构",
    "graph.lookup.done": "总谱检索结构构建完成",
    "graph.build.done": "技能关系图构建完成",
    "artifact.graph.write.start": "写入总谱文件",
    "artifact.graph.write.done": "总谱文件写入完成",
    "state.write.start": "写入总谱状态",
    "state.write.done": "总谱状态写入完成",
    "update.failed": "总谱构建失败",
    "update.done": "总谱构建完成",
}


def _starting_build_progress() -> dict[str, Any]:
    return {
        "stage": "update.start",
        "label": _BUILD_STAGE_LABELS["update.start"],
        "percent": _BUILD_STAGE_PROGRESS["update.start"],
        "status": "running",
    }


_BUILD_STAGE_PROGRESS = {
    "build_started": 58,
    "build_published": 98,
    "build_reused": 98,
    "update.start": 3,
    "model.probe.start": 5,
    "model.probe.done": 7,
    "update.cancel_requested": 100,
    "update.cancelled": 100,
    "scan.start": 8,
    "scan.done": 14,
    "diff.done": 20,
    "artifact.fingerprints.write.start": 52,
    "artifact.fingerprints.write.done": 55,
    "graph.build.start": 58,
    "graph.registry.start": 63,
    "graph.registry.done": 65,
    "graph.candidates.start": 66,
    "graph.candidates.done": 70,
    "graph.resolve.start": 72,
    "graph.resolve.done": 84,
    "graph.materialize.start": 86,
    "graph.materialize.done": 88,
    "graph.lookup.start": 90,
    "graph.lookup.done": 92,
    "graph.build.done": 94,
    "artifact.graph.write.start": 95,
    "artifact.graph.write.done": 96,
    "state.write.start": 98,
    "state.write.done": 99,
    "update.failed": 100,
    "update.done": 100,
}


_BUILD_LOG_READ_CHUNK_BYTES = 64 * 1024


def _tail_lines(path: Path, limit: int) -> list[str]:
    """Read at most the last ``limit`` lines without loading the whole file."""
    with path.open("rb") as handle:
        handle.seek(0, os.SEEK_END)
        position = handle.tell()
        chunks: list[bytes] = []
        newline_count = 0
        # Keep one extra newline so the first decoded line can be dropped when
        # the chunk started in the middle of a line.
        while position > 0 and newline_count <= limit:
            read_size = min(_BUILD_LOG_READ_CHUNK_BYTES, position)
            position -= read_size
            handle.seek(position)
            chunk = handle.read(read_size)
            chunks.append(chunk)
            newline_count += chunk.count(b"\n")
        data = b"".join(reversed(chunks))
        if position > 0:
            first_newline = data.find(b"\n")
            if first_newline >= 0:
                data = data[first_newline + 1:]
        return data.decode("utf-8").splitlines()


def _compose_graph_status_payload(
    graph_payload: dict[str, Any],
    graph_dir: Path,
) -> dict[str, Any]:
    """Attach live build progress and failure details to a status response."""
    payload = deepcopy(graph_payload)
    payload.update(_build_log_payload(graph_dir))
    _prefer_build_failure_detail(payload)
    return payload


def _build_log_payload(graph_dir: Path | str, *, limit: int = 80) -> dict[str, Any]:
    resolved_graph_dir = Path(graph_dir)
    entries = _read_build_log(resolved_graph_dir, limit=limit)
    token_usage = _build_token_usage_payload(resolved_graph_dir, entries)
    build_progress = _build_progress(entries)
    if token_usage:
        build_progress["llm_token_usage"] = token_usage
    payload = {
        "build_log": entries,
        "build_progress": build_progress,
        "llm_token_usage": token_usage,
    }
    build_error = str(build_progress.get("detail") or "").strip()
    if build_progress.get("status") == "error" and build_error:
        payload["build_error"] = build_error
    return payload


def _read_build_log(graph_dir: Path, *, limit: int = 80) -> list[dict[str, Any]]:
    log_path = _build_log_path(graph_dir)
    if not log_path.is_file():
        return []
    line_limit = max(1, limit)
    try:
        lines = _tail_lines(log_path, line_limit)
    except OSError:
        return []
    entries: list[dict[str, Any]] = []
    for line in lines[-line_limit:]:
        try:
            payload = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(payload, dict) and payload.get("stage"):
            entries.append(_normalize_build_log_entry(payload))
    return entries


def _repair_interrupted_build_log(graph_dir: Path) -> bool:
    """Close an orphaned running log after its owning process has disappeared.

    Callers must hold the extension build guard and first rule out a live task.
    """
    if _build_progress(_read_build_log(graph_dir)).get("status") != "running":
        return False
    _BuildProcessLogger(_build_log_path(graph_dir)).record(
        "update.cancelled",
        reason="process_interrupted",
    )
    return True


def _normalize_build_log_entry(payload: dict[str, Any]) -> dict[str, Any]:
    stage = str(payload.get("stage") or "")
    entry = dict(payload)
    entry["stage"] = stage
    entry["label"] = _BUILD_STAGE_LABELS.get(stage, stage)
    _clamp_build_log_count(entry)
    return entry


def _clamp_build_log_count(entry: dict[str, Any]) -> None:
    if "current" not in entry or "total" not in entry:
        return
    try:
        total = int(entry.get("total") or 0)
        current = int(entry.get("current") or 0)
    except (TypeError, ValueError):
        return
    if total <= 0:
        return
    entry["total"] = total
    entry["current"] = max(0, min(current, total))


def _build_progress(entries: list[dict[str, Any]]) -> dict[str, Any]:
    if not entries:
        return {
            "stage": "idle",
            "label": "暂无构建日志",
            "percent": 0,
            "status": "idle",
        }
    latest = _latest_effective_build_log_entry(entries)
    stage = str(latest.get("stage") or "")
    status = "running"
    if stage == "update.done":
        status = "error" if latest.get("success") is False else "success"
    elif stage == "update.failed":
        status = "error"
    elif stage == "update.cancelled":
        status = "cancelled"
    current = latest.get("current")
    total = latest.get("total")
    if stage == "graph.resolve.progress":
        candidate_counts = _graph_resolve_candidate_counts(latest)
        if candidate_counts is not None:
            current, total = candidate_counts
    progress = {
        "stage": stage,
        "label": str(latest.get("label") or _BUILD_STAGE_LABELS.get(stage, stage)),
        "percent": _build_stage_percent(stage, latest, entries=entries),
        "status": status,
        "current": current,
        "total": total,
        "ts": latest.get("ts"),
    }
    if status == "error":
        detail = _build_failure_detail(latest)
        if detail:
            progress["detail"] = detail
        error = str(latest.get("error") or "").strip()
        if error:
            progress["error"] = error
    return progress


def _build_failure_detail(entry: dict[str, Any]) -> str:
    detail = str(entry.get("detail") or "").strip()
    if detail:
        return detail
    error = str(entry.get("error") or "").strip()
    if error:
        return f"Symphony 总谱构建失败: {error}"
    return _BUILD_STAGE_LABELS["update.failed"]


def _prefer_build_failure_detail(payload: dict[str, Any]) -> None:
    progress = payload.get("build_progress")
    if not isinstance(progress, dict) or progress.get("status") != "error":
        return
    detail = str(payload.get("build_error") or progress.get("detail") or "").strip()
    if detail:
        payload["detail"] = detail


def _latest_effective_build_log_entry(entries: list[dict[str, Any]]) -> dict[str, Any]:
    if not entries:
        return {}
    for entry in reversed(entries):
        if str(entry.get("stage") or "") in {
            "update.done",
            "update.failed",
            "update.cancelled",
        }:
            return entry
    return entries[-1]


def _build_token_usage_payload(
    graph_dir: Path, entries: list[dict[str, Any]]
) -> dict[str, Any]:
    status = _build_progress(entries).get("status")
    if status == "running":
        current = _current_token_usage_summary()
        if _has_token_usage(current):
            return current
        return {}

    try:
        artifact_dir = resolve_graph_artifact_dir(graph_dir)
    except (OSError, ValueError):
        artifact_dir = None
    for usage in (
        _read_manifest_token_usage(graph_dir),
        (
            _read_json_token_usage(artifact_dir / "llm_usage.json")
            if artifact_dir is not None
            else {}
        ),
        _read_json_token_usage(graph_dir / "llm_usage.json"),
    ):
        if _has_token_usage(usage):
            return usage

    return {}


def _current_token_usage_summary() -> dict[str, Any]:
    try:
        from jiuwenswarm.runtime.symphony.llm import get_llm_token_usage_summary

        usage = get_llm_token_usage_summary()
    except Exception:  # noqa: BLE001
        return {}
    return usage if isinstance(usage, dict) else {}


def _read_manifest_token_usage(graph_dir: Path) -> dict[str, Any]:
    try:
        payload = json.loads(
            (resolve_graph_artifact_dir(graph_dir) / "graph_manifest.json").read_text(
                encoding="utf-8"
            )
        )
    except (OSError, ValueError):
        return {}
    if not isinstance(payload, dict):
        return {}
    llm = payload.get("llm")
    if not isinstance(llm, dict):
        return {}
    usage = llm.get("token_usage")
    return usage if isinstance(usage, dict) else {}


def _read_json_token_usage(path: Path) -> dict[str, Any]:
    try:
        usage = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return usage if isinstance(usage, dict) else {}


def _has_token_usage(usage: dict[str, Any]) -> bool:
    total = usage.get("total")
    if not isinstance(total, dict):
        return False
    try:
        return int(total.get("total_tokens") or 0) > 0
    except (TypeError, ValueError):
        return False


def _build_stage_percent(
    stage: str,
    entry: dict[str, Any],
    *,
    entries: list[dict[str, Any]] | None = None,
) -> int:
    if stage == "graph.resolve.progress":
        return _graph_resolve_percent(entries or ())
    if stage == "fingerprint.done":
        return 48
    if stage.startswith("fingerprint."):
        return _progress_between(entry, start=24, end=48)
    return int(_BUILD_STAGE_PROGRESS.get(stage, 0))


def _graph_resolve_percent(
    entries: list[dict[str, Any]] | tuple[dict[str, Any], ...],
) -> int:
    """Advance relation progress only after a matcher batch has completed."""

    candidate_progress = []
    for candidate in entries:
        if candidate.get("stage") == "graph.resolve.progress":
            counts = _graph_resolve_candidate_counts(candidate)
            if counts is not None:
                candidate_progress.append(counts)
    if candidate_progress:
        current, total = max(candidate_progress, key=lambda item: item[0] / item[1])
        return _progress_between(
            {"current": current, "total": total},
            start=72,
            end=84,
        )

    completed: list[tuple[int, int]] = []
    for candidate in entries:
        if candidate.get("stage") != "graph.resolve.progress":
            continue
        if candidate.get("matcher_event") not in {"batch_done", "matching_done"}:
            continue
        try:
            current = int(candidate.get("current") or 0)
            total = int(candidate.get("total") or 0)
        except (TypeError, ValueError):
            continue
        if total > 0:
            completed.append((max(0, min(current, total)), total))

    if not completed:
        return 72
    current, total = max(completed, key=lambda item: item[0] / item[1])
    return _progress_between(
        {"current": current, "total": total},
        start=72,
        end=84,
    )


def _graph_resolve_candidate_counts(entry: dict[str, Any]) -> tuple[int, int] | None:
    try:
        current = int(entry.get("completed_candidate_count") or 0)
        total = int(entry.get("total_candidate_count") or 0)
    except (TypeError, ValueError):
        return None
    if total <= 0:
        return None
    return max(0, min(current, total)), total


def _progress_between(entry: dict[str, Any], *, start: int, end: int) -> int:
    try:
        current = int(entry.get("current") or 0)
        total = int(entry.get("total") or 0)
    except (TypeError, ValueError):
        return start
    if total <= 0:
        return start
    ratio = max(0.0, min(1.0, current / total))
    return int(round(start + (end - start) * ratio))


class _OrderedProgressDispatcher:
    """Serialize progress delivery and drain it before the tool returns."""

    def __init__(self, callback: ProgressCallback | None) -> None:
        self.callback = callback
        self.loop: asyncio.AbstractEventLoop | None = None
        self.queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
        self.worker: asyncio.Task[None] | None = None
        self._close_lock = asyncio.Lock()
        self._state_lock = Lock()
        self._accepting = False
        self._threadsafe_puts: set[ConcurrentFuture[None]] = set()

    def start(self) -> None:
        with self._state_lock:
            if self.callback is None or self.worker is not None:
                return
            self.loop = asyncio.get_running_loop()
            self.worker = self.loop.create_task(
                self._run(),
                name="symphony-build-progress",
            )
            self._accepting = True

    def enqueue(self, event: dict[str, Any]) -> None:
        try:
            running_loop = asyncio.get_running_loop()
        except RuntimeError:
            running_loop = None
        with self._state_lock:
            loop = self.loop
            if not self._accepting or self.worker is None or loop is None:
                return
            if running_loop is loop:
                self.queue.put_nowait(event)
                return
            put = self.queue.put(event)
            try:
                future = asyncio.run_coroutine_threadsafe(put, loop)
            except RuntimeError:
                put.close()
                logger.warning("Symphony progress event arrived after loop shutdown")
                return
            self._threadsafe_puts.add(future)
        future.add_done_callback(self._forget_threadsafe_put)

    async def close(self) -> None:
        async with self._close_lock:
            try:
                await self._close_locked()
            except BaseException:
                await self._abort_locked()
                raise

    async def abort(self) -> None:
        """Stop progress delivery immediately and reclaim all owned work."""

        async with self._close_lock:
            await self._abort_locked()

    async def shutdown_now(self) -> None:
        """Alias for callers that prefer explicit shutdown terminology."""

        await self.abort()

    async def _close_locked(self) -> None:
        with self._state_lock:
            worker = self.worker
            self._accepting = False
            pending_puts = tuple(self._threadsafe_puts)
        if worker is None:
            return
        for future in pending_puts:
            try:
                await asyncio.wrap_future(future)
            except asyncio.CancelledError:
                current = asyncio.current_task()
                if current is not None and current.cancelling():
                    raise
                logger.warning("Symphony threaded progress delivery cancelled")
            except Exception:  # noqa: BLE001
                logger.warning(
                    "Symphony threaded progress delivery failed",
                    exc_info=True,
                )
        await self.queue.join()
        self.queue.put_nowait(None)
        await worker
        with self._state_lock:
            self.worker = None
            self._threadsafe_puts.clear()

    async def _abort_locked(self) -> None:
        with self._state_lock:
            worker = self.worker
            self._accepting = False
            pending_puts = tuple(self._threadsafe_puts)
        for future in pending_puts:
            future.cancel()
        if worker is not None and not worker.done():
            worker.cancel("symphony.progress.abort")
        for future in pending_puts:
            try:
                await asyncio.wrap_future(future)
            except BaseException:
                pass
        if worker is not None:
            try:
                await worker
            except BaseException:
                pass
        while True:
            try:
                self.queue.get_nowait()
            except asyncio.QueueEmpty:
                break
            else:
                self.queue.task_done()
        with self._state_lock:
            self.worker = None
            self._threadsafe_puts.clear()

    def _forget_threadsafe_put(self, future: ConcurrentFuture[None]) -> None:
        with self._state_lock:
            self._threadsafe_puts.discard(future)

    async def _run(self) -> None:
        while True:
            event = await self.queue.get()
            try:
                if event is None:
                    return
                result = self.callback(event) if self.callback is not None else None
                if inspect.isawaitable(result):
                    await result
            except asyncio.CancelledError:
                current = asyncio.current_task()
                if current is not None and current.cancelling():
                    raise
                logger.warning("Symphony progress callback cancelled")
            except Exception:  # noqa: BLE001
                logger.warning("Symphony progress callback failed", exc_info=True)
            finally:
                self.queue.task_done()


class _BuildProcessLogger:
    def __init__(
        self,
        path: Path,
        *,
        progress: _OrderedProgressDispatcher | None = None,
    ) -> None:
        self.path = path
        self.progress = progress

    def reset(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text("", encoding="utf-8")

    def record(self, stage: str, **details: Any) -> None:
        payload = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "stage": stage,
            **details,
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(payload, ensure_ascii=False, default=str) + "\n")
        logger.info("[SymphonyBuild] %s: %s", stage, _compact_details(details))
        if self.progress is not None:
            self.progress.enqueue({"event": stage, **details})


def _compact_details(details: dict[str, Any]) -> str:
    if not details:
        return "{}"
    rendered = json.dumps(details, ensure_ascii=False, default=str)
    return rendered if len(rendered) <= 500 else rendered[:497] + "..."
