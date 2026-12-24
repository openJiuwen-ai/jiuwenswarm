# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Delayed-commit gate for gateway content-moderation blocks.

Each ReAct round — the user message (when the round starts a turn), the
assistant message and its tool results — is staged as *pending* until the next
model call passes the gateway.  The next call is the verification: when it
succeeds the pending round becomes *committed*; when it is rejected by content
moderation the pending round is the offending increment, so it is dropped and
the task ends.

Only the same-model, stable-gateway case is covered: a committed prefix has
already been accepted by the same gateway, so the only suspect content is the
pending round.  The gate never retries; it does not probe ahead of the call and
does not search history.
"""

from __future__ import annotations

from typing import Any

from openjiuwen.core.common.logging import logger
from openjiuwen.core.single_agent.rail.base import AgentCallbackContext
from openjiuwen.harness.rails.base import DeepAgentRail

from jiuwenswarm.agents.harness.common.moderation_detection import (
    is_canned_moderation_refusal,
    is_output_moderation_block,
    moderation_error_kind,
)
from jiuwenswarm.agents.harness.common.rails.context_overflow_recovery_rail import (
    ContextOverflowRecoveryRail,
)
from jiuwenswarm.server.runtime.session.moderation_state import (
    ModerationState,
    content_fingerprint,
    load_moderation_state,
    mark_content_excluded,
    mark_final_request_ids_excluded,
    mark_request_ids_excluded,
    mark_tool_calls_excluded,
    mark_user_request_ids,
    normalize_message_content,
    save_moderation_state,
)

MODERATION_COMMIT_NOTICE = (
    "检测到内容触发内容安全策略，本轮已终止，相关内容不会进入上下文。"
    "请调整问题后重试，或新建会话继续。"
)

_EXTRA_COMMITTED_COUNT = "_moderation_committed_count"
_EXTRA_COMMIT_TARGET = "_moderation_commit_target"
_EXTRA_HANDLED = "_content_moderation_commit_handled"
_EXTRA_PENDING_REFS = "_moderation_pending_refs"

# Producer request id attached to assistant responses so a later drop can skip
# exactly that request's history records.
_MESSAGE_REQUEST_ID_KEY = "_moderation_request_id"
# openjiuwen assigns this metadata key to every context message and keeps it on
# messages that survive compression; compaction summaries get a fresh id.
_CONTEXT_MESSAGE_ID_KEY = "context_message_id"
_COMPRESS_LEVEL_KEY = "compress_level"

_USER_ROLES = frozenset({"user", "human"})
_ASSISTANT_ROLE = "assistant"
_TOOL_ROLE = "tool"


def _role(message: Any) -> str:
    return str(getattr(message, "role", "") or "").lower()


def _message_text(message: Any) -> str:
    return normalize_message_content(getattr(message, "content", None))


def _tool_call_ids(message: Any) -> list[str]:
    ids: list[str] = []
    for tool_call in getattr(message, "tool_calls", None) or []:
        if isinstance(tool_call, dict):
            tc_id = tool_call.get("id")
        else:
            tc_id = getattr(tool_call, "id", None)
        if isinstance(tc_id, str) and tc_id:
            ids.append(tc_id)
    return ids


def _message_metadata(message: Any) -> dict[str, Any]:
    metadata = getattr(message, "metadata", None)
    return metadata if isinstance(metadata, dict) else {}


def _message_token(message: Any) -> str:
    token = _message_metadata(message).get(_CONTEXT_MESSAGE_ID_KEY)
    if isinstance(token, str) and token:
        return f"ctx:{token}"
    return f"obj:{id(message)}"


def _message_request_id(message: Any) -> str:
    value = _message_metadata(message).get(_MESSAGE_REQUEST_ID_KEY)
    return str(value or "").strip()


def _is_summary_message(message: Any) -> bool:
    return _message_metadata(message).get(_COMPRESS_LEVEL_KEY) is not None


def _message_fingerprint(message: Any) -> str:
    """Fingerprint of one message for locating the committed boundary."""
    role = _role(message)
    text = _message_text(message)
    if not text and role == _ASSISTANT_ROLE:
        reasoning = getattr(message, "reasoning_content", None)
        if isinstance(reasoning, str) and reasoning.strip():
            return content_fingerprint("assistant_reasoning", reasoning)
    return content_fingerprint(role, text)


class ContentModerationCommitRail(DeepAgentRail):
    """Stage each ReAct round; commit it only after the next call passes.

    Priority 95 runs after ``ContextOverflowRecoveryRail`` (100) so overflow
    keeps its own recovery path, and before ``FlashTodoRail`` (90) so the
    canned-refusal notice sees an already-handled context.
    """

    priority = 95
    inherit_to_subagents = False

    def __init__(self, *, notice: str = MODERATION_COMMIT_NOTICE) -> None:
        super().__init__()
        self._notice = notice

    # ------------------------------------------------------------------
    # before_model_call: resolve the committed boundary for this call
    # ------------------------------------------------------------------

    async def before_model_call(self, ctx: AgentCallbackContext) -> None:
        try:
            messages = self._context_messages(ctx)
            if messages is None:
                return
            state = self._load_state(ctx)
            dirty = self._remember_user_request_ids(ctx, state, messages)
            committed = self._resolve_committed_count(state, messages)
            if self._prune_user_request_ids(state, messages, committed):
                dirty = True
            target = self._commit_target(messages, committed)
            ctx.extra[_EXTRA_COMMITTED_COUNT] = committed
            ctx.extra[_EXTRA_COMMIT_TARGET] = target
            ctx.extra[_EXTRA_PENDING_REFS] = list(messages[committed:])
            if dirty:
                self._save_state(ctx, state)
        except Exception:  # noqa: BLE001 - boundary bookkeeping must not break the call
            logger.warning(
                "[ContentModerationCommit] prepare boundary failed", exc_info=True
            )

    # ------------------------------------------------------------------
    # after_model_call: verify the pending round, or drop it on a block
    # ------------------------------------------------------------------

    async def after_model_call(self, ctx: AgentCallbackContext) -> None:
        if getattr(ctx, "exception", None) is not None:
            return
        response = getattr(getattr(ctx, "inputs", None), "response", None)
        if response is None:
            return
        self._tag_response_request_id(ctx, response)
        # Explicit output-side signal wins: the input already passed, so only
        # this output is discarded.
        if is_output_moderation_block(response):
            self._commit_pending(ctx)
            self._finish(ctx, response=response, reason="output_block")
            return
        if is_canned_moderation_refusal(response):
            self._drop_pending(ctx, response=response, reason="canned_refusal")
            return
        self._commit_pending(ctx)

    # ------------------------------------------------------------------
    # on_model_exception: a moderation error proves the pending round dirty
    # ------------------------------------------------------------------

    async def on_model_exception(self, ctx: AgentCallbackContext) -> None:
        exc = getattr(ctx, "exception", None)
        if exc is None:
            return
        try:
            if ContextOverflowRecoveryRail._is_context_overflow_error(exc):
                return
        except Exception:  # noqa: BLE001 - overflow check is best-effort here
            logger.debug("[ContentModerationCommit] overflow check failed", exc_info=True)
        kind = moderation_error_kind(exc)
        if kind == "output":
            self._commit_pending(ctx)
            self._finish(ctx, response=None, reason="output_moderation_error")
            return
        if kind != "input":
            return
        # The exception wrapper re-raises unless a retry is requested; ask for
        # one and let the before hook consume the force-finish request on the
        # next iteration without calling the model again.
        self._drop_pending(ctx, response=None, reason="moderation_error", defer_finish=True)

    # ------------------------------------------------------------------
    # commit / drop
    # ------------------------------------------------------------------

    def _commit_pending(self, ctx: AgentCallbackContext) -> None:
        messages = self._context_messages(ctx)
        if messages is None:
            return
        state = self._load_state(ctx)
        committed = self._relocate_committed(ctx, messages)
        target = self._commit_target(messages, committed)
        if (
            _EXTRA_PENDING_REFS not in ctx.extra
            and messages
            and _role(messages[-1]) == _ASSISTANT_ROLE
        ):
            target = max(committed, len(messages) - 1)
        target = max(committed, min(int(target), len(messages)))
        fingerprint = _message_fingerprint(messages[target - 1]) if target > 0 else ""
        if (
            state.initialized
            and target == state.committed_count
            and fingerprint == state.committed_last_fingerprint
        ):
            return
        self._prune_user_request_ids(state, messages, target)
        state.initialized = True
        state.committed_count = target
        state.committed_last_fingerprint = fingerprint
        self._save_state(ctx, state)

    def _drop_pending(
        self,
        ctx: AgentCallbackContext,
        *,
        response: Any,
        reason: str,
        defer_finish: bool = False,
    ) -> None:
        messages = self._context_messages(ctx) or []
        state = self._load_state(ctx)
        committed_old = ctx.extra.get(_EXTRA_COMMITTED_COUNT)
        if not isinstance(committed_old, int):
            committed_old = self._resolve_committed_count(state, messages)
        committed = self._relocate_committed(ctx, messages, fallback=committed_old)
        committed = max(0, min(int(committed), len(messages)))
        dropped = messages[committed:]
        self._record_dropped(
            state, dropped, current_request_id=self._request_id(ctx)
        )
        state.initialized = True
        state.committed_count = committed
        state.committed_last_fingerprint = (
            _message_fingerprint(messages[committed - 1]) if committed > 0 else ""
        )
        self._save_state(ctx, state)
        if dropped:
            self._truncate_context(ctx, messages[:committed])
        if defer_finish:
            # The model call raised: force-finish is honoured only after the
            # retry wrapper re-enters its before hook.
            ctx.extra[_EXTRA_HANDLED] = True
            ctx.request_force_finish({"output": self._notice, "result_type": "answer"})
            ctx.request_retry(delay_seconds=0)
            logger.info("[ContentModerationCommit] task finished (reason=%s)", reason)
        else:
            self._finish(ctx, response=response, reason=reason)
        logger.warning(
            "[ContentModerationCommit] dropped %d message(s) after committed index %d (reason=%s)",
            len(dropped),
            committed,
            reason,
        )

    def _finish(
        self,
        ctx: AgentCallbackContext,
        *,
        response: Any,
        reason: str,
    ) -> None:
        self._record_blocked_response(ctx, response)
        if response is not None:
            try:
                response.content = self._notice
                if hasattr(response, "tool_calls"):
                    response.tool_calls = []
                if hasattr(response, "reasoning_content"):
                    response.reasoning_content = None
                if hasattr(response, "finish_reason"):
                    response.finish_reason = "stop"
            except Exception:  # noqa: BLE001
                logger.warning(
                    "[ContentModerationCommit] replace response failed", exc_info=True
                )
        ctx.extra[_EXTRA_HANDLED] = True
        ctx.request_force_finish({"output": self._notice, "result_type": "answer"})
        logger.info("[ContentModerationCommit] task finished (reason=%s)", reason)

    # ------------------------------------------------------------------
    # boundary helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _commit_target(messages: list[Any], committed: int) -> int:
        """End index of the round verified by the call that is about to run.

        A trailing user message starts a new round and is not verified until
        the following call; everything before it is a complete round.
        """
        if not messages:
            return 0
        if _role(messages[-1]) in _USER_ROLES:
            return max(committed, len(messages) - 1)
        return len(messages)

    @staticmethod
    def _last_round_start(messages: list[Any]) -> int:
        """Index where the last unverified round starts.

        The last assistant output has not been verified by a later model call
        yet, so it belongs to the pending round even when a new user message
        follows it.
        """
        for index in range(len(messages) - 1, -1, -1):
            if _role(messages[index]) == _ASSISTANT_ROLE:
                return index
        return 0

    @classmethod
    def _resolve_committed_count(cls, state: ModerationState, messages: list[Any]) -> int:
        if not messages:
            return 0
        count = max(0, int(state.committed_count or 0))
        fingerprint = str(state.committed_last_fingerprint or "")
        if state.initialized:
            if count == 0 and not fingerprint:
                return 0
            if 0 < count <= len(messages) and fingerprint:
                if _message_fingerprint(messages[count - 1]) == fingerprint:
                    return count
        if fingerprint:
            for index in range(len(messages) - 1, -1, -1):
                if _message_fingerprint(messages[index]) == fingerprint:
                    return index + 1
        # No usable boundary (cold start or compaction): treat the last round
        # as pending.
        return cls._last_round_start(messages)

    @staticmethod
    def _relocate_committed(
        ctx: AgentCallbackContext,
        messages: list[Any],
        *,
        fallback: int | None = None,
    ) -> int:
        """Locate the committed boundary in the current (possibly compacted) context.

        Compression (for example RoundLevelCompressor) runs inside
        ``get_context_window`` after ``before_model_call`` and may replace the
        committed prefix with summaries.  The old index then points at the
        wrong place or past the end of the list.  Pending messages that survive
        keep their openjiuwen ``context_message_id``; the first survivor marks
        the new boundary.  If the first pending message was compressed away the
        summary may contain pending content, so the safe boundary is zero.
        """
        fallback_value = ctx.extra.get(_EXTRA_COMMITTED_COUNT)
        if fallback is None:
            fallback = fallback_value if isinstance(fallback_value, int) else 0
        fallback = max(0, min(int(fallback), len(messages)))
        pending = ctx.extra.get(_EXTRA_PENDING_REFS)
        if not isinstance(pending, list) or not pending:
            return fallback
        first_pending_token = _message_token(pending[0])
        for index, message in enumerate(messages):
            if _message_token(message) == first_pending_token:
                return index
        return 0

    @staticmethod
    def _record_dropped(
        state: ModerationState,
        dropped: list[Any],
        *,
        current_request_id: str = "",
    ) -> None:
        entries: list[tuple[str, Any, str]] = []
        tool_call_ids: list[str] = []
        user_request_ids: list[str] = []
        final_request_ids: list[str] = []
        dropped_user = False

        # Tool results share their call id with the assistant message that
        # produced them; build the id -> producer request map first.
        tool_request_map: dict[str, str] = {}
        for message in dropped:
            if _role(message) != _ASSISTANT_ROLE:
                continue
            producer = _message_request_id(message)
            if not producer:
                continue
            for tc_id in _tool_call_ids(message):
                tool_request_map[tc_id] = producer

        for message in dropped:
            role = _role(message)
            text = _message_text(message)
            producer = _message_request_id(message)
            call_ids = _tool_call_ids(message)
            tool_call_ids.extend(call_ids)
            if role == _TOOL_ROLE:
                tc_id = getattr(message, "tool_call_id", None)
                if isinstance(tc_id, str) and tc_id:
                    tool_call_ids.append(tc_id)
                    if not producer:
                        producer = tool_request_map.get(tc_id, "")
                # Tool results are excluded by exact tool_call_id; their text
                # hash would over-delete identical results in other rounds.
                continue
            if role == _ASSISTANT_ROLE:
                if text:
                    entries.append((role, text, producer))
                if not call_ids and producer:
                    final_request_ids.append(producer)
                reasoning = getattr(message, "reasoning_content", None)
                if isinstance(reasoning, str) and reasoning.strip():
                    entries.append(("assistant_reasoning", reasoning, producer))
                if _is_summary_message(message) and text:
                    entries.append(("user", text, producer))
                continue
            if role in _USER_ROLES:
                dropped_user = True
                if not producer:
                    producer = state.user_request_ids.get(_message_fingerprint(message), "")
                if producer:
                    user_request_ids.append(producer)
                if text:
                    entries.append((role, text, producer))
                if _is_summary_message(message) and text:
                    entries.append(("assistant", text, producer))
                continue
            if text:
                entries.append((role, text, producer))

        if dropped_user and current_request_id:
            # The pending slice is contiguous, so any dropped user message means
            # the current request's own user record is also in the dropped round.
            user_request_ids.append(current_request_id)
        mark_content_excluded(state, entries)
        mark_tool_calls_excluded(state, tool_call_ids)
        mark_request_ids_excluded(state, user_request_ids)
        mark_final_request_ids_excluded(state, final_request_ids)

    @staticmethod
    def _record_blocked_response(
        ctx: AgentCallbackContext,
        response: Any,
    ) -> None:
        """Exclude the blocked output of *current request* from history rebuild."""
        request_id = ContentModerationCommitRail._request_id(ctx)
        state = ContentModerationCommitRail._load_state_static(ctx)
        if request_id:
            mark_final_request_ids_excluded(state, [request_id])
        if response is not None:
            tool_call_ids = _tool_call_ids(response)
            if tool_call_ids:
                mark_tool_calls_excluded(state, tool_call_ids)
        ContentModerationCommitRail._save_state_static(ctx, state)

    @staticmethod
    def _request_id(ctx: AgentCallbackContext) -> str:
        extra = getattr(ctx, "extra", None)
        run_context = extra.get("run_context") if isinstance(extra, dict) else None
        if run_context is None:
            run_context = getattr(getattr(ctx, "inputs", None), "run_context", None)
        if isinstance(run_context, dict):
            run_extra = run_context.get("extra")
        else:
            run_extra = getattr(run_context, "extra", None)
        if not isinstance(run_extra, dict):
            return ""
        return str(run_extra.get("request_id") or "").strip()

    @staticmethod
    def _tag_response_request_id(ctx: AgentCallbackContext, response: Any) -> None:
        request_id = ContentModerationCommitRail._request_id(ctx)
        if not request_id:
            return
        metadata = getattr(response, "metadata", None)
        if not isinstance(metadata, dict):
            try:
                metadata = {}
                response.metadata = metadata
            except Exception:  # noqa: BLE001
                return
        metadata[_MESSAGE_REQUEST_ID_KEY] = request_id

    @classmethod
    def _remember_user_request_ids(
        cls,
        ctx: AgentCallbackContext,
        state: ModerationState,
        messages: list[Any],
    ) -> bool:
        """Map the trailing user message(s) to the request that sent them.

        History stores user messages in display form, so the model-side
        fingerprint alone cannot locate a dropped user record; the request id
        bridges the two sides.
        """
        request_id = cls._request_id(ctx)
        if not request_id:
            return False
        entries: list[tuple[str, str]] = []
        for message in reversed(messages):
            if _role(message) not in _USER_ROLES:
                break
            entries.append((_message_fingerprint(message), request_id))
        return bool(mark_user_request_ids(state, entries))

    @staticmethod
    def _prune_user_request_ids(
        state: ModerationState,
        messages: list[Any],
        start_index: int,
    ) -> bool:
        """Keep only mappings for user messages that may still be dropped."""
        if not state.user_request_ids:
            return False
        pending = {
            _message_fingerprint(message)
            for message in messages[max(0, start_index):]
            if _role(message) in _USER_ROLES
        }
        changed = False
        for fingerprint in list(state.user_request_ids):
            if fingerprint not in pending:
                state.user_request_ids.pop(fingerprint, None)
                changed = True
        return changed

    @staticmethod
    def _truncate_context(ctx: AgentCallbackContext, messages: list[Any]) -> None:
        set_messages = getattr(getattr(ctx, "context", None), "set_messages", None)
        if not callable(set_messages):
            return
        try:
            set_messages(list(messages))
        except Exception:  # noqa: BLE001
            logger.warning("[ContentModerationCommit] truncate context failed", exc_info=True)

    @staticmethod
    def _context_messages(ctx: AgentCallbackContext) -> list[Any] | None:
        context = getattr(ctx, "context", None)
        get_messages = getattr(context, "get_messages", None)
        if not callable(get_messages):
            return None
        try:
            return list(get_messages())
        except Exception:  # noqa: BLE001
            logger.warning("[ContentModerationCommit] read context messages failed", exc_info=True)
            return None

    # ------------------------------------------------------------------
    # state access
    # ------------------------------------------------------------------

    @staticmethod
    def _state_scope(ctx: AgentCallbackContext) -> str:
        """Team members share the product session id; key their state per member."""
        session = getattr(ctx, "session", None)
        team_scope = getattr(session, "_team_cache_scope", None)
        if isinstance(team_scope, (tuple, list)) and len(team_scope) >= 2:
            agent_id = str(team_scope[1] or "").strip()
            if agent_id:
                return agent_id
        source = getattr(session, "_source_metadata", None)
        if isinstance(source, dict) and source.get("source_team_id"):
            agent_id = str(source.get("source_agent_id") or "").strip()
            if agent_id:
                return agent_id
        return ""

    @staticmethod
    def _session_id(ctx: AgentCallbackContext) -> str:
        session = getattr(ctx, "session", None)
        get_session_id = getattr(session, "get_session_id", None)
        if callable(get_session_id):
            try:
                value = str(get_session_id() or "").strip()
                if value:
                    return value
            except Exception:  # noqa: BLE001
                logger.debug("[ContentModerationCommit] read session id failed", exc_info=True)
        context = getattr(ctx, "context", None)
        get_context_session_id = getattr(context, "session_id", None)
        if callable(get_context_session_id):
            try:
                return str(get_context_session_id() or "").strip()
            except Exception:  # noqa: BLE001
                logger.debug(
                    "[ContentModerationCommit] read context session id failed", exc_info=True
                )
        return ""

    @classmethod
    def _load_state_static(cls, ctx: AgentCallbackContext) -> ModerationState:
        session_id = cls._session_id(ctx)
        if not session_id:
            return ModerationState()
        try:
            return load_moderation_state(session_id, scope=cls._state_scope(ctx))
        except Exception:  # noqa: BLE001 - state IO must not break the turn
            logger.warning("[ContentModerationCommit] load state failed", exc_info=True)
            return ModerationState()

    def _load_state(self, ctx: AgentCallbackContext) -> ModerationState:
        return self._load_state_static(ctx)

    @classmethod
    def _save_state_static(cls, ctx: AgentCallbackContext, state: ModerationState) -> None:
        session_id = cls._session_id(ctx)
        if not session_id:
            return
        try:
            save_moderation_state(session_id, state, scope=cls._state_scope(ctx))
        except Exception:  # noqa: BLE001
            logger.warning("[ContentModerationCommit] save state failed", exc_info=True)

    def _save_state(self, ctx: AgentCallbackContext, state: ModerationState) -> None:
        self._save_state_static(ctx, state)


__all__ = [
    "MODERATION_COMMIT_NOTICE",
    "ContentModerationCommitRail",
]
