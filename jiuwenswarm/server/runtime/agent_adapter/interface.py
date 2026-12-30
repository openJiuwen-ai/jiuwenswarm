# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""JiuWenSwarm Facade - 统一入口与 SDK 适配层.

此模块提供：
- 统一的 JiuWenSwarm 公开 API
- SDK 工厂路由（通过环境变量选择）
- 公共编排逻辑（session 队列、Skills 路由、heartbeat、流式包装）
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import re
import time
import uuid
from collections.abc import AsyncIterator, Callable
from concurrent.futures import Future
from contextlib import aclosing
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from typing import Any, Tuple  # noqa: UP035 - legacy typing alias kept intentionally
from weakref import WeakValueDictionary

from agent_gateway.common.interrupt_resume import CLIENT_TOOL_INTERRUPT_SOURCE
from agent_gateway.common.mode_matrix import (
    canonicalize_mode_text,
    is_code_profile_mode,
    is_team_plan_mode,
    is_web_composable_mode,
    read_request_work_mode,
    resolve_new_canonical_mode,
)
from agent_gateway.common.mode_matrix import (
    is_team_mode as is_team_runtime_mode,
)
from agent_gateway.common.session_message import (
    SESSION_MESSAGE_INTERNAL_KEY,
    SESSION_MESSAGE_ORIGIN,
    with_cross_session_history_metadata,
)
from agent_gateway.extensions.registry import ExtensionRegistry  # noqa: F401 - facade import kept for compatibility
from e2a.constants import (
    E2A_CANCEL_SOURCE_CLIENT_DISCONNECT,
    E2A_INTERNAL_CANCEL_SOURCE_KEY,
)
from e2a.hooks import AgentServerHookEvents, MemoryHookContext  # noqa: F401 - facade import kept for compatibility

from jiuwenswarm.agents.harness.code.prompt.plan_approval import (
    PLAN_EXECUTE_OPTION_VALUES,
    PLAN_REMINDER_ORIGINAL_QUERY_KEY,
    PLAN_REVISE_OPTION_VALUES,
    PLAN_SKIP_OPTION_VALUES,
    plan_skip_feedback,
)
from jiuwenswarm.agents.harness.common.auto_memory import (
    _execute_auto_memory_extraction,
)
from jiuwenswarm.agents.harness.common.memory.config import (
    get_memory_mode,
    is_auto_memory_enabled,
    is_memory_enabled,
)
from jiuwenswarm.agents.harness.common.memory.plugin import supported_memory_session
from jiuwenswarm.agents.harness.common.rails.interrupt.interrupt_helpers import (
    EVOLUTION_INTERRUPT_METADATA_SOURCES,
    is_interrupt_resume_payload,
)
from jiuwenswarm.agents.harness.common.rails.interrupt.permission_options import (
    ALLOW_ONCE,
    ALWAYS_ALLOW,
    REJECT,
    SESSION_ALLOW,
    is_keep_planning_value,
    normalize_option_value,
    resolve_permission_action,
)
from jiuwenswarm.agents.harness.common.rails.permissions.root_context import (
    HOST_USER_ORIGIN_EXTERNAL,
    HOST_USER_ORIGIN_INTERNAL,
)
from jiuwenswarm.agents.harness.common.rails.permissions.tool_permission_context import (
    SKILLS_REBUILD_SILENT,
)
from jiuwenswarm.agents.harness.common.recommendation.prompt_suggestion import (
    USER_INTERACTION_EVENTS,
)
from jiuwenswarm.common.chat_final import ensure_final_mode_inplace
from jiuwenswarm.common.config import get_config
from jiuwenswarm.common.context_keys import (
    JIUWENSWARM_CHANNEL_CONTEXT_KEY,
    JIUWENSWARM_SKIP_A2UI_CONTEXT_KEY,
)
from jiuwenswarm.common.eval_mode import (
    NORMAL_MODE,
    is_eval_mode,
    is_normal_mode,
    is_single_use_evaluation,
)
from jiuwenswarm.common.input_guard import InputTooLongError
from jiuwenswarm.common.paths import (
    get_agent_home_dir,  # noqa: F401 - facade import kept for compatibility
    get_agent_workspace_dir,
    get_env_file,
)
from jiuwenswarm.common.runtime_workspace import RuntimeWorkspacePaths
from jiuwenswarm.common.schema.agent import (
    AgentRequest,
    AgentResponse,
    AgentResponseChunk,
)
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.common.utils import apply_free_search_runtime_defaults, mask_sensitive
from jiuwenswarm.dotenv_early import load_dotenv_runtime
from jiuwenswarm.enterprise import is_enterprise
from jiuwenswarm.runtime.client_tools import client_tool_answers
from jiuwenswarm.runtime.session.model import (
    TEAM_ATTACH_ONLY_PARAM,
    TEAM_EXECUTION_CONTEXT_METADATA_KEY,  # noqa: F401 - facade import kept for compatibility
)
from jiuwenswarm.server.runtime.agent_adapter.agent_adapters import (
    AgentAdapter,
    create_adapter,
    resolve_sdk_choice,
)
from jiuwenswarm.server.runtime.agent_adapter.deferred_capabilities import deferred
from jiuwenswarm.server.runtime.agent_adapter.management_routes import (
    _AGENT_GROUP_PACKAGE_METHODS as _AGENT_GROUP_PACKAGE_METHODS,  # noqa: PLC0414 - intentional facade re-export alias
)
from jiuwenswarm.server.runtime.agent_adapter.management_routes import (
    _PACKAGE_ROUTES,
    _PLUGIN_ROUTES,
    _SESSION_ASSET_ROUTES,
    _SESSION_EQUIPMENT_DEFAULTS_ROUTES,
    _SKILL_ROUTES,
    _SKILL_SYNC_WS_REJECTED,
    _SKILLDEV_METHODS,
)
from jiuwenswarm.server.runtime.agent_adapter.management_routes import (
    _SKILL_SYNC_HANDLERS as _SKILL_SYNC_HANDLERS,  # noqa: PLC0414 - intentional facade re-export alias
)
from jiuwenswarm.server.runtime.agent_adapter.management_routes import (
    _SKILL_VISIBILITY_WRITE_HANDLERS as _SKILL_VISIBILITY_WRITE_HANDLERS,  # noqa: PLC0414 - facade re-export alias
)
from jiuwenswarm.server.runtime.agent_adapter.method_guard import (
    is_chat_turn_method,
    method_not_found_response,
    req_method_value,
)
from jiuwenswarm.server.runtime.agent_adapter.prompt_context import (
    prepare_prompt_context,
)
from jiuwenswarm.server.runtime.agent_adapter.statusline_setup_agent import (
    STATUSLINE_SETUP_SYSTEM_PROMPT,
    build_statusline_setup_dispatch,
)
from jiuwenswarm.server.runtime.agent_adapter.user_turn import (
    TEAM_USER_TURN_KEY,
    UserTurn,
)
from jiuwenswarm.server.runtime.session.history_context import (
    history_context_request,
    history_context_stream,
)
from jiuwenswarm.server.runtime.session.history_io import (
    run_history_io as _run_history_io,
)
from jiuwenswarm.server.runtime.session.history_io import skips_process_history
from jiuwenswarm.server.runtime.session.session_history import (
    append_compact_history_records,
    append_history_record,
    collapse_file_content_blocks,
)
from jiuwenswarm.server.runtime.session.session_manager import SessionManager
from jiuwenswarm.server.runtime.skill.skill_manager import SkillManager, SkillRpcError  # noqa: F401 - facade import
from jiuwenswarm.server.utils.utils import is_team_params

TeamA2UIBlockBuffer = deferred("jiuwenswarm.server.runtime.a2ui.integration", "TeamA2UIBlockBuffer")
should_finalize_a2ui_content = deferred(
    "jiuwenswarm.server.runtime.a2ui.runtime.finalizer", "should_finalize_a2ui_content")


async def finalize_assistant_response_if_a2ui(*args, **kwargs):
    from jiuwenswarm.server.runtime.a2ui.integration import (
        finalize_assistant_response_if_a2ui as finalize,
    )

    return await finalize(*args, **kwargs)


async def _check_user_input_guard(adapter: Any, request: AgentRequest, query: Any) -> None:
    """Ask the adapter to reject one input that cannot fit its model window.

    Runs before the user turn is written to history, so a rejected message is
    never restored into the context on the next session warmup. Adapters that
    do not implement the gate (for example external harnesses) are unaffected.

    Only :class:`InputTooLongError` propagates. Any other failure is logged
    and ignored: this gate is an optimization, never a new failure mode.
    """
    checker = getattr(adapter, "check_user_input_guard", None)
    if not callable(checker):
        return
    try:
        result = checker(request, query)
        # Adapters currently implement this as a coroutine; accept a sync
        # implementation too so an extension cannot silently bypass the gate.
        if inspect.isawaitable(result):
            await result
    except InputTooLongError:
        raise
    except Exception:  # noqa: BLE001 - the gate must never break a request
        logger.warning(
            "[JiuWenSwarm] input guard check failed; continuing request",
            exc_info=True,
        )


async def persist_cancelled_llm_usage(
    chunk: AgentResponseChunk, *, request: AgentRequest, session_id: str,
) -> None:
    """Preserve an accepted usage event when its output consumer has closed."""
    if skips_process_history("chat.usage_metadata"):
        return
    payload = chunk.payload
    extra = {key: value for key, value in payload.items() if key not in ("event_type", "content")}
    params = request.params if isinstance(request.params, dict) else {}
    extra = with_cross_session_history_metadata(
        _with_heartbeat_history_metadata(
            _with_web_agent_template_metadata(
                extra, params, request.channel_id, event_type="chat.usage_metadata", payload=payload,
            ), params,
        ), _cross_session_marker_from_params(params),
    ) or {}
    timestamp = _resolve_final_record_timestamp(
        event_type="chat.usage_metadata", segment_started_at=None, extra_fields=extra,
    )
    await _run_history_io(
        append_history_record, session_id=session_id, request_id=request.request_id,
        channel_id=request.channel_id, role="assistant", event_type="chat.usage_metadata",
        content="", timestamp=timestamp, extra=extra, mode=params.get("mode", "unknown"),
    )


def _with_request_runtime_context(
    run: object,
    *,
    channel: str,
    skip_a2ui: bool,
) -> dict[str, Any]:
    """Return a copy of ``run`` carrying JiuwenSwarm request metadata."""
    run_data = dict(run) if isinstance(run, dict) else {}
    raw_context = run_data.get("context")
    context = dict(raw_context) if isinstance(raw_context, dict) else {}
    raw_extra = context.get("extra")
    extra = dict(raw_extra) if isinstance(raw_extra, dict) else {}
    extra[JIUWENSWARM_CHANNEL_CONTEXT_KEY] = channel
    if skip_a2ui:
        extra[JIUWENSWARM_SKIP_A2UI_CONTEXT_KEY] = True
    context["extra"] = extra
    run_data["context"] = context
    return run_data


def _cross_session_marker_from_params(params: Any) -> Any:
    """Extract the internal cross-Session marker from request params."""
    if not isinstance(params, dict):
        return None
    return params.get(SESSION_MESSAGE_INTERNAL_KEY)


from jiuwenswarm.server.runtime.agent_adapter.request_completion import (
    _announce_durable_completion,  # noqa: F401 - facade import kept for compatibility
    _await_history_receipt,
    _complete_history_request,
    _session_message_owns_completion,
)


def _person_drove_turn(request: AgentRequest, *, is_team_mode: bool) -> bool:
    """The person asked for this turn: a message they sent, or their answer to the agent's question.

    Background recommendation, team members, Heartbeat, cron and another Session's Agent start
    turns the person did not ask for (topic spec D4).
    """
    if request.channel_id == "ag-ui" or is_team_mode or _session_message_owns_completion(request):
        return False
    if is_interrupt_resume_payload(request.params, request.channel_id):
        return True
    return is_external_user_authored_dispatch(
        request.params, channel_id=request.channel_id, request_method=request.req_method, metadata=request.metadata,
    )


def _starter_interaction_context(params: Any, query: Any) -> str:
    lineage = (_history_user_extra(params) or {}).get("topic_starter")
    if not lineage:
        return ""
    from jiuwenswarm.agents.harness.common.recommendation.topic_product import (
        find_exact_terminal_card,
    )
    from jiuwenswarm.agents.harness.common.recommendation.topic_starter import (
        TopicStarterStore,
    )
    database = get_agent_workspace_dir() / "recommendation.db"
    if not database.exists():
        return ""
    card = find_exact_terminal_card(
        TopicStarterStore(database),
        **{key: value for key, value in lineage.items() if key != "exposure_id"},
    )
    if card is None or card.get("prompt") != query:
        return ""
    evidence = card.get("evidence_bundle") or {}
    # The clicked answer is scoped to the card's own evidence. Earlier source
    # conversations are deliberately not read back: the click path must not pay
    # for a history scan, and the user's earlier constraints are not inherited.
    return (
        "Answer the clicked question using the stored topic context below. "
        "No modification forbids writes, not inspection or read-only checks. "
        "Explanation only asks for proposed steps rather than execution. It permits "
        "reading relevant files; running a disposable sample requires the user's explicit "
        "request for execution or operational verification.\n"
        "The clicked question is the answer scope; stored context must not add a request "
        "or premise. When the question takes an effect, cause or pattern for granted, that is the first "
        "claim to support: say whether it holds, holds only under stated conditions, or "
        "is not supported, and answer from there instead of explaining an effect you have "
        "not established. Every claim the answer "
        "relies on for it (what a command or query does, a quantity, a cause, or which "
        "of two cases is larger, longer or earlier) needs support you name in the "
        "reply: when the user explicitly requested execution or operational verification, "
        "a result you observed by running a disposable sample; or a short calculation "
        "from an established formula; or a page fetched "
        "during this reply that states that claim for the same case; quotation marks are "
        "only for words that page contains. A page about a neighbouring "
        "quantity, period or condition, a search snippet, or a page you could not "
        "fetch does not support it. Leave out a claim without such support or state "
        "it as unverified together with what would settle it. Distinguish established "
        "mechanisms from hypotheses and context-dependent exceptions.\n"
        "Separate source facts, observed tool results and proposed steps. A source_url "
        "beginning with project:// or profile:// names the stored record shown in "
        "source_context, not a file to look for. If a document "
        "or file is missing, state what is unknown; do not search outside the project "
        "or infer its runtime, required versions, dependencies or data structure from "
        "the topic alone. Explain what information would resolve the missing fact. "
        "Do not fill unknown requirements with example version numbers or unrelated "
        "toolchains; use the project's documented requirement or leave it unknown. "
        "For an explanation-only request, give concise steps with their prerequisites "
        "and the result each should produce, marking every step you did not run as "
        "not executed.\n"
        "When the user explicitly asks for execution or operational verification, run "
        "the needed commands, queries or code on a newly allocated disposable sample "
        "with known contents, preserving the user's files, and mark any step you could "
        "not run as not executed. Explanation, comparison and proposed-method questions "
        "do not themselves ask you to run a sample or create files. An explicit "
        "restriction not to run commands also applies to disposable samples. "
        "Never present output you did not observe. Check the actual result "
        "against those contents, not just the exit status. Test the claimed property: "
        "read-only access requires a rejected write through the same connection; "
        "unchanged contents require a full before/after comparison. Neither a file "
        "listing nor successful reads prove permissions, locks or backup completeness. "
        "Inspect a database's actual schema before referring to tables or columns. "
        "Describe only the exact tested procedure as verified, identify the sample, "
        "and keep all unexecuted commands and the user's own files explicitly unverified.\n"
        + json.dumps({
            "category": card.get("category"),
            "source_url": evidence.get("source_url"),
            "published_at": evidence.get("published_at"),
            "source_context": evidence.get("exact_spans") or evidence.get("content_boundary"),
            "publication_date_provenance": evidence.get("publication_date_provenance"),
        }, ensure_ascii=False)
    )


class _TeamPlanApprovalPayloadError(ValueError):
    """Raised when a structured team.plan approval payload is malformed."""


def compute_chat_send_mcp_needed(params: dict[str, Any] | None) -> list[str]:
    """``params.mcp`` ∪ connectors from ``agent_template_name`` / ``plugin_names``.

    Always returns a list (never ``None``). ``reconcile_session_mcp`` still
    filters/strips names. Absent/``[]`` ``mcp`` no longer drops connectors
    declared by this turn's equipment params.
    """
    p = params if isinstance(params, dict) else {}
    mcp = p.get("mcp")
    agent_template_id = p.get("agent_template_name")
    plugin_ids = p.get("plugin_names")
    has_template = isinstance(agent_template_id, str) and bool(agent_template_id.strip())
    has_plugins = isinstance(plugin_ids, list) and any(
        isinstance(item, str) and item.strip() for item in plugin_ids
    )
    if not has_template and not has_plugins:
        return list(dict.fromkeys(
            item.strip() for item in (mcp if isinstance(mcp, list) else [])
            if isinstance(item, str) and item.strip()
        ))

    from jiuwenswarm.server.runtime import extension_package_manager as package_manager

    if isinstance(agent_template_id, str) and agent_template_id.strip():
        try:
            agent_template_id = package_manager.resolve_equipment_runtime_id(
                "agent_templates", agent_template_id
            )
        except (TypeError, ValueError):
            pass
    plugin_ids = p.get("plugin_names")
    if isinstance(plugin_ids, list):
        resolved_plugin_ids: list[Any] = []
        for item in plugin_ids:
            if isinstance(item, str) and item.strip():
                try:
                    item = package_manager.resolve_equipment_runtime_id(
                        "plugin_packages", item
                    )
                except (TypeError, ValueError):
                    pass
            resolved_plugin_ids.append(item)
        plugin_ids = resolved_plugin_ids
    connectors = package_manager.collect_connectors_for_packages(
        agent_template_id=agent_template_id,
        plugin_ids=plugin_ids if isinstance(plugin_ids, list) else None,
        skip_missing=True,
    )
    out: list[str] = []
    seen: set[str] = set()
    for item in (mcp if isinstance(mcp, list) else []) + connectors:
        if not isinstance(item, str):
            continue
        name = item.strip()
        if not name or name in seen:
            continue
        seen.add(name)
        out.append(name)
    return out


def restore_chat_send_equipment_params_sync(
    session_id: str | None,
    params: dict[str, Any],
    *,
    seed_defaults: bool = True,
) -> dict[str, Any]:
    """Synchronous core of :func:`restore_chat_send_equipment_params`.

    Same tri-state contract: explicit empty values ("") / ([]) mean "clear",
    omission means "keep", and a fresh session without a snapshot gets the
    global default MCP set seeded once. Performs direct disk reads — use it
    only from worker threads (contexts without an event loop), such as the
    team/assembly resolution in ``agents/swarm/config.py`` that already runs
    inside ``asyncio.to_thread``.

    ``seed_defaults=False`` keeps only the snapshot backfill. The team
    assembly path uses it: defaults do not apply to team sessions (SDD-0030
    §2.5), and that path never persists a snapshot, so seeding there could
    not be "once" nor opted out of.
    """
    if not session_id:
        return params
    mode = str(params.get("mode") or "").strip().lower()
    if mode == "auto_harness" or is_team_runtime_mode(mode):
        return params
    from jiuwenswarm.server.runtime.session.session_metadata import (
        get_session_equipment,
    )

    saved = get_session_equipment(session_id)
    for key in ("agent_template_name", "plugin_names", "mcp"):
        if key not in params and key in saved:
            value = saved[key]
            params[key] = list(value) if isinstance(value, list) else value
    if seed_defaults and not saved and "mcp" not in params:
        from jiuwenswarm.common.config import get_default_equipment_mcp_names

        default_mcp = get_default_equipment_mcp_names()
        if default_mcp:
            params["mcp"] = list(default_mcp)
    return params


async def restore_chat_send_equipment_params(
    session_id: str | None,
    params: dict[str, Any],
) -> dict[str, Any]:
    """Fill omitted equipment fields from the session's persisted snapshot.

    Explicit empty values are never overwritten: omission means "keep", while
    ``""`` / ``[]`` mean "clear".

    Third-level source: when the session has no equipment snapshot at all
    (``get_session_equipment`` returns ``{}`` — a fresh session that never
    persisted one) and ``mcp`` is omitted, the global default equipment set
    (state.json ``is_default`` flags, live-filtered) seeds the field once. The first successful mount
    persists it as the session snapshot, so later default-list changes never
    retro-apply to this session. A snapshot that exists but is empty
    (explicit clear) is truthy here, so the escape hatch is preserved.

    Async entry for the chat.send wire: the whole synchronous core (both disk
    reads included) runs in a worker thread via ``asyncio.to_thread``, so the
    event loop never blocks on disk IO (review CR-10708-SF-001). Callers must
    ``await`` this coroutine.
    """
    return await asyncio.to_thread(
        restore_chat_send_equipment_params_sync, session_id, params
    )


def get_session_language(session_id: str | None) -> str | None:
    """Return the stored team lock, or ``None`` when nothing is locked.

    Reads the persistable team lock first, then session metadata. Does not
    choose a language and does not write metadata. Non-team callers must not
    use this to apply an old ``session_language``.
    """
    from jiuwenswarm.enterprise.config.preferred_language import (
        persistable_session_language,
    )

    bound = persistable_session_language()
    if bound:
        return bound
    if not session_id:
        return None
    from jiuwenswarm.common.i18n import try_normalize_preferred_language
    from jiuwenswarm.server.runtime.session.session_metadata import get_session_metadata

    try:
        stored = try_normalize_preferred_language(
            (get_session_metadata(session_id) or {}).get("session_language")
        )
    except Exception:  # noqa: BLE001 — 元数据不可读时交给决议函数决定
        logger.debug("[Language] read session_language failed", exc_info=True)
        stored = None
    return stored or None


def _resolved_turn(
    request: Any,
    preferred_lang: str,
    *,
    model_response_language: str | None = None,
    detect: bool | None = None,
):
    """Resolve this request. Non-team sessions do not read a stored lock.

    The first call at a request entry passes the prefetched model preference.
    Later calls inside the request language context omit it and read the same
    value back.
    Answer turns (interrupt resume) pass ``detect=False`` so card text is not
    treated as a language and a missing team lock is not created.
    """
    from jiuwenswarm.enterprise.config.preferred_language import (
        resolve_turn_language_state,
    )

    params = request.params if isinstance(getattr(request, "params", None), dict) else {}
    if detect is None:
        detect = not is_interrupt_resume_payload(
            params, str(getattr(request, "channel_id", "") or ""),
        )
    team_session = is_team_params(params)
    stored = (
        get_session_language(getattr(request, "session_id", None))
        if team_session
        else None
    )
    kwargs: dict[str, Any] = {
        "team_session": team_session,
        "session_language": stored,
        "detect": detect,
    }
    if model_response_language is not None:
        kwargs["model_response_language"] = model_response_language
    return resolve_turn_language_state(request, preferred_lang, **kwargs)


