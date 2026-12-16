"""Jiuwen Web RPC for short-window realtime audio-video Q&A."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import json
import logging
import os
import re
from pathlib import Path
from typing import Any

from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.common.paths import get_user_workspace_dir
from jiuwenswarm.common.utils import append_jsonl_log
from jiuwenswarm.extensions.video_duplex.backend.error_details import duplex_failure
from jiuwenswarm.common.multimodal_models import MultimodalError
from jiuwenswarm.extensions.video_duplex.backend import (
    settings,
    video_search,
)
from jiuwenswarm.extensions.video_duplex.backend.realtime_tools import qwen_omni_tools
from jiuwenswarm.server.runtime.video_task.files import normalize_file_items

from .realtime_gateway import get_provider
from .task_adapter import task_agent_query

logger = logging.getLogger(__name__)


_CONVERSATION_EVENT_KINDS = {
    "user",
    "assistant",
    "reasoning",
    "tool_call",
    "tool_result",
    "file",
}


_REALTIME_TELEMETRY_EVENT = re.compile(
    r"^(?:realtime|qwen|search_result|barge_in|task_trace)_[a-z0-9_]{1,80}$"
)
_REALTIME_TELEMETRY_FIELDS = {
    "event", "client_time", "level", "peak_level", "threshold",
    "noise_floor", "speech_ms", "assistant_playing", "response_active", "reason",
    "source", "frame_count", "model", "provider", "url", "code", "message",
    "client_build", "job_id", "search_session_id", "question",
    "query", "result", "realtime_answer", "turn_id", "attempt",
    "decision", "response_chars", "context_job_count", "context_chars",
    "name", "call_id", "text", "transcript", "has_transcript",
    "speech_epoch", "tts_generation", "resumed_text_chars", "text_chars",
    "transcript_chars", "user_speech_active", "response_generation",
    "current_generation", "stream_id", "streamed", "cooldown_ms",
    "rate_limit_strikes", "frame_interval_ms", "request_kind", "audio_append_sequence",
    "image_append_sequence", "has_deferred_image", "response_id",
    "audio_level", "speech_threshold", "cancel_event_sent",
    "replacing_pending_prompt", "instruction_chars", "frame_time_range",
    "audio_sequence", "image_sequence", "error_type", "raw_event",
    "speech_probability",
    "queued_count", "result_kind", "brief_chars",
    "latency_ms", "inference_ms", "wait_ms", "dropped_chunks",
    "rpc_request_id", "action", "before_job_id", "queue_version", "sequence",
    "status", "queue_position", "stored_status", "stored_sequence",
    "stored_queue_version", "stored_queue_position", "output_chars", "item_id",
}


def _append_jsonl(path: Path, event: dict[str, Any]) -> None:
    try:
        append_jsonl_log(path, event)
    except Exception:
        logger.warning("Could not write full-duplex diagnostics", exc_info=True)


_VERBOSE_REALTIME_EVENTS = {
    "realtime_vad_candidate_rejected", "realtime_provider_vad",
    "realtime_audio_blocked_during_speech", "realtime_tool_result_waiting",
    "search_result_duplicate_ignored",
}
_CONTENT_FIELDS = {
    "instruction", "question", "query", "text", "text_preview", "transcript",
    "raw_transcript", "response", "delegation", "raw_content", "model_raw_content",
    "result", "realtime_answer",
}


def _append_realtime_log(source: str, event: dict[str, Any]) -> None:
    """Keep one bounded diagnostic copy; conversation history owns the full text."""
    debug = logger.isEnabledFor(logging.DEBUG)
    name = str(event.get("event") or event.get("stage") or event.get("outcome") or source)
    failed = bool(event.get("error")) or "fail" in name or "error" in name
    if name in _VERBOSE_REALTIME_EVENTS and not debug and not failed:
        return

    def compact(value: Any) -> Any:
        if isinstance(value, dict):
            result = {}
            for key, item in value.items():
                if key in _CONTENT_FIELDS and isinstance(item, str):
                    result[key + "_chars"] = len(item)
                    if debug or (failed and key in {"raw_content", "model_raw_content"}):
                        result[key] = item[:2_000]
                elif key in {"search_job", "queue_management"} and isinstance(item, dict):
                    from jiuwenswarm.server.runtime.video_task.diagnostics import receipt_state

                    result[key] = receipt_state(item)
                else:
                    result[key] = compact(item)
            return result
        if isinstance(value, list):
            return [compact(item) for item in value[:100]]
        if isinstance(value, str):
            return value[:8_000]
        return value

    record = {
        "server_time": datetime.now(timezone.utc).isoformat(),
        **compact(event),
        "component": source,
        "event": name,
    }
    _append_jsonl(get_user_workspace_dir() / "logs" / "duplex-realtime.jsonl", record)


def _append_realtime_telemetry(event: dict[str, Any]) -> None:
    _append_realtime_log("telemetry", event)


def _append_realtime_session_log(event: dict[str, Any]) -> None:
    _append_realtime_log("session", event)


def _append_realtime_error_log(event: dict[str, Any]) -> None:
    _append_realtime_log("realtime_error", event)


def _append_video_event_log(event: dict[str, Any]) -> None:
    _append_realtime_log("video", event)



def _video_live_mode() -> str:
    return "realtime"


def video_duplex_enabled() -> bool:
    return (os.getenv("VIDEO_DUPLEX_ENABLED") or "true").strip().casefold() not in {
        "0",
        "false",
        "no",
        "off",
    }


def register_video_live_handler(
    channel: Any,
    *,
    agent_client: Any = None,
    normalize_media_attachments: Any = None,
) -> video_search.VideoSearchManager:
    search_manager = video_search.VideoSearchManager(
        channel,
        agent_client,
        normalize_media_attachments=normalize_media_attachments,
        # Resolve the logger at execution time so runtime/test overrides remain effective.
        log_event=lambda event: _append_video_event_log(event),
    )

    from .realtime_context import ContextRestoreExpired, RealtimeContextRestorer

    context_restorer = RealtimeContextRestorer(search_manager)

    async def _realtime_config(ws, req_id, params, session_id):
        del session_id
        try:
            restored = await context_restorer.prepare(ws, str((params or {}).get("search_session_id") or "").strip())
        except Exception as exc:
            await channel.send_response(
                ws, req_id, ok=False,
                error=duplex_failure(exc, stage="会话上下文恢复", request_id=req_id),
                code="CONTEXT_RESTORE_FAILED",
            )
            return
        context_payload = {"context_restore": restored} if restored else {}
        try:
            provider = settings.realtime_provider()
            image_input_enabled = settings.image_input_enabled()
            adapter = get_provider(provider)
            config = adapter.connection_settings()
            url, model, voice = adapter.PROXY_PATH, config["model"], config["voice"]
            if hasattr(adapter, "issue_url"):
                scope = str((params or {}).get("search_session_id") or "").strip()
                language = settings.reply_language()
                instruction = {
                    "en": "Reply in English.", "zh-CN": "Reply in Simplified Chinese.",
                    "match": "Reply in the user’s language.",
                }[language]
                instructions = "\n".join(filter(None, (
                    "When the user asks for background work, call jiuwen_delegate. Report its actual result.",
                    instruction, (restored or {}).get("instructions"),
                )))
                url = await adapter.issue_url(search_manager, ws, scope, instructions)
        except (ValueError, KeyError, MultimodalError) as exc:
            await channel.send_response(
                ws,
                req_id,
                ok=False,
                error=str(exc),
                code="VIDEO_CONFIG_ERROR",
            )
            return
        tools = [] if hasattr(adapter, "issue_url") else qwen_omni_tools(queue_manager=True)
        await channel.send_response(
            ws,
            req_id,
            ok=True,
            payload={
                "provider": provider,
                "url": url,
                "model": model,
                "voice": voice,
                "tools": tools,
                "reply_language": settings.reply_language(),
                "image_input_enabled": image_input_enabled,
                **context_payload,
            },
        )

    async def _realtime_telemetry(ws, req_id, params, session_id):
        event_name = str(params.get("event") or "").strip() if isinstance(params, dict) else ""
        # Older clients may still send shared diagnostics under the Qwen prefix.
        if event_name.startswith("qwen_"):
            event_name = "realtime_error" if event_name == "qwen_realtime_error" else "realtime_" + event_name[5:]
        if not _REALTIME_TELEMETRY_EVENT.fullmatch(event_name):
            await channel.send_response(
                ws, req_id, ok=False, error="unsupported telemetry event", code="BAD_REQUEST"
            )
            return
        allowed: dict[str, Any] = {"session_id": session_id}
        for key, value in params.items():
            if key not in _REALTIME_TELEMETRY_FIELDS:
                continue
            if isinstance(value, (str, int, float, bool)):
                allowed[key] = value
        if event_name == "realtime_tool_call_invalid":
            arguments = params.get("arguments")
            if isinstance(arguments, dict):
                arguments = json.dumps(arguments, ensure_ascii=False)
            if isinstance(arguments, str):
                allowed["arguments"] = arguments[:2_000]
        allowed["event"] = event_name
        for key in ("question", "query", "text", "transcript"):
            if isinstance(allowed.get(key), str):
                allowed[key] = allowed[key][:1_000]
        for key in ("result", "realtime_answer"):
            if isinstance(allowed.get(key), str):
                allowed[key] = allowed[key][:50_000]
        if event_name.startswith("task_trace_"):
            from jiuwenswarm.server.runtime.video_task.diagnostics import trace_task

            if event_name.startswith("task_trace_") and isinstance(params.get("jobs"), list):
                allowed["jobs"] = []
                task_fields = ("job_id", "status", "sequence", "queue_position", "queue_version")
                for job in params["jobs"][:100]:
                    if not isinstance(job, dict):
                        continue
                    allowed["jobs"].append({
                        key: job.get(key) for key in task_fields
                        if isinstance(job.get(key), (str, int, float, bool))
                    })
            trace_task(event_name, **{key: value for key, value in allowed.items() if key != "event"})
        elif event_name == "realtime_error":
            await asyncio.to_thread(_append_realtime_error_log, allowed)
        elif event_name in {
            "realtime_answer_final",
            "search_result_received",
            "search_result_duplicate_ignored",
            "search_result_queued",
            "search_result_queue_failed",
            "search_result_dispatched",
            "search_result_answered",
            "search_result_response_interrupted",
            "search_result_response_empty",
        }:
            allowed["stage"] = event_name
            await asyncio.to_thread(_append_video_event_log, allowed)
        elif event_name.startswith("realtime_"):
            await asyncio.to_thread(_append_realtime_session_log, allowed)
        else:
            allowed["server_time"] = datetime.now(timezone.utc).isoformat()
            await asyncio.to_thread(_append_realtime_telemetry, allowed)
        await channel.send_response(ws, req_id, ok=True, payload={"logged": True})

    async def _append_conversation(ws, req_id, params, session_id):
        from agent_gateway.channel_manager.web.web_connect import WebChannel

        del session_id
        visible_session_id = str(params.get("session_id") or "").strip()
        event_id = str(params.get("event_id") or "").strip()
        kind = str(params.get("kind") or "").strip().lower()
        if not visible_session_id or visible_session_id == "new":
            await channel.send_response(
                ws,
                req_id,
                ok=False,
                code="SESSION_NOT_READY",
                error="A persisted session is required before appending Full-duplex history.",
            )
            return
        if not event_id or len(event_id) > 160:
            await channel.send_response(
                ws,
                req_id,
                ok=False,
                code="INVALID_EVENT_ID",
                error="event_id is required and must not exceed 160 characters.",
            )
            return
        if kind not in _CONVERSATION_EVENT_KINDS:
            await channel.send_response(
                ws,
                req_id,
                ok=False,
                code="INVALID_EVENT_KIND",
                error="Unsupported Full-duplex conversation event kind.",
            )
            return

        raw_timestamp = params.get("timestamp")
        try:
            timestamp = float(raw_timestamp)
        except (TypeError, ValueError):
            timestamp = datetime.now(timezone.utc).timestamp()
        if timestamp <= 0:
            timestamp = datetime.now(timezone.utc).timestamp()

        content = str(params.get("content") or "")
        if len(content) > 100_000:
            await channel.send_response(
                ws,
                req_id,
                ok=False,
                code="CONTENT_TOO_LARGE",
                error="Full-duplex history content exceeds 100000 characters.",
            )
            return

        role = "user" if kind == "user" else "assistant"
        event_type: str | None = None
        extra: dict[str, Any] | None = None
        if kind == "assistant":
            event_type = "chat.final"
            if params.get("presentation") == "tool_result":
                extra = {"presentation": "tool_result"}
        elif kind == "reasoning":
            event_type = "chat.reasoning"
            extra = {
                "reasoning_content": content,
                "reasoning_started_at": params.get("started_at"),
                "reasoning_updated_at": params.get("updated_at"),
            }
            content = ""
        elif kind == "tool_call":
            tool_call = params.get("tool_call")
            if not isinstance(tool_call, dict):
                await channel.send_response(
                    ws,
                    req_id,
                    ok=False,
                    code="INVALID_TOOL_CALL",
                    error="tool_call must be an object.",
                )
                return
            event_type = "chat.tool_call"
            extra = {"tool_call": tool_call}
            content = ""
        elif kind == "tool_result":
            tool_result = params.get("tool_result")
            if not isinstance(tool_result, dict):
                await channel.send_response(
                    ws,
                    req_id,
                    ok=False,
                    code="INVALID_TOOL_RESULT",
                    error="tool_result must be an object.",
                )
                return
            event_type = "chat.tool_result"
            extra = {"tool_result": tool_result}
            content = ""
        elif kind == "file":
            files = normalize_file_items(params.get("files"))
            if not files:
                await channel.send_response(
                    ws, req_id, ok=False, code="INVALID_FILES",
                    error="files must contain named file resources.",
                )
                return
            event_type = "chat.file"
            extra = {"files": files}
            content = ""

        try:
            result = await task_agent_query(
                agent_client, ReqMethod.VIDEO_CONVERSATION_APPEND,
                {
                    "event_id": event_id,
                    "role": role,
                    "content": content,
                    "timestamp": timestamp,
                    "event_type": event_type,
                    "extra": extra,
                    "wait_for_persistence": params.get("wait_for_persistence") is True,
                },
                visible_session_id,
                WebChannel.connection_user_id(ws) or "",
                metadata=getattr(ws, "_web_routing", None),
            )
        except Exception as exc:
            await channel.send_response(
                ws, req_id, ok=False, code="VIDEO_HISTORY_UNAVAILABLE",
                error=duplex_failure(exc, stage="全双工历史同步", request_id=req_id),
            )
            return

        title = result.get("updated_title")
        if title:
            await channel.send_event(ws, "session.updated", {
                "session_id": visible_session_id,
                "title": title,
                "display_title": title,
            })
        await channel.send_response(
            ws,
            req_id,
            ok=True,
            payload={**result, "accepted": result.get("accepted", True),
                     "persisted": result.get("persisted", True), "event_id": event_id},
        )

    async def _core_receipts(ws, req_id, params, session_id):
        from .task_adapter import task_identity

        try:
            owner, scope = task_identity(ws, str((params or {}).get("search_session_id") or ""))
            if not scope.startswith("task-duplex:"):
                raise ValueError("Core receipts require a saved conversation")
            payload = await task_agent_query(agent_client, ReqMethod.VOICE_SESSION_RECEIPTS,
                {"token": params.get("token"), "action": params.get("action")},
                scope.removeprefix("task-duplex:"), owner)
            await channel.send_response(ws, req_id, ok=True, payload=payload)
        except Exception as exc:
            await channel.send_response(
                ws, req_id, ok=False,
                error=duplex_failure(exc, stage="Core 回执", request_id=req_id),
                code="CORE_RECEIPT_REJECTED",
            )

    handlers = {
        "video.realtime.config": _realtime_config,
        "video.core.subscribe": _core_receipts,
        "video.realtime.telemetry": _realtime_telemetry,
        "video.conversation.append": _append_conversation,
        "video.realtime.tool": search_manager.handle_realtime_tool,
        "video.qwen.tool": search_manager.handle_realtime_tool,
        "video.search.status": search_manager.handle_status,
        "video.search.answer": search_manager.handle_answer,
        "video.search.list": search_manager.handle_list,
        "video.search.control": search_manager.handle_control,
    }
    for method, handler in handlers.items():
        channel.register_method(
            method,
            handler,
            local_only=True,
            available_when_disabled=True,
        )
    _append_video_event_log({
        "stage": "video_handlers_registered",
        "module_path": __file__,
        "search_status_enabled": True,
    })

    return search_manager
