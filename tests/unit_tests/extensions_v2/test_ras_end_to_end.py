"""Cross-repository contract. Set JIUWEN_RAS_TEST_PACKAGE to the built package directory."""

import asyncio
import json
import os
from pathlib import Path
from unittest.mock import patch

import pytest
from openjiuwen.core.foundation.llm import (
    AssistantMessage,
    AssistantMessageChunk,
    ModelClientConfig,
    ModelRequestConfig,
)
from openjiuwen.core.single_agent import ReActAgent, AgentCard, ReActAgentConfig
from jiuwenswarm.extensions_v2 import assembly

pytestmark = pytest.mark.asyncio


@pytest.fixture
async def host(tmp_path, monkeypatch):
    path = os.environ.get("JIUWEN_RAS_TEST_PACKAGE")
    if not path:
        pytest.skip("set JIUWEN_RAS_TEST_PACKAGE to run the three-repository suite")
    monkeypatch.setenv("JIUWEN_OUTPUT_CHECKPOINT_PACKAGES", "agent-ras")
    monkeypatch.setenv("JIUWEN_OUTPUT_CHECKPOINT_SESSIONS", "*")
    monkeypatch.setenv("JIUWEN_RAS_MODE", "enforce")
    monkeypatch.setattr(assembly, "_ASSEMBLY", None)
    monkeypatch.setattr(assembly, "resolve_install_dir", lambda: tmp_path / "packages")
    monkeypatch.setattr(
        assembly, "resolve_install_report_path", lambda: tmp_path / "report.yaml"
    )
    instance = await assembly.install_extensions()
    try:
        reports = await instance.manager.install([Path(path)])
        assert reports[0].status == "SUCCESS", repr(reports)
        assert len(instance.bus.output.entries) == 1
        yield instance
    finally:
        await assembly.shutdown_extensions()


def agent():
    config = ReActAgentConfig(
        model_config_obj=ModelRequestConfig(model="gpt-3.5-turbo"),
        model_client_config=ModelClientConfig(
            client_provider="OpenAI",
            api_key="mock",
            api_base="mock_url",
            timeout=30,
            verify_ssl=False,
        ),
        prompt_template=[{"role": "system", "content": "help"}],
    )
    return ReActAgent(card=AgentCard(description="output test")).configure(config)


class Source:
    def __init__(self, model_client_config=None, model_config=None):
        self.model_client_config = model_client_config or {}
        self.model_config = model_config or {}
        self.streams = 0

    async def stream(self, *args, **kwargs):
        self.streams += 1
        if self.streams > 1:
            yield AssistantMessageChunk(content="recovered")
            return
        yield AssistantMessageChunk(
            content="", reasoning_content="a recurring phrase! " * 1500
        )
        await asyncio.sleep(0.05)
        yield AssistantMessageChunk(content="answer")

    async def invoke(self, **kwargs):
        assert kwargs["tools"] is None
        Source.requests.append(kwargs["messages"])
        return AssistantMessage(
            content=json.dumps(
                {
                    "abnormal": Source.abnormal,
                    "confidence": 0.99,
                    "primary_fault": "semantic_deadlock" if Source.abnormal else "none",
                    "has_progress": False,
                }
            )
        )


@pytest.mark.parametrize("abnormal", [False, True])
async def test_real_agent_review(host, abnormal):
    Source.requests = []
    Source.abnormal = abnormal
    model = Source()
    runner = agent()
    with patch.object(runner, "_get_llm", return_value=model):
        frames = [frame async for frame in runner.stream({"query": "test"})]
    answers = [f.payload for f in frames if getattr(f, "type", None) == "answer"]
    assert answers and answers[-1]["output"] == (
        "recovered" if abnormal else "answer"
    ), str(answers)[:250]
    assert len(Source.requests) == 1
    reasoning = "".join(
        f.payload["content"] for f in frames if f.type == "llm_reasoning"
    )
    assert len(reasoning) < 30000 if abnormal else len(reasoning) == 30000
    assert model.streams == (2 if abnormal else 1)


async def stream_agent(model):
    runner = agent()
    with patch.object(runner, "_get_llm", return_value=model):
        async with asyncio.timeout(8):
            return [f async for f in runner.stream({"query": "test"})]


@pytest.mark.parametrize("verdicts", [(False,), (True, False), (True, True)])
async def test_semantic_runs_while_main_stream_remains_live(host, verdicts):
    calls = []
    judged = asyncio.Event()
    resume = asyncio.Event()
    # Unique code points avoid both literal detectors.
    text = "".join(chr(0x4000 + i) for i in range(30000))

    class Semantic(Source):
        async def stream(self, *args, **kwargs):
            self.streams += 1
            if self.streams > 1:
                yield AssistantMessageChunk(content="recovered")
                return
            yield AssistantMessageChunk(content="", reasoning_content=text)
            await judged.wait()
            yield AssistantMessageChunk(content="", reasoning_content=" ")
            resume.set()
            await asyncio.sleep(0.06)
            yield AssistantMessageChunk(content="answer")

        async def invoke(self, **kwargs):
            calls.append(kwargs)
            judged.set()
            await resume.wait()
            value = verdicts[len(calls) - 1]
            return AssistantMessage(
                content=json.dumps(
                    {
                        "abnormal": value,
                        "primary_fault": "semantic_deadlock",
                        "confidence": 0.99,
                        "has_progress": False,
                    }
                )
            )

    frames = await stream_agent(Semantic())
    assert len(calls) == len(verdicts)
    assert all(c["tools"] is None for c in calls)
    output = [f.payload["output"] for f in frames if f.type == "answer"]
    assert output == ["recovered" if all(verdicts) else "answer"]
    assert "".join(
        f.payload["content"] for f in frames if f.type == "llm_reasoning"
    ).startswith(text)


