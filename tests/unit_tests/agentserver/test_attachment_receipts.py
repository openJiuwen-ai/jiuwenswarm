# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Conversation acknowledgement and bounded retry at the Harness/Relay boundary."""

import asyncio
from types import SimpleNamespace

import pytest

from jiuwenswarm.agents.harness.common.tools import attachment_receipts as receipts
from jiuwenswarm.server.handlers.file_transfer import handle_attachment_ack


@pytest.mark.asyncio
async def test_partial_ack_only_retries_missing_version(monkeypatch):
    monkeypatch.setattr(receipts, "_ACK_WAIT_SECONDS", 0.05)
    request = SimpleNamespace(
        session_id="s",
        channel_id="officeclaw",
        request_id="r",
        metadata={"attachment_receipts": "v1"},
    )
    deliveries = []
    records = [{"path": name, "mtime_ns": 1, "sha256": "v1"} for name in ("a", "b")]
    message = {"payload": {"files": [{"path": record["path"]} for record in records]}}

    async def push(frame):
        files = frame["payload"]["files"]
        deliveries.append(files)
        for item in files:
            ctx = SimpleNamespace(
                request=request,
                connection_id="other"
                if item["path"] == "b" and len(deliveries) == 1
                else "owner",
                params={"delivery_id": item["delivery_id"], "source_request_id": "r"},
            )
            await handle_attachment_ack(ctx)
        return 1

    from jiuwenswarm.agents.harness.common.rails import turn_finalizer_rail

    writes = SimpleNamespace(
        request_id="r",
        channel_id="officeclaw",
        receipts=receipts.AttachmentReceipts("owner"),
    )
    monkeypatch.setattr(
        turn_finalizer_rail,
        "active_attachment_writes",
        lambda sid: writes if sid == "s" else None,
    )
    with receipts.receive_attachment_acks(request, "owner"):
        assert receipts.attachment_receiver("r")["attachment_connection"] == "owner"
        assert receipts.attachment_receipts("s", "other", "officeclaw") is None
        assert receipts.attachment_receipts("other", "r", "officeclaw") is None
        active = receipts.attachment_receipts("s", "r", "officeclaw")
        accepted, unknown = await active.push(push, message, records)
        assert not unknown
        assert accepted == ["a", "b"]
        assert deliveries[1] == [deliveries[0][1]]
        await active.push(push, message, records)
        assert len(deliveries) == 2
        records[0]["sha256"] = "v2"
        await active.push(push, message, records)
        assert len(deliveries[2]) == 1
        assert deliveries[2][0]["delivery_id"] != deliveries[0][0]["delivery_id"]
    assert receipts.attachment_receiver("r") == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("count", [0, 1])
async def test_no_relay_ack_does_not_confirm_push(monkeypatch, count):
    monkeypatch.setattr(receipts, "_ACK_WAIT_SECONDS", 0.02)
    active = receipts.AttachmentReceipts("owner")
    pushes = []

    async def push(frame):
        pushes.append(frame)
        return count

    accepted, unknown = await active.push(
        push,
        {"payload": {"files": [{"path": "a"}]}},
        [{"path": "a", "mtime_ns": 1, "sha256": "v1"}],
    )
    assert not accepted
    assert unknown == bool(count)
    assert len(pushes) == 2 and pushes[0] == pushes[1]


@pytest.mark.asyncio
async def test_cancel_while_awaiting_receipt_stops_retries():
    active = receipts.AttachmentReceipts("owner")
    started = asyncio.Event()
    calls = []

    async def push(frame):
        calls.append(frame)
        started.set()
        return 1

    task = asyncio.create_task(
        active.push(
            push,
            {"payload": {"files": [{"path": "a"}]}},
            [{"path": "a", "mtime_ns": 1, "sha256": "v1"}],
        )
    )
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert len(calls) == 1


