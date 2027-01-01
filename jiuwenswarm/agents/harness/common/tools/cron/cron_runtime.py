from __future__ import annotations

import asyncio
import re
import time
from copy import deepcopy
from typing import Any, Optional

from openjiuwen.harness.tools.cron import CronToolBackend, CronToolContext, create_cron_tools

from jiuwenswarm.runtime.cron import CronTargetChannel
from jiuwenswarm.runtime.cron.dingtalk_routing import (
    build_dingtalk_cron_session_id_from_context,
    dingtalk_chat_type_from_metadata,
)
from jiuwenswarm.runtime.cron.models import (
    CRON_JOB_DEFAULT_MODE,
    coerce_cron_job_mode,
    is_valid_target_channel_id,
    normalize_target_channel_id,
)
from jiuwenswarm.agents.harness.common.tools.cron.cron_tools import CronToolRoute, CronTools
from jiuwenswarm.common.schema.message import Message, ReqMethod
from jiuwenswarm.common.scheduled_task_policy import is_scheduled_task_supported
from jiuwenswarm.common.paths import logger
from jiuwenswarm.common.host_services import send_runtime_wake


def _force_one_shot_delete_after_run(payload: dict[str, Any]) -> dict[str, Any]:
    """一次性任务强制下发 delete_after_run=True（#7919）。

    调度器只认这个字段决定「执行后标记过期、不再排下一次」。模型建的一次性任务
    若不带，点「立即执行」后原计划不被消费、到点还会再跑一次。这里按表达式判定，
    不看模型是否显式传 deleteAfterRun；非一次性表达式保持原样。
    """
    cron_expr = str(payload.get("cron_expr") or "").strip()
    if not cron_expr:
        return payload
    from jiuwenswarm.runtime.cron.cron_expr import is_one_shot_cron_expr

    if is_one_shot_cron_expr(
        cron_expr, timezone=str(payload.get("timezone") or "Asia/Shanghai")
    ):
        payload["delete_after_run"] = True
    return payload