async def _request_language_context(request: Any, preferred_lang: str, user_id: str | None):
    """Prefetch the model language preference once, then resolve once."""
    from jiuwenswarm.enterprise.config.preferred_language import (
        RequestLanguageContext,
        resolve_model_response_language_async,
    )

    model_language = await resolve_model_response_language_async(user_id)
    resolved = _resolved_turn(
        request,
        preferred_lang,
        model_response_language=model_language,
    )
    return RequestLanguageContext(
        turn_language=resolved.language,
        session_lock=resolved.session,
        preference_language=preferred_lang,
        model_response_language=model_language,
    )


def _permission_card_ids_from_answers(answers: list[dict]) -> list[str]:
    """Normalize the single opaque permission-card locator."""

    if len(answers) != 1:
        return []
    answer = answers[0]
    if not isinstance(answer, dict):
        return []
    raw_card_id = answer.get("card_id")
    if not isinstance(raw_card_id, str):
        return []
    card_id = raw_card_id.strip()
    if not card_id or len(card_id) > 128:
        return []
    return [card_id]


def _history_user_content(params: Any, query: Any) -> Any:
    """返回写入历史记录的用户消息内容.

    追加补充/调整请求时，``query`` 是包装后的提示词模板，会把模型提示词暴露到
    历史记录里。这里优先使用原始用户输入 ``supplement_input`` 作为展示内容。

    进入 plan 的那一轮同理：``query`` 前面被拼了一段 <system-reminder>，历史里
    要还原成用户原文，否则重新加载会话会把提示词当成用户提问显示出来。

    Gateway 可能已把 ``@path`` 展开成 ``<file-content>`` 正文；历史只保留 ``@path``，
    避免 transcript 膨胀，也不影响当轮已发给模型的内联内容。
    """
    content: Any
    if not isinstance(params, dict):
        content = query
    elif params.get("is_supplement"):
        supplement_input = params.get("supplement_input")
        if isinstance(supplement_input, str) and supplement_input.strip():
            content = supplement_input
        else:
            content = query
    else:
        original_query = params.get(PLAN_REMINDER_ORIGINAL_QUERY_KEY)
        content = original_query if isinstance(original_query, str) else query

    if isinstance(content, str):
        return collapse_file_content_blocks(content)
    return content


def _warn_unrecognised_approval_option(
    branch: str,
    source: Any,
    request_id: Any,
    value: Any,
    outcome: str,
) -> None:
    """审批选项没认出来时留一条告警，然后才按拒绝兜底。

    兜底成拒绝是对的：认不出来就不该放行。但在此之前它是静默的——用户点了同意，
    工具被拒，现场只剩一句用户看不到的 feedback，排查时无从下手。选项文案是跨端
    约定，任何一端改了字面量都会以"用户拒绝"的形式出现，因此这条告警要带上原始
    取值和落到哪个分支。

    取值为空是渲染端的"取消"（TUI 无拒绝项时按 Esc 即回传空串），属于正常路径，
    不是解析失败，不告警。
    """
    if not normalize_option_value(value):
        return
    logger.warning(
        "[JiuWenSwarm] %s unrecognised approval option: source=%s request_id=%s "
        "value=%r outcome=%s. The answer is refused because it could not be decoded, "
        "not because the user declined; check that the option vocabulary in "
        "permission_options matches what the channel sends.",
        branch,
        source,
        request_id,
        value,
        outcome,
    )


def is_external_user_authored_dispatch(
    params: Any,
    *,
    channel_id: Any = "",
    request_method: Any = None,
    metadata: Any = None,
) -> bool:
    """Return whether Host ingress proved an external user-authored dispatch."""

    if not isinstance(params, dict):
        return False
    # Scheduled Heartbeats reuse the original channel, including web. Inspect
    # each ingress container separately so merging metadata cannot erase a marker.
    for container in (params, metadata, params.get("metadata")):
        if isinstance(container, dict) and isinstance(
            container.get(SESSION_MESSAGE_INTERNAL_KEY), dict
        ):
            return False
        automation = container.get("automation") if isinstance(container, dict) else None
        if isinstance(automation, dict) and str(automation.get("kind") or "").strip().lower() == "heartbeat":
            return False
    if params.get("log_as_user") is False:
        return False
    if params.get("attach_goal") is True:
        return False
    if is_interrupt_resume_payload(params, channel_id):
        return False
    if request_method == ReqMethod.COMMAND_GOAL:
        return False
    if str(channel_id or "").strip().lower() in {"cron", "heartbeat"}:
        return False
    return not str(params.get("source") or "").strip()


def _should_record_user_history(params: Any, channel_id: str = "") -> bool:
    # History visibility is not permission authority: retain Heartbeat turns.
    if not isinstance(params, dict):
        return True
    if params.get("log_as_user") is False:
        return False
    # Second-step goal attach is host control traffic, not a user utterance.
    if params.get("attach_goal") is True:
        return False
    # An attach-only subscription submits no input at all; a record here would
    # leave a dangling user turn that makes the frontend wait forever.
    if params.get(TEAM_ATTACH_ONLY_PARAM) is True:
        return False
    if is_interrupt_resume_payload(params, channel_id):
        return False
    return str(params.get("source") or "") != "proactive_recommendation"


def _workspace_quota_exceeded_payload(*, stream: bool = False) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "error": "WORKSPACE_QUOTA_EXCEEDED",
        "code": "WORKSPACE_QUOTA_EXCEEDED",
        "detail": "WORKSPACE_QUOTA_EXCEEDED",
    }
    if stream:
        payload["event_type"] = "chat.error"
    return payload








async def _reload_workspace_quota_policies_if_enabled() -> None:
    """Chat 入口刷新策略缓存；身份由 ``bind_request_tenant`` 信封覆盖整轮请求。"""
    from jiuwenswarm.enterprise.capabilities.workspace.quota import (
        is_workspace_quota_enabled,
    )

    if not is_workspace_quota_enabled():
        return
    from jiuwenswarm.enterprise.capabilities.workspace.policy_reload import (
        reload_quota_policies_from_gateway_db,
    )

    await reload_quota_policies_from_gateway_db()


def _is_ask_user_answer_resume(params: Any, channel_id: str = "") -> bool:
    """问题澄清答案 resume：source=ask_user_interrupt 且带非空 answers 数组。

    这类 resume 被 _should_record_user_history 排除（不写 user 消息），但答案需要
    单独以 chat.ask_user_answer assistant 记录落盘，刷新后才能回显。
    """
    if not isinstance(params, dict):
        return False
    from jiuwenswarm.agents.harness.common.rails.interrupt.interrupt_helpers import (
        is_subagent_approval_answer,
    )

    if is_subagent_approval_answer(params, channel_id):
        return True
    if str(params.get("source") or "").strip() != "ask_user_interrupt":
        return False
    answers = params.get("answers")
    return isinstance(answers, list) and bool(answers)


_GOAL_STREAM_TERMINAL_STATUSES = frozenset({"paused", "completed", "blocked"})


def _goal_stream_terminal_state(
    event_type: str,
    payload: dict[str, Any],
) -> bool | None:
    """Return the latest explicit Goal lifecycle state carried by an event.

    ``None`` means the event is not a usable Goal lifecycle declaration. A
    missing Goal on a Goal event means it was cleared and therefore settled.
    """
    if event_type not in {"goal.snapshot", "goal.updated"}:
        return None
    if "goal" not in payload:
        return None
    goal = payload.get("goal")
    if goal is None:
        return True
    if not isinstance(goal, dict):
        return None
    status = str(goal.get("status") or "").strip().lower()
    if status == "active":
        return False
    if status in _GOAL_STREAM_TERMINAL_STATUSES:
        return True
    return None


def _goal_stream_identity(payload: dict[str, Any]) -> tuple[str | None, int | None]:
    """Return the logical Goal identity carried by a Goal lifecycle event."""
    goal = payload.get("goal")
    if not isinstance(goal, dict):
        return None, None
    goal_id = str(goal.get("goal_id") or "").strip() or None
    revision = goal.get("revision")
    if not isinstance(revision, int) or isinstance(revision, bool):
        revision = None
    return goal_id, revision


def _goal_stream_session_adapter(adapter: Any, session_id: str) -> Any | None:
    """Resolve the already-created session adapter without creating a new one."""
    if getattr(adapter, "_is_session_scoped_adapter", False):
        parent_session_id = getattr(adapter, "_parent_session_id", None)
        normalize_session_id = getattr(adapter, "_session_adapter_key", None)
        if parent_session_id is not None and callable(normalize_session_id):
            if normalize_session_id(parent_session_id) != normalize_session_id(session_id):
                return None
        return adapter
    get_cached_adapter = getattr(adapter, "_get_cached_session_adapter", None)
    if not callable(get_cached_adapter):
        return None
    try:
        return get_cached_adapter(session_id)
    except Exception:
        logger.debug(
            "[Goal] failed to resolve session adapter before Web settlement",
            exc_info=True,
        )
        return None


def _current_goal_stream_terminal_snapshot(
    adapter: Any,
    session_id: str,
) -> tuple[bool | None, str | None, int | None]:
    """Read the current Goal state and identity without guessing on failures.

    The stream-local terminal event is necessary but not sufficient: another
    request may resume or replace the Goal while the old stream is unwinding.
    Re-read the session adapter's lock-free Goal snapshot at the send boundary
    so an old terminal can never close a currently ACTIVE Goal.
    """
    target_adapter = _goal_stream_session_adapter(adapter, session_id)
    if target_adapter is None:
        return None, None, None
    instance = getattr(target_adapter, "_instance", None)
    manager = getattr(instance, "goal_manager", None)
    if manager is None:
        return None, None, None
    try:
        peek = getattr(manager, "peek", None)
        record = peek() if callable(peek) else manager.get_store().load()
    except Exception:
        logger.debug(
            "[Goal] failed to verify current Goal state before Web settlement",
            exc_info=True,
        )
        return None, None, None
    if record is None:
        return True, None, None
    goal_id = str(getattr(record, "goal_id", None) or "").strip() or None
    revision = getattr(record, "revision", None)
    if not isinstance(revision, int) or isinstance(revision, bool):
        revision = None
    status = getattr(record, "status", None)
    status_value = str(getattr(status, "value", status) or "").strip().lower()
    if status_value == "active":
        return False, goal_id, revision
    if status_value in _GOAL_STREAM_TERMINAL_STATUSES:
        return True, goal_id, revision
    return None, goal_id, revision


def _current_goal_stream_terminal_state(adapter: Any, session_id: str) -> bool | None:
    """Compatibility wrapper returning only the live terminal state."""
    terminal_state, _, _ = _current_goal_stream_terminal_snapshot(adapter, session_id)
    return terminal_state


def _goal_stream_terminal_identity_matches(
    stream_goal_id: str | None,
    stream_goal_revision: int | None,
    current_goal_id: str | None,
    current_goal_revision: int | None,
) -> bool:
    """Return whether a stream terminal still belongs to the live logical Goal."""
    if not stream_goal_id:
        return False
    if current_goal_id is None:
        # A cleared store has no identity; the last non-null stream identity is
        # carried in the terminal marker so the Web client can verify the clear.
        return True
    return (
        current_goal_id == stream_goal_id
        and current_goal_revision == stream_goal_revision
    )


def _web_goal_stream_terminal_chunks(
    request: AgentRequest,
    session_id: str,
    terminal_state: bool | None,
    *,
    goal: dict[str, Any] | None,
    goal_id: str | None,
    goal_revision: int | None,
) -> tuple[AgentResponseChunk, ...]:
    """Build Web Goal settlement plus the normal processing-status fallback.

    ``goal.updated`` is the authoritative Goal-only terminal. It is preserved
    in full by the pinned Gateway and is not subject to the Gateway's sibling
    ``processing=false`` suppression. The status frame is still emitted so
    the normal path also clears Gateway-side busy state when no sibling blocks
    it.
    """
    params = request.params if isinstance(request.params, dict) else {}
    action = str(params.get("action") or "get").strip().lower()
    mode = str(params.get("mode") or "").strip().lower()
    if (
        request.req_method != ReqMethod.COMMAND_GOAL
        or str(request.channel_id or "").strip().lower() != "web"
    ):
        return ()
    if bool(params.get("team")) or is_team_runtime_mode(mode):
        return ()
    if action not in {"set", "resume"}:
        return ()
    if terminal_state is not True or not goal_id:
        return ()
    terminal_payload: dict[str, Any] = {
        "event_type": "goal.updated",
        "session_id": session_id,
        "request_id": request.request_id,
        "goal": goal,
        "goal_id": goal_id,
        "is_processing": False,
        "is_complete": True,
        "goal_stream_terminal": True,
    }
    if goal_revision is not None:
        terminal_payload["goal_revision"] = goal_revision
    status_payload = {
        **terminal_payload,
        "event_type": "chat.processing_status",
    }
    return (
        AgentResponseChunk(
            request_id=request.request_id,
            channel_id=request.channel_id,
            payload=terminal_payload,
            is_complete=False,
        ),
        AgentResponseChunk(
            request_id=request.request_id,
            channel_id=request.channel_id,
            payload=status_payload,
            is_complete=False,
        ),
    )


async def _team_preflight_failure_chunks(
    request_id: str,
    channel_id: str | None,
    session_id: str,
    exc: Exception,
) -> AsyncIterator[AgentResponseChunk]:
    """Report a Team turn rejected before it reached the team runtime.

    The persistent leader stream of an earlier round keeps the Gateway from
    sending its fallback ``processing=false`` for this request, so when no Team
    work remains to settle the Session the terminal status is sent here.
    """
    from jiuwenswarm.agents.harness.team.team_manager import (
        team_session_has_active_work,
    )
    from jiuwenswarm.server.runtime.session.history_replay import HistoryReplayError

    logger.warning(
        "[JiuWenSwarm] Team turn rejected before dispatch: session_id=%s request_id=%s error=%s",
        session_id,
        request_id,
        exc,
    )
    if not isinstance(exc, HistoryReplayError):
        error_payload: dict[str, Any] = {
            "event_type": "chat.error",
            "error": mask_sensitive(str(exc)),
        }
        wire_fields = getattr(exc, "wire_fields", None)
        if callable(wire_fields):
            extra = wire_fields()
            if isinstance(extra, dict):
                error_payload.update(extra)
        yield AgentResponseChunk(
            request_id=request_id,
            channel_id=channel_id,
            payload=error_payload,
            is_complete=False,
        )
    if not team_session_has_active_work(session_id):
        yield AgentResponseChunk(
            request_id=request_id,
            channel_id=channel_id,
            payload={
                "event_type": "chat.processing_status",
                "session_id": session_id,
                "is_processing": False,
                "is_complete": True,
            },
            is_complete=False,
        )
    if isinstance(exc, HistoryReplayError):
        # RuntimeEvent.error carries the machine-readable recovery code.
        raise exc
    yield AgentResponseChunk(
        request_id=request_id,
        channel_id=channel_id,
        payload=None,
        is_complete=True,
    )


async def _persist_ask_user_answer_history(
    request: AgentRequest,
    session_id: str,
    params: dict[str, Any],
) -> None:
    """Persist an answered question under the original question request ID."""
    if not _is_ask_user_answer_resume(params, request.channel_id):
        return
    answer_request_id = str(params.get("request_id") or "").strip()
    if not answer_request_id:
        return

    from .sensitive_answers import redact_sensitive_answers

    await _run_history_io(
        append_history_record,
        wait_for_write=True,
        session_id=session_id,
        request_id=answer_request_id,
        channel_id=request.channel_id,
        role="assistant",
        event_type="chat.ask_user_answer",
        content="",
        timestamp=time.time(),
        extra={
            "request_id": answer_request_id,
            "source": params.get("source", "ask_user_interrupt"),
            "answers": redact_sensitive_answers(params["answers"]),
        },
        mode=params.get("mode", "unknown"),
    )


def _swarmflow_question_text(session_id: str, interaction_id: str) -> str:
    """Return the recorded question text of a workflow human turn.

    The reply request carries only correlation ids, so the question a person
    answered is recovered from its own ``chat.ask_user_question`` record; an
    empty string means the question could not be recovered.
    """
    from jiuwenswarm.server.runtime.session.session_history import (
        flush_history_writes,
        load_history_records,
    )

    flush_history_writes()
    for record in reversed(load_history_records(session_id)):
        if record.get("event_type") != "chat.ask_user_question":
            continue
        if str(record.get("request_id") or "") != interaction_id:
            continue
        questions = record.get("questions")
        if isinstance(questions, list) and questions and isinstance(questions[0], dict):
            return str(questions[0].get("question") or "")
    return ""


async def _persist_swarmflow_answer_history(
    request: AgentRequest,
    session_id: str,
    response: AgentResponse,
) -> None:
    """Persist a workflow human turn's answer under its question's request ID.

    Regular clarifications record ``chat.ask_user_answer`` on their answer path;
    ``chat.swarmflow_reply`` hands the reply straight to the Team, so without this
    the question keeps a history entry with no answer beside it. The answer is
    redacted with the question's own text so credential inputs mask the same way
    regular clarifications do; a question that cannot be recovered masks the
    typed answer as a precaution.
    """
    payload = response.payload if isinstance(response.payload, dict) else {}
    request_id = str(payload.get("interaction_id") or "").strip()
    params = request.params if isinstance(request.params, dict) else {}
    answer = str(params.get("answer") or "")
    if not request_id or not (answer or params.get("skip")):
        return
    from .sensitive_answers import redact_sensitive_answers, redact_unverified_answers

    question = await _run_history_io(_swarmflow_question_text, session_id, request_id)
    answers = [{"question": question, "selected_options": [], "custom_input": answer}]
    answers = (
        redact_sensitive_answers(answers)
        if question
        else redact_unverified_answers(answers)
    )
    await _run_history_io(
        append_history_record,
        session_id=session_id,
        request_id=request_id,
        channel_id=request.channel_id,
        role="assistant",
        event_type="chat.ask_user_answer",
        content="",
        timestamp=time.time(),
        extra={
            "request_id": request_id,
            "source": "swarmflow_human",
            "answers": answers,
            **({"skipped": True} if params.get("skip") else {}),
        },
        mode=params.get("mode", "unknown"),
    )


def _resolve_final_record_timestamp(
    *,
    event_type: str,
    segment_started_at: float | None,
    extra_fields: dict[str, Any] | None,
) -> float:
    """chat.final 落盘用「气泡出现的时刻」，收尾时刻另存 completed_at。"""
    completed_at = time.time()
    if event_type != "chat.final" or not segment_started_at:
        return completed_at
    if segment_started_at >= completed_at:
        return completed_at
    if isinstance(extra_fields, dict):
        extra_fields.setdefault("completed_at", completed_at)
    return segment_started_at


def _history_media_string(item: dict[str, Any], *keys: str) -> str | None:
    for key in keys:
        value = item.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _history_media_size(item: dict[str, Any]) -> int | float | None:
    for key in ("size_bytes", "sizeBytes"):
        value = item.get(key)
        if isinstance(value, (int, float)) and value >= 0:
            return value
    return None


def _history_media_record(value: Any, *, default_type: str = "image") -> dict[str, Any] | None:
    if not isinstance(value, dict):
        return None

    path = _history_media_string(value, "path")
    url = _history_media_string(value, "url")
    if not path and not url:
        return None

    media_type = _history_media_string(value, "type") or default_type
    filename = _history_media_string(value, "filename", "name") or (
        Path(path).name if path else "image"
    )
    mime_type = _history_media_string(value, "mime_type", "mimeType")
    size = _history_media_size(value)
    # The composer draft's own id (session.assets.register's idempotency key, see
    # session_assets.py): without it surviving a history reload, a historical
    # message's attachment can only be matched back to the session asset it
    # created by path alone -- ambiguous once the same path legitimately backs
    # more than one asset (a deliberate re-attach), see
    # resolveAssetDisplayNames (assetReferences.ts).
    client_id = _history_media_string(value, "clientId", "client_id")

    record: dict[str, Any] = {
        "type": media_type,
        "filename": filename,
    }
    if mime_type:
        record["mime_type"] = mime_type
    if path:
        record["path"] = path
    if url:
        record["url"] = url
    if size is not None:
        record["size_bytes"] = size
    if client_id:
        record["client_id"] = client_id
    return record


def _with_heartbeat_history_metadata(
    extra: dict[str, Any] | None,
    params: Any,
) -> dict[str, Any] | None:
    """Persist the public Heartbeat marker in the same shape Web events use."""
    result = dict(extra or {})
    if not isinstance(params, dict):
        return result or None
    automation = params.get("automation")
    if not isinstance(automation, dict) or automation.get("kind") != "heartbeat":
        return result or None

    # Some event payloads may already contain metadata.  Preserve it while
    # ensuring restored history exposes ``metadata.automation`` just like the
    # live Web stream.
    metadata = (
        dict(result.get("metadata"))
        if isinstance(result.get("metadata"), dict)
        else {}
    )
    metadata["automation"] = dict(automation)
    result["metadata"] = metadata
    # Do not retain a second top-level copy added by generic parameter merging.
    result.pop("automation", None)
    return result


def _stamp_cross_session_framework_language(extra: dict[str, Any]) -> None:
    """Record the framework language actually used for this cross-session turn."""
    cross_session = extra.get("cross_session")
    if not isinstance(cross_session, dict):
        return
    from jiuwenswarm.enterprise.config.preferred_language import current_turn_language

    language = current_turn_language()
    if language:
        cross_session["framework_language"] = language


