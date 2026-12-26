from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from zoneinfo import ZoneInfo
import time

import pytest
from openjiuwen.harness.tools.cron import CronToolContext
from agent_gateway.cron.scheduler import CronSchedulerService
from agent_gateway.cron.domain.cron_job_mutations import build_cron_job
from agent_gateway.cron.domain.models import CronJob
from agent_gateway.cron.storage.store import CronJobStore

from jiuwenswarm.agents.harness.common.tools.cron.cron_runtime import (
    _CronToolsCronBackend,
    CronRuntimeBridge,
    _extract_legacy_params,
)
from jiuwenswarm.agents.harness.common.tools.cron import cron_tools as cron_tools_module
from jiuwenswarm.agents.harness.common.tools.cron.cron_tools import CronToolRoute, CronTools


class _TestCronJobStore(CronJobStore):
    """Test shim: gateway FileCronJobStore no longer exposes build_job."""

    @staticmethod
    def build_job(**kwargs):
        return build_cron_job(**kwargs)


class _TestableScheduler(CronSchedulerService):
    def compute_next_run(self, job: CronJob, *, now_ts: float):
        return self._compute_next_run(job, now_ts=now_ts)


def _make_job(job_id="job-1", name="test", **overrides):
    defaults = {
        "id": job_id,
        "name": name,
        "enabled": True,
        "expired": False,
        "cron_expr": "0 0 9 * * ? *",
        "timezone": "Asia/Shanghai",
        "wake_offset_seconds": 300,
        "description": "reminder",
        "targets": "tui",
        "created_at": time.time(),
        "updated_at": time.time(),
    }
    defaults.update(overrides)
    return CronJob(**defaults)


class _FakeCronTools:
    def __init__(self) -> None:
        self.routes: list[object] = []
        self.reset_tokens: list[str] = []
        self.create_payloads: list[dict] = []
        self.update_payloads: list[dict] = []

    def push_cron_route(self, route):
        self.routes.append(route)
        return "token-1"

    def reset_cron_route(self, token):
        self.reset_tokens.append(token)

    async def create_job(self, payload: dict):
        self.create_payloads.append(payload)
        return payload

    async def list_jobs(self):
        return []

    async def get_job(self, job_id: str):
        _ = job_id
        return None

    async def update_job(self, job_id: str, payload: dict):
        self.update_payloads.append(payload)
        return {"id": job_id, **payload}

    async def delete_job(self, job_id: str):
        _ = job_id
        return True

    async def delete_job_receipt(self, job_id: str):
        return {"job_id": job_id, "status": "deleted", "deleted": True, "message": ""}

    async def toggle_job(self, job_id: str, enabled: bool):
        return {"id": job_id, "enabled": enabled}

    async def preview_job(self, job_id: str, count: int = 5):
        _ = (job_id, count)
        return []

    async def run_now(self, job_id: str):
        _ = job_id
        # 与 CronTools.run_now 的真实 ack 形状一致，不要用扁平形状掩盖适配层的取值错误。
        return {"action": "run_now", "status": "ok", "data": {"run_id": "run-1"}}


class _FakeGatewayPush:
    def __init__(self) -> None:
        self.payloads: list[dict] = []

    async def send_push(self, payload: dict) -> None:
        self.payloads.append(payload)


class _RejectedGatewayPush:
    async def send_push(self, payload: dict) -> bool:
        _ = payload
        return False


def _setup_project_store(tmp_path, monkeypatch):
    root = tmp_path / "agent"
    root.mkdir()
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.session.project_store.get_agent_root_dir",
        lambda: root,
    )
    from jiuwenswarm.server.runtime.session import project_store

    project_store.invalidate_cache()
    return project_store


def _make_cron_tools(tmp_path, monkeypatch) -> tuple[CronTools, _FakeGatewayPush]:
    push = _FakeGatewayPush()
    tools = CronTools(gateway_push=push, agent_client=object(), message_handler=object())
    tools._local_store = _TestCronJobStore(path=tmp_path / "cron_jobs.json")

    async def _noop_reload() -> None:
        return None

    monkeypatch.setattr(tools, "_reload_scheduler", _noop_reload)
    return tools, push


def test_extract_legacy_params_maps_implicit_web_to_context_channel() -> None:
    context = SimpleNamespace(
        channel_id="feishu_enterprise:open_id:abc",
        session_id="sess-1",
        metadata={"request_id": "req-1"},
    )
    payload = {
        "schedule": {"kind": "cron", "expr": "*/5 * * * *"},
        "payload": {"kind": "agentTurn", "message": "ping"},
        "delivery": {"channel": "web"},
    }

    out = _extract_legacy_params(payload, context=context, require_schedule=True)

    # normalize_target_channel_id keeps the canonical enterprise channel prefix.
    assert out["targets"] == "feishu_enterprise:open_id"


def test_extract_legacy_params_delivery_channel_takes_priority_over_targets() -> None:
    context = SimpleNamespace(channel_id="feishu_enterprise:open_id:abc")
    payload = {
        "schedule": {"kind": "cron", "expr": "*/5 * * * *"},
        "payload": {"kind": "agentTurn", "message": "ping"},
        "delivery": {"channel": "web"},
        "targets": "wecom",
    }

    out = _extract_legacy_params(payload, context=context, require_schedule=True)

    assert out["targets"] == "web"


def test_extract_legacy_params_context_mode_takes_priority_over_payload() -> None:
    context = SimpleNamespace(
        channel_id="web",
        session_id="sess-1",
        mode="agent.fast",
    )
    payload = {
        "schedule": {"kind": "cron", "expr": "0 9 * * *"},
        "payload": {"kind": "agentTurn", "message": "daily report"},
        "mode": "team",
    }

    out = _extract_legacy_params(payload, context=context, require_schedule=True)

    assert out["mode"] == "agent.work.normal"


def test_extract_legacy_params_inherits_context_mode_when_missing() -> None:
    context = SimpleNamespace(channel_id="web", session_id="sess-1", mode="team")
    payload = {
        "schedule": {"kind": "cron", "expr": "0 9 * * *"},
        "payload": {"kind": "agentTurn", "message": "daily report"},
    }

    out = _extract_legacy_params(payload, context=context, require_schedule=True)

    assert out["mode"] == "team.work.normal"


def test_extract_legacy_params_defaults_to_agent_without_context_mode() -> None:
    context = SimpleNamespace(channel_id="web", session_id="sess-1")
    payload = {
        "schedule": {"kind": "cron", "expr": "0 9 * * *"},
        "payload": {"kind": "agentTurn", "message": "daily report"},
    }

    out = _extract_legacy_params(payload, context=context, require_schedule=True)

    assert out["mode"] == "agent.work.normal"


def test_extract_legacy_params_passthrough_unknown_mode() -> None:
    context = SimpleNamespace(channel_id="web", session_id="sess-1", mode="future.mode")
    payload = {
        "schedule": {"kind": "cron", "expr": "0 9 * * *"},
        "payload": {"kind": "agentTurn", "message": "daily report"},
    }

    out = _extract_legacy_params(payload, context=context, require_schedule=True)

    assert out["mode"] == "future.mode"


@pytest.mark.asyncio
async def test_ensure_scheduler_requires_message_handler() -> None:
    tools = CronTools(agent_client=object(), message_handler=None)
    scheduler = await tools.ensure_scheduler()
    assert scheduler is None


@pytest.mark.asyncio
async def test_ensure_scheduler_never_starts_second_scheduler(tmp_path, monkeypatch) -> None:
    """Phase 4 单源收敛：AgentServer 不再启动第二个调度器（即使依赖齐备）。"""
    tools = CronTools(gateway_push=_FakeGatewayPush(), agent_client=object(), message_handler=object())
    tools._local_store = _TestCronJobStore(path=tmp_path / "cron_jobs.json")

    scheduler = await tools.ensure_scheduler()

    assert scheduler is None
    assert tools._scheduler is None


@pytest.mark.asyncio
async def test_cron_tools_create_job_does_not_persist_locally(tmp_path, monkeypatch) -> None:
    """Phase 4 单源收敛：create_job 仅经 E2A 转发 Gateway，不写本地 cron_jobs.json。"""
    _setup_project_store(tmp_path, monkeypatch)
    tools, push = _make_cron_tools(tmp_path, monkeypatch)

    token = tools.push_cron_route(CronToolRoute(project_dir=""))
    try:
        job = await tools.create_job(
            {
                "id": "job-single-source",
                "name": "daily",
                "cron_expr": "0 9 * * *",
                "timezone": "Asia/Shanghai",
                "description": "hello",
                "targets": "web",
            }
        )
    finally:
        tools.reset_cron_route(token)

    assert job["id"] == "job-single-source"
    assert job["gateway_mutation_status"] == "submitted"
    # 已转发 Gateway（单源落库）
    assert len(push.payloads) == 1
    assert push.payloads[0]["body"]["action"] == "create"
    # 本地 cron_jobs.json 未被写入（单源）
    assert not (tmp_path / "cron_jobs.json").exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["session", "selection_only_session", "explicit"])
