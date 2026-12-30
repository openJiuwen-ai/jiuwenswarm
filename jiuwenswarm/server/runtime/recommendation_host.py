# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""AgentServer-owned topic and prompt recommendation runtime.

Gateway forwards recommendation.job and broadcasts the events this host pushes.
The pipeline, recommendation database, session history and model resolution stay
in this process, which is allowed to import agents.
"""

from __future__ import annotations

import asyncio
import logging
import time
from contextvars import ContextVar
from typing import Any, Awaitable, Callable

logger = logging.getLogger(__name__)

from jiuwenswarm.agents.harness.common.recommendation.topic_search import (
    UNCONFIGURED_SEARCH_PROVIDER_ID,
)

_ACTIVE_HOST: "RecommendationHost | None" = None
_CURRENT_TOPIC_BUNDLE: ContextVar[tuple[int, "_TopicBundle"] | None] = ContextVar(
    "recommendation_topic_bundle",
    default=None,
)


class _TopicBundle:
    """One tenant's recommendation store and topic service."""

    def __init__(self, store: Any, topic_service: Any, topic_outcome_queue: Any) -> None:
        self.store = store
        self.topic_service = topic_service
        self.topic_outcome_queue = topic_outcome_queue


def active_recommendation_host() -> "RecommendationHost | None":
    return _ACTIVE_HOST


def activate_recommendation_host(host: "RecommendationHost") -> None:
    global _ACTIVE_HOST
    _ACTIVE_HOST = host


def deactivate_recommendation_host(host: "RecommendationHost") -> None:
    global _ACTIVE_HOST
    if _ACTIVE_HOST is host:
        _ACTIVE_HOST = None


def _build_topic_starter_services(
    topic_starter_store: Any,
    *,
    outcome_queue: Any = None,
) -> tuple[Any | None, Any]:
    """Build the product lane; leave it disabled when its configuration is missing."""

    from jiuwenswarm.agents.harness.common.recommendation.topic_controls import (
        load_recommendation_controls,
        permitted_recommendation_history,
        recommendation_language,
        recommendation_model_config,
    )
    from jiuwenswarm.agents.harness.common.recommendation.topic_history import (
        load_all_session_records,
        scrub_legacy_negative_preferences,
    )
    from jiuwenswarm.agents.harness.common.recommendation.topic_outcomes import (
        NewPageOutcomeQueue,
        TopicStarterStoreOutcomeSink,
        )
    from jiuwenswarm.agents.harness.common.recommendation.topic_pipeline import (
        TopicPipeline,
    )
    from jiuwenswarm.agents.harness.common.recommendation.topic_search import (
        OpenJiuwenNativeSearchContractError,
    )
    from jiuwenswarm.agents.harness.common.recommendation.topic_service import (
        TopicService,
    )

    def permitted_records():
        # One consent read per batch rather than one per session.
        control = load_recommendation_controls()
        return {sid: permitted_recommendation_history(rows, control)
                for sid, rows in load_all_session_records().items()}

    try:
        scrub_legacy_negative_preferences(topic_starter_store, now=time.time())
    except Exception:  # noqa: BLE001 - a corrupt legacy row must not block startup
        logger.warning("[Topic] legacy dismissal scrub failed", exc_info=True)

    topic_outcome_queue = outcome_queue
    if topic_outcome_queue is None:
        topic_outcome_queue = NewPageOutcomeQueue()
        topic_outcome_queue.attach_sink(
            TopicStarterStoreOutcomeSink(topic_starter_store)
        )

    topic_pipeline = TopicPipeline(
        topic_starter_store,
        records_loader=permitted_records,
        language_loader=recommendation_language,
    )
    try:
        search_provider_id = topic_pipeline.search_provider_id
    except OpenJiuwenNativeSearchContractError as exc:
        # Web search is optional enrichment. Without it the product lane still
        # writes personalized host-evidence and hot-list pools; a later configured
        # lane changes the compatibility key and rebuilds.
        logger.warning(
            "[Topic] web search enrichment unavailable; "
            "personalized and hot-list pools still generate: %s",
            exc,
        )
        search_provider_id = UNCONFIGURED_SEARCH_PROVIDER_ID

    def history_project_ids() -> list[str]:
        from jiuwenswarm.server.runtime.session.session_metadata import (
            get_session_metadata,
        )
        records = topic_pipeline.completed_records_loader()
        project_ids: set[str] = set()
        # Only completed sessions contribute, so read their metadata one by one: the batch
        # loader materialises every session on the machine just to read one field.
        for session_id, completed in records.items():
            if not completed:
                continue
            project_id = get_session_metadata(
                str(session_id), enable_writeback=False,
            ).get("project_id")
            if project_id not in (None, "", "default", "default_code"):
                project_ids.add(str(project_id))
        return sorted(project_ids)

    topic_service = TopicService(
        topic_starter_store,
        generate=topic_pipeline.generate,
        refresh_news=topic_pipeline.refresh_news,
        history_project_ids_loader=history_project_ids,
        records_loader=load_all_session_records,
        search_provider_id=search_provider_id,
        prepare_state=topic_pipeline.refresh_state,
        prepare_short_intent=topic_pipeline.refresh_short_intent,
        # Training / outcome labels are not required for live pools; keep them
        # out of recommendation.db and investigate generation via process logs.
        input_revision_loader=topic_pipeline.scope_input_revision,
        config_loader=recommendation_model_config,
        enabled=bool(load_recommendation_controls()["enabled"]),
        language_loader=recommendation_language,
    )
    topic_pipeline.on_candidates_ready = topic_service.candidate_generation_ready
    return (topic_service, topic_outcome_queue)


