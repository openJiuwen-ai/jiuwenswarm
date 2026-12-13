"""A conversation that belongs to a document takes cross-session messages only while the document is open."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from jiuwenswarm.server import client_attachments
from jiuwenswarm.server.runtime.session.session_message_service import (
    SessionMessageExecutionResult,
    SessionMessageService,
    SessionMessageSource,
    SessionMessagingError,
)
from jiuwenswarm.server.runtime.session.session_message_store import SessionMessageStore


class _Admission:
    async def begin_session_message(self, session_id: str, run_id: str) -> None:
        return None

    async def end_session_message(self, session_id: str, run_id: str) -> None:
        return None

    def is_user_active(self, session_id: str) -> bool:
        return False

    def is_session_message_active(self, session_id: str) -> bool:
        return False


@pytest.fixture
async def mailbox(tmp_path, monkeypatch):
    """A service where ``target-doc`` is a workbook's conversation and ``attached`` the open documents."""
    attached: set[str] = set()
    monkeypatch.setattr(client_attachments, "get_attachment_directory", lambda: SimpleNamespace(
        connection_for_session=lambda session_id: object() if session_id in attached else None))

    def metadata(session_id: str) -> dict:
        return {
            "session_id": session_id, "title": session_id, "user_id": "user-1", "channel_id": "web",
            "mode": "agent.work.normal", **({"client_app": "office-excel"} if session_id == "target-doc" else {}),
        }

    executed: list[str] = []
    finish = asyncio.Event()

    async def execute(record) -> SessionMessageExecutionResult:
        executed.append(record.content)
        await finish.wait()
        return SessionMessageExecutionResult(status="succeeded")

    service = SessionMessageService(
        store=SessionMessageStore(tmp_path / "messages.sqlite3"), admission=_Admission(),
        execute=execute, available=False,
    )
    service.executed, service.finish = executed, finish
    monkeypatch.setattr(service, "_session_metadata", metadata)
    yield service, attached
    await service.stop()


def _source(call: str) -> SessionMessageSource:
    return SessionMessageSource(
        session_id="source-1", request_id="request-1", tool_call_id=call, idempotency_key=call, user_id="user-1",
    )


@pytest.mark.asyncio
async def test_a_closed_documents_conversation_refuses_the_message(mailbox):
    service, _ = mailbox

    with pytest.raises(SessionMessagingError) as refused:
        await service.send_message(_source("call-1"), target_session_id="target-doc", message="read row 1")

    assert refused.value.code == "TARGET_DOCUMENT_CLOSED"
    assert service.store.exists() is False or service.store.next_queued("target-doc") is None


@pytest.mark.asyncio
async def test_an_open_documents_conversation_and_an_ordinary_one_take_messages(mailbox):
    service, attached = mailbox
    attached.add("target-doc")

    to_document = await service.send_message(_source("call-1"), target_session_id="target-doc", message="read row 1")
    to_chat = await service.send_message(_source("call-2"), target_session_id="target-chat", message="hello")

    assert (to_document["accepted"], to_chat["accepted"]) == (True, True)


@pytest.mark.asyncio
async def test_a_queued_message_fails_once_its_document_has_closed(mailbox):
    service, attached = mailbox
    attached.add("target-doc")
    await service.set_available(True)
    await service.send_message(_source("call-1"), target_session_id="target-doc", message="read row 1")
    for _ in range(200):
        if service.executed:
            break
        await asyncio.sleep(0.01)
    queued = await service.send_message(_source("call-2"), target_session_id="target-doc", message="read row 2")

    attached.discard("target-doc")
    service.finish.set()
    for _ in range(200):
        message = service.store.get(queued["message_id"])
        if message.status not in {"queued", "running"}:
            break
        await asyncio.sleep(0.01)

    assert (message.status, message.last_error_code) == ("failed", "TARGET_DOCUMENT_CLOSED")
    assert service.executed == ["read row 1"]
