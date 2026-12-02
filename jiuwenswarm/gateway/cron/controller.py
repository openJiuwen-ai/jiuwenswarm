from __future__ import annotations

import asyncio
import logging
from functools import wraps


from datetime import datetime, timedelta
from typing import Any, ClassVar, List
from zoneinfo import ZoneInfo

from openjiuwen.core.foundation.tool import LocalFunction, Tool, ToolCard

from jiuwenswarm.common.model_errors import MODEL_SELECTION_NOT_FOUND, ModelSelectionError
from jiuwenswarm.common.model_selection import ModelSelection
from jiuwenswarm.common.work_mode import EXECUTION_WORK_MODES
from jiuwenswarm.gateway.cron.cron_expr import normalize_cron_expr
from jiuwenswarm.gateway.cron.models import (
    CRON_JOB_DESCRIPTION_MAX_LENGTH,
    CRON_JOB_NAME_MAX_LENGTH,
    CRON_MODEL_SOURCE_CONFIG,
    CRON_MODEL_SOURCE_LOGIN,
    CronTargetChannel,
    cron_job_metadata,
    cron_job_modes_for_tools,
    is_valid_target_channel_id,
    normalize_cron_job_mcp,
    normalize_cron_job_mode,
    normalize_target_channel_id,
    resolve_cron_model,
)
from jiuwenswarm.gateway.cron.proactive_cron_sync import PROACTIVE_JOB_ID
from jiuwenswarm.gateway.cron.scheduler import CronSchedulerService, _cron_next_push_dt
from jiuwenswarm.gateway.cron.store_base import CronJobStoreBackend
from jiuwenswarm.common.scheduled_task_policy import is_scheduled_task_supported
from jiuwenswarm.runtime.cron.cron_job_mutations import cron_write_time_left, parse_cron_model_selection


# 列表/调度等批量路径查询"项目准入"闸门时的最大并发数。
_GATE_QUERY_CONCURRENCY = 8
_MODEL_LOOKUP_TIMEOUT_SEC = 10.0


def _login_credential_ref_from_session(auth_session: str) -> str:
    """从服务端登录会话取华为账号身份，派生登录免费模型的凭据句柄绑定。

    项目自身的路由 user_id（Web URL/localStorage）与华为账号登录是两套独立
    用户体系，登录凭据按华为账号 openid 登记、两者没有映射——绑定只能来自
    创建请求连接上的登录会话（``_auth_session``，由 web handler 注入）。
    没有可用会话时明确拒绝，不留一个到点必失败的任务。
    """
    from jiuwenswarm.common.auth.login_credentials import credential_ref_for_user
    from jiuwenswarm.common.auth.service import ModelAuthRequired, live_session

    try:
        session = live_session(auth_session or None, allow_refresh=False)
    except ModelAuthRequired as exc:
        raise ValueError(
            "该模型需要登录华为账号后使用（未登录或登录已过期），请登录后重试"
        ) from exc
    return credential_ref_for_user(session.user_id)


def _resolve_cron_model(
    raw: Any, zen_entries: list[dict[str, Any]] | None
) -> tuple[str | None, str]:
    """解析 cron 模型名；AgentOS 的模型配置在用户沙箱侧，本进程按沙箱已校验的名字原样接受。"""
    from jiuwenswarm.common.agentos_runtime import is_agentos_runtime

    if is_agentos_runtime():
        logging.getLogger(__name__).info(
            "[cron] accept agent-validated model %r", raw
        )
        return str(raw or "").strip() or None, CRON_MODEL_SOURCE_CONFIG
    return resolve_cron_model(raw, zen_entries=zen_entries)


def _serialize_mutation(method):
    """Keep project fencing/cleanup and cron creation in one admission order."""

    @wraps(method)
    async def serialized(self, *args, **kwargs):
        remaining = cron_write_time_left(kwargs.get("write_deadline_at"))
        try:
            async with asyncio.timeout(remaining):
                await self.mutation_lock.acquire()
        except TimeoutError as exc:
            raise TimeoutError("cron command expired before saving") from exc
        try:
            return await method(self, *args, **kwargs)
        finally:
            self.mutation_lock.release()

    return serialized