class _CronToolsCronBackend(CronToolBackend):
    """Adapt AgentServer CronTools to the DeepAgents CronToolBackend interface."""

    def __init__(
        self,
        cron_tools: CronTools,
        message_handler: Any | None = None,
    ) -> None:
        self._cron_tools = cron_tools
        self._wake_handler = (
            getattr(message_handler, "publish_user_messages", None)
            if message_handler is not None
            else None
        )
        # build_tools() 注入的稳定请求上下文。openjiuwen wrapper 只给
        # create/update 传 context，其余 cron 操作（list/get/delete/toggle/
        # preview/run_now）拿不到调用级 context，统一回退到该稳定上下文，
        # 保证 AgentOS 下仍携带 user_id / session_id / request_id 路由键，
        # 命中按用户保存的 Gateway 快照并把结果送回原对话。
        self._bound_context: CronToolContext | None = None

    def bind_context(self, context: CronToolContext | None) -> None:
        self._bound_context = context

    def _resolve_context(self, context: CronToolContext | None) -> CronToolContext | None:
        return context if context is not None else self._bound_context

    async def _with_route(
        self,
        context: CronToolContext | None,
        coro: Any,
    ) -> Any:
        """在 cron 操作前后统一 push/reset CronToolRoute。

        操作自己的 context 优先；缺省用 build_tools() 绑定的稳定上下文。
        单用户 legacy（无 context、无 user_id）时 route 为空，行为不变。
        """
        token = self._cron_tools.push_cron_route(
            self._route_from_context(self._resolve_context(context))
        )
        try:
            return await coro
        finally:
            self._cron_tools.reset_cron_route(token)

    @staticmethod
    def _route_from_context(context: CronToolContext | None) -> CronToolRoute:
        if context is None:
            return CronToolRoute()
        metadata = context.metadata if isinstance(context.metadata, dict) else {}
        request_id = str(metadata.get("request_id") or "").strip()
        channel_id = str(context.channel_id or "").strip() or CronTargetChannel.WEB.value
        session_id = (
            str(context.session_id).strip()
            if isinstance(context.session_id, str) and context.session_id.strip()
            else None
        )
        chat_type = str(metadata.get("chat_type") or "").strip() or None
        # 钉钉入站用 conversation_type(1/2)，需映射到 cron 的 group/p2p，供推送路由使用。
        # create_job 把 route.session_id 随转发 payload 传给 Gateway 落库，这里必须写入 delivery binding，
        # 不能把 Gateway 内部 dingtalk_… 会话 ID 当成钉钉 staffId。
        if channel_id == "dingtalk" or channel_id.startswith("dingtalk:"):
            if not chat_type:
                chat_type = dingtalk_chat_type_from_metadata(metadata)
            bound_sid = build_dingtalk_cron_session_id_from_context(
                session_id=session_id,
                metadata=metadata,
            )
            if bound_sid:
                session_id = bound_sid
        project_dir = str(metadata.get("project_dir") or "").strip()
        project_id = str(metadata.get("project_id") or "").strip()
        work_mode = str(metadata.get("work_mode") or "").strip()
        model_name = str(metadata.get("model_name") or metadata.get("model") or "").strip()
        app_id = str(metadata.get("app_id") or "").strip()
        # 发起会话的用户路由键：AgentOS 下由 CronToolContext.user_id 透传
        # （deep adapter 从 E2A 请求 user_id 注入），供 job 归属创建者。
        user_id = str(getattr(context, "user_id", "") or "").strip()
        # 企业版群/机器人：与 Gateway 一致，读顶层 user_id + metadata.routing。
        from jiuwenswarm.common.request_identity import web_routing_identity

        identity = web_routing_identity(metadata)
        if not user_id:
            user_id = str(identity.get("user_id") or "").strip()
        group_id = str(identity.get("group_id") or "").strip()
        bot_id = str(identity.get("bot_id") or "").strip()
        return CronToolRoute(
            request_id=request_id,
            channel_id=channel_id,
            session_id=session_id,
            chat_type=chat_type,
            project_dir=project_dir,
            project_id=project_id,
            work_mode=work_mode,
            model_name=model_name,
            app_id=app_id,
            user_id=user_id,
            group_id=group_id,
            bot_id=bot_id,
        )

    @staticmethod
    def _inherit_session_model(
        payload: dict[str, Any],
        context: CronToolContext | None,
    ) -> dict[str, Any]:
        """创建 cron 时直接复用创建它的 chat-session 的模型配置。

        Prefer the session's stable model_selection so duplicate model names keep
        their identity. Legacy name-only sessions (including free models) retain
        the existing name validation and fallback behavior. Model groups are passed
        through to the shared job builder, which enforces single-model-only cron.
        """
        if context is None:
            return payload
        session_id = getattr(context, "session_id", None)
        if not (isinstance(session_id, str) and session_id.strip()):
            return payload
        try:
            from jiuwenswarm.server.runtime.session.session_metadata import (
                get_session_metadata,
            )

            meta = get_session_metadata(session_id, cache_bust=True)
            if not isinstance(meta, dict):
                return payload
            inherited = str(meta.get("model") or "").strip()
            raw_selection = meta.get("model_selection")
            if raw_selection is not None:
                from agent_gateway.common.model_selection import ModelSelection

                try:
                    selection = ModelSelection.model_validate(raw_selection)
                except ValueError:
                    logger.warning(
                        "[CronRuntimeBridge] invalid session model selection; "
                        "trying legacy model inheritance: session=%s", session_id,
                    )
                else:
                    out = dict(payload)
                    out["model_selection"] = selection.model_dump()
                    if inherited:
                        out["model_name"] = inherited
                    return out
            if not inherited:
                return payload
            from jiuwenswarm.enterprise import is_enterprise

            # 企业版不在本机核对：名单在 Gateway 企业库。这里只把会话模型带上。
            if is_enterprise():
                canonical = inherited
            else:
                from jiuwenswarm.agents.harness.common.tools.cron.cron_tools import (
                    resolve_agent_cron_model,
                )

                canonical = resolve_agent_cron_model(inherited)
            if canonical:
                out = dict(payload)
                out["model_name"] = canonical
                logger.info(
                    "[CronRuntimeBridge] cron job reuses chat-session model: "
                    "session=%s model=%s",
                    session_id,
                    canonical,
                )
                return out
        except Exception as exc:  # noqa: BLE001 - 继承失败不阻断创建
            logger.debug(
                "[CronRuntimeBridge] reuse session model failed session=%s: %s",
                session_id,
                exc,
            )
        return payload

    @staticmethod
    def _inherit_session_mode(
        payload: dict[str, Any],
        context: CronToolContext | None,
    ) -> dict[str, Any]:
        """Use the creating chat session's mode, not a team member's agent mode."""
        session_id = getattr(context, "session_id", None)
        if not (isinstance(session_id, str) and session_id.strip()):
            return payload
        try:
            from jiuwenswarm.server.runtime.session.session_metadata import (
                get_session_metadata,
            )
            from jiuwenswarm.runtime.cron.models import normalize_cron_job_mode

            meta = get_session_metadata(session_id, cache_bust=True)
            mode = str(meta.get("mode") or "").strip() if isinstance(meta, dict) else ""
            if not mode:
                return payload
            inherited = normalize_cron_job_mode(mode)
            out = dict(payload)
            out["mode"] = inherited
            logger.info(
                "[CronRuntimeBridge] cron job reuses chat-session mode: "
                "session=%s mode=%s",
                session_id,
                inherited,
            )
            return out
        except Exception as exc:  # noqa: BLE001 - 继承失败不阻断创建
            logger.debug(
                "[CronRuntimeBridge] reuse session mode failed session=%s: %s",
                session_id,
                exc,
            )
            return payload

    @staticmethod
    def _inherit_session_mcp(
        payload: dict[str, Any],
        context: CronToolContext | None,
    ) -> dict[str, Any]:
        """创建 cron 时复用创建它的 chat-session 的会话级 MCP 选择。

        用户在 web 会话里选择的 MCP 会随每轮 chat.send 持久化到会话
        metadata 的 ``session_equipment.mcp`` 快照；这里在调用方未显式传
        ``mcp`` 时用该快照填充（key-presence 语义：显式传 ``[]`` 表示
        "不用 MCP"，不被继承覆盖），保证 cron 执行会话通过 chat.send 的
        ``mcp`` 字段走与 chat-session 相同的 reconcile_session_mcp 通道。
        会话无 MCP 选择 / 读取失败时保持原 payload，不阻断创建。
        """
        if context is None or "mcp" in payload:
            return payload
        session_id = getattr(context, "session_id", None)
        if not (isinstance(session_id, str) and session_id.strip()):
            return payload
        try:
            from jiuwenswarm.server.runtime.session.session_metadata import (
                get_session_equipment,
            )

            equipment = get_session_equipment(session_id, cache_bust=True)
            inherited = equipment.get("mcp") if isinstance(equipment, dict) else None
            if not (
                isinstance(inherited, list)
                and inherited
                and all(isinstance(item, str) for item in inherited)
            ):
                return payload
            out = dict(payload)
            out["mcp"] = list(inherited)
            logger.info(
                "[CronRuntimeBridge] cron job reuses chat-session mcp: "
                "session=%s mcp=%s",
                session_id,
                inherited,
            )
            return out
        except Exception as exc:  # noqa: BLE001 - 继承失败不阻断创建
            logger.debug(
                "[CronRuntimeBridge] reuse session mcp failed session=%s: %s",
                session_id,
                exc,
            )
        return payload

    async def list_jobs(self, *, include_disabled: bool = True) -> list[dict[str, Any]]:
        jobs = await self._with_route(None, self._cron_tools.list_jobs())
        rows = [self._to_backend_job(job) for job in jobs]
        if include_disabled:
            return rows
        return [job for job in rows if job.get("enabled", True)]

    async def get_job(self, job_id: str) -> dict[str, Any] | None:
        job = await self._with_route(None, self._cron_tools.get_job(job_id))
        if job is None:
            return None
        return self._to_backend_job(job)

    async def get_authoritative_job(
        self, job_id: str, *, user_id: str, request_id: str = "", session_id: str = "",
    ) -> dict[str, Any] | None:
        """Query with explicit trusted ownership, independent of bound tool contexts."""
        route = CronToolRoute(user_id=user_id, request_id=request_id, session_id=session_id, channel_id="")
        route_token = self._cron_tools.push_cron_route(route)
        try:
            job = await self._cron_tools.get_authoritative_job(job_id)
        finally:
            self._cron_tools.reset_cron_route(route_token)
        if job is None:
            return None
        if str(job.get("user_id") or "").strip() != user_id:
            raise RuntimeError("authoritative cron job owner mismatch")
        return self._to_backend_job(job)

    async def create_job(
        self,
        params: dict[str, Any],
        *,
        context: CronToolContext | None = None,
    ) -> dict[str, Any]:
        request_id = None
        if context and isinstance(context.metadata, dict):
            request_id = context.metadata.get("request_id")
        logger.info(
            (
                "[CronRuntimeBridge] create_job in: context.channel_id=%s "
                "context.session_id=%s metadata.request_id=%s raw_keys=%s"
            ),
            getattr(context, "channel_id", None),
            getattr(context, "session_id", None),
            request_id,
            sorted(list((params or {}).keys())),
        )
        payload = _extract_legacy_params(dict(params or {}), context=context, require_schedule=True)
        payload = self._inherit_session_mode(payload, context=context)
        # cron 的模型直接复用创建它的 chat-session 的模型配置（用户在对话中选用的
        # 模型，如免费模型 mimo-v2.5-free），保证 cron 执行与创建它的会话使用同一
        # 模型配置，而不是回退到 config 默认模型。
        payload = self._inherit_session_model(payload, context=context)
        # cron 的会话级 MCP 选择复用创建它的 chat-session 的 MCP 快照
        #（未显式传 mcp 时填充；执行时经 chat.send 的 mcp 字段走 reconcile）。
        payload = self._inherit_session_mcp(payload, context=context)
        payload = _force_one_shot_delete_after_run(payload)
        logger.info(
            "[CronRuntimeBridge] create_job mapped payload.targets=%s payload.id=%s payload.name=%s",
            payload.get("targets"),
            payload.get("id"),
            payload.get("name"),
        )
        job = await self._with_route(context, self._cron_tools.create_job(payload))
        return self._to_backend_job(job)

    async def update_job(
        self,
        job_id: str,
        patch: dict[str, Any],
        *,
        context: CronToolContext | None = None,
    ) -> dict[str, Any]:
        payload = _extract_legacy_params(dict(patch or {}), context=context, require_schedule=False)
        payload = _force_one_shot_delete_after_run(payload)
        job = await self._with_route(context, self._cron_tools.update_job(job_id, payload))
        return self._to_backend_job(job)

    async def delete_job(self, job_id: str) -> bool:
        return await self._with_route(None, self._cron_tools.delete_job(job_id))

    async def delete_job_receipt(self, job_id: str) -> dict[str, Any]:
        # A receipt, not a bool: on a transport without acknowledgements the delete
        # is only submitted, and the job may still exist until Gateway persists it.
        return await self._with_route(None, self._cron_tools.delete_job_receipt(job_id))

    async def toggle_job(self, job_id: str, enabled: bool) -> dict[str, Any]:
        job = await self._with_route(None, self._cron_tools.toggle_job(job_id, enabled))
        return self._to_backend_job(job)

    async def preview_job(self, job_id: str, count: int = 5) -> list[dict[str, Any]]:
        rows = await self._with_route(None, self._cron_tools.preview_job(job_id, count))
        return list(rows or [])

    async def run_now(self, job_id: str) -> str:
        run_result = await self._with_route(None, self._cron_tools.run_now(job_id))
        if isinstance(run_result, dict):
            # CronTools 的 ack 形状是 {"action": ..., "data": {"run_id": ...}}；
            # 顶层 run_id 仅兼容旧实现，未拿到 ack（data 为 None）时保持空串。
            data = run_result.get("data")
            if isinstance(data, dict):
                return str(data.get("run_id") or run_result.get("run_id") or "")
            return str(run_result.get("run_id") or "")
        return str(run_result or "")

    async def status(self) -> dict[str, Any]:
        jobs = await self._with_route(None, self._cron_tools.list_jobs())
        return {
            "running": False,
            "job_count": len(jobs),
            "run_count": 0,
        }

    async def get_runs(self, job_id: str, limit: int = 20) -> list[dict[str, Any]]:
        _ = (job_id, limit)
        return []

    async def wake(
        self,
        text: str,
        *,
        context: CronToolContext | None = None,
        mode: str | None = None,
    ) -> dict[str, Any]:
        if not text.strip():
            raise ValueError("text is required")
        if context is None or not (context.channel_id or "").strip():
            raise ValueError("wake requires an active session context")
        msg = Message(
            id=f"cron-wake-{int(time.time() * 1000)}",
            type="req",
            channel_id=context.channel_id,
            session_id=context.session_id,
            params={
                "query": text,
                "content": text,
                "mode": (mode or context.mode or CRON_JOB_DEFAULT_MODE),
            },
            timestamp=time.time(),
            ok=True,
            req_method=ReqMethod.CHAT_SEND,
            metadata=deepcopy(context.metadata) if isinstance(context.metadata, dict) else None,
        )
        if self._wake_handler is not None:
            await self._wake_handler(msg)
        elif not await send_runtime_wake(msg):
            raise RuntimeError("cron wake is unavailable without a resident host")
        return {"queued": True}

    async def ensure_scheduler_started(self) -> None:
        """兼容性 no-op：AgentServer 不再启动调度器（Phase 4 单源收敛）。"""
        await self._cron_tools.ensure_scheduler()

    @staticmethod
    def _to_backend_job(job: dict[str, Any]) -> dict[str, Any]:
        row = dict(job)
        row.setdefault(
            "schedule",
            {
                "kind": "cron",
                "expr": str(row.get("cron_expr") or "").strip(),
                "tz": str(row.get("timezone") or "Asia/Shanghai").strip() or "Asia/Shanghai",
            },
        )
        row.setdefault(
            "payload",
            {
                "kind": "agentTurn",
                "message": str(row.get("description") or "").strip(),
            },
        )
        row.setdefault(
            "delivery",
            {
                "mode": "announce",
                "channel": str(
                    row.get("targets") or CronTargetChannel.WEB.value).strip() or CronTargetChannel.WEB.value,
            },
        )
        row.setdefault("session_target", "isolated")
        row.setdefault("compat_mode", "legacy")
        return row


