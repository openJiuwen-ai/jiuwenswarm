# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Scheduler to real loopback WS/REST to facade deadline and durable ledger."""

import asyncio
import copy
import json
import socket
import sqlite3
from contextlib import asynccontextmanager

import pytest
import uvicorn
from agent_gateway.cron import live_bus
from agent_gateway.cron.scheduler import CronSchedulerService
from agent_gateway.cron.store import CronJobStore
from agent_gateway.routing.agent_client import WebSocketAgentServerClient
from agent_gateway.southbound.data.http_sse import HttpSseConnection
from e2a.wire_codec import encode_agent_chunk_for_wire
from websockets.asyncio.server import serve

from jiuwenswarm.common.cron_guard import checkpoint_guard, config, identity, ledger
from jiuwenswarm.common.schema.agent import AgentResponse
from jiuwenswarm.server import http_chat
from jiuwenswarm.server.agent_http_routes import build_http_app
from jiuwenswarm.server.app_services import AppServices
from jiuwenswarm.server.front.protocol import parse_raw_message
from tests.unit_tests.agentserver.test_stream_completion_boundary import _completion_stream


@pytest.mark.asyncio
@pytest.mark.parametrize("transport", ["ws", "rest"])
@pytest.mark.parametrize("operation", ["deadline", "quarantine"])
async def test_real_scheduler_transport_preserves_trust_and_trips_before_gateway_timeout(
    tmp_path, monkeypatch, transport, operation,
):
    monkeypatch.setenv("JIUWENSWARM_CRON_RUN_SECRET", "loopback-test-only")
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise" if transport == "rest" else "personal")
    monkeypatch.setenv("JIUWEN_LINK_MTLS_MODE", "off")
    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(tmp_path))
    cfg = copy.deepcopy(config.DEFAULTS)
    cfg.update(enabled=True, default_timeout_seconds=0.2)
    cfg["checkpoint"]["enabled"] = operation == "quarantine"
    monkeypatch.setenv("CHECKPOINT_DB_TYPE", "sqlite")
    monkeypatch.setenv("GATEWAY_DB_TYPE", "sqlite")
    db = tmp_path / "checkpoint.db"
    monkeypatch.setattr(checkpoint_guard, "checkpoint_db_path", lambda: db)
    from jiuwenswarm.enterprise import plane
    monkeypatch.setattr(plane, "_PLANE", None)
    monkeypatch.setattr(plane, "_BUILD_ATTEMPTED", False)
    cfg["budget_ledger"]["path"] = str(tmp_path / "ledger.db")
    monkeypatch.setattr(config, "get_cron_guard_config", lambda: cfg)
    bus = live_bus.CronLiveBus()
    monkeypatch.setattr(bus, "_enqueue_redis_publish", lambda *args: None)
    monkeypatch.setattr(live_bus, "cron_live_bus", bus)
    seen = []
    contexts = []
    chunks = []
    cleaned = asyncio.Event()

    class Adapter:
        async def process_message_stream_impl(self, *_args, **_kwargs):
            assert operation == "deadline", "quarantine must prevent model execution"
            contexts.append(identity.current_cron_run.get())
            try:
                await asyncio.Event().wait()
                yield  # async generator, never emits model output
            finally:
                cleaned.set()

    async def finalize(content, **_kwargs):
        return content

    swarm, _ = _completion_stream(monkeypatch, Adapter(), finalize)

    async def stream(request):
        seen.append(request)
        async for chunk in swarm.process_message_stream(request):
            yield chunk

    @asynccontextmanager
    async def endpoint():
        if transport == "ws":
            async def handle(ws):
                await ws.send(json.dumps({"type": "event", "event": "connection.ack",
                                          "payload": {"status": "ready", "readiness": "AGENT_READY"}}))
                request = parse_raw_message(await ws.recv())
                async for chunk in stream(request):
                    await ws.send(json.dumps(encode_agent_chunk_for_wire(
                        chunk, response_id=request.request_id, sequence=len(chunks))))
                await ws.wait_closed()

            async with serve(handle, "127.0.0.1", 0) as server:
                client = WebSocketAgentServerClient(ping_interval=None)
                await client.connect(f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}")
                try:
                    yield client
                finally:
                    await client.disconnect()
        else:
            async def dispatch(ctx):
                async for chunk in stream(ctx.request):
                    await ctx.sink.send_chunk(chunk, sequence=len(chunks))

            monkeypatch.setattr(http_chat, "handle_http_chat", dispatch)
            app = build_http_app(AppServices())
            sock = socket.socket()
            sock.bind(("127.0.0.1", 0))
            server = uvicorn.Server(uvicorn.Config(app, log_level="error", lifespan="off"))
            task = asyncio.create_task(server.serve(sockets=[sock]))
            client = HttpSseConnection()
            try:
                async with asyncio.timeout(5):
                    while not server.started:
                        await asyncio.sleep(0.01)
                await client.connect(f"http://127.0.0.1:{sock.getsockname()[1]}")
                yield client
            finally:
                await client.disconnect()
                server.should_exit = True
                await asyncio.wait_for(task, 5)
                sock.close()

    class Handler:
        async def publish_robot_messages(self, _message):
            pass

        async def register_background_stream(self, *_args):
            pass

        async def finish_background_stream(self, *_args):
            pass

        def background_stream_has_other_work(self, *_args):
            return False

        async def publish_stream_chunk(self, chunk, **_kwargs):
            chunks.append(chunk)
            return not chunk.is_complete

        async def _cancel_agent_work_for_session(self, *_args, **_kwargs):
            pytest.fail("the Gateway outer timeout must not fire")

    async with endpoint() as connection:
        class Client:
            async def send_request(self, envelope, **_kwargs):
                payload = {"session_id": f"loopback-{transport}"} if envelope.method == "session.create" else {"exists": True, "execution_blocked": False}
                return AgentResponse(request_id=envelope.request_id, channel_id="web", ok=True, payload=payload)

            async def send_request_stream(self, envelope):
                assert envelope.channel_context["cron"]["timeout_seconds"] == 60
                async for chunk in connection.send_request_stream(envelope):
                    yield chunk

        store = CronJobStore(path=tmp_path / "jobs.json")
        job = await store.create_job(name="transport deadline", cron_expr="0 0 9 * * ? *", timezone="UTC",
                                     description="deadline probe", targets="web", mode="agent", timeout_seconds=60, user_id="isolated-owner")
        scheduler = CronSchedulerService(store=store, agent_client=Client(), message_handler=Handler())
        run_id = f"{job.id}:loopback"
        if operation == "quarantine":
            sid = f"loopback-{transport}"
            prior = ledger.get_run_ledger()
            prior.start_run("prior", job.id, sid)
            prior.finish_run("prior", ledger.STATE_TRIPPED, "deadline_exceeded")
            with sqlite3.connect(db) as conn:
                conn.execute("CREATE TABLE kv_store (key TEXT PRIMARY KEY, value BLOB)")
                conn.execute("INSERT INTO kv_store VALUES (?, ?)", (sid + ":agent:old", b"old-checkpoint"))
        try:
            await scheduler._on_wake(job, run_id)
            await asyncio.wait_for(scheduler._run_tasks[run_id], 5)
            assert len(seen) == 1 and seen[0].metadata["cron"]["timeout_seconds"] == 60
            received = seen[0]
            verified = identity.resolve_cron_run_context(received.metadata, received.params, received.session_id)
            assert verified is not None and verified.trusted
            assert sum(chunk.is_complete for chunk in chunks) == 1
            assert not any(isinstance(chunk.payload, dict) and "connection closed" in str(chunk.payload).lower() for chunk in chunks)
            errors = [chunk.payload for chunk in chunks if isinstance(chunk.payload, dict) and chunk.payload.get("event_type") == "chat.error"]
            assert len(errors) == 1
            if operation == "deadline":
                assert len(contexts) == 1 and contexts[0].trusted
                assert contexts[0].base_timeout_seconds == 0.2
                assert errors[0]["error_type"] == "CronDeadlineExceeded"
                row = ledger.get_run_ledger().lookup_run(run_id)
                assert row["state"] == ledger.STATE_TRIPPED and row["trip_reason"] == "deadline_exceeded"
                await asyncio.wait_for(cleaned.wait(), 1)
            else:
                assert not contexts
                assert errors[0]["code"] == "CRON_CHECKPOINT_QUARANTINED"
                with sqlite3.connect(db) as conn:
                    rows = conn.execute("SELECT key, value FROM kv_store").fetchall()
                assert len(rows) == 1 and rows[0][0].startswith("quarantine:")
                assert rows[0][1] == b"old-checkpoint"
        finally:
            await scheduler.stop()
            ledger.reset_run_ledger()