class CronController:
    """High-level cron API used by WebChannel handlers. Singleton."""

    _instance: ClassVar[CronController | None] = None

    def __init__(self, *, store: CronJobStoreBackend, scheduler: CronSchedulerService) -> None:
        self._store = store
        self._scheduler = scheduler
        if not hasattr(scheduler, "_lifecycle_mutation_lock"):
            scheduler._lifecycle_mutation_lock = asyncio.Lock()
        self.mutation_lock = scheduler._lifecycle_mutation_lock
        self._target_channel: CronTargetChannel | None = None
        self._agent_client: Any = None
        # 准入闸门是跨进程 RPC,列表时按项目去重后并发查询,这里限制并发上限,
        # 避免任务/项目很多时一次性打出上百个请求。
        self._gate_concurrency = asyncio.Semaphore(_GATE_QUERY_CONCURRENCY)

    async def _gate_allowed(self, project_id: str | None, user_id: str | None) -> bool:
        async with self._gate_concurrency:
            return await self._scheduler.project_execution_allowed(project_id, user_id)

    @property
    def store(self) -> CronJobStore:
        """The underlying cron job store."""
        return self._store

    @property
    def scheduler(self) -> CronSchedulerService:
        """The underlying cron scheduler service."""
        return self._scheduler

    def is_session_processing(self, session_id: str, user_id: str | None = None) -> bool:
        """Return active cron execution state scoped to the session's owner."""
        return self._scheduler.is_session_processing(session_id, user_id=user_id)

    async def finish_cancelled_session_runs(self, session_id: str, user_id: str | None = None) -> int:
        """Release this owner's cron waiters after confirmed backend cancellation."""
        return await self._scheduler.finish_cancelled_session_runs(session_id, user_id=user_id)

    def set_target_channel(self, channel: CronTargetChannel) -> None:
        self._target_channel = channel

    def bind_agent_client(self, agent_client: Any) -> None:
        """Keep the Gateway client used to read AgentServer's Zen cache."""
        self._agent_client = agent_client

    async def _zen_entries(self) -> list[dict[str, Any]]:
        client = self._agent_client
        if client is None:
            return []
        from jiuwenswarm.gateway.zen_query import fetch_zen_free_model_rows

        return await fetch_zen_free_model_rows(client)

    async def _resolve_selected_model_name(
        self, selection: ModelSelection, user_id: str, *, timeout_seconds: float,
    ) -> str:
        from jiuwenswarm.common.schema.message import ReqMethod
        from jiuwenswarm.gateway.routing.e2a_proxy import fetch_agent_unary, is_agentos_routing_client

        if is_agentos_routing_client(self._agent_client):
            # Config RPCs are routed to the job owner, just like its execution.
            ok, payload = await fetch_agent_unary(
                agent_client=self._agent_client, req_method=ReqMethod.MODELS_GET,
                params={"model_id": selection.id, "include_api_key": False},
                session_id=None, user_id=user_id or None,
                channel_id="web", label="cron.model_selection", timeout_seconds=timeout_seconds,
            )
            if not ok:
                raise ModelSelectionError(payload["code"], payload["error"])
            model = payload.get("model") or {}
            model_name = str((model.get("model_client_config") or {}).get("model_name") or "").strip()
            if model.get("model_id") != selection.id or not model_name:
                raise ModelSelectionError(MODEL_SELECTION_NOT_FOUND, f"unavailable model_id {selection.id!r}")
            return model_name

        from jiuwenswarm.gateway.embedded.runtime.model_routing_registry import ModelSelectionResolver

        return ModelSelectionResolver().resolve(selection).model_name

    async def _prepare_model_fields(
        self, fields: dict[str, Any], user_id: str, write_deadline_at: float | None,
    ) -> None:
        # Login identity comes from the authenticated channel or originating turn.
        auth_session = str(fields.pop("_auth_session", "") or "").strip()
        remaining = cron_write_time_left(write_deadline_at)
        timeout = min(remaining, _MODEL_LOOKUP_TIMEOUT_SEC) if remaining is not None else _MODEL_LOOKUP_TIMEOUT_SEC
        raw_selection = fields.get("model_selection")
        if raw_selection is not None:
            selection = parse_cron_model_selection(raw_selection)
            fields["model_name"] = await self._resolve_selected_model_name(
                selection, user_id, timeout_seconds=timeout,
            )
            fields["model_selection"] = selection.model_dump()
            fields["credential_ref"] = ""
        elif "model_name" in fields:
            zen_entries = []
            if fields["model_name"]:
                try:
                    async with asyncio.timeout(timeout):
                        zen_entries = await self._zen_entries()
                except TimeoutError:
                    cron_write_time_left(write_deadline_at)
            model_name, source = _resolve_cron_model(fields["model_name"], zen_entries)
            fields["model_name"] = model_name
            fields["credential_ref"] = (
                _login_credential_ref_from_session(auth_session) if source == CRON_MODEL_SOURCE_LOGIN else ""
            )

    async def _require_project_execution(
        self, project_id: str | None, user_id: str, write_deadline_at: float | None,
    ) -> None:
        remaining = cron_write_time_left(write_deadline_at)
        try:
            async with asyncio.timeout(remaining):
                allowed = await self._scheduler.project_execution_allowed(project_id, user_id)
        except TimeoutError as exc:
            raise TimeoutError("cron project execution check timed out before saving") from exc
        if not allowed:
            raise ValueError("OPERATION_IN_PROGRESS: project execution is blocked")

    @classmethod
    def get_instance(
        cls,
        *,
        store: CronJobStoreBackend | None = None,
        scheduler: CronSchedulerService | None = None,
    ) -> CronController:
        """Return the singleton instance.

        On first call, store and scheduler are required to create the instance.
        On subsequent calls, both can be omitted to get the existing instance.

        Args:
            store: Required only on first call.
            scheduler: Required only on first call.

        Returns:
            The singleton CronController.

        Raises:
            RuntimeError: If instance not yet initialized and store/scheduler not provided.
        """
        if cls._instance is not None:
            return cls._instance
        if store is None or scheduler is None:
            raise RuntimeError(
                "CronController not initialized. Call get_instance(store=..., scheduler=...) first."
            )
        cls._instance = cls(store=store, scheduler=scheduler)
        return cls._instance

    @classmethod
    def reset_instance(cls) -> None:
        """Reset the singleton. For testing only."""
        cls._instance = None

    @staticmethod
    def _validate_schedule(*, cron_expr: str, timezone: str) -> None:
        tz = ZoneInfo(timezone)
        base = datetime.now(tz=tz)
        _ = _cron_next_push_dt(cron_expr, base)

    _DESCRIPTION_TIME_KEYWORDS = (
        "每天",
        "每周",
        "每月",
        "上午",
        "下午",
        "早上",
        "晚上",
        "凌晨",
    )

    def _normalize_targets(self, raw: Any) -> str:
        """将 targets 规范为 CronTargetChannel 枚举值。"""
        raw_s = str(raw or "").strip()
        if self._target_channel is None and not raw_s:
            raise ValueError("targets is required when target_channel is not set")
        if not raw_s:
            target = normalize_target_channel_id(self._target_channel.value)
        else:
            if not is_valid_target_channel_id(raw_s):
                raise ValueError(
                    "targets must be one of tui/web/feishu/dingtalk/whatsapp/wecom/wechat"
                    " or feishu_enterprise:<app_id>"
                )
            target = normalize_target_channel_id(raw_s)
        if not is_scheduled_task_supported(target):
            raise ValueError(f"targets does not support scheduled tasks: {target}")
        return target

    @classmethod
    def _normalize_description(cls, description: str, name: str) -> str:
        """若 description 含时间/频率用语且 name 为纯任务，则只保留任务内容（用 name）。"""
        description = (description or "").strip()
        name = (name or "").strip()
        if not name:
            return description
        if not any(kw in description for kw in cls._DESCRIPTION_TIME_KEYWORDS):
            return description
        if name in description or description.endswith(name):
            return name
        return description

    @staticmethod
    def _routing_session_id(targets: str, raw: Any) -> str | None:
        """Accept session_id for all channels; feishu_enterprise requires SessionMap format."""
        targets_s = str(targets or "").strip()
        raw_s = str(raw or "").strip() if isinstance(raw, str) else ""
        if not raw_s:
            return None
        if targets_s.startswith("feishu_enterprise:"):
            if "::" not in raw_s:
                return None
            parts = raw_s.split("::")
            if len(parts) < 3 or parts[0] != "feishu":
                return None
            return raw_s
        return raw_s

    async def list_jobs(self, user_id: str | None = None) -> list[dict[str, Any]]:
        """List jobs, optionally scoped to one owner.

        ``user_id`` is applied before admission is queried.  Admission is a
        cross-process RPC routed by the job owner's ``user_id``, so querying it
        for other owners both delays this caller and may cold-start (or abort
        the cold start of) another user's sandbox.  ``None``/empty keeps the
        legacy all-owner behavior for callers without an identity.
        """
        jobs = await self._store.list_jobs()
        owner = str(user_id or "").strip()
        if owner:
            # 先按属主过滤再打闸门:闸门按任务属主路由到其沙箱,过滤前全量
            # 查询会让本请求替其他用户承担冷启动和 10s 超时。
            jobs = [
                job
                for job in jobs
                if str(getattr(job, "user_id", "") or "").strip() == owner
            ]
        # project_execution_allowed 是一次跨进程 RPC。同项目多任务共享同一
        # (project_id, user_id) 判定:去重后并发查询,避免把一次列表请求
        # 放大成逐任务串行 N 次往返(每个 10s 超时)。
        # 同项目同属主共享一次判定;用有序列表而非集合,避免依赖集合迭代顺序
        # 与 gather 结果逐一对应。
        keys = list(dict.fromkeys((job.project_id, job.user_id) for job in jobs))
        if not keys:
            return []
        verdicts = await asyncio.gather(
            *(self._gate_allowed(pid, uid) for pid, uid in keys)
        )
        allowed = dict(zip(keys, verdicts))
        return [
            job.to_dict()
            for job in jobs
            if allowed[(job.project_id, job.user_id)]
        ]

    @_serialize_mutation
    async def hide_project_jobs(self, project_id: str, *, commit=None) -> dict:
        """项目移除(隐藏)时停止其下全部定时任务:停用 + 取消在途执行。

        不按 user_id 过滤:项目不是用户私有资源,「项目隐藏 ⇒ 其下任务全部
        停用」是不变量。若按操作者过滤,其他属主的任务会保持 enabled,项目
        恢复后直接回到触发状态,违背「恢复后默认停止」。任务记录原样保留,
        恢复项目后默认保持停用,由用户手动重新启用。

        返回的 stopped_cron_jobs 是项目下任务总数(含移除前已停用的),
        并非本次实际停用的数量。
        """
        # Keep admission closed until the AgentServer commits hidden=True.
        self._scheduler.close_project_admission(project_id)
        enabled_job_ids: list[str] = []
        try:
            jobs = [job for job in await self._store.list_jobs() if job.project_id == project_id]
            enabled_job_ids = [job.id for job in jobs if job.enabled]
            disable = getattr(self._store, "disable_project_jobs", None)
            if callable(disable):
                await disable(project_id)
            else:
                for job in jobs:
                    if job.enabled:
                        await self._store.update_job(job.id, {"enabled": False})
            await self._scheduler.reload()
            await self._scheduler.stop_project_runs(project_id)
            if commit is not None:
                await commit()
            return {"stopped_cron_jobs": len(jobs)}
        except Exception:
            # A rejected AgentServer commit must not leave visible-project jobs
            # disabled. Restore only jobs that were enabled before this attempt.
            try:
                for job_id in enabled_job_ids:
                    await self._store.update_job(job_id, {"enabled": True})
                if enabled_job_ids:
                    await self._scheduler.reload()
            except Exception:
                logging.getLogger(__name__).exception(
                    "failed to restore cron jobs after project remove failure: %s",
                    project_id,
                )
                raise
            raise
        finally:
            self._scheduler.reopen_project_admission(project_id)

    async def get_job(self, job_id: str) -> dict[str, Any] | None:
        job = await self._store.get_job(job_id)
        return job.to_dict() if job else None

    @staticmethod
    def job_metadata() -> dict[str, Any]:
        return cron_job_metadata()

    async def create_job(
        self, params: dict[str, Any], *, write_deadline_at: float | None = None,
    ) -> dict[str, Any]:
        params = dict(params or {})
        user_id = str(params.get("user_id") or "").strip()
        params.setdefault("model_name", None)
        await self._prepare_model_fields(params, user_id, write_deadline_at)
        return await self._create_job(params, user_id, write_deadline_at=write_deadline_at)

    @_serialize_mutation
    async def _create_job(
        self, params: dict[str, Any], user_id: str, *, write_deadline_at: float | None,
    ) -> dict[str, Any]:
        cron_write_time_left(write_deadline_at)
        # This marker is set only by the AgentServer-to-Gateway path after the
        # project has been resolved against the user's AgentServer directory.
        # Do not persist it with the job payload.
        allow_unresolved_project_id = bool(
            params.pop("_agentos_project_binding_verified", False)
        )
        name = str(params.get("name") or "").strip()
        cron_expr = normalize_cron_expr(str(params.get("cron_expr") or "").strip())
        timezone = (
            str(params.get("timezone") or "Asia/Shanghai").strip() or "Asia/Shanghai"
        )
        enabled = bool(params.get("enabled", True))
        description = str(params.get("description") or "")
        wake_offset_seconds = params.get("wake_offset_seconds", None)
        raw_targets = params.get("targets")
        mode = params.get("mode")
        if mode is not None and str(mode).strip():
            mode = normalize_cron_job_mode(mode)
        else:
            mode = None
        # proactive.tick 是主动推荐开关自动维护的内部模式（proactive_cron_sync
        # 以固定 id 注册）：用户路径创建同模式任务会被后端 mode 保护拒绝启停/
        # 删除，而前端只按固定 id 识别系统任务，导致任务永远停不掉（#5128）。
        if (
            mode == "proactive.tick"
            and str(params.get("id") or "").strip() != PROACTIVE_JOB_ID
        ):
            raise ValueError(
                "proactive.tick 是系统内部模式，由设置→主动推荐开关自动维护，不能手动创建"
            )
        # mcp：会话级 MCP 选择，随 job 落库；调度执行时注入 chat.send 的
        # ``mcp`` 字段走 AgentServer 的 reconcile_session_mcp。只做类型
        # 规范化（strip/去空/去重），不校验存在性（断连后 job 应降级运行）。
        mcp = normalize_cron_job_mcp(params.get("mcp"))

        targets = self._normalize_targets(raw_targets)

        self._validate_schedule(cron_expr=cron_expr, timezone=timezone)
        description = self._normalize_description(description, name)

        routing_sid = self._routing_session_id(targets, params.get("session_id"))
        chat_type = params.get("chat_type")
        delete_after_run = params.get("delete_after_run")
        timeout_seconds = params.get("timeout_seconds")
        # work_mode 解析(严格校验:非法值由 resolve_request_work_mode 返回 BAD_REQUEST);
        # 默认值按 controller 目标通道推断(tui→code,web/未设置→work)
        from jiuwenswarm.gateway.embedded.runtime.session.work_mode import (
            resolve_request_work_mode,
        )

        default_channel = (
            self._target_channel.value if self._target_channel is not None else "web"
        )
        work_mode, mode_err = resolve_request_work_mode(params, default_channel)
        if mode_err is not None:
            raise ValueError(f"invalid work_mode: {params.get('work_mode')!r}")
        # project_id / project_dir → project_id 解析(设计文档 §6.1 + work_mode 隔离):
        # 优先接受显式 project_id(修改计划 §5 链路 A,与 CronTools 保持一致):
        # 1. 默认项目 ID(default/default_code)→ 直接使用,按 project_id 映射 work_mode
        # 2. 真实 project_id → 校验存在且未隐藏,从 Project 记录注入精确 work_mode
        # 3. 无显式 project_id → 按 (work_mode, project_dir) 解析可见项目,
        #    匹配不到(含命中隐藏项目 / 无命中)归默认项目
        # 非绝对路径抛 ValueError → BAD_REQUEST
        # AgentOS 多用户时，此绑定已由目标 AgentServer 完成。Gateway 必须把该
        # 结果作为不透明值持久化，绝不能再探测部署侧 project_store：即使两边
        # 恰好存在同 ID 项目，也会造成 work_mode 被错误覆盖。
        raw_project_id = str(params.get("project_id") or "").strip()
        project_dir_raw = params.get("project_dir")
        project_dir_val = (
            str(project_dir_raw).strip()
            if isinstance(project_dir_raw, str) and project_dir_raw.strip()
            else ""
        )
        if allow_unresolved_project_id:
            # The marker is only injected after AgentServer-side validation.
            # Do not import or read the Gateway-local project store on this path.
            resolved_project_id = raw_project_id
            caller_work_mode = str(params.get("work_mode") or "").strip()
            if caller_work_mode in ("code", "work"):
                work_mode = caller_work_mode
        else:
            from jiuwenswarm.gateway.embedded.runtime.session.project_store import (
                resolve_cron_project_binding,
            )

            binding = resolve_cron_project_binding(
                raw_project_id, project_dir_val, work_mode
            )
            if binding.error is not None:
                raise ValueError(binding.error)
            resolved_project_id = binding.project_id
            work_mode = binding.work_mode
        if work_mode not in EXECUTION_WORK_MODES:
            raise ValueError(f"cron is not supported for work_mode: {work_mode!r}")
        app_id = str(params.get("app_id") or "").strip()
        await self._require_project_execution(resolved_project_id, user_id, write_deadline_at)
        cron_write_time_left(write_deadline_at)
        job = await self._store.create_job(
            job_id=str(params.get("id") or "").strip() or None,
            name=name,
            cron_expr=cron_expr,
            timezone=timezone,
            enabled=enabled,
            wake_offset_seconds=int(wake_offset_seconds)
            if wake_offset_seconds is not None
            else None,
            description=description,
            targets=targets,
            session_id=routing_sid,
            chat_type=chat_type,
            mode=mode,
            delete_after_run=delete_after_run,
            timeout_seconds=timeout_seconds,
            project_id=resolved_project_id,
            model_name=params["model_name"],
            model_selection=params.get("model_selection"),
            mcp=mcp,
            app_id=app_id,
            work_mode=work_mode,
            user_id=user_id,
            credential_ref=params["credential_ref"],
            write_deadline_at=write_deadline_at,
        )
        await self._scheduler.reload()
        return job.to_dict()

    async def update_job(
        self, job_id: str, patch: dict[str, Any], *, write_deadline_at: float | None = None,
    ) -> dict[str, Any]:
        patch = dict(patch or {})
        cron_write_time_left(write_deadline_at)
        model_owner = None
        if patch.get("model_selection") is not None:
            existing = await self._store.get_job(job_id)
            if existing is None:
                raise KeyError("job not found")
            model_owner = existing.user_id
        await self._prepare_model_fields(patch, model_owner or "", write_deadline_at)
        return await self._update_job(job_id, patch, model_owner, write_deadline_at=write_deadline_at)

    @_serialize_mutation
    async def _update_job(
        self, job_id: str, patch: dict[str, Any], model_owner: str | None, *, write_deadline_at: float | None,
    ) -> dict[str, Any]:
        cron_write_time_left(write_deadline_at)
        allow_unresolved_project_id = bool(
            patch.pop("_agentos_project_binding_verified", False)
        )
        if "mode" in patch:
            patch["mode"] = normalize_cron_job_mode(patch.get("mode"))
            # 同 create_job：内部模式只随 proactive_cron_sync 注册，不允许把
            # 既有任务改写成 proactive.tick（#5128）。
            if patch["mode"] == "proactive.tick":
                raise ValueError(
                    "proactive.tick 是系统内部模式，由设置→主动推荐开关自动维护，不能手动修改"
                )
        existing = await self._store.get_job(job_id)
        if existing is None or (model_owner is not None and existing.user_id != model_owner):
            raise KeyError("job not found")
        if "mcp" in patch:
            # 显式传 null/[] 归 None（清除选择，执行时回到全局默认集）。
            patch["mcp"] = normalize_cron_job_mcp(patch.get("mcp"))
        if "targets" in patch:
            patch["targets"] = self._normalize_targets(patch["targets"])
        if "cron_expr" in patch:
            patch["cron_expr"] = normalize_cron_expr(str(patch["cron_expr"]).strip())
        if "cron_expr" in patch or "timezone" in patch:
            cron_expr = str(patch.get("cron_expr") or existing.cron_expr).strip()
            timezone = str(patch.get("timezone") or existing.timezone).strip()
            self._validate_schedule(cron_expr=cron_expr, timezone=timezone)
        if "description" in patch:
            name = str(patch.get("name") or existing.name or "").strip()
            patch["description"] = self._normalize_description(
                str(patch.get("description") or ""), name
            )

        # work_mode / project_id / project_dir 重解析(共享 helper):
        # 与 cron_tools.py update_job 共用同一 ``resolve_cron_job_patch``,
        # 确保 Web RPC 与 AgentTool 两条链路逻辑一致。
        # 仅 AgentServer 已校验过的多用户请求可跳过 Gateway 本地反查；单用户仍须
        # 因无效 project_id 明确失败，避免把失效 ID 写入定时任务。
        from jiuwenswarm.common.work_mode import DEFAULT_WEB_WORK_MODE

        caller_work_mode = str(patch.get("work_mode") or "").strip()
        if allow_unresolved_project_id:
            # AgentServer has already resolved this project in the user's
            # injected directory.  Never look up the deployment-side project
            # table here: a colliding ID must not influence the stored job.
            patch["work_mode"] = (
                caller_work_mode
                if caller_work_mode in ("code", "work")
                else (existing.work_mode or DEFAULT_WEB_WORK_MODE)
            )
        else:
            from jiuwenswarm.gateway.embedded.runtime.session.project_store import (
                resolve_cron_job_patch,
            )

            resolve_cron_job_patch(
                patch,
                existing_work_mode=existing.work_mode or "",
                channel_id="web",
            )

        final_targets = str(patch.get("targets") or existing.targets).strip()
        if "session_id" in patch:
            patch["session_id"] = self._routing_session_id(
                final_targets, patch.get("session_id")
            )
        elif "targets" in patch:
            patch["session_id"] = self._routing_session_id(
                final_targets, existing.session_id
            )

        if patch.get("enabled") or any(
            key in patch for key in ("project_id", "project_dir")
        ):
            await self._require_project_execution(
                patch.get("project_id", existing.project_id), existing.user_id, write_deadline_at,
            )
        cron_write_time_left(write_deadline_at)
        job = await self._store.update_job(
            job_id, patch, model_selection_verified=model_owner is not None, write_deadline_at=write_deadline_at,
        )
        await self._scheduler.reload()
        return job.to_dict()

    async def delete_job(
        self, job_id: str, *, force: bool = False, delete_sessions: bool = True
    ) -> bool:
        existing = await self._store.get_job(job_id)
        if existing is None:
            return False
        if not force and str(getattr(existing, "mode", "") or "").strip().lower() == "proactive.tick":
            return await self._store.delete_job(job_id)
        if delete_sessions:
            if existing.enabled:
                await self._store.update_job(job_id, {"enabled": False})
                await self._scheduler.reload()
            await self._scheduler.stop_job_runs(job_id)
            await self._scheduler.delete_cron_sessions(job_id, existing.user_id)
        deleted = await self._store.delete_job(job_id, force=force)
        if deleted:
            await self._scheduler.reload()
        return deleted

    @_serialize_mutation
    async def toggle_job(self, job_id: str, enabled: bool) -> dict[str, Any]:
        existing = await self._store.get_job(job_id)
        if existing is None:
            raise KeyError("job not found")
        if enabled and not await self._scheduler.project_execution_allowed(
            existing.project_id, existing.user_id
        ):
            raise ValueError("OPERATION_IN_PROGRESS: project execution is blocked")
        job = await self._store.update_job(job_id, {"enabled": bool(enabled)})
        await self._scheduler.reload()
        return job.to_dict()

    async def preview_job(self, job_id: str, count: int = 5) -> list[dict[str, Any]]:
        job = await self._store.get_job(job_id)
        if job is None:
            raise KeyError("job not found")
        count = max(1, min(int(count), 50))

        tz = ZoneInfo(job.timezone)
        base = datetime.now(tz=tz)
        out: list[dict[str, Any]] = []
        push_dt = base
        for _ in range(count):
            try:
                push_dt = _cron_next_push_dt(job.cron_expr, push_dt)
            except Exception as exc:  # noqa: BLE001
                _msg = str(exc)
                if "CroniterBadDateError" in _msg or "failed to find next date" in _msg:
                    break
                raise
            if out and push_dt.isoformat() == out[-1]["push_at"]:
                break
            wake_dt = push_dt - timedelta(
                seconds=max(0, int(job.wake_offset_seconds or 0))
            )
            out.append({"wake_at": wake_dt.isoformat(), "push_at": push_dt.isoformat()})
        return out

    async def run_now(self, job_id: str) -> str:
        run_id = await self._scheduler.trigger_run_now(job_id)
        return run_id

    async def run_now_info(self, job_id: str) -> dict[str, str]:
        return await self._scheduler.trigger_run_now_info(job_id)

    async def _create_job_tool(
        self,
        name: str,
        cron_expr: str,
        timezone: str,
        description: str,
        targets: str = "",
        enabled: bool = True,
        wake_offset_seconds: int | None = None,
        mode: str | None = None,
        timeout_seconds: int | None = None,
        model_name: str | None = None,
        mcp: list[str] | None = None,
        project_dir: str | None = None,
        project_id: str | None = None,
        work_mode: str | None = None,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {
            "name": name,
            "cron_expr": cron_expr,
            "timezone": timezone,
            "targets": targets,
            "enabled": enabled,
            "description": description,
        }
        if wake_offset_seconds is not None:
            params["wake_offset_seconds"] = wake_offset_seconds
        if mode is not None and str(mode).strip():
            params["mode"] = mode
        if timeout_seconds is not None:
            params["timeout_seconds"] = timeout_seconds
        if model_name is not None and str(model_name).strip():
            canonical, _ = _resolve_cron_model(
                model_name, await self._zen_entries()
            )
            if canonical:
                params["model_name"] = canonical
        if mcp is not None:
            params["mcp"] = mcp
        if project_dir is not None:
            params["project_dir"] = str(project_dir).strip()
        if project_id is not None and str(project_id).strip():
            params["project_id"] = str(project_id).strip()
        if work_mode is not None and str(work_mode).strip():
            params["work_mode"] = str(work_mode).strip()
        return await self.create_job(params)

    async def _update_job_tool(
        self, job_id: str, patch: dict[str, Any]
    ) -> dict[str, Any]:
        return await self.update_job(job_id, patch)

    async def _preview_job_tool(
        self, job_id: str, count: int = 5
    ) -> list[dict[str, Any]]:
        return await self.preview_job(job_id, count)

    def get_tools(self) -> List[Tool]:
        """Return cron job tools for registration in the openJiuwen Runner.
        Tools to be returned:
            list_jobs
            get_job
            create_job
            update_job
            delete_job
            toggle_job
            preview_job

        Usage:
            toolkit = CronController(xxxxxx)
            tools = toolkit.get_tools()
            Runner.resource_mgr.add_tool(tools)
            for t in tools:
                agent.ability_manager.add(t.card)

        Returns:
            List of Tool instances (LocalFunction) ready for Runner/agent registration.
        """

        def make_tool(
            name: str,
            description: str,
            input_params: dict,
            func,
        ) -> Tool:
            card = ToolCard(
                name=name,
                description=description,
                input_params=input_params,
            )
            return LocalFunction(card=card, func=func)

        return [
            make_tool(
                name="cron_list_jobs",
                description=(
                    "List all cron jobs. Returns a list of job objects with"
                    " id, name, cron_expr, timezone, enabled, etc."
                ),
                input_params={"type": "object", "properties": {}},
                func=self.list_jobs,
            ),
            make_tool(
                name="cron_get_job",
                description="Get a single cron job by id. Returns job details or None if not found.",
                input_params={
                    "type": "object",
                    "properties": {
                        "job_id": {
                            "type": "string",
                            "description": "The job id to look up",
                        }
                    },
                    "required": ["job_id"],
                },
                func=self.get_job,
            ),
            make_tool(
                name="cron_create_job",
                description=(
                    "Create a scheduled cron job.\n"
                    "cron_expr:\n"
                    "- Recurring (5 fields): minute hour day month day-of-week.\n"
                    "  Example: daily 9:00 = '0 9 * * *', every Monday 9:00 = '0 9 * * 1'.\n"
                    '- Relative time (e.g. "in X minutes"): take now in the given timezone, '
                    "compute run_at = now + X minutes, then encode run_at as 7-field cron "
                    "with a fixed year (second minute hour day month day-of-week year). "
                    "Example: run_at (Mar 19, 2026 10:07:00 local) -> '0 7 10 19 3 ? 2026'.\n"
                    "- One-shot (runs only once): must use 7 fields with a fixed year: "
                    "second minute hour day month day-of-week year. "
                    "Example: 2026-03-28 17:00 (local) -> '0 0 17 28 3 ? 2026'.\n"
                    "Warning: if you use a 5-field expression with fixed day/month "
                    "but year semantics implicitly '*', it will repeat every year; "
                    "for a real one-shot, use the 7-field form with a fixed year.\n"
                    "description should contain task content only (no time/frequency). "
                    "timezone defaults to Asia/Shanghai."
                ),
                input_params={
                    "type": "object",
                    "properties": {
                        "name": {
                            "type": "string",
                            "description": f"Job name (max {CRON_JOB_NAME_MAX_LENGTH} characters).",
                        },
                        "cron_expr": {
                            "type": "string",
                            "description": (
                                "Cron expression. "
                                "Recurring jobs use 5 fields: minute hour dom month day-of-week. "
                                "One-shot jobs must use 7 fields: second minute hour dom month "
                                "day-of-week year (fixed year). "
                                "For relative time, treat it as one-shot: compute run_at = now + X minutes, "
                                "then encode it as a 7-field expression with a fixed year. "
                                "Example: 2026-03-28 17:00 (local) -> '0 0 17 28 3 ? 2026'."
                            ),
                        },
                        "timezone": {
                            "type": "string",
                            "description": "Time zone (IANA), e.g. Asia/Shanghai",
                            "default": "Asia/Shanghai",
                        },
                        "targets": {
                            "type": "string",
                            "enum": [e.value for e in CronTargetChannel],
                            "description": (
                                "Delivery channel: tui, web, feishu, dingtalk, "
                                "whatsapp, wecom, xiaoyi, wechat. "
                                "If omitted, use the current request source channel."
                            ),
                        },
                        "enabled": {
                            "type": "boolean",
                            "description": "Whether the job is enabled",
                            "default": True,
                        },
                        "description": {
                            "type": "string",
                            "description": (
                                "Task payload text sent to the assistant at run time. "
                                "Do not include time or frequency. "
                                f"Max {CRON_JOB_DESCRIPTION_MAX_LENGTH} characters."
                            ),
                        },
                        "wake_offset_seconds": {
                            "type": "integer",
                            "description": "Seconds to wake before push. Default 0",
                            "default": 0,
                        },
                        "mode": {
                            "type": "string",
                            "enum": cron_job_modes_for_tools(),
                            "description": (
                                "Agent runtime mode when the job runs. "
                                "Default agent. Use team for multi-agent team execution."
                            ),
                        },
                        "timeout_seconds": {
                            "type": "integer",
                            "description": (
                                "Execution timeout in seconds (60-259200). "
                                "Default 3600 (1 hour) for both normal and team modes."
                            ),
                        },
                        "model_name": {
                            "type": "string",
                            "description": (
                                "Model name or alias to use when the job runs. "
                                "If omitted, uses the AgentServer default model."
                            ),
                        },
                        "mcp": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": (
                                "Session-scoped MCP server names to enable when "
                                "the job runs. Omit to inherit the creating "
                                "session's MCP selection; pass [] for none."
                            ),
                        },
                        "project_dir": {
                            "type": "string",
                            "description": (
                                "Absolute path to the project directory this job belongs to. "
                                "If omitted, uses the current session's project."
                            ),
                        },
                        "project_id": {
                            "type": "string",
                            "description": (
                                "Explicit project id (takes priority over project_dir). "
                                "Omit to resolve from project_dir + work_mode."
                            ),
                        },
                        "work_mode": {
                            "type": "string",
                            "enum": ["code", "work"],
                            "description": (
                                "Working mode of the target project (code/work). "
                                "Defaults to current channel default (tui->code, web->work). "
                                "Only used when project_id is not provided; ignored if project_id "
                                "is provided (work_mode inherited from the project)."
                            ),
                        },
                    },
                    "required": ["name", "cron_expr", "timezone", "description"],
                },
                func=self._create_job_tool,
            ),
            make_tool(
                name="cron_update_job",
                description=(
                    "Update an existing cron job. Pass job_id and a patch dict with fields to update "
                    "(name, enabled, cron_expr, timezone, description, wake_offset_seconds, "
                    "targets, mode, model_name, mcp, project_dir, project_id). "
                    f"name max {CRON_JOB_NAME_MAX_LENGTH} characters, "
                    f"description max {CRON_JOB_DESCRIPTION_MAX_LENGTH} characters."
                ),
                input_params={
                    "type": "object",
                    "properties": {
                        "job_id": {"type": "string", "description": "Job id to update"},
                        "patch": {
                            "type": "object",
                            "description": (
                                "Fields to update (name, enabled, cron_expr, timezone, "
                                "description, wake_offset_seconds, targets, mode, model_name, "
                                "mcp, project_dir, project_id). work_mode is not accepted as an "
                                "independent patch field; to change work_mode, patch project_id "
                                "or project_dir + work_mode (work_mode only disambiguates the "
                                "target project when resolving project_dir)."
                            ),
                            "properties": {
                                "targets": {
                                    "type": "string",
                                    "enum": [e.value for e in CronTargetChannel],
                                    "description": (
                                        "推送频道：web/tui/feishu/dingtalk/whatsapp/wecom/xiaoyi/wechat"
                                    ),
                                },
                                "mode": {
                                    "type": "string",
                                    "enum": cron_job_modes_for_tools(),
                                    "description": "Agent runtime mode (agent, team, ...)",
                                },
                                "model_name": {
                                    "type": "string",
                                    "description": "Model to use when the job runs. \
                                        Set to empty string to reset to default.",
                                },
                                "mcp": {
                                    "type": "array",
                                    "items": {"type": "string"},
                                    "description": (
                                        "Session-scoped MCP server names to enable when the "
                                        "job runs. Set to [] to clear (use default set only)."
                                    ),
                                },
                                "project_dir": {
                                    "type": "string",
                                    "description": "Absolute path to the project directory. \
                                        Set to empty string for default project.",
                                },
                                "project_id": {
                                    "type": "string",
                                    "description": (
                                        "Directly patch the project_id (takes priority over "
                                        "project_dir). work_mode is re-injected from the "
                                        "project record."
                                    ),
                                },
                                "work_mode": {
                                    "type": "string",
                                    "enum": ["code", "work"],
                                    "description": (
                                        "Disambiguates target project when patching "
                                        "project_dir. Not a standalone patchable field."
                                    ),
                                },
                            },
                        },
                    },
                    "required": ["job_id", "patch"],
                },
                func=self._update_job_tool,
            ),
            make_tool(
                name="cron_delete_job",
                description="Delete a cron job by id. Returns True if deleted, False if not found.",
                input_params={
                    "type": "object",
                    "properties": {
                        "job_id": {"type": "string", "description": "Job id to delete"},
                    },
                    "required": ["job_id"],
                },
                func=self.delete_job,
            ),
            make_tool(
                name="cron_toggle_job",
                description="Enable or disable a cron job. Pass job_id and enabled (true/false).",
                input_params={
                    "type": "object",
                    "properties": {
                        "job_id": {"type": "string", "description": "Job id"},
                        "enabled": {
                            "type": "boolean",
                            "description": "Whether to enable the job",
                        },
                    },
                    "required": ["job_id", "enabled"],
                },
                func=self.toggle_job,
            ),
            make_tool(
                name="cron_preview_job",
                description=(
                    "Preview next N scheduled run times for a job. "
                    "Returns list of {wake_at, push_at} timestamps."
                ),
                input_params={
                    "type": "object",
                    "properties": {
                        "job_id": {"type": "string", "description": "Job id"},
                        "count": {
                            "type": "integer",
                            "description": "Number of runs to preview (1-50, default 5)",
                            "default": 5,
                        },
                    },
                    "required": ["job_id"],
                },
                func=self._preview_job_tool,
            ),
        ]