def _extract_legacy_params(
    payload: dict[str, Any],
    *,
    context: CronToolContext | None,
    require_schedule: bool,
) -> dict[str, Any]:
    data = dict(payload or {})
    context_channel = str((context.channel_id if context else "") or "").strip()
    context_target = ""
    if context_channel:
        if context_channel.startswith("feishu_enterprise:"):
            context_target = normalize_target_channel_id(
                context_channel,
                default=CronTargetChannel.WEB.value,
            )
        elif is_valid_target_channel_id(context_channel):
            context_target = context_channel
    if "schedule" in data or "payload" in data or "delivery" in data:
        schedule = data.get("schedule") if isinstance(data.get("schedule"), dict) else {}
        kind = str(schedule.get("kind") or "cron").strip().lower()

        cron_expr = str(
            schedule.get("expr")
            or schedule.get("cron")
            or data.get("cron_expr")
            or ""
        ).strip()
        timezone = str(
            schedule.get("tz")
            or schedule.get("timezone")
            or data.get("timezone")
            or "Asia/Shanghai"
        ).strip() or "Asia/Shanghai"

        if kind == "at":
            at_raw = str(schedule.get("at") or "").strip()
            if at_raw:
                try:
                    from jiuwenswarm.runtime.cron.cron_expr import iso_to_one_shot_cron
                    # A DST fall-back instant may come back evaluated in UTC;
                    # then the job must carry that timezone, not the local one.
                    cron_expr, timezone = iso_to_one_shot_cron(at_raw, timezone=timezone)
                    logger.info(
                        "[CronRuntimeBridge] _extract_legacy_params: converted kind=at '%s' "
                        "to cron_expr='%s' timezone='%s'",
                        at_raw, cron_expr, timezone,
                    )
                except Exception as conv_exc:
                    raise ValueError(
                        f"Cannot convert schedule.at='{at_raw}' to cron expression: {conv_exc}"
                    ) from conv_exc
            else:
                raise ValueError("schedule.kind='at' requires schedule.at field with ISO datetime")
        elif kind and kind != "cron":
            raise ValueError(
                f"Unsupported schedule.kind='{kind}'. Only 'cron' and 'at' are supported by the gateway bridge"
            )

        payload_block = data.get("payload") if isinstance(data.get("payload"), dict) else {}
        payload_kind = str(payload_block.get("kind") or "agentTurn").strip()
        if payload_kind == "systemEvent":
            logger.info(
                "[CronRuntimeBridge] _extract_legacy_params: converting payload.kind=systemEvent to agentTurn"
            )
            payload_kind = "agentTurn"
        elif payload_kind and payload_kind != "agentTurn":
            raise ValueError(
                f"Unsupported payload.kind='{payload_kind}'. Only 'agentTurn' and 'systemEvent' are supported"
            )
        description = str(
            payload_block.get("message")
            or payload_block.get("text")
            or data.get("description")
            or ""
        )

        delivery = data.get("delivery") if isinstance(data.get("delivery"), dict) else {}
        logger.info(
            "[CronRuntimeBridge] _extract_legacy_params: delivery.channel=%s data.targets=%s context.channel_id=%s",
            delivery.get("channel"),
            data.get("targets"),
            (context.channel_id if context else None),
        )
        targets = str(
            delivery.get("channel")
            or data.get("targets")
            or (context.channel_id if context else "")
            or CronTargetChannel.WEB.value
        ).strip() or CronTargetChannel.WEB.value
        # Per-request routing: when DeepAgent tool injects implicit delivery.channel=web,
        # use current request context channel instead of sticky tool-level default.
        has_context_target = bool(context_target)
        is_web_target = targets == CronTargetChannel.WEB.value
        has_explicit_targets = "targets" in data
        has_delivery_channel = "channel" in delivery
        should_use_context_target = (
            has_context_target
            and is_web_target
            and not has_explicit_targets
            and has_delivery_channel
        )
        if should_use_context_target:
            logger.info(
                "[CronRuntimeBridge] map implicit web target to request context: %s -> %s",
                targets,
                context_target,
            )
            targets = context_target
        logger.info(
            "[CronRuntimeBridge] _extract_legacy_params: resolved targets=%s",
            targets,
        )

        out: dict[str, Any] = {}
        if cron_expr or require_schedule:
            out["cron_expr"] = cron_expr
        if timezone or require_schedule:
            out["timezone"] = timezone
        if description:
            out["description"] = description
        if targets:
            out["targets"] = targets
        if "name" in data:
            out["name"] = str(data.get("name") or "").strip()
        if "id" in data:
            out["id"] = str(data.get("id") or "").strip()
        if "enabled" in data:
            out["enabled"] = bool(data.get("enabled"))
        if "wake_offset_seconds" in data:
            out["wake_offset_seconds"] = data.get("wake_offset_seconds")
        if "deleteAfterRun" in data:
            out["delete_after_run"] = bool(data.get("deleteAfterRun"))
        # model_name：透传（新版格式可挂在顶层，也可能随 payload 传入），
        # 供 CronTools.create_job 随 payload 转发 Gateway 落库；未显式传时由调用方继承会话模型。
        model_name_raw = data.get("model_name") or payload_block.get("model_name")
        if model_name_raw is not None and str(model_name_raw).strip():
            out["model_name"] = str(model_name_raw).strip()

        for block in (data, payload_block):
            if "model_selection" in block:
                out["model_selection"] = block["model_selection"]
                break

        # mcp：透传会话级 MCP 选择（顶层或随 payload 传入）；未显式传时由
        # 调用方继承会话 MCP 快照。保留显式空列表，避免继承覆盖或无法清除选择；
        # 非空列表只接受非空字符串元素，其余交给继承/规范化。
        mcp_raw = data.get("mcp")
        if mcp_raw is None:
            mcp_raw = payload_block.get("mcp")
        if (
            isinstance(mcp_raw, (list, tuple))
            and all(isinstance(item, str) and item.strip() for item in mcp_raw)
        ):
            out["mcp"] = [str(item).strip() for item in mcp_raw]

        context_session_id = getattr(context, "session_id", None)
        context_metadata = getattr(context, "metadata", None) or {}
        if not isinstance(context_metadata, dict):
            context_metadata = {}

        # 钉钉：把发起会话编码进 session_id，避免推送时误用全局 last_*（Issue #2449）。
        target_channel = str(out.get("targets") or getattr(context, "channel_id", None) or "").strip()
        if target_channel == "dingtalk" or target_channel.startswith("dingtalk:"):
            bound_sid = build_dingtalk_cron_session_id_from_context(
                session_id=context_session_id if isinstance(context_session_id, str) else None,
                metadata=context_metadata,
            )
            if bound_sid:
                out["session_id"] = bound_sid
                logger.info(
                    "[CronRuntimeBridge] _extract_legacy_params: bound dingtalk session_id=%s",
                    out["session_id"],
                )
            elif isinstance(context_session_id, str) and context_session_id.strip():
                out["session_id"] = context_session_id.strip()
        elif isinstance(context_session_id, str) and context_session_id.strip():
            out["session_id"] = context_session_id.strip()
            logger.info(
                "[CronRuntimeBridge] _extract_legacy_params: added session_id=%s from context",
                out["session_id"],
            )

        # 飞书多应用：传递 app_id，用于调度器定位正确的 app 配置
        context_app_id = str(context_metadata.get("app_id") or "").strip()
        if context_app_id:
            out["app_id"] = context_app_id

        context_mode = getattr(context, "mode", None)
        mode_resolved = context_mode or data.get("mode") or CRON_JOB_DEFAULT_MODE
        out["mode"] = coerce_cron_job_mode(mode_resolved, default=CRON_JOB_DEFAULT_MODE)

        # 从 context 取 user_id，agent 内部调 cron_create_job 时无 web 连接来源，
        # 靠 _bind_runtime_cron_context 从会话 metadata.user_id 注入。
        context_user_id = getattr(context, "user_id", None)
        if isinstance(context_user_id, str) and context_user_id.strip():
            out["user_id"] = context_user_id.strip()
            logger.info(
                "[CronRuntimeBridge] _extract_legacy_params: added user_id=%s from context",
                out["user_id"],
            )

        return out

    # 非 legacy 格式(直接传参): 同样从 context 注入 user_id
    _user_id = getattr(context, "user_id", None)
    if isinstance(_user_id, str) and _user_id.strip():
        if "user_id" not in data:
            data["user_id"] = _user_id.strip()
            logger.info(
                "[CronRuntimeBridge] _extract_legacy_params: added user_id=%s from context (flat params)",
                data["user_id"],
            )
    return data