async def _shutdown_topic_starter_services(
    topic_service: Any | None,
) -> None:
    if topic_service is not None:
        await topic_service.shutdown()


class RecommendationHost:
    """Owns the topic pipeline and answers recommendation.job for one AgentServer."""

    def __init__(self) -> None:
        self._store: Any = None
        self.prompt_store: Any = None
        self._topic_service: Any = None
        self._topic_outcome_queue: Any = None
        self.legacy_topic_service: Any = None
        self.legacy_tasks: set[asyncio.Task] = set()
        self._services_built = False
        self._push: Callable[[str, dict[str, Any]], Awaitable[None]] | None = None
        # Enterprise AgentServer is shared; remember each tenant's last UI language.
        self._ui_language_by_tenant: dict[str, str] = {}
        self._topic_bundles: dict[str, _TopicBundle] = {}

    def _bound_bundle(self) -> _TopicBundle | None:
        current = _CURRENT_TOPIC_BUNDLE.get()
        if current is None or current[0] != id(self):
            return None
        return current[1]

    @property
    def store(self) -> Any:
        bundle = self._bound_bundle()
        return bundle.store if bundle is not None else self._store

    @store.setter
    def store(self, value: Any) -> None:
        self._store = value

    @property
    def topic_service(self) -> Any:
        bundle = self._bound_bundle()
        return bundle.topic_service if bundle is not None else self._topic_service

    @topic_service.setter
    def topic_service(self, value: Any) -> None:
        self._topic_service = value

    @property
    def topic_outcome_queue(self) -> Any:
        bundle = self._bound_bundle()
        if bundle is not None:
            return bundle.topic_outcome_queue
        return self._topic_outcome_queue

    @topic_outcome_queue.setter
    def topic_outcome_queue(self, value: Any) -> None:
        self._topic_outcome_queue = value

    def bind_push(self, push: Callable[[str, dict[str, Any]], Awaitable[None]]) -> None:
        self._push = push

    async def emit(self, event_type: str, payload: dict[str, Any]) -> None:
        push = self._push
        if push is not None:
            await push(event_type, payload)

    def _attach_prepared_callback(self, service: Any) -> None:
        from jiuwenswarm.common.schema.message import TOPIC_STARTERS_READY_EVENT

        def _on_prepared(
            context_scope: str,
            state: str,
            pool_written: bool,
            *,
            work_mode: str = "work",
        ) -> None:
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                return
            loop.create_task(self.emit(
                TOPIC_STARTERS_READY_EVENT,
                {
                    "context_scope": context_scope,
                    "work_mode": work_mode,
                    "state": state,
                    "pool_written": pool_written,
                },
            ))

        service.on_prepared = _on_prepared

    def _ensure_enterprise_services(self) -> None:
        from jiuwenswarm.agents.harness.common.recommendation.topic_starter import (
            TopicStarterStore,
        )
        from jiuwenswarm.common.paths import get_agent_workspace_dir

        path = get_agent_workspace_dir() / "recommendation.db"
        key = str(path)
        bundle = self._topic_bundles.get(key)
        if bundle is not None and bundle.topic_service is None:
            from jiuwenswarm.agents.harness.common.recommendation.topic_search import (
                OpenJiuwenNativeSearchContractError,
                selected_topic_search_provider_id,
            )

            try:
                selected_topic_search_provider_id()
            except OpenJiuwenNativeSearchContractError:
                _CURRENT_TOPIC_BUNDLE.set((id(self), bundle))
                self._store = bundle.store
                self._topic_service = bundle.topic_service
                self._topic_outcome_queue = bundle.topic_outcome_queue
                self._services_built = True
                return
        if bundle is None or bundle.topic_service is None:
            store = bundle.store if bundle is not None else TopicStarterStore(path)
            service, queue = _build_topic_starter_services(
                store,
                outcome_queue=bundle.topic_outcome_queue if bundle is not None else None,
            )
            if service is not None:
                self._attach_prepared_callback(service)
            bundle = _TopicBundle(store, service, queue)
            self._topic_bundles[key] = bundle
        _CURRENT_TOPIC_BUNDLE.set((id(self), bundle))
        self._store = bundle.store
        self._topic_service = bundle.topic_service
        self._topic_outcome_queue = bundle.topic_outcome_queue
        self._services_built = True

    def ensure_services(self) -> None:
        from jiuwenswarm.common.edition import is_enterprise

        if is_enterprise():
            self._ensure_enterprise_services()
            return
        if self._services_built:
            if self.topic_service is not None:
                return
            from jiuwenswarm.agents.harness.common.recommendation.topic_search import (
                OpenJiuwenNativeSearchContractError,
                selected_topic_search_provider_id,
            )

            try:
                selected_topic_search_provider_id()
            except OpenJiuwenNativeSearchContractError:
                return
        from jiuwenswarm.agents.harness.common.recommendation.topic_starter import (
            TopicStarterStore,
        )
        from jiuwenswarm.common.paths import get_agent_workspace_dir

        if self.store is None:
            self.store = TopicStarterStore(get_agent_workspace_dir() / "recommendation.db")
        service, queue = _build_topic_starter_services(
            self.store,
            outcome_queue=self.topic_outcome_queue if self._services_built else None,
        )
        self.topic_service = service
        self.topic_outcome_queue = queue
        if service is not None:
            self._attach_prepared_callback(service)
        self._services_built = True

    async def start(self) -> None:
        # Pools fill on enable / chat successor / click — not on process boot
        # or a midnight timer.
        self.ensure_services()

    async def shutdown(self) -> None:
        pending = tuple(self.legacy_tasks)
        for item in pending:
            item.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        seen: set[int] = set()
        services = [self.topic_service]
        services.extend(bundle.topic_service for bundle in self._topic_bundles.values())
        for service in services:
            if service is None or id(service) in seen:
                continue
            seen.add(id(service))
            await _shutdown_topic_starter_services(service)
        self._topic_bundles.clear()
        self._services_built = False

    def on_chat_completed(self, session_id: str, request_id: str) -> None:
        self.ensure_services()
        service = self.topic_service
        if service is None:
            return
        from jiuwenswarm.agents.harness.common.recommendation.topic_history import (
            clear_session_window_cache,
        )

        # The turn that just completed may belong to a session the cached window
        # predates; the next scan must enumerate it rather than reuse that window.
        clear_session_window_cache()
        from jiuwenswarm.agents.harness.common.recommendation.topic_product import (
            normalize_topic_work_mode,
            scope_for_project,
        )
        from jiuwenswarm.server.runtime.session.session_metadata import (
            get_session_metadata,
        )

        metadata = get_session_metadata(
            session_id, cache_bust=True, enable_writeback=False,
        ) or {}
        project_id = metadata.get("project_id")
        work_mode = normalize_topic_work_mode(metadata.get("work_mode"))
        # Global welcome only follows non-project chats; a project welcome only
        # follows that project's chats. Never refresh both from one turn.
        if project_id not in (None, "", "default", "default_code"):
            service.schedule_successor(
                context_scope=scope_for_project(str(project_id)),
                project_id=project_id,
                work_mode=work_mode,
                visit_id=request_id,
            )
            return
        service.schedule_successor(
            context_scope="global_new_chat",
            project_id=None,
            work_mode=work_mode,
            visit_id=request_id,
        )

    async def on_language_changed(self, language: str) -> None:
        """Serve the new language immediately and rebuild pools in the background."""

        self.ensure_services()
        from jiuwenswarm.agents.harness.common.recommendation.topic_controls import (
            clear_recommendation_language_cache,
        )
        from jiuwenswarm.agents.harness.common.recommendation.topic_history import (
            clear_session_window_cache,
        )
        from jiuwenswarm.common.schema.message import (
            TOPIC_STARTERS_CONTROL_CHANGED_EVENT,
        )

        clear_recommendation_language_cache()
        clear_session_window_cache()
        service = self.topic_service
        enabled = bool(
            service is not None
            and service.configuration_status().get("enabled")
        )
        if enabled:
            service.schedule_seed("recommendation-language-changed")
        # The existing event contract carries the switch state; the frontend
        # writes it straight into its recommendation state.
        await self.emit(
            TOPIC_STARTERS_CONTROL_CHANGED_EVENT,
            {"enabled": enabled, "preferred_language": language},
        )

    async def session_left_project(self, project_id: str, session_id: str) -> None:
        """No-op: leaving a project must not auto-refresh topic pools."""

        del project_id, session_id

    async def _refresh_pools_if_ui_language_changed(self) -> None:
        """Rebuild this tenant's topic pools when the bound UI language changed."""

        from jiuwenswarm.enterprise.edition import is_enterprise

        if not is_enterprise():
            return
        from jiuwenswarm.agents.harness.common.recommendation.topic_controls import (
            recommendation_language,
        )
        from jiuwenswarm.enterprise.tenant.tenant_context import TenantContext

        language = recommendation_language()
        tenant = str(TenantContext.current_tenant_key() or "")
        previous = self._ui_language_by_tenant.get(tenant)
        self._ui_language_by_tenant[tenant] = language
        if previous is not None and previous != language:
            await self.on_language_changed(language)

    def _schedule_enterprise_pool_miss(
        self,
        *,
        action: str,
        params: dict[str, Any],
        request_id: str,
        result: Any,
    ) -> None:
        """Fill an enterprise welcome pool that the current UI language cannot serve."""

        from jiuwenswarm.enterprise.edition import is_enterprise

        if not is_enterprise() or action != "get" or not getattr(result, "ok", False):
            return
        payload = getattr(result, "payload", None)
        if not isinstance(payload, dict) or payload.get("reason") != "v6_pool_miss":
            return
        if payload.get("preparation_state") not in {"preparing", "ready"}:
            return
        self.ensure_services()
        service = self.topic_service
        if service is None:
            return
        from jiuwenswarm.agents.harness.common.recommendation.topic_product import (
            normalize_topic_work_mode,
        )

        context_scope = str(params.get("context_scope") or payload.get("context_scope") or "")
        if not context_scope:
            return
        service.schedule_successor(
            context_scope=context_scope,
            project_id=params.get("project_id", payload.get("project_id")),
            work_mode=normalize_topic_work_mode(
                params.get("work_mode") or payload.get("work_mode"),
            ),
            visit_id=request_id or "topic-language-miss",
        )

    async def handle(
        self,
        *,
        action: str,
        params: dict[str, Any],
        session_id: str,
        request_id: str,
    ) -> Any:
        from jiuwenswarm.server.runtime.recommendation_rpc import dispatch_recommendation

        await self._refresh_pools_if_ui_language_changed()
        result = await dispatch_recommendation(
            self,
            action=action,
            params=params,
            session_id=session_id,
            request_id=request_id,
        )
        self._schedule_enterprise_pool_miss(
            action=action,
            params=params,
            request_id=request_id,
            result=result,
        )
        return result