def _history_user_extra(params: Any) -> dict[str, Any] | None:
    """Extract media/files/skills from ``params`` for the history extra.

    Image attachments and uploaded files are scoped to the *current turn* only
    so they are visible in the UI history but do not leak into later prompt
    contexts.  Skills, on the other hand, are persisted without a scope.

    Input and assistance origins describe how the person composed the message,
    so a turn another Session's Agent or a Heartbeat started carries none.
    """
    if not isinstance(params, dict):
        return None

    extra = with_cross_session_history_metadata(
        None, _cross_session_marker_from_params(params)
    ) or {}
    _stamp_cross_session_framework_language(extra)
    automation = params.get("automation")
    typed_by_person = "message_origin" not in extra and not (
        isinstance(automation, dict) and automation.get("kind") == "heartbeat"
    )
    input_origin = str(params.get("input_origin") or "").strip()
    if input_origin not in {
        "manual_free_text",
        "starter_click",
        "default_reply",
        "tab_suggestion",
        "prompt_suggestion",
        "pasted_or_unknown",
    }:
        input_origin = "pasted_or_unknown"
    assistance_origin = str(params.get("assistance_origin") or "").strip()
    if assistance_origin not in {
        "none",
        "starter_click",
        "default_reply",
        "tab_suggestion",
        "prompt_suggestion",
        "unknown",
    }:
        assistance_origin = "unknown"
    if typed_by_person:
        extra["input_origin"] = input_origin
        extra["assistance_origin"] = assistance_origin
    topic_starter = params.get("topic_starter")
    _field_items = (
        "manifest_id",
        "generation_batch_id",
        "exposure_id",
        "card_revision_id",
        "context_scope",
    )
    _condition = (
        typed_by_person
        and input_origin == "starter_click"
        and assistance_origin == "starter_click"
        and isinstance(topic_starter, dict)
        and set(topic_starter)
        == {
            "manifest_id",
            "generation_batch_id",
            "exposure_id",
            "card_revision_id",
            "context_scope",
            "project_id",
        }
        and all(
            isinstance(topic_starter.get(field), str)
            and bool(str(topic_starter[field]).strip())
            for field in _field_items
        )
        and (
            topic_starter.get("project_id") is None
            or (
                isinstance(topic_starter.get("project_id"), str)
                and bool(str(topic_starter["project_id"]).strip())
            )
        )
    )
    if (
        _condition
    ):
        from jiuwenswarm.agents.harness.common.recommendation.topic_product import (
            scope_for_project,
        )

        scope = str(topic_starter["context_scope"])
        project_id = topic_starter.get("project_id")
        scope_matches = (scope == "global_new_chat" and project_id is None) or (
            isinstance(project_id, str) and scope == scope_for_project(project_id)
        )
        if scope_matches:
            extra["topic_starter"] = dict(topic_starter)
    prompt_suggestion = params.get("prompt_suggestion")
    # The in-conversation suggestion the person accepted, sent as it was or edited.
    _condition2 = (
        typed_by_person
        and input_origin == "prompt_suggestion"
        and assistance_origin == "prompt_suggestion"
        and isinstance(prompt_suggestion, dict)
        and set(prompt_suggestion) == {"suggestion_id", "edited"}
        and isinstance(prompt_suggestion["suggestion_id"], str)
        and bool(prompt_suggestion["suggestion_id"].strip())
        and isinstance(prompt_suggestion["edited"], bool)
    )
    if (
        _condition2
    ):
        extra["prompt_suggestion"] = dict(prompt_suggestion)
    raw_media_items = params.get("media_items")
    if isinstance(raw_media_items, list):
        media_items: list[dict[str, Any]] = []
        for raw_item in raw_media_items:
            item = _history_media_record(raw_item)
            if item is not None:
                media_items.append(item)
        if media_items:
            extra["media_items"] = {
                "items": media_items,
                "scope": "current_turn",
            }

    raw_files = params.get("files")
    if isinstance(raw_files, dict):
        files: dict[str, Any] = {}
        uploaded_images = raw_files.get("uploaded_images")
        if isinstance(uploaded_images, list):
            image_items: list[dict[str, Any]] = []
            for raw_item in uploaded_images:
                item = _history_media_record(raw_item, default_type="image")
                if item is not None:
                    image_items.append(item)
            if image_items:
                files["uploaded_images"] = {
                    "items": image_items,
                    "scope": "current_turn",
                }
        if files:
            extra["files"] = files

    raw_skills = params.get("skills")
    if isinstance(raw_skills, list):
        skills = [s.strip() for s in raw_skills if isinstance(s, str) and s.strip()]
        if skills:
            extra["skills"] = skills

    return _with_heartbeat_history_metadata(extra, params)


def _with_cross_session_history_metadata(
    extra: dict[str, Any] | None,
    params: Any,
) -> dict[str, Any] | None:
    """Persist the public origin marker on cross-Session assistant records."""
    result = dict(extra or {})
    if not isinstance(params, dict):
        return result or None
    raw_cross_session = params.get(SESSION_MESSAGE_INTERNAL_KEY)
    if not isinstance(raw_cross_session, dict):
        return result or None
    cross_session: dict[str, Any] = {}
    for key in (
        "message_id",
        "source_session_id",
        "source_title",
        "chain_id",
        "parent_message_id",
        "hop_count",
        "language",
    ):
        if key in raw_cross_session:
            cross_session[key] = raw_cross_session[key]
    result["message_origin"] = SESSION_MESSAGE_ORIGIN
    result["cross_session"] = cross_session
    message_id = str(cross_session.get("message_id") or "").strip()
    if message_id:
        result["session_message_id"] = message_id
    return result


async def _revoke_template_memory(template: str) -> None:
    from jiuwenswarm.agents.harness.common.memory.team_memory_members import (
        revoke_expert_template_memory,
    )

    try:
        await revoke_expert_template_memory(template)
    except Exception:
        logger.exception("Could not revoke collective memory membership for expert template %s", template)


def _web_agent_template_name(params: Any, channel_id: Any) -> str | None:
    """Return the explicitly selected Agent id for a Web single-Agent turn."""
    if str(channel_id or "").strip().lower() != "web":
        return None
    if not isinstance(params, dict):
        return None
    mode = str(params.get("mode") or "").strip().lower()
    if mode == "auto_harness" or is_team_params(params):
        return None
    value = params.get("agent_template_name")
    if not isinstance(value, str):
        return None
    normalized = value.strip()
    return normalized or None