# --- openjiuwen cron 工具描述中的 dow 语义修正 ---
# openjiuwen 的 cron 工具描述（openjiuwen/harness/prompts/tools/cron.py）把星期字段
# 声明为 Quartz 的 1=SUN...7=SAT，而 jiuwenswarm 后端调度（gateway/cron 用 croniter）
# 与前端 CronPanel 统一按 0=SUN...6=SAT 解析。LLM 照描述用数字 dow 生成时（例如把
# "周三、周五"写成 4,6），会被解析成周四、周六，整体偏移 +1 天（见 bugfix：
# cron-dow-schema-description）。这里在工具注册前对 ToolCard 的描述做精确替换修正，
# 并推荐字母缩写（WED/FRI）彻底消除歧义。
# 替换对以"核心子串"为锚点（不带行首装饰符），openjiuwen 改版导致失配时保留原文
# 并打 warning，避免静默失效。
_CRON_DOW_SEMANTIC_FIXES: tuple[tuple[str, str], ...] = (
    # cn：范围声明
    (
        "周(1-7或?)",
        "周(0-6或?，0=周日…6=周六；推荐用字母缩写 SUN/MON/…/SAT 避免歧义)",
    ),
    # cn：整除规则句（工具级描述与 cron_create_job 描述共用）
    (
        "周(1-7)：*/X 仅支持 X 整除7的值：1/7。1=SUN,7=SAT。",
        "周(0-6)：*/X 仅支持 X 整除7的值：1/7。编号0=周日…6=周六，"
        "与系统解析(croniter)一致，注意不是Quartz的1=SUN；推荐用字母缩写（如WED/FRI）避免歧义。",
    ),
    # cn：schedule.expr 字段描述（小写 c 开头）
    (
        "cron表达式(Quartz格式)。7段式：秒 分 时 日 月 周 年。",
        "cron表达式(7段式)。字段顺序：秒 分 时 日 月 周 年。星期编号0=周日…6=周六"
        "（与系统解析croniter一致，非Quartz的1=SUN），推荐字母缩写，"
        "如每周三、周五17:30 -> '0 30 17 ? * WED,FRI *'。",
    ),
    # cn：cron_expr 字段描述（大写 C 开头，legacy 扁平字段）
    (
        "Cron表达式(Quartz格式)。7段式：秒 分 时 日 月 周 年。",
        "Cron表达式(7段式)。字段顺序：秒 分 时 日 月 周 年。星期编号0=周日…6=周六"
        "（与系统解析croniter一致，非Quartz的1=SUN），推荐字母缩写，"
        "如每周三、周五17:30 -> '0 30 17 ? * WED,FRI *'。",
    ),
    # en：范围声明
    (
        "dow(1-7 or ?)",
        "dow(0-6 or ?; 0=SUN...6=SAT; "
        "prefer alpha abbreviations like WED/FRI to avoid ambiguity)",
    ),
    # en：整除规则句（工具级描述与 cron_create_job 描述共用）
    (
        "Dow(1-7): */X only works for X dividing 7: 1/7. 1=SUN, 7=SAT.",
        "Dow(0-6): */X only works for X dividing 7: 1/7. "
        "Numbering is 0=SUN...6=SAT (croniter convention, NOT Quartz 1=SUN); "
        "prefer alpha abbreviations like WED/FRI to avoid ambiguity.",
    ),
    # en：expr 字段描述（schedule.expr 与 legacy cron_expr 共用同一文本）
    (
        "Cron expression (Quartz format). 7-field: second minute hour day month dow year. ",
        "Cron expression (7-field). 7-field: second minute hour day month dow year. "
        "Dow numbering is 0=SUN...6=SAT (croniter convention, NOT Quartz 1=SUN); "
        "prefer alpha abbreviations, e.g. every Wed/Fri 17:30 -> '0 30 17 ? * WED,FRI *'. ",
    ),
)


