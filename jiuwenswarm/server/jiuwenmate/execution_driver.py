"""Run one Execution through agent-core and report how it ended.

The driver builds this Execution's ports (the shared commit and budget ports, a
window backend bound to its own Session and the read scope of its colleague's
office directory), consumes core's event stream to the
end, and maps the terminal event to a Request outcome. When the stream ends,
core has already released its instance. Whatever happens, candidate copies are
forgotten and admitted model calls that were never reported are settled as
unknown usage. The driver never changes the Request's state itself.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from contextlib import aclosing
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Literal

from openjiuwen.harness import persistent_agent as core

from jiuwenswarm.server.jiuwenmate.budget_repository import BudgetRepository
from jiuwenswarm.server.jiuwenmate.conversation_archive import ConversationArchive
from jiuwenswarm.server.jiuwenmate.conversation_search import ConversationSearch
from jiuwenswarm.server.jiuwenmate.group_chat_repository import GroupChatRepository
from jiuwenswarm.server.jiuwenmate.group_collaboration import build_group_execution_guidance
from jiuwenswarm.server.jiuwenmate.group_directory import prepare_group_directory_invocation
from jiuwenswarm.server.jiuwenmate.group_search_cursor_repository import GroupSearchCursorRepository
from jiuwenswarm.server.jiuwenmate.execution_models import (
    ExecutionRecord,
    RequestRecord,
    RequestState,
    build_execution_context,
)
from jiuwenswarm.server.jiuwenmate.execution_repository import ExecutionRepository
from jiuwenswarm.server.jiuwenmate.ports.budget import HostBudgetPort
from jiuwenswarm.server.jiuwenmate.ports.commit import CommitQueue, HostCommitPort
from jiuwenswarm.server.jiuwenmate.ports.window_backend import WindowBackendStore
from jiuwenswarm.server.jiuwenmate.ports.workspace_access import HostWorkspaceAccess, WorkspaceStore
from jiuwenswarm.server.jiuwenmate.ports.group_chat import (
    GroupAuthorizationError, HostGroupChatPort, MembershipVerifier, unavailable_membership,
)
from jiuwenswarm.server.jiuwenmate.spec_provider import ConfigSnapshot, CONTINUATION_CHAIN_LIMIT, build_invocation
from jiuwenswarm.server.jiuwenmate.permission_cleanup import discard_permission_confirmation
from jiuwenswarm.server.jiuwenmate.models import PersistentAgentError
from jiuwenswarm.server.jiuwenmate.bash_runtime import (
    bind_bash_runtime, close_bash_runtime, shell_environment_guidance,
)
from jiuwenswarm.server.jiuwenmate.dropped_stream_retry import install_dropped_stream_retry
from jiuwenswarm.server.jiuwenmate.media.vision_runtime import vision_guidance
from jiuwenswarm.server.jiuwenmate.lark_cli_runtime import FeishuCliRuntime
from jiuwenswarm.server.jiuwenmate.agent_mail_runtime import AgentMailRuntimeService
from jiuwenswarm.server.jiuwenmate.agent_mail_tool import prepare_agent_mail_invocation
from jiuwenswarm.server.jiuwenmate.swarmchat.roster_tool import prepare_group_roster_invocation
from jiuwenswarm.server.jiuwenmate.welink_office_tool import prepare_welink_office_invocation, welink_execution_guidance
from jiuwenswarm.server.jiuwenmate.dingtalk_cli_tool import (
    DingTalkCliCommitGuard,
    dingtalk_execution_guidance,
    prepare_dingtalk_cli_invocation,
)
from jiuwenswarm.server.jiuwenmate.dingtalk_cli_runtime import DingTalkCliRuntimeService
from jiuwenswarm.server.jiuwenmate.permission_runtime import EMPLOYEE_PERMISSION_RAIL_FACTORY
from jiuwenswarm.server.jiuwenmate.permission_approval_repository import PermissionApprovalRepository
from jiuwenswarm.server.jiuwenmate.presentation_package import install_presentation_handoff
from jiuwenswarm.server.jiuwenmate.workspace_relative_tools import install_office_relative_write_tools

from jiuwenswarm.server.jiuwenmate.private_reasoning import (
    PrivateReasoningEvent, install_private_reasoning, prepare_private_reasoning_invocation,
)

install_private_reasoning()
install_dropped_stream_retry()
install_office_relative_write_tools()
install_presentation_handoff()

logger = logging.getLogger(__name__)

AbortReason = Literal["cancel", "stop"]
ExecuteEntry = Callable[..., AsyncIterator[core.AgentEvent]]
AbortEntry = Callable[..., Awaitable[None]]
SnapshotSource = Callable[[str, str, str], ConfigSnapshot]
GroupRosterSource = Callable[[str, str, str], Sequence[Mapping[str, Any]]]

_TERMINAL = frozenset({core.EventType.EXECUTION_FINAL, core.EventType.EXECUTION_PAUSED})


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _default_execute(spec, context, inputs) -> AsyncIterator[core.AgentEvent]:
    return core.execute_persistent_request(spec, context, inputs)


async def _default_abort(context, *, reason: AbortReason) -> None:
    await core.abort_persistent_request(context, reason=reason)


def outcome_of(terminal: core.AgentEvent | None) -> str:
    """Request outcome for the Execution's terminal event; none at all means it failed."""
    if terminal is None:
        return "failed"
    if terminal.event_type == core.EventType.EXECUTION_FINAL:
        return terminal.payload.status
    return "stopped" if terminal.payload.reason == "stopped" else "paused"