async def test_cron_backend_preserves_stable_model_selection(tmp_path, monkeypatch, source) -> None:
    """Conversation-created jobs retain the selected configuration, not just its name."""
    _setup_project_store(tmp_path, monkeypatch)
    tools, push = _make_cron_tools(tmp_path, monkeypatch)
    selection = {"type": "model", "id": "mdl_selected"}
    metadata = {} if source == "explicit" else {"model_selection": selection}
    if source == "session":
        metadata["model"] = "same-name"
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.session.session_metadata.get_session_metadata",
        lambda *args, **kwargs: metadata,
    )
    monkeypatch.setattr(
        "jiuwenswarm.runtime.cron.models.validate_cron_model",
        lambda raw: pytest.fail("Stable selections must not be resolved by legacy name"),
    )
    params = {
        "name": "stable-model",
        "schedule": {"kind": "cron", "expr": "0 9 * * *"},
        "payload": {"kind": "agentTurn", "message": "hello"},
    }
    if source == "explicit":
        params["model_selection"] = selection
    else:
        params["model_selection"] = {"type": "model", "id": "mdl_other"}
    backend = _CronToolsCronBackend(tools)
    job = await backend.create_job(
        params, context=CronToolContext(channel_id="web", session_id="web_stable_model"),
    )
    assert {key: job["model_selection"][key] for key in selection} == selection
    assert job.get("model_name") == metadata.get("model")
    assert push.payloads[0]["body"]["data"]["model_selection"] == job["model_selection"]
    assert not (tmp_path / "cron_jobs.json").exists()


@pytest.mark.asyncio
async def test_cron_backend_rejects_inherited_model_group(tmp_path, monkeypatch) -> None:
    """Inheritance must preserve the existing single-model-only cron policy."""
    _setup_project_store(tmp_path, monkeypatch)
    tools, push = _make_cron_tools(tmp_path, monkeypatch)
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.session.session_metadata.get_session_metadata",
        lambda *args, **kwargs: {"model_selection": {"type": "model_group", "id": "mgp_selected"}},
    )
    backend = _CronToolsCronBackend(tools)
    with pytest.raises(ValueError, match="Scheduled tasks only support a single model"):
        await backend.create_job(
            {"name": "group", "cron_expr": "0 9 * * *", "targets": "web", "description": "hello"},
            context=CronToolContext(channel_id="web", session_id="web_group_model"),
        )
    assert not push.payloads


@pytest.mark.asyncio
async def test_cron_tools_create_job_normalizes_and_forwards_mcp(tmp_path, monkeypatch) -> None:
    """会话级 MCP 选择随 job 转发 Gateway 落库（strip/去空/去重后）。"""
    _setup_project_store(tmp_path, monkeypatch)
    tools, push = _make_cron_tools(tmp_path, monkeypatch)

    token = tools.push_cron_route(CronToolRoute(project_dir=""))
    try:
        job = await tools.create_job(
            {
                "id": "job-with-mcp",
                "name": "daily",
                "cron_expr": "0 9 * * *",
                "timezone": "Asia/Shanghai",
                "description": "hello",
                "targets": "web",
                "mcp": [" feishu-doc ", "github", "github", ""],
            }
        )
    finally:
        tools.reset_cron_route(token)

    assert job["mcp"] == ["feishu-doc", "github"]
    forwarded = push.payloads[0]["body"]["data"]
    assert forwarded["mcp"] == ["feishu-doc", "github"]


@pytest.mark.asyncio
async def test_cron_tools_create_job_without_mcp_omits_field(tmp_path, monkeypatch) -> None:
    """未传 mcp 的 job 不带该字段（旧 job 行为与改造前一致）。"""
    _setup_project_store(tmp_path, monkeypatch)
    tools, push = _make_cron_tools(tmp_path, monkeypatch)

    token = tools.push_cron_route(CronToolRoute(project_dir=""))
    try:
        job = await tools.create_job(
            {
                "id": "job-no-mcp",
                "name": "daily",
                "cron_expr": "0 9 * * *",
                "timezone": "Asia/Shanghai",
                "description": "hello",
                "targets": "web",
            }
        )
    finally:
        tools.reset_cron_route(token)

    assert "mcp" not in job
    assert "mcp" not in push.payloads[0]["body"]["data"]


def test_cron_ptc_aliases_match_ptc_entry_modes() -> None:
    from jiuwenswarm.agents.harness.ptc.config import _PTC_MODE_ALIASES
    from jiuwenswarm.runtime.cron.models import _CRON_JOB_MODE_ALIASES

    cron_aliases = {name for name in _CRON_JOB_MODE_ALIASES if name.partition(".")[0] == "ptc"}
    assert cron_aliases == _PTC_MODE_ALIASES


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("ptc", "agent.work.normal"),
        ("ptc.work", "agent.work.normal"),
        ("ptc.work.normal", "agent.work.normal"),
        ("ptc.work.plan", "agent.work.plan"),
        ("ptc.code", "agent.code.normal"),
        ("ptc.code.normal", "agent.code.normal"),
        ("ptc.code.plan", "agent.code.plan"),
    ],
)
def test_ptc_cron_mode_is_only_an_input_alias(source, expected) -> None:
    from jiuwenswarm.runtime.cron.models import (
        coerce_cron_job_mode,
        cron_job_modes_for_tools,
        normalize_cron_job_mode,
    )

    assert normalize_cron_job_mode(source) == coerce_cron_job_mode(source) == expected
    assert source not in cron_job_modes_for_tools()
    with pytest.raises(ValueError, match="Invalid cron job mode"):
        normalize_cron_job_mode(source + ".unknown")


@pytest.mark.asyncio
async def test_ptc_cron_update_at_submits_single_agent_mode(tmp_path, monkeypatch) -> None:
    _setup_project_store(tmp_path, monkeypatch)
    tools, push = _make_cron_tools(tmp_path, monkeypatch)
    monkeypatch.setattr(tools, "_view_job", AsyncMock(return_value=_make_job()))
    backend = _CronToolsCronBackend(cron_tools=tools, message_handler=None)
    await backend.update_job(
        "job-1",
        {"schedule": {"kind": "at", "at": "2032-01-02T10:30:00+08:00"}},
        context=CronToolContext(channel_id="web", session_id="ptc-test", mode="ptc.code.normal"),
    )
    patch = push.payloads[0]["body"]["data"]["patch"]
    assert patch["mode"] == "agent.code.normal"
    assert "2032" in patch["cron_expr"]


@pytest.mark.asyncio
async def test_cron_tools_update_job_clears_mcp_with_empty_list(tmp_path, monkeypatch) -> None:
    """update patch mcp=[] → 归 None（清除选择，执行时回到全局默认集）。"""
    _setup_project_store(tmp_path, monkeypatch)
    tools, push = _make_cron_tools(tmp_path, monkeypatch)
    existing = _make_job("job-clear-mcp", name="existing", mcp=["feishu-doc"])
    monkeypatch.setattr(tools, "_view_job", AsyncMock(return_value=existing))

    token = tools.push_cron_route(CronToolRoute(project_dir=""))
    try:
        await tools.update_job("job-clear-mcp", {"mcp": []})
    finally:
        tools.reset_cron_route(token)

    patch = push.payloads[0]["body"]["data"]["patch"]
    assert patch["mcp"] is None


@pytest.mark.asyncio
async def test_cron_tools_read_gateway_snapshot_after_local_store_is_empty(tmp_path, monkeypatch) -> None:
    """AgentOS jobs remain manageable after an AgentServer process restart."""
    tools, _ = _make_cron_tools(tmp_path, monkeypatch)
    job = _make_job("gateway-only-job", name="from-gateway")
    monkeypatch.setattr(cron_tools_module, "_gateway_jobs_snapshots", {"user-a": {job.id: job}})

    assert await tools._local_store.list_jobs() == []
    token = tools.push_cron_route(CronToolRoute(request_id="req-a", user_id="user-a"))
    try:
        jobs = await tools.list_jobs()
    finally:
        tools.reset_cron_route(token)

    assert [row["id"] for row in jobs] == ["gateway-only-job"]
    token = tools.push_cron_route(CronToolRoute(request_id="req-a", user_id="user-a"))
    try:
        assert (await tools.get_job("gateway-only-job"))["name"] == "from-gateway"
    finally:
        tools.reset_cron_route(token)


@pytest.mark.asyncio
async def test_cron_tools_keep_agentos_snapshots_and_pending_views_user_scoped(tmp_path, monkeypatch) -> None:
    """Concurrent AgentOS users on one AgentServer must never share cron views."""
    tools, _ = _make_cron_tools(tmp_path, monkeypatch)
    job_a = _make_job("job-a", name="A", user_id="user-a")
    job_b = _make_job("job-b", name="B", user_id="user-b")
    monkeypatch.setattr(
        cron_tools_module,
        "_gateway_jobs_snapshots",
        {"user-a": {job_a.id: job_a}, "user-b": {job_b.id: job_b}},
    )

    token_a = tools.push_cron_route(CronToolRoute(request_id="req-a", user_id="user-a"))
    try:
        tools._pending_view_for_route()["pending-a"] = _make_job("pending-a", name="pending A")
        assert {row["id"] for row in await tools.list_jobs()} == {"pending-a", "job-a"}
    finally:
        tools.reset_cron_route(token_a)

    token_b = tools.push_cron_route(CronToolRoute(request_id="req-b", user_id="user-b"))
    try:
        assert [row["id"] for row in await tools.list_jobs()] == ["job-b"]
    finally:
        tools.reset_cron_route(token_b)


