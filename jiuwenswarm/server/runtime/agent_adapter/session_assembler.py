# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Session assembly ownership, singleflight and retryable preparation."""

# This component implements its adapter owner and deliberately shares its
# private session state. It does not expose that state to external callers.
# pylint: disable=protected-access

from __future__ import annotations

import asyncio
import logging
import inspect
import time
from typing import Any, Awaitable, Callable

from agent_gateway.common.mode_matrix import is_team_mode

from jiuwenswarm.common import eval_sessions
from jiuwenswarm.common.eval_mode import is_single_use_evaluation
from jiuwenswarm.server.runtime.session.history_io import run_history_io
from jiuwenswarm.server.runtime.session.history_replay import HistoryReplayError
from jiuwenswarm.server.runtime.session.recovery_budget import LegacyGroupLimit, serialize_adapter_assembly
from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.config import get_config
from jiuwenswarm.server.client_attachments.registry import conversation_app
from jiuwenswarm.server.runtime.agent_adapter.permission_continuation import discard_restored_permission_batch
from jiuwenswarm.server.runtime.agent_adapter.session_identity import resolve_cron_session_identity
from jiuwenswarm.server.runtime.agent_adapter.external_harness_helpers import (
    ExternalHarnessBindingError, load_persisted_external_harness_binding, persist_external_harness_binding,
)


logger = logging.getLogger(__name__)