def _session_workspace_guidance(session_id: str, session_workspace: Path, output_dir: Path) -> str:
    """Describe this Session's draft and final-output directories to the Invocation."""
    return (
        "# 本次执行的文件目录\n\n"
        f"本次 Session 的中间产物目录是 `{session_workspace}`（工作空间相对路径 `sessions/{session_id}/`）。"
        "普通中间文件直接放在该目录根下；仅 Lark Slides 专用的计划、截图等放在该目录的 `.lark-slides/`。"
        "不要读取或修改其他 Session 的草稿。\n"
        f"需要交付给用户的最终文件放入本 Session 的输出目录 `{output_dir}` "
        f"（工作空间相对路径 `sessions/{session_id}/output/`）。"
        f"最终文件从中间目录复制或移动到 `sessions/{session_id}/output/` 后，再用 `share_file` 登记该相对路径下的文件。"
        "不要读取其他 Session 的输出文件；跨群消息搜索不会授权读取其他 Session 的文件。"
    )


class ExecutionHandle:
    """Control of one running Execution; a reason given before core starts is handed over on start."""

    def __init__(self, abort: AbortEntry) -> None:
        self._abort = abort
        self._context: core.PersistentBuildContext | None = None
        self.reason: AbortReason | None = None
        self.media_tasks: set[asyncio.Task] = set()

    async def abort(self, reason: AbortReason) -> None:
        if self.reason is None:
            self.reason = reason
        media_tasks = tuple(self.media_tasks)
        for task in media_tasks:
            task.cancel()
        if media_tasks:
            await asyncio.gather(*media_tasks, return_exceptions=True)
        if self._context is not None:
            await self._abort(self._context, reason=reason)

    async def attach(self, context: core.PersistentBuildContext) -> None:
        self._context = context
        if self.reason is not None:
            await self._abort(context, reason=self.reason)


