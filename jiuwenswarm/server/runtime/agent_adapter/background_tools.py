# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Flash session ownership and transport handoff for completed SDK tool jobs."""

from __future__ import annotations

import asyncio
import inspect
import logging
import posixpath
import re
import stat
import time
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from copy import deepcopy
from pathlib import Path
from typing import NamedTuple
from uuid import UUID, uuid4

from jiuwenswarm.agents.harness.common.rails.interrupt.interrupt_helpers import (
    is_interrupt_resume_payload,
)
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.server.gateway_push.wire import build_server_push_wire
from jiuwenswarm.server.runtime.agent_adapter.deep.background_history import (
    background_history_cursor,
    find_background_terminal,
    reconcile_background_history,
)
from jiuwenswarm.server.runtime.agent_adapter.deep.stream_source import (
    _is_foreign_stream_source,
)
from jiuwenswarm.server.runtime.session.session_history import (
    resolve_session_dir,
)
from jiuwenswarm.server.transports.push_registry import get_push_registry

logger = logging.getLogger(__name__)
ORIGIN = "background_tool_notification"
_transport = ContextVar("flash_background_transport", default=None)
_SESSION_OPTIONS = (
    "project_dir",
    "model_name",
    "target_agent",
    "enable_routing",
    "interactive_ask",
    "selected_context_window_tokens",
    "tool_visibility_profile",
    "pptx_translation",
    "pptx_translation_policy",
    "system_prompt",
    "soul_override",
    "watermark_level",
    "watermark_switch",
)


def binding_id(request) -> str | None:
    value = (request.params or {}).get("background_tool_host")
    if not request.session_id or not request.thread_id:
        return None
    if request.channel_id != "officeclaw" or not isinstance(value, str):
        return None
    try:
        return str(UUID(value))
    except ValueError:
        return None


@contextmanager
def bind_background_transport(ctx):
    sender = None
    if binding_id(ctx.request):
        sender = get_push_registry().sender_for_connection(ctx.connection_id)
    token = _transport.set(sender)
    try:
        yield
    finally:
        _transport.reset(token)


def is_background_answer(request) -> bool:
    turn = (request.params or {}).get("invocation_id")
    valid_turn = isinstance(turn, str) and re.fullmatch(r"bgturn_[0-9a-f]{32}", turn) is not None
    return valid_turn and is_interrupt_resume_payload(request.params)


class _HostIdentity(NamedTuple):
    channel_id: str
    session_id: str
    thread_id: str
    chat_id: str | None
    agent_id: str | None
    service_id: str | None
    workspace_key: str | None
    user_id: str | None


def _identity(request) -> _HostIdentity:
    return _HostIdentity(
        request.channel_id,
        request.session_id,
        request.thread_id,
        request.chat_id,
        request.agent_id,
        request.service_id,
        request.workspace_key,
        (request.metadata or {}).get("user_id"),
    )