class SessionAssembler:
    """Own cached children and serialize creation/reload/cleanup per Session.

    The backend supplies permission, rail and SDK construction operations. It
    never publishes execution readiness on its own: ensure() returns only after
    the interaction loop, pending config and history restoration are installed.
    """

    def __init__(
        self, backend: Any, *, history_io: Callable = run_history_io,
        configuration: Callable = get_config,
        load_binding: Callable = load_persisted_external_harness_binding,
        persist_binding: Callable = persist_external_harness_binding,
        resolve_cron_identity: Callable = resolve_cron_session_identity,
    ) -> None:
        self._owner = backend
        self._history_io = history_io
        self._configuration = configuration
        self._load_binding = load_binding
        self._persist_binding = persist_binding
        self._resolve_cron_identity = resolve_cron_identity
        self.adapters: dict[str, Any] = {}
        self.locks: dict[str, asyncio.Lock] = {}
        self.failed_cleanup: dict[str, Any] = {}
        self._cleanup_errors: dict[str, BaseException] = {}
        self._closing = False

    async def ensure(
        self,
        session_id: str | None,
        *,
        model_name: str | None = None,
        pending_mcp_scan_names: set[str] | None = None,
        history_before_request_id: str | None = None,
        reserve_activity: bool = False,
        host_external_input: bool = False,
        permission_project_dir: str | None = None,
        execution_request: AgentRequest | None = None,
        external_harness_binding: dict[str, Any] | None = None,
        moa_enabled: bool | None = None,
        moa_model_enabled: bool | None = None,
        model_selection: Any = None,
        moa_can_access: Callable[[str, str], bool] | None = None,
        retain_moa_snapshot: bool = False,
        reuse_without_reload: bool = False,
        required_app_role_member: dict[str, str] | None = None,
        speculative_prewarm: bool = False,
        before_publish: Callable[[Any], Awaitable[None]] | None = None,
    ) -> Any:
        """Return the session-owned adapter, creating and initializing it once.

        Args:
            before_publish: Prepare the session for a chat that has not arrived. It runs on the new
                child under the session lock, and its failure discards the child. An installed child
                is returned untouched.
        """
        owner = self._owner
        from jiuwenswarm.server.runtime.agent_adapter.interface_deep import _model_name_names_selection
        from jiuwenswarm.agents.harness.common.rails.permissions.root_permission_queue import RootPermissionQueueError

        if self._closing:
            raise RuntimeError("session assembler is closing")
        if moa_enabled is not None and not isinstance(moa_enabled, bool):
            raise ValueError("moa_enabled must be a boolean")
        if moa_model_enabled is not None and not isinstance(moa_model_enabled, bool):
            raise ValueError("moa_model_enabled must be a boolean")
        if owner._is_session_scoped_adapter:
            owner._touch_session_adapter(session_id)
            return owner

        sid = owner._session_adapter_key(session_id)
        requested_mcp_scan_names = (
            set(pending_mcp_scan_names) if pending_mcp_scan_names is not None else None
        )
        lock = self.locks.setdefault(sid, asyncio.Lock())
        async with serialize_adapter_assembly(lock) as (prior_limit, assembly):
            if self._closing:
                raise RuntimeError("session assembler is closing")
            failed = self.failed_cleanup.get(sid)
            if failed is not None and not await self._cleanup_failed_child(sid, failed):
                raise RuntimeError("session_cleanup_pending") from self._cleanup_errors.get(sid)
            if before_publish is not None and sid in owner._session_adapters:
                return owner._session_adapters[sid]
            from jiuwenswarm.runtime.app_role import app_role_instructions, is_app_role_team, validate_app_role_member
            from jiuwenswarm.server.runtime.session.session_metadata import get_session_metadata

            # Shared read stays keyword-free to match the persisted call sites
            # and session-scoped test doubles that expose the positional form.
            routing_config = None
            role_metadata = get_session_metadata(sid)
            if required_app_role_member is not None:
                from jiuwenswarm.server.runtime.session.lifecycle import guard

                # Member consultations must validate against fresh metadata,
                # because the binding is written right before this lookup.
                role_metadata = get_session_metadata(sid, cache_bust=True, enable_writeback=False)
                validate_app_role_member(role_metadata, required_app_role_member)
                guard(sid, str(role_metadata.get("project_id") or ""))
            if app_role_instructions(role_metadata) is not None and not is_app_role_team(role_metadata):
                from jiuwenswarm.server.runtime.agent_adapter.interface_app_role import AppRoleAdapter

                adapter = owner._session_adapters.get(sid)
                if getattr(adapter, "prepared_unused", False):
                    # Prepared before the session was given a role, and no chat has used it.
                    await adapter.cleanup()
                    owner._drop_session_adapter_cache_entry(sid, remove_lock=False)
                    adapter = None
                if adapter is not None and not isinstance(adapter, AppRoleAdapter):
                    raise ValueError("session execution profile cannot change")
                if adapter is None:
                    adapter = AppRoleAdapter()
                    adapter.mark_as_session_scoped(sid)
                    adapter.adopt_model_selection_access(owner._model_selection_can_access)
                    await adapter.create_instance(
                        {"channel_id": role_metadata.get("channel_id", "web")},
                        mode=role_metadata.get("mode", "agent"),
                    )
                    # Lead sessions consult members through the channel-level
                    # facade so each member keeps its own session-scoped
                    # AppRoleAdapter and history. Member sessions simply never
                    # expose ask_<name> tools, so the binding stays inert.
                    from jiuwenswarm.server.runtime.agent_adapter.interface_app_role import (
                        AppRoleMemberExecutor,
                    )

                    adapter.bind_member_executor(
                        AppRoleMemberExecutor(owner, sid) if not owner._is_session_scoped_adapter else None
                    )
                    owner._session_adapters[sid] = adapter
                owner._touch_session_adapter(sid)
                if reserve_activity:
                    adapter.register_session_agent_task(sid)
                return adapter
            existing = owner._session_adapters.get(sid)
            # Goal status observes the installed adapter; execution requests
            # own cron mode reconciliation and config adoption.
            if (
                reuse_without_reload
                and existing is not None
                and not existing._permission_state.permission_isolated  # pylint: disable=protected-access
            ):
                owner._touch_session_adapter(sid)
                return existing
            cron_execution = getattr(owner, "_channel_id", None) == "__cron__" or bool(
                execution_request is not None and (execution_request.metadata or {}).get("cron")
            )
            if existing is not None and execution_request is not None:
                # A same-class child owns its execution and permission lifetime;
                # replace it only when it is idle and the execution recipe
                # (ordinary vs cron) actually changed.
                if (
                    existing._is_cron_execution != cron_execution  # pylint: disable=protected-access
                    and not existing._is_session_live(sid)  # pylint: disable=protected-access
                    and not existing._has_live_root_permission_owner(sid)  # pylint: disable=protected-access
                ):
                    # Preserve the ordinary Web follow-up recipe after unattended work.
                    # The session lock prevents publishing two writable children.
                    await existing.cleanup()
                    owner._drop_session_adapter_cache_entry(sid, remove_lock=False, remove_runtime_state=False)
                    existing = None
            if external_harness_binding is None and existing is None:
                binding = self._load_binding(sid)
                external_harness_binding = await binding if inspect.isawaitable(binding) else binding

            if existing is not None and external_harness_binding is not None:
                requested_kind = external_harness_binding.get("kind")
                current_binding = getattr(
                    existing,
                    "_external_harness_binding",
                    None,
                )
                is_external_request = requested_kind == "external_harness"
                binding_unchanged = (
                    isinstance(current_binding, dict)
                    and current_binding.get("agent_template_name")
                    == external_harness_binding.get("agent_template_name")
                    and current_binding.get("provider_name")
                    == external_harness_binding.get("provider_name")
                )
                can_rebind_idle_child = (
                    current_binding is None
                    and not existing._session_mcp_reconcile_started  # pylint: disable=protected-access
                    and not existing._is_session_active(sid)  # pylint: disable=protected-access
                )
                if requested_kind == "deep_agent" and current_binding is None:
                    pass
                elif is_external_request and binding_unchanged:
                    pass
                elif is_external_request and can_rebind_idle_child:
                    await existing.cleanup()
                    owner._drop_session_adapter_cache_entry(
                        sid,
                        remove_lock=False,
                    )
                    existing = None
                else:
                    raise ExternalHarnessBindingError(
                        "当前 session child 的运行时与请求不一致；"
                        "请新建会话后切换专家或运行时"
                    )
            effective_moa = False
            effective_failover = False
            failover_fingerprint = None
            resolved_intent = None
            is_external_harness = (
                (
                    isinstance(external_harness_binding, dict)
                    and external_harness_binding.get("kind") == "external_harness"
                )
                or getattr(existing, "_external_harness_binding", None) is not None
            )
            if not is_external_harness:
                from jiuwenswarm.server.runtime.session.session_metadata import (
                    get_session_metadata, update_session_metadata,
                )

                metadata = (role_metadata if existing is not None and required_app_role_member is None
                            else get_session_metadata(sid))
                from agent_gateway.common.model_selection import ModelSelection
                from jiuwenswarm.server.runtime.moa_runtime import (
                    resolve_authorized_moa_group, resolve_moa_settings,
                )
                from jiuwenswarm.server.runtime.model_group_failover import (
                    resolve_model_group_failover, resolve_model_group_mode,
                )

                # Explicit stable selections win; legacy ordinary names are also an
                # explicit switch away from a persisted group. The old boolean is
                # accepted for transport compatibility but never drives execution.
                raw_selection = model_selection
                if raw_selection is None and model_name:
                    if model_name.startswith(("model:", "model_group:")):
                        kind, identifier, *route = model_name.split(":", 2)
                        raw_selection = {"type": kind, "id": identifier, "route_id": route[0] if route else None}
                elif raw_selection is None:
                    raw_selection = metadata.get("model_selection")
                selection = ModelSelection.model_validate(raw_selection) if raw_selection is not None else None
                if selection is not None and selection.type == "model_group" and owner._is_cron_execution_session(sid):
                    raise ValueError("Scheduled task sessions only support a single model")
                explicit_intent = moa_model_enabled
                persisted_intent = metadata.get("moa_model_enabled")
                resolved_intent = (
                    explicit_intent if isinstance(explicit_intent, bool)
                    else persisted_intent if isinstance(persisted_intent, bool)
                    else None
                )
                mode = owner._session_instance_mode
                previous_selection = metadata.get("model_selection")
                previous_type = previous_selection.get("type") if isinstance(previous_selection, dict) else None
                legacy_switch = (
                    previous_type in ("model", "model_group")
                    and selection is None
                    and bool(model_name)
                    and not is_team_mode(mode)
                    and not owner._is_cron_execution_session(sid)
                )
                switches_from_group = legacy_switch and previous_type == "model_group"
                switches_to_login_model = (
                    legacy_switch
                    and previous_type == "model"
                    and not retain_moa_snapshot
                    and owner._switches_to_login_model(execution_request, model_name, previous_selection)
                )
                moa_snapshot = None
                moa_fingerprint = None
                # Same-class children own their execution and permission lifetimes.
                busy = existing is not None and (
                    retain_moa_snapshot
                    or existing._is_session_live(sid)  # pylint: disable=protected-access
                    or existing._has_live_root_permission_owner(sid)  # pylint: disable=protected-access
                )
                if busy:
                    existing_moa = bool(getattr(existing, "_moa_enabled", False))
                    existing_failover_runtime = getattr(existing, "_model_group_failover", None)
                    existing_mode = (
                        "moa" if existing_moa
                        else "failover" if existing_failover_runtime is not None
                        else "none"
                    )
                    effective_moa = existing_moa
                    effective_failover = existing_mode == "failover"
                    installed_selection = existing._collaboration_model_selection  # pylint: disable=protected-access
                    legacy_model_requested = selection is None and bool(model_name)
                    can_normalize_legacy_model = (
                        legacy_model_requested
                        and not switches_to_login_model
                        and installed_selection is not None
                        and existing_mode == "none"
                    )
                    if can_normalize_legacy_model:
                        # Compare legacy transport choices using the same routing as execution.
                        model_request = execution_request or AgentRequest(
                            request_id="", session_id=sid, params={"model_name": model_name},
                        )
                        reference = existing._requested_model_name(model_request)  # pylint: disable=protected-access
                        if reference.startswith(("model:", "model_group:")):
                            kind, identifier, *route = reference.split(":", 2)
                            selection = ModelSelection(
                                type=kind, id=identifier, route_id=route[0] if route else None,
                            )
                        elif _model_name_names_selection(reference, installed_selection):
                            selection = installed_selection
                    if (
                        installed_selection is None
                        and selection is not None
                        and _model_name_names_selection(
                            existing._collaboration_model_name  # pylint: disable=protected-access
                            or str(metadata.get("model") or ""),
                            selection,
                        )
                    ):
                        # A child built from an ordinary model name and a later
                        # stable reference to that same model are not a switch.
                        installed_selection = selection
                    if selection is not None and existing_mode == "none":
                        # Ordinary routing can apply a stable model after the child
                        # was built. Compare with that actual model, not its initial selection.
                        suffix = f":{selection.route_id}" if selection.route_id else ""
                        reference = f"{selection.type}:{selection.id}{suffix}"
                        cached = getattr(existing, "_stable_selection_cache", {}).get(reference)
                        if cached is not None and cached[1] is getattr(existing, "_last_resolved_model", None):
                            installed_selection = selection
                    explicit_switch = model_selection is not None or bool(model_name)
                    target_selection = selection if explicit_switch else installed_selection
                    target_mode = resolve_model_group_mode(
                        self._configuration(), target_selection, mode=mode,
                        is_cron=owner._is_cron_execution_session(sid),
                        moa_model_enabled=resolved_intent,
                    )
                    changes_group_runtime = (
                        target_mode != existing_mode
                        or (
                            existing_mode != "none"
                            and explicit_switch
                            and selection != installed_selection
                        )
                    )
                    if not retain_moa_snapshot and changes_group_runtime:
                        logger.warning(
                            "[JiuWenSwarm] model switch rejected on busy session: session_id=%s "
                            "requested=%s model_name=%s installed=%s mode=%s->%s",
                            sid,
                            selection,
                            model_name,
                            installed_selection,
                            existing_mode,
                            target_mode,
                        )
                        raise RuntimeError("Model selection cannot change while the session is executing")
                    # Preserve snapshots for MoA work and passive lookups.
                    # Ordinary requests keep their request-scoped model selection.
                    if existing_mode != "none" or not explicit_switch:
                        selection = installed_selection
                    moa_fingerprint = getattr(existing, "_moa_fingerprint", None)
                    if effective_failover:
                        failover_runtime = existing_failover_runtime
                        failover_fingerprint = getattr(failover_runtime, "fingerprint", None)
                        if selection is not None and moa_can_access is not None:
                            resolve_authorized_moa_group(
                                existing._instance_overrides.get("moa_config_snapshot")  # pylint: disable=protected-access
                                or self._configuration(),
                                selection,
                                can_access=moa_can_access,
                            )
                    if effective_moa and moa_can_access is not None:
                        # Read the same-class child's installed snapshot, not global settings.
                        resolve_authorized_moa_group(
                            existing._instance_overrides["moa_config_snapshot"],  # pylint: disable=protected-access
                            selection,
                            can_access=moa_can_access,
                        )
                else:
                    routing_config = moa_snapshot = self._configuration()
                    restoring_saved_selection = model_selection is None and not model_name
                    if selection is not None and (
                        restoring_saved_selection or owner._is_cron_execution_session(sid)
                    ):
                        from jiuwenswarm.common.model_catalog import ModelCatalog
                        from jiuwenswarm.server.runtime.model_routing_registry import ModelSelectionResolver

                        selection = ModelSelectionResolver(ModelCatalog(moa_snapshot)).restore(selection)
                    group_mode = resolve_model_group_mode(
                        moa_snapshot, selection, mode=mode,
                        is_cron=owner._is_cron_execution_session(sid),
                        moa_model_enabled=resolved_intent,
                    )
                    effective_moa = group_mode == "moa"
                    effective_failover = group_mode == "failover"
                    if effective_moa:
                        _, _, moa_fingerprint = resolve_moa_settings(
                            moa_snapshot, selection,
                            **({"can_access": moa_can_access} if moa_can_access is not None else {}),
                        )
                    elif effective_failover:
                        failover_runtime = resolve_model_group_failover(
                            moa_snapshot, selection,
                            **({"can_access": moa_can_access} if moa_can_access is not None else {}),
                        )
                        failover_fingerprint = failover_runtime.fingerprint
                    else:
                        moa_snapshot = None
                fixed_group_mode = effective_moa or effective_failover
                if not busy or not fixed_group_mode:
                    if model_selection is not None and selection is not None:
                        from jiuwenswarm.server.runtime.session.session_metadata import update_session_model_selection
                        update_session_model_selection(
                            sid, selection.model_dump(),
                            **(
                                {"moa_model_enabled": moa_model_enabled}
                                if moa_model_enabled is not None else {}
                            ),
                        )
                    elif not busy and selection is not None and moa_model_enabled is not None:
                        from jiuwenswarm.server.runtime.session.session_metadata import update_session_model_selection
                        update_session_model_selection(
                            sid, selection.model_dump(), moa_model_enabled=moa_model_enabled,
                        )
                    elif selection is None and (switches_from_group or switches_to_login_model):
                        from jiuwenswarm.server.runtime.session.session_metadata import (
                            switch_session_to_legacy_model,
                        )

                        metadata = switch_session_to_legacy_model(sid, model_name)
                if existing is not None and not busy:
                    existing_failover_runtime = getattr(existing, "_model_group_failover", None)
                    existing_effective_failover = existing_failover_runtime is not None
                    existing_failover_fingerprint = getattr(existing_failover_runtime, "fingerprint", None)
                    model_changed = (
                        effective_moa != getattr(existing, "_moa_enabled", False)
                        or moa_fingerprint != getattr(existing, "_moa_fingerprint", None)
                    )
                    failover_changed = effective_failover != existing_effective_failover
                    if effective_failover and failover_fingerprint != existing_failover_fingerprint:
                        failover_changed = True
                    if model_changed or failover_changed:
                        # Rebuild under the same lock used for session creation, then
                        # restore disk history before the next turn can enter.
                        await existing.cleanup()
                        owner._drop_session_adapter_cache_entry(sid, remove_lock=False)
                        existing = None
                    elif model_selection is not None and selection is not None:
                        # A child built without a selection (e.g. by an attach-only
                        # subscription) must retain the one it accepts while idle;
                        # later busy turns compare against this snapshot.
                        existing._collaboration_model_selection = selection  # pylint: disable=protected-access
            # Same-class child cleanup remains serialized by this session lock.
            if (
                existing is not None and existing._permission_state.permission_isolated  # pylint: disable=protected-access
            ):
                if not existing._permission_state.permission_cleanup_complete:  # pylint: disable=protected-access
                    await existing._isolate_permission_instance()  # pylint: disable=protected-access
                if not existing._permission_state.permission_cleanup_complete:  # pylint: disable=protected-access
                    raise RuntimeError("permission_session_cleanup_pending")
                owner._drop_session_adapter_cache_entry(
                    sid,
                    remove_lock=False,
                    remove_runtime_state=False,
                )
                existing = None
            _tool_retrieval_flip_pending = (
                existing is not None
                and not is_external_harness
                and not busy
                and callable(
                    getattr(
                        existing,
                        "_tool_retrieval_enable_flip_pending",
                        None,
                    )
                )
                and existing._tool_retrieval_enable_flip_pending()  # pylint: disable=protected-access
            )
            if _tool_retrieval_flip_pending:
                # 优化开关与本会话冻结的披露画像已不一致（开↔关任一方向）：中途
                # 状态手术无法在两套披露系统（我们的目录层 vs 引擎 bundled
                # ProgressiveToolRail）之间保证干净交接，像上方 MoA 切换一样重建
                # 会话 adapter——重建后整个会话只属于开关当前指向的一套系统，
                # 重建路径会重读 config 并从磁盘恢复会话上下文。
                logger.info(
                    "[JiuWenSwarmDeepAdapter] rebuilding session adapter for tool "
                    "retrieval enable: session_id=%s",
                    sid,
                )
                await existing.cleanup()
                owner._drop_session_adapter_cache_entry(sid, remove_lock=False)
                existing = None
            claims_prepared = getattr(existing, "prepared_unused", False) and (
                requested_mcp_scan_names is not None or reserve_activity
            )
            if existing is not None:
                first_mcp_reconcile = requested_mcp_scan_names is not None and not bool(
                    getattr(
                        existing,
                        "_session_mcp_reconcile_started",
                        False,
                    )
                )
                frozen_mcp_scan_names = set(
                    getattr(
                        existing,
                        "_initial_skill_scan_mcp_names",
                        frozenset(),
                    )
                    or ()
                )
                should_replace_unused = (
                    first_mcp_reconcile
                    and bool(
                        getattr(
                            existing,
                            "_skill_retrieval_session_enabled",
                            False,
                        )
                    )
                    and (
                        frozen_mcp_scan_names != requested_mcp_scan_names
                        or (
                            not effective_moa
                            and not existing.skill_retrieval_model_profile_matches(model_name)
                        )
                    )
                )
                if claims_prepared:
                    is_stale = owner._session_adapter_versions.get(sid, 0) < owner._session_adapter_config_version
                    pending_config = owner._pending_session_reload_config_base if is_stale else None
                    should_replace_unused |= existing.skill_retrieval_switch_changed(pending_config)
                if should_replace_unused:
                    logger.info(
                        "[JiuWenSwarmDeepAdapter] replacing unused session "
                        "adapter before first MCP reconcile: session_id=%s "
                        "frozen_mcp=%s requested_mcp=%s",
                        sid,
                        sorted(frozen_mcp_scan_names),
                        sorted(requested_mcp_scan_names),
                    )
                    await existing.cleanup()
                    owner._drop_session_adapter_cache_entry(
                        sid,
                        remove_lock=False,
                    )
                    existing = None

            if existing is not None:
                if execution_request is not None:
                    try:
                        # The parent owns this same-class child under the session lock.
                        # Page status commands can prewarm it before text arrives.
                        if existing._restored_permission_fresh_input(  # pylint: disable=protected-access
                            execution_request,
                        ):
                            await discard_restored_permission_batch(
                                existing._instance, sid,  # pylint: disable=protected-access
                                existing._deep_agent_loop_session_id(),  # pylint: disable=protected-access
                                include_ask_user=execution_request.channel_id == "web",
                            )
                    except BaseException:
                        await existing._isolate_permission_instance()  # pylint: disable=protected-access
                        await owner._evict_failed_permission_session_adapter(sid, existing)
                        raise
                if requested_mcp_scan_names is not None:
                    # Claim the immutable first-chat snapshot while the parent
                    # session lock is still held. Concurrent sends may reconcile
                    # live MCPs later, but cannot dispose the child underneath
                    # this first caller.
                    existing.mark_session_mcp_reconcile_started()
                if claims_prepared:
                    existing.claim_prepared(requested_mcp_scan_names, model_name)
                    self._bind_cron_owner(existing, execution_request, sid)
                    await self._history_io(existing.persist_skill_retrieval_session_profile)
                    logger.info("[session.prepare] taken over by chat: session_id=%s", sid)
                await owner._reload_session_adapter_if_stale(
                    sid,
                    existing,
                    host_external_input=host_external_input,
                )
                owner._touch_session_adapter(sid)
                if reserve_activity:
                    existing._register_session_agent_task(  # pylint: disable=protected-access
                        sid
                    )
                return existing

            adapter = owner._new_session_scoped_adapter(sid)
            single_use = eval_sessions.contains(sid) or (
                speculative_prewarm and is_single_use_evaluation(owner._session_instance_mode)
            )
            adapter._single_use_evaluation = single_use
            if before_publish is not None:
                adapter.prepared_unused = True
            self._bind_cron_owner(adapter, execution_request, sid)
            if (
                isinstance(external_harness_binding, dict)
                and external_harness_binding.get("kind") == "external_harness"
            ):
                adapter._external_harness_binding = external_harness_binding  # pylint: disable=protected-access
                binding_write = self._persist_binding(sid, external_harness_binding)
                if inspect.isawaitable(binding_write):
                    await binding_write
                owner._session_adapters[sid] = adapter
                owner._session_adapter_versions[sid] = (
                    owner._session_adapter_config_version
                )
                owner._touch_session_adapter(sid)
                if reserve_activity:
                    adapter._register_session_agent_task(  # pylint: disable=protected-access
                        sid
                    )
                logger.info(
                    "[AgentServer] External Harness session adapter created: "
                    "session_id=%s",
                    sid,
                )
                return adapter
            if execution_request is not None:
                model_name = owner._requested_model_name(execution_request, catalog_config=routing_config)
            # Execution selection is request-local, rather than a persisted
            # Skill retrieval budget's older model construction choice.
            adapter.configure_initial_execution(
                model_name=model_name, request=execution_request,
                can_access=getattr(owner, "_model_selection_can_access", None),
            )
            restored_profile = None if single_use else owner._load_skill_retrieval_session_profile(sid)
            restored_mcp_names = (
                {
                    str(name).strip()
                    for name in restored_profile.get("initial_mcp_names", [])
                    if str(name).strip()
                }
                if restored_profile is not None
                else set(requested_mcp_scan_names or ())
            )
            adapter.restore_skill_retrieval_session(
                restored_profile,
                restored_mcp_names,
                model_name,
            )
            config = (
                dict(owner._session_instance_config)
                if isinstance(owner._session_instance_config, dict)
                else None
            )
            create_started_at = time.monotonic()
            if permission_project_dir is not None:
                config = {**(config or {}), "project_dir": permission_project_dir}
            client_app = conversation_app(metadata)
            config = {**(config or {}), "cron_execution": cron_execution, "moa_enabled": effective_moa,
                      "moa_model_enabled": resolved_intent is not False,
                      "moa_model_selection": selection.model_dump() if selection is not None else None,
                      "left_out_capabilities": client_app.leaves_out if client_app else frozenset()}
            if moa_snapshot is not None:
                # Freeze model-group inputs for both MoA and failover children;
                # the adapter still resolves the three-state mode before
                # deciding whether any MoA runtime is built.
                config["moa_config_snapshot"] = moa_snapshot
                config["moa_can_access"] = moa_can_access
            # 企业版正常路径：与 AgentManager 建根实例相同，create_instance 的
            # 企业配置 bootstrap 只认 config["request"]。父 _session_instance_config
            # 可能残留建根时的旧 request；这里无论本次有无 execution_request 都显式
            # 覆盖（无请求写 None），避免预热入口把错误身份送进企业配置加载。
            from jiuwenswarm.enterprise import is_enterprise

            if is_enterprise():
                config = {**(config or {}), "request": execution_request}
            history_preparation = None
            needs_history_prefetch = not single_use and history_before_request_id
            if needs_history_prefetch and (
                prior_limit is None or prior_limit.before_request_id != history_before_request_id
            ):
                from jiuwenswarm.agents.harness.common.session_ops_service import prefetch_session_history
                history_preparation = asyncio.create_task(self._history_io(
                    prefetch_session_history, sid, history_before_request_id=history_before_request_id,
                ))
            restoring_permission = False
            try:
                await adapter.create_instance(
                    config,
                    mode=owner._session_instance_mode,
                    sub_mode=owner._session_instance_sub_mode,
                    **owner._session_instance_extra_create_kwargs(),
                )
                try:
                    # The same-class child retains the selection used to build its runtime.
                    adapter._collaboration_model_selection = selection  # pylint: disable=protected-access
                    adapter._collaboration_model_name = str(model_name or "")  # pylint: disable=protected-access
                    if not single_use:
                        await self._history_io(adapter.persist_skill_retrieval_session_profile)
                    instance_ready_at = time.monotonic()
                    await adapter.start_interaction(session_id=sid)
                except BaseException:
                    await adapter.close_moa_runtime(suppress_errors=True)
                    raise
                interaction_ready_at = time.monotonic()

                # Keep this child unpublished until cold permission settlement succeeds.
                restoring_permission = execution_request is not None
                if restoring_permission:
                    restoring_permission = adapter._restored_permission_fresh_input(  # pylint: disable=protected-access
                        execution_request,
                    )
                if not speculative_prewarm and metadata.get("moa_enabled") is not effective_moa:
                    update_session_metadata(
                        session_id=sid, moa_enabled=effective_moa,
                        touch_last_message_at=False, sync_write=True,
                    )
                # A brand-new child uses the template config. Apply any pending
                # global reload before restoring context or accepting input.
                if not restoring_permission:
                    await owner._reload_session_adapter_if_stale(
                        sid,
                        adapter,
                        host_external_input=host_external_input,
                        freshly_built=True,
                    )
                history_snapshot = None
                if history_preparation is not None:
                    try:
                        history_snapshot = await history_preparation
                    except HistoryReplayError:
                        raise
                    except Exception as exc:
                        logger.debug(
                            "session history preparation failed for %s: %s", sid, exc
                        )
                # Restart/eviction restoration still uses the original context
                # conversion after SDK initialization, start and config reload.
                try:
                    from jiuwenswarm.agents.harness.common.session_ops_service import (
                        warmup_session_context,
                    )

                    restored = not single_use and await warmup_session_context(
                        deep_agent=getattr(adapter, "_instance", None),
                        session_id=sid,
                        history_before_request_id=history_before_request_id,
                        **({"prior_limit": prior_limit} if prior_limit is not None else {}),
                        **(
                            {"history_snapshot": history_snapshot}
                            if history_snapshot is not None
                            else {}
                        ),
                    )
                    if restoring_permission and not restored:
                        raise RootPermissionQueueError("permission_continuation_context_missing")
                except Exception as exc:
                    if restoring_permission or isinstance(exc, (HistoryReplayError, MemoryError)):
                        raise
                    logger.warning(
                        "[JiuWenSwarmDeepAdapter] session context warmup failed: "
                        "session_id=%s error=%s",
                        sid,
                        exc,
                    )
                if restoring_permission:
                    await discard_restored_permission_batch(
                        adapter._instance, sid,  # pylint: disable=protected-access
                        adapter._deep_agent_loop_session_id(),  # pylint: disable=protected-access
                        include_ask_user=execution_request.channel_id == "web",
                    )
                    await owner._reload_session_adapter_if_stale(
                        sid, adapter, host_external_input=host_external_input, freshly_built=True,
                    )
                if before_publish is not None:
                    await before_publish(adapter)
                # Publish only after context recovery and permission settlement.
                # The session assembly lock already owns this in-flight child.
                owner._session_adapters[sid] = adapter
            except BaseException as exc:
                if restoring_permission:
                    await adapter._isolate_permission_instance()
                await self._cleanup_failed_child(sid, adapter)
                if isinstance(exc, LegacyGroupLimit):
                    assembly.source = exc.source
                raise
            finally:
                await owner._drain_history_preparation(history_preparation)
            if requested_mcp_scan_names is not None or restored_profile is not None:
                adapter.mark_session_mcp_reconcile_started()
            owner._touch_session_adapter(sid)
            # Cold-start cost of a session's first turn, split so a slow one can
            # be attributed to agent assembly vs. interaction startup.
            logger.info(
                "[AgentServer] session adapter created: session_id=%s create_instance_ms=%.1f"
                " start_interaction_ms=%.1f total_ms=%.1f",
                sid,
                (instance_ready_at - create_started_at) * 1000,
                (interaction_ready_at - instance_ready_at) * 1000,
                (time.monotonic() - create_started_at) * 1000,
            )
            if reserve_activity:
                adapter._register_session_agent_task(  # pylint: disable=protected-access
                    sid
                )
            return adapter


    def _bind_cron_owner(self, adapter: Any, execution_request: AgentRequest | None, session_id: str) -> None:
        # Cron tools may run on a task/thread that never inherits the
        # per-turn contextvars (their route then carries no user_id, so the
        # Gateway persists an ownerless job and cannot route the command
        # ACK back).  Pin the session owner on the adapter once, here.
        # ``getattr`` keeps test doubles that bypass ``__init__`` working.
        cron_context = getattr(adapter, "_runtime_cron_tool_context", None)
        if cron_context is not None:
            _cron_sid, _cron_uid = self._resolve_cron_identity(execution_request, session_id)
            cron_context.bind_session(session_id=_cron_sid, user_id=_cron_uid)

    async def _cleanup_failed_child(self, session_id: str, adapter: Any) -> bool:
        """Keep the singleflight lock until failed resources have drained."""
        if self.adapters.get(session_id) is adapter:
            self.adapters.pop(session_id, None)
        # A failed cleanup remains a resource owner, never an executable child.
        # Both the next ensure() and parent shutdown must retry this exact owner
        # before another child can be installed for the Session.
        self.failed_cleanup[session_id] = adapter
        for name in (
            "_session_adapter_last_used",
            "_session_adapter_versions",
            "_session_adapter_reload_failures",
        ):
            values = getattr(self._owner, name, None)
            if isinstance(values, dict):
                values.pop(session_id, None)
        cleanup = getattr(adapter, "cleanup", None)
        if not callable(cleanup):
            self.failed_cleanup.pop(session_id, None)
            self._cleanup_errors.pop(session_id, None)
            return True
        task = asyncio.ensure_future(cleanup())
        cancelled = None
        while True:
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError as exc:
                if task.cancelled():
                    self._cleanup_errors[session_id] = exc
                    logger.warning("failed child cleanup was cancelled: %s", session_id)
                    return False
                # Repeated shutdown/disconnect cancellation cannot publish the
                # next child while the old owner still holds SDK resources.
                cancelled = exc
            except Exception as exc:
                self._cleanup_errors[session_id] = exc
                logger.exception("failed session assembly cleanup: %s", session_id)
                return False
            else:
                self.failed_cleanup.pop(session_id, None)
                self._cleanup_errors.pop(session_id, None)
                if cancelled is not None:
                    raise cancelled
                return True

    async def cleanup_children(self) -> None:
        """Drain cached and failed owners, retaining every unfinished cleanup."""
        self._closing = True
        # Include in-flight assembly locks: one may publish its completed child
        # while shutdown waits to acquire that Session's lock.
        sessions = dict.fromkeys((*self.adapters, *self.failed_cleanup, *self.locks))
        incomplete = []
        for sid in sessions:
            async with self.locks.setdefault(sid, asyncio.Lock()):
                adapter = self.failed_cleanup.get(sid, self.adapters.get(sid))
                if adapter is None:
                    continue
                if not await self._cleanup_failed_child(sid, adapter):
                    incomplete.append(sid)
        if incomplete:
            sid = incomplete[0]
            raise RuntimeError("session_cleanup_pending") from self._cleanup_errors.get(
                sid
            )