class ExecutionDriver:
    def __init__(
        self,
        *,
        snapshots: SnapshotSource,
        commit_port: HostCommitPort,
        queue: CommitQueue,
        budget_port: HostBudgetPort,
        budgets: BudgetRepository,
        windows: WindowBackendStore,
        workspaces: WorkspaceStore,
        groups: GroupChatRepository | None = None,
        group_archive: ConversationArchive | None = None,
        sessions: ExecutionRepository | None = None,
        verify_group_membership: MembershipVerifier = unavailable_membership,
        refresh_group_messages=None,
        group_roster: GroupRosterSource | None = None,
        execute: ExecuteEntry = _default_execute,
        abort: AbortEntry = _default_abort,
        clock: Callable[[], datetime] = _utc_now,
        cli: FeishuCliRuntime | None = None,
        agent_mail_runtime: AgentMailRuntimeService | None = None,
        dingtalk_cli_runtime: DingTalkCliRuntimeService | None = None,
        permission_approvals: PermissionApprovalRepository | None = None,
        group_sharing=None,
        swarmchat_service=None,
        private_reasoning_observer: Callable[[PrivateReasoningEvent], None] | None = None,
    ) -> None:
        self._private_reasoning_observer = private_reasoning_observer
        self._snapshots = snapshots
        self._swarmchat_service = swarmchat_service
        self._commit_port = commit_port
        self._queue = queue
        self._budget_port = budget_port
        self._budgets = budgets
        self._windows = windows
        self._workspaces = workspaces
        self._groups = groups
        self._group_archive = group_archive
        self._group_search = ConversationSearch(group_archive) if group_archive is not None else None
        cursor_db = groups.db_path if groups is not None else None
        if cursor_db is None and swarmchat_service is not None and sessions is not None:
            cursor_db = sessions.db_path
        self._group_search_cursors = GroupSearchCursorRepository(cursor_db) if cursor_db is not None else None
        self._sessions = sessions
        self._verify_group_membership = verify_group_membership
        self._refresh_group_messages = refresh_group_messages
        self._group_roster = group_roster
        self._execute = execute
        self._abort = abort
        self._clock = clock
        self._cli = cli or FeishuCliRuntime(windows.db_path.parent)
        self._agent_mail_runtime = agent_mail_runtime
        self._dingtalk_cli_runtime = dingtalk_cli_runtime
        self._permission_approvals = permission_approvals
        self._group_sharing = group_sharing

    def new_handle(self) -> ExecutionHandle:
        return ExecutionHandle(self._abort)

    async def _prepare_runtime_spec(self, spec, context, record):
        directory = self._groups
        if self._swarmchat_service is not None and record.namespace_id == "local":
            from jiuwenswarm.server.jiuwenmate.swarmchat.membership import ColleagueGroupDirectory, require_membership

            owner = None
            if record.route_snapshot is not None and record.route_snapshot.channel == "swarmchat":
                group, _ = require_membership(record.route_snapshot.target_id, record.agent_id)
                owner = group["user_id"]
            directory = ColleagueGroupDirectory(self._groups, self._swarmchat_service, owner=owner)
        spec = prepare_group_directory_invocation(spec, context, directory)
        spec = await prepare_agent_mail_invocation(spec, context, self._agent_mail_runtime)
        spec = await prepare_group_roster_invocation(
            spec, context, record, self._sessions, self._swarmchat_service,
        )
        spec = await prepare_dingtalk_cli_invocation(
            spec, context, self._dingtalk_cli_runtime,
            request_input=record.request_input, route_snapshot=record.route_snapshot,
        )
        spec = prepare_welink_office_invocation(
            spec, context, request_input=record.request_input, route_snapshot=record.route_snapshot,
            settings_path=self._windows.db_path,
        )
        if self._sessions is not None:
            session = await asyncio.to_thread(self._sessions.get_session, record.namespace_id, record.session_id)
            if session.conversation.kind == "web_direct":
                spec = prepare_private_reasoning_invocation(
                    spec, context, self._sessions, self._private_reasoning_observer,
                )
        return spec

    async def permission_cleanup_fingerprint(self, record, approval) -> str:
        """Read durable identity; reconstruct legacy records through the same trusted preparation path."""
        saved = await asyncio.to_thread(
            self._sessions.runtime_fingerprint, record.namespace_id, record.request_id, approval.execution_id,
        )
        if saved is not None:
            return saved
        snapshot = await asyncio.to_thread(self._snapshots, record.namespace_id, record.agent_id, record.config_version)
        if (snapshot.agent_id, snapshot.config_version, snapshot.fingerprint) != (
            record.agent_id, record.config_version, record.config_fingerprint,
        ):
            raise PersistentAgentError(
                "approval configuration does not match the original request", code="INVALID_CONFIG",
            )
        spec = snapshot.load_spec()
        if spec.continuation_chain_limit is None:
            spec = spec.model_copy(update={"continuation_chain_limit": CONTINUATION_CHAIN_LIMIT})
        executions = await asyncio.to_thread(self._sessions.executions, record.namespace_id, record.request_id)
        execution = next((item for item in executions if item.execution_id == approval.execution_id), None)
        if execution is None:
            raise PersistentAgentError("approval execution is not part of this request", code="NOT_FOUND")
        context = SimpleNamespace(
            execution=build_execution_context(record, execution, capability_snapshot=snapshot.enabled_features),
            extras={},
        )
        spec = await self._prepare_runtime_spec(spec, context, record)
        return spec.fingerprint()

    async def run(self, state: RequestState, execution: ExecutionRecord, handle: ExecutionHandle) -> str:
        record = state.record
        context = None
        execution_media = None
        try:
            window_generation = ''
            if self._group_sharing is not None:
                window_generation = await asyncio.to_thread(
                    self._group_sharing.repository.bind_request_window,
                    record.namespace_id, record.agent_id, record.session_id, record.request_id,
                )
            session_workspace = self._workspaces.ensure_session(
                record.namespace_id, record.agent_id, record.session_id
            )
            office = self._workspaces.path(record.namespace_id, record.agent_id)
            from jiuwenswarm.server.jiuwenmate.media.execution_media import ExecutionMediaScope
            inbound_directory = None
            route = record.route_snapshot
            if route is not None and route.channel == "welink" and route.source_message_id:
                from jiuwenswarm.server.jiuwenmate.welink_inbound import welink_media_directory
                inbound_directory = welink_media_directory(office, route.source_message_id)
            execution_media = ExecutionMediaScope(session_workspace, inbound_directory=inbound_directory)
            output_dir = session_workspace / "output"
            snapshot = await asyncio.to_thread(
                self._snapshots, record.namespace_id, record.agent_id, record.config_version
            )
            published_spec = snapshot.load_spec()
            permission_profile = getattr(published_spec, "permission_profile", "default")
            workspace = HostWorkspaceAccess(
                self._workspaces,
                record.namespace_id,
                record.agent_id,
                knowledge_root=snapshot.knowledge_root,
                permission_profile=permission_profile,
                enforce_session_boundary=record.request_input.kind == "group_message",
            )
            group_chat_port = None
            has_group_history_store = self._group_search_cursors is not None and self._sessions is not None
            can_read_groups = (
                record.request_input.kind in ("direct_message", "group_message")
                and self._groups is not None
                and (self._group_archive is not None)
            )
            if can_read_groups and self._group_search is not None and has_group_history_store:
                group_chat_port = HostGroupChatPort(
                    self._groups, self._group_archive, self._sessions,
                    namespace_id=record.namespace_id, agent_id=record.agent_id,
                    verify_membership=self._verify_group_membership,
                    refresh_messages=self._refresh_group_messages,
                    search=self._group_search,
                    cursors=self._group_search_cursors,
                    clock=self._clock,
                )
                if self._swarmchat_service is not None:
                    def related_agents(namespace_id, agent_id):
                        config = self._swarmchat_service.get_config(namespace_id, agent_id)
                        return [item.agent_id for item in self._swarmchat_service.list_agents(namespace_id)
                                if item.config_id == config.agent_id and item.enabled]
                    group_chat_port.set_related_agents(related_agents)
                if self._group_sharing is not None:
                    from jiuwenswarm.server.jiuwenmate.group_sharing_service import GuardedGroupChatPort

                    group_chat_port = GuardedGroupChatPort(group_chat_port, self._group_sharing)
            has_im_group_port = group_chat_port is not None
            if self._swarmchat_service is not None and has_group_history_store and record.namespace_id == "local":
                from jiuwenswarm.server.jiuwenmate.swarmchat.port import (
                    CompositeGroupChatPort, SwarmChatGroupChatPort,
                )

                swarm_port = SwarmChatGroupChatPort(
                    self._sessions, self._swarmchat_service,
                    self._group_search_cursors,
                ).bind(record.namespace_id, record.agent_id)
                if group_chat_port is not None:
                    group_chat_port = CompositeGroupChatPort(
                        group_chat_port, swarm_port, self._sessions, self._group_search_cursors,
                    )
                elif record.route_snapshot is not None and record.route_snapshot.channel == "swarmchat":
                    group_chat_port = swarm_port
            dingtalk_commit_guard = DingTalkCliCommitGuard(self._commit_port)
            ports = core.PersistentPorts(
                commit=dingtalk_commit_guard,
                budget=self._budget_port,
                window_backend=self._windows.bind(
                    record.namespace_id, record.agent_id, record.session_id, generation=window_generation,
                ),
                workspace_access=workspace,
                workspace_write_access=workspace,
                group_chat=group_chat_port,
                permission_rail_factory=EMPLOYEE_PERMISSION_RAIL_FACTORY,
            )
            guidance = None
            if (
                record.request_input.kind == "group_message"
                and self._group_roster is not None
                and self._sessions is not None
            ):
                session = await asyncio.to_thread(self._sessions.get_session, record.namespace_id, record.session_id)
                if session.conversation.kind == "group":
                    try:
                        roster = await asyncio.to_thread(
                            self._group_roster,
                            record.namespace_id,
                            session.conversation.key,
                            record.agent_id,
                        )
                    except Exception as exc:
                        logger.warning(
                            "[JiuwenMate] group collaboration roster unavailable: request=%s error_type=%s",
                            record.request_id,
                            type(exc).__name__,
                        )
                        roster = []
                    guidance = build_group_execution_guidance(roster)
            swarm_session = (self._sessions.get_session(record.namespace_id, record.session_id)
                             if self._sessions is not None else None)
            if swarm_session is not None and swarm_session.conversation.kind == "swarm_group":
                from jiuwenswarm.server.jiuwenmate.swarmchat.membership import require_membership
                from jiuwenswarm.server.jiuwenmate.swarmchat.files import execution_guidance

                group, _ = require_membership(swarm_session.conversation.key, record.agent_id)
                guidance = execution_guidance(group, record.agent_id)
            guidance_items = (
                await shell_environment_guidance(getattr(published_spec, "language", None) or "cn"),
                guidance,
                dingtalk_execution_guidance(record.route_snapshot, card=published_spec.card),
                welink_execution_guidance(record.route_snapshot),
                _session_workspace_guidance(record.session_id, session_workspace, output_dir),
                vision_guidance(),
            )
            addenda = [item for item in guidance_items if item]
            spec, context = build_invocation(
                snapshot,
                record,
                execution,
                ports=ports,
                system_prompt_addendum="\n\n".join(addenda),
            )
            from jiuwenswarm.server.jiuwenmate.media.execution_media import SCOPE_KEY as MEDIA_SCOPE_KEY
            context.extras[MEDIA_SCOPE_KEY] = execution_media
            spec = await self._prepare_runtime_spec(spec, context, record)
            if self._sessions is not None:
                await asyncio.to_thread(
                    self._sessions.bind_runtime_fingerprint, record.namespace_id, record.request_id,
                    execution.execution_id, context.execution.config_fingerprint,
                )
            dingtalk_commit_guard.bind_context(context)
            group_cli = None
            if has_im_group_port and self._group_sharing is not None:
                from jiuwenswarm.server.jiuwenmate.cli_group_sharing import CliGroupSharing

                group_cli = CliGroupSharing(sharing=self._group_sharing, group_port=group_chat_port,
                                            cli=self._cli, session_workspace=session_workspace)
            bind_bash_runtime(
                context,
                office=office,
                cli=self._cli,
                permission_profile=getattr(spec, "permission_profile", permission_profile),
                group_cli=group_cli,
            )
            await handle.attach(context)
            inputs = record.request_input
            if record.request_input.kind == "group_message" and ports.group_chat is not None:
                trigger = await ports.group_chat.current_trigger(context.execution, inputs.trigger_message_id)
                if trigger is None or trigger.status in {"recalled", "unavailable"}:
                    raise PersistentAgentError("group trigger is no longer readable", code="TRIGGER_UNAVAILABLE")
                source = trigger
                if inputs.source is not None:
                    # Refresh content, not the audience already verified by JM-08.
                    source = trigger.model_copy(update={"mention_ids": inputs.source.mention_ids})
                inputs = inputs.model_copy(update={"source": source,
                    "text": trigger.text or ("[附件消息]" if trigger.attachment_refs else "[群消息正文为空]"),
                    "attachment_refs": trigger.attachment_refs})
                from dataclasses import replace
                from jiuwenswarm.server.jiuwenmate.media.feishu_inbound_media import prepare_feishu_images

                from jiuwenswarm.server.jiuwenmate.media.execution_media import run_media_stage
                try:
                    inbound_images = await run_media_stage(
                        prepare_feishu_images(replace(record, request_input=inputs), session_workspace), handle)
                except asyncio.CancelledError:
                    if handle.reason is not None:
                        return "cancelled" if handle.reason == "cancel" else "stopped"
                    raise

                async def check_image_source():
                    current = await ports.group_chat.current_trigger(context.execution, inputs.trigger_message_id)
                    if current is None or current.status in {"recalled", "unavailable"}:
                        raise PersistentAgentError("图片原消息已不可读，请重新发送。", code="TRIGGER_UNAVAILABLE")
                execution_media.source_guard = check_image_source
                if inbound_images is not None:
                    execution_media.inbound = inbound_images
                    inbound_images.source_guard = check_image_source
                    inputs = inputs.model_copy(update={"text": inputs.text + "\n\n" + inbound_images.guidance()})
            terminal = None
            approval = (
                await asyncio.to_thread(
                    self._permission_approvals.resume_reply, record.namespace_id, record.request_id
                )
                if self._permission_approvals is not None
                else None
            )
            if handle.reason is not None:
                return "cancelled" if handle.reason == "cancel" else "stopped"
            if approval is not None and approval.execution_id != execution.recovery_ref:
                raise PersistentAgentError("permission pause is not the continuation predecessor", code="CONFLICT")
            event_stream = (
                core.resume_persistent_request(spec, context, approval.reply)
                if approval is not None and approval.reply is not None
                else self._execute(spec, context, inputs)
            )
            async with aclosing(event_stream) as events:
                async for event in events:
                    if event.event_type in _TERMINAL:
                        terminal = event
            if approval is not None and terminal is not None:
                await asyncio.to_thread(self._permission_approvals.consume, approval.approval_id)
            if terminal is None:
                logger.warning(
                    "[JiuwenMate] execution ended without a terminal event: request=%s execution=%s",
                    record.request_id,
                    execution.execution_id,
                )
                await self._record_failure(record, execution, reason="missing_terminal", detail=None)
            return outcome_of(terminal)
        except Exception as exc:
            logger.warning(
                "[JiuwenMate] execution failed: request=%s execution=%s error=%s",
                record.request_id,
                execution.execution_id,
                exc,
            )
            await self._record_failure(
                record, execution, reason=exc.reason if isinstance(exc, GroupAuthorizationError) else "error",
                detail=f"{type(exc).__name__}: {exc}",
                runtime_fingerprint=context.execution.config_fingerprint if context is not None else None,
            )
            return "failed"
        finally:
            try:
                try:
                    await close_bash_runtime(context)
                finally:
                    if execution_media is not None:
                        await execution_media.aclose()
            finally:
                self._queue.forget(record.namespace_id, execution.execution_id)
                try:
                    await asyncio.to_thread(
                        self._budgets.settle_unreported, record.namespace_id, execution.execution_id, now=self._clock()
                    )
                except Exception as exc:
                    logger.warning(
                        "[JiuwenMate] unreported model calls not settled: execution=%s error=%s",
                        execution.execution_id,
                        exc,
                    )

    async def _record_failure(
        self, record: RequestRecord, execution: ExecutionRecord, *, reason: str, detail: str | None,
        runtime_fingerprint: str | None = None,
    ) -> None:
        if self._sessions is None:
            return
        try:
            await asyncio.to_thread(
                self._sessions.record_execution_failure,
                record.namespace_id, record.request_id, execution.execution_id,
                reason=reason, detail=detail, now=self._clock(),
            )
        except Exception:
            logger.exception("[JiuwenMate] execution failure notice could not be persisted: request=%s",
                             record.request_id)
            return
        try:
            # A durable failure cannot be continued. Settle even when preflight
            # failed before the saved reply was loaded, or no terminal was yielded.
            if self._permission_approvals is not None:
                approval = await asyncio.to_thread(
                    self._permission_approvals.resume_reply, record.namespace_id, record.request_id,
                )
                if approval is not None:
                    await discard_permission_confirmation(
                        sessions=self._sessions, windows=self._windows, sharing=self._group_sharing,
                        approvals=self._permission_approvals, record=record, approval=approval,
                        runtime_fingerprint=runtime_fingerprint,
                    )
        except Exception:
            logger.exception("[JiuwenMate] confirmation cleanup will retry: request=%s",
                             record.request_id)
