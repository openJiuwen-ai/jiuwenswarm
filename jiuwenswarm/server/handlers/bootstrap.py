# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""连接刚接上时的三件事。

初始化连接：对方先报自己能做什么，服务器回自己能做什么。
创建会话：新开一段对话。
从旧会话分出新会话：照着一段已经有的对话，另开一段新的。

ACP 是编辑器走的那条连接。它报上来的能力按这条连接记住，
后面的请求还能用到。
"""

from __future__ import annotations

import asyncio
import functools
import logging
import sys

from jiuwenswarm.common.schema.agent import AgentResponse
from jiuwenswarm.runtime.session_provisioner import (
    SessionCreateInput,
    SessionForkInput,
    SessionProvisionCommitContext,
    SessionProvisionCommitTiming,
    SessionProvisionError,
    SessionProvisionState,
)
from jiuwenswarm.server.context import RequestContext

logger = logging.getLogger(__name__)


async def handle_initialize(ctx: RequestContext) -> None:
    """处理初始化连接。

    让 Agent 管理器做完初始化，再把服务器自己的能力回给对方。
    """
    request = ctx.request
    services = ctx.services
    from jiuwenswarm.server.runtime.agent_manager import ACP_DEFAULT_CAPABILITIES

    logger.info("[AgentServer] initialize: request_id=%s channel_id=%s", request.request_id, request.channel_id)

    try:
        params = request.params if isinstance(request.params, dict) else {}
        from jiuwenswarm.server.handlers.acp_session import (
            ACP_SESSION_EXTENSION,
            native_acp_session_response,
        )

        if request.channel_id == "acp" and isinstance(params.get(ACP_SESSION_EXTENSION), dict):
            payload = await native_acp_session_response(services.execution_runtime(), request)
            resp = AgentResponse(
                request_id=request.request_id, channel_id=request.channel_id,
                ok=True, payload=payload,
            )
            await ctx.sink.send_response(resp)
            return

        client_capabilities = params.get("clientCapabilities", {})
        logger.info(
            "[AgentServer] initialize clientCapabilities: %s",
            client_capabilities,
        )

        extra_config = {
            "protocol_version": params.get("protocolVersion", "0.1.0"),
            "client_capabilities": client_capabilities,
        }
        if request.channel_id == "acp":
            services.set_acp_client_capabilities(ctx.connection_id, client_capabilities)

        channel_id = request.channel_id or "default"
        capabilities = await services.agent_manager.initialize(
            channel_id=channel_id,
            extra_config=extra_config,
        )
        if capabilities is None:
            capabilities = ACP_DEFAULT_CAPABILITIES.copy()

        resp = AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            ok=True,
            payload=capabilities,
        )
        await ctx.sink.send_response(resp)

        logger.info("[AgentServer] initialize completed: capabilities=%s", capabilities)

    except Exception as e:
        logger.exception("[AgentServer] initialize failed: %s", e)  # noqa: TRY401
        resp = AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            ok=False,
            payload={"error": str(e)},
        )
        await ctx.sink.send_response(resp)


async def _reload_session_create_quota_policies_if_enabled() -> None:
    """``session.create`` 前刷新策略；身份由 ``bind_request_tenant`` 信封覆盖整次请求。"""
    from jiuwenswarm.enterprise.capabilities.workspace.quota import (
        is_workspace_quota_enabled,
    )
    from jiuwenswarm.enterprise.capabilities.workspace.policy_reload import (
        reload_quota_policies_from_gateway_db,
    )

    if not is_workspace_quota_enabled():
        return
    await reload_quota_policies_from_gateway_db()


async def _reject_session_create_if_quota_blocked(ctx: RequestContext) -> bool:
    """超限时拒绝新建会话；返回 True 表示已回写错误响应。

    依赖请求信封上的明文三元组与租户根（``bind_request_tenant``）。
    """
    from jiuwenswarm.common.request_identity import web_routing_identity
    from jiuwenswarm.enterprise.capabilities.workspace.quota import (
        WorkspaceQuotaExceeded,
        check_workspace_write,
        is_workspace_quota_enabled,
    )

    if not is_workspace_quota_enabled():
        return False

    request = ctx.request
    # agent_id: prefer the display identity (metadata.agent_identity.agent_id,
    # set by gateway from X-Agent-Identity-Id header) which carries the
    # user-facing agent_name that quota expressions match against; fall back to
    # metadata.routing.agent_id for deployments where the display identity is
    # absent (issue #7427, CR-11164-02). The gateway's X-Agent-Id header (→
    # top-level metadata.agent_id) carries an MD5-hashed invoke id, NOT the
    # agent_name — it is intentionally not read here. Same contract as
    # team/handlers.request_identity.
    metadata = request.metadata if isinstance(request.metadata, dict) else {}
    agent_identity = metadata.get("agent_identity") or {}
    if not isinstance(agent_identity, dict):
        agent_identity = {}
    agent_id = str(
        agent_identity.get("agent_id")
        or web_routing_identity(metadata).get("agent_id")
        or ""
    ).strip()
    try:
        # 与 init_session_metadata 写盘门禁同量级的最小净增探测。
        # 冷缓存/近限时可能同步 du，放线程避免堵事件循环（对齐 fs_quota_guard）。
        await asyncio.to_thread(
            functools.partial(check_workspace_write, additional_bytes=64, agent_id=agent_id)
        )
    except WorkspaceQuotaExceeded:
        resp = AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            ok=False,
            payload={
                "error": "WORKSPACE_QUOTA_EXCEEDED",
                "code": "WORKSPACE_QUOTA_EXCEEDED",
                "detail": "WORKSPACE_QUOTA_EXCEEDED",
            },
        )
        await ctx.sink.send_response(resp)
        return True
    return False


async def handle_session_create(ctx: RequestContext) -> None:
    """Translate ``session.create`` between WebSocket wire and Runtime."""
    request = ctx.request
    services = ctx.services
    operation = "session.create"
    logger.info(
        "[AgentServer] %s: request_id=%s",
        operation,
        request.request_id,
    )

    runtime = None
    prepared = None
    response_delivered = False

    async def abort_prepared(
        primary_error: BaseException | None,
    ) -> None:
        if (
            runtime is None
            or prepared is None
            or prepared.state is not SessionProvisionState.PREPARED
        ):
            return
        try:
            await runtime.abort_session_provision(prepared)
        except asyncio.CancelledError:
            if primary_error is None:
                raise
            logger.warning(
                "[AgentServer] session.create abort was cancelled while "
                "preserving %s",
                type(primary_error).__name__,
            )
        except Exception as abort_error:  # noqa: BLE001
            logger.warning(
                "[AgentServer] session.create abort failed while preserving %s: %s",
                (
                    type(primary_error).__name__
                    if primary_error is not None
                    else "normal completion"
                ),
                abort_error,
            )

    try:
        await _reload_session_create_quota_policies_if_enabled()
        if await _reject_session_create_if_quota_blocked(ctx):
            return

        channel_id = request.channel_id or "default"
        params = request.params if isinstance(request.params, dict) else {}
        persist_session_supplied = "persist_session" in params
        raw_persist_session = params.get("persist_session", False)
        if not isinstance(raw_persist_session, bool):
            raise SessionProvisionError(
                "persist_session must be a boolean",
                code="BAD_REQUEST",
            )

        if "moa_enabled" in params and not isinstance(params["moa_enabled"], bool):
            raise SessionProvisionError(
                "moa_enabled must be a boolean",
                code="BAD_REQUEST",
            )

        explicit_work_mode_marker = params.get("_work_mode_explicit")
        requested = params.get("session_id")
        requested_session_id = (
            requested.strip() if isinstance(requested, str) else ""
        )
        if requested_session_id and str(channel_id).strip().lower() == "tui":
            logger.warning(
                "[AgentServer] TUI supplied session_id via session.create; "
                "bypassing prewarm compatibility path: session_id=%s",
                requested_session_id,
            )

        runtime = services.execution_runtime()
        await runtime.start()
        prepared = await runtime.prepare_session_create(
            SessionCreateInput(
                channel_id=channel_id,
                requested_session_id=requested_session_id or None,
                previous_session_id=str(
                    params.get("previous_session_id") or ""
                ).strip(),
                create_token=str(params.get("create_token") or "").strip(),
                permissions_profile=params.get("permissions_profile"),
                persist_session=raw_persist_session,
                persist_session_supplied=persist_session_supplied,
                mode=params.get("mode", "agent"),
                previous_mode=params.get("previous_mode"),
                is_swarm=bool(params.get("is_swarm")),
                team_hint=bool(params.get("team")),
                project_id=params.get("project_id", ""),
                project_dir=params.get("project_dir", ""),
                cwd=params.get("cwd", ""),
                work_mode=params.get("work_mode"),
                work_mode_explicit=(
                    explicit_work_mode_marker
                    if isinstance(explicit_work_mode_marker, bool)
                    else None
                ),
                title=params.get("title", ""),
                user_id=str(
                    getattr(request, "user_id", "")
                    or params.get("user_id", "")
                    or ""
                ).strip(),
                model_name=str(params.get("model_name") or "").strip(),
                model_selection=params.get("model_selection"),
                model_mode=params.get("model_mode"),
                moa_enabled=params.get("moa_enabled"),
                cron_id=str(params.get("cron_id") or "").strip(),
                client_app=str(params.get("client_app") or "").strip(),
                execution_profile=params.get("execution_profile", "default"),
                role_instructions=params.get("role_instructions", ""),
                npc_team=params.get("npc_team"),
                role_tools=params.get("tools"),
                npc_session=params.get("npc_session", False),
            )
        )
        params.pop("_work_mode_explicit", None)
        result = prepared.result

        # Preserve the established mutation visible to in-process callers.
        params["project_id"] = result.project_id
        params["project_dir"] = result.project_dir
        params["work_mode"] = result.work_mode
        params["mode"] = result.canonical_mode

        payload = {
            "sessionId": result.session_id,
            "session_id": result.session_id,
            "projectId": result.project_id,
            "projectDir": result.project_dir,
            "workMode": result.work_mode,
            "persist_session": result.persist_session,
            "moa_enabled": result.moa_enabled,
            "prewarm_hit": result.prewarm_hit,
            "prewarm_status": result.prewarm_status,
        }
        if result.permission_selection is not None:
            payload["permission_selection"] = result.permission_selection
        if result.session_equipment is not None:
            payload["session_equipment"] = result.session_equipment
        if result.execution_profile != "default":
            payload["execution_profile"] = result.execution_profile
            payload["mode"] = result.canonical_mode
        if result.npc_session:
            payload["npc_session"] = True
        if result.explicit_id_compatibility:
            payload.update(
                {
                    "created": result.created,
                    "mode": result.canonical_mode,
                }
            )

        response = AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            ok=True,
            payload=payload,
        )
        await ctx.sink.send_response(response)
        response_delivered = True

        await runtime.commit_session_provision(
            prepared,
            timing=SessionProvisionCommitTiming.AFTER_RESULT_DELIVERY,
            context=SessionProvisionCommitContext(
                foreground_scope_id=str(params.get("view_id") or f"ws:{ctx.connection_id}")
            ),
        )
        logger.info(
            "[AgentServer] %s completed: session_id=%s",
            operation,
            result.session_id,
        )
    except SessionProvisionError as error:
        logger.warning("[AgentServer] %s rejected: %s", operation, error)
        await abort_prepared(error)
        if response_delivered:
            return
        payload = {"error": str(error)}
        if error.code is not None:
            payload["code"] = error.code
        response = AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            ok=False,
            payload=payload,
        )
        await ctx.sink.send_response(response)
    except Exception as error:
        logger.exception("[AgentServer] %s failed: %s", operation, error)  # noqa: TRY401
        await abort_prepared(error)
        if response_delivered:
            return
        response = AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            ok=False,
            payload={"error": str(error)},
        )
        await ctx.sink.send_response(response)
    finally:
        await abort_prepared(sys.exception())


async def handle_session_fork(ctx: RequestContext) -> None:
    """从旧会话分出一段新会话，再把新会话编号回给对方。"""
    request = ctx.request
    services = ctx.services
    logger.info(
        "[AgentServer] session.fork: request_id=%s", request.request_id
    )

    runtime = None
    prepared = None
    try:
        params = request.params if isinstance(request.params, dict) else {}
        if "side_conversation" in params:
            raise SessionProvisionError(
                "side_conversation is no longer supported",
                code="BAD_REQUEST",
            )
        source = str(params.get("source_session_id") or "").strip()
        target = str(params.get("target_session_id") or "").strip()
        fork_title = str(params.get("title") or "").strip()
        equipment_override = params.get("session_equipment_override")
        if equipment_override is not None and not isinstance(equipment_override, dict):
            raise SessionProvisionError(
                "session_equipment_override must be an object",
                code="BAD_REQUEST",
            )
        fork_point = params.get("fork_point")
        if not isinstance(fork_point, dict):
            fork_point = {}
        channel_id = request.channel_id or "default"

        if not source:
            raise SessionProvisionError(
                "source_session_id is required",
                code="BAD_REQUEST",
            )

        runtime = services.execution_runtime()
        await runtime.start()
        prepared = await runtime.prepare_session_fork(
            SessionForkInput(
                channel_id=channel_id,
                source_session_id=source,
                target_session_id=target or None,
                title=fork_title,
                cutoff_message_id=str(
                    fork_point.get("message_id") or ""
                ).strip(),
                cutoff_role=str(fork_point.get("role") or "").strip(),
                cutoff_content=str(fork_point.get("content") or ""),
                cutoff_timestamp=fork_point.get("timestamp"),
                session_equipment_override=equipment_override,
            )
        )
        result = await runtime.commit_session_provision(
            prepared,
            timing=SessionProvisionCommitTiming.BEFORE_RESULT_DELIVERY,
        )

        resp = AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            ok=True,
            payload={
                "session_id": result.session_id,
                "source_session_id": result.source_session_id,
                "title": result.title,
                "moa_enabled": result.moa_enabled,
            },
        )
        await ctx.sink.send_response(resp)

        logger.info(
            "[AgentServer] session.fork completed: source=%s target=%s title=%s",
            source,
            result.session_id,
            result.title,
        )

    except SessionProvisionError as e:
        logger.warning("[AgentServer] session.fork rejected: %s", e)
        payload = {"error": str(e)}
        if e.code is not None:
            payload["code"] = e.code
        resp = AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            ok=False,
            payload=payload,
        )
        await ctx.sink.send_response(resp)
    except ValueError as e:
        logger.warning("[AgentServer] session.fork ValueError: %s", e)
        code = (
            "NOT_FOUND" if "not found" in str(e)
            else "ALREADY_EXISTS" if "already exists" in str(e)
            else "BAD_REQUEST"
        )
        resp = AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            ok=False,
            payload={"error": str(e), "code": code},
        )
        await ctx.sink.send_response(resp)
    except Exception as e:
        logger.exception("[AgentServer] session.fork failed: %s", e)  # noqa: TRY401
        resp = AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            ok=False,
            payload={"error": str(e)},
        )
        await ctx.sink.send_response(resp)
    finally:
        if (
            runtime is not None
            and prepared is not None
            and prepared.state is SessionProvisionState.PREPARED
        ):
            primary_error = sys.exception()
            try:
                await runtime.abort_session_provision(prepared)
            except asyncio.CancelledError:
                if primary_error is None:
                    raise
                logger.warning(
                    "[AgentServer] session.fork abort was cancelled while "
                    "preserving %s",
                    type(primary_error).__name__,
                )
            except Exception as abort_exc:  # noqa: BLE001
                logger.warning(
                    "[AgentServer] session.fork abort failed: %s",
                    abort_exc,
                )
