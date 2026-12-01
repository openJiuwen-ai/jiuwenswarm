# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Work requests must authorize reads, writes and recall at the point of use."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from jiuwenswarm.agents.harness.common.memory.enterprise_http import EnterpriseWorkProvider, request_authorized_rail
from jiuwenswarm.agents.harness.common.memory.jiuwen_rail_builder import _work_memory_spec
from jiuwenswarm.enterprise.memory_request_auth import bind_memory_key, current_memory_key
from jiuwenswarm.enterprise.config.preferred_language import bind_preferred_language_memo
from jiuwenswarm.enterprise.tenant.tenant_context import TenantContext


@pytest.fixture(autouse=True)
def _work_request_language(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    with bind_preferred_language_memo(user_id="alice", language="en"):
        yield


def _provider(monkeypatch: pytest.MonkeyPatch, handle) -> EnterpriseWorkProvider:
    client_class = httpx.AsyncClient
    transport = httpx.MockTransport(handle)
    monkeypatch.setattr(httpx, "AsyncClient", lambda **options: client_class(transport=transport, **options))
    monkeypatch.setattr(TenantContext, "current_triple", lambda: ("org", "bot", "alice"))
    return EnterpriseWorkProvider(
        base_url="https://memory.example.test", identity_org="org", identity_user="alice", user_id="alice",
    )


@pytest.mark.asyncio
async def test_rotated_key_and_scope_are_resolved_for_every_send(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = []

    def handle(request: httpx.Request) -> httpx.Response:
        calls.append((request.headers["authorization"], json.loads(request.content)["context"]["scope"]))
        return httpx.Response(200, json={"items": []}, headers={"Set-Cookie": "session=unwanted; Path=/"})

    provider = _provider(monkeypatch, handle)
    await provider.initialize(scope_id="org", session_id="explicit-session", space="workspace")
    client = provider._client._http
    try:
        for key in ("first-test-key", "second-test-key"):
            with bind_memory_key(key):
                result = json.loads(await provider.handle_tool_call("agent_memory_search", {"query": "note"}))
                assert "error" not in result
        assert calls == [
            (f"Bearer {key}", {"org": "org", "space": "workspace", "user": "alice",
                               "agent": "jiuwenswarm", "session": "explicit-session"})
            for key in ("first-test-key", "second-test-key")
        ]
        assert not client.cookies
        assert "authorization" not in client.headers
        assert not provider._api_key
    finally:
        await provider.shutdown()
    assert client.is_closed


@pytest.mark.asyncio
async def test_mismatch_and_expired_inherited_task_never_reach_the_service(monkeypatch: pytest.MonkeyPatch) -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        pytest.fail("Unauthorized task reached the transport")

    provider = _provider(monkeypatch, handle)
    await provider.initialize(scope_id="org")
    resume = asyncio.Event()

    async def search() -> str:
        await resume.wait()
        return json.loads(await provider.handle_tool_call("agent_memory_search", {"query": "private"}))["error"]

    try:
        with bind_memory_key("synthetic-key"):
            expired = asyncio.create_task(search())
        resume.set()
        assert "missing" in await expired
        for triple in (("different-org", "bot", "alice"), ("org", "other-bot", "alice"), ("org", "bot", "bob")):
            monkeypatch.setattr(TenantContext, "current_triple", lambda: triple)
            with bind_memory_key("synthetic-key"):
                assert "bound Work user" in await search()
    finally:
        await provider.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [401, 403, 307, 503])
async def test_http_errors_do_not_echo_the_body_or_report_a_search_miss(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, status: int,
) -> None:
    calls = []

    def handle(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        return httpx.Response(status, text="secret-from-service", headers={"Location": "https://elsewhere.test"})

    provider = _provider(monkeypatch, handle)
    await provider.initialize(scope_id="org")
    try:
        with bind_memory_key("private-test-key"):
            result = json.loads(await provider.handle_tool_call("agent_memory_search", {"query": "note"}))
        assert str(status) in result["error"]
        assert "secret-from-service" not in result["error"] + caplog.text
        assert "private-test-key" not in result["error"] + caplog.text
        assert calls == ["/v1/search"]
    finally:
        await provider.shutdown()


@pytest.mark.asyncio
async def test_write_timeout_reports_unknown_outcome_without_replaying(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = []

    def handle(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        raise httpx.ReadTimeout("synthetic timeout")

    provider = _provider(monkeypatch, handle)
    await provider.initialize(scope_id="org")
    try:
        with bind_memory_key("user-test-key"):
            result = json.loads(await provider.handle_tool_call("agent_memory_conclude", {"conclusion": "note"}))
        assert "write outcome unknown" in result["error"]
        assert calls == ["/v1/add"]
    finally:
        await provider.shutdown()


@pytest.mark.asyncio
async def test_model_callbacks_drop_prefetched_content_after_authorization_changes(monkeypatch: pytest.MonkeyPatch) -> None:
    search_status = 200
    calls = []

    def handle(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        assert request.url.path == "/v1/search"
        return httpx.Response(search_status, json={"items": [{"unit_id": "id", "content": "private note"}]})

    provider = _provider(monkeypatch, handle)
    rail = request_authorized_rail(_work_memory_spec({}, "").rail_factory)(provider, scope_id="org", user_id="alice")
    writer = SimpleNamespace(add_section=AsyncMock(), clear_section=AsyncMock())
    rail.attachment_manager = SimpleNamespace(bind_context=lambda _ctx: writer)
    ctx = SimpleNamespace(inputs=SimpleNamespace(query="query"), session=None, extra={})
    try:
        with bind_memory_key("user-test-key"):
            await rail.before_invoke(ctx)
            assert "private note" in writer.add_section.await_args.kwargs["content"]
            search_status = 403
            await rail.before_model_call(ctx)
            assert calls == ["/v1/search"] * 2
            writer.add_section.assert_awaited_once()
            writer.clear_section.assert_awaited_once()
            assert rail._prefetch_cache is None
    finally:
        await provider.shutdown()


@pytest.mark.asyncio
async def test_completed_turn_writes_before_its_user_credential_expires(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(TenantContext, "current_triple", lambda: ("org", "bot", "alice"))
    started = asyncio.Event()
    finish = asyncio.Event()
    written = []

    async def sync_turn(query, output, **_scope):
        started.set()
        await finish.wait()
        written.append((current_memory_key(), query, output))

    provider = SimpleNamespace(sync_turn=sync_turn)
    rail = request_authorized_rail(_work_memory_spec({}, "").rail_factory)(provider)
    rail._initialized = True
    rail._turn_buffer = SimpleNamespace(finish=lambda ctx: (ctx.query, ctx.output))

    async def turn():
        with bind_memory_key("test-key"):
            await rail.after_invoke(SimpleNamespace(query="question", output="answer"))

    task = asyncio.create_task(turn())
    try:
        await asyncio.wait_for(started.wait(), 2)
        assert not task.done()
    finally:
        finish.set()
        await asyncio.wait_for(task, 2)
    assert written == [("test-key", "question", "answer")]


@pytest.mark.asyncio
@pytest.mark.parametrize(("failure", "expected"), [
    (401, "HTTP 401"), (403, "HTTP 403"), (503, "HTTP 503; write outcome unknown"),
    ("timeout", "write outcome unknown"), ("malformed", "write outcome unknown"),
])
async def test_automatic_writeback_records_failures_and_allows_next_turn(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, failure: int | str, expected: str,
) -> None:
    responses = [failure, 200]
    secret = "private-test-key"

    def handle(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/add"
        result = responses.pop(0)
        if result == "timeout":
            raise httpx.ReadTimeout(secret)
        if result == "malformed":
            return httpx.Response(200, text=secret)
        return httpx.Response(result, json=[] if result == 200 else {"error": secret})

    provider = _provider(monkeypatch, handle)
    rail = request_authorized_rail(_work_memory_spec({}, "").rail_factory)(provider, scope_id="org", user_id="alice")
    await provider.initialize(scope_id="org")
    rail._initialized = True
    rail._turn_buffer = SimpleNamespace(finish=lambda _: ("question", "answer"))
    try:
        with bind_memory_key(secret):
            await rail.after_invoke(SimpleNamespace())
            assert rail._sync_consecutive_failures == 1
            assert expected in caplog.text
            assert secret not in caplog.text
            await rail.after_invoke(SimpleNamespace())
            assert rail._sync_consecutive_failures == 0
            assert not responses
    finally:
        await provider.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize(("language", "expected"), [("zh", "拒绝访问"), ("en", "access denied")])
async def test_tool_access_denial_uses_request_language(
    monkeypatch: pytest.MonkeyPatch, language: str, expected: str,
) -> None:
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    provider = _provider(monkeypatch, lambda _: httpx.Response(403, text="private body"))
    await provider.initialize(scope_id="org")
    try:
        with bind_memory_key("test-key"), bind_preferred_language_memo(user_id="alice", language=language):
            result = json.loads(await provider.handle_tool_call("agent_memory_search", {"query": "note"}))
        assert expected in result["error"] and "403" in result["error"]
        assert "private body" not in result["error"]
    finally:
        await provider.shutdown()


@pytest.mark.asyncio
async def test_prefetch_filters_projects_and_deduplicates_database_hits(monkeypatch: pytest.MonkeyPatch) -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        assert payload["top_k"] == 50
        assert payload["disclosure"] == "l2"
        assert payload["filters"] == {
            "tier": {"in": ["semantic", "core", "procedural"]},
            "system_metadata.project": {"in": ["", "project"]},
        }
        items = [
            {"unit_id": "a", "content": "first"}, {"unit_id": "a", "content": "later version"},
            {"unit_id": "b", "content": "first"}, {"unit_id": "c", "content": "second"},
        ]
        return httpx.Response(200, json={"items": items})

    provider = _provider(monkeypatch, handle)
    await provider.initialize(scope_id="org")
    try:
        with bind_memory_key("user-key"):
            assert await provider.prefetch("query", project="project", top_k=200) == (
                "## AgentMemory Memory\n- first\n- second"
            )
    finally:
        await provider.shutdown()


@pytest.mark.asyncio
async def test_transport_recovers_after_five_service_failures(monkeypatch: pytest.MonkeyPatch) -> None:
    from jiuwenswarm.agents.harness.common.memory import enterprise_http

    responses = [503] * 5 + [200]
    clock = SimpleNamespace(now=100.0)
    monkeypatch.setattr(enterprise_http, "time", SimpleNamespace(monotonic=lambda: clock.now))

    def handle(request: httpx.Request) -> httpx.Response:
        return httpx.Response(responses.pop(0), json={"items": []})

    provider = _provider(monkeypatch, handle)
    await provider.initialize(scope_id="org")
    try:
        with bind_memory_key("user-key"):
            for _ in range(5):
                result = await provider.handle_tool_call("agent_memory_search", {"query": "note"})
                assert "503" in json.loads(result)["error"]
            result = await provider.handle_tool_call("agent_memory_search", {"query": "note"})
            assert "error" in json.loads(result)
            assert responses == [200]
            clock.now += 120
            result = await provider.handle_tool_call("agent_memory_search", {"query": "note"})
            assert "error" not in json.loads(result)
            assert not responses
    finally:
        await provider.shutdown()


@pytest.mark.asyncio
async def test_database_mode_only_exposes_and_dispatches_scoped_search_and_add(monkeypatch: pytest.MonkeyPatch) -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        pytest.fail("Unsupported operation reached the memory service")

    provider = _provider(monkeypatch, handle)
    schemas = provider.get_tool_schemas()
    assert {schema["name"] for schema in schemas} == {"agent_memory_search", "agent_memory_conclude"}
    prompt = provider.system_prompt_block() + json.dumps(schemas)
    await provider.initialize(scope_id="org")
    try:
        with bind_memory_key("test-key"):
            for name in (
                "agent_memory_read_md_file", "agent_memory_edit_md_file", "agent_memory_profile",
                "agent_memory_procedural", "agent_memory_video_submit", "agent_memory_video_status", "unknown",
            ):
                assert name not in prompt
                result = json.loads(await provider.handle_tool_call(name, {}))
                assert "supports only" in result["error"]
            for verb in ("read_md_file", "edit_md_file", "list", "evolve", "delete"):
                with pytest.raises(RuntimeError, match="supports only"):
                    await provider._client._post_verb(verb, {})
            await provider.on_session_end()
    finally:
        await provider.shutdown()
