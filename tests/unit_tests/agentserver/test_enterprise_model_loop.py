"""Exercise the startup image probe and text streaming on different event loops."""

import asyncio
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading

import pytest

from jiuwenswarm.server.runtime.agent_adapter.interface_deep import _PersistentAgentEventLoop
from openjiuwen.core.foundation.llm import Model, ModelClientConfig, ModelRequestConfig, ProviderType, UserMessage
from openjiuwen.core.foundation.llm.model_clients.openai_model_client import OpenAIModelClient
from openjiuwen.harness.image_modality_probe import get_cached_image_support, schedule_image_support_probe


@pytest.mark.asyncio
async def test_startup_probe_and_text_stream_reuse_connections_only_on_their_own_loop():
    calls = []

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            streaming = body.get("stream", False)
            calls.append((streaming, self.client_address[1]))
            base = {"id": "local", "created": 1, "model": "loop-test"}
            if streaming:
                chunks = [
                    {**base, "object": "chat.completion.chunk", "choices": [
                        {"index": 0, "delta": {"role": "assistant", "content": "PONG"}, "finish_reason": None}
                    ]},
                    {**base, "object": "chat.completion.chunk", "choices": [
                        {"index": 0, "delta": {}, "finish_reason": "stop"}
                    ]},
                ]
                raw = ("".join("data: " + json.dumps(chunk) + "\n\n" for chunk in chunks)
                       + "data: [DONE]\n\n").encode()
                content_type = "text/event-stream"
            else:
                raw = json.dumps({**base, "object": "chat.completion", "choices": [
                    {"index": 0, "message": {"role": "assistant", "content": "red"}, "finish_reason": "stop"}
                ]}).encode()
                content_type = "application/json"
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    worker = _PersistentAgentEventLoop()
    model = Model(
        model_client_config=ModelClientConfig(
            client_provider=ProviderType.OpenAI,
            api_base=f"http://127.0.0.1:{server.server_port}/v1",
            api_key="local-fixture",
            verify_ssl=False,
            timeout=5,
            max_retries=0,
        ),
        model_config=ModelRequestConfig(model="loop-test"),
    )

    async def probe():
        schedule_image_support_probe(model)
        async with asyncio.timeout(10):
            while get_cached_image_support(model) is None:
                await asyncio.sleep(0.01)
        assert get_cached_image_support(model) is True

    try:
        await worker.run(probe())
        main_client = model._client._create_async_openai_client()
        for _ in range(3):
            chunks = [chunk async for chunk in model.stream(messages=[UserMessage(content="PONG")])]
            assert "".join(chunk.content or "" for chunk in chunks) == "PONG"
            assert model._client._create_async_openai_client() is main_client
        assert [is_stream for is_stream, _ in calls] == [False, True, True, True]
        probe_port = calls[0][1]
        stream_ports = {port for _, port in calls[1:]}
        assert probe_port not in stream_ports, calls
        # Fully consumed non-streaming responses demonstrably retain a keep-alive
        # socket on the main loop. SSE consumers may close their response early.
        for _ in range(2):
            assert (await model.invoke(messages=[UserMessage(content="PONG")])).content == "red"
        assert calls[-1][1] == calls[-2][1]
        assert calls[-1][1] != probe_port
    finally:
        await worker.close()
        await OpenAIModelClient.aclose_current_loop()
        await asyncio.to_thread(server.shutdown)
        server.server_close()
        thread.join(timeout=5)


@pytest.mark.asyncio
async def test_initialization_worker_closes_only_its_own_model_client():
    model = Model(
        model_client_config=ModelClientConfig(
            client_provider=ProviderType.OpenAI,
            api_base="https://example.invalid/v1",
            api_key="local-teardown-fixture",
            verify_ssl=False,
        ),
        model_config=ModelRequestConfig(model="loop-test"),
    )
    worker = _PersistentAgentEventLoop()
    main_client = model._client._create_async_openai_client()

    async def acquire_client():
        return model._client._create_async_openai_client()

    try:
        worker_client = await worker.run(acquire_client())
        assert worker_client is not main_client
        await worker.close()
        assert worker_client.is_closed()
        assert not main_client.is_closed()
        assert model._client._create_async_openai_client() is main_client
    finally:
        await worker.close()
        await OpenAIModelClient.aclose_current_loop()

@pytest.mark.asyncio
async def test_worker_shutdown_drains_client_eviction_in_progress():
    model = Model(
        model_client_config=ModelClientConfig(
            client_provider=ProviderType.OpenAI,
            api_base="https://example.invalid/v1",
            api_key="local-eviction-fixture",
            verify_ssl=False,
        ),
        model_config=ModelRequestConfig(model="loop-test"),
    )
    worker = _PersistentAgentEventLoop()
    close_started = threading.Event()

    async def acquire_client():
        client = model._client._create_async_openai_client()
        release = asyncio.Event()
        original_close = client.close

        async def delayed_close():
            close_started.set()
            await release.wait()
            await original_close()

        client.close = delayed_close
        return client, release

    try:
        client, release = await worker.run(acquire_client())
        await OpenAIModelClient.aclose_connections([model.model_client_config])
        assert await asyncio.to_thread(close_started.wait, 5)
        closing = asyncio.create_task(worker.close())
        # Close has been requested while the evicted client's close is suspended.
        async with asyncio.timeout(5):
            while not worker._close_requested:
                await asyncio.sleep(0)
        try:
            worker._loop.call_soon_threadsafe(release.set)
        except RuntimeError:
            # The broken shutdown may already have closed the loop.
            pass
        await asyncio.wait_for(closing, 5)
        assert client.is_closed()
    finally:
        await worker.close()