@pytest.mark.asyncio
async def test_cron_tools_reports_gateway_delivery_failure() -> None:
    """A disconnected Gateway must not be reported as a forwarded cron request."""
    tools = CronTools(gateway_push=_RejectedGatewayPush())

    with pytest.raises(RuntimeError, match="could not be delivered"):
        await tools._send("create", {"id": "job-1"})


@pytest.mark.asyncio
async def test_cron_tools_runtime_host_transport_waits_for_gateway_ack(
    monkeypatch,
) -> None:
    """The Runtime host adapter keeps develop's Gateway validation round trip."""
    payloads: list[dict] = []

    async def _send(payload: dict) -> bool:
        payloads.append(payload)
        cron_tools_module.resolve_gateway_cron_command_ack(
            payload["body"]["command_id"],
            {"data": {"id": "job-1"}},
        )
        return True

    monkeypatch.setattr(cron_tools_module, "send_runtime_push", _send)
    result = await CronTools()._send("get", {"job_id": "job-1"})

    assert result == {
        "action": "get",
        "status": "ok",
        "data": {"id": "job-1"},
    }
    assert payloads[0]["body"]["action"] == "get"


@pytest.mark.asyncio
async def test_cron_tools_delete_missing_job_returns_false_without_push(
    tmp_path, monkeypatch,
) -> None:
    """与迁移前 store 契约一致：job 不存在时 delete 返回 False，不提交 Gateway。"""
    tools, push = _make_cron_tools(tmp_path, monkeypatch)

    assert await tools.delete_job("no-such-job") is False
    assert push.payloads == []


def _make_ack_cron_tools(tmp_path, monkeypatch, ack: dict) -> tuple[CronTools, list[dict]]:
    """CronTools on the production transport: Gateway answers each command with ``ack``."""
    payloads: list[dict] = []

    async def _send(payload: dict) -> bool:
        payloads.append(payload)
        cron_tools_module.resolve_gateway_cron_command_ack(payload["body"]["command_id"], ack)
        return True

    monkeypatch.setattr(cron_tools_module, "send_runtime_push", _send)
    tools = CronTools(agent_client=object(), message_handler=object())
    tools._local_store = _TestCronJobStore(path=tmp_path / "cron_jobs.json")
    job = _make_job("job-live", name="live")
    monkeypatch.setattr(cron_tools_module, "_gateway_jobs_snapshots", {"user-a": {job.id: job}})
    return tools, payloads


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "ack, status, deleted, still_listed",
    [
        ({"data": {"deleted": True}}, "deleted", True, False),
        ({"data": {"deleted": False}}, "not_deleted", False, True),
        ({"data": {"id": "job-live"}}, "pending", True, False),
    ],
)
async def test_cron_tools_delete_receipt_follows_the_gateway_ack(
    tmp_path, monkeypatch, ack, status, deleted, still_listed,
) -> None:
    """Only Gateway's ``deleted: true`` confirms a delete; ``deleted: false`` keeps the job in view."""
    from openjiuwen.harness.tools.cron import delete_receipt

    tools, payloads = _make_ack_cron_tools(tmp_path, monkeypatch, ack)
    token = tools.push_cron_route(CronToolRoute(request_id="req-del", user_id="user-a"))
    try:
        receipt = await tools.delete_job_receipt("job-live")
        listed = {job.id for job in await tools._view_jobs()}  # This process's view of the jobs.
    finally:
        tools.reset_cron_route(token)

    assert receipt["job_id"] == "job-live" and receipt["status"] == status
    assert receipt["deleted"] is (status == "deleted") and receipt["message"]
    assert ("job-live" in listed) is still_listed
    assert [p["body"]["action"] for p in payloads] == ["delete"]
    assert delete_receipt("job-live", receipt)["status"] == status, "the core tool reads it as is"
    tools2, _ = _make_ack_cron_tools(tmp_path, monkeypatch, ack)
    token = tools2.push_cron_route(CronToolRoute(request_id="req-del-2", user_id="user-a"))
    try:
        assert await tools2.delete_job("job-live") is deleted, "the bool API keeps its meaning"
    finally:
        tools2.reset_cron_route(token)


@pytest.mark.asyncio
async def test_cron_tools_delete_gateway_error_still_raises(tmp_path, monkeypatch) -> None:
    """A Gateway error (e.g. an unknown job) raises, as before; the revert reports it as failed."""
    tools, _ = _make_ack_cron_tools(tmp_path, monkeypatch, {"error": "job not found"})
    token = tools.push_cron_route(CronToolRoute(request_id="req-err", user_id="user-a"))
    try:
        with pytest.raises(RuntimeError, match="job not found"):
            await tools.delete_job_receipt("job-gone")
    finally:
        tools.reset_cron_route(token)


@pytest.mark.asyncio
async def test_cron_tools_delete_on_a_transport_without_ack_is_pending(tmp_path, monkeypatch) -> None:
    """A transport that only accepts the frame cannot confirm the delete: the job may still exist."""
    tools, push = _make_cron_tools(tmp_path, monkeypatch)
    job = _make_job("job-live", name="live")
    monkeypatch.setattr(cron_tools_module, "_gateway_jobs_snapshots", {"user-a": {job.id: job}})
    token = tools.push_cron_route(CronToolRoute(request_id="req-sub", user_id="user-a"))
    try:
        receipt = await tools.delete_job_receipt("job-live")
    finally:
        tools.reset_cron_route(token)

    assert receipt["status"] == "pending" and receipt["deleted"] is False
    assert "not confirmed" in receipt["message"]
    assert [p["body"]["action"] for p in push.payloads] == ["delete"]
    missing = await tools.delete_job_receipt("no-such-job")
    assert missing == {"job_id": "no-such-job", "status": "not_deleted", "deleted": False, "message": "job not found"}
    assert len(push.payloads) == 1, "an unknown job is not sent"


@pytest.mark.asyncio
async def test_cron_tools_toggle_missing_job_raises_key_error(
    tmp_path, monkeypatch,
) -> None:
    """与迁移前 store 契约一致：job 不存在时 toggle 抛 KeyError（不假成功）。"""
    tools, push = _make_cron_tools(tmp_path, monkeypatch)

    with pytest.raises(KeyError):
        await tools.toggle_job("no-such-job", True)
    assert push.payloads == []


@pytest.mark.asyncio
async def test_cron_tools_delete_and_toggle_existing_job_still_push(
    tmp_path, monkeypatch,
) -> None:
    """job 存在（Gateway 快照可见）时 delete/toggle 照常提交 Gateway 单源。"""
    tools, push = _make_cron_tools(tmp_path, monkeypatch)
    job = _make_job("job-live", name="live")
    monkeypatch.setattr(
        cron_tools_module, "_gateway_jobs_snapshots", {"user-a": {job.id: job}}
    )

    token = tools.push_cron_route(CronToolRoute(request_id="req-op", user_id="user-a"))
    try:
        # 先 toggle 后 delete：delete 会把 job 记入 pending_deletes，
        # 同 scope 内后续 toggle 将不可见（与迁移前删除语义一致）。
        toggled = await tools.toggle_job("job-live", False)
        assert toggled["gateway_mutation_status"] == "submitted"
        assert await tools.delete_job("job-live") is True
    finally:
        tools.reset_cron_route(token)

    actions = [p["body"]["action"] for p in push.payloads]
    assert actions == ["toggle", "delete"]


@pytest.mark.asyncio
async def test_cron_tools_missing_agentos_snapshot_still_forwards_mutations(
    tmp_path, monkeypatch,
) -> None:
    """AgentOS snapshot sync is best-effort; Gateway remains authoritative."""
    tools, push = _make_cron_tools(tmp_path, monkeypatch)
    monkeypatch.setattr(cron_tools_module, "_gateway_jobs_snapshots", {})
    token = tools.push_cron_route(CronToolRoute(request_id="req-missing", user_id="user-a"))
    try:
        assert await tools.delete_job("job-live") is True
        toggled = await tools.toggle_job("job-toggle", False)
    finally:
        tools.reset_cron_route(token)

    assert toggled["gateway_mutation_status"] == "submitted"
    assert [p["body"]["action"] for p in push.payloads] == ["delete", "toggle"]


@pytest.mark.asyncio
async def test_agentos_cron_update_rebinds_project_without_snapshot(tmp_path, monkeypatch):
    project_store = _setup_project_store(tmp_path, monkeypatch)
    project_dir = tmp_path / "target-project"
    project_dir.mkdir()
    project = project_store.create_project("Target", str(project_dir))
    monkeypatch.setenv("JIUWENSWARM_RUNTIME_PROFILE", "agentos")
    monkeypatch.setattr(cron_tools_module, "_gateway_jobs_snapshots", {})
    tools = CronTools()
    existing = _make_job(user_id="user-a", work_mode="work")
    send = AsyncMock(side_effect=[
        {"data": existing.to_dict()},
        {"data": {"id": existing.id, "project_id": project.project_id}},
    ])
    monkeypatch.setattr(tools, "_send", send)
    token = tools.push_cron_route(CronToolRoute(request_id="req-rebind", user_id="user-a"))
    try:
        result = await tools.update_job(existing.id, {"project_dir": str(project_dir)})
    finally:
        tools.reset_cron_route(token)

    assert result["project_id"] == project.project_id
    assert [call.args for call in send.await_args_list] == [
        ("get", {"job_id": existing.id}),
        ("update", {
            "job_id": existing.id,
            "patch": {"project_id": project.project_id, "work_mode": "work"},
        }),
    ]