async def test_third_stop_is_terminal(host):
    class Loop(Source):
        async def stream(self, *args, **kwargs):
            self.streams += 1
            yield AssistantMessageChunk(
                content="", reasoning_content="a recurring phrase! " * 1500
            )
            await asyncio.sleep(0.05)

    model = Loop()
    Source.requests = []
    Source.abnormal = True
    frames = await stream_agent(model)
    assert model.streams == len(Source.requests) == 3
    assert any(
        f.payload.get("result_type") == "error" and "恢复失败" in f.payload["output"]
        for f in frames
        if f.type == "answer"
    )


async def test_disabled_then_reloaded(host):
    index = host.bus.output
    old = next(iter(index.entries.values()))[1]
    index.sessions.clear()
    Source.requests = []
    frames = await stream_agent(Source())
    assert not Source.requests
    assert (
        sum(len(f.payload["content"]) for f in frames if f.type == "llm_reasoning")
        == 30000
    )
    assert (await host.manager.reload("agent-ras")).status == "SUCCESS"
    assert old.revoked.is_set()
    assert len(index.entries) == 1
    assert next(iter(index.entries.values()))[1].key != old.key


async def test_nonstream_review(host):
    Source.requests = []
    Source.abnormal = False

    class Complete(Source):
        async def invoke(self, **kwargs):
            if kwargs.get("max_tokens") == 512:
                return await super().invoke(**kwargs)
            return AssistantMessage(content="a recurring phrase! " * 1500)

    runner = agent()
    with patch.object(runner, "_get_llm", return_value=Complete()):
        result = await runner.invoke({"query": "test"})
    assert len(Source.requests) == 1
    assert result["output"] == "a recurring phrase! " * 1500


async def test_real_model_client_with_scripted_http(host, monkeypatch):
    """Use the actual model and streaming client. Only HTTP replies are synthetic."""
    import httpx

    calls = []
    text = "a recurring phrase! " * 1500

    async def send(client, request, **kwargs):
        body = json.loads(request.content)
        calls.append(body)
        common = {
            "id": "test",
            "object": "chat.completion",
            "created": 1,
            "model": "gpt-3.5-turbo",
        }
        if body.get("stream"):
            chunk = {
                **common,
                "object": "chat.completion.chunk",
                "choices": [
                    {
                        "index": 0,
                        "delta": {"role": "assistant", "content": text},
                        "finish_reason": None,
                    }
                ],
            }
            end = {
                **chunk,
                "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
            }
            stream = (
                "".join("data: " + json.dumps(frame) + "\n\n" for frame in [chunk, end])
                + "data: [DONE]\n\n"
            )
            return httpx.Response(
                200,
                request=request,
                content=stream.encode(),
                headers={"content-type": "text/event-stream"},
            )
        response = {
            **common,
            "choices": [
                {
                    "index": 0,
                    "message": {
                        "role": "assistant",
                        "content": '{"abnormal":false,"primary_fault":"none"}',
                    },
                    "finish_reason": "stop",
                }
            ],
        }
        return httpx.Response(200, request=request, json=response)

    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    runner = agent()
    frames = [frame async for frame in runner.stream({"query": "hello"})]
    answers = [f.payload for f in frames if f.type == "answer"]
    assert len(calls) == 2, str(answers)[:150]
    assert calls[0]["model"] == calls[1]["model"]
    assert not calls[1].get("tools")
    assert answers[-1]["output"] == text


async def test_concurrent_sessions_do_not_share_model_or_hold(host):
    async def run(tag, confirm):
        calls = []

        class Bound(Source):
            async def invoke(self, **kwargs):
                calls.append(kwargs)
                await asyncio.sleep(0)
                return AssistantMessage(
                    content=json.dumps(
                        {
                            "abnormal": confirm,
                            "primary_fault": "semantic_deadlock" if confirm else "none",
                            "has_progress": False,
                            "confidence": 1,
                        }
                    )
                )

        runner = agent()
        with patch.object(runner, "_get_llm", return_value=Bound()):
            frames = [
                f
                async for f in runner.stream({"query": "test", "conversation_id": tag})
            ]
        assert len(calls) == 1
        return [f.payload["output"] for f in frames if f.type == "answer"]

    assert await asyncio.gather(run("w05-left", True), run("w05-right", False)) == [
        ["recovered"],
        ["answer"],
    ]


async def test_inflight_revoke_releases_held_output(host):
    entered = asyncio.Event()
    cancelled = asyncio.Event()

    class Slow(Source):
        async def invoke(self, **kwargs):
            entered.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()

    async with asyncio.timeout(6):
        run = asyncio.create_task(stream_agent(Slow()))
        await entered.wait()
        host.bus.output.clear()
        frames = await run
    assert cancelled.is_set()
    assert (
        sum(len(f.payload["content"]) for f in frames if f.type == "llm_reasoning")
        == 30000
    )
    assert [f.payload["output"] for f in frames if f.type == "answer"] == ["answer"]


async def test_timeout_creates_no_steer(host):
    from dataclasses import replace

    host.bus.output.limits = replace(host.bus.output.limits, background=0.01)

    class Slow(Source):
        async def invoke(self, **kwargs):
            await asyncio.Event().wait()

    model = Slow()
    frames = await stream_agent(model)
    assert (
        sum(len(f.payload["content"]) for f in frames if f.type == "llm_reasoning")
        == 30000
    )
    assert model.streams == 1
