"""Regression coverage for AgentServer-to-Gateway cron push routing."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from jiuwenswarm.gateway.message_handler.message_handler import MessageHandler
from jiuwenswarm.server.gateway_push.wire import build_server_push_wire


class _CapturingCronController:
    def __init__(self) -> None:
        self.create_params: dict | None = None
        self.update_patch: dict | None = None
        self.user_id = ""

    async def create_job(self, params: dict, *, write_deadline_at=None) -> dict:
        self.create_params = dict(params)
        return {"id": "job-1"}

    async def get_job(self, job_id: str) -> dict:
        return {"id": job_id, "user_id": self.user_id}

    async def update_job(self, job_id: str, patch: dict, *, write_deadline_at=None) -> dict:
        _ = job_id
        self.update_patch = dict(patch)
        return {"id": "job-1"}


class _RunNowCronController:
    def __init__(self) -> None:
        self.run_calls = 0
        self.user_id = ""

    async def run_now(self, job_id: str) -> str:
        _ = job_id
        self.run_calls += 1
        return "job-1:1710000000"

    async def get_job(self, job_id: str) -> dict:
        return {"id": job_id, "user_id": self.user_id}


class _CapturingAgentClient:
    def __init__(self) -> None:
        self.envs: list[object] = []

    async def send_request(self, env: object) -> object:
        self.envs.append(env)
        from types import SimpleNamespace

        return SimpleNamespace(ok=True, payload={})


class _PushCapableAgentOSClient:
    """Minimal routed client: AgentOS forwards server-push via this callback."""

    def __init__(self) -> None:
        self.push_handler = None

    def set_server_push_handler(self, handler) -> None:
        self.push_handler = handler


def _bare_handler(agent_client: object, controller: _CapturingCronController) -> MessageHandler:
    """Avoid singleton initialization; cron push only needs these three fields."""
    handler = object.__new__(MessageHandler)
    handler.agent_client = agent_client
    handler._cron_controller = controller
    handler._stream_modes = {}
    handler._stream_user_ids = {}
    handler._stream_sessions = {}
    handler._stream_metadata = {}
    handler._non_stream_chat_messages = {}

    async def _publish(_message) -> None:
        return None

    handler.publish_robot_messages = _publish
    return handler


@pytest.mark.asyncio
async def test_single_user_cron_push_keeps_local_project_validation() -> None:
    controller = _CapturingCronController()
    handler = _bare_handler(object(), controller)

    await handler._handle_cron_push_payload(
        payload={"action": "create", "data": {"name": "job"}},
        request_id="req-1",
        channel_id="web",
        session_id="sess-1",
        metadata=None,
    )

    assert controller.create_params is not None
    assert "_agentos_project_binding_verified" not in controller.create_params


@pytest.mark.asyncio
async def test_agentos_cron_push_marks_remote_project_binding_verified() -> None:
    controller = _CapturingCronController()
    client_type = type("AgentOSRouterClient", (), {})
    client_type.__module__ = "jiuwenswarm.extensions.agentos.routing"
    handler = _bare_handler(client_type(), controller)

    await handler._handle_cron_push_payload(
        payload={"action": "update", "data": {"job_id": "job-1", "patch": {}}},
        request_id="req-1",
        channel_id="web",
        session_id="sess-1",
        metadata=None,
    )

    assert controller.update_patch == {"_agentos_project_binding_verified": True}


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["create", "update"])
@pytest.mark.parametrize("is_stream", [True, False])
async def test_cron_push_uses_original_request_login_session(action, is_stream) -> None:
    controller = _CapturingCronController()
    controller.user_id = "route-user"
    handler = _bare_handler(object(), controller)
    metadata = {"auth_session": "huawei-login-session"}
    if is_stream:
        handler._stream_metadata["req-1"] = metadata
    else:
        handler._non_stream_chat_messages["req-1"] = SimpleNamespace(metadata=metadata)
    data = {"_auth_session": "forged-tool-session"}
    if action == "update":
        data = {"job_id": "job-1", "patch": data}

    await handler._handle_cron_push_payload(
        payload={"action": action, "data": data},
        request_id="req-1", channel_id="web", session_id="chat-session",
        metadata={"auth_session": "forged-response-session"}, user_id="route-user",
    )

    forwarded = controller.create_params if action == "create" else controller.update_patch
    assert forwarded["_auth_session"] == "huawei-login-session"


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["create", "update"])
async def test_cron_push_without_request_login_rejects_supplied_session(action) -> None:
    controller = _CapturingCronController()
    handler = _bare_handler(object(), controller)
    data = {"_auth_session": "forged-tool-session"}
    if action == "update":
        data = {"job_id": "job-1", "patch": data}

    await handler._handle_cron_push_payload(
        payload={"action": action, "data": data},
        request_id="req-1", channel_id="web", session_id="chat-session",
        metadata={"auth_session": "forged-response-session"},
    )

    forwarded = controller.create_params if action == "create" else controller.update_patch
    assert "_auth_session" not in forwarded


@pytest.mark.asyncio
async def test_dialogue_cron_push_persists_free_model_account_binding(tmp_path, monkeypatch) -> None:
    from jiuwenswarm.common.auth.model_catalog import LoginModel
    from jiuwenswarm.gateway.cron.controller import CronController
    from jiuwenswarm.gateway.cron.store import CronJobStore

    monkeypatch.setattr("jiuwenswarm.common.config.get_model_config", lambda *a, **k: None)
    monkeypatch.setattr("jiuwenswarm.common.config.get_model_names", lambda: [])
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.opencode_zen.get_zen_free_model_entries", lambda: []
    )
    monkeypatch.setattr(
        "jiuwenswarm.common.auth.model_catalog.get_models",
        lambda *a, **k: [LoginModel(model_name="GLM-5.2", display_name="GLM-5.2")],
    )

    def live_session(session_id, allow_refresh=True):
        assert session_id == "huawei-login-session"
        return SimpleNamespace(user_id="huawei-openid")

    credential_ref = "0123456789abcdef0123456789abcdef"

    def credential_ref_for_user(user_id):
        assert user_id == "huawei-openid"
        return credential_ref

    monkeypatch.setattr("jiuwenswarm.common.auth.service.live_session", live_session)
    monkeypatch.setattr(
        "jiuwenswarm.common.auth.login_credentials.credential_ref_for_user",
        credential_ref_for_user,
    )
    store = CronJobStore(path=tmp_path / "cron_jobs.json")
    controller = CronController(
        store=store,
        scheduler=SimpleNamespace(
            reload=AsyncMock(), project_execution_allowed=AsyncMock(return_value=True)
        ),
    )
    client_type = type("AgentOSRouterClient", (), {})
    client_type.__module__ = "jiuwenswarm.extensions.agentos.routing"
    handler = _bare_handler(client_type(), controller)
    handler._stream_metadata["req-1"] = {"auth_session": "huawei-login-session"}

    await handler._handle_cron_push_payload(
        payload={"action": "create", "data": {
            "name": "reminder", "cron_expr": "0 0 12 * * ? *",
            "timezone": "Asia/Shanghai", "description": "rest",
            "targets": "web", "model_name": "GLM-5.2",
        }},
        request_id="req-1", channel_id="web", session_id="chat-session",
        metadata=None, user_id="route-user",
    )

    jobs = await store.list_jobs()
    assert len(jobs) == 1
    assert jobs[0].model_name == "GLM-5.2"
    assert jobs[0].user_id == "route-user"
    assert jobs[0].credential_ref == credential_ref


@pytest.mark.asyncio
async def test_cron_push_run_now_acks_run_id_back_to_agent() -> None:
    """P2：Gateway 处理 run_now 后把 run_id 经 E2A（cron.run_now.ack）回传 AgentServer。"""
    controller = _RunNowCronController()
    controller.user_id = "user-a"
    client = _CapturingAgentClient()
    handler = _bare_handler(client, controller)

    await handler._handle_cron_push_payload(
        payload={"action": "run_now", "data": {"job_id": "job-1"}},
        request_id="req-run-1",
        channel_id="web",
        session_id="sess-1",
        metadata=None,
    )

    assert controller.run_calls == 1
    assert len(client.envs) == 1
    env = client.envs[0]
    assert env.method == "cron.run_now.ack"
    assert env.params["ack_request_id"] == "req-run-1"
    assert env.params["job_id"] == "job-1"
    assert env.params["run_id"] == "job-1:1710000000"


@pytest.mark.asyncio
async def test_cron_push_run_now_ack_keeps_agentos_user_route() -> None:
    controller = _RunNowCronController()
    controller.user_id = "user-a"
    client = _CapturingAgentClient()
    handler = _bare_handler(client, controller)

    await handler._handle_cron_push_payload(
        payload={"action": "run_now", "data": {"job_id": "job-1"}},
        request_id="req-run-1",
        channel_id="web",
        session_id="sess-1",
        metadata=None,
        user_id="user-a",
    )

    assert client.envs[0].user_id == "user-a"


@pytest.mark.asyncio
async def test_agentos_cron_push_rejects_other_users_job() -> None:
    controller = _CapturingCronController()
    controller.user_id = "user-b"
    client_type = type("AgentOSRouterClient", (), {})
    client_type.__module__ = "jiuwenswarm.extensions.agentos.routing"
    handler = _bare_handler(client_type(), controller)

    await handler._handle_cron_push_payload(
        payload={"action": "update", "data": {"job_id": "job-b", "patch": {"name": "bad"}}},
        request_id="req-a",
        channel_id="web",
        session_id="sess-a",
        metadata=None,
        user_id="user-a",
    )

    assert controller.update_patch is None


@pytest.mark.asyncio
async def test_late_cron_push_keeps_authenticated_owner_after_stream_cleanup() -> None:
    """A delayed server-push must not create an invisible ownerless job."""
    controller = _CapturingCronController()
    client_type = type("AgentOSRouterClient", (), {})
    client_type.__module__ = "jiuwenswarm.extensions.agentos.routing"
    handler = _bare_handler(client_type(), controller)

    # Simulate the normal race: the stream finalizer has already removed the
    # request->user mapping when the queued server-push callback runs.
    wire = build_server_push_wire(
        {
            "request_id": "req-late",
            "channel_id": "web",
            "session_id": "sess-1",
            "response_kind": "cron",
            "metadata": {"_jiuwenswarm_cron_owner_user_id": "user-a"},
            "body": {"action": "create", "status": "ok", "data": {"name": "job"}},
        }
    )

    await handler._handle_agent_server_push(wire)

    assert controller.create_params is not None
    assert controller.create_params["user_id"] == "user-a"
    assert controller.create_params["_agentos_project_binding_verified"] is True


@pytest.mark.asyncio
async def test_cron_command_id_survives_wire_projection_for_gateway_ack() -> None:
    controller = _CapturingCronController()
    client_type = type("AgentOSRouterClient", (), {})
    client_type.__module__ = "jiuwenswarm.extensions.agentos.routing"
    handler = _bare_handler(client_type(), controller)
    acknowledgements: list[tuple[str, object]] = []

    async def _ack(*, command_id: str, data: object, user_id=None) -> None:
        acknowledgements.append((command_id, data))

    handler._push_cron_command_ack = _ack
    wire = build_server_push_wire({
        "request_id": "req-list", "channel_id": "web", "response_kind": "cron",
        "metadata": {"_jiuwenswarm_cron_owner_user_id": "user-a"},
        "body": {"command_id": "cmd-1", "action": "list", "status": "ok", "data": {}},
    })
    async def _list_jobs(user_id=None) -> list[dict]:
        assert user_id == "user-a"
        return []

    controller.list_jobs = _list_jobs
    await handler._handle_agent_server_push(wire)

    assert acknowledgements == [("cmd-1", [])]


def test_message_handler_registers_push_callback_for_agentos_router() -> None:
    """AgentOSRouterClient is not a local WS client but supports server-push."""
    client = _PushCapableAgentOSClient()
    handler = object.__new__(MessageHandler)

    handler.agent_client = client
    handler._register_agent_server_push_handler()

    assert client.push_handler == handler._handle_agent_server_push



@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["create", "update"])
async def test_slow_agentos_cron_lookup_expires_without_blocking_other_writes(tmp_path, monkeypatch, action):
    from jiuwenswarm.agents.harness.common.tools.cron import cron_tools
    from jiuwenswarm.gateway.cron.controller import CronController
    from jiuwenswarm.gateway.cron.store import CronJobStore

    current_time = 100.0
    clock = SimpleNamespace(time=lambda: current_time)
    monkeypatch.setattr(cron_tools, "time", clock)
    monkeypatch.setattr("jiuwenswarm.runtime.cron.cron_job_mutations.time", clock)
    started = asyncio.Event()
    finish_lookup = asyncio.Event()

    async def send_request(env):
        assert env.user_id == "alice"
        if env.method == "models.get":
            started.set()
            await finish_lookup.wait()
            return SimpleNamespace(ok=True, payload={"model": {
                "model_id": "mdl_alice", "model_client_config": {"model_name": "alice-model"},
            }})
        assert env.method == "cron.command.ack"
        cron_tools.resolve_gateway_cron_command_ack(env.params["command_id"], {"data": env.params["data"]})
        return SimpleNamespace(ok=True, payload={})

    client_type = type("AgentOSRouterClient", (), {})
    client_type.__module__ = "jiuwenswarm.extensions.agentos.routing"
    client = client_type()
    client.send_request = send_request
    store = CronJobStore(path=tmp_path / "cron_jobs.json")
    scheduler = SimpleNamespace(reload=AsyncMock(), project_execution_allowed=AsyncMock(return_value=True))
    controller = CronController(store=store, scheduler=scheduler)
    controller.bind_agent_client(client)
    handler = _bare_handler(client, controller)
    pushes = []
    deadline = None

    async def send_push(payload):
        nonlocal deadline
        deadline = payload["body"]["write_deadline_at"]
        pushes.append(asyncio.create_task(handler._handle_agent_server_push(build_server_push_wire(payload))))
        return True

    monkeypatch.setattr(cron_tools, "send_runtime_push", send_push)
    base = {
        "name": "task", "description": "reminder", "cron_expr": "0 9 * * *",
        "targets": "web", "project_id": "default", "_agentos_project_binding_verified": True,
    }
    selection = {"type": "model", "id": "mdl_alice"}
    if action == "create":
        command = {**base, "id": "job-alice", "model_selection": selection}
    else:
        await controller.create_job({**base, "id": "job-alice", "user_id": "alice"})
        command = {"job_id": "job-alice", "patch": {"model_selection": selection}}

    token = cron_tools.CronTools.push_cron_route(cron_tools.CronToolRoute(
        user_id="alice", request_id="req-cron", session_id="web-alice",
    ))
    try:
        operation = asyncio.create_task(cron_tools.CronTools()._send(action, command))
    finally:
        cron_tools.CronTools.reset_cron_route(token)

    try:
        await asyncio.wait_for(started.wait(), timeout=1)
        assert deadline > current_time
        other_job = await asyncio.wait_for(
            controller.create_job({**base, "id": "job-bob", "user_id": "bob"}), timeout=1,
        )
        assert other_job["user_id"] == "bob"

        current_time = deadline + 1
        finish_lookup.set()
        with pytest.raises(RuntimeError, match="cron command expired before saving"):
            await asyncio.wait_for(operation, timeout=1)

        alice_job = await store.get_job("job-alice")
        if action == "create":
            assert alice_job is None
        else:
            assert alice_job.model_selection is None
    finally:
        finish_lookup.set()
        await asyncio.gather(operation, *pushes, return_exceptions=True)