@pytest.mark.asyncio
async def test_cron_tools_pending_scopes_recycled_after_ttl(tmp_path, monkeypatch) -> None:
    """pending scope 过期后由后续访问惰性回收，不随请求无限累积。"""
    tools, _ = _make_cron_tools(tmp_path, monkeypatch)

    token = tools.push_cron_route(CronToolRoute(request_id="req-old", user_id="user-a"))
    try:
        tools._pending_view_for_route()["job-ghost"] = _make_job("job-ghost")
    finally:
        tools.reset_cron_route(token)
    assert "request:req-old" in tools._pending_views

    # 把该 scope 的活跃时间回拨到 TTL 之外，再以新请求触发惰性回收
    tools._pending_scope_last_used["request:req-old"] = (
        time.monotonic() - cron_tools_module._PENDING_SCOPE_TTL_SEC - 1.0
    )
    token = tools.push_cron_route(CronToolRoute(request_id="req-new", user_id="user-a"))
    try:
        tools._pending_view_for_route()
    finally:
        tools.reset_cron_route(token)

    assert "request:req-old" not in tools._pending_views
    assert "request:req-old" not in tools._pending_scope_last_used
    assert "request:req-new" in tools._pending_scope_last_used


@pytest.mark.asyncio
async def test_cron_tools_pending_scopes_capped(tmp_path, monkeypatch) -> None:
    """request_id 病理抖动时 scope 数量受硬上限约束（按最久未使用驱逐）。"""
    tools, _ = _make_cron_tools(tmp_path, monkeypatch)
    cap = cron_tools_module._PENDING_SCOPE_MAX
    for i in range(cap + 5):
        scope = f"request:r{i}"
        tools._pending_scope_last_used[scope] = float(i)
        tools._pending_views[scope] = {}

    token = tools.push_cron_route(CronToolRoute(request_id="req-cap", user_id="user-a"))
    try:
        tools._pending_view_for_route()
    finally:
        tools.reset_cron_route(token)

    assert len(tools._pending_scope_last_used) <= cap
    # 最旧的 scope 被驱逐，当前 scope 保留
    assert "request:r0" not in tools._pending_scope_last_used
    assert "request:req-cap" in tools._pending_scope_last_used


@pytest.mark.asyncio
async def test_cron_tools_run_now_returns_gateway_run_id(tmp_path, monkeypatch) -> None:
    """P2：run_now 等待 Gateway 经 cron.run_now.ack 回传的 run_id。"""
    _setup_project_store(tmp_path, monkeypatch)
    tools, push = _make_cron_tools(tmp_path, monkeypatch)
    token = tools.push_cron_route(CronToolRoute(request_id="req-run", user_id="user-a"))
    try:
        task = asyncio.create_task(tools.run_now("job-1"))
        # 让 run_now 已发出 push 并进入等待 ack 状态
        await asyncio.sleep(0.05)
        cron_tools_module.resolve_gateway_run_ack("req-run", "job-1:1710000000")
        result = await asyncio.wait_for(task, timeout=2)
    finally:
        tools.reset_cron_route(token)

    assert result["status"] == "ok"
    assert result["data"]["run_id"] == "job-1:1710000000"
    assert push.payloads[-1]["body"]["action"] == "run_now"


@pytest.mark.asyncio
async def test_cron_tools_run_now_without_request_id_degrades(tmp_path, monkeypatch) -> None:
    """单用户 legacy（无 request_id）不等待 ack，直接返回 submitted。"""
    _setup_project_store(tmp_path, monkeypatch)
    tools, _push = _make_cron_tools(tmp_path, monkeypatch)
    token = tools.push_cron_route(CronToolRoute())
    try:
        result = await tools.run_now("job-1")
    finally:
        tools.reset_cron_route(token)

    assert result["status"] == "submitted"
    assert not (result.get("data") or {}).get("run_id")


@pytest.mark.asyncio
async def test_cron_tools_run_now_ack_timeout_degrades(tmp_path, monkeypatch) -> None:
    """P2：ack 超时降级为 submitted，不阻塞 agent 主流程。"""
    _setup_project_store(tmp_path, monkeypatch)
    tools, _push = _make_cron_tools(tmp_path, monkeypatch)
    monkeypatch.setattr(cron_tools_module, "_RUN_NOW_ACK_TIMEOUT_SEC", 0.1)
    token = tools.push_cron_route(CronToolRoute(request_id="req-timeout", user_id="user-a"))
    try:
        result = await tools.run_now("job-1")
    finally:
        tools.reset_cron_route(token)

    assert result["status"] == "submitted"


@pytest.mark.asyncio
async def test_cron_backend_create_job_pushes_and_resets_route() -> None:
    cron_tools = _FakeCronTools()
    backend = _CronToolsCronBackend(cron_tools=cron_tools, message_handler=None)
    context = SimpleNamespace(
        channel_id="web",
        session_id="sess-1",
        metadata={"request_id": "req-123"},
    )

    await backend.create_job(
        {
            "id": "job-1",
            "schedule": {"kind": "cron", "expr": "*/5 * * * *"},
            "payload": {"kind": "agentTurn", "message": "hello"},
            "delivery": {"channel": "web"},
        },
        context=context,
    )

    assert len(cron_tools.routes) == 1
    assert cron_tools.routes[0].request_id == "req-123"
    assert cron_tools.routes[0].channel_id == "web"
    assert cron_tools.routes[0].session_id == "sess-1"
    assert cron_tools.reset_tokens == ["token-1"]
    assert cron_tools.create_payloads[0]["id"] == "job-1"


@pytest.mark.asyncio
async def test_cron_backend_create_job_inherits_team_session_mode(monkeypatch) -> None:
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.session.session_metadata.get_session_metadata",
        lambda session_id, cache_bust=False: {
            "mode": "team.work.normal" if session_id == "team-session" else "",
        },
    )
    cron_tools = _FakeCronTools()
    backend = _CronToolsCronBackend(cron_tools=cron_tools, message_handler=None)
    context = SimpleNamespace(
        channel_id="web",
        session_id="team-session",
        mode="agent.work.normal",  # The leader's tool context can be agent mode.
        metadata={},
    )

    await backend.create_job(
        {
            "schedule": {"kind": "cron", "expr": "0 0 2 * * ? *"},
            "payload": {"kind": "agentTurn", "message": "提醒上班"},
            "delivery": {"channel": "web"},
        },
        context=context,
    )

    assert cron_tools.create_payloads[0]["mode"] == "team.work.normal"


@pytest.mark.asyncio
async def test_cron_backend_create_job_forces_delete_after_run_for_one_shot() -> None:
    """一次性任务必须带 delete_after_run，否则点「立即执行」后到点还会再跑一次（#7919）。"""
    cron_tools = _FakeCronTools()
    backend = _CronToolsCronBackend(cron_tools=cron_tools, message_handler=None)
    context = SimpleNamespace(channel_id="web", session_id="sess-1", metadata={})

    await backend.create_job(
        {
            "schedule": {"kind": "cron", "expr": "0 30 17 29 4 ? 2027"},
            "payload": {"kind": "agentTurn", "message": "提醒"},
            "delivery": {"channel": "web"},
        },
        context=context,
    )

    assert cron_tools.create_payloads[0]["delete_after_run"] is True


@pytest.mark.asyncio
async def test_cron_backend_create_job_one_shot_overrides_explicit_false() -> None:
    cron_tools = _FakeCronTools()
    backend = _CronToolsCronBackend(cron_tools=cron_tools, message_handler=None)
    context = SimpleNamespace(channel_id="web", session_id="sess-1", metadata={})

    await backend.create_job(
        {
            "schedule": {"kind": "cron", "expr": "0 30 17 29 4 ? 2027"},
            "payload": {"kind": "agentTurn", "message": "提醒"},
            "delivery": {"channel": "web"},
            "deleteAfterRun": False,
        },
        context=context,
    )

    assert cron_tools.create_payloads[0]["delete_after_run"] is True


@pytest.mark.asyncio
async def test_cron_backend_create_job_kind_at_is_one_shot() -> None:
    cron_tools = _FakeCronTools()
    backend = _CronToolsCronBackend(cron_tools=cron_tools, message_handler=None)
    context = SimpleNamespace(channel_id="web", session_id="sess-1", metadata={})

    await backend.create_job(
        {
            "schedule": {"kind": "at", "at": "2027-04-29T17:30:00+08:00"},
            "payload": {"kind": "agentTurn", "message": "提醒"},
            "delivery": {"channel": "web"},
        },
        context=context,
    )

    assert cron_tools.create_payloads[0]["delete_after_run"] is True


@pytest.mark.asyncio
async def test_cron_backend_create_job_keeps_recurring_untouched() -> None:
    cron_tools = _FakeCronTools()
    backend = _CronToolsCronBackend(cron_tools=cron_tools, message_handler=None)
    context = SimpleNamespace(channel_id="web", session_id="sess-1", metadata={})

    await backend.create_job(
        {
            "schedule": {"kind": "cron", "expr": "0 0 2 * * ? *"},
            "payload": {"kind": "agentTurn", "message": "提醒"},
            "delivery": {"channel": "web"},
        },
        context=context,
    )

    assert "delete_after_run" not in cron_tools.create_payloads[0]