class FlashBackgroundHost:
    """Core owns execution/notice queues. The host keeps the output grant until Relay acknowledges storage."""

    def __init__(self, adapter, request, sender, sessions_root: Path):
        self.adapter = adapter
        self.sdk = adapter.background_sdk
        self.session_id = request.session_id
        self.identity = _identity(request)
        self.binding = binding_id(request)
        self.sender = sender
        self.origin = request.request_id
        self.sessions_root = sessions_root
        self.history_root = sessions_root
        self.epoch = uuid4().hex
        self.revision = 0
        self.candidate: str | None = None
        self.next_wakeup = False
        self.completed: dict | None = None
        self.delivery: asyncio.Task | None = None
        self.attached_id: str | None = None
        self.offers: asyncio.Task | None = None
        self.closed = False
        self.options = self._options(request)
        self.permission_context = deepcopy(request.permission_context)
        self.paused = False
        self.card_id: str | None = None
        self.card: dict | None = None
        self.notices: list = []
        self.usage_batches: dict[str, list] = {}
        self.notice_events: dict = {}
        self.in_turn: dict = {}
        self.history_write: asyncio.Task | None = None
        self.history_confirmed = False
        self.history_cursor = None
        self.unconfirmed_wire_id: str | None = None
        self.resume_task: asyncio.Task | None = None
        self.files: list[dict] = []
        self.history_request_id: str | None = None

    @staticmethod
    def _options(request):
        return {key: deepcopy(request.params[key]) for key in _SESSION_OPTIONS if key in request.params}

    @classmethod
    async def bind(cls, adapter, request):
        sender = _transport.get()
        if sender is None or request.req_method != ReqMethod.CHAT_SEND or not binding_id(request):
            return
        sdk = adapter.background_sdk
        register = getattr(sdk, "set_background_turn_wakeup_callback", None)
        if not callable(register) or not {"require_request_id", "require_tool_admission"}.issubset(
            inspect.signature(register).parameters
        ):
            if sdk is not None:
                sdk.flash_background_unsupported = True
            return
        host = getattr(adapter, "background_host", None)
        if host and host.sdk is sdk and host.matches(request):
            host.sender = sender
            if not is_interrupt_resume_payload(request.params):
                host.origin, host.options = request.request_id, cls._options(request)
                host.permission_context = deepcopy(request.permission_context)
            return
        if host:
            if host.identity != _identity(request) or host.pinned:
                return
            if sdk.has_output_stream() or adapter.has_pending_interaction():
                return
            await host.close()
        from jiuwenswarm.server.handlers._shared import _sessions_dir_for_request

        host = cls(adapter, request, sender, _sessions_dir_for_request(request))
        sdk.set_background_output_dir_resolver(host.output_root)
        sdk.set_background_task_state_callback(host.state_changed)
        register(host.wakeup, require_request_id=True, require_tool_admission=True)
        adapter.background_host = host
        sdk.flash_background_host = host
        await host._signal("background_task.updated", revision=0, status="bound")

    def matches(self, request) -> bool:
        return not self.closed and self.identity == _identity(request) and binding_id(request) == self.binding

    def admits_request(self, request) -> bool:
        return self.matches(request) and _transport.get() is not None

    def output_root(self, session_id: str) -> Path | None:
        if session_id != self.session_id or self.closed:
            return None
        root, _ = resolve_session_dir(session_id, create=True, sessions_root=self.sessions_root)
        return root

    def resolve_read(self, path: str, session_id: str) -> str:
        normalized = path.replace("\\", "/")
        if not any(".outputs/bg_tasks/" in value.casefold() for value in (normalized, posixpath.normpath(normalized))):
            return path
        match = re.fullmatch(r"(?:\./)?\.outputs/bg_tasks/(bg_[0-9a-f]{32}\.output)", normalized)
        root = self.output_root(session_id)
        if match is None or root is None:
            raise ValueError("Invalid background output reference for this session")
        target = root
        for part in (".outputs", "bg_tasks", match.group(1)):
            target /= part
            info = target.lstat()
            if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                raise ValueError("Invalid background output path")
        return str(target)

    @property
    def pinned(self) -> bool:
        return not self.closed and bool(
            self.candidate or self.delivery or self.resume_task or self.in_turn or self.sdk.has_background_work()
        )

    def snapshot(self) -> dict:
        return {
            "tasks": self.sdk.list_background_tasks(),
            "revision": self.revision,
            "host_id": self.epoch,
            "committed_notices": list(self.in_turn.values()),
            "quiescent": not self.pinned and not self.busy(),
            "turn_request_id": self.candidate,
            "turn_status": ("completed" if self.completed else "paused" if self.paused else
                            "running" if self.attached_id else "offered" if self.candidate else None),
        }

    def remember_in_turn(self, request_id, payload, delivery_invocation_id=None):
        ids = payload.get("background_task_ids") or []
        if ids:
            self.in_turn[(request_id, tuple(sorted(ids)))] = {
                "request_id": request_id,
                "delivery_invocation_id": delivery_invocation_id,
                "background_task_ids": ids,
                "notifications": payload.get("notifications", []),
            }

    def acknowledge_in_turn(self, request_id, ids):
        return bool(
            isinstance(request_id, str)
            and isinstance(ids, list)
            and all(isinstance(i, str) for i in ids)
            and self.in_turn.pop((request_id, tuple(sorted(ids))), None) is not None
        )

    async def _signal(self, event: str, **data) -> bool:
        if self.closed and data.get("status") != "closed":
            return False
        payload = {
            "event_type": event,
            "session_id": self.session_id,
            "host_id": self.epoch,
            "background_tool_host": self.binding,
            **data,
        }
        wire = build_server_push_wire(
            {
                "request_id": self.origin,
                "channel_id": "officeclaw",
                "session_id": self.session_id,
                "payload": payload,
            }
        )
        return await self.sender(wire)

    async def state_changed(self, event: dict) -> None:
        if event.get("session_id") == self.session_id and not self.closed:
            self.revision += 1
            await self._signal(
                "background_task.updated",
                revision=self.revision,
                task_id=event["task_id"],
                status=event["status"],
            )

    def wakeup(self, session_id: str) -> None:
        if self.closed or session_id != self.session_id:
            return
        if self.completed or self.delivery:
            self.next_wakeup = True
        if self.candidate is None:
            self.candidate = "bgturn_" + uuid4().hex
        if self.offers is None or self.offers.done():
            self.offers = asyncio.create_task(self._offer_until_ack())

    async def _offer_until_ack(self) -> None:
        delay = 1
        while self.candidate and not self.closed:
            can_offer = not self.attached_id or self.completed is not None
            if self.delivery is None and not self.paused and can_offer:
                if not self.attached_id and self.completed is None and not self.sdk.has_background_work():
                    self.candidate = None
                    break
                try:
                    sent = await self._signal(
                        "background_turn.ready",
                        turn_request_id=self.candidate,
                        replay=self.completed is not None,
                    )
                    delay = (1 if self.completed is None else 3) if sent else min(30, delay * 2)
                except (OSError, RuntimeError):
                    delay = min(30, delay * 2)
                    logger.debug("Background offer awaits reconnect", exc_info=True)
            await asyncio.sleep(delay)

    def busy(self) -> bool:
        return (
            self.adapter.is_session_active(self.session_id)
            or self.adapter.is_deep_agent_executing_for_session(self.session_id)
            or self.adapter.has_pending_interaction()
        )

    async def claim_reader(self, rid: str):
        if self.closed or self.delivery is None:
            return None
        if self.candidate != rid or self.attached_id == rid:
            return None
        stream = await self.sdk.attach_output(background_request_id=rid)
        if stream is not None:
            self.attached_id = rid
        return stream

    def acknowledge(self, request_id: str) -> bool:
        if request_id != self.candidate or self.completed is None or not self.history_confirmed:
            return False
        self.candidate = None
        self.attached_id = None
        self.completed = None
        self.notices = []
        self.notice_events.clear()
        self.usage_batches.clear()
        self.files.clear()
        self.unconfirmed_wire_id = None
        self.history_cursor = None
        self.history_confirmed = False
        self.history_write = None
        self.history_request_id = None
        self.card_id = None
        again, self.next_wakeup = self.next_wakeup, False
        if again and self.sdk.has_background_work():
            self.wakeup(self.session_id)
        return True

    async def replay(self, owner, request) -> dict:
        """A reconnect and the original reader may request the same durable result."""
        if self.history_confirmed:
            return self.completed.copy()
        if not self.history_write or self.history_write.done():
            self.history_write = asyncio.create_task(
                asyncio.to_thread(
                    reconcile_background_history,
                    owner,
                    request,
                    self.history_root,
                    dict(self.notice_events),
                    self.history_request_id,
                    dict(self.completed),
                    self.history_cursor,
                )
            )
        try:
            result = await asyncio.shield(self.history_write)
            if self.candidate == result.get("turn_request_id"):
                self.completed = result
                self.history_confirmed = True
            return result
        except Exception:
            logger.exception("Flash background history not confirmed, request=%s", request.request_id)
            return {"event_type": "background_turn.deferred", "started": True}

    async def attach(self, owner, request, send) -> None:
        rid = request.request_id
        if rid != self.candidate or self.closed:
            await send({"event_type": "background_turn.deferred"}, True)
            return
        if self.completed is not None:
            for payload in self.files:
                await send(payload, False)
            await send(await self.replay(owner, request), True)
            return
        if self.paused:
            if self.card:
                await send(self.card, False)
            await send({"event_type": "background_turn.paused", "turn_request_id": rid}, True)
            return
        if self.attached_id == rid:
            if self.unconfirmed_wire_id and not self.delivery and not self.resume_task:
                row = await asyncio.to_thread(find_background_terminal, self.session_id, self.history_root,
                                             self.history_cursor, (self.unconfirmed_wire_id,), rid)
                if row and not self.closed and self.candidate == rid:
                    error = row.get("content") if row["event_type"] == "chat.error" else None
                    self._finish(self.unconfirmed_wire_id, row.get("content") or "", error)
                    await send(await self.replay(owner, request), True)
                    return
            # Another transport may still be draining, or a root terminal may be missing.
            await send({"event_type": "background_turn.deferred", "started": True}, True)
            return
        if self.delivery or self.busy():
            await send({"event_type": "background_turn.deferred"}, True)
            return
        # Keep the normal facade's tenant, Guard, tool stream and history handling.
        # The dedicated adapter branch below only attaches the pre-registered reader.
        request.params = {
            **self.options,
            "mode": "flash",
            "source": ORIGIN,
            "log_as_user": False,
            "invocation_id": rid,
        }
        request.resolved_adapter_mode = "flash"
        request.background_turn_id = rid
        request.permission_context = deepcopy(self.permission_context)
        self.history_root = getattr(owner, "_sessions_dir", None) or self.sessions_root
        self.delivery = asyncio.create_task(self._drain(owner, request, send))
        await asyncio.shield(self.delivery)

    async def _drain(self, owner, request, send) -> None:
        rid = request.request_id
        text, final, error = [], "", None
        deferred = False
        terminal = False
        connected = True
        try:
            self.history_cursor = await asyncio.to_thread(background_history_cursor, self.session_id, self.history_root)
            async for chunk in owner.process_message_stream(request):
                payload = chunk.payload or {}
                event = payload.get("event_type")
                if event == "background_turn.deferred":
                    deferred = True
                if deferred:
                    continue
                root = not _is_foreign_stream_source(payload)
                if root and event == "chat.background_tool_notification":
                    self.record_notices(rid, payload)
                if root and event == "chat.file":
                    self.files.append(payload.copy())
                if event == "chat.ask_user_question" and not _is_foreign_stream_source(payload):
                    self._expect_answer(payload)
                if event == "chat.invocation_paused" and not self.completed and not _is_foreign_stream_source(payload):
                    self.paused = True
                if event == "chat.delta" and not _is_foreign_stream_source(payload):
                    text.append(str(payload.get("content") or ""))
                elif event == "chat.final" and root:
                    final = str(payload.get("content") or "")
                    terminal = True
                elif event in ("chat.error", "execution.error") and root:
                    terminal = True
                    error = str(payload.get("error") or payload.get("content") or event)
                # The terminal envelope carries the canonical final text. Ordinary
                # chat.final would close Relay's request queue before that envelope.
                if connected and event and event != "chat.final":
                    try:
                        connected = await send(payload, False)
                    except Exception:
                        connected = False
                        logger.debug("Background reader detached", exc_info=True)
        except Exception as exc:
            logger.exception("System turn failed, request=%s", rid)
            error = str(exc)
            terminal = True
        finally:
            self.delivery = None
        if self.closed or self.candidate != rid:
            return
        if deferred or self.attached_id != rid:
            if deferred and self.attached_id == rid and not self.notices:
                self.attached_id = None
            await send({"event_type": "background_turn.deferred"}, True)
            return
        if self.completed:
            await send(await self.replay(owner, request), True)
            return
        if self.paused:
            await send({"event_type": "background_turn.paused", "turn_request_id": rid}, True)
            return
        if not terminal or not self.notices:
            self.unconfirmed_wire_id = rid
            await send({"event_type": "background_turn.deferred", "started": True}, True)
            return
        self._finish(rid, final or "".join(text), error)
        await send(await self.replay(owner, request), True)

    def record_notices(self, wire_id, payload):
        if payload.get("id"):
            self.notice_events[payload["id"]] = (wire_id, payload.copy())
        existing = {notice.get("task_id") for notice in self.notices}
        for notice in payload.get("notifications") or ():
            if isinstance(notice, dict) and notice.get("task_id") and notice["task_id"] not in existing:
                self.notices.append(notice)
                existing.add(notice["task_id"])
        # If another source arrives on a later model step, the earlier step keeps its
        # original single-source billing ID and later steps point at the merged turn.
        origins = {n.get("origin_invocation_id") or n.get("origin_request_id") for n in self.notices}
        billing_id = next(iter(origins)) if len(origins) == 1 else self.candidate
        if billing_id:
            self.usage_batches[billing_id] = list(self.notices)

    def _finish(self, wire_id, content, error):
        self.paused = False
        self.card_id = None
        self.card = None
        self.history_request_id = wire_id
        self.completed = {
            "event_type": "background_turn.completed",
            "turn_request_id": self.candidate,
            "session_id": self.session_id,
            "host_id": self.epoch,
            "notifications": self.notices,
            **({"usage_batches": list(self.usage_batches.values())} if len(self.usage_batches) > 1 else {}),
            "content": content,
            "error": error,
            "completed_at": time.time(),
        }

    def resume_sources(self) -> tuple:
        sources = []
        for notice in self.notices:
            ids = (notice.get("task_id"), notice.get("origin_request_id"), notice.get("tool_call_id"))
            if all(isinstance(value, str) and value.strip() for value in ids):
                sources.append((*ids, notice.get("origin_invocation_id")))
        return self.session_id, self.candidate, tuple(sources)

    def owns_resume(self, request) -> bool:
        return bool(
            self.paused
            and self.resume_task is None
            and self.matches(request)
            and self.candidate == request.params.get("invocation_id")
            and (self.card_id is None or self.card_id == request.params.get("request_id"))
            and is_interrupt_resume_payload(request.params)
        )

    def _expect_answer(self, payload):
        if payload.get("source") in (
            "permission_interrupt",
            "confirm_interrupt",
            "ask_user_interrupt",
        ):
            self.card_id = payload.get("request_id")
            self.card = payload.copy()
            self.paused = True

    def interrupted(self, rid) -> None:
        if rid and rid == self.candidate == self.attached_id and not self.completed:
            self._finish(rid, "", "后台通知轮已停止")
            self.completed["cancelled"] = True

    async def observe_resume(self, request, stream):
        """Keep the accepted answer and facade history writer alive across a transport disconnect."""
        if not self.owns_resume(request):
            await stream.aclose()
            return
        turn = self.candidate
        inbox = asyncio.Queue(maxsize=16)
        disconnected = asyncio.Event()

        async def pump():
            try:
                async for chunk in self._read_answer(request, stream):
                    if not disconnected.is_set():
                        await inbox.put(chunk)
            finally:
                await stream.aclose()
                if not disconnected.is_set():
                    await inbox.put(None)
                self.resume_task = None

        self.paused = False
        self.card = self.card_id = None
        self.resume_task = task = asyncio.create_task(pump())
        try:
            while self.candidate == turn:
                chunk = await inbox.get()
                if chunk is None:
                    await task
                    return
                yield chunk
        finally:
            disconnected.set()
            while not inbox.empty():
                inbox.get_nowait()

    async def _read_answer(self, request, stream):
        turn = self.candidate
        parts, final, error = [], "", None
        terminal = False
        async for chunk in stream:
            payload = chunk.payload or {}
            if not _is_foreign_stream_source(payload):
                event = payload.get("event_type")
                if event == "chat.background_tool_notification":
                    self.record_notices(request.request_id, payload)
                elif event == "chat.file":
                    self.files.append(payload.copy())
                elif event == "chat.ask_user_question":
                    self._expect_answer(payload)
                    terminal = False
                elif event == "chat.delta":
                    parts.append(str(payload.get("content") or ""))
                elif event == "chat.final":
                    final = str(payload.get("content") or "")
                    terminal = True
                elif event in ("chat.error", "execution.error"):
                    error = str(payload.get("error") or payload.get("content") or event)
                    terminal = True
                elif event == "chat.invocation_paused":
                    terminal = False
            yield chunk
        if self.closed or self.candidate != turn:
            return
        if not self.completed and not self.paused:
            if terminal:
                self._finish(request.request_id, final or "".join(parts), error)
            else:
                self.unconfirmed_wire_id = request.request_id

    async def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        # Teardown must also complete when the old gateway stops reading.
        with suppress(OSError, RuntimeError, TimeoutError):
            await asyncio.wait_for(self._signal("background_task.updated", status="closed"), timeout=1)
        self.candidate = None
        self.sdk.set_background_turn_wakeup_callback(None)
        self.sdk.set_background_task_state_callback(None)
        self.sdk.flash_background_host = None
        owned_tasks = (self.offers, self.delivery, self.resume_task)
        tasks = [task for task in owned_tasks if task and task is not asyncio.current_task()]
        for task in tasks:
            task.cancel()
        for task in tasks:
            with suppress(asyncio.CancelledError):
                await task
        if self.history_write:
            await asyncio.gather(self.history_write, return_exceptions=True)