def _apply_cron_dow_fix(text: str) -> str:
    """对单段文本应用 dow 语义替换（幂等）。"""
    fixed = str(text or "")
    for old, new in _CRON_DOW_SEMANTIC_FIXES:
        if old in fixed:
            fixed = fixed.replace(old, new)
    return fixed


def _patch_cron_tool_value(value: Any, fix: Any) -> Any:
    """递归对 ToolCard 值应用文本修正（str 走 fix，dict/list 递归重建）。"""
    if isinstance(value, str):
        return fix(value)
    if isinstance(value, dict):
        return {key: _patch_cron_tool_value(item, fix) for key, item in value.items()}
    if isinstance(value, list):
        return [_patch_cron_tool_value(item, fix) for item in value]
    return value


def _patch_cron_dow_semantics(value: Any) -> Any:
    """递归修正 cron 工具描述中的 dow 编号语义（str 应用替换，dict/list 递归重建）。"""
    return _patch_cron_tool_value(value, _apply_cron_dow_fix)


def _collect_string_blob(value: Any, *, out: list[str]) -> None:
    """收集 value 内所有字符串（用于残留告警检查）。"""
    if isinstance(value, str):
        out.append(value)
    elif isinstance(value, dict):
        for item in value.values():
            _collect_string_blob(item, out=out)
    elif isinstance(value, list):
        for item in value:
            _collect_string_blob(item, out=out)


# 旧的 Quartz dow 声明模式（1=SUN...7=SAT / 范围写成 1-7）。
# 用于残留检测：修正文本中的解释性"非 Quartz 的 1=SUN"不会误命中
# （它没有 ",7=SAT" 后缀，也不是 "(1-7" 范围声明）。
_QUARTZ_DOW_DECLARATION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"1\s*[=＝]\s*SUN\s*[,，]\s*7\s*[=＝]\s*SAT"),
    re.compile(r"[Dd]ow\s*\(\s*1\s*-\s*7"),
    re.compile(r"周\s*\(\s*1\s*-\s*7"),
)


def _patch_cron_tool_cards(tools: list[Any]) -> list[Any]:
    """修正 cron 工具 ToolCard 的 description/input_params 中的 dow 语义，返回修正后的 tools。"""
    for tool in tools:
        card = getattr(tool, "card", None)
        if card is None:
            continue
        new_description = _apply_cron_dow_fix(str(getattr(card, "description", None) or ""))
        if new_description != getattr(card, "description", None):
            card.description = new_description
        if getattr(card, "input_params", None) is not None:
            card.input_params = _patch_cron_dow_semantics(card.input_params)
    # 残留告警：openjiuwen 文本若改版导致替换失配，残留的 Quartz dow 声明
    # 说明语义修正未完全生效
    for tool in tools:
        card = getattr(tool, "card", None)
        if card is None:
            continue
        blob: list[str] = []
        _collect_string_blob(getattr(card, "description", None) or "", out=blob)
        _collect_string_blob(getattr(card, "input_params", None) or {}, out=blob)
        if any(pattern.search(text) for text in blob for pattern in _QUARTZ_DOW_DECLARATION_PATTERNS):
            logger.warning(
                "[CronRuntimeBridge] openjiuwen cron 工具描述中的 dow 语义修正未完全生效，"
                "仍残留 Quartz 声明（1=SUN...7=SAT）：tool=%s",
                getattr(card, "name", None),
            )
    return tools