def _with_web_agent_template_metadata(
    extra: dict[str, Any] | None,
    params: Any,
    channel_id: Any,
    *,
    event_type: str | None,
    payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Attach the selected Agent id without changing non-Web event semantics."""
    result = dict(extra or {})
    if event_type not in {"chat.delta", "chat.final", "chat.reasoning", "chat.tool_call"}:
        return result
    if isinstance(payload, dict) and (
        payload.get("slash_command")
        or payload.get("source") in {"proactive_recommendation", "session_task_summary"}
    ):
        return result
    if isinstance(params, dict) and (
        params.get("slash_command")
        or params.get("source") in {"proactive_recommendation", "session_task_summary"}
    ):
        return result
    for candidate in (payload, params):
        if not isinstance(candidate, dict):
            continue
        automation = candidate.get("automation")
        if isinstance(automation, dict) and automation.get("kind") == "heartbeat":
            return result
    agent_template_name = _web_agent_template_name(params, channel_id)
    if agent_template_name:
        result["agent_template_name"] = agent_template_name
    return result


def _with_web_agent_template_payload(
    payload: dict[str, Any] | None,
    params: Any,
    channel_id: Any,
    *,
    event_type: str | None = None,
) -> dict[str, Any] | None:
    """Copy a Web assistant payload with its request-scoped Agent identity."""
    if not isinstance(payload, dict):
        return payload
    resolved_event_type = event_type or payload.get("event_type")
    if not isinstance(resolved_event_type, str):
        return payload
    metadata = _with_web_agent_template_metadata(
        None,
        params,
        channel_id,
        event_type=resolved_event_type,
        payload=payload,
    )
    agent_template_name = metadata.get("agent_template_name")
    if not agent_template_name:
        return payload
    return {**payload, "agent_template_name": agent_template_name}




def _compact_stats_from_payload(payload: dict[str, Any]) -> dict[str, Any]:
    stats: dict[str, Any] = {}
    for key in ("status", "phase", "processor", "model", "before", "after", "saved", "duration_ms"):
        if key in payload:
            stats[key] = payload.get(key)
    return stats


def _is_successful_compaction_payload(payload: dict[str, Any]) -> bool:
    if payload.get("error"):
        return False
    status = str(payload.get("status") or "").strip().lower()
    return status not in {"error", "failed", "skipped"}


def _append_compact_history_from_payload(
    *,
    payload: dict[str, Any],
    session_id: str,
    request_id: str,
    channel_id: str,
    mode: str,
) -> None:
    summary_text = str(payload.get("compact_summary") or "").strip()
    if not summary_text or not _is_successful_compaction_payload(payload):
        return
    append_compact_history_records(
        session_id=session_id,
        request_id=request_id,
        channel_id=channel_id,
        summary=summary_text,
        timestamp=time.time(),
        trigger="auto",
        stats=_compact_stats_from_payload(payload),
        mode=mode,
    )


def _contains_a2ui_marker(value: Any) -> bool:
    return isinstance(value, str) and should_finalize_a2ui_content(value)


_A2UI_STREAM_PROBE_WINDOW = 512
_A2UI_STREAM_PARTIAL_MARKERS = (
    "<a2ui-json>",
    "```a2ui-json",
    "```a2ui",
    "beginRendering",
    "surfaceUpdate",
    "dataModelUpdate",
    "deleteSurface",
)
_A2UI_STREAM_PROTOCOL_START_RE = re.compile(
    r"(?im)^(?P<marker>[ \t]*(?:[\[{,][ \t]*)*\"?"
    r"(?:beginRendering|surfaceUpdate|dataModelUpdate|deleteSurface)\"?[ \t]*(?::|$))"
)
_A2UI_STREAM_FENCE_START_RE = re.compile(
    r"(?im)^(?P<marker>[ \t]*```(?:a2ui-json|a2ui)[ \t]*(?:\r?\n|$))"
)
_A2UI_PENDING_RENDER_DELTA = "<a2ui-json>\n"


def _make_a2ui_pending_render_chunk(*, request_id: str, channel_id: str) -> AgentResponseChunk:
    return AgentResponseChunk(
        request_id=request_id,
        channel_id=channel_id,
        payload={"event_type": "chat.delta", "content": _A2UI_PENDING_RENDER_DELTA},
        is_complete=False,
    )


def _make_a2ui_final_chunk(
        *,
        request_id: str,
        channel_id: str,
        session_id: str,
        content: str,
) -> AgentResponseChunk:
    return AgentResponseChunk(
        request_id=request_id,
        channel_id=channel_id,
        payload={
            "event_type": "chat.final",
            "session_id": session_id,
            "content": content,
        },
        is_complete=False,
    )


def _should_defer_a2ui_processing_status(
        *,
        suppress_a2ui_stream: bool,
        event_type: str,
        payload: dict[str, Any],
) -> bool:
    return (
        suppress_a2ui_stream
        and event_type == "chat.processing_status"
        and payload.get("is_processing") is False
    )


def _normalize_nested_stream_chunk(
        chunk: AgentResponseChunk,
) -> AgentResponseChunk | None:
    """Keep the facade stream open until its post-processing has finished."""
    if not chunk.is_complete:
        return chunk
    payload = chunk.payload
    if payload is None:
        return None
    if (
        isinstance(payload, dict)
        and payload.get("is_complete") is True
        and set(payload) == {"is_complete"}
    ):
        return None
    return replace(chunk, is_complete=False)


def _extend_a2ui_stream_probe(previous: str, content: str) -> str:
    probe = f"{previous}{content}"
    if len(probe) <= _A2UI_STREAM_PROBE_WINDOW:
        return probe
    return probe[-_A2UI_STREAM_PROBE_WINDOW:]


def _matches_partial_a2ui_token(candidate: str) -> bool:
    match = re.match(r"(?:```|<)?[A-Za-z][A-Za-z0-9_-]*>?", candidate)
    if match is None:
        return False
    token = match.group(0)
    if token.startswith("```"):
        if len(token) < 5:
            return False
    elif len(token) < 2:
        return False
    rest = candidate[len(token):].strip()
    if rest and not any(marker.startswith(token + rest) for marker in _A2UI_STREAM_PARTIAL_MARKERS):
        return False
    return any(marker.startswith(token) and token != marker for marker in _A2UI_STREAM_PARTIAL_MARKERS)


def _looks_like_partial_a2ui_marker(value: Any) -> bool:
    if not isinstance(value, str) or not value:
        return False
    tail = value[-_A2UI_STREAM_PROBE_WINDOW:]
    if _A2UI_STREAM_FENCE_START_RE.search(tail) is not None:
        return True
    recent_lines = tail.splitlines()[-3:] or [tail]
    for line in recent_lines:
        candidate = line.strip().lstrip("[{,").strip().lstrip('"')
        if _matches_partial_a2ui_token(candidate):
            return True
    return False


def _stream_probe_has_a2ui_marker(value: Any) -> bool:
    return _contains_a2ui_marker(value) or _looks_like_partial_a2ui_marker(value)


def _should_probe_a2ui_stream(*, is_team_mode: bool) -> bool:
    """Use request-wide buffering only for streams with a finite boundary."""
    return not is_team_mode


def _recent_line_offsets(value: str) -> list[tuple[int, str]]:
    if not value:
        return []
    lines = value.splitlines(keepends=True)
    start = 0
    offsets: list[tuple[int, str]] = []
    for line in lines:
        offsets.append((start, line))
        start += len(line)
    if value.endswith("\n"):
        offsets.append((len(value), ""))
    return offsets[-3:] or [(0, value)]


def _a2ui_marker_start(value: Any) -> int | None:
    if not isinstance(value, str) or not value:
        return None

    tag_index = value.find("<a2ui-json")
    fence_match = _A2UI_STREAM_FENCE_START_RE.search(value)
    fence_index = fence_match.start("marker") if fence_match is not None else -1
    protocol_match = _A2UI_STREAM_PROTOCOL_START_RE.search(value)
    protocol_index = protocol_match.start("marker") if protocol_match is not None else -1
    indexes = [index for index in (tag_index, fence_index, protocol_index) if index >= 0]
    if indexes:
        return min(indexes)

    for line_start, line in _recent_line_offsets(value):
        stripped_line = line.strip()
        if not stripped_line:
            continue
        leading = len(line) - len(line.lstrip())
        candidate = stripped_line.lstrip("[{,").strip().lstrip('"')
        if _matches_partial_a2ui_token(candidate):
            return line_start + leading
    return None


def _split_a2ui_stream_content(previous_probe: str, content: str) -> tuple[str, str] | None:
    combined = f"{previous_probe}{content}"
    marker_start = _a2ui_marker_start(combined)
    if marker_start is None:
        return None
    content_start = len(combined) - len(content)
    if marker_start <= content_start:
        return "", content
    split_index = marker_start - content_start
    return content[:split_index], content[split_index:]


load_dotenv_runtime(dotenv_path=get_env_file(), override=True)
apply_free_search_runtime_defaults()


def _trigger_auto_memory_extraction(
    adapter: Any,
    request: AgentRequest,
    session_id: str,
    is_stream: bool = False,
) -> None:
    """Trigger auto memory extraction after conversation ends.

    Extracted helper to avoid code duplication between process_message and process_message_stream.

    Args:
        adapter: The AgentAdapter instance (e.g., JiuwenSwarmCodeAdapter).
        request: The agent request containing project_dir.
        session_id: The session ID for context retrieval.
        is_stream: Whether this is from stream mode (for logging).
    """
    project_dir = request.params.get("project_dir") if isinstance(request.params, dict) else None

    if not project_dir:
        return

    messages = None

    # Directly read messages from session history file
    try:
        from jiuwenswarm.server.runtime.session.session_history import (
            read_session_history_records,
        )
        history_records = read_session_history_records(session_id)

        # Convert history records to message format for memory extraction
        # Each history record has: role, content, timestamp, etc.
        messages = []
        for record in history_records:
            role = record.get("role", "unknown")
            content = record.get("content", "")
            # Skip empty content
            if not content or not isinstance(content, str):
                continue
            # Create message dict in standard format
            messages.append({"role": role, "content": content})
    except Exception as e:
        logger.warning("[auto_memory] Failed to read session history: %s", e, exc_info=True)
        messages = None

    # If we successfully got messages, proceed with auto memory extraction
    if messages is None or len(messages) == 0:
        return

    # Chat requests run on a session-scoped child adapter.  The root adapter
    # deliberately has no ``_instance``, while auto-memory needs the live
    # session adapter for its model, tools, and rails.
    # Launch auto memory extraction task
    try:
        parent_agent = adapter
        get_session_adapter = getattr(adapter, "_get_cached_session_adapter", None)
        if callable(get_session_adapter):
            session_adapter = get_session_adapter(session_id)
            if session_adapter is not None:
                parent_agent = session_adapter

        asyncio.create_task(
            _execute_auto_memory_extraction(
                session_id=session_id,
                project_dir=project_dir,
                messages=messages,
                parent_agent=parent_agent,  # Pass live adapter for cache sharing
            )
        )
        mode = request.params.get("mode", "unknown") if isinstance(request.params, dict) else "unknown"
        logger.info("[auto_memory] Extraction task launched successfully for mode=%s", mode)
    except Exception as e:
        logger.error("[auto_memory] Failed to launch extraction task: %s", e, exc_info=True)


logger = logging.getLogger(__name__)


# SkillDev 请求方法集合（统一委托给 SkillDevService）
_SKILL_COMMAND_REGEX = re.compile(
    r"^/skills use\s+(?P<skill_names>[^,]+)\s*,\s*(?P<query>.*)$"
)

# /statusline prompt-type 模式：
# 用户输入 "/statusline <描述>" → 让父代理调用内置 statusline-setup 子代理
# 排除已知子命令（set, padding, clear, help, json）——这些由 TUI 前端本地处理，
# 但如果消息经过 Gateway 传到 AgentServer，后端也需要区分。
_STATUSLINE_KNOWN_SUBCOMMANDS = {"set", "padding", "clear", "help", "json", "get"}
_STATUSLINE_PROMPT_REGEX = re.compile(
    r"^/statusline\s+(?P<description>.+)$"
)

# Backward-compatible alias for tests and callers that imported the old name.
# The text is now the dedicated subagent's system prompt, not a suffix appended
# to every parent-agent user turn.
_STATUSLINE_SETUP_PROMPT = STATUSLINE_SETUP_SYSTEM_PROMPT

# Private marker used by the async canonical builder before prompt.context has
# completed. It must never cross the adapter boundary.
_DEFERRED_PROMPT = object()


def _handle_skills_use_slash_command(query: str) -> Tuple[list, str]:
    """Handle the /skills use slash command"""
    stripped = query.strip()
    if not stripped.startswith("/skills use"):
        return [], query

    skill_list = []
    matches = _SKILL_COMMAND_REGEX.match(stripped)
    if matches:
        skill_list.append(matches.group("skill_names")) # Currently only extracts one skill
        new_query = matches.group("query")
        return skill_list, new_query
    else:
        logger.warning(f"Couldn't parse command: {stripped}")
        return [], query


def _handle_statusline_prompt_command(query: str) -> Tuple[str, str]:
    """处理 /statusline <prompt>

    不调用 /skills 命令。返回一条让父代理通过 ``task_tool`` 调用内置
    ``statusline-setup`` 子代理的调度指令。

    Args:
        query: 用户原始输入（含 "/statusline" 前缀）

    Returns:
        (dispatch_prompt, description) — 子代理调度指令和提取的描述
        如果不是 /statusline prompt 模式，返回 ("", query)
    """
    stripped = query.strip()
    if not stripped.startswith("/statusline"):
        return "", query

    match = _STATUSLINE_PROMPT_REGEX.match(stripped)
    if match:
        description = match.group("description").strip()
        # 排除已知子命令——它们由 TUI 前端本地处理，不应被当作 prompt
        first_word = description.split()[0] if description else ""
        if first_word in _STATUSLINE_KNOWN_SUBCOMMANDS:
            return "", query
        if description:
            # 把用户的描述转化为让 Agent 自动配置状态栏的 prompt
            return build_statusline_setup_dispatch(description), description

    # /statusline 无参数 → 不是 prompt 模式（TUI 应已拦截处理 help）
    return "", query


def build_user_prompt(content: str | dict, files: dict, channel: str, language: str, *,
    trusted_dirs: list[str] | None = None, metadata: dict[str, Any] | None = None,
    skills: list[str] | None = None,
    origin_kind: str = HOST_USER_ORIGIN_INTERNAL) -> str:
    """Build the user prompt for an agent.

    Thin wrapper over :meth:`UserTurn.render` — the single renderer shared by
    single-agent and team runs. Kept for callers that hold loose arguments
    rather than a ``UserTurn``.

    Args:
        content: The user's message text, or an A2UI client-event dict.
        files: ``chat.send`` files mapping carrying uploaded attachments.
        channel: Originating channel id.
        language: Preferred response language.
        trusted_dirs: Directories the client declared as trusted.
        metadata: Request metadata (sender / chat_type / interaction context).
        skills: 显式传入的 skill 名列表（来自 params.skills，前端从 content 提取）。
            若提供，直接作为 skills_to_use，且 **不再对 content 做 /skills use 剥离**
            （content 原样保留，如 "帮我用 /doc写文档"）。
            若为 None，回退到从 content 文本解析 /skills use（兼容 IM/CLI 老路径），
            同样不剥离 content，仅提取 skill 名。

    Returns:
        The rendered prompt.
    """
    return UserTurn(
        text=content,
        channel=channel,
        language=language,
        files=files or {},
        trusted_dirs=trusted_dirs,
        skills=skills,
        metadata=metadata,
        origin_kind=origin_kind,
    ).render()


def _validate_application_channel(request: AgentRequest) -> None:
    from jiuwenswarm.runtime.client_tools import validate_application_request
    from jiuwenswarm.server.runtime.session.session_metadata import get_session_metadata

    if request.session_id:
        metadata = get_session_metadata(request.session_id, enable_writeback=False)
        validate_application_request(request, metadata)


def _session_approval_feedback(message_id: str, **params: Any) -> str:
    """Plan-approval feedback follows the locked session language, then preference."""
    from jiuwenswarm.common.i18n import resolved_runtime_language, t

    return t(message_id, language=resolved_runtime_language(), **params)


_team_goal_restore_locks: WeakValueDictionary[tuple[int, str], asyncio.Lock] = WeakValueDictionary()


async def _process_team_goal_control(
    request: AgentRequest,
    session_id: str,
    action: str,
    params: dict[str, Any],
) -> AgentResponse:
    """Read the saved Team Goal or grant attempts on the original Leader."""
    from openjiuwen.harness.goal.schema import GoalOperationError

    from jiuwenswarm.agents.harness.team import get_team_manager
    from jiuwenswarm.runtime.context import get_current_runtime
    from jiuwenswarm.server.runtime.agent_adapter.team_helpers import _team_storage_context, recover_team_for_goal
    from jiuwenswarm.server.runtime.session.session_metadata import get_session_metadata

    team_manager = get_team_manager(request.channel_id)

    def live_goal_manager() -> Any:
        leader = team_manager.get_team_agent(session_id)
        return getattr(getattr(leader, "harness", None), "goal_manager", None)

    def running_goal_manager() -> Any:
        manager = live_goal_manager()
        stream = team_manager.get_stream_task(session_id)
        if manager is None or stream is None or stream.done():
            return None
        return manager if team_manager.is_runtime_active(session_id) else None

    async def read_checkpoint() -> tuple[str, dict[str, Any] | None]:
        metadata = await asyncio.to_thread(get_session_metadata, session_id, cache_bust=True, enable_writeback=False)
        team_name = str(metadata.get("team_name") or "").strip()
        if not team_name:
            return team_name, None
        async with _team_storage_context():
            return team_name, await read_persisted_leader_goal(session_id, team_name)

    def runtime_unavailable() -> GoalOperationError:
        return GoalOperationError(
            operation=action, code="team_runtime_unavailable", message="The Team runtime could not be restored",
        )

    try:
        try:
            from openjiuwen.agent_teams import read_persisted_leader_goal
        except ImportError as exc:
            logger.warning("[Goal] Installed Core does not support Team Goal lookup and extension: %s", exc)
            raise runtime_unavailable() from exc
        if action == "get":
            manager = live_goal_manager()
            if manager is None:
                _, goal = await read_checkpoint()
            else:
                record = await manager.get()
                goal = manager.snapshot(record) if record is not None else None
        else:
            goal_id = params.get("goal_id")
            revision = params.get("expected_revision")
            attempts = params.get("additional_attempts")
            if not isinstance(goal_id, str) or not goal_id or type(revision) is not int:
                raise GoalOperationError(operation=action, code="stale_goal", message="Missing goal identity")
            if type(attempts) is not int or attempts < 1:
                raise GoalOperationError(
                    operation=action, code="invalid_attempts", message="Invalid number of additional attempts",
                )
            manager = running_goal_manager()
            if manager is None:
                restore_lock = _team_goal_restore_locks.setdefault((id(team_manager), session_id), asyncio.Lock())
                async with restore_lock:
                    manager = running_goal_manager()
                    if manager is None:
                        team_name, saved = await read_checkpoint()
                        if saved is None:
                            raise runtime_unavailable()
                        same_goal = saved.get("goal_id") == goal_id and saved.get("revision") == revision
                        exhausted = (
                            saved.get("last_stop_reason") == "attempt_limit_exhausted"
                            and saved.get("status") == "blocked"
                        )
                        if not same_goal or not exhausted:
                            raise GoalOperationError(
                                operation=action, code="stale_goal", message="The saved Goal has changed",
                            )
                        runtime = get_current_runtime()
                        if runtime is None:
                            raise runtime_unavailable()
                        try:
                            await asyncio.wait_for(
                                runtime.recover_team_execution(
                                    session_id,
                                    request.channel_id,
                                    request.request_id,
                                    lambda generation, report_activity: recover_team_for_goal(
                                        session_id, team_name, request.channel_id,
                                        generation=generation, report_activity=report_activity,
                                    ),
                                ),
                                timeout=60,
                            )
                        except Exception as exc:
                            logger.warning(
                                "[Goal] Team recovery for grant failed: session_id=%s", session_id, exc_info=True,
                            )
                            raise runtime_unavailable() from exc
                        manager = running_goal_manager()
                        if manager is None:
                            raise runtime_unavailable()
            record = await manager.extend_attempts_and_resume(
                goal_id=goal_id,
                expected_revision=revision,
                additional_attempts=attempts,
            )
            goal = manager.snapshot(record)
        if goal is not None:
            goal = {**goal, "scope": "team"}
        payload = {"action": action, "goal": goal, "record": goal}
        ok = True
    except GoalOperationError as exc:
        payload = {"action": action, "error": str(exc), "code": exc.code, "detail_key": f"goal.extendError.{exc.code}"}
        ok = False
    return AgentResponse(
        request_id=request.request_id,
        channel_id=request.channel_id,
        ok=ok,
        payload=payload,
        metadata=request.metadata,
    )


class JiuWenSwarm:
    """JiuWenSwarm 统一门面.

    提供：
    - SDK 工厂路由
    - 统一对外 API（create_instance, reload_agent_config, process_message, process_message_stream）
    - 公共编排（session 队列、Skills 路由、heartbeat、流式包装）
    """

    # Keep a small bounded hand-off buffer between the agent producer and the
    # WebSocket consumer.  An unbounded queue lets a fast Team runtime retain
    # every pending AgentResponseChunk while a slow client is sending earlier
    # chunks, which raises the process RSS across short-lived TUI sessions.
    STREAM_QUEUE_MAXSIZE = 64

    async def configure_process_cli_run(
        self, *, max_turns: int | None, host_tools: tuple[Any, ...]
    ) -> None:
        """Apply a transient machine invocation to the ready single-Agent adapter."""
        adapter = self._ensure_adapter()
        configure = getattr(adapter, "configure_process_cli_run", None)
        if not callable(configure):
            raise ValueError("process CLI run options require a single-Agent adapter")
        await configure(max_turns=max_turns, host_tools=host_tools)

    def __init__(self) -> None:
        self._adapter: AgentAdapter | None = None
        self._hook_services = None
        self._control_input_executions: set[Any] = set()
        # PersonalContext Rail follows the Host runtime switch.  Keep the
        # latest snapshot on the facade so a lazily-created adapter inherits
        # the current state before its first rail synchronization.
        self._personal_context_runtime_enabled: bool = False
        self._sdk_name: str | None = None
        self._skill_manager = SkillManager(workspace_dir=str(get_agent_workspace_dir()))
        self._management_requests = None
        self._connector_source_manager = self._build_connector_source_manager()
        self._session_manager = SessionManager()
        self._heartbeat_service: Any | None = None
        self._permissions_changed_notifier: Callable[[], None] | None = None
        self._permissions_external_input_context_builder: Callable[..., Any] | None = None
        # Full snapshots belong to SkillNet. Personal Web Code roots retain
        # only the routing fields shared by skill and plugin rebuilds.
        self._runtime_agent_create_snapshot: tuple[
            dict[str, Any] | None,
            str,
            str | None,
            dict[str, Any] | None,
        ] | None = None

    def set_hook_services(self, services) -> None:
        """Bind execution hooks supplied by the Host composition root."""
        self._hook_services = services
        adapter = getattr(self, "_adapter", None)
        setter = getattr(adapter, "set_hook_services", None)
        if callable(setter):
            setter(services)

    def _get_hook_services(self):
        services = getattr(self, "_hook_services", None)
        if services is None:
            from jiuwenswarm.server.runtime.agent_adapter.adapter_hooks import (
                ExtensionAdapterHookServices,
            )

            services = self._hook_services = ExtensionAdapterHookServices()
        return services

    def _get_management_requests(self):
        provider = getattr(self, "_management_requests", None)
        if provider is None:
            from jiuwenswarm.server.runtime.agent_adapter.management_requests import (
                ManagementRequests,
            )

            provider = ManagementRequests(self)
            self._management_requests = provider
        return provider

    @property
    def _session_asset_manager(self):
        return self._get_management_requests().session_asset_manager

    @_session_asset_manager.setter
    def _session_asset_manager(self, manager):
        # pylint: disable-next=protected-access
        self._get_management_requests()._session_asset_manager = manager

    @property
    def _skilldev_service(self):
        provider = getattr(self, "_management_requests", None)
        # pylint: disable-next=protected-access
        return provider._skilldev_service if provider is not None else None

    @_skilldev_service.setter
    def _skilldev_service(self, service):
        # pylint: disable-next=protected-access
        self._get_management_requests()._skilldev_service = service

    @staticmethod
    def _build_connector_source_manager():
        """Create facade-owned ConnectorSourceManager (enterprise registers defaults)."""
        from jiuwenswarm.server.runtime.connector import ConnectorSourceManager

        manager = ConnectorSourceManager()
        if is_enterprise():
            manager.register_default_sources()
        return manager

    def _ensure_connector_source_manager(self):
        """Return the facade ConnectorSourceManager, creating it if needed."""
        if self._connector_source_manager is None:
            self._connector_source_manager = self._build_connector_source_manager()
        return self._connector_source_manager

    def set_heartbeat_service(self, service: Any | None) -> None:
        """Inject the AgentServer-owned Heartbeat runtime before adapter creation."""
        self._heartbeat_service = service
        # Team members are assembled declaratively outside the single-agent
        # adapter. Publish the same process-owned service to their build context;
        # this is dependency injection only, never scheduler ownership.
        from jiuwenswarm.common.heartbeat_service import set_heartbeat_job_service

        set_heartbeat_job_service(service)
        if self._adapter is not None and hasattr(self._adapter, "set_heartbeat_service"):
            self._adapter.set_heartbeat_service(service)

    @staticmethod
    def _prepare_skill_library() -> None:
        """Explicit compatibility entry for Team Skill storage preparation.

        Ordinary facade construction only uses the single-Agent library. Team
        assembly and visibility RPCs prepare their own storage before reading it.
        """
        from jiuwenswarm.agents.harness.team.bootstrap import prepare_team_storage

        prepare_team_storage()

    def _get_skilldev_service(self):
        """Delegate to the optional management provider."""
        # pylint: disable-next=protected-access
        return self._get_management_requests()._get_skilldev_service()

    def _ensure_adapter(
        self,
        *,
        mode: str = "agent",
        sub_mode: str | None = None,
    ) -> AgentAdapter:
        """确保 adapter 已初始化，如果未初始化则根据环境变量和 mode 创建."""
        if self._adapter is None:
            self._sdk_name = resolve_sdk_choice()
            if mode == "ptc":
                self._adapter = create_adapter(self._sdk_name, mode=mode, sub_mode=sub_mode)
            else:
                self._adapter = create_adapter(self._sdk_name, mode=mode)
            hook_setter = getattr(self._adapter, "set_hook_services", None)
            if callable(hook_setter):
                hook_setter(self._get_hook_services())
            if hasattr(self._adapter, "set_skill_manager"):
                self._adapter.set_skill_manager(self._skill_manager)
            if hasattr(self._adapter, "set_connector_source_manager"):
                self._adapter.set_connector_source_manager(
                    self._ensure_connector_source_manager()
                )
            if hasattr(self._adapter, "set_heartbeat_service"):
                self._adapter.set_heartbeat_service(self._heartbeat_service)
            setter = getattr(
                self._adapter, "set_personal_context_runtime_enabled", None
            )
            if callable(setter):
                setter(self._personal_context_runtime_enabled)
            if hasattr(self._adapter, "set_permissions_changed_notifier"):
                self._adapter.set_permissions_changed_notifier(
                    self._permissions_changed_notifier
                )
            if hasattr(self._adapter, "set_permissions_external_input_context_builder"):
                self._adapter.set_permissions_external_input_context_builder(
                    self._permissions_external_input_context_builder
                )
            self._skill_manager.set_skillnet_install_complete_hook(
                self._on_skillnet_install_complete
            )
            logger.info("[JiuWenSwarm] Initialized adapter: sdk=%s, mode=%s", self._sdk_name, mode)
        return self._adapter

    def managed_session_ids(self) -> set[str]:
        """Session ids the owned adapter currently hosts.

        Consulted by the tenant-pool keepalive scan (B_20261221_2120, defect
        B) against the live-run session set: a manager hosting a waiting
        swarmflow run must not age out of the LRU while the run is alive.
        Adapters without session hosting return an empty set.
        """
        getter = getattr(self._adapter, "managed_session_ids", None)
        return set(getter()) if callable(getter) else set()

    @staticmethod
    def _begin_enterprise_a2ui(adapter: Any):
        """企业版本轮开始时挂上当前 Agent 的 A2UI 快照。个人版返回 None。"""
        from jiuwenswarm.server.runtime.a2ui.integration import begin_enterprise_a2ui

        return begin_enterprise_a2ui(adapter)

    @staticmethod
    def _refresh_enterprise_a2ui(adapter: Any) -> None:
        """企业版本轮中途就地更新同一份快照。个人版不改读源。"""
        from jiuwenswarm.server.runtime.a2ui.integration import refresh_enterprise_a2ui

        refresh_enterprise_a2ui(adapter)

    def set_personal_context_runtime_enabled(self, enabled: bool) -> None:
        """Store and forward the PersonalContext Host runtime switch."""

        self._personal_context_runtime_enabled = bool(enabled)
        adapter = self._adapter
        setter = (
            getattr(adapter, "set_personal_context_runtime_enabled", None)
            if adapter is not None
            else None
        )
        if callable(setter):
            setter(self._personal_context_runtime_enabled)

    async def refresh_personal_context_rail(self) -> None:
        """Refresh the PersonalContext Rail without creating an Agent."""

        adapter = self._adapter
        refresher = (
            getattr(adapter, "refresh_personal_context_rail", None)
            if adapter is not None
            else None
        )
        if callable(refresher):
            await refresher()

    def set_permissions_changed_notifier(
        self,
        notifier: Callable[[], None] | None,
    ) -> None:
        """Inject the host composition callback for persisted permission changes."""
        self._permissions_changed_notifier = notifier
        if self._adapter is not None and hasattr(
            self._adapter, "set_permissions_changed_notifier"
        ):
            self._adapter.set_permissions_changed_notifier(notifier)

    def set_permissions_external_input_context_builder(
        self,
        builder: Callable[..., Any] | None,
    ) -> None:
        """Inject the Host external-input permission publication context."""
        self._permissions_external_input_context_builder = builder
        if self._adapter is not None and hasattr(
            self._adapter, "set_permissions_external_input_context_builder"
        ):
            self._adapter.set_permissions_external_input_context_builder(builder)

    @staticmethod
    def _adapter_mode_for_request(request: AgentRequest) -> str:
        """选择 Deep / Code adapter。

        Web 请求（显式携带 ``work_mode``）由 ``work_mode`` 决定 profile：
        ``code`` 走 CodeAdapter，``work`` 走 DeepAdapter。TUI 等历史客户端不带
        ``work_mode``，继续按完整 mode 串判定，行为不变。
        """
        params = request.params if isinstance(request.params, dict) else {}
        work_mode = read_request_work_mode(params)
        raw_mode = params.get("mode", "")
        mode = canonicalize_mode_text(raw_mode)
        if is_normal_mode(mode):
            return NORMAL_MODE
        if work_mode is not None and is_web_composable_mode(mode or "agent"):
            return "code" if work_mode == "code" else "agent"
        if is_code_profile_mode(mode) or mode == "code":
            return "code"
        return "agent"

    @staticmethod
    def _adapter_kwargs_for_request(request: AgentRequest) -> dict[str, str | None]:
        """Preserve PTC composition when lazily selecting the SDK adapter.

        PTC's code profile uses the CodeAdapter implementation, but its
        ``mode`` must remain ``ptc`` so the adapter installs ``PTCRail``.  The
        ordinary profile selector intentionally returns ``code`` for code
        profiles, which is correct for non-PTC requests but loses the PTC rail
        when a control or deferred entry point initializes the adapter first.
        """
        params = request.params if isinstance(request.params, dict) else {}
        work_mode = read_request_work_mode(params)
        resolved = resolve_new_canonical_mode(params.get("mode", ""))
        if resolved is not None and resolved[0] == "ptc":
            requested_sub_mode = str(work_mode or "").strip().lower()
            if requested_sub_mode not in {"work", "code", "code.plan"}:
                requested_sub_mode = resolved[1]
            return {"mode": "ptc", "sub_mode": requested_sub_mode}
        return {"mode": JiuWenSwarm._adapter_mode_for_request(request)}

    @staticmethod
    def _adapter_kwargs_for_mode(mode: str) -> dict[str, str | None]:
        """Keep canonical PTC modes intact for non-request initialization paths."""
        resolved = resolve_new_canonical_mode(mode)
        if resolved is not None and resolved[0] == "ptc":
            return {"mode": "ptc", "sub_mode": resolved[1]}
        if is_normal_mode(mode):
            return {"mode": NORMAL_MODE}
        return {"mode": "code" if str(mode or "").startswith("code") else "agent"}

    async def create_instance(
        self,
        config: dict[str, Any] | None = None,
        *,
        mode: str = "agent",
        sub_mode: str = None,
        agent_definition: dict[str, Any] | None = None,
    ) -> None:
        """初始化 Agent 实例.

        Args:
            config: 可选配置，透传给底层 adapter.
            mode: 实例化模式，"claw"（默认）或 "code"，透传给底层 adapter.
            sub_mode: 子模式
        """
        if mode == "ptc":
            adapter = self._ensure_adapter(mode=mode, sub_mode=sub_mode)
        else:
            adapter = self._ensure_adapter(mode=mode)
        runtime_agent_snapshot = None
        if agent_definition is not None or is_normal_mode(mode):
            runtime_agent_snapshot = (deepcopy(config), mode, sub_mode, deepcopy(agent_definition))
        elif mode == "code" and sub_mode in (None, "", "normal", "plan"):
            routing = self._web_code_rebuild_config(config)
            if routing is not None:
                runtime_agent_snapshot = (routing, mode, sub_mode, None)
        create_kwargs: dict[str, Any] = {"mode": mode, "sub_mode": sub_mode}
        if agent_definition is not None:
            create_kwargs["agent_definition"] = dict(agent_definition)
        await adapter.create_instance(config, **create_kwargs)
        self._runtime_agent_create_snapshot = runtime_agent_snapshot
        logger.info(
            "[JiuWenSwarm] Agent instance created: sdk=%s, mode=%s, sub_mode=%s",
            self._sdk_name, mode, sub_mode,
        )

        sm = self._session_manager
        if hasattr(adapter, "try_start_dreaming"):
            asyncio.create_task(adapter.try_start_dreaming(
                busy_checker=lambda: sm.has_active_tasks(),))

    def _web_code_rebuild_config(self, config: dict[str, Any] | None) -> dict[str, str] | None:
        """Keep only the routing fields needed to rebuild a personal Web Code root."""
        if self._sdk_name != "harness" or is_enterprise():
            return None

        config = config or {}
        channel = config.get("channel_id")
        channel = str(channel).strip() if channel is not None else ""
        if not channel:
            # A partial creation may inherit the channel, never the project.
            previous = getattr(self, "_runtime_agent_create_snapshot", None)
            if not previous or previous[1] != "code" or previous[3] is not None:
                return None
            channel = (previous[0] or {}).get("channel_id")
        if channel != "web":
            return None

        # AgentManager's cache key folds case and cannot recover the original path.
        routing = {"channel_id": channel}
        project_dir = config.get("project_dir")
        if isinstance(project_dir, str) and Path(project_dir).is_absolute():
            routing["project_dir"] = project_dir
        return routing

    async def _rebuild_root_after_change(self, *, skillnet_complete: bool = False) -> None:
        """Rebuild this root without replaying session settings or refreshing other roots."""
        snapshot = getattr(self, "_runtime_agent_create_snapshot", None)
        if snapshot is not None:
            config, mode, sub_mode, definition = snapshot
            if skillnet_complete or (mode == "code" and definition is None):
                await self.create_instance(
                    deepcopy(config), mode=mode, sub_mode=sub_mode, agent_definition=deepcopy(definition),
                )
                return
        await self.create_instance()

    async def _on_skillnet_install_complete(self) -> None:
        """Reload the agent and refresh live team skill rails after async install."""
        await self._rebuild_root_after_change(skillnet_complete=True)
        await self._reload_team_skill_rails()

    @staticmethod
    async def _reload_team_skill_rails(session_id: str | None = None) -> None:
        """Re-scan the shared Skill library for live team members.

        Replaces the old shared-link refresh: teams no longer own a mirrored
        ``skills/`` directory, so nothing has to be re-linked. What still needs
        a nudge is each running member's in-memory Skill rail, which otherwise
        keeps serving the library listing from before the change.

        Args:
            session_id: Restrict the reload to one session; None reloads all.
        """
        try:
            from jiuwenswarm.agents.harness.team import (
                reload_team_skill_views_across_managers,
            )

            await reload_team_skill_views_across_managers(session_id)
        except Exception as exc:
            logger.warning("[JiuWenSwarm] team skill view reload failed: %s", exc)

    async def _refresh_skill_rails_after_change(self) -> None:
        """轻量刷新 skill rail，避免 uninstall 后全量重建 agent 实例.

        SkillUseRail 通过 reload_skills() 重新扫描 skills_dir 并清除已删除的 skill 缓存，
        无需重建整个 agent（省去 _get_tool_cards + _build_agent_rails + create_deep_agent 开销）。
        """
        adapter = self._adapter
        if adapter is None:
            return
        if hasattr(adapter, "refresh_skill_rails"):
            await adapter.refresh_skill_rails()

    async def reload_agent_config(
            self,
            config_base: dict[str, Any] | None = None,
            env_overrides: dict[str, Any] | None = None,
            target_session_id: str | None = None,
            reload_scopes: set[str] | None = None,
    ) -> None:
        """从配置重新加载.

        Args:
            config_base: 可选的完整配置快照；传入时优先使用它而不是读取本地 config.yaml。
            env_overrides: 可选的环境变量增量；仅覆盖请求中出现的 key。
            target_session_id: 可选的目标 session id；传入时限制 session adapter 级联热更新范围。
            reload_scopes: 可选的精确配置作用域，用于定向热更新。
        """
        adapter = self._ensure_adapter()
        if hasattr(adapter, "try_stop_dreaming"):
            await adapter.try_stop_dreaming()
        await adapter.reload_agent_config(
            config_base,
            env_overrides,
            target_session_id=target_session_id,
            reload_scopes=reload_scopes,
        )
        logger.info("[JiuWenSwarm] Agent config reloaded: sdk=%s", self._sdk_name)
        if hasattr(adapter, "try_start_dreaming"):
            sm = self._session_manager
            asyncio.create_task(adapter.try_start_dreaming(
                busy_checker=lambda: sm.has_active_tasks(),))

    def has_smart_permission_lifecycle(self, config: dict[str, Any]) -> bool:
        checker = getattr(self._adapter, "has_smart_permission_lifecycle", None)
        return bool(callable(checker) and checker(config))

    async def reload_permissions_config(self, config: dict[str, Any], *, include_legacy: bool) -> None:
        if self.has_smart_permission_lifecycle(config):
            await self._adapter.notify_permissions_changed(config, include_legacy=include_legacy)
        elif include_legacy:
            await self.reload_agent_config(config_base=config, env_overrides={})

    async def prepare_kernel(self, *, mode: str, config_base: dict[str, Any] | None = None) -> Any:
        from jiuwenswarm.server.worker.profile_prewarm import prewarm_checkpoint

        await prewarm_checkpoint()
        adapter = self._ensure_adapter(**self._adapter_kwargs_for_mode(mode))
        await prewarm_checkpoint()
        prepare = getattr(adapter, "prepare_kernel", None)
        if callable(prepare):
            if config_base is None:
                return await prepare()
            else:
                return await prepare(config_base=config_base)

    async def prepare_session(
        self,
        *,
        session_id: str,
        channel_id: str,
        mode: str,
        project_dir: str | None = None,
        speculative_prewarm: bool = False,
    ) -> None:
        """Initialize and start the session-owned DeepAgent without sending input."""
        adapter = self._ensure_adapter(**self._adapter_kwargs_for_mode(mode))
        prepare = getattr(adapter, "prepare_session", None)
        if not callable(prepare):
            raise RuntimeError("active adapter does not support session prewarming")
        await prepare(
            session_id=session_id,
            channel_id=channel_id,
            mode=mode,
            project_dir=project_dir,
            **({"speculative_prewarm": True} if speculative_prewarm else {}),
        )

    def build_inputs(self, request: AgentRequest) -> Tuple[dict[str, Any], str, UserTurn]:
        """Build inputs for legacy synchronous callers.

        Production AgentServer paths use :meth:`build_inputs_async` so the
        prompt.context event completes before the user turn is rendered.
        """
        return self._build_inputs(request)

    async def build_inputs_async(
        self,
        request: AgentRequest,
    ) -> Tuple[dict[str, Any], str, UserTurn]:
        """Build inputs through the event-aware asynchronous canonical path."""
        return await self._build_inputs_async(request)

    async def _build_inputs_async(
        self,
        request: AgentRequest,
    ) -> Tuple[dict[str, Any], str, UserTurn]:
        """Build inputs after preparing the turn's prompt.context collection."""
        try:
            inputs, memory_mode, turn = self._build_inputs(request, render_prompt=False)
        except TypeError as exc:
            # Keep test doubles and downstream subclasses that still expose the
            # pre-event one-argument override working; they already return a
            # rendered query and cannot participate in deferred preparation.
            if "render_prompt" not in str(exc):
                raise
            inputs, memory_mode, turn = self._build_inputs(request)
        if inputs.get("query") is _DEFERRED_PROMPT or (
            is_normal_mode((request.params or {}).get("mode")) and not is_eval_mode()
        ):
            raw_cwd = inputs.get("cwd")
            cwd = raw_cwd if isinstance(raw_cwd, str) else None
            turn = await prepare_prompt_context(turn, request, cwd=cwd)
            if is_normal_mode((request.params or {}).get("mode")):
                inputs["query"] = turn.text
                inputs[TEAM_USER_TURN_KEY] = turn
            else:
                inputs["query"] = turn.render()
            if isinstance(turn.text, str) and "/statusline" in turn.text:
                logger.info(
                    "[_build_inputs][STATUSLINE] 原始 query=%s, 最终 prompt 长度=%d, "
                    "包含 statusline-setup 调度=%s",
                    turn.text[:200],
                    len(inputs["query"]) if isinstance(inputs["query"], str) else 0,
                    "statusline-setup" in inputs["query"]
                    if isinstance(inputs["query"], str)
                    else False,
                )
        return inputs, memory_mode, turn

    def _build_inputs(
        self,
        request: AgentRequest,
        *,
        render_prompt: bool = True,
    ) -> Tuple[dict[str, Any], str, UserTurn]:
        """构建 adapter 所需的 inputs 字典.

        Returns:
            ``(inputs, memory_mode, turn)`` — ``turn`` is the rendered user turn;
            ``turn.text`` keeps the user's own words for callers that parse them.
        """
        # retry / control-input / management 等路径也会直接进 _build_inputs。
        # 这里按已存会话锁重新决议，不读 memo 里可能过期的回合语言。
        # fallback 用配置偏好（系统回合语义）。
        from jiuwenswarm.enterprise.config.preferred_language import (
            configured_preferred_language,
        )

        single_use = (
            is_single_use_evaluation((request.params or {}).get("mode"))
            and not (request.params or {}).get("team")
        )
        system_language = configured_preferred_language()
        resolved = _resolved_turn(
            request,
            system_language,
            detect=False if is_normal_mode((request.params or {}).get("mode")) else None,
        )
        from openjiuwen.core.session.interaction.interactive_input import (
            InteractiveInput,
        )

        from jiuwenswarm.server.runtime.agent_adapter.request_context import (
            RequestContext,
        )
        from jiuwenswarm.server.runtime.debug_trace.directives import (
            strip_debug_directive,
        )

        config_base = None if single_use else get_config()
        memory_mode = "off" if single_use else get_memory_mode(config_base)
        from jiuwenswarm.runtime.app_role import (
            app_role_instructions,
            validate_app_role_request,
        )
        from jiuwenswarm.server.runtime.session.session_metadata import (
            get_session_metadata,
        )

        session_metadata = (
            get_session_metadata(request.session_id, enable_writeback=False) if request.session_id else {}
        )
        if app_role_instructions(session_metadata) is not None:
            params = request.params if isinstance(request.params, dict) else {}
            query = params.get("query")
            if query is None or query == "":
                query = params.get("content", "")
            if query is None or query == "":
                query = params.get("message", "")
            validate_app_role_request(session_metadata, params)
            turn = UserTurn(
                text=query,
                channel=request.channel_id or "web",
                language=resolved.language,
                envelope_response_language=resolved.envelope,
                files={},
            )
            return {
                "conversation_id": request.session_id, "query": query,
                "enable_memory": False, "supports_user_interaction": False,
            }, "off", turn
        context = RequestContext.from_request(
            request,
            strip_debug=strip_debug_directive,
            turn_language=resolved.language,
        )
        params, query, metadata = context.params, context.query, context.metadata
        starter_context = _starter_interaction_context(params, query)
        if starter_context:
            previous_context = metadata.get("interaction_context")
            metadata["interaction_context"] = (
                f"{previous_context}\n\n{starter_context}" if previous_context else starter_context
            )
        request_channel, channel, language = context.request_channel, context.channel, context.language
        trusted_dirs, skills = context.trusted_dirs, context.skills
        project_dir, cwd = context.project_dir, context.cwd
        snapshot = session_metadata.get("workspace_snapshot") if channel == "web" else None
        if snapshot:
            project_dir = cwd = snapshot["cwd"]
            trusted_dirs = []
        _request_debug = context.request_debug
        if self._is_malformed_team_plan_approval_payload(params):
            raise _TeamPlanApprovalPayloadError(self._team_plan_approval_payload_error_message())
        origin_kind = (
            HOST_USER_ORIGIN_EXTERNAL
            if is_external_user_authored_dispatch(
                params, channel_id=channel, request_method=request.req_method, metadata=request.metadata,
            )
            else HOST_USER_ORIGIN_INTERNAL
        )
        if request.metadata and request.metadata.get("interaction_context"):
            logger.info(
                "[_build_inputs][DEBUG] request.params.query=\n%s",
                query[:2000] if isinstance(query, str) else str(query)[:2000],
            )

        # One turn, one renderer: single-agent and team both deliver
        # ``turn.render()``. The team path additionally keeps ``turn.text`` to
        # parse directives / ``$member`` routing before it renders.
        files = params.get("files") or {}
        if (
            request_channel == "web"
            and not isinstance(params.get(SESSION_MESSAGE_INTERNAL_KEY), dict)
            and isinstance(files, dict)
        ):
            from jiuwenswarm.server.runtime.attachments.video_attachments import (
                video_upload_prompt_files,
            )

            files = video_upload_prompt_files(files, request.session_id)
        turn = UserTurn(
            text=query,
            channel=channel,
            language=language,
            envelope_response_language=resolved.envelope,
            files=files,
            system_language=system_language,
            trusted_dirs=trusted_dirs,
            skills=skills,
            metadata=metadata,
            origin_kind=origin_kind,
        )

        if isinstance(query, InteractiveInput):
            final_query = query
        else:
            answers = params.get("answers", [])
            if answers:
                request_id = params.get("request_id", "")
                source = params.get("source", "")
                interactive_input = self._build_interactive_input_from_answers(
                    request_id,
                    answers,
                    source,
                    interrupt_id=str(params.get("interrupt_id") or ""),
                )
                if interactive_input is not None:
                    final_query = interactive_input
                    turn = turn.with_text(interactive_input)
                elif render_prompt:
                    final_query = turn.render()
                else:
                    final_query = _DEFERRED_PROMPT
            else:
                if render_prompt:
                    final_query = turn.render()
                    # 调试日志：确认 /statusline 是否已改写为内置子代理调度
                    if isinstance(query, str) and "/statusline" in query:
                        logger.info(
                            "[_build_inputs][STATUSLINE] 原始 query=%s, 最终 prompt 长度=%d, "
                            "包含 statusline-setup 调度=%s",
                            query[:200],
                            len(final_query) if isinstance(final_query, str) else 0,
                            "statusline-setup" in final_query if isinstance(final_query, str) else False,
                        )
                else:
                    final_query = _DEFERRED_PROMPT

        inputs: dict[str, Any] = {
            "conversation_id": request.session_id,
            "query": final_query,
            "channel": channel,
            "language": language,
            # Only an explicit false disables interactive tools. Existing
            # clients that omit this capability remain backward compatible.
            "supports_user_interaction": params.get("supports_user_interaction") is not False,
        }
        if _request_debug:
            inputs["_request_debug"] = True
        skip_a2ui = request_channel == "ag-ui" or bool(
            request.metadata and request.metadata.get("skip_a2ui") is True
        )
        if (
            is_eval_mode()
            and isinstance(query, str)
            and not (params.get("team") or is_team_runtime_mode(params.get("mode")))
        ):
            # Unattended text turns do not consume interactive UI prompts.
            skip_a2ui = True
        if skip_a2ui:
            inputs["skip_a2ui"] = True

        # 传递 enable_memory 参数
        enable_memory = request.metadata.get("enable_memory", True) if request.metadata else True
        inputs["enable_memory"] = False if single_use else enable_memory

        # 传递 trusted_dirs 参数（用于 RuntimePromptRail 添加路径限制策略）
        if snapshot:
            inputs["trusted_dirs"] = list(snapshot["workspace_roots"][1:])
        elif trusted_dirs:
            inputs["trusted_dirs"] = trusted_dirs
        if project_dir:
            inputs["project_dir"] = project_dir
        if cwd:
            inputs["cwd"] = cwd

        run = params.get("run")
        if run:
            inputs["run"] = run

        # 处理 cron 字段：将 params.cron 转换为 run 结构
        # scheduler 使用 params.cron 标识定时任务，需要转换为 run.kind="cron"
        # cron 信息放到 RunContext.extra 中
        cron = params.get("cron")
        if cron:
            inputs["run"] = {
                "kind": "cron",
                "context": {"extra": {"cron": cron}},
            }

        # DeepAgent normalizes inputs to a fixed InvokeInputs schema, so loose
        # top-level fields such as ``channel`` do not reach model-call rails.
        # RunContext.extra is the SDK-supported request-scoped extension point
        # and survives every ReAct iteration independently of the Agent mode.
        inputs["run"] = _with_request_runtime_context(
            inputs.get("run"),
            channel=request_channel,
            skip_a2ui=skip_a2ui,
        )
        # Only Host-authenticated provenance may select Agent/tool input. Never
        # trust a client-supplied copy inside the SDK's extensible run context.
        run_extra = inputs["run"]["context"]["extra"]
        from jiuwenswarm.common.schema.chat_params import (
            CHAT_PARAMS_RUN_KEY,
            read_chat_params,
        )

        # Replace even an empty snapshot so reused runs cannot inherit old values.
        run_extra[CHAT_PARAMS_RUN_KEY] = read_chat_params(request)
        # Explicit selectors belong to this turn, not history or a reused run
        # context. Keep the prompt and routing on the same parsing rules, and
        # clear stale nested selections even when this turn selects nothing.
        run_extra["skills"] = turn.resolved_skills
        run_extra.pop("__jiuwenswarm_chat_send_source__", None)
        source = str(params.get("source") or "").strip()
        if source:
            run_extra["__jiuwenswarm_chat_send_source__"] = source
        run_extra.pop(SESSION_MESSAGE_INTERNAL_KEY, None)
        cross_session = metadata.get(SESSION_MESSAGE_INTERNAL_KEY)
        if isinstance(cross_session, dict):
            run_extra[SESSION_MESSAGE_INTERNAL_KEY] = dict(cross_session)

        # Per-request workspace_dir scopes one prompt's cwd to the given
        # directory; threaded into inputs["cwd"] which downstream init_cwd
        # installs onto openjiuwen's CwdState ContextVar. See E2A-protocol.md
        # section 11.6 for the wire contract and precedence rules.
        workspace_dir = params.get("workspace_dir")
        if isinstance(workspace_dir, str) and workspace_dir.strip():
            expanded = Path(workspace_dir).expanduser().resolve()
            try:
                expanded.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                logger.warning(
                    "[JiuWenSwarm] workspace_dir %s mkdir failed (%s); "
                    "request falls back to params.cwd or the global default",
                    workspace_dir, exc,
                )
            else:
                # Scope BOTH cwd and workspace so the agent's tools (which
                # read get_cwd() for relative-path resolution) AND its
                # fs_operation sandbox (which gates absolute-path writes by
                # workspace membership) agree on the per-request root.
                inputs["cwd"] = str(expanded)
                inputs["workspace_dir"] = str(expanded)

        # The turn carries both the user's own words (``turn.text``, needed by
        # the team path for directive / ``$member`` / slash parsing) and the
        # single renderer that produced ``inputs["query"]``.
        if is_normal_mode(params.get("mode")):
            inputs["query"] = turn.text
            inputs["enable_memory"] = False
            inputs[TEAM_USER_TURN_KEY] = turn
            memory_mode = "off"
        return inputs, memory_mode, turn

    def _make_retry_without_a2ui_call(
            self,
            *,
            adapter: AgentAdapter,
            request: AgentRequest,
    ):
        async def retry_without_a2ui_call(query: str) -> str | None:
            if getattr(adapter, "_instance", None) is None:
                return None
            try:
                modified_request = AgentRequest(
                    request_id=request.request_id,
                    channel_id=request.channel_id,
                    session_id=request.session_id,
                    chat_id=request.chat_id,
                    req_method=request.req_method,
                    params={**request.params, "query": query},
                    is_stream=False,
                    timestamp=request.timestamp,
                    metadata={**(request.metadata or {}), "skip_a2ui": True},
                )
                retry_inputs, _, _ = await self._build_inputs_async(modified_request)
                retry_inputs["_invoke_turn_id"] = request.request_id
                result = await adapter.process_message_impl(modified_request, retry_inputs)
                if result.ok and result.payload.get("content"):
                    return str(result.payload["content"])
            except Exception as exc:
                logger.warning(
                    "Retry without A2UI failed: request_id=%s error=%s",
                    request.request_id,
                    exc,
                )
            return None

        return retry_without_a2ui_call

    @staticmethod
    def _team_plan_approval_payload_error_message() -> str:
        return (
            "Malformed team.plan approval answer: expected structured "
            "`confirm_interrupt` payload with `plan_approval_kind`, "
            "`plan_content`, and `plan_language`."
        )

    @classmethod
    def _is_malformed_team_plan_approval_payload(cls, params: dict[str, Any]) -> bool:
        return (
            is_team_plan_mode(params.get("mode"))
            and str(params.get("source") or "").strip() == "confirm_interrupt"
            and isinstance(params.get("answers"), list)
            and bool(params.get("answers"))
            and "plan_approval_kind" in params
            and not cls._is_team_plan_confirm_answer(params)
        )


    @staticmethod
    def build_interactive_input_from_answers(
            request_id: str,
            answers: list[dict],
            source: str = "",
            *,
            interrupt_id: str = "",
    ) -> Any:
        """Build an answer through the shared host interaction wire contract."""
        return JiuWenSwarm._build_interactive_input_from_answers(
            request_id, answers, source, interrupt_id=interrupt_id,
        )

    @staticmethod
    def _build_interactive_input_from_answers(
            request_id: str,
            answers: list[dict],
            source: str = "",
            *,
            interrupt_id: str = "",
    ) -> Any:
        """从用户答案构建 InteractiveInput.

        Args:
            request_id: 工具调用 ID
            answers: 用户答案列表，每个答案对应一个问题
            source: 中断来源，用于区分 PermissionRail 和 AskUserRail
            interrupt_id: 所答中断的 id（chat.ask_user_question 事件携带）。
                没有时按工具调用 ID 回答：升级前挂起的中断、agent-core 分配
                id 之前流出的 ask_user 问题都没有 id，单独发布的旧版 IDE 插件
                也不会带

        Returns:
            InteractiveInput 实例
        """
        from openjiuwen.core.session.interaction.interactive_input import (
            InteractiveInput,
        )

        interactive_input = InteractiveInput()

        if source == "permission_interrupt" and answers and isinstance(answers[0], dict):
            from jiuwenswarm.runtime.interaction import read_skill_approval_action

            skill_action = read_skill_approval_action(answers[0])
            if skill_action is not None:
                # The Skill gate's callback is located by the original tool call.
                interactive_input.update(request_id, {"action": skill_action})
                return interactive_input

        def address(value: Any) -> None:
            if interrupt_id:
                interactive_input.answer(interrupt_id, value)
            else:
                interactive_input.update(request_id, value)

        if source == CLIENT_TOOL_INTERRUPT_SOURCE:
            # One result per paused client tool call, by its interrupt id; a call left unanswered stays paused.
            for answer in client_tool_answers(answers):
                interactive_input.answer(answer.interrupt_id, answer.result)
            return interactive_input

        if source == "ask_user_interrupt":
            from jiuwenswarm.agents.harness.common.rails.ask_user_contract import (
                build_ask_user_answers_dict,
                build_ask_user_interactive_input,
            )

            if not interrupt_id:
                return build_ask_user_interactive_input(request_id, answers)
            answers_dict = build_ask_user_answers_dict(answers)
            address({"answers": answers_dict})
            logger.info(
                "[JiuWenSwarm] AskUserRail InteractiveInput.update: request_id=%s "
                "answer_count=%s",
                request_id,
                len(answers_dict),
            )
            return interactive_input

        if source in EVOLUTION_INTERRUPT_METADATA_SOURCES:
            answer = answers[0] if answers else {}
            selected_options = answer.get("selected_options", []) if isinstance(answer, dict) else []
            custom_input = answer.get("custom_input", "") if isinstance(answer, dict) else ""
            value = str(selected_options[0] if selected_options else "").strip()
            action_by_value = {
                "accept": "allow_once",
                "接收": "allow_once",
                "接受": "allow_once",
                "allow_once": "allow_once",
                "本次允许": "allow_once",
                "Allow Once": "allow_once",
                "allow_always": "allow_always",
                "总是允许": "allow_always",
                "Always Allow": "allow_always",
                "reject": "reject",
                "拒绝": "reject",
                "Reject": "reject",
            }
            action = action_by_value.get(value)
            if action is None:
                _warn_unrecognised_approval_option(
                    "SkillEvolutionApproval", source, request_id, value, "rejected_as_unknown_option"
                )
                action = "reject"
            elif action == "allow_always" and is_enterprise():
                # 企业版不提供「总是允许」；旧前端或伪造请求仍回传时降级为本次允许。
                action = "allow_once"
            payload = {"action": action}
            if custom_input:
                payload["feedback"] = custom_input
            address(payload)
            logger.info(
                "[JiuWenSwarm] SkillEvolutionApproval InteractiveInput.update: request_id=%s payload=%s",
                request_id, payload
            )
            return interactive_input

        if source and source not in {
            "permission_interrupt",
            "confirm_interrupt",
        }:
            return None

        answer = answers[0] if answers else {}
        selected_options = answer.get("selected_options", []) if isinstance(answer, dict) else []
        custom_input = answer.get("custom_input", "") if isinstance(answer, dict) else ""

        value = selected_options[0] if selected_options else ""

        # 选项字符串来自各渲染端：web / CLI 回传 ``value``，TUI 回传 ``label``。
        # 统一走 ``permission_options`` 的词表解析，别在这里再维护一份字面量元组。
        action = resolve_permission_action(value)

        if action == ALLOW_ONCE:
            confirm_payload = {"approved": True, "auto_confirm": False, "feedback": ""}
        elif action == SESSION_ALLOW:
            confirm_payload = {
                "approved": True,
                "auto_confirm": True,
                "persist_allow": False,
                "feedback": "",
            }
        elif action == ALWAYS_ALLOW:
            # 企业版权限卡不提供「永久记住」；若旧前端或伪造请求仍回传该动作，
            # 降级为会话内记住，避免写回本地 user overlay / approval_overrides。
            confirm_payload = {
                "approved": True,
                "auto_confirm": True,
                "persist_allow": not is_enterprise(),
                "feedback": "",
            }
        elif value in PLAN_EXECUTE_OPTION_VALUES:
            # Web 的"执行"：批准并退出 plan，但本轮不再调模型。真正的执行由前端
            # 紧接着补发的普通消息开启新一轮完成。``plan_execute`` 是额外键，
            # ConfirmPayload 会忽略它，rail 在校验前从原始 dict 读取。
            confirm_payload = {
                "approved": True,
                "auto_confirm": False,
                "feedback": "",
                "plan_execute": True,
            }
        elif value in PLAN_SKIP_OPTION_VALUES:
            # Web 的"跳过"：不退出 plan，也不继续修改，直接结束本轮。
            # ``plan_skip`` 是额外键，ConfirmPayload 会忽略它；
            # PlanApprovalInterruptRail 在校验前从原始 dict 读取该标记。
            from jiuwenswarm.enterprise.config.preferred_language import (
                resolve_preferred_language as _resolve_pref_lang,
            )

            confirm_payload = {
                "approved": False,
                "auto_confirm": False,
                "feedback": custom_input
                or plan_skip_feedback(_resolve_pref_lang()),
                "plan_skip": True,
            }
        elif value in PLAN_REVISE_OPTION_VALUES:
            # Web 的"下一步"：不退出 plan，按修改意见续跑。``plan_revise`` 是额外键，
            # ConfirmPayload 会忽略它；rail 只在看到它时才给假回执包修订前缀。
            # TUI 仍发 ``reject``，不会进这个分支。
            confirm_payload = {
                "approved": False,
                "auto_confirm": False,
                "feedback": custom_input or _session_approval_feedback("plan.approval.continue"),
                "plan_revise": True,
            }
        elif action == REJECT:
            feedback = custom_input or (
                _session_approval_feedback("plan.approval.continue")
                if is_keep_planning_value(value)
                else _session_approval_feedback("plan.approval.rejected")
            )
            confirm_payload = {"approved": False, "auto_confirm": False, "feedback": feedback}
        elif custom_input:
            # 选项没认出来，但用户填了自由文本，就用文本当反馈继续拒绝。取值仍然
            # 是没解出来的，同样要告警。
            _warn_unrecognised_approval_option(
                "PermissionRail", source, request_id, value, "rejected_with_custom_input"
            )
            confirm_payload = {"approved": False, "auto_confirm": False, "feedback": custom_input}
        else:
            _warn_unrecognised_approval_option(
                "PermissionRail", source, request_id, value, "rejected_as_unknown_option"
            )
            confirm_payload = {
                "approved": False,
                "auto_confirm": False,
                "feedback": _session_approval_feedback("plan.approval.unknown", value=value),
            }

        if source == "permission_interrupt" and _validate_permission_card_alias(request_id, answers):
            # The Smart queue reserves its head by tool call id.
            interactive_input.update(request_id, confirm_payload)
        else:
            address(confirm_payload)
        return interactive_input

    async def _handle_skilldev_request(self, request: AgentRequest) -> AgentResponse | None:
        """Delegate to the optional management provider."""
        if request.req_method not in _SKILLDEV_METHODS:
            return None
        # pylint: disable-next=protected-access
        return await self._get_management_requests()._handle_skilldev_request(request)

    async def _handle_mcp_request(self, request: AgentRequest) -> AgentResponse | None:
        """Handle mcp.* marketplace and connection RPCs before _ensure_adapter."""
        from types import SimpleNamespace as _SNS

        from jiuwenswarm.server.runtime.mcp.ops_dispatch import (
            MCP_PLAZA_METHODS,
            execute_mcp_method,
        )

        method = request.req_method
        if method not in MCP_PLAZA_METHODS:
            return None

        params = dict(request.params) if isinstance(request.params, dict) else {}
        metadata = request.metadata if isinstance(request.metadata, dict) else None
        manager = self._ensure_connector_source_manager()
        ensure = getattr(manager, "ensure_enterprise_connector_sources", None)
        if callable(ensure):
            try:
                pending = ensure(request)
                if inspect.isawaitable(pending):
                    await pending
            except Exception:  # noqa: BLE001
                logger.warning(
                    "[mcp] enterprise connector source hydrate failed",
                    exc_info=True,
                )
        # Catalog reads use the facade ConnectorSourceManager. Live-agent
        # side effects (credential sync, unregister, skill-rail refresh) must
        # fan out through the request-bound AgentManager. The stateless
        # Runtime fallback is a bare JiuWenSwarm with no adapter, so using
        # ``self`` here would silently skip those updates.
        from jiuwenswarm.runtime.context import get_current_agent_manager

        services = _SNS(agent_manager=get_current_agent_manager() or self)

        try:
            ok, payload = await execute_mcp_method(
                method,
                services=services,
                params=params,
                metadata=metadata,
                manager=manager,
                request=request,
            )
            return AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=ok,
                payload=payload,
                metadata=request.metadata,
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception(
                "[JiuWenSwarm] mcp request failed: method=%s error=%s",
                method,
                exc,
            )
            return AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={
                    "type": "internal_error",
                    "error": str(exc),
                    "code": "MCP_INTERNAL",
                },
                metadata=request.metadata,
            )

    async def _handle_skills_request(self, request: AgentRequest) -> AgentResponse | None:
        """Delegate to the optional management provider."""
        if request.req_method not in (_SKILL_ROUTES.keys() | _SKILL_SYNC_WS_REJECTED):
            return None
        # pylint: disable-next=protected-access
        return await self._get_management_requests()._handle_skills_request(request)

    async def _handle_session_asset_request(self, request: AgentRequest) -> AgentResponse | None:
        """Delegate to the optional management provider."""
        if request.req_method not in _SESSION_ASSET_ROUTES:
            return None
        # pylint: disable-next=protected-access
        return await self._get_management_requests()._handle_session_asset_request(request)

    async def _handle_session_equipment_defaults_request(
        self, request: AgentRequest
    ) -> AgentResponse | None:
        """Handle ``session_equipment.defaults.*`` on the WS wire; None = not ours.

        Stateless (config/state.json reads + one atomic swap) and must be
        answered before the chat fallthrough. Shares the payload core with
        the dispatch.py HTTP handlers (``handlers/session.py``), so the two
        transports can never drift apart.
        """
        if request.req_method not in _SESSION_EQUIPMENT_DEFAULTS_ROUTES:
            return None
        from jiuwenswarm.server.handlers.session import (
            apply_session_equipment_defaults_payload,
            read_session_equipment_defaults_payload,
        )

        try:
            if request.req_method == ReqMethod.SESSION_EQUIPMENT_DEFAULTS_GET:
                payload = await read_session_equipment_defaults_payload()
            else:
                params = request.params if isinstance(request.params, dict) else {}
                payload = await apply_session_equipment_defaults_payload(params)
        except KeyError as exc:
            return AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"error": str(exc), "code": "MCP_NOT_FOUND"},
                metadata=request.metadata,
            )
        except ValueError as exc:
            return AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"error": str(exc), "code": "BAD_REQUEST"},
                metadata=request.metadata,
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception(
                "[JiuWenSwarm] session_equipment.defaults request failed: "
                "method=%s error=%s",
                request.req_method,
                exc,
            )
            return AgentResponse(
                request_id=request.request_id,
                channel_id=request.channel_id,
                ok=False,
                payload={"error": str(exc), "code": "INTERNAL"},
                metadata=request.metadata,
            )
        return AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            ok=True,
            payload=payload,
            metadata=request.metadata,
        )

    async def _handle_assets_package_request(self, request: AgentRequest) -> AgentResponse | None:
        if request.req_method not in (
            ReqMethod.ASSETS_EXPORT,
            ReqMethod.ASSETS_IMPORT,
            ReqMethod.ASSETS_STAGE_LOCAL,
            ReqMethod.ASSETS_STAGE_URL,
        ):
            return None
        return await self._get_management_requests().handle_assets_package_request(request)

    @staticmethod
    def _is_skills_rebuild_followup(payload: Any) -> bool:
        """Delegate to the optional management provider."""
        from jiuwenswarm.server.runtime.agent_adapter.management_requests import (
            ManagementRequests,
        )

        # pylint: disable-next=protected-access
        return ManagementRequests._is_skills_rebuild_followup(payload)

    @staticmethod
    def _is_skills_create_from_knowledge_followup(payload: Any) -> bool:
        """Delegate to the optional management provider."""
        from jiuwenswarm.server.runtime.agent_adapter.management_requests import (
            ManagementRequests,
        )

        # pylint: disable-next=protected-access
        return ManagementRequests._is_skills_create_from_knowledge_followup(payload)

    def _schedule_skills_rebuild_followup(self, request: AgentRequest, payload: dict[str, Any]) -> str:
        return self._get_management_requests().schedule_skills_rebuild_followup(request, payload)

    async def _finish_skills_rebuild_job(
        self,
        rebuild_id: str,
        skill_dir: Path | None,
        request: AgentRequest,
        payload: dict[str, Any],
    ) -> None:
        await self._get_management_requests().finish_skills_rebuild_job(rebuild_id, skill_dir, request, payload)

    async def _run_skills_rebuild_followup(
        self,
        request: AgentRequest,
        payload: dict[str, Any],
    ) -> None:
        """Delegate to the optional management provider."""
        # pylint: disable-next=protected-access
        return await self._get_management_requests()._run_skills_rebuild_followup(request, payload)

    @staticmethod
    def _coerce_optional_str_list(raw: Any) -> list[str]:
        """Delegate to the optional management provider."""
        from jiuwenswarm.server.runtime.agent_adapter.management_requests import (
            ManagementRequests,
        )

        # pylint: disable-next=protected-access
        return ManagementRequests._coerce_optional_str_list(raw)

    @staticmethod
    def _build_skills_knowledge_followup_request(
        request: AgentRequest,
        *,
        followup: str,
        skills: list[str],
        trusted_dirs: list[str],
        input_file: str,
    ) -> AgentRequest:
        """Delegate to the optional management provider."""
        from jiuwenswarm.server.runtime.agent_adapter.management_requests import (
            ManagementRequests,
        )

        # pylint: disable-next=protected-access
        return ManagementRequests._build_skills_knowledge_followup_request(
            request, followup=followup, skills=skills, trusted_dirs=trusted_dirs,
            input_file=input_file,
        )

    @staticmethod
    def _cleanup_knowledge_upload_file(input_file: str) -> None:
        """Delegate to the optional management provider."""
        from jiuwenswarm.server.runtime.agent_adapter.management_requests import (
            ManagementRequests,
        )

        # pylint: disable-next=protected-access
        return ManagementRequests._cleanup_knowledge_upload_file(input_file)

    async def _run_skills_create_from_knowledge_silent(
        self,
        request: AgentRequest,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        """Delegate to the optional management provider."""
        # pylint: disable-next=protected-access
        return await self._get_management_requests()._run_skills_create_from_knowledge_silent(request, payload)

    async def _handle_plugins_request(self, request: AgentRequest) -> AgentResponse | None:
        """Delegate to the optional management provider."""
        if request.req_method not in _PLUGIN_ROUTES:
            return None
        # pylint: disable-next=protected-access
        return await self._get_management_requests()._handle_plugins_request(request)

    async def _prepare_live_plugin_replacement(self, package_id: str) -> Any:
        """Delegate replacement preparation to the optional management owner."""
        return await self._get_management_requests().prepare_live_plugin_replacement(package_id)

    async def _handle_package_catalog_request(self, request: AgentRequest) -> AgentResponse | None:
        """Delegate to the optional management provider."""
        if request.req_method not in _PACKAGE_ROUTES:
            return None
        from jiuwenswarm.server.runtime.agent_adapter.management_requests import (
            ManagementRequests,
        )

        # Catalog read operations also support the legacy unbound entry point.
        provider = self._get_management_requests() if isinstance(self, JiuWenSwarm) else ManagementRequests(self)
        # pylint: disable-next=protected-access
        return await provider._handle_package_catalog_request(request)

    async def _process_interrupt(self, request: AgentRequest) -> AgentResponse:
        """处理 interrupt 请求.

        根据 intent 分流：
        - pause: 暂停 ReAct 循环（不取消任务）
        - resume: 恢复已暂停的 ReAct 循环
        - cancel: 取消当前 session 正在运行的任务
        - supplement: 取消当前任务但保留 todo

        Args:
            request: AgentRequest，params 中可包含：
                - intent: 中断意图 ('pause' | 'cancel' | 'resume' | 'supplement')
                - new_input: 新的用户输入（用于切换任务）

        Returns:
            AgentResponse 包含 interrupt_result 事件数据
        """
        intent = request.params.get("intent", "cancel")
        session_id = self._session_manager.get_session_id(request.session_id)
        is_team_mode = is_team_params(request.params if isinstance(request.params, dict) else None)

        if is_team_mode:
            return await self._process_team_interrupt(
                request=request,
                intent=intent,
                session_id=session_id,
            )

        adapter = self._ensure_adapter(**self._adapter_kwargs_for_request(request))
        external_session_checker = getattr(
            adapter,
            "is_external_harness_session",
            None,
        )
        is_external_session = bool(
            callable(external_session_checker)
            and external_session_checker(request.session_id)
        )

        if intent == "pause":
            # 暂停：不取消任务，只暂停 ReAct 循环
            return await adapter.process_interrupt(request)

        if intent == "resume":
            # 恢复：恢复 ReAct 循环
            return await adapter.process_interrupt(request)

        if intent == "supplement":
            # 取消当前 session 的任务
            response = await adapter.process_interrupt(request)
            if is_external_session:
                return response
            await self._session_manager.cancel_session_task(session_id, "interrupt(supplement): ")
            return response

        # cancel: 先调用 adapter.process_interrupt（此时 session 仍在 _active_session_ids 中，
        # guard 能通过），再 cancel_session_task（其 finally 会把 session 从 _active_session_ids 移除）。
        # 顺序不能反，否则 process_interrupt 的 session guard 会误判为 "not active" 而跳过 abort。
        response = await adapter.process_interrupt(request)
        if is_external_session:
            return response
        await self._cancel_team_work_for_session(
            session_id,
            request.channel_id,
            log_prefix=f"interrupt(intent={intent}): ",
        )
        await self._session_manager.cancel_session_task(
            session_id,
            f"interrupt(intent={intent}): ",
            wait_timeout=5.0,
        )
        return response

    @staticmethod
    def _build_interrupt_result_response(
        request: AgentRequest,
        *,
        intent: str,
        success: bool,
        message: str,
        work_stopped: bool | None = None,
        resumable: bool | None = None,
        outcome: str | None = None,
        has_active_task: bool | None = None,
    ) -> AgentResponse:
        payload: dict[str, object] = {
            "event_type": "chat.interrupt_result",
            "intent": intent,
            "success": success,
            "message": message,
        }
        if work_stopped is not None:
            payload["work_stopped"] = work_stopped
        if resumable is not None:
            payload["resumable"] = resumable
        if outcome is not None:
            payload["outcome"] = outcome
        if has_active_task is not None:
            payload["has_active_task"] = has_active_task
        return AgentResponse(
            request_id=request.request_id,
            channel_id=request.channel_id,
            ok=True,
            payload=payload,
            metadata=request.metadata,
        )

    async def _process_team_interrupt(
        self,
        *,
        request: AgentRequest,
        intent: str,
        session_id: str,
    ) -> AgentResponse:
        """Handle interrupt requests for Team mode.

        Team runtime is persistent and owned by openjiuwen Runner pool. For team sessions:
        - pause stops the foreground stream and parks the runtime in paused state
          via Runner.pause_agent_team, allowing same-session resume.
        - cancel removes the runtime from Runner pool via Runner.stop_agent_team,
          preventing pool/DB inconsistency for subsequent sessions.
        - resume is not a first-class runtime action. Users should send the next
          message directly to continue a paused session.
        """
        from jiuwenswarm.agents.harness.team import get_team_manager
        from jiuwenswarm.agents.harness.team.team_manager import PauseSessionResult
        from jiuwenswarm.server.runtime.video_task.design_execution import (
            control_target,
        )

        voice_round = control_target(request)

        team_manager = get_team_manager(request.channel_id)
        reason = f"interrupt(intent={intent}): "

        if intent == "resume":
            return self._build_interrupt_result_response(
                request,
                intent=intent,
                success=True,
                message="团队暂停后，直接发送下一条消息即可继续。",
            )

        if intent in {"pause", "cancel"}:
            if intent == "pause":
                from jiuwenswarm.runtime.session.model import (
                    TEAM_PAUSE_FENCE_GENERATION_PARAM,
                    TEAM_PAUSE_FENCE_REQUEST_IDS_PARAM,
                )

                # A pause reaching this legacy leg after the Runtime lifecycle
                # already refused must stay bound to the generation and the
                # rounds the user paused, never to a newer round. An absent
                # fence key means the Runtime had no snapshot (no fence info);
                # an empty list means nothing was live when it snapshotted, so
                # any active round is newer and the fence must refuse it.
                fence_params = request.params if isinstance(request.params, dict) else {}
                fence_generation = fence_params.get(TEAM_PAUSE_FENCE_GENERATION_PARAM)
                fence_request_ids = fence_params.get(TEAM_PAUSE_FENCE_REQUEST_IDS_PARAM)
                fenced = isinstance(fence_request_ids, (list, tuple, set, frozenset))
                pause_result = await team_manager.pause_session_runtime(
                    session_id,
                    reason=reason,
                    generation=fence_generation if isinstance(fence_generation, int) else None,
                    expected_request_ids=(
                        frozenset(str(item) for item in fence_request_ids)
                        if fenced
                        else None
                    ),
                )
                if not isinstance(pause_result, PauseSessionResult):
                    # Defensive: older stubs may still return bool.
                    pause_result = (
                        PauseSessionResult(
                            work_stopped=True,
                            resumable=True,
                            outcome="parked",
                        )
                        if pause_result
                        else PauseSessionResult(
                            work_stopped=False,
                            resumable=False,
                            outcome="failed",
                        )
                    )
                if not pause_result.work_stopped and fenced:
                    # The fence refused the pause: a round admitted after the
                    # snapshot may already own the session, and a session-
                    # keyed task cancel could kill it. Leave that cleanup to
                    # the newer round's own lifecycle.
                    logger.info(
                        "[JiuWenSwarm] fenced team pause refused, skip session task cancel: "
                        "session_id=%s reason=%s",
                        session_id,
                        reason,
                    )
                else:
                    # Runtime retains pure observation subscriptions and broadcasts
                    # completion after the cancelled business response streams exit.
                    await self._session_manager.cancel_session_task(
                        session_id,
                        reason,
                        wait_timeout=5.0,
                    )
                if pause_result.resumable:
                    message = "团队已暂停"
                else:
                    message = "当前没有可暂停的团队任务"
                return self._build_interrupt_result_response(
                    request,
                    intent=intent,
                    success=pause_result.success,
                    message=message,
                    work_stopped=pause_result.work_stopped,
                    resumable=pause_result.resumable,
                    outcome=pause_result.outcome,
                    has_active_task=pause_result.resumable,
                )

            # 断连兜底（client_disconnect）→ pause_all 保账本（可冷启动续跑）；用户主动终止 → stop_all 落 seal。
            metadata = request.metadata if isinstance(request.metadata, dict) else {}
            cancel_source = metadata.get(E2A_INTERNAL_CANCEL_SOURCE_KEY)
            workflow_disposition = (
                "pause"
                if cancel_source == E2A_CANCEL_SOURCE_CLIENT_DISCONNECT
                else "stop"
            )
            recovery_stopped = False
            if workflow_disposition == "stop":
                from jiuwenswarm.server.runtime.team_recovery import (
                    stop as stop_recovery,
                )

                recovery_stopped = await asyncio.to_thread(stop_recovery, session_id, "cancelled")
            cancelled = await team_manager.cancel_session_runtime(
                session_id, reason=reason, workflow_disposition=workflow_disposition
            )
            cancelled = cancelled or recovery_stopped
            if workflow_disposition == "stop":
                from jiuwenswarm.enterprise.team.session_live import (
                    stop_team_session_live,
                )

                await stop_team_session_live(session_id, drop_queued=True)
            await self._session_manager.cancel_session_task(
                session_id,
                reason,
                wait_timeout=5.0,
            )
            message = "团队当前执行已结束" if cancelled else "当前没有可取消的团队任务"
            if voice_round is not None and cancelled:
                await voice_round.settle(cancelled=True)
            return self._build_interrupt_result_response(
                request,
                intent=intent,
                success=bool(cancelled),
                message=message,
            )

        return self._build_interrupt_result_response(
            request,
            intent=intent,
            success=False,
            message=f"团队模式暂不支持中断意图: {intent}",
        )

    async def _cancel_team_work_for_session(
        self,
        session_id: str,
        channel_id: str | None = None,
        log_prefix: str = "",
    ) -> bool:
        """终止当前 session 的 Team runtime（若存在）。"""
        from jiuwenswarm.common.team_runtime_registry import get_existing_team_manager

        try:
            team_manager = get_existing_team_manager()
            if team_manager is None:
                return False
            return await team_manager.terminate_session_runtime(session_id, reason=log_prefix)
        except Exception:
            logger.exception(
                "[JiuWenSwarm] failed to terminate team runtime: session_id=%s",
                session_id,
            )
            return False

    @staticmethod
    def _is_team_plan_confirm_answer(params: dict[str, Any]) -> bool:
        """Return True for structured team.plan approval answers."""
        request_id = str(params.get("request_id") or "").strip()
        answers = params.get("answers")
        if not request_id or not isinstance(answers, list) or not answers:
            return False

        source = str(params.get("source") or "").strip()
        if source != "confirm_interrupt":
            return False
        if str(params.get("plan_approval_kind") or "").strip() != "plan_approval":
            return False
        if "plan_content" not in params:
            return False
        plan_language = str(params.get("plan_language") or "").strip().lower()
        return plan_language in {"cn", "en"}

    @history_context_request
    async def process_message(self, request: AgentRequest) -> AgentResponse:
        """Process a request through the facade-owned Session scheduler."""
        from jiuwenswarm.enterprise.capabilities.experts.request_packages import (
            bind_request_subject,
        )
        from jiuwenswarm.enterprise.config.preferred_language import (
            bind_preferred_language,
            bind_turn_language,
            current_preferred_language_user_id,
        )

        with bind_request_subject(request.metadata):
            async with bind_preferred_language(request) as preferred_lang:
                user_id = current_preferred_language_user_id()
                context = await _request_language_context(
                    request, preferred_lang, user_id,
                )
                with bind_turn_language(user_id=user_id, context=context):
                    return await self._process_message(
                        request, schedule_session=True
                    )

    @history_context_request
    async def execute_message(self, request: AgentRequest) -> AgentResponse:
        """Execute one request when scheduling is owned by AgentRuntime."""
        from jiuwenswarm.enterprise.capabilities.experts.request_packages import (
            bind_request_subject,
        )
        from jiuwenswarm.enterprise.config.preferred_language import (
            bind_preferred_language,
            bind_turn_language,
            current_preferred_language_user_id,
        )

        with bind_request_subject(request.metadata):
            async with bind_preferred_language(request) as preferred_lang:
                user_id = current_preferred_language_user_id()
                context = await _request_language_context(
                    request, preferred_lang, user_id,
                )
                with bind_turn_language(user_id=user_id, context=context):
                    return await self._process_message(
                        request, schedule_session=False
                    )

    async def _process_message(
        self,
        request: AgentRequest,
        *,
        schedule_session: bool,
    ) -> AgentResponse:
        """处理非流式请求.

        支持多 session 并发执行，同 session 内任务按先进后出顺序执行.
        """
        _validate_application_channel(request)
        if request.channel_id == "ag-ui" and request.req_method == ReqMethod.CHAT_SEND:
            payload = {}
            async with aclosing(self._process_message_stream(request)) as stream:
                async for chunk in stream:
                    payload = chunk.payload or payload
            return AgentResponse(
                request_id=request.request_id, channel_id=request.channel_id,
                ok=payload.get("state") in {"completed", "waiting_client_tools"}, payload=payload,
            )
        if request.req_method == ReqMethod.CHAT_CANCEL:
            return await self._process_interrupt(request)

        if request.req_method == ReqMethod.CHAT_ANSWER:
            if (request.channel_id == "video_tool" and (request.params or {}).get("mode") == "team.design"
                    and (request.params or {}).get("managed_task_request")):
                from jiuwenswarm.server.runtime.video_task.design_execution import (
                    answer_design_task,
                )

                return await answer_design_task(request, self._build_inputs)
            adapter = self._ensure_adapter(**self._adapter_kwargs_for_request(request))
            validator = getattr(
                adapter, "validate_auto_permission_workspace_request", None
            )
            if callable(validator):
                validator(request)
            return await adapter.handle_user_answer(request)

        if request.req_method == ReqMethod.CHAT_SWARMFLOW_REPLY:
            adapter = self._ensure_adapter(**self._adapter_kwargs_for_request(request))
            response = await adapter.handle_swarmflow_reply(request)
            if response.ok:
                try:
                    await _persist_swarmflow_answer_history(
                        request,
                        self._session_manager.get_session_id(request.session_id),
                        response,
                    )
                except Exception:
                    # The receipt owns the reply outcome: a failed history write
                    # must not surface as the turn's error, which would also skip
                    # the runtime's settle of the answered interaction.
                    logger.warning(
                        "[JiuWenSwarm] swarmflow answer history write failed; "
                        "keeping the reply receipt: session_id=%s request_id=%s",
                        request.session_id,
                        request.request_id,
                        exc_info=True,
                    )
            return response

        # Unary Goal queries and controls.
        if request.req_method == ReqMethod.COMMAND_GOAL:
            try:
                params = request.params if isinstance(request.params, dict) else {}
                action = str(params.get("action") or "get").strip().lower()
                session_id = self._session_manager.get_session_id(request.session_id)
                logger.info(
                    "[Goal] COMMAND_GOAL received: request_id=%s action=%s "
                    "resolved_session_id=%s",
                    request.request_id, action, session_id,
                )
                if action in {"get", "extend"}:
                    from jiuwenswarm.server.runtime.session.session_metadata import get_session_metadata

                    metadata = get_session_metadata(session_id, enable_writeback=False) or {}
                    current_mode = metadata.get("mode")
                    if current_mode:
                        is_team_goal = is_team_runtime_mode(current_mode)
                    else:
                        is_team_goal = is_team_params(params) or bool(metadata.get("team_name"))
                    if action == "extend" or is_team_goal:
                        return await _process_team_goal_control(request, session_id, action, params)
                adapter = self._ensure_adapter(**self._adapter_kwargs_for_request(request))
                goal_result = await adapter.handle_goal_command_structured(params, session_id)
                if goal_result is not None:
                    result_type = goal_result.get("result_type")
                    ok = result_type not in {"goal_error", "goal_confirm_required"}
                    # Only set writes user history (objective as the user turn).
                    # pause / resume / clear / get stay control-only.
                    # 忙碌时与流式路径同一 helper：推迟到上一轮收尾再落盘。
                    if ok and str(action or "").strip().lower() == "set":
                        goal_obj = goal_result.get("goal")
                        record_fn = getattr(adapter, "_record_goal_set_history_if_needed", None)
                        if callable(record_fn):
                            history_result = record_fn(
                                request,
                                action=str(action),
                                result_type=str(result_type) if result_type else None,
                                goal_payload=goal_obj if isinstance(goal_obj, dict) else None,
                            )
                            if inspect.isawaitable(history_result):
                                await history_result
                        else:
                            objective = str(params.get("objective") or "").strip()
                            if objective:
                                goal_id = (
                                    str(goal_obj.get("goal_id") or "").strip() or None
                                    if isinstance(goal_obj, dict)
                                    else None
                                )
                                await _run_history_io(
                                    append_history_record,
                                    session_id=session_id,
                                    request_id=request.request_id,
                                    channel_id=request.channel_id,
                                    role="user",
                                    content=objective,
                                    timestamp=time.time(),
                                    channel_metadata=request.metadata,
                                    mode=params.get("mode", "unknown"),
                                    extra={
                                        "goal_id": goal_id,
                                        "is_goal_objective_message": True,
                                    },
                                )
                    # Keep message for callers that read payload.message; also
                    # mirror into error on failure so Gateway top-level error
                    # forwarding and older clients stay consistent.
                    human_text = goal_result.get("output", goal_result.get("error", ""))
                    payload = {
                        "action": goal_result.get("action", action),
                        "message": human_text,
                        "goal": goal_result.get("goal"),
                        # Keep this field for the existing TUI command
                        # surface; it is a copy of the authoritative goal.
                        "record": goal_result.get("goal"),
                        "cleared_goal": goal_result.get("cleared_goal"),
                        "existing_goal": goal_result.get("existing_goal"),
                        "requested_objective": goal_result.get("requested_objective"),
                        "code": goal_result.get("error_code"),
                    }
                    if not ok and human_text:
                        payload["error"] = human_text
                    return AgentResponse(
                        request_id=request.request_id,
                        channel_id=request.channel_id,
                        ok=ok,
                        payload=payload,
                        metadata=request.metadata,
                    )
                return AgentResponse(
                    request_id=request.request_id,
                    channel_id=request.channel_id,
                    ok=False,
                    payload={"error": "Goal command not handled"},
                    metadata=request.metadata,
                )
            except Exception as exc:
                logger.exception(
                    "[JiuWenSwarm] COMMAND_GOAL 处理失败: request_id=%s error=%s",
                    request.request_id,
                    exc,
                )
                return AgentResponse(
                    request_id=request.request_id,
                    channel_id=request.channel_id,
                    ok=False,
                    payload={"error": f"Goal command error: {exc}"},
                    metadata=request.metadata,
                )

        # 无状态请求（skills / skilldev / plugins / Skill Graph）不需要 adapter，
        # 在 _ensure_adapter 之前检查，避免触发 adapter 懒初始化。
        # COMMAND_GOAL 已在上方单独处理（其内部按需 ensure），不影响本顺序。
        skilldev_response = await self._handle_skilldev_request(request)
        if skilldev_response is not None:
            return skilldev_response

        skills_response = await self._handle_skills_request(request)
        if skills_response is not None:
            return skills_response

        mcp_response = await self._handle_mcp_request(request)
        if mcp_response is not None:
            return mcp_response

        session_asset_response = await self._handle_session_asset_request(request)
        if session_asset_response is not None:
            return session_asset_response

        # Session default equipment RPCs must be answered before adapter
        # creation and the chat fallthrough (stateless, no session runtime).
        equipment_defaults_response = await self._handle_session_equipment_defaults_request(
            request
        )
        if equipment_defaults_response is not None:
            return equipment_defaults_response

        assets_package_response = await self._handle_assets_package_request(request)
        if assets_package_response is not None:
            return assets_package_response

        plugins_response = await self._handle_plugins_request(request)
        if plugins_response is not None:
            return plugins_response

        package_catalog_response = await self._handle_package_catalog_request(request)
        if package_catalog_response is not None:
            return package_catalog_response

        if not is_chat_turn_method(request.req_method):
            logger.warning(
                "[JiuWenSwarm] Unhandled method: request_id=%s method=%s",
                request.request_id, req_method_value(request.req_method),
            )
            return method_not_found_response(request)

        adapter = self._ensure_adapter(**self._adapter_kwargs_for_request(request))
        validator = getattr(adapter, "validate_auto_permission_workspace_request", None)
        if callable(validator):
            validator(request)

        heartbeat_response = await adapter.handle_heartbeat(request)
        if heartbeat_response is not None:
            return heartbeat_response

        session_id = self._session_manager.get_session_id(request.session_id)
        if isinstance(request.params, dict):
            await restore_chat_send_equipment_params(session_id, request.params)
        from jiuwenswarm.agents.harness.common.recommendation import prompt_suggestion
        is_team_mode = is_team_params(request.params)
        single_use = not is_team_mode and is_single_use_evaluation((request.params or {}).get("mode"))
        if not single_use:
            prompt_suggestion.forks.request_started(
                session_id,
                person_turn=_person_drove_turn(
                    request,
                    is_team_mode=is_team_mode,
                ),
            )
        query = request.params.get("query", "")
        feedback_scheduled = single_use or _session_message_owns_completion(request)
        completion_receipt: Future[None] | None = None
        waiting_for_user = False

        def _schedule_feedback_once(terminal_status: str) -> None:
            nonlocal feedback_scheduled, completion_receipt
            if feedback_scheduled:
                return
            completion_receipt = _complete_history_request(
                session_id,
                request.request_id,
                terminal_status=terminal_status,
            )
            feedback_scheduled = True
            prompt_suggestion.forks.turn_ended(
                session_id, request.request_id, status=terminal_status,
                waiting_for_user=waiting_for_user, completion=completion_receipt,
            )
        # proactive_recommendation 是系统触发的推荐指令（不是用户说的话），不写 user
        # history——否则刷新页面会显示"[主动推荐指令] xxx"这种用户没说过的消息。
        # 配额身份由 bind_request_tenant 信封覆盖整轮请求，此处只刷新策略缓存。
        await _reload_workspace_quota_policies_if_enabled()
        _a2ui_turn = None
        try:
            if _should_record_user_history(request.params, request.channel_id):
                try:
                    await _check_user_input_guard(adapter, request, query)
                except InputTooLongError:
                    _schedule_feedback_once("error")
                    raise
                if not single_use:
                    await _run_history_io(
                        append_history_record,
                        session_id=session_id,
                        request_id=request.request_id,
                        channel_id=request.channel_id,
                        role="user",
                        content=_history_user_content(request.params, query),
                        timestamp=time.time(),
                        extra=_history_user_extra(request.params),
                        channel_metadata=request.metadata,
                        mode=request.params.get("mode", "unknown"),
                    )
            # 注：ask_user_answer 的落盘在 deliver_control_input 里——ask_user_interrupt
            # resume 走 control-input 路径，不经过本方法。

            logger.info(
                "[JiuWenSwarm] 处理请求: request_id=%s channel_id=%s session_id=%s sdk=%s",
                request.request_id, request.channel_id, session_id, self._sdk_name,
            )

            _a2ui_turn = self._begin_enterprise_a2ui(adapter)
            try:
                inputs, memory_mode, user_turn = await self._build_inputs_async(request)
            except asyncio.CancelledError:
                _schedule_feedback_once("cancelled")
                raise
            except _TeamPlanApprovalPayloadError as exc:
                _schedule_feedback_once("error")
                return AgentResponse(
                    request_id=request.request_id,
                    channel_id=request.channel_id,
                    ok=False,
                    payload={"error": str(exc)},
                    metadata=request.metadata,
                )
            except Exception:
                _schedule_feedback_once("error")
                raise

            # Session-level MCP enable: reconcile to explicit mcp ∪ equipment
            # connectors before the agent runs. Always pass a list (never None):
            # empty clears selection when neither side contributes names.
            params = request.params if isinstance(request.params, dict) else {}
            try:
                runtime_binding = await self._resolve_runtime_binding_for_request(
                    adapter,
                    request,
                    session_id,
                )
            except (OSError, TypeError, ValueError) as exc:
                return AgentResponse(
                    request_id=request.request_id,
                    channel_id=request.channel_id,
                    ok=False,
                    payload={"error": str(exc)},
                    metadata=request.metadata,
                )
            reconcile_kwargs: dict[str, Any] = {
                "model_name": params.get("model_name"),
                "history_before_request_id": request.request_id,
            }
            if runtime_binding is not None:
                reconcile_kwargs["runtime_binding"] = runtime_binding
            if params.get("model_selection") is not None:
                reconcile_kwargs["model_selection"] = params["model_selection"]
            if "moa_enabled" in params:
                reconcile_kwargs["moa_enabled"] = params["moa_enabled"]
            if "moa_model_enabled" in params:
                reconcile_kwargs["moa_model_enabled"] = params["moa_model_enabled"]
            moa_access = getattr(adapter, "moa_access_kwargs", None)
            if callable(moa_access):
                reconcile_kwargs.update(moa_access(request))
            reconcile_kwargs["execution_request"] = request
            try:
                if not single_use or callable(getattr(adapter, "reconcile_session_mcp", None)):
                    await self.reconcile_session_mcp(
                        request.session_id,
                        compute_chat_send_mcp_needed(params),
                        **reconcile_kwargs,
                    )
            except asyncio.CancelledError:
                _schedule_feedback_once("cancelled")
                raise
            except Exception:
                _schedule_feedback_once("error")
                raise
            # reconcile 可能换了当前 Agent 的企业快照；就地更新，不另开一份。
            self._refresh_enterprise_a2ui(adapter)

            # cloud memory: before chat hook
            plugin_owns_memory = single_use or supported_memory_session(request.params or {})
            if memory_mode == "cloud" and not plugin_owns_memory:
                try:
                    inputs["memory_block"] = await self._get_hook_services().before_memory(request)
                except asyncio.CancelledError:
                    _schedule_feedback_once("cancelled")
                    raise
                except Exception:
                    _schedule_feedback_once("error")
                    raise

            async def run_agent_task():
                return await adapter.process_message_impl(request, inputs)

            try:
                if schedule_session:
                    result = await self._session_manager.submit_and_wait(
                        session_id, run_agent_task
                    )
                else:
                    result = await run_agent_task()
            except asyncio.CancelledError:
                _schedule_feedback_once("cancelled")
                raise
            except Exception:
                _schedule_feedback_once("error")
                raise

            waiting_for_user = (
                result.payload.get("event_type") in USER_INTERACTION_EVENTS
                or any(chunk.get("event_type") in USER_INTERACTION_EVENTS
                       for chunk in result.payload.get("approval_chunks", []) if isinstance(chunk, dict))
            )
            if result.ok and result.payload.get("content"):
                content = result.payload["content"]
                content_str = content if isinstance(content, str) else str(content)
                repair_call = getattr(adapter, "repair_model_response", None)
                retry_without_a2ui_call = self._make_retry_without_a2ui_call(
                    adapter=adapter,
                    request=request,
                )
                try:
                    content_str = await finalize_assistant_response_if_a2ui(
                        content_str,
                        channel=request.channel_id,
                        user_query=user_turn.text,
                        request_id=request.request_id or "",
                        repair_call=repair_call,
                        retry_without_a2ui_call=retry_without_a2ui_call,
                    )
                except asyncio.CancelledError:
                    _schedule_feedback_once("cancelled")
                    raise
                except Exception:
                    _schedule_feedback_once("error")
                    raise
                if isinstance(content, str):
                    result.payload["content"] = content_str
                result.payload = _with_web_agent_template_payload(
                    result.payload,
                    request.params,
                    request.channel_id,
                    event_type="chat.final",
                )
                await _run_history_io(
                    append_history_record,
                    session_id=session_id,
                    request_id=request.request_id,
                    channel_id=request.channel_id,
                    role="assistant",
                    event_type="chat.final",
                    content=content_str,
                    timestamp=time.time(),
                    extra=_with_heartbeat_history_metadata(
                        _with_web_agent_template_metadata(
                            None,
                            request.params,
                            request.channel_id,
                            event_type="chat.final",
                            payload=result.payload,
                        ),
                        request.params,
                    ),
                    mode=request.params.get("mode", "unknown"),
                )
                _schedule_feedback_once("success")

                # cloud memory: after chat hook
                if memory_mode == "cloud" and not plugin_owns_memory:
                    await self._get_hook_services().after_memory(request, content_str)

                # auto memory: extract memories after conversation ends
                # 需要 auto_memory_enabled 和 memory.enabled 都为 true 才触发
                # 企业版读 adapter config_base（DB/代码默认）；个人版回落 config.yaml
                mode = request.params.get("mode", "code") if isinstance(request.params, dict) else "code"
                from jiuwenswarm.enterprise.config.effective.apply_advanced_config import (
                    resolve_runtime_config_for_advanced_switches,
                )

                config = resolve_runtime_config_for_advanced_switches(
                    adapter=adapter,
                    session_id=session_id,
                )
                if not plugin_owns_memory and is_auto_memory_enabled(mode, config) and is_memory_enabled(mode, config):
                    _trigger_auto_memory_extraction(adapter, request, session_id, is_stream=False)

            if not feedback_scheduled:
                _schedule_feedback_once("success" if result.ok else "error")
            if completion_receipt is not None:
                await _await_history_receipt(completion_receipt)
            return result
        except Exception as exc:
            from jiuwenswarm.enterprise.capabilities.workspace.quota import (
                WorkspaceQuotaExceeded,
            )

            if isinstance(exc, WorkspaceQuotaExceeded):
                return AgentResponse(
                    request_id=request.request_id,
                    channel_id=request.channel_id,
                    ok=False,
                    payload=_workspace_quota_exceeded_payload(),
                    metadata=request.metadata,
                )
            raise
        finally:
            from jiuwenswarm.server.runtime.a2ui.integration import end_enterprise_a2ui

            end_enterprise_a2ui(_a2ui_turn)

    async def deliver_session_input(
        self, request: AgentRequest
    ) -> AsyncIterator[AgentResponseChunk]:
        """Submit new text to this Session, independently of question answers."""
        from jiuwenswarm.runtime.session_input import (
            resolve_session_input_mode,
            validate_session_input,
        )

        input_mode = resolve_session_input_mode(request.params)
        if is_interrupt_resume_payload(request.params, request.channel_id) or input_mode is None:
            raise ValueError("supplemental input requires an explicit input mode")
        validate_session_input(request.params)
        adapter = self._adapter
        deliver = getattr(adapter, "deliver_session_input_impl", None)
        if not callable(deliver):
            raise RuntimeError("active agent does not support supplemental input")
        session_id = self._session_manager.get_session_id(request.session_id)
        await restore_chat_send_equipment_params(session_id, request.params)
        inputs, _memory_mode, _user_turn = await self._build_inputs_async(request)
        history_persisted = False
        async with aclosing(deliver(request, inputs)) as stream:
            async for chunk in stream:
                payload = chunk.payload if isinstance(chunk.payload, dict) else {}
                is_steer_accepted = (
                    not history_persisted
                    and input_mode.value == "steer"
                    and payload.get("event_type") == "runtime.accepted"
                )
                if is_steer_accepted and payload.get("input_boundary") != "stream":
                    params = request.params if isinstance(request.params, dict) else {}
                    history_extra = _history_user_extra(params) or {}
                    history_extra.update({
                        "is_supplemental_input": True,
                        "supplemental_input": {
                            "execution_id": str(params.get("expected_execution_id") or ""),
                            "stream_offset": 0,
                        },
                    })
                    query = params.get("query") or params.get("content") or ""
                    await _run_history_io(
                        append_history_record,
                        session_id=session_id,
                        request_id=request.request_id,
                        channel_id=request.channel_id,
                        role="user",
                        content=_history_user_content(params, query),
                        timestamp=time.time(),
                        extra=history_extra,
                        channel_metadata=request.metadata,
                        mode=params.get("mode", "unknown"),
                    )
                    history_persisted = True
                yield chunk

    async def deliver_control_input(
        self, request: AgentRequest
    ) -> AsyncIterator[AgentResponseChunk]:
        """Inject an interaction answer into this Session's active execution."""
        if not is_interrupt_resume_payload(request.params, request.channel_id):
            raise ValueError("control input must answer an active interaction")
        from jiuwenswarm.enterprise.capabilities.experts.request_packages import (
            bind_request_subject,
        )
        from jiuwenswarm.enterprise.config.preferred_language import (
            bind_preferred_language,
            bind_turn_language,
            current_preferred_language_user_id,
        )

        # 续聊不经过 process_message。作答轮不检测卡片正文。
        # 团队只恢复已有锁；无锁不新建。非团队不读 metadata。
        # 不把 ContextVar token 留过 yield。关流可能发生在另一个 Task，跨上下文 reset 会抛 ValueError。
        async with bind_preferred_language(request) as preferred_lang:
            preferred_user_id = current_preferred_language_user_id()
            context = await _request_language_context(
                request, preferred_lang, preferred_user_id,
            )

        stream = self._stream_control_input(request)
        try:
            while True:
                with bind_request_subject(request.metadata):
                    with bind_turn_language(
                        user_id=preferred_user_id,
                        context=context,
                    ):
                        try:
                            chunk = await anext(stream)
                        except StopAsyncIteration:
                            return
                yield chunk
        finally:
            await stream.aclose()

    async def _close_control_input_executions(self, session_id=None) -> None:
        owners = getattr(self, "_control_input_executions", ())
        for service in tuple(owners):
            if session_id is None or service.session_id == session_id:
                await service.aclose()
                owners.discard(service)

    @history_context_stream
    async def process_message_stream(
        self, request: AgentRequest
    ) -> AsyncIterator[AgentResponseChunk]:
        """处理流式请求，并带上本次请求的用户身份。"""
        # 先预取语言；流式路径不把 ContextVar token 留过 yield（关流可能在另一 Task）。
        # 每个分片重新绑定同一个上下文对象。
        from jiuwenswarm.common.config import TurnConfigSnapshot
        from jiuwenswarm.enterprise.capabilities.experts.request_packages import (
            bind_request_subject,
        )
        from jiuwenswarm.enterprise.config.preferred_language import (
            bind_preferred_language,
            bind_turn_language,
            current_preferred_language_user_id,
        )

        snapshot = TurnConfigSnapshot.for_stream()
        with snapshot.bind():
            async with bind_preferred_language(request) as preferred_lang:
                preferred_user_id = current_preferred_language_user_id()
                context = await _request_language_context(
                    request, preferred_lang, preferred_user_id,
                )

        stream = self._process_message_stream(request)
        try:
            while True:
                with (
                    bind_request_subject(request.metadata),
                    snapshot.bind(),
                    bind_turn_language(
                        user_id=preferred_user_id,
                        context=context,
                    ),
                ):
                    try:
                        chunk = await anext(stream)
                    except StopAsyncIteration:
                        return
                yield chunk
        finally:
            snapshot.close()
            await stream.aclose()


    async def _process_message_stream(
        self, request: AgentRequest
    ) -> AsyncIterator[AgentResponseChunk]:
        """Dispatch execution through request-owned projection/history services."""
        _validate_application_channel(request)
        from jiuwenswarm.server.runtime.agent_adapter.stream_execution import (
            StreamExecutionPorts,
            StreamExecutionService,
        )

        ports = StreamExecutionPorts(
            restore_chat_send_equipment_params=restore_chat_send_equipment_params,
            compute_chat_send_mcp_needed=compute_chat_send_mcp_needed,
            append_compact_history_from_payload=_append_compact_history_from_payload,
            history_user_content=_history_user_content,
            history_user_extra=_history_user_extra,
            make_a2ui_final_chunk=_make_a2ui_final_chunk,
            make_a2ui_pending_render_chunk=_make_a2ui_pending_render_chunk,
            normalize_nested_stream_chunk=_normalize_nested_stream_chunk,
            persist_ask_user_answer_history=_persist_ask_user_answer_history,
            resolve_final_record_timestamp=_resolve_final_record_timestamp,
            run_history_io=_run_history_io,
            should_defer_a2ui_processing_status=_should_defer_a2ui_processing_status,
            should_probe_a2ui_stream=_should_probe_a2ui_stream,
            should_record_user_history=_should_record_user_history,
            split_a2ui_stream_content=_split_a2ui_stream_content,
            extend_a2ui_stream_probe=_extend_a2ui_stream_probe,
            trigger_auto_memory_extraction=_trigger_auto_memory_extraction,
            with_cross_session_history_metadata=_with_cross_session_history_metadata,
            with_heartbeat_history_metadata=_with_heartbeat_history_metadata,
            with_web_agent_template_metadata=_with_web_agent_template_metadata,
            with_web_agent_template_payload=_with_web_agent_template_payload,
            append_history_record=append_history_record,
            finalize_assistant_response_if_a2ui=finalize_assistant_response_if_a2ui,
            get_config=get_config,
            is_auto_memory_enabled=is_auto_memory_enabled,
            is_memory_enabled=is_memory_enabled,
            supported_memory_session=supported_memory_session,
            team_a2ui_block_buffer=TeamA2UIBlockBuffer,
            team_plan_approval_payload_error=_TeamPlanApprovalPayloadError,
            person_drove_turn=_person_drove_turn,
            complete_history_request=_complete_history_request,
            session_message_owns_completion=_session_message_owns_completion,
            team_preflight_failure_chunks=_team_preflight_failure_chunks,
            await_history_receipt=_await_history_receipt,
            reload_workspace_quota_policies_if_enabled=_reload_workspace_quota_policies_if_enabled,
            workspace_quota_exceeded_payload=_workspace_quota_exceeded_payload,
            check_user_input_guard=_check_user_input_guard,
            goal_stream_terminal_state=_goal_stream_terminal_state,
            goal_stream_identity=_goal_stream_identity,
            goal_stream_session_adapter=_goal_stream_session_adapter,
            current_goal_stream_terminal_snapshot=_current_goal_stream_terminal_snapshot,
            goal_stream_terminal_identity_matches=_goal_stream_terminal_identity_matches,
            web_goal_stream_terminal_chunks=_web_goal_stream_terminal_chunks,
        )
        service = StreamExecutionService(self, ports)
        async with aclosing(service.run(request)) as stream:
            async for chunk in stream:
                yield chunk

    # ---------- 实例获取 ----------

    def get_instance(self):
        return self._adapter._instance

    async def ensure_instance(self):
        """Return the adapter's DeepAgent, building the root one on first use.

        ``get_instance`` stays a plain accessor and may return None before the
        root DeepAgent has been built; callers that need a live handle outside
        the chat path should await this instead.

        Returns:
            The DeepAgent instance, or None when there is no adapter yet (the
            stateless-RPC fallback wrapper never calls ``create_instance``) or
            the adapter cannot build one.
        """
        if self._adapter is None:
            return None
        return await self._adapter.ensure_instance()

    def get_live_session_instance(self, session_id: str | None):
        """Return the DeepAgent already running ``session_id``, if any.

        Returns None when no adapter exists, when the adapter predates this
        accessor, or when the session has not started a child adapter yet.
        """
        adapter = self._adapter
        if adapter is None:
            return None
        getter = getattr(adapter, "get_live_session_instance", None)
        if getter is None:
            return None
        return getter(session_id)

    async def prepare_live_session_instance(self, request: AgentRequest) -> Any:
        """Prepare the request-bound plan session only for a native MoA turn."""
        requires = getattr(self._adapter, "requires_moa_plan_session", None)
        if not callable(requires):
            return NotImplemented
        needs_preparation = requires(request)
        if inspect.isawaitable(needs_preparation):
            needs_preparation = await needs_preparation
        if not needs_preparation:
            return NotImplemented

        adapter = self._ensure_adapter(**self._adapter_kwargs_for_request(request))
        prepare = getattr(adapter, "prepare_live_session_instance", None)
        if not callable(prepare):
            return NotImplemented
        binding = None
        resolver = getattr(adapter, "resolve_runtime_binding", None)
        if request.req_method is ReqMethod.CHAT_SEND and callable(resolver):
            params = request.params if isinstance(request.params, dict) else {}
            binding = resolver(request.session_id or "default", params)
            if inspect.isawaitable(binding):
                binding = await binding
            if isinstance(binding, dict) and binding.get("kind") == "external_harness":
                return NotImplemented
            request.trusted_runtime_binding = binding
        try:
            return await prepare(
                request,
                runtime_binding=binding,
                mcp_needed=compute_chat_send_mcp_needed(request.params),
            )
        except Exception as exc:
            from jiuwenswarm.runtime.events import MoARequestPreparationError

            raise MoARequestPreparationError(str(exc), code=getattr(exc, "code", None)) from exc

    async def ensure_live_session_instance(self, session_id: str | None):
        """Start the session-scoped adapter if needed and return its DeepAgent.

        Used by plan-mode sync so the first turn writes ``plan_mode`` onto the
        same Session the upcoming ``chat.send`` will invoke, not a throwaway.
        """
        adapter = self._adapter
        if adapter is None:
            return None
        starter = getattr(adapter, "ensure_live_session_instance", None)
        if starter is None:
            return self.get_live_session_instance(session_id)
        return await starter(session_id)

    # --- Phase-2: targeted single-MCP control (forwarded to the deep adapter) ---
    async def apply_mcp_change(self, name: str, action: str, *, enabled: bool = True) -> bool:
        """Apply a single-MCP change without a full config reload.

        action ∈ {"add", "remove", "toggle"}.
        - add: register the MCP (spawn stdio / connect SSE-HTTP)
        - remove: unregister (disconnect)
        - toggle: enable=register / disable=unregister

        Returns True if the adapter applied it. The adapter reads the merged
        get_mcp_servers() list (config.yaml + state.json), so a state.json
        write done just before this call is visible.
        """
        adapter = self._adapter
        if adapter is None:
            return False
        if action == "add" or (action == "toggle" and enabled):
            return bool(await adapter.register_mcp_by_name(name))
        if action == "remove" or (action == "toggle" and not enabled):
            return bool(await adapter.unregister_mcp_by_name(name))
        return False

    async def reconcile_session_mcp(
        self,
        session_id: str | None,
        needed: list[str] | None,
        *,
        model_name: str | None = None,
        history_before_request_id: str | None = None,
        execution_request: AgentRequest | None = None,
        runtime_binding: dict[str, Any] | None = None,
        moa_enabled: bool | None = None,
        moa_model_enabled: bool | None = None,
        model_selection: Any = None,
        moa_can_access: Any = None,
        retain_moa_snapshot: bool = False,
    ) -> None:
        """Reconcile this session's MCP set to ``needed`` (idempotent diff).

        Session-level enable driven by chat.send: callers should pass the union
        of ``params.mcp`` and connectors from ``agent_template_name`` /
        ``plugin_names`` (see ``compute_chat_send_mcp_needed``). ``None`` /
        ``[]`` both clear the session's selection. See
        ``JiuWenSwarmDeepAdapter.reconcile_session_mcp`` for the diff logic.
        ``history_before_request_id`` keeps a lazily-created session adapter
        from restoring the current chat.send as disk history.
        """
        adapter = self._adapter
        if adapter is None:
            return
        reconcile = getattr(adapter, "reconcile_session_mcp", None)
        if reconcile is None:
            # Adapter doesn't support session-level MCP (e.g. a stub/mock
            # adapter) — session-level enable is a no-op for it.
            return
        parameters = {}
        accepts_kwargs = False
        try:
            parameters = inspect.signature(reconcile).parameters
        except (TypeError, ValueError):
            # Preserve the previous fallback for opaque callables. Production
            # adapters are Python methods and take the inspected branch below.
            supported_kwargs = {"model_name": model_name}
        else:
            accepts_kwargs = any(
                parameter.kind is inspect.Parameter.VAR_KEYWORD
                for parameter in parameters.values()
            )
            supported_kwargs = {}
            if "model_name" in parameters or accepts_kwargs:
                supported_kwargs["model_name"] = model_name
            if "history_before_request_id" in parameters or accepts_kwargs:
                supported_kwargs["history_before_request_id"] = (
                    history_before_request_id
                )
            if execution_request is not None and "execution_request" in parameters:
                supported_kwargs["execution_request"] = execution_request
            if "runtime_binding" in parameters or accepts_kwargs:
                supported_kwargs["runtime_binding"] = runtime_binding
            if model_selection is not None and ("model_selection" in parameters or accepts_kwargs):
                supported_kwargs["model_selection"] = model_selection
            if moa_enabled is not None and ("moa_enabled" in parameters or accepts_kwargs):
                supported_kwargs["moa_enabled"] = moa_enabled
            if moa_model_enabled is not None and ("moa_model_enabled" in parameters or accepts_kwargs):
                supported_kwargs["moa_model_enabled"] = moa_model_enabled
            if moa_can_access is not None and ("moa_can_access" in parameters or accepts_kwargs):
                supported_kwargs["moa_can_access"] = moa_can_access
            if retain_moa_snapshot and ("retain_moa_snapshot" in parameters or accepts_kwargs):
                supported_kwargs["retain_moa_snapshot"] = True
        await reconcile(session_id, needed, **supported_kwargs)

    async def probe_mcp_live_connection(self, name: str) -> tuple[bool, str]:
        """Live-connect probe for one MCP (connect-time preflight).

        Same entry point as ``AgentManager.probe_mcp_live_connection``; logic
        lives in ``mcp_config`` and talks to process-level ``Runner.resource_mgr``.
        """
        from jiuwenswarm.common.mcp_config import (
            probe_mcp_live_connection as _probe,
        )

        return await _probe(name)

    def sync_mcp_credentials(self) -> bool:
        """Sync connected MCPs' tokens into os.environ (skill scripts).

        Forwarded to the deep adapter. os.environ is process-global, so a
        single live agent's sync covers the whole process; called from the
        connect/disconnect handlers after a state.json write. Returns False
        when no adapter is live yet (cold-start race) so the caller can fall
        through to another live agent.
        """
        adapter = self._adapter
        if adapter is None:
            return False
        sync = getattr(adapter, "_sync_mcp_credentials_environment", None)
        if sync is None:
            return False
        return bool(sync())

    def clear_mcp_credentials(self, name: str) -> bool:
        """Clear a disconnected MCP's token env vars.

        Returns False when no adapter is live yet so the caller can fall
        through to another live agent.
        """
        adapter = self._adapter
        if adapter is None:
            return False
        clear = getattr(adapter, "_clear_mcp_credentials_environment", None)
        if clear is None:
            return False
        clear(name)
        return True

    async def refresh_skill_rails(self) -> None:
        """Reload SkillUseRail so newly installed/uninstalled MCP bundled
        skills surface to the agent without a full reload.

        Called from the connect/disconnect handlers after skill_installer
        copies/removes skill dirs. Without this the agent's SkillUseRail keeps
        its cached skill set and the MCP's skills stay invisible even though
        the files are on disk.
        """
        adapter = self._adapter
        if adapter is None:
            return
        refresh = getattr(adapter, "refresh_skill_rails", None)
        if refresh is not None:
            await refresh()

    async def apply_package_change_to_session_adapters(
        self,
        operation: str,
        config_path: str,
    ) -> None:
        """Propagate a harness package load/unload to all live session adapters."""
        adapter = self._adapter
        if adapter is None:
            return
        method = getattr(adapter, "apply_package_change_to_session_adapters", None)
        if method is None:
            return
        await method(operation, config_path)

    async def apply_rsi_harness_install(
        self,
        operation: str,
        *,
        config_path: str,
        installation_id: str,
    ) -> dict[str, Any]:
        """Apply an RSI-published Harness through the adapter-owned LoadRecord."""

        adapter = self._adapter
        if adapter is None:
            return {"status": "SKIPPED", "resources": []}
        method = getattr(adapter, "apply_rsi_harness_install", None)
        if method is None:
            return {"status": "SKIPPED", "resources": []}
        return await method(
            operation,
            config_path=config_path,
            installation_id=installation_id,
        )

    async def _unload_live_equipment(self, kind: str, package_id: str) -> None:
        """Unload a catalog package from live session adapters before delete.

        Missing adapter is a no-op (nothing loaded). Unload errors propagate
        so uninstall does not delete the package.
        """
        adapter = getattr(self, "_adapter", None)
        unload = getattr(adapter, "unload_equipment_if_loaded", None)
        if unload is None:
            return
        await unload(kind, package_id)

    async def compress_context(
            self,
            session_id: str,
            session: Any = None,
            *,
            return_state: bool = False,
            processor_types: list[str] | None = None,
            request: AgentRequest | None = None,
            # TODO(compact): Reserve instructions until native integration resumes.
            # instructions: str | None = None,
    ) -> dict[str, Any]:
        """主动触发上下文压缩。

        Args:
            session_id: 会话ID
            session: Session 对象（可选）
            processor_types: 可选的上下文压缩处理器白名单
            request: 触发压缩的请求（用于冷启动会话子适配器时加载请求级配置）

        Returns:
            包含压缩结果的字典:
            - result: "busy" | "compressed" | "noop"
            - stats: 压缩成功且前后统计可用时返回压缩统计信息
        """
        adapter = self._adapter
        if adapter is None:
            raise ValueError("Agent adapter not available")
        return await adapter.compress_context(
            session_id=session_id,
            session=session,
            return_state=return_state,
            processor_types=processor_types,
            request=request,
            # instructions=instructions,
        )

    async def get_context_usage(self, session_id: str) -> dict[str, Any]:
        """获取当前上下文窗口占用统计。

        - 上下文窗口总量与当前占用量
        - 系统提示词、对话消息、工具定义各自的 token 消耗
        - 上下文窗口占用百分比

        Args:
            session_id: 会话ID

        Returns:
            包含上下文使用情况统计的字典
        """
        adapter = self._adapter
        if adapter is None:
            raise ValueError("Agent adapter not available")
        return await adapter.get_context_usage(session_id=session_id)

    async def get_context_usage_event(
        self,
        session_id: str,
        *,
        request_id: str,
    ) -> dict[str, Any] | None:
        """Build a local usage event after an out-of-band context change."""
        adapter = self._adapter
        if adapter is None:
            raise ValueError("Agent adapter not available")
        build_event = getattr(adapter, "get_context_usage_event", None)
        if not callable(build_event):
            return None
        return await build_event(session_id=session_id, request_id=request_id)

    async def generate_recap(
        self,
        session_id: str,
        current_mode: str | None = None,
    ) -> dict[str, Any]:
        """生成会话快速回顾（read-only，不修改对话历史）。

        取最近30条消息 → fast model → 1-2句摘要。

        Args:
            session_id: 会话ID
            current_mode: 触发 recap 时的 canonical runtime mode。

        Returns:
            包含 recap 结果的字典:
            - status: "ok" | "no_turn" | "aborted" | "failed"
            - summary: 摘要文本（仅当 status == "ok" 时）
            - error: 错误信息（仅当 status == "failed" 时）
        """
        adapter = self._adapter
        if adapter is None:
            raise ValueError("Agent adapter not available")
        return await adapter.generate_recap(
            session_id=session_id,
            current_mode=current_mode,
        )

    async def compact_partial(
        self,
        session_id: str,
        turn_index: int,
        direction: str = "from",
    ) -> dict[str, Any]:
        """部分对话压缩 — 对指定 turn 之前或之后的消息进行 LLM 摘要。

        Args:
            session_id: 会话ID
            turn_index: 基准 turn 号
            direction: "from" (摘要 turn 及之后) 或 "up_to" (摘要 turn 之前)

        Returns:
            包含压缩结果的字典:
            - status: "ok" | "no_turn" | "failed"
            - summary: 摘要文本（仅当 status == "ok" 时）
            - summarized_count: 被摘要的消息数
            - error: 错误信息（仅当 status == "failed" 时）
        """
        adapter = self._adapter
        if adapter is None:
            raise ValueError("Agent adapter not available")
        return await adapter.compact_partial(
            session_id=session_id,
            turn_index=turn_index,
            direction=direction,
        )

    async def generate_btw_answer(self, session_id: str, question: str) -> dict[str, Any]:
        """回答 /btw 侧问题：独立、无工具、单轮 LLM 查询。

        将最近对话上下文 + 用户问题发送给模型，模型仅基于已有上下文回答，
        不使用工具、不修改对话历史。

        Args:
            session_id: 会话ID
            question: 用户侧问题

        Returns:
            包含 btw 结果的字典:
            - status: "ok" | "no_context" | "failed"
            - answer: 回答文本（仅当 status == "ok" 时）
            - error: 错误信息（仅当 status == "failed" 时）
        """
        adapter = self._adapter
        if adapter is None:
            raise ValueError("Agent adapter not available")
        return await adapter.generate_btw_answer(session_id=session_id, question=question)

    # ---------- 资源清理 ----------

    async def cancel_session_tasks(self, session_id: str) -> None:
        """Cancel and join request tasks without treating idle caches as work."""
        cancel = getattr(self._adapter, "cancel_session_tasks", None)
        if callable(cancel):
            await cancel(session_id)

    async def cleanup_session_runtime(self, session_id: str) -> bool:
        """Release in-memory runtime owned by one session while keeping persisted history."""
        processor_cleaned = await self._session_manager.close_session(session_id)
        await self._close_control_input_executions(session_id)
        adapter = self._adapter
        if adapter is None:
            return processor_cleaned
        cleanup_fn = getattr(adapter, "cleanup_session_adapter", None)
        if not callable(cleanup_fn):
            return processor_cleaned
        adapter_cleaned = bool(await cleanup_fn(session_id))
        return processor_cleaned or adapter_cleaned

    def has_session_runtime(self, session_id: str | None = None) -> bool:
        """Return whether this facade still owns session-scoped runtime."""
        if any(
            session_id is None or service.session_id == session_id
            for service in getattr(self, "_control_input_executions", ())
        ):
            return True
        if self._session_manager.has_session_runtime(session_id):
            return True
        adapter = self._adapter
        if adapter is None:
            return False
        has_runtime = getattr(adapter, "has_session_runtime", None)
        if not callable(has_runtime):
            return True
        if session_id is None:
            return bool(has_runtime())
        return bool(has_runtime(session_id))

    def has_active_goal(self, session_id: str) -> bool:
        """Inspect existing Goal work without creating or attaching a session."""
        checker = getattr(self._adapter, "has_active_goal", None)
        return bool(callable(checker) and checker(session_id))

    async def pending_interactions(self, session_id: str) -> list[dict[str, Any]]:
        """What this Session's paused turn still asks, as the events that asked it."""
        return await self._adapter.pending_interactions(session_id) if self._adapter is not None else []

    def get_session_workspace_paths(self, session_id: str) -> RuntimeWorkspacePaths | None:
        """Inspect an already-bound session without initializing an adapter."""
        getter = getattr(self._adapter, "get_session_workspace_paths", None)
        return getter(session_id) if callable(getter) else None

    def has_auto_permission_session(self, session_id: str | None) -> bool:
        adapter = self._adapter
        checker = getattr(adapter, "has_auto_permission_session", None)
        return bool(callable(checker) and checker(session_id))

    def validate_auto_permission_workspace_request(self, request: AgentRequest) -> None:
        adapter = self._adapter
        validator = getattr(
            adapter, "validate_auto_permission_workspace_request", None
        )
        if callable(validator):
            validator(request)

    async def cancel_inflight_work(
        self,
        log_prefix: str = "[gateway disconnect] ",
        *,
        exclude_session_ids: set[str] | None = None,
    ) -> None:
        """Gateway 与 AgentServer 的 WebSocket 断开时调用：取消 session 流式任务并中止 adapter 内层循环。"""
        protected = set(exclude_session_ids or ())
        await self._session_manager.cancel_all_session_tasks(
            log_prefix,
            exclude_session_ids=protected,
        )
        adapter = self._adapter
        if adapter is None:
            return
        abort_fn = getattr(adapter, "abort_on_gateway_disconnect", None)
        if not callable(abort_fn):
            return
        try:
            await abort_fn(exclude_session_ids=protected)
        except Exception:
            logger.exception("[JiuWenSwarm] adapter.abort_on_gateway_disconnect failed")

    async def cleanup(self) -> None:
        """清理资源，准备销毁实例.

        每次 initialize 重建 agent 时调用。
        不清理记忆数据（记忆数据保留在文件系统中）。
        """
        logger.info("[JiuWenSwarm] cleanup: 清理资源")
        await self._session_manager.close_all_sessions()
        await self._close_control_input_executions()

        if self._adapter is not None:
            try:
                if hasattr(self._adapter, "cleanup"):
                    await self._adapter.cleanup()
            except Exception as e:
                logger.warning("[JiuWenSwarm] Adapter cleanup failed: %s", e)
                # Keep the exact owner available for a retry. A failed child
                # cleanup can still hold SDK tasks and Kernel leases.
                raise
            self._adapter = None

        logger.info("[JiuWenSwarm] cleanup: 完成")

    @staticmethod
    async def _resolve_runtime_binding_for_request(
        adapter: AgentAdapter,
        request: AgentRequest,
        session_id: str,
    ) -> dict[str, Any] | None:
        """Resolve one chat's runtime before any session-child side effects."""
        if request.req_method is not ReqMethod.CHAT_SEND:
            # Stamp absence so deep-adapter paths can getattr safely.
            request.trusted_runtime_binding = None
            return None
        resolver = getattr(adapter, "resolve_runtime_binding", None)
        if not callable(resolver):
            request.trusted_runtime_binding = None
            return None
        params = request.params if isinstance(request.params, dict) else {}
        runtime_binding = resolver(session_id, params)
        if inspect.isawaitable(runtime_binding):
            runtime_binding = await runtime_binding
        request.trusted_runtime_binding = runtime_binding
        return runtime_binding


    async def _stream_control_input(
        self, request: AgentRequest
    ) -> AsyncIterator[AgentResponseChunk]:
        """Delegate continuation execution and persistence to its owned service."""
        _validate_application_channel(request)
        from jiuwenswarm.agents.harness.common.rails.interrupt.interrupt_helpers import (
            is_subagent_approval_answer,
        )

        params = request.params if isinstance(request.params, dict) else {}
        if is_subagent_approval_answer(params, request.channel_id):
            adapter = self._ensure_adapter(**self._adapter_kwargs_for_request(request))
            session_id = self._session_manager.get_session_id(request.session_id)
            response = await adapter.handle_user_answer(request)
            if response.payload.get("resolved") is True:
                await _persist_ask_user_answer_history(request, session_id, params)
            yield AgentResponseChunk(
                request_id=request.request_id,
                channel_id=request.channel_id,
                payload={"event_type": "runtime.accepted", **response.payload},
                metadata=response.metadata,
                is_complete=False,
            )
            return

        from jiuwenswarm.server.runtime.agent_adapter.control_input_execution import (
            ControlInputExecutionService,
            ControlInputPorts,
        )

        service = ControlInputExecutionService(self, request, ControlInputPorts(
            is_interrupt_resume_payload=is_interrupt_resume_payload,
            restore_equipment=restore_chat_send_equipment_params,
            compute_mcp_needed=compute_chat_send_mcp_needed,
            persist_answer=_persist_ask_user_answer_history,
            run_history_io=_run_history_io,
            append_history_record=append_history_record,
            decorate_web=_with_web_agent_template_metadata,
            decorate_heartbeat=_with_heartbeat_history_metadata,
            decorate_cross_session=_with_cross_session_history_metadata,
            resolve_final_timestamp=_resolve_final_record_timestamp,
            person_drove_turn=_person_drove_turn,
            complete_history_request=_complete_history_request,
            session_message_owns_completion=_session_message_owns_completion,
            await_history_receipt=_await_history_receipt,
        ))
        owners = getattr(self, "_control_input_executions", None)
        if owners is None:
            owners = self._control_input_executions = set()
        owners.add(service)
        try:
            async with aclosing(service.run()) as stream:
                async for chunk in stream:
                    yield chunk
        finally:
            if service.closed:
                owners.discard(service)





def __getattr__(name: str):
    if name == "package_manager":
        from jiuwenswarm.server.runtime import extension_package_manager

        return extension_package_manager
    raise AttributeError(name)


def _validate_permission_card_alias(request_id: str, answers: list[dict]) -> bool:
    """Return whether an answer carries a valid deprecated Smart card alias."""

    from jiuwenswarm.agents.harness.common.rails.permissions.root_permission_queue import (
        RootPermissionQueueError,
    )

    for answer in answers:
        if not isinstance(answer, dict) or "card_id" not in answer:
            continue
        if len(answers) != 1:
            raise RootPermissionQueueError("permission_queue_one_answer_required")
        raw_card_id = answer["card_id"]
        if not isinstance(raw_card_id, str):
            raise RootPermissionQueueError("permission_card_alias_invalid")
        card_id = raw_card_id.strip()
        if not card_id or len(card_id) > 512:
            raise RootPermissionQueueError("permission_card_alias_invalid")
        if card_id != request_id:
            raise RootPermissionQueueError("permission_card_alias_conflict")
        return True
    return False