@pytest.mark.parametrize(
    ("query", "required"),
    [
        ("请根据 input.txt 生成 output.txt 并作为附件发送。", {"output.txt"}),
        ("请根据 input.txt，生成 output.txt 并作为附件发送。", {"output.txt"}),
        ("请把 a.txt 作为附件发送。不要发送附件。", set()),
        ("请把 a.txt 作为附件发送，b.txt 仅保存。", {"a.txt"}),
        ("请生成《简报》并保存到工作目录。", set()),
        ("请生成“本周 简报.txt”并作为附件发给我。", {"本周 简报.txt"}),
        ("请生成 a.txt、b.txt 并作为附件发到当前会话。", {"a.txt", "b.txt"}),
        ("请生成 a.txt，不要作为附件发送。", set()),
        ("请把 report.pdf 生成后作为附件发送给我", {"report.pdf"}),
        ("report.docx 导出为 PDF 后作为附件发送", set()),
        ("不要给我链接，把 report.pdf 作为附件发送", {"report.pdf"}),
        ("仅保存 draft.txt，生成 report.pdf 并作为附件发送。", {"report.pdf"}),
        ("please only send report.pdf as an attachment", {"report.pdf"}),
        ("do not send report.pdf as an attachment", set()),
    ],
)
def test_attachment_request_only_includes_named_outputs(query, required):
    from jiuwenswarm.agents.harness.common.rails.explicit_attachment_delivery import (
        requested_attachments,
    )

    assert requested_attachments(query) == required


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["success", "failure", "exhausted", "paused", "cancelled"])
async def test_early_final_waits_for_attachment_decision(monkeypatch, outcome):
    from contextlib import nullcontext

    from jiuwenswarm.common.schema.agent import AgentResponseChunk
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import (
        JiuWenSwarmDeepAdapter,
    )
    from jiuwenswarm.server.runtime.agent_adapter.interface_flash import (
        JiuwenSwarmFlashAdapter,
    )

    async def stream(*args):
        yield AgentResponseChunk(
            "r", "officeclaw", payload={"event_type": "chat.final", "content": "正文"}
        )
        yield AgentResponseChunk(
            "r", "officeclaw", payload={"event_type": "chat.final"}
        )
        if outcome == "cancelled":
            raise asyncio.CancelledError
        if outcome == "exhausted":
            return
        if outcome == "paused":
            yield AgentResponseChunk(
                "r", "officeclaw", payload={"event_type": "chat.invocation_paused"}, is_complete=True,
            )
            return
        success = outcome == "success"
        verdict = {
            "event_type": "turn.complete",
            "outcome": "completed" if success else "failed",
        }
        if not success:
            verdict.update(
                error_type="attachment_delivery_failed", reason="附件交付失败：a.txt"
            )
        yield AgentResponseChunk("r", "officeclaw", payload=verdict)
        yield AgentResponseChunk("r", "officeclaw", is_complete=True)

    monkeypatch.setattr(JiuWenSwarmDeepAdapter, "process_message_stream_impl", stream)
    adapter = object.__new__(JiuwenSwarmFlashAdapter)
    monkeypatch.setattr(adapter, "_prepare_flash_startup", lambda _: nullcontext())
    request = SimpleNamespace(params={"query": "请生成 a.txt 并作为附件发送。"})
    if outcome == "cancelled":
        with pytest.raises(asyncio.CancelledError):
            await anext(adapter.process_message_stream_impl(request, {}))
        return
    chunks = [chunk async for chunk in adapter.process_message_stream_impl(request, {})]
    if outcome == "paused":
        assert [c.payload["event_type"] for c in chunks] == ["chat.invocation_paused"]
        return
    if outcome != "failure":
        assert chunks[0].payload["content"] == "正文"
    if outcome == "exhausted":
        assert len(chunks) == 1
        return
    success = outcome == "success"
    assert [chunk.payload["event_type"] for chunk in chunks if chunk.payload] == [
        "chat.final" if success else "chat.error",
        "turn.complete",
    ]
    if not success:
        assert chunks[0].payload["code"] == "attachment_delivery_failed"