# --- cron 工具描述：定时任务的「新会话执行」语义修正 ---
# Issue #7924：定时任务到点后在**全新会话**中执行（CronScheduler._allocate_execution_session
# 预建 cron_id 会话，description 直接作为该会话的用户消息），执行侧模型看不到创建任务的
# 对话历史。但 openjiuwen 工具描述未声明这一点，模型会把用户原话（"提醒我…""…顺便问下
# 某人"）原样灌进 description/payload，执行模型既不知道 task A 是什么，也拿不到人物信息
# （见 issue 复现）。两条修正：
#   1. 统一 cron 工具描述里 "优先使用 payload.kind=systemEvent" 的宣传句与本后端行为脱节
#      ——_extract_legacy_params 把 systemEvent 按 agentTurn 转换执行（无独立投递通道），
#      文本同样要自包含，按原文宣传会让模型误以为有 "系统事件" 特殊语义；
#   2. 创建/修改类工具（cron、cron_create_job、cron_update_job）统一前置「执行环境」声明：
#      description/payload 必须自带完整上下文、写成对执行者的直接指令，多步需求拆多个任务。
# 与 dow 修正同款做替换失配告警：openjiuwen 改版导致宣传句锚点消失时留日志。
_CRON_FRESH_SESSION_TOOL_NAMES: frozenset[str] = frozenset(
    {"cron", "cron_create_job", "cron_update_job"}
)

_CRON_FRESH_SESSION_NOTICE: dict[str, str] = {
    "cn": (
        "【重要：定时任务执行环境】任务到点后由全新会话执行，执行模型看不到当前对话的"
        "历史与上下文。description/payload 必须写成自带完整上下文的直接指令（涉及的人物、"
        "文件、路径、要求都要写全），禁止把用户原话（如\"提醒我…\"\"帮我看下…\"）原样"
        "当作任务内容。多步骤需求请拆分为多个定时任务。\n\n"
    ),
    "en": (
        "[CRITICAL: Execution environment] A scheduled job runs in a FRESH session: "
        "the executor model sees none of this conversation's history or context. "
        "The description / payload must be a fully self-contained instruction "
        "(people, files, paths, criteria included) addressed to the executor. "
        "Never copy the user's request verbatim as the payload "
        "(\"remind me to ...\", \"have a look at ...\"). "
        "Split multi-step requests into separate cron jobs.\n\n"
    ),
}

# systemEvent 宣传句的按后端行为修正（幂等：替换后原文消失）。
_CRON_SYSTEM_EVENT_TRUTH_FIXES: tuple[tuple[str, str], ...] = (
    (
        "给当前聊天创建提醒时，优先使用 payload.kind=systemEvent 和 sessionTarget=current。",
        (
            "给当前聊天创建提醒时，可使用 payload.kind=systemEvent 和 sessionTarget=current；"
            "本后端将其按 agentTurn 处理（由新会话执行一轮），文本必须自包含。"
        ),
    ),
    (
        "For reminders targeting the current chat, prefer payload.kind=systemEvent with sessionTarget=current. ",
        (
            "For reminders targeting the current chat, payload.kind=systemEvent with "
            "sessionTarget=current is acceptable; on this backend it is executed as an agent "
            "turn in a fresh session, so its text must be self-contained. "
        ),
    ),
)

# 旧宣传句残留检测锚点（失配告警用）。
_CRON_SYSTEM_EVENT_LEGACY_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"优先使用\s*payload\.kind=systemEvent"),
    re.compile(r"prefer\s+payload\.kind=systemEvent"),
)


def _apply_cron_system_event_truth_fix(text: str) -> str:
    """对单段文本应用 systemEvent 宣传句修正（幂等）。"""
    fixed = str(text or "")
    for old, new in _CRON_SYSTEM_EVENT_TRUTH_FIXES:
        if old in fixed:
            fixed = fixed.replace(old, new)
    return fixed


def _patch_cron_fresh_session_semantics(tools: list[Any], *, language: str) -> list[Any]:
    """把「新会话执行」要求前置到创建/修改类 cron 工具描述（幂等）。"""
    notice = (
        _CRON_FRESH_SESSION_NOTICE.get(language)
        or _CRON_FRESH_SESSION_NOTICE["cn"]
    )
    for tool in tools:
        card = getattr(tool, "card", None)
        if card is None:
            continue
        if str(getattr(card, "name", "") or "") in _CRON_FRESH_SESSION_TOOL_NAMES:
            description = _apply_cron_system_event_truth_fix(
                str(getattr(card, "description", None) or "")
            )
            if notice not in description:
                description = notice + description
            card.description = description
        if getattr(card, "input_params", None) is not None:
            card.input_params = _patch_cron_tool_value(
                card.input_params, _apply_cron_system_event_truth_fix
            )
    # 残留告警：openjiuwen 改版导致宣传句锚点失配时，说明修正未完全生效。
    for tool in tools:
        card = getattr(tool, "card", None)
        if card is None or str(getattr(card, "name", "") or "") not in _CRON_FRESH_SESSION_TOOL_NAMES:
            continue
        blob: list[str] = []
        _collect_string_blob(getattr(card, "description", None) or "", out=blob)
        _collect_string_blob(getattr(card, "input_params", None) or {}, out=blob)
        if any(
            pattern.search(text)
            for text in blob
            for pattern in _CRON_SYSTEM_EVENT_LEGACY_PATTERNS
        ):
            logger.warning(
                "[CronRuntimeBridge] cron 工具描述中的 systemEvent 宣传句修正未完全生效：tool=%s",
                getattr(card, "name", None),
            )
    return tools


# --- cron 执行会话：统一 cron 工具 schema 摘除被禁动作 ---
# 仅靠 _RestrictedCronBackend 运行时报错不够：统一 cron 工具的 schema 仍把
# 被禁 action（add / update）列为合法值，描述里也照常宣传，模型按 schema
# 行事会先试一次再吃到报错，甚至反复重试。在工具注册前直接改写 ToolCard，
# 把禁止信号前移到模型调用前可见的 schema 层（与下掉 cron_create_job /
# cron_update_job 是同一道防线）。
_CRON_DISABLED_ACTION_LABELS: dict[str, dict[str, str]] = {
    "cn": {
        "add": "add（创建新定时任务）",
        "update": "update（修改定时任务）",
    },
    "en": {
        "add": "add (creating new cron jobs)",
        "update": "update (modifying cron jobs)",
    },
}