@pytest.mark.asyncio
async def test_cron_backend_update_job_forces_delete_after_run_for_one_shot() -> None:
    cron_tools = _FakeCronTools()
    backend = _CronToolsCronBackend(cron_tools=cron_tools, message_handler=None)

    await backend.update_job("job-1", {"cron_expr": "0 30 17 29 4 ? 2027"})

    assert cron_tools.update_payloads[0]["delete_after_run"] is True


@pytest.mark.asyncio
async def test_cron_backend_update_job_without_cron_expr_stays_untouched() -> None:
    cron_tools = _FakeCronTools()
    backend = _CronToolsCronBackend(cron_tools=cron_tools, message_handler=None)

    await backend.update_job("job-1", {"description": "改个描述"})

    assert "delete_after_run" not in cron_tools.update_payloads[0]


@pytest.mark.asyncio
async def test_cron_backend_uses_bound_context_for_operations_without_context() -> None:
    """list/get/delete/toggle/preview/run_now 无显式 context 时回退 build_tools() 绑定的稳定上下文。"""
    from openjiuwen.harness.tools.cron import delete_receipt

    cron_tools = _FakeCronTools()
    backend = _CronToolsCronBackend(cron_tools=cron_tools, message_handler=None)
    context = SimpleNamespace(
        channel_id="web",
        session_id="sess-bound",
        metadata={"request_id": "req-bound"},
        user_id="user-42",
    )
    backend.bind_context(context)

    await backend.list_jobs()
    await backend.get_job("job-1")
    receipt = await backend.delete_job_receipt("job-1")
    assert delete_receipt("job-1", receipt)["status"] == "deleted", "the backend passes the receipt on"
    await backend.toggle_job("job-1", True)
    await backend.preview_job("job-1", 3)
    await backend.run_now("job-1")

    # 每个操作都 push/reset 了 route，且携带绑定上下文的路由键
    assert len(cron_tools.routes) == 6
    for route in cron_tools.routes:
        assert route.request_id == "req-bound"
        assert route.channel_id == "web"
        assert route.session_id == "sess-bound"
        assert route.user_id == "user-42"
    assert len(cron_tools.reset_tokens) == 6


@pytest.mark.asyncio
async def test_cron_backend_run_now_reads_nested_gateway_run_id() -> None:
    """Gateway ack 的 run_id 在 data 里，适配层不能读顶层导致永远回空串。"""
    cron_tools = _FakeCronTools()
    backend = _CronToolsCronBackend(cron_tools=cron_tools, message_handler=None)

    assert await backend.run_now("job-1") == "run-1"


@pytest.mark.asyncio
async def test_cron_backend_run_now_stays_empty_without_ack_payload() -> None:
    """未等到 ack（status=submitted、data=None）时保持空串，不算失败。"""
    cron_tools = _FakeCronTools()
    backend = _CronToolsCronBackend(cron_tools=cron_tools, message_handler=None)

    async def _submitted(job_id: str):
        _ = job_id
        return {"action": "run_now", "status": "submitted", "data": None}

    cron_tools.run_now = _submitted
    assert await backend.run_now("job-1") == ""


@pytest.mark.asyncio
async def test_cron_backend_run_now_keeps_legacy_flat_shape_compatible() -> None:
    """顶层 run_id 的旧形状仍要能取到，兼容其他 CronTools 实现。"""
    cron_tools = _FakeCronTools()
    backend = _CronToolsCronBackend(cron_tools=cron_tools, message_handler=None)

    async def _flat(job_id: str):
        _ = job_id
        return {"run_id": "legacy-1"}

    cron_tools.run_now = _flat
    assert await backend.run_now("job-1") == "legacy-1"


@pytest.mark.asyncio
async def test_cron_backend_explicit_context_wins_over_bound_context() -> None:
    cron_tools = _FakeCronTools()
    backend = _CronToolsCronBackend(cron_tools=cron_tools, message_handler=None)
    backend.bind_context(
        SimpleNamespace(
            channel_id="web",
            session_id="sess-bound",
            metadata={"request_id": "req-bound"},
            user_id="user-42",
        )
    )
    explicit = SimpleNamespace(
        channel_id="tui",
        session_id="sess-explicit",
        metadata={"request_id": "req-explicit"},
    )

    await backend.create_job(
        {
            "id": "job-2",
            "schedule": {"kind": "cron", "expr": "*/5 * * * *"},
            "payload": {"kind": "agentTurn", "message": "hi"},
            "delivery": {"channel": "tui"},
        },
        context=explicit,
    )

    assert len(cron_tools.routes) == 1
    assert cron_tools.routes[0].request_id == "req-explicit"
    assert cron_tools.routes[0].channel_id == "tui"
    assert cron_tools.routes[0].session_id == "sess-explicit"
    assert cron_tools.routes[0].user_id == ""


@pytest.mark.asyncio
async def test_cron_tools_create_job_resolves_route_project_dir(tmp_path, monkeypatch) -> None:
    project_store = _setup_project_store(tmp_path, monkeypatch)
    project_dir = tmp_path / "project-a"
    project_dir.mkdir()
    project = project_store.create_project("P1", str(project_dir))
    tools, push = _make_cron_tools(tmp_path, monkeypatch)

    token = tools.push_cron_route(CronToolRoute(project_dir=str(project_dir)))
    try:
        job = await tools.create_job(
            {
                "id": "job-1",
                "name": "daily",
                "cron_expr": "0 9 * * *",
                "timezone": "Asia/Shanghai",
                "description": "hello",
                "targets": "web",
            }
        )
    finally:
        tools.reset_cron_route(token)

    assert job["project_id"] == project.project_id
    synced = push.payloads[-1]["body"]["data"]
    assert synced["project_dir"] == str(project_dir)
    assert synced["project_id"] == project.project_id


@pytest.mark.asyncio
async def test_cron_tools_create_job_uses_route_project_id_and_work_mode(
    tmp_path, monkeypatch,
) -> None:
    project_store = _setup_project_store(tmp_path, monkeypatch)
    project_dir = tmp_path / "shared-project"
    project_dir.mkdir()
    project_store.create_project("WorkP", str(project_dir), work_mode="work")
    code_project = project_store.create_project("CodeP", str(project_dir), work_mode="code")
    tools, push = _make_cron_tools(tmp_path, monkeypatch)
    # 本测试断言 route 上下文 model_name 透传，不依赖外部模型配置：patch 掉
    # 严格校验，与 test_cron_tools_update_job_validates_model 保持一致。
    monkeypatch.setattr(
        "jiuwenswarm.runtime.cron.models.validate_cron_model",
        lambda raw: str(raw).strip() or None,
    )

    token = tools.push_cron_route(
        CronToolRoute(
            project_dir=str(project_dir),
            project_id=code_project.project_id,
            work_mode="code",
            model_name="deepseek-v4-flash",
        )
    )
    try:
        job = await tools.create_job(
            {
                "id": "job-route-project",
                "name": "daily",
                "cron_expr": "0 9 * * *",
                "timezone": "Asia/Shanghai",
                "description": "hello",
                "targets": "web",
            }
        )
    finally:
        tools.reset_cron_route(token)

    assert job["project_id"] == code_project.project_id
    assert job["work_mode"] == "code"
    assert job["model_name"] == "deepseek-v4-flash"
    synced = push.payloads[-1]["body"]["data"]
    assert synced["project_id"] == code_project.project_id
    assert synced["work_mode"] == "code"
    assert synced["model_name"] == "deepseek-v4-flash"


@pytest.mark.asyncio
async def test_cron_tools_create_job_uses_route_user_id(tmp_path, monkeypatch) -> None:
    """AgentOS 下 agent 创建的 job 继承路由上下文 user_id，web 端按用户隔离时可见。"""
    _setup_project_store(tmp_path, monkeypatch)
    tools, push = _make_cron_tools(tmp_path, monkeypatch)

    token = tools.push_cron_route(CronToolRoute(user_id="user-42"))
    try:
        job = await tools.create_job(
            {
                "id": "job-route-user",
                "name": "daily",
                "cron_expr": "0 9 * * *",
                "timezone": "Asia/Shanghai",
                "description": "hello",
                "targets": "web",
            }
        )
    finally:
        tools.reset_cron_route(token)

    assert job["user_id"] == "user-42"
    synced = push.payloads[-1]["body"]["data"]
    assert synced["user_id"] == "user-42"


@pytest.mark.asyncio
async def test_cron_tools_create_job_prefers_explicit_user_id_over_route(tmp_path, monkeypatch) -> None:
    """显式工具参数 user_id 优先于路由上下文（如 web 手动创建链路透传）。"""
    _setup_project_store(tmp_path, monkeypatch)
    tools, push = _make_cron_tools(tmp_path, monkeypatch)

    token = tools.push_cron_route(CronToolRoute(user_id="user-route"))
    try:
        job = await tools.create_job(
            {
                "id": "job-explicit-user",
                "name": "daily",
                "cron_expr": "0 9 * * *",
                "timezone": "Asia/Shanghai",
                "description": "hello",
                "targets": "web",
                "user_id": "user-explicit",
            }
        )
    finally:
        tools.reset_cron_route(token)

    assert job["user_id"] == "user-explicit"
    synced = push.payloads[-1]["body"]["data"]
    assert synced["user_id"] == "user-explicit"


