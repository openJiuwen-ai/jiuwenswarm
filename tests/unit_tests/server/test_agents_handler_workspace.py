from __future__ import annotations

from types import SimpleNamespace

import pytest

from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.server.context import RequestContext
from jiuwenswarm.server.handlers import _shared as handlers_shared
from jiuwenswarm.server.handlers import agents as agents_handlers


class _Sink:
    def __init__(self) -> None:
        self.sent: list[dict] = []

    async def send_wire(self, wire: dict) -> bool:
        self.sent.append(wire)
        return True


class _AgentManager:
    async def reload_agents_config(self, *args, **kwargs):
        return None


def _context(request: AgentRequest) -> tuple[RequestContext, _Sink]:
    sink = _Sink()
    services = SimpleNamespace(agent_manager=_AgentManager())
    return RequestContext(request, sink, "test", services), sink


def _request(
    method: str,
    params: dict,
    *,
    service_id: str | None = None,
    agent_id: str | None = None,
    workspace_key: str | None = None,
) -> AgentRequest:
    return AgentRequest(
        request_id="req-agents",
        channel_id="officeclaw",
        service_id=service_id,
        agent_id=agent_id,
        workspace_key=workspace_key,
        req_method=method,
        params=params,
    )


@pytest.fixture
def tenant_workspaces(monkeypatch, tmp_path):
    def _resolve(workspace_key=None, *, service_id=None, agent_id=None):
        return (
            tmp_path
            / "tenants"
            / f"{workspace_key}_{service_id}_{agent_id}"
            / "agent"
        )

    monkeypatch.setattr(
        handlers_shared, "resolve_tenant_agent_workspace_dir", _resolve
    )
    monkeypatch.setattr(
        agents_handlers, "upsert_subagent_in_config", lambda *a, **k: None
    )
    monkeypatch.setattr(
        agents_handlers, "remove_subagent_from_config", lambda *a, **k: None
    )
    monkeypatch.setattr(agents_handlers, "get_config", lambda: {})
    return tmp_path / "tenants"


def _result(sink: _Sink) -> dict:
    wire = sink.sent[0]
    assert wire.get("status") == "succeeded", wire
    return wire["body"]["result"]


@pytest.mark.asyncio
async def test_agents_handlers_bind_default_workspace_to_request_tenant(
    tenant_workspaces,
):
    req_a = _request(
        "agents.create",
        {
            "name": "tenant-agent",
            "description": "tenant scoped",
            "prompt": "demo",
            "location": "project",
            "generate": False,
        },
        service_id="svc-a",
        agent_id="ag-a",
        workspace_key="wk-a",
    )
    ctx, sink = _context(req_a)
    await agents_handlers.handle_agents_create(ctx)

    payload = _result(sink)
    expected = (
        tenant_workspaces
        / "wk-a_svc-a_ag-a"
        / "agent"
        / ".jiuwenswarm"
        / "agents"
        / "tenant-agent.md"
    )
    assert payload["agent"]["file_path"] == str(expected)
    assert expected.is_file()

    # 同一租户身份可读回
    list_ctx, list_sink = _context(
        _request(
            "agents.list",
            {},
            service_id="svc-a",
            agent_id="ag-a",
            workspace_key="wk-a",
        )
    )
    await agents_handlers.handle_agents_list(list_ctx)
    names_a = [a["name"] for a in _result(list_sink)["agents"]]
    assert "tenant-agent" in names_a

    # 其他租户不可见
    other_ctx, other_sink = _context(
        _request(
            "agents.list",
            {},
            service_id="svc-b",
            agent_id="ag-b",
            workspace_key="wk-b",
        )
    )
    await agents_handlers.handle_agents_list(other_ctx)
    names_b = [a["name"] for a in _result(other_sink)["agents"]]
    assert "tenant-agent" not in names_b


@pytest.mark.asyncio
async def test_agents_create_explicit_workspace_overrides_tenant_default(
    tenant_workspaces, tmp_path
):
    explicit = tmp_path / "explicit-workspace"
    ctx, sink = _context(
        _request(
            "agents.create",
            {
                "name": "explicit-agent",
                "description": "explicit workspace",
                "prompt": "demo",
                "location": "project",
                "generate": False,
                "workspace_dir": str(explicit),
            },
            service_id="svc-a",
            agent_id="ag-a",
            workspace_key="wk-a",
        )
    )
    await agents_handlers.handle_agents_create(ctx)

    payload = _result(sink)
    expected = explicit / ".jiuwenswarm" / "agents" / "explicit-agent.md"
    assert payload["agent"]["file_path"] == str(expected)
    assert expected.is_file()
    tenant_file = (
        tenant_workspaces
        / "wk-a_svc-a_ag-a"
        / "agent"
        / ".jiuwenswarm"
        / "agents"
        / "explicit-agent.md"
    )
    assert not tenant_file.exists()