# 描述中明文宣传被禁动作的句段；openjiuwen 改版导致失配时仅剩 notice 兜底，
# 不影响 action 枚举层的硬摘除。
_CRON_DISABLED_ACTION_ADVERTISE_FIXES: dict[str, tuple[tuple[str, str], ...]] = {
    "add": (
        ("用于 add 的任务对象", "保留的兼容字段；当前会话不支持 add 创建新任务"),
        ("Job object for add", "Reserved compatibility field; add is unavailable in this session"),
    ),
    "update": (
        ("用于 update 的补丁对象", "保留的兼容字段；当前会话不支持 update 修改任务"),
        ("Patch object used by update", "Reserved compatibility field; update is unavailable in this session"),
        ("用于 update/remove/run/runs 的任务 ID", "用于 remove/run/runs 的任务 ID"),
        ("Job id used by update/remove/run/runs", "Job id used by remove/run/runs"),
    ),
}

# 统一工具描述开头的 action 清单原文（摘除被禁动作后整体替换）。
_CRON_ACTION_LIST_ORIGINAL = {
    "cn": "status、list、add、update、remove、run、runs、wake",
    "en": "status, list, add, update, remove, run, runs, and wake",
}


def _cron_restricted_notice(language: str, disabled_actions: set[str]) -> str:
    """按被禁动作集合生成统一工具描述开头的禁止声明。"""
    labels = _CRON_DISABLED_ACTION_LABELS.get(language) or _CRON_DISABLED_ACTION_LABELS["cn"]
    ordered = [action for action in ("add", "update") if action in disabled_actions]
    if language == "en":
        listed = " and ".join(labels[action] for action in ordered)
        return (
            "[IMPORTANT] This session is a scheduled-job execution session; "
            f"these cron actions are unavailable: {listed}. "
            "Only manage existing jobs (list/get/delete/toggle/run). "
            "Create or modify cron jobs from a normal chat session instead.\n\n"
        )
    listed = "、".join(labels[action] for action in ordered)
    return (
        "【重要】当前会话是定时任务的执行会话，以下动作不可用："
        f"{listed}；只能查看/删除/启停/立即执行已有任务。"
        "如需新建或修改定时任务，请在普通对话会话中操作。\n\n"
    )


def _stripped_action_list(language: str, disabled_actions: set[str]) -> str:
    """action 清单原文摘除被禁动作后的替换文本。"""
    original = _CRON_ACTION_LIST_ORIGINAL.get(language) or _CRON_ACTION_LIST_ORIGINAL["cn"]
    separator = ", " if language == "en" else "、"
    return separator.join(
        part for part in original.split(separator) if part not in disabled_actions
    )