@pytest.mark.asyncio
async def test_cron_tools_create_job_rejects_relative_project_dir(tmp_path, monkeypatch) -> None:
    _setup_project_store(tmp_path, monkeypatch)
    tools, push = _make_cron_tools(tmp_path, monkeypatch)

    token = tools.push_cron_route(CronToolRoute(project_dir="relative/path"))
    try:
        with pytest.raises(ValueError, match="project_dir must be an absolute path"):
            await tools.create_job(
                {
                    "id": "job-1",
                    "name": "daily",
                    "cron_expr": "0 9 * * *",
                    "timezone": "Asia/Shanghai",
                    "description": "hello",
                    "targets": "web",
                }
            )
    finally:
        tools.reset_cron_route(token)

    assert push.payloads == []
    assert await tools.list_jobs() == []


@pytest.mark.asyncio
async def test_cron_tools_update_job_resolves_project_dir_and_syncs_public_patch(
    tmp_path, monkeypatch
) -> None:
    project_store = _setup_project_store(tmp_path, monkeypatch)
    project_dir = tmp_path / "project-b"
    project_dir.mkdir()
    project = project_store.create_project("P2", str(project_dir))
    tools, push = _make_cron_tools(tmp_path, monkeypatch)
    await tools._local_store.create_job(
        job_id="job-1",
        name="daily",
        cron_expr="0 9 * * *",
        timezone="Asia/Shanghai",
        description="hello",
        targets="web",
    )

    job = await tools.update_job(
        "job-1",
        {"project_dir": str(project_dir), "project_id": "proj_should_be_ignored"},
    )

    assert job["project_id"] == project.project_id
    synced_patch = push.payloads[-1]["body"]["data"]["patch"]
    # work_mode 改造后:project_dir 已被消费删除,project_id 由 agent 侧解析后
    # 写入 sync_patch 供 gateway 直接持久化(避免 gateway 重复解析)。
    assert "project_dir" not in synced_patch
    assert synced_patch["project_id"] == project.project_id
    assert synced_patch["work_mode"] == project.work_mode
    # Phase 4 单源收敛:update 不本地持久化,返回值 = existing 视图 + patch,
    # 不包含 project_dir 字段且已含解析后的 project_id。
    assert "project_dir" not in job
    assert job["project_id"] == project.project_id


@pytest.mark.asyncio
async def test_cron_tools_update_job_validates_model(tmp_path, monkeypatch) -> None:
    _setup_project_store(tmp_path, monkeypatch)
    tools, push = _make_cron_tools(tmp_path, monkeypatch)
    await tools._local_store.create_job(
        job_id="job-1",
        name="daily",
        cron_expr="0 9 * * *",
        timezone="Asia/Shanghai",
        description="hello",
        targets="web",
    )
    monkeypatch.setattr(
        "jiuwenswarm.runtime.cron.models.validate_cron_model",
        lambda raw: "checked-model" if raw == "valid-model" else None,
    )

    job = await tools.update_job("job-1", {"model_name": "valid-model"})

    assert job["model_name"] == "checked-model"
    synced_patch = push.payloads[-1]["body"]["data"]["patch"]
    assert synced_patch["model_name"] == "checked-model"


@pytest.mark.asyncio
@pytest.mark.parametrize("requested, target_id", [("B", "mdl_b"), ("C", "mdl_c"), ("same", None)])
async def test_cron_tools_update_job_resolves_model_identity(tmp_path, monkeypatch, requested, target_id) -> None:
    """Aliases must switch configuration IDs even when canonical names are equal."""
    _setup_project_store(tmp_path, monkeypatch)
    tools, push = _make_cron_tools(tmp_path, monkeypatch)
    await tools._local_store.create_job(
        job_id="job-model-update", name="daily", cron_expr="0 9 * * *",
        timezone="Asia/Shanghai", description="hello", targets="web",
        model_name="same", model_selection={"type": "model", "id": "mdl_a"},
    )
    models = [
        {"model_id": "mdl_a", "model_name": "same", "alias": "A"},
        {"model_id": "mdl_b", "model_name": "same", "alias": "B"},
        {"model_id": "mdl_c", "model_name": "other", "alias": "C"},
    ]
    monkeypatch.setattr(
        "jiuwenswarm.common.model_catalog.ModelCatalog.list_public_models", lambda self: models,
    )
    monkeypatch.setattr(
        "jiuwenswarm.runtime.cron.models.validate_cron_model",
        lambda raw: "other" if raw == "C" else "same",
    )
    if target_id is None:
        with pytest.raises(ValueError, match="ambiguous"):
            await tools.update_job("job-model-update", {"model_name": requested})
        assert not push.payloads
        return
    job = await tools.update_job("job-model-update", {"model_name": requested})
    assert job["model_selection"]["type"] == "model"
    assert job["model_selection"]["id"] == target_id
    assert job["model_name"] == ("other" if target_id == "mdl_c" else "same")
    assert push.payloads[-1]["body"]["data"]["patch"]["model_selection"] == {
        "type": "model", "id": target_id,
    }


@pytest.mark.asyncio
async def test_cron_tools_create_job_tool_preserves_explicit_empty_project_dir(
    tmp_path, monkeypatch
) -> None:
    project_store = _setup_project_store(tmp_path, monkeypatch)
    project_dir = tmp_path / "project-c"
    project_dir.mkdir()
    project_store.create_project("P3", str(project_dir))
    tools, push = _make_cron_tools(tmp_path, monkeypatch)

    token = tools.push_cron_route(CronToolRoute(project_dir=str(project_dir)))
    try:
        job = await tools._create_job_tool(
            name="daily",
            cron_expr="0 9 * * *",
            timezone="Asia/Shanghai",
            description="hello",
            targets="web",
            project_dir="",
        )
    finally:
        tools.reset_cron_route(token)

    assert job["project_id"] == "default"
    synced = push.payloads[-1]["body"]["data"]
    assert synced["project_dir"] == ""


_BASE_JOB = {
    "id": "job-wm",
    "name": "daily",
    "cron_expr": "0 9 * * *",
    "timezone": "Asia/Shanghai",
    "description": "hello",
    "targets": "web",
}


@pytest.mark.asyncio
@pytest.mark.parametrize("scenario, expected_wm, expected_pid", [
    pytest.param("web_default", "work", None, id="web_default_work"),
    pytest.param("explicit_project_id", "code", "code_proj", id="project_id_injects_code"),
    pytest.param("default_code", "code", "default_code", id="default_code_project"),
    pytest.param("invalid", None, None, id="rejects_invalid_work_mode"),
])
async def test_cron_tools_create_job_work_mode(tmp_path, monkeypatch, scenario, expected_wm, expected_pid):
    project_store = _setup_project_store(tmp_path, monkeypatch)
    tools, push = _make_cron_tools(tmp_path, monkeypatch)
    base = dict(_BASE_JOB)
    code_project = None
    if scenario == "explicit_project_id":
        pd = tmp_path / "code-proj"
        pd.mkdir()
        code_project = project_store.create_project("CodeProj", str(pd), work_mode="code")
        base["project_id"] = code_project.project_id
    elif scenario == "default_code":
        base["project_id"] = "default_code"
    elif scenario == "invalid":
        base["work_mode"] = "invalid_mode"

    if scenario == "invalid":
        with pytest.raises(ValueError, match="invalid work_mode"):
            await tools.create_job(base)
        assert push.payloads == []
        return

    job = await tools.create_job(base)
    synced = push.payloads[-1]["body"]["data"]
    assert job["work_mode"] == expected_wm
    assert synced["work_mode"] == expected_wm
    if expected_pid == "code_proj":
        assert job["project_id"] == code_project.project_id
    elif expected_pid:
        assert job["project_id"] == expected_pid
        assert synced["project_id"] == expected_pid


@pytest.mark.asyncio
@pytest.mark.parametrize("scenario", [
    pytest.param("patch_project_id", id="patch_pid_injects_work_mode"),
    pytest.param("patch_project_dir", id="patch_dir_re_resolves_with_work_mode"),
])
async def test_cron_tools_update_job_injects_work_mode(tmp_path, monkeypatch, scenario):
    project_store = _setup_project_store(tmp_path, monkeypatch)
    pd = tmp_path / "code-proj"
    pd.mkdir()
    project = project_store.create_project("CodeProj", str(pd), work_mode="code")
    tools, push = _make_cron_tools(tmp_path, monkeypatch)
    create_kwargs = {"work_mode": "code"} if scenario == "patch_project_dir" else {}
    await tools._local_store.create_job(
        job_id="job-update", name="daily", cron_expr="0 9 * * *",
        timezone="Asia/Shanghai", description="hello", targets="web", **create_kwargs,
    )
    patch = (
        {"project_dir": str(pd)} if scenario == "patch_project_dir"
        else {"project_id": project.project_id}
    )
    job = await tools.update_job("job-update", patch)
    assert job["project_id"] == project.project_id
    assert job["work_mode"] == "code"
    synced_patch = push.payloads[-1]["body"]["data"]["patch"]
    assert synced_patch["project_id"] == project.project_id
    assert synced_patch["work_mode"] == "code"
    if scenario == "patch_project_dir":
        assert "project_dir" not in synced_patch