def _apply_disabled_action_advertise_fixes(
    value: Any, disabled_actions: set[str]
) -> Any:
    """递归摘除描述文本中对被禁动作的宣传（str 替换，dict/list 递归重建）。"""
    if isinstance(value, str):
        for action in disabled_actions:
            for old, new in _CRON_DISABLED_ACTION_ADVERTISE_FIXES.get(action, ()):
                if old in value:
                    value = value.replace(old, new)
        return value
    if isinstance(value, dict):
        return {
            key: _apply_disabled_action_advertise_fixes(item, disabled_actions)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [
            _apply_disabled_action_advertise_fixes(item, disabled_actions)
            for item in value
        ]
    return value


def _patch_unified_cron_tool_restricted(
    tools: list[Any], *, language: str, disabled_actions: set[str]
) -> list[Any]:
    """改写统一 ``cron`` 工具 card：摘除被禁 action 并声明不可用（幂等）。"""
    if not disabled_actions:
        return tools
    notice = _cron_restricted_notice(language, disabled_actions)
    ordered = [action for action in ("add", "update") if action in disabled_actions]
    verb_phrases = {
        "cn": {"add": "创建", "update": "修改"},
        "en": {"add": "creating", "update": "modifying"},
    }
    verbs = verb_phrases.get(language) or verb_phrases["cn"]
    if language == "en":
        phrase = "/".join(verbs[action] for action in ordered if action in verbs)
        action_desc = (
            "Cron action to execute; unavailable in this session: "
            f"{'/'.join(ordered)} (scheduled-job execution session forbids "
            f"{phrase} cron jobs)"
        )
    else:
        phrase = "或".join(verbs[action] for action in ordered if action in verbs)
        action_desc = (
            "要执行的 cron 操作；本会话不支持 "
            f"{'/'.join(ordered)}（定时任务执行会话禁止{phrase}定时任务）"
        )
    for tool in tools:
        card = getattr(tool, "card", None)
        if str(getattr(card, "name", "") or "") != "cron":
            continue
        description = str(getattr(card, "description", None) or "")
        if notice not in description:
            description = _apply_disabled_action_advertise_fixes(
                description, disabled_actions
            )
            original_list = (
                _CRON_ACTION_LIST_ORIGINAL.get(language)
                or _CRON_ACTION_LIST_ORIGINAL["cn"]
            )
            if original_list in description:
                description = description.replace(
                    original_list, _stripped_action_list(language, disabled_actions)
                )
            card.description = notice + description
        if getattr(card, "input_params", None) is not None:
            card.input_params = _apply_disabled_action_advertise_fixes(
                card.input_params, disabled_actions
            )
        input_params = getattr(card, "input_params", None)
        if not isinstance(input_params, dict):
            continue
        action = (input_params.get("properties") or {}).get("action")
        if not isinstance(action, dict) or not isinstance(action.get("enum"), list):
            continue
        action["enum"] = [
            item for item in action["enum"] if str(item) not in disabled_actions
        ]
        action["description"] = action_desc
    return tools


class _RestrictedCronBackend:
    """Backend view that forbids mutating cron jobs from a cron session.

    用于 cron 执行会话的工具集：统一 ``cron`` 工具的 ``add`` / ``update``
    动作与 ``cron_create_job`` / ``cron_update_job`` 分别汇聚到 ``create_job``
    / ``update_job``，在这里按开关统一拒绝，防止 cron 运行中再派生新 cron、
    或改写已有 cron（含自我续期/改期）；其余管理操作照常委托内层 backend。
    """

    def __init__(
        self,
        inner: CronToolBackend,
        *,
        allow_create: bool = True,
        allow_update: bool = True,
    ) -> None:
        self._inner = inner
        self._allow_create = allow_create
        self._allow_update = allow_update

    async def create_job(
        self,
        params: dict[str, Any],
        *,
        context: CronToolContext | None = None,
    ) -> dict[str, Any]:
        if not self._allow_create:
            _ = (params, context)
            raise ValueError(
                "Creating new cron jobs from a cron session is not allowed; "
                "manage existing jobs (list/get/delete/toggle/run) instead"
            )
        return await self._inner.create_job(params, context=context)

    async def update_job(
        self,
        job_id: str,
        patch: dict[str, Any],
        *,
        context: CronToolContext | None = None,
    ) -> dict[str, Any]:
        if not self._allow_update:
            _ = (job_id, patch, context)
            raise ValueError(
                "Updating cron jobs from a cron session is not allowed; "
                "manage existing jobs (list/get/delete/toggle/run) instead"
            )
        return await self._inner.update_job(job_id, patch, context=context)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


class CronRuntimeBridge:
    """Resolve the host cron backend for DeepAgents while keeping gateway diffs minimal."""

    def __init__(self) -> None:
        self._backend_override: CronToolBackend | None = None
        self._resolved_backend: CronToolBackend | None = None
        # 后台调度器启动 Task 的强引用集合：CPython 对未引用 Task 只持弱引用，
        # 不持有会被 GC 提前回收（"Task was destroyed but it is pending"），
        # 调度器未完成启动、定时任务到点无人调度。完成后经 done 回调移除，不泄漏。
        self._scheduler_start_tasks: set[asyncio.Task] = set()

    def set_backend(self, backend: CronToolBackend | None) -> None:
        self._backend_override = backend
        self._resolved_backend = backend

    def get_backend(self) -> CronToolBackend | None:
        if self._backend_override is not None:
            return self._backend_override
        if self._resolved_backend is not None:
            return self._resolved_backend

        backend: CronToolBackend = _CronToolsCronBackend(CronTools())
        self._resolved_backend = backend
        logger.info("[CronRuntimeBridge] CronTools backend initialized successfully")
        return backend

    def ensure_scheduler_started(self) -> None:
        """兼容性 no-op：AgentServer 不再启动调度器（Phase 4 单源收敛）。"""
        backend = self.get_backend()
        if backend is None:
            return

        if not isinstance(backend, _CronToolsCronBackend):
            return

        try:
            loop = asyncio.get_event_loop()
            if loop.is_running():
                task = asyncio.create_task(
                    self._start_scheduler_guarded(backend.ensure_scheduler_started())
                )
                # 持有强引用直到完成，避免被 GC 提前回收。
                self._scheduler_start_tasks.add(task)
                task.add_done_callback(self._scheduler_start_tasks.discard)
            else:
                loop.run_until_complete(backend.ensure_scheduler_started())
        except Exception as exc:
            logger.warning("[CronRuntimeBridge] Failed to start scheduler: %s", exc)

    @staticmethod
    async def _start_scheduler_guarded(coro: Any) -> None:
        """运行后台调度器启动协程并记录其内部异常。

        asyncio.create_task 外层的 try/except 只能捕获创建 Task 的同步异常；
        协程内部异常若不在此捕获，只会变成 "Task exception was never retrieved"，
        调用方（build_tools）完全无感知，表现为静默失败。
        """
        try:
            await coro
        except Exception:
            logger.warning(
                "[CronRuntimeBridge] Background scheduler start failed",
                exc_info=True,
            )

    def build_tools(
        self,
        *,
        context: Any,
        agent_id: Optional[str],
        language: str = "cn",
        allow_create: bool = True,
        allow_update: bool = True,
    ) -> list[Any]:
        """Build cron tools.

        Args:
            allow_create: False 时下掉创建类工具（``cron_create_job``）、
                摘除统一工具的 ``add`` 并让 ``add`` 动作运行时报错。用于
                cron 执行会话，禁止 cron 再派生新 cron。
            allow_update: False 时同样下掉 ``cron_update_job`` 与统一工具的
                ``update`` 动作，禁止 cron 会话内改写已有 cron（含自我
                续期/改期）。管理类工具（list/get/delete/toggle/preview）
                不受影响。
        """
        backend = self.get_backend()
        if backend is None:
            logger.warning("[CronRuntimeBridge] cron backend is not ready, skip builtin cron tools")
            return []

        # openjiuwen wrapper 只给 create/update 传 context；其余 cron 操作
        # （list/get/delete/toggle/preview/run_now）拿不到调用级 context，
        # 把 build_tools() 的稳定请求上下文绑到 backend，让这些操作也能带上
        # user_id / session_id / request_id 路由键（AgentOS 命中用户快照并把
        # 操作结果送回原对话）。
        if isinstance(backend, _CronToolsCronBackend):
            backend.bind_context(context)

        logger.info("[CronRuntimeBridge] Building cron tools for context: %s",
                    getattr(context, 'tool_scope', 'unknown'))
        effective_backend = backend
        if not allow_create or not allow_update:
            effective_backend = _RestrictedCronBackend(
                backend, allow_create=allow_create, allow_update=allow_update
            )
        tools = create_cron_tools(
            effective_backend,
            context=context,
            target_channels=[
                channel.value
                for channel in CronTargetChannel
                if is_scheduled_task_supported(channel.value)
            ],
            default_target_channel=None,
            agent_id=agent_id,
            language=language,
        )
        tools = list(tools or [])
        # cron 执行会话下架的独立工具：cron_create_job / cron_update_job。
        disabled_tool_names: set[str] = set()
        if not allow_create:
            disabled_tool_names.add("cron_create_job")
        if not allow_update:
            disabled_tool_names.add("cron_update_job")
        if disabled_tool_names:
            tools = [
                tool
                for tool in tools
                if getattr(getattr(tool, "card", None), "name", "") not in disabled_tool_names
            ]
            # 统一 cron 工具保留（list/get 等管理能力仍可用），但 schema
            # 层摘除被禁动作并声明不可用：运行时报错之外，让模型在调用前
            # 就看到"本会话不能建/改任务"，不再按 schema 宣传的动作反复尝试。
            disabled_actions: set[str] = set()
            if not allow_create:
                disabled_actions.add("add")
            if not allow_update:
                disabled_actions.add("update")
            tools = _patch_unified_cron_tool_restricted(
                tools, language=language, disabled_actions=disabled_actions
            )
        # 修正 openjiuwen 工具描述中的 dow 编号语义（1=SUN→0=SUN，与 croniter 一致），
        # 见模块顶部 _CRON_DOW_SEMANTIC_FIXES 说明。
        tools = _patch_cron_tool_cards(tools)
        # 前置「新会话执行」声明并修正 systemEvent 宣传句，见
        # _CRON_FRESH_SESSION_NOTICE 说明（Issue #7924）。
        tools = _patch_cron_fresh_session_semantics(tools, language=language)
        logger.info("[CronRuntimeBridge] Built %d cron tools (create_enabled=%s, update_enabled=%s): %s",
                    len(tools),
                    allow_create,
                    allow_update,
                    [tool.card.name if hasattr(tool, 'card') else str(tool) for tool in tools])
        return tools


async def query_authoritative_cron_job(
    job_id: str, *, user_id: str, request_id: str = "", session_id: str = "",
) -> dict[str, Any] | None:
    """Query with explicit trusted ownership, independent of bound tool contexts."""
    backend = _CronToolsCronBackend(CronTools())
    return await backend.get_authoritative_job(
        job_id, user_id=user_id, request_id=request_id, session_id=session_id,
    )