@pytest.mark.asyncio
@pytest.mark.parametrize("patch, match", [
    pytest.param({"project_id": "proj_missing"}, "project not found", id="unknown_project_id"),
    pytest.param({"work_mode": "code"}, "work_mode cannot be patched alone", id="work_mode_alone"),
    pytest.param({"work_mode": "invalid"}, "invalid work_mode", id="invalid_work_mode"),
])
async def test_cron_tools_update_job_rejects_invalid_patch(tmp_path, monkeypatch, patch, match):
    _setup_project_store(tmp_path, monkeypatch)
    tools, push = _make_cron_tools(tmp_path, monkeypatch)
    await tools._local_store.create_job(
        job_id="job-reject", name="daily", cron_expr="0 9 * * *",
        timezone="Asia/Shanghai", description="hello", targets="web",
    )
    with pytest.raises(ValueError, match=match):
        await tools.update_job("job-reject", patch)
    assert push.payloads == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "session_pid, expected_pid",
    [
        pytest.param("default", "default", id="session_default_work"),
        pytest.param("default_code", "default_code", id="session_default_code"),
        pytest.param("", "default", id="session_empty_like_manual"),
    ],
)
async def test_cron_tools_create_job_inherits_session_default_project_id(
    tmp_path, monkeypatch, session_pid, expected_pid
):
    """Issue #2653 / #5713：对话创建未显式传 project_id 时注入会话 project_id。

    会话为空时按通道模式落默认项目（web → default），不再产生空 project_id。
    """
    _setup_project_store(tmp_path, monkeypatch)
    tools, push = _make_cron_tools(tmp_path, monkeypatch)
    token = tools.push_cron_route(CronToolRoute(project_id=session_pid))
    try:
        job = await tools.create_job(
            {
                "id": "job-session-default",
                "name": "reminder",
                "cron_expr": "0 9 * * *",
                "timezone": "Asia/Shanghai",
                "description": "drink",
                "targets": "web",
            }
        )
    finally:
        tools.reset_cron_route(token)

    assert job["project_id"] == expected_pid
    synced = push.payloads[-1]["body"]["data"]
    assert synced["project_id"] == expected_pid


class TestExtractLegacyParamsKindAt:
    def test_kind_at_converts_to_cron_expr(self) -> None:
        context = SimpleNamespace(
            channel_id="web",
            session_id="sess-1",
            metadata={"request_id": "req-1"},
        )
        payload = {
            "schedule": {"kind": "at", "at": "2026-07-24T18:25:31+08:00"},
            "payload": {"kind": "agentTurn", "message": "喝水提醒"},
            "delivery": {"mode": "announce"},
        }

        out = _extract_legacy_params(payload, context=context, require_schedule=True)

        assert out["cron_expr"] == "31 25 18 24 7 ? 2026"
        assert out["timezone"] == "Asia/Shanghai"
        assert out["description"] == "喝水提醒"
        assert "wake_offset_seconds" not in out

    def test_kind_at_without_at_field_raises(self) -> None:
        context = SimpleNamespace(channel_id="web", session_id="sess-1")
        payload = {
            "schedule": {"kind": "at"},
            "payload": {"kind": "agentTurn", "message": "提醒"},
            "delivery": {"mode": "announce"},
        }

        with pytest.raises(ValueError, match="schedule.at"):
            _extract_legacy_params(payload, context=context, require_schedule=True)

    def test_kind_at_invalid_iso_raises(self) -> None:
        context = SimpleNamespace(channel_id="web", session_id="sess-1")
        payload = {
            "schedule": {"kind": "at", "at": "not-a-date"},
            "payload": {"kind": "agentTurn", "message": "提醒"},
            "delivery": {"mode": "announce"},
        }

        with pytest.raises(ValueError, match="Cannot convert"):
            _extract_legacy_params(payload, context=context, require_schedule=True)

    def test_kind_at_preserves_timezone(self) -> None:
        context = SimpleNamespace(channel_id="web", session_id="sess-1")
        payload = {
            "schedule": {"kind": "at", "at": "2026-01-01T09:00:00+09:00", "tz": "Asia/Tokyo"},
            "payload": {"kind": "agentTurn", "message": "朝会"},
            "delivery": {"mode": "announce"},
        }

        out = _extract_legacy_params(payload, context=context, require_schedule=True)

        assert out["timezone"] == "Asia/Tokyo"
        assert out["cron_expr"] == "0 0 9 1 1 ? 2026"

    def test_kind_at_second_dst_occurrence_uses_utc(self) -> None:
        context = SimpleNamespace(channel_id="web", session_id="sess-1")
        payload = {
            "schedule": {
                "kind": "at",
                "at": "2026-11-01T01:30:00-05:00",
                "tz": "America/New_York",
            },
            "payload": {"kind": "agentTurn", "message": "提醒"},
            "delivery": {"mode": "announce"},
        }

        out = _extract_legacy_params(payload, context=context, require_schedule=True)

        # The second 01:30 in New York is 06:30Z; the local expression would
        # have fired at the first one (05:30Z), an hour early.
        assert out["cron_expr"] == "0 30 6 1 11 ? 2026"
        assert out["timezone"] == "UTC"

    def test_kind_every_still_raises(self) -> None:
        context = SimpleNamespace(channel_id="web", session_id="sess-1")
        payload = {
            "schedule": {"kind": "every", "interval": "5m"},
            "payload": {"kind": "agentTurn", "message": "提醒"},
            "delivery": {"mode": "announce"},
        }

        with pytest.raises(ValueError, match="Unsupported schedule.kind"):
            _extract_legacy_params(payload, context=context, require_schedule=True)


class TestExtractLegacyParamsSystemEventPayload:
    def test_system_event_converts_to_agent_turn(self) -> None:
        context = SimpleNamespace(
            channel_id="web",
            session_id="sess-1",
            metadata={"request_id": "req-1"},
        )
        payload = {
            "schedule": {"kind": "cron", "expr": "0 33 16 24 7 ? 2026"},
            "payload": {"kind": "systemEvent", "text": "该喝水了！记得补充水分哦"},
            "delivery": {"mode": "announce"},
        }

        out = _extract_legacy_params(payload, context=context, require_schedule=True)

        assert out["description"] == "该喝水了！记得补充水分哦"
        assert out["cron_expr"] == "0 33 16 24 7 ? 2026"

    def test_system_event_text_used_as_description(self) -> None:
        context = SimpleNamespace(channel_id="web", session_id="sess-1")
        payload = {
            "schedule": {"kind": "cron", "expr": "*/5 * * * *"},
            "payload": {"kind": "systemEvent", "text": "系统消息内容"},
            "delivery": {"channel": "web"},
        }

        out = _extract_legacy_params(payload, context=context, require_schedule=True)

        assert out["description"] == "系统消息内容"

    def test_agent_turn_message_takes_priority_over_system_event_text(self) -> None:
        context = SimpleNamespace(channel_id="web", session_id="sess-1")
        payload = {
            "schedule": {"kind": "cron", "expr": "*/5 * * * *"},
            "payload": {"kind": "agentTurn", "message": "agentTurn消息"},
            "delivery": {"channel": "web"},
        }

        out = _extract_legacy_params(payload, context=context, require_schedule=True)

        assert out["description"] == "agentTurn消息"

    def test_other_payload_kind_raises(self) -> None:
        context = SimpleNamespace(channel_id="web", session_id="sess-1")
        payload = {
            "schedule": {"kind": "cron", "expr": "*/5 * * * *"},
            "payload": {"kind": "unknownType", "text": "提醒"},
            "delivery": {"channel": "web"},
        }

        with pytest.raises(ValueError, match="Unsupported payload.kind"):
            _extract_legacy_params(payload, context=context, require_schedule=True)


class TestComputeNextRunMissedTriggerWindow:
    """When croniter fails on a one-shot job, check if the missed trigger is within
    the window and schedule immediate execution instead of marking expired."""

    def test_missed_trigger_within_window_schedules_immediate(self) -> None:
        svc = _TestableScheduler.__new__(_TestableScheduler)

        job = _make_job(
            job_id="one-shot",
            cron_expr="31 25 18 24 7 ? 2026",
            timezone="Asia/Shanghai",
            wake_offset_seconds=0,
        )

        trigger_ts = datetime(2026, 7, 24, 18, 25, 31, tzinfo=ZoneInfo("Asia/Shanghai")).timestamp()
        now_ts = trigger_ts + 2.0

        push_dt, wake_dt, run_id = svc.compute_next_run(job, now_ts=now_ts)

        assert push_dt == datetime(2026, 7, 24, 18, 25, 31, tzinfo=ZoneInfo("Asia/Shanghai"))
        assert wake_dt == push_dt
        assert run_id.startswith("one-shot:")
    def test_missed_trigger_beyond_window_raises(self) -> None:
        svc = _TestableScheduler.__new__(_TestableScheduler)

        job = _make_job(
            job_id="old-shot",
            cron_expr="0 0 9 1 1 ? 2025",
            timezone="Asia/Shanghai",
            wake_offset_seconds=0,
        )

        now_ts = datetime(2026, 7, 24, 18, 25, 0, tzinfo=ZoneInfo("Asia/Shanghai")).timestamp()

        with pytest.raises(Exception, match="failed to find next date"):
            svc.compute_next_run(job, now_ts=now_ts)

    def test_recurring_job_still_works(self) -> None:
        svc = _TestableScheduler.__new__(_TestableScheduler)

        job = _make_job(
            job_id="recurring",
            cron_expr="*/5 * * * *",
            timezone="Asia/Shanghai",
            wake_offset_seconds=0,
        )

        now_ts = datetime(2026, 7, 24, 18, 30, 0, tzinfo=ZoneInfo("Asia/Shanghai")).timestamp()

        push_dt, wake_dt, run_id = svc.compute_next_run(job, now_ts=now_ts)

        assert push_dt.minute == 35
        assert wake_dt == push_dt


class _FakeDispatchBackend:
    """Minimal backend double for unified cron tool dispatch tests."""

    async def list_jobs(self, *, include_disabled: bool = True):
        return [{"id": "job-1"}]

    async def create_job(self, params: dict, *, context=None) -> dict:
        return {"id": "spawned", **params}

    async def update_job(self, job_id: str, patch: dict, *, context=None) -> dict:
        return {"id": job_id, **patch}


class TestBuildToolsAllowCreate:
    """cron 执行会话的受限工具集：创建/修改能力必须下掉，管理能力保留。"""

    def _build(
        self,
        allow_create: bool,
        language: str = "cn",
        allow_update: bool = True,
    ) -> list:
        bridge = CronRuntimeBridge()
        bridge.set_backend(_FakeDispatchBackend())
        return bridge.build_tools(
            context=CronToolContext(channel_id="web", session_id="sess-1"),
            agent_id="agent-1",
            language=language,
            allow_create=allow_create,
            allow_update=allow_update,
        )

    @staticmethod
    def _unified(tools: list):
        return next(tool for tool in tools if tool.card.name == "cron")

    def test_allow_create_false_drops_cron_create_job(self) -> None:
        tools = self._build(allow_create=False)
        names = {tool.card.name for tool in tools}
        assert "cron_create_job" not in names
        assert {
            "cron",
            "cron_list_jobs",
            "cron_get_job",
            "cron_update_job",
            "cron_delete_job",
            "cron_toggle_job",
            "cron_preview_job",
        } <= names

    def test_allow_create_true_keeps_cron_create_job(self) -> None:
        tools = self._build(allow_create=True)
        assert "cron_create_job" in {tool.card.name for tool in tools}

    @pytest.mark.asyncio
    async def test_unified_cron_tool_add_blocked_when_create_disabled(self) -> None:
        tools = self._build(allow_create=False)
        unified = next(tool for tool in tools if tool.card.name == "cron")

        with pytest.raises(ValueError, match="not allowed"):
            await unified._func(action="add", job={"name": "spawned"})

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "build_kwargs",
        [
            pytest.param({"allow_create": False}, id="create-disabled"),
            pytest.param({"allow_create": False, "allow_update": False}, id="update-disabled"),
        ],
    )
    async def test_unified_cron_tool_list_still_works_when_create_or_update_disabled(
        self, build_kwargs: dict
    ) -> None:
        tools = self._build(**build_kwargs)
        unified = next(tool for tool in tools if tool.card.name == "cron")

        result = await unified._func(action="list")

        assert result == {"jobs": [{"id": "job-1"}]}

    def test_allow_create_false_strips_add_from_unified_schema(self) -> None:
        """统一 cron 工具的 schema 不再宣传 add：枚举摘除 + 描述声明不可用。"""
        tools = self._build(allow_create=False)
        unified = self._unified(tools)
        action = unified.card.input_params["properties"]["action"]

        assert "add" not in action["enum"]
        assert {"status", "list", "update", "remove", "run", "runs", "wake"} <= set(
            action["enum"]
        )
        assert "add（创建新定时任务）" in unified.card.description
        # 描述里的 action 列表不再宣传 add，job 字段也不再以 add 为卖点。
        assert "status、list、add、update" not in unified.card.description
        assert "用于 add 的任务对象" not in unified.card.input_params["properties"]["job"]["description"]
        assert "本会话不支持 add" in action["description"]

    def test_allow_create_false_strips_add_from_unified_schema_en(self) -> None:
        tools = self._build(allow_create=False, language="en")
        unified = self._unified(tools)
        action = unified.card.input_params["properties"]["action"]

        assert "add" not in action["enum"]
        assert "add (creating new cron jobs)" in unified.card.description
        assert "status, list, add, update" not in unified.card.description
        assert "Job object for add" not in unified.card.input_params["properties"]["job"]["description"]
        assert "unavailable in this session: add" in action["description"]

    def test_allow_create_true_keeps_add_in_unified_schema(self) -> None:
        """普通会话的统一 cron 工具保持完整：add 仍在枚举与描述中。"""
        tools = self._build(allow_create=True)
        unified = self._unified(tools)
        action = unified.card.input_params["properties"]["action"]

        assert "add" in action["enum"]
        assert "以下动作不可用" not in unified.card.description
        assert "status、list、add、update" in unified.card.description

    def test_cron_session_toolset_drops_update_tools_and_schema(self) -> None:
        """cron 会话同时下架 update：独立工具、枚举值与描述宣传一并清除。"""
        tools = self._build(allow_create=False, allow_update=False)
        names = {tool.card.name for tool in tools}

        assert "cron_create_job" not in names
        assert "cron_update_job" not in names
        assert {
            "cron",
            "cron_list_jobs",
            "cron_get_job",
            "cron_delete_job",
            "cron_toggle_job",
            "cron_preview_job",
        } <= names
        unified = self._unified(tools)
        action = unified.card.input_params["properties"]["action"]

        assert "add" not in action["enum"]
        assert "update" not in action["enum"]
        assert {"status", "list", "remove", "run", "runs", "wake"} <= set(action["enum"])
        assert "add（创建新定时任务）" in unified.card.description
        assert "update（修改定时任务）" in unified.card.description
        assert "status、list、add、update" not in unified.card.description
        props = unified.card.input_params["properties"]
        assert "不支持 update" in props["patch"]["description"]
        assert "不支持 add" in props["job"]["description"]

    def test_cron_session_toolset_drops_update_schema_en(self) -> None:
        tools = self._build(allow_create=False, language="en", allow_update=False)
        unified = self._unified(tools)
        action = unified.card.input_params["properties"]["action"]

        assert "add" not in action["enum"]
        assert "update" not in action["enum"]
        assert "update (modifying cron jobs)" in unified.card.description
        assert "status, list, add, update" not in unified.card.description
        props = unified.card.input_params["properties"]
        assert "update is unavailable" in props["patch"]["description"]

    def test_allow_update_false_only_strips_update(self) -> None:
        """只关 update 时 add 保持完整（创建/修改两个开关彼此独立）。"""
        tools = self._build(allow_create=True, allow_update=False)
        names = {tool.card.name for tool in tools}

        assert "cron_create_job" in names
        assert "cron_update_job" not in names
        unified = self._unified(tools)
        action = unified.card.input_params["properties"]["action"]

        assert "add" in action["enum"]
        assert "update" not in action["enum"]
        assert "update（修改定时任务）" in unified.card.description

    @pytest.mark.asyncio
    async def test_unified_cron_tool_update_blocked_when_update_disabled(self) -> None:
        tools = self._build(allow_create=False, allow_update=False)
        unified = next(tool for tool in tools if tool.card.name == "cron")

        with pytest.raises(ValueError, match="not allowed"):
            await unified._func(action="update", jobId="job-1", patch={"name": "x"})


class TestEnsureSchedulerStartedBackgroundTask:
    """issue #6286：后台启动 Task 须持强引用且内部异常须记日志。"""

    def _make_bridge_with_backend(self, ensure_coro_factory):
        bridge = CronRuntimeBridge()
        backend = MagicMock(spec=_CronToolsCronBackend)
        backend.ensure_scheduler_started = ensure_coro_factory
        bridge.set_backend(backend)
        return bridge

    @pytest.mark.asyncio
    async def test_holds_task_reference_and_releases_on_done(self) -> None:
        started = asyncio.Event()

        async def slow_start():
            await started.wait()

        bridge = self._make_bridge_with_backend(slow_start)
        bridge.ensure_scheduler_started()

        assert len(bridge._scheduler_start_tasks) == 1
        task = next(iter(bridge._scheduler_start_tasks))
        assert not task.done()

        started.set()
        await task
        assert bridge._scheduler_start_tasks == set()

    @pytest.mark.asyncio
    async def test_background_exception_is_logged_not_silent(self, caplog) -> None:
        async def boom():
            raise RuntimeError("scheduler-start-exploded")

        bridge = self._make_bridge_with_backend(boom)
        bridge.ensure_scheduler_started()

        with caplog.at_level(logging.WARNING, logger="jiuwenswarm.common.utils"):
            await asyncio.wait_for(
                asyncio.gather(*bridge._scheduler_start_tasks), timeout=5
            )

        assert any(
            "Background scheduler start failed" in rec.message
            for rec in caplog.records
            if rec.levelno == logging.WARNING
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("deleted", [True, False])
async def test_ordinary_core_cron_delete_still_returns_a_boolean(deleted):
    from unittest.mock import AsyncMock

    tools = _FakeCronTools()
    tools.delete_job = AsyncMock(return_value=deleted)
    backend = _CronToolsCronBackend(cron_tools=tools, message_handler=None)
    assert await backend.delete_job("sample") is deleted
