"""Swarm group expert-team Organization coordination."""

import asyncio
import json
import time
from types import SimpleNamespace

import pytest

from jiuwenswarm.agents.swarm import group_chat
from jiuwenswarm.agents.swarm import group_org_bootstrap as bootstrap
from jiuwenswarm.server.runtime import group_execution
from jiuwenswarm.server.runtime import group_service
from openjiuwen.agent_teams.organization.schema import OrgTaskStatus

SESSION = "web_group"
ORG = bootstrap.organization_id_for_session(SESSION)


@pytest.fixture(autouse=True)
def _clear_bound_turns(monkeypatch, tmp_path):
    from unittest.mock import AsyncMock
    from jiuwenswarm.agents.swarm import group_route

    monkeypatch.setattr(group_route, "_path", lambda _: tmp_path / "routes.json")
    monkeypatch.setattr(group_route, "publish", AsyncMock())
    yield
    bootstrap._member_turns.clear()
    bootstrap._deferred_direct.clear()
    bootstrap._proxy_tools.clear()
    bootstrap._accepted_plans.clear()
    bootstrap._open_organization_turns.clear()
    bootstrap._organization_run_attempts.clear()


async def _accept_organization_plan(session_id, group_input):
    """Lifecycle tests below start after the Owner's task decision."""
    from unittest.mock import AsyncMock
    from jiuwenswarm.agents.swarm import group_route

    item = await group_route.record_candidate(session_id, mentions=group_input["mentions"],
                                             body=group_input["body"], plan_id=group_input["client_message_id"])
    if item is None:
        return None
    backend = SimpleNamespace(member_name=item["owner_member"],
                              message_manager=SimpleNamespace(send_message=AsyncMock(return_value="wake")))
    await group_route.activate(session_id, item["plan_id"], backend)
    return item["plan_id"]


MEMBERS = [
    {"kind": "agent_template", "id": "writer", "member_name": "writer"},
    {
        "kind": "agent_group",
        "id": "business-planning",
        "member_name": "business",
        "display_name": "商业策划专家团",
    },
    {
        "kind": "agent_group",
        "id": "technology-insight",
        "member_name": "insight",
        "display_name": "技术洞察专家团",
    },
]


class _MemoryGroup:
    def __init__(self, monkeypatch, **extra):
        self.state = {
            "team_name": "outer-team",
            "members": MEMBERS,
            **extra,
        }
        monkeypatch.setattr(group_service, "read_group", lambda _group_id: self.state)
        monkeypatch.setattr(group_service, "_save", lambda _state: None)


class _Pool:
    def __init__(self):
        self.entries = {}

    async def get(self, team_id):
        return self.entries.get(team_id)

    def add(self, team_id, *, organization_id=""):
        task_pool = (
            SimpleNamespace(organization_id=organization_id)
            if organization_id
            else None
        )
        backend = SimpleNamespace(org_task_manager=task_pool)
        self.entries[team_id] = SimpleNamespace(
            current_session_id=SESSION,
            agent=SimpleNamespace(team_backend=backend),
        )
        return backend


class _Launcher:
    def __init__(self, pool):
        self.pool = pool
        self.calls = []

    async def launch(self, **kwargs):
        self.calls.append(kwargs)
        self.pool.add(kwargs["team_id"])
        return SimpleNamespace(team_id=kwargs["team_id"])


class _OrganizationRecord:
    organization_id = ORG

    def model_dump(self, **_kwargs):
        return {"organization_id": ORG}


class _OrgRuntime:
    def __init__(self, pool):
        self.pool = pool
        self.created = []
        self.invites = []

    async def create_organization(self, **kwargs):
        self.created.append(kwargs)
        backend = self.pool.entries[kwargs["owner_team_id"]].agent.team_backend
        backend.org_task_manager = SimpleNamespace(
            organization_id=kwargs["organization_id"]
        )
        return _OrganizationRecord()

    async def invite_team(self, **kwargs):
        self.invites.append(kwargs)
        backend = self.pool.entries[kwargs["target_team_id"]].agent.team_backend
        backend.org_task_manager = SimpleNamespace(
            organization_id=kwargs["organization_id"]
        )
        return _OrganizationRecord()


class _TaskPool:
    def __init__(self, *, tasks=(), incomplete=(), summary_team_id=None):
        self.tasks = list(tasks)
        self.incomplete = list(incomplete)
        self.summary_team_id = summary_team_id

    async def list_tasks(self, *, status=None, assigned_team_id=None, limit=50):
        return [
            item
            for item in self.tasks
            if (status is None or item.status == status)
            and (assigned_team_id is None or item.assigned_team_id == assigned_team_id)
        ]

    async def list_incomplete_summary_executions(self):
        return self.incomplete

    async def get_summary_team(self):
        if self.summary_team_id is None:
            return None
        return SimpleNamespace(summary_team_id=self.summary_team_id)


def _task(
    task_id,
    *,
    root_id=None,
    status=OrgTaskStatus.COMPLETED,
    team_id=None,
    created_at=2000,
):
    return SimpleNamespace(
        task_id=task_id,
        root_task_id=root_id or task_id,
        parent_task_id=None if root_id is None else root_id,
        status=status,
        assigned_team_id=team_id,
        created_at=created_at,
        title=f"title {task_id}",
        output_abstract=f"output {task_id}",
        output_context=None,
    )


def test_owner_prompt_lets_the_model_choose_an_unnamed_aggregation_mode():
    prompt = bootstrap._OWNER_PROMPT_SUFFIX
    reminder = bootstrap._OWNER_START_REMINDER
    assert "The aggregation mode is not selected for you" in prompt
    assert "If the user named neither, choose one from the task" in prompt
    assert "leave each child OPEN" in prompt
    assert "do not call org_delegate_task unless" in prompt
    assert "group-member:{that proxy's member_name}" in prompt
    assert "claim_capability" in prompt
    assert "do not substitute agent_group_name" in prompt
    assert "choose one from the task" in reminder
    assert "Leave them claimable" in reminder
    assert "group-member:{member_name}" in reminder
    assert "claim_capability" in reminder
    assert "Do not substitute agent_group_name" in reminder
    assert "org_create_and_invite_expert_team" in prompt
    assert "Write only the requested deliverable" in prompt
    assert "org_create_and_invite_expert_team" in reminder
    assert "requested deliverable" in reminder


def test_owner_preserves_user_length_requirements_when_creating_summary_tasks():
    prompt = bootstrap._OWNER_PROMPT_SUFFIX
    assert "Keep approximate length approximate" in prompt
    assert "'约500字' does not authorize percentage tolerances" in prompt
    assert "Do not add these as acceptance criteria" in prompt
    assert "Preserve explicit user limits such as '不超过500字'" in prompt
    assert "user-specified per-section counts" in prompt
    assert "into org_create_summary_execution without tightening them" in prompt


@pytest.mark.asyncio
async def test_owner_prime_does_not_select_or_start_the_root(monkeypatch):
    calls = []

    async def _invoke(tool, inputs):
        calls.append((type(tool).__name__, dict(inputs)))
        return SimpleNamespace(success=True)

    monkeypatch.setattr(bootstrap, "_invoke_owner_tool", _invoke)

    class _Pool:
        async def register_leader(self, **_kwargs):
            return None

        async def get_task(self, _task_id):
            return SimpleNamespace(status=OrgTaskStatus.OPEN, aggregation=None)

    await bootstrap._owner_primes_root_task(
        task_pool=_Pool(),
        team_id="org-expert-owner",
        session_id=SESSION,
        plan={
            "plan_id": "plan-1",
            "body": "最终完成500字左右的报告返回给我",
            "members": ["business", "insight"],
        },
    )

    actions = [inputs.get("action") for _name, inputs in calls]
    assert calls[0][0] == "OrgClaimTaskTool"
    assert "set_aggregation_mode" not in actions
    assert "start" not in actions


def test_mentions_keep_order_and_instance_identity_is_stable():
    selected = bootstrap.mentioned_expert_teams(
        ["insight", "writer", "insight", "business"], MEMBERS
    )
    assert [item["member_name"] for item in selected] == [
        "insight",
        "business",
    ]
    assert bootstrap.instance_team_id(
        SESSION, "business"
    ) == bootstrap.instance_team_id(SESSION, "business")
    assert bootstrap.instance_team_id(
        SESSION, "business"
    ) != bootstrap.instance_team_id(SESSION, "insight")
    legacy = bootstrap.mentioned_expert_teams(
        ["insight", "business"],
        [
            {
                "kind": "expert_team",
                "definition_id": "technology-insight",
                "member_name": "insight",
            },
            {
                "kind": "expert_team",
                "definition_id": "business-planning",
                "member_name": "business",
            },
        ],
    )
    assert [(item["kind"], item["id"]) for item in legacy] == [
        ("agent_group", "technology-insight"),
        ("agent_group", "business-planning"),
    ]


def test_plan_keeps_mentions_and_first_expert_is_owner(monkeypatch):
    group = _MemoryGroup(monkeypatch)
    mentions = ["business", "insight"]
    plan = bootstrap.record_organization_plan(
        SESSION,
        mentions=mentions,
        body="写可行性报告",
        plan_id="message-1",
    )
    assert mentions == ["business", "insight"]
    assert plan["members"] == ["business", "insight"]
    assert plan["owner_member"] == "business"
    assert plan["organization_id"] == bootstrap.new_organization_id(SESSION, "message-1")
    assert group.state["organization_plans"] == [plan]

    # Message retries do not duplicate a run.
    bootstrap.record_organization_plan(
        SESSION,
        mentions=["business", "insight"],
        body="写可行性报告",
        plan_id="message-1",
    )
    assert len(group.state["organization_plans"]) == 1


def test_expert_teams_with_a_single_expert_stay_off_the_organization(monkeypatch):
    group = _MemoryGroup(monkeypatch)
    mentions = ["business", "writer", "insight"]
    plan = bootstrap.record_organization_plan(
        SESSION,
        mentions=mentions,
        body="专家团和单个专家一起看",
        plan_id="message-mixed",
    )
    assert plan is None
    assert mentions == ["business", "writer", "insight"]
    assert group.state.get("organization_plans", []) == []
    assert group.state["direct_routes"] == [
        {"plan_id": "message-mixed", "members": ["business", "insight"]}
    ]
    assert bootstrap.direct_route_for_member(SESSION, "business", "message-mixed")
    assert not bootstrap.direct_route_for_member(SESSION, "writer", "message-mixed")
    bootstrap.record_organization_plan(
        SESSION,
        mentions=["business", "writer", "insight"],
        body="专家团和单个专家一起看",
        plan_id="message-mixed",
    )
    assert len(group.state["direct_routes"]) == 1
    assert (
        bootstrap.record_organization_plan(
            SESSION,
            mentions=["business", "writer"],
            body="一个团加一个专家",
            plan_id="message-one",
        )
        is None
    )
    assert group.state["direct_routes"][-1] == {
        "plan_id": "message-one",
        "members": ["business"],
    }
    legacy = _MemoryGroup(
        monkeypatch,
        members=[
            {"kind": "expert", "id": "writer", "member_name": "writer"},
            {
                "kind": "agent_group",
                "id": "business-planning",
                "member_name": "business",
            },
            {
                "kind": "agent_group",
                "id": "technology-insight",
                "member_name": "insight",
            },
        ],
    )
    assert (
        bootstrap.record_organization_plan(
            SESSION,
            mentions=["insight", "writer", "business"],
            body="旧花名册里的单个专家",
            plan_id="message-legacy-mixed",
        )
        is None
    )
    assert legacy.state.get("organization_plans", []) == []
    assert legacy.state["direct_routes"] == [
        {"plan_id": "message-legacy-mixed", "members": ["insight", "business"]}
    ]


@pytest.mark.asyncio
async def test_a_direct_reply_is_not_deferred_behind_an_older_organization(monkeypatch):
    calls = []
    group = _MemoryGroup(monkeypatch)
    bootstrap.record_organization_plan(
        SESSION,
        mentions=["business", "insight"],
        body="一起做上线前检查",
        plan_id="message-org",
    )
    bootstrap.record_organization_plan(
        SESSION,
        mentions=["business", "writer", "insight"],
        body="这条上线说明写得清不清楚",
        plan_id="message-mixed",
    )
    assert [item["plan_id"] for item in group.state["organization_plans"]] == ["message-org"]
    # The proxy answers the mixed message itself now, beside the organization.
    assert not [key for key in bootstrap._deferred_direct if key[1] == "message-mixed"]
    assert bootstrap.direct_route_for_member(SESSION, "business", "message-mixed")

    async def _organization(**kwargs):
        calls.append(("organization", kwargs["plan"]["plan_id"]))
        return "organization-result"

    async def _saved(*_args, **_kwargs):
        return {"kind": "organization"}

    async def _follow(**_kwargs):
        calls.append(("followup",))
        return "followup-result"

    async def _private(_key, task, *, execution=None):
        calls.append(("private", task))
        return "private-result"

    monkeypatch.setattr(bootstrap, "run_organization_member", _organization)
    monkeypatch.setattr(bootstrap, "saved_organization_instance", _saved)
    monkeypatch.setattr(bootstrap, "run_instance_followup", _follow)
    tool = group_chat.RunTeam(
        SimpleNamespace(
            conversation_mode="group_chat",
            team_name="outer-team",
            member_name="business",
        ),
        SimpleNamespace(session_id=SESSION),
        {},
    )
    monkeypatch.setattr(tool, "_run", _private)

    first = await tool.invoke({"run_id": "r-org", "task": "上线前检查"})
    assert first == "organization-result"
    assert calls == [("organization", "message-org")]


@pytest.mark.asyncio
async def test_deferred_direct_reply_reuses_the_proxy_tool():
    calls = []

    class _Tool:
        def __init__(self):
            self.backend = SimpleNamespace(member_name="business")

        async def invoke(self, inputs, **_kwargs):
            calls.append(inputs)
            return "ran"

    bootstrap.remember_proxy_tool(SESSION, _Tool())
    await bootstrap._launch_direct_member(
        SESSION, "business", "message-mixed", "这条上线说明写得清不清楚"
    )
    assert calls == [
        {
            "action": "start",
            "run_id": "direct-message-mixed",
            "content": "这条上线说明写得清不清楚",
        }
    ]


def test_only_the_organization_message_holds_a_member_reply(monkeypatch):
    now = bootstrap._now_ms()
    _MemoryGroup(
        monkeypatch,
        organization_plans=[
            {
                "plan_id": "round-2",
                "status": "running",
                "members": ["business", "insight"],
                "owner_member": "business",
                "created_at": now,
            }
        ],
        direct_routes=[
            {"plan_id": "message-mixed", "members": ["business", "insight"]}
        ],
        organization_teams=[
            {
                "team_id": "org-expert-insight",
                "role": "member",
                "member_name": "insight",
            }
        ],
    )
    # Without a known message the proxy stays held while the organization runs.
    assert bootstrap.group_reply_block_reason(SESSION, "insight")
    assert bootstrap.group_reply_block_reason(
        SESSION, "insight", message_id="round-2"
    )
    # Any other message is answered normally, direct or single-@.
    assert bootstrap.group_reply_block_reason(
        SESSION, "insight", message_id="message-mixed"
    ) is None
    assert bootstrap.group_reply_block_reason(
        SESSION, "insight", message_id="message-single"
    ) is None
    assert bootstrap.group_reply_block_reason(
        SESSION,
        "team-leader",
        team_id="org-expert-insight",
        message_id="message-mixed",
    )
    plans = group_service.read_group(SESSION)["organization_plans"]
    plans[0]["status"] = "done"
    assert (
        bootstrap.group_reply_block_reason(
            SESSION, "insight", message_id="message-mixed"
        )
        is None
    )


def test_public_agent_group_roster_records_an_organization_plan(monkeypatch):
    _MemoryGroup(
        monkeypatch,
        members=[
            {
                "kind": "agent_group",
                "id": "business-planning",
                "member_name": "business",
                "display_name": "商业策划专家团",
            },
            {
                "kind": "agent_group",
                "id": "software-architecture-design",
                "member_name": "architecture",
                "display_name": "代码架构设计专家团",
            },
        ],
    )
    plan = bootstrap.record_organization_plan(
        SESSION,
        mentions=["business", "architecture"],
        body="写可行性报告",
        plan_id="message-public",
    )
    assert plan["members"] == ["business", "architecture"]
    assert plan["owner_member"] == "business"


def test_follow_up_forms_an_organization_owned_by_its_first_team(monkeypatch):
    _MemoryGroup(
        monkeypatch,
        members=[
            {
                "kind": "agent_group",
                "id": "business-planning",
                "member_name": "business",
            },
            {
                "kind": "agent_group",
                "id": "technology-insight",
                "member_name": "insight",
            },
            {
                "kind": "agent_group",
                "id": "contract-review",
                "member_name": "review",
            },
        ],
        organization_teams=[
            {
                "member_name": "business",
                "team_id": "owner-team",
                "role": "owner",
            }
        ],
        organization_plans=[
            {
                "plan_id": "round-1",
                "members": ["business", "insight"],
                "owner_member": "business",
                "status": "running",
                "created_at": 1,
            }
        ],
    )
    plan = bootstrap.record_organization_plan(
        SESSION,
        mentions=["insight", "review"],
        body="下一轮",
        plan_id="round-2",
    )
    assert plan["members"] == ["insight", "review"]
    assert plan["owner_member"] == "insight"
    assert plan["status"] == "pending"
    assert bootstrap._blocking_earlier_plans(SESSION, plan)


def test_identical_expert_set_still_gets_a_new_organization(monkeypatch):
    _MemoryGroup(
        monkeypatch,
        members=[
            {
                "kind": "agent_group",
                "id": "business-planning",
                "member_name": "business",
            },
            {
                "kind": "agent_group",
                "id": "technology-insight",
                "member_name": "insight",
            },
            {
                "kind": "agent_group",
                "id": "contract-review",
                "member_name": "review",
            },
        ],
    )
    first = bootstrap.record_organization_plan(
        SESSION,
        mentions=["insight", "business"],
        body="第一轮",
        plan_id="round-1",
    )
    same = bootstrap.record_organization_plan(
        SESSION,
        mentions=["business", "insight"],
        body="同一批再来",
        plan_id="round-2",
    )
    changed = bootstrap.record_organization_plan(
        SESSION,
        mentions=["insight", "review"],
        body="换一个",
        plan_id="round-3",
    )
    assert set(same["members"]) == set(first["members"])
    assert same["organization_id"] == bootstrap.new_organization_id(SESSION, "round-2")
    assert same["organization_id"] != first["organization_id"]
    assert same["owner_member"] == "business"
    assert first["owner_member"] == "insight"
    assert changed["organization_id"] == bootstrap.new_organization_id(SESSION, "round-3")
    assert changed["organization_id"] != first["organization_id"]
    assert bootstrap.instance_team_id(SESSION, "insight") == bootstrap.instance_team_id(
        SESSION, "insight"
    )


def test_legacy_plan_does_not_reuse_the_session_organization(monkeypatch):
    _MemoryGroup(
        monkeypatch,
        organization_plans=[
            {
                "plan_id": "old-round",
                "members": ["business", "insight"],
                "owner_member": "business",
                "status": "done",
            }
        ],
    )
    plan = bootstrap.record_organization_plan(
        SESSION,
        mentions=["insight", "business"],
        body="新一轮",
        plan_id="round-again",
    )
    assert plan["organization_id"] == bootstrap.new_organization_id(
        SESSION, "round-again"
    )
    assert plan["organization_id"] != ORG
    assert plan["owner_member"] == "insight"


@pytest.mark.asyncio
async def test_each_proxy_launches_its_fixed_org_enabled_instance():
    pool = _Pool()
    launcher = _Launcher(pool)
    runtime = SimpleNamespace(pool=pool)

    owner_id = await bootstrap.ensure_member_instance(
        runtime=runtime,
        launcher=launcher,
        session_id=SESSION,
        outer_team_id="outer-team",
        member=MEMBERS[1],
        is_owner=True,
    )
    member_id = await bootstrap.ensure_member_instance(
        runtime=runtime,
        launcher=launcher,
        session_id=SESSION,
        outer_team_id="outer-team",
        member=MEMBERS[2],
        is_owner=False,
    )

    owner_call, member_call = launcher.calls
    assert owner_id == bootstrap.instance_team_id(SESSION, "business")
    assert member_id == bootstrap.instance_team_id(SESSION, "insight")
    assert owner_call["session_id"] == SESSION
    assert owner_call["share_db_from_team_id"] == "outer-team"
    assert owner_call["enable_organization"] is True
    assert owner_call["leader_tools"][0].type == group_chat.COMPLETE_RUN
    assert owner_call["extra_capabilities"] == [
        "group-member:business",
        "group-coordination",
    ]
    assert "org_claim_task" in owner_call["leader_prompt_suffix"]
    assert "do not use swarmflow or ordinary create_task" in owner_call[
        "leader_prompt_suffix"
    ]
    assert member_call["leader_tools"] is None
    assert member_call["extra_capabilities"] == ["group-member:insight"]

    # A second call reuses the live proxy-bound instance.
    await bootstrap.ensure_member_instance(
        runtime=runtime,
        launcher=launcher,
        session_id=SESSION,
        outer_team_id="outer-team",
        member=MEMBERS[1],
        is_owner=True,
    )
    assert len(launcher.calls) == 2


@pytest.mark.asyncio
async def test_owner_start_watchdog_queues_idempotent_org_reminder(monkeypatch):
    class _TaskPool:
        async def list_tasks(self, **_kwargs):
            return []

        async def list_incomplete_summary_executions(self):
            return []

    scheduled = []
    org_runtime = SimpleNamespace(
        _schedule_leader_turn=lambda **kwargs: scheduled.append(kwargs)
    )
    monkeypatch.setattr(bootstrap, "OWNER_START_WATCHDOG_SECONDS", 0)

    await bootstrap._queue_owner_start_reminder(
        org_runtime=org_runtime,
        task_pool=_TaskPool(),
        team_id="owner-team",
        session_id=SESSION,
        plan_id="plan-1",
    )

    assert scheduled[0]["team_id"] == "owner-team"
    assert "org_view_tasks first" in scheduled[0]["prompt"]
    assert "do not duplicate the root" in scheduled[0]["prompt"]

    root_id = bootstrap._root_task_id("plan-1")

    class _ChildPool:
        async def list_tasks(self, **_kwargs):
            return [_task("child", root_id=root_id, created_at=1)]

    child_pool = _ChildPool()
    scheduled.clear()
    await bootstrap._queue_owner_start_reminder(
        org_runtime=org_runtime,
        task_pool=child_pool,
        team_id="owner-team",
        session_id=SESSION,
        plan_id="plan-1",
    )
    assert scheduled == []


@pytest.mark.asyncio
async def test_reused_instance_takes_the_current_owner_role():
    team_id = bootstrap.instance_team_id(SESSION, "insight")

    class _Builder:
        def __init__(self):
            self.names = []

        def remove_section(self, name):
            self.names = [item for item in self.names if item != name]

        def add_section(self, section):
            self.names.append(section.name)

    class _Harness:
        def __init__(self):
            self.added = []
            self.removed = []
            self.system_prompt_builder = _Builder()

        def add_tool(self, tool):
            self.added.append(tool.key)

        def remove_tool(self, name):
            self.removed.append(name)

    harness = _Harness()
    agent = SimpleNamespace(
        spec=SimpleNamespace(metadata={"capabilities": ["group-member:insight"]}),
        harness=harness,
    )
    pool = _Pool()
    pool.entries[team_id] = SimpleNamespace(
        current_session_id=SESSION,
        agent=agent,
    )
    launched = _Launcher(pool)

    owner_id = await bootstrap.ensure_member_instance(
        runtime=SimpleNamespace(pool=pool),
        launcher=launched,
        session_id=SESSION,
        outer_team_id="outer-team",
        member=MEMBERS[2],
        is_owner=True,
    )
    assert owner_id == team_id
    assert launched.calls == []
    assert harness.removed == ["complete_team_run"]
    assert harness.added == [bootstrap.result_key(SESSION, "insight")]
    assert "group-coordination" in agent.spec.metadata["capabilities"]
    assert harness.system_prompt_builder.names == ["swarm_org_owner"]

    await bootstrap.ensure_member_instance(
        runtime=SimpleNamespace(pool=pool),
        launcher=launched,
        session_id=SESSION,
        outer_team_id="outer-team",
        member=MEMBERS[2],
        is_owner=False,
    )
    assert launched.calls == []
    assert "group-coordination" not in agent.spec.metadata["capabilities"]
    assert harness.system_prompt_builder.names == []


@pytest.mark.asyncio
async def test_followup_launched_instance_reused_as_owner_reenables_organization():
    from openjiuwen.agent_teams.organization.runtime import OrganizationRuntimeManager

    team_id = bootstrap.instance_team_id(SESSION, "insight")
    tools = {}

    class _SpecLauncher:
        def __init__(self, pool):
            self.pool = pool
            self.calls = []

        async def launch(self, **kwargs):
            self.calls.append(kwargs)
            spec = SimpleNamespace(metadata={"capabilities": []}, enable_organization=True)
            if kwargs.get("enable_organization") is not None:
                spec.enable_organization = kwargs["enable_organization"]
            harness = SimpleNamespace(
                add_tool=lambda tool: tools.__setitem__(tool.card.name, tool),
                remove_tool=lambda name: tools.pop(name, None),
            )
            self.pool.entries[kwargs["team_id"]] = SimpleNamespace(
                current_session_id=SESSION,
                agent=SimpleNamespace(
                    spec=spec,
                    harness=harness,
                    team_backend=SimpleNamespace(is_leader=True, team_name=kwargs["team_id"]),
                ),
            )
            return SimpleNamespace(team_id=kwargs["team_id"])

    pool = _Pool()
    launcher = _SpecLauncher(pool)
    runtime = SimpleNamespace(pool=pool)
    # A follow-up (e.g. after a restart) launches the instance with organization off.
    await bootstrap.ensure_member_instance(
        runtime=runtime,
        launcher=launcher,
        session_id=SESSION,
        outer_team_id="outer-team",
        member=MEMBERS[2],
        is_owner=False,
        enable_organization=False,
        leader_prompt_suffix=bootstrap._FOLLOWUP_PROMPT_SUFFIX,
    )
    assert launcher.calls[0]["leader_prompt_suffix"] == bootstrap._FOLLOWUP_PROMPT_SUFFIX
    agent = (await pool.get(team_id)).agent
    assert agent.spec.enable_organization is False

    # The next multi-@ round reuses that instance as the Owner.
    await bootstrap.ensure_member_instance(
        runtime=runtime,
        launcher=launcher,
        session_id=SESSION,
        outer_team_id="outer-team",
        member=MEMBERS[2],
        is_owner=True,
    )
    assert len(launcher.calls) == 1
    assert agent.spec.enable_organization is True
    manager = OrganizationRuntimeManager.__new__(OrganizationRuntimeManager)
    await manager.ensure_control_tools(agent, session_id=SESSION)
    assert "org_create_organization" in tools


class _BakingLauncher:
    """Bakes the role suffix into the leader prompt like the expert-org launcher."""

    def __init__(self, pool):
        self.pool = pool
        self.calls = []

    async def launch(self, **kwargs):
        self.calls.append(kwargs)
        sections = []

        def _remove(name):
            sections[:] = [item for item in sections if item[0] != name]

        builder = SimpleNamespace(
            remove_section=_remove,
            add_section=lambda section: sections.append((section.name, section.content["en"])),
            sections=sections,
        )
        harness = SimpleNamespace(
            system_prompt_builder=builder,
            add_tool=lambda _tool: None,
            remove_tool=lambda _name: None,
        )
        spec = SimpleNamespace(
            metadata={"capabilities": []},
            leader=SimpleNamespace(prompt="Base leader prompt.\n" + kwargs.get("leader_prompt_suffix", "")),
            enable_organization=kwargs.get("enable_organization", True),
        )
        self.pool.entries[kwargs["team_id"]] = SimpleNamespace(
            current_session_id=SESSION,
            agent=SimpleNamespace(spec=spec, harness=harness),
        )
        return SimpleNamespace(team_id=kwargs["team_id"])


async def _org_round(pool, launcher, *, is_owner: bool):
    runtime = SimpleNamespace(pool=pool)
    team_id = await bootstrap.ensure_member_instance(
        runtime=runtime,
        launcher=launcher,
        session_id=SESSION,
        outer_team_id="outer-team",
        member=MEMBERS[2],
        is_owner=is_owner,
    )
    await bootstrap._set_member_instance_silence(runtime, team_id, SESSION, silent=not is_owner)
    return (await pool.get(team_id)).agent


def _override(agent):
    sections = dict(agent.harness.system_prompt_builder.sections)
    return sections.get("swarm_org_role_override")


@pytest.mark.asyncio
async def test_reused_instance_overrides_the_baked_role_on_a_role_change():
    # A: member first, then Owner.
    pool = _Pool()
    launcher = _BakingLauncher(pool)
    await _org_round(pool, launcher, is_owner=False)
    agent = await _org_round(pool, launcher, is_owner=True)
    assert len(launcher.calls) == 1
    assert launcher.calls[0]["leader_prompt_suffix"] == bootstrap._MEMBER_SILENCE
    assert "ROLE UPDATE — OWNER" in (_override(agent) or "")
    assert _override(agent) == bootstrap._ROLE_OVERRIDE_OWNER

    # B: Owner first, then member.
    pool = _Pool()
    launcher = _BakingLauncher(pool)
    await _org_round(pool, launcher, is_owner=True)
    agent = await _org_round(pool, launcher, is_owner=False)
    assert len(launcher.calls) == 1
    assert launcher.calls[0]["leader_prompt_suffix"] == bootstrap._OWNER_PROMPT_SUFFIX
    assert _override(agent) == bootstrap._ROLE_OVERRIDE_MEMBER

    # Back to the baked role: the override is removed again.
    agent = await _org_round(pool, launcher, is_owner=True)
    assert _override(agent) is None

    # C: first launched by a follow-up, then Owner.
    pool = _Pool()
    launcher = _BakingLauncher(pool)
    team_id = await bootstrap.ensure_member_instance(
        runtime=SimpleNamespace(pool=pool),
        launcher=launcher,
        session_id=SESSION,
        outer_team_id="outer-team",
        member=MEMBERS[2],
        is_owner=False,
        enable_organization=False,
        leader_prompt_suffix=bootstrap._FOLLOWUP_PROMPT_SUFFIX,
    )
    assert launcher.calls[0]["leader_prompt_suffix"] == bootstrap._FOLLOWUP_PROMPT_SUFFIX
    assert _override((await pool.get(team_id)).agent) is None
    agent = await _org_round(pool, launcher, is_owner=True)
    assert len(launcher.calls) == 1
    assert _override(agent) == bootstrap._ROLE_OVERRIDE_OWNER


@pytest.mark.asyncio
async def test_same_role_reuse_adds_no_override_and_is_stable():
    for is_owner in (True, False):
        pool = _Pool()
        launcher = _BakingLauncher(pool)
        agent = await _org_round(pool, launcher, is_owner=is_owner)
        leader_prompt = agent.spec.leader.prompt
        agent = await _org_round(pool, launcher, is_owner=is_owner)
        reused = list(agent.harness.system_prompt_builder.sections)
        assert _override(agent) is None
        assert agent.spec.leader.prompt == leader_prompt
        agent = await _org_round(pool, launcher, is_owner=is_owner)
        assert list(agent.harness.system_prompt_builder.sections) == reused

    # A role change re-synced twice yields the identical prompt.
    pool = _Pool()
    launcher = _BakingLauncher(pool)
    await _org_round(pool, launcher, is_owner=False)
    agent = await _org_round(pool, launcher, is_owner=True)
    once = list(agent.harness.system_prompt_builder.sections)
    agent = await _org_round(pool, launcher, is_owner=True)
    assert list(agent.harness.system_prompt_builder.sections) == once


async def _followup_turn(pool, launcher):
    team_id = await bootstrap.ensure_member_instance(
        runtime=SimpleNamespace(pool=pool),
        launcher=launcher,
        session_id=SESSION,
        outer_team_id="outer-team",
        member=MEMBERS[2],
        is_owner=False,
        enable_organization=False,
        leader_prompt_suffix=bootstrap._FOLLOWUP_PROMPT_SUFFIX,
    )
    agent = (await pool.get(team_id)).agent
    bootstrap._mount_followup_tool(agent, "follow-key")
    return agent


@pytest.mark.asyncio
@pytest.mark.parametrize("baked_owner", [False, True])
async def test_followup_reuse_drops_the_role_override_and_the_next_round_rebuilds_it(baked_owner):
    pool = _Pool()
    launcher = _BakingLauncher(pool)
    # First round bakes one role; the second round takes the other one.
    await _org_round(pool, launcher, is_owner=baked_owner)
    agent = await _org_round(pool, launcher, is_owner=not baked_owner)
    expected = bootstrap._ROLE_OVERRIDE_MEMBER if baked_owner else bootstrap._ROLE_OVERRIDE_OWNER
    assert _override(agent) == expected

    had_silence = "swarm_org_member_silence" in dict(agent.harness.system_prompt_builder.sections)
    agent = await _followup_turn(pool, launcher)
    sections = dict(agent.harness.system_prompt_builder.sections)
    # Apart from the dropped override, a follow-up behaves as before.
    assert "swarm_org_role_override" not in sections
    assert ("swarm_org_member_silence" in sections) is had_silence
    assert sections["swarm_instance_followup"] == bootstrap._FOLLOWUP_PROMPT_SUFFIX
    assert len(launcher.calls) == 1

    bootstrap._restore_followup_tool(agent, session_id=SESSION, member_name="insight", had_tool=False)
    # The next organization round recomputes the override from the baked role.
    agent = await _org_round(pool, launcher, is_owner=not baked_owner)
    assert _override(agent) == expected
    assert "swarm_instance_followup" not in dict(agent.harness.system_prompt_builder.sections)
    once = list(agent.harness.system_prompt_builder.sections)
    agent = await _org_round(pool, launcher, is_owner=not baked_owner)
    assert list(agent.harness.system_prompt_builder.sections) == once
    # Back in the baked role, no override remains.
    agent = await _org_round(pool, launcher, is_owner=baked_owner)
    assert _override(agent) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("is_owner", [False, True])
async def test_followup_launched_instance_gets_the_override_for_either_org_role(is_owner):
    pool = _Pool()
    launcher = _BakingLauncher(pool)
    agent = await _followup_turn(pool, launcher)
    assert _override(agent) is None
    bootstrap._restore_followup_tool(agent, session_id=SESSION, member_name="insight", had_tool=False)
    agent = await _org_round(pool, launcher, is_owner=is_owner)
    expected = bootstrap._ROLE_OVERRIDE_OWNER if is_owner else bootstrap._ROLE_OVERRIDE_MEMBER
    assert _override(agent) == expected
    assert len(launcher.calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("silent", [False, True])
async def test_silence_without_a_prompt_builder_only_touches_tools(silent):
    removed = []
    team_id = bootstrap.instance_team_id(SESSION, "insight")
    pool = _Pool()
    pool.entries[team_id] = SimpleNamespace(
        current_session_id=SESSION,
        agent=SimpleNamespace(harness=SimpleNamespace(remove_tool=removed.append)),
    )
    await bootstrap._set_member_instance_silence(SimpleNamespace(pool=pool), team_id, SESSION, silent=silent)
    assert removed == (["group_send_message", "send_file"] if silent else [])


def test_baked_role_reads_only_a_string_leader_prompt():
    assert bootstrap._baked_role(None) is None
    assert bootstrap._baked_role(SimpleNamespace(leader=None)) is None
    assert bootstrap._baked_role(SimpleNamespace(leader=SimpleNamespace(prompt=None))) is None
    assert bootstrap._baked_role(SimpleNamespace(leader=SimpleNamespace(prompt="plain"))) is None
    owner = SimpleNamespace(leader=SimpleNamespace(prompt="x\n" + bootstrap._OWNER_PROMPT_SUFFIX))
    assert bootstrap._baked_role(owner) == "owner"


class _RenderingLauncher:
    """Launches into openjiuwen's real SystemPromptBuilder.

    With ``recovered`` set, it imitates a cold recovery after a restart: the
    spec comes from the checkpoint, not from this launch's role arguments.
    """

    def __init__(self, pool, recovered: dict | None = None):
        self.pool = pool
        self.recovered = recovered
        self.calls = []

    async def launch(self, **kwargs):
        from openjiuwen.harness.prompts import PromptSection
        from openjiuwen.harness.prompts.builder import SystemPromptBuilder

        self.calls.append(kwargs)
        source = self.recovered or kwargs
        builder = SystemPromptBuilder(language="en")
        builder.add_section(PromptSection(name="identity", content={"en": "ID", "cn": "ID"}, priority=10))
        tools = set()
        harness = SimpleNamespace(
            system_prompt_builder=builder,
            add_tool=lambda tool: tools.add(tool.card.name),
            remove_tool=lambda name: tools.discard(name),
            tools=tools,
        )
        spec = SimpleNamespace(
            metadata={"capabilities": []},
            leader=SimpleNamespace(prompt="Base\n" + source["leader_prompt_suffix"]),
            enable_organization=source["enable_organization"],
        )
        self.pool.entries[kwargs["team_id"]] = SimpleNamespace(
            current_session_id=SESSION,
            agent=SimpleNamespace(spec=spec, harness=harness),
        )
        return SimpleNamespace(team_id=kwargs["team_id"])


def _section_names(agent) -> list:
    return [section.name for section in agent.harness.system_prompt_builder.get_effective_sections()]


def _check_role(agent, *, baked: str, role: str, first: bool) -> str:
    """Assert the sections and tools for ``role`` and return the rendered prompt."""
    names = _section_names(agent)
    rendered = agent.harness.system_prompt_builder.build()
    overrides = {
        "owner": "[SWARM GROUP ORGANIZATION ROLE UPDATE — OWNER]",
        "member": "[SWARM GROUP ORGANIZATION ROLE UPDATE — MEMBER]",
    }
    for name, marker in overrides.items():
        assert (marker in rendered) == (name == role and baked != role), (role, name)
    assert ("swarm_org_member_silence" in names) == (role == "member")
    assert "swarm_instance_followup" not in names
    assert ("swarm_org_owner" in names) == (role == "owner" and not first)
    assert ("complete_team_run" in agent.harness.tools) == (role == "owner" and not first)
    assert agent.spec.enable_organization is True
    return rendered


async def _render_step(pool, launcher, role: str):
    if role == "followup":
        return await _followup_turn(pool, launcher)
    return await _org_round(pool, launcher, is_owner=role == "owner")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "roles",
    [
        ("member", "followup", "member"),
        ("member", "owner", "followup", "owner"),
        ("owner", "followup", "owner"),
        ("owner", "member", "followup", "member"),
        ("member", "followup", "owner"),
    ],
)
async def test_reused_instance_renders_one_role_through_followups(roles):
    pool = _Pool()
    launcher = _RenderingLauncher(pool)
    baked = roles[0]
    agent = None
    for index, role in enumerate(roles):
        names_before = _section_names(agent) if agent is not None else []
        agent = await _render_step(pool, launcher, role)
        if role == "followup":
            # The follow-up keeps develop's behaviour; it only drops the override.
            rendered = agent.harness.system_prompt_builder.build()
            dropped = {"swarm_org_owner", "swarm_org_role_override"}
            expected = {name for name in names_before if name not in dropped} | {"swarm_instance_followup"}
            assert sorted(_section_names(agent)) == sorted(expected)
            assert "ROLE UPDATE" not in rendered
        else:
            rendered = _check_role(agent, baked=baked, role=role, first=index == 0)
        if index:
            # A repeated sync for the same turn keeps the prompt byte-identical.
            again = await _render_step(pool, launcher, role)
            assert again.harness.system_prompt_builder.build() == rendered
        if role == "followup":
            bootstrap._restore_followup_tool(agent, session_id=SESSION, member_name="insight", had_tool=False)
    assert len(launcher.calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("recovered_suffix", "recovered_org", "baked", "role"),
    [
        ("_MEMBER_SILENCE", True, "member", "owner"),
        ("_OWNER_PROMPT_SUFFIX", True, "owner", "member"),
        ("_FOLLOWUP_PROMPT_SUFFIX", False, "followup", "owner"),
        ("_FOLLOWUP_PROMPT_SUFFIX", False, "followup", "member"),
    ],
)
async def test_cold_recovered_instance_takes_the_requested_role(recovered_suffix, recovered_org, baked, role):
    pool = _Pool()
    launcher = _RenderingLauncher(
        pool,
        recovered={
            "leader_prompt_suffix": getattr(bootstrap, recovered_suffix),
            "enable_organization": recovered_org,
        },
    )
    agent = await _org_round(pool, launcher, is_owner=role == "owner")
    assert len(launcher.calls) == 1
    assert agent.spec.enable_organization is True
    rendered = _check_role(agent, baked=baked, role=role, first=False)
    agent = await _org_round(pool, launcher, is_owner=role == "owner")
    assert agent.harness.system_prompt_builder.build() == rendered


@pytest.mark.asyncio
@pytest.mark.parametrize("role", ["owner", "member", "followup"])
async def test_genuine_first_launch_is_unchanged(role):
    pool = _Pool()
    launcher = _RenderingLauncher(pool)
    agent = await _render_step(pool, launcher, role)
    suffix = {
        "owner": bootstrap._OWNER_PROMPT_SUFFIX,
        "member": bootstrap._MEMBER_SILENCE,
        "followup": bootstrap._FOLLOWUP_PROMPT_SUFFIX,
    }[role]
    assert launcher.calls[0]["leader_prompt_suffix"] == suffix
    assert agent.spec.leader.prompt == "Base\n" + suffix
    assert agent.spec.enable_organization is (role != "followup")
    expected = {
        "owner": ["identity"],
        "member": ["identity", "swarm_org_member_silence"],
        "followup": ["identity", "swarm_instance_followup"],
    }[role]
    assert sorted(_section_names(agent)) == sorted(expected)
    assert agent.harness.tools == ({"complete_team_run"} if role == "followup" else set())


@pytest.mark.asyncio
@pytest.mark.parametrize("baked_owner", [False, True])
async def test_followup_inside_an_org_round_join_matches_develop(baked_owner):
    """A follow-up between ensure_member_instance and the silence step of a round.

    The follow-up drops the role override and the silence step does not add it
    back, so the race ends in develop's state: no override beside or after the
    follow-up section.
    """
    pool = _Pool()
    launcher = _RenderingLauncher(pool)
    runtime = SimpleNamespace(pool=pool)
    await _org_round(pool, launcher, is_owner=baked_owner)
    team_id = bootstrap.instance_team_id(SESSION, "insight")
    is_owner = not baked_owner

    await bootstrap.ensure_member_instance(
        runtime=runtime,
        launcher=launcher,
        session_id=SESSION,
        outer_team_id="outer-team",
        member=MEMBERS[2],
        is_owner=is_owner,
    )
    agent = await _followup_turn(pool, launcher)
    assert "swarm_org_role_override" not in _section_names(agent)
    await bootstrap._set_member_instance_silence(runtime, team_id, SESSION, silent=not is_owner)
    # The silence step must not re-add an override next to the live follow-up section.
    assert "swarm_instance_followup" in _section_names(agent)
    assert "swarm_org_role_override" not in _section_names(agent)
    bootstrap._restore_followup_tool(agent, session_id=SESSION, member_name="insight", had_tool=is_owner)

    rendered = agent.harness.system_prompt_builder.build()
    names = _section_names(agent)
    assert "swarm_instance_followup" not in names
    assert "swarm_org_role_override" not in names
    assert ("swarm_org_member_silence" in names) is not is_owner
    assert "ROLE UPDATE" not in rendered
    assert len(launcher.calls) == 1


def test_a_new_organization_preserves_and_scopes_previous_members(monkeypatch):
    group = _MemoryGroup(
        monkeypatch,
        organization_id="gorg-old",
        organization_teams=[
            {"member_name": "insight", "team_id": "old-insight", "role": "member"},
            {"member_name": "business", "team_id": "old-business", "role": "owner"},
        ],
    )
    group_service.upsert_group_organization_team(
        SESSION,
        "gorg-new",
        {
            "member_name": "business",
            "team_id": "old-business",
            "role": "owner",
            "id": "business-planning",
        },
    )
    assert [item["member_name"] for item in group_service.group_organization_teams(SESSION, "gorg-new")] == [
        "business"
    ]
    assert {item["member_name"] for item in group_service.group_organization_teams(SESSION, "gorg-old")} == {"business", "insight"}
    assert group.state["organization_id"] == "gorg-new"


@pytest.mark.asyncio
async def test_failed_organization_is_released_before_a_different_set(monkeypatch):
    old = "gorg-old"
    new = "gorg-new"
    owner_team = bootstrap.instance_team_id(SESSION, "business")
    group = _MemoryGroup(
        monkeypatch,
        organization_id=old,
        organization_teams=[
            {
                "member_name": "business",
                "team_id": owner_team,
                "role": "owner",
                "id": "business-planning",
            }
        ],
        organization_plans=[
            {
                "plan_id": "old-plan",
                "members": ["business", "insight"],
                "owner_member": "business",
                "organization_id": old,
                "status": "running",
                "created_at": 1,
            }
        ],
    )
    pool = _Pool()
    backend = pool.add(owner_team, organization_id=old)
    released = []
    created = []

    class _Runtime:
        async def release_membership(self, **kwargs):
            released.append(kwargs)
            backend.org_task_manager = None

        async def create_organization(self, **kwargs):
            created.append(kwargs)
            backend.org_task_manager = SimpleNamespace(
                organization_id=kwargs["organization_id"]
            )
            return _OrganizationRecord()

    runtime = SimpleNamespace(pool=pool)
    with pytest.raises(RuntimeError, match="live organization"):
        await bootstrap.sync_organization_membership(
            runtime=runtime,
            org_runtime=_Runtime(),
            session_id=SESSION,
            organization_id=new,
            owner_member="business",
            owner_display_name="商业策划专家团",
            teams=[{"member_name": "business", "team_id": owner_team, "role": "owner"}],
        )
    assert released == []
    assert created == []

    group.state["organization_plans"][0]["status"] = "failed"
    await bootstrap.sync_organization_membership(
        runtime=runtime,
        org_runtime=_Runtime(),
        session_id=SESSION,
        organization_id=new,
        owner_member="business",
        owner_display_name="商业策划专家团",
        teams=[{"member_name": "business", "team_id": owner_team, "role": "owner"}],
    )
    assert released[0]["organization_id"] == old
    assert released[0]["owner_team_id"] == owner_team
    assert created[0]["organization_id"] == new
    assert backend.org_task_manager.organization_id == new


@pytest.mark.asyncio
async def test_a_recorded_plan_does_not_pin_the_previous_organization(monkeypatch):
    old = "gorg-old"
    new = "gorg-new"
    owner_team = bootstrap.instance_team_id(SESSION, "business")
    _MemoryGroup(
        monkeypatch,
        organization_id=old,
        organization_teams=[
            {
                "member_name": "business",
                "team_id": owner_team,
                "role": "owner",
                "id": "business-planning",
            }
        ],
        organization_plans=[
            {
                "plan_id": "later-plan",
                "members": ["business", "insight", "architecture"],
                "owner_member": "business",
                "organization_id": old,
                "status": "pending",
                "created_at": 2,
            }
        ],
    )
    pool = _Pool()
    backend = pool.add(owner_team, organization_id=old)
    released = []
    created = []

    class _Runtime:
        async def release_membership(self, **kwargs):
            released.append(kwargs)
            backend.org_task_manager = None

        async def create_organization(self, **kwargs):
            created.append(kwargs)
            backend.org_task_manager = SimpleNamespace(
                organization_id=kwargs["organization_id"]
            )
            return _OrganizationRecord()

    await bootstrap.sync_organization_membership(
        runtime=SimpleNamespace(pool=pool),
        org_runtime=_Runtime(),
        session_id=SESSION,
        organization_id=new,
        owner_member="business",
        owner_display_name="商业策划专家团",
        teams=[{"member_name": "business", "team_id": owner_team, "role": "owner"}],
    )
    assert released[0]["organization_id"] == old
    assert created[0]["organization_id"] == new
    assert backend.org_task_manager.organization_id == new


@pytest.mark.asyncio
async def test_a_started_owner_keeps_a_pending_organization(monkeypatch):
    old = "gorg-old"
    new = "gorg-new"
    owner_team = bootstrap.instance_team_id(SESSION, "business")
    _MemoryGroup(
        monkeypatch,
        organization_plans=[
            {
                "plan_id": "started-plan",
                "members": ["business", "insight"],
                "owner_member": "business",
                "organization_id": old,
                "status": "pending",
                "created_at": 1,
            }
        ],
    )
    pool = _Pool()
    pool.add(owner_team, organization_id=old)
    hold = asyncio.Event()
    owner = asyncio.create_task(hold.wait())
    bootstrap._owner_runs[(SESSION, "started-plan")] = owner
    released = []

    class _Runtime:
        async def release_membership(self, **kwargs):
            released.append(kwargs)

        async def create_organization(self, **_kwargs):
            raise AssertionError("a started round must keep its organization")

    try:
        with pytest.raises(RuntimeError, match="live organization"):
            await bootstrap.sync_organization_membership(
                runtime=SimpleNamespace(pool=pool),
                org_runtime=_Runtime(),
                session_id=SESSION,
                organization_id=new,
                owner_member="business",
                owner_display_name="商业策划专家团",
                teams=[
                    {"member_name": "business", "team_id": owner_team, "role": "owner"}
                ],
            )
        assert released == []
    finally:
        hold.set()
        await owner
        bootstrap._owner_runs.pop((SESSION, "started-plan"), None)


@pytest.mark.asyncio
async def test_recovered_root_is_complete_without_the_new_wait_clock():
    plan_id = "plan-1"
    root_id = bootstrap._root_task_id(plan_id)
    root = _task(root_id, status=OrgTaskStatus.COMPLETED, created_at=1)

    class _Pool:
        def __init__(self, incomplete):
            self.incomplete = incomplete

        async def get_task(self, task_id):
            return root if task_id == root_id else None

        async def list_incomplete_summary_executions(self):
            return self.incomplete

    state, roots = await bootstrap._round_state(
        _Pool([SimpleNamespace(root_task_id="other-root")]),
        plan_id,
    )
    assert state == "completed"
    assert roots == [root]

    state, _roots = await bootstrap._round_state(
        _Pool([SimpleNamespace(root_task_id=root_id)]),
        plan_id,
    )
    assert state == "running"

    class _Empty:
        async def get_task(self, _task_id):
            return None

        async def list_incomplete_summary_executions(self):
            return []

    assert (await bootstrap._round_state(_Empty(), plan_id))[0] == "running"


def _clear_queued_plan_claims() -> None:
    for plan_id in ("plan-1", "plan-2", "plan-next"):
        bootstrap._plan_events.pop((SESSION, plan_id), None)
        for member_name in ("business", "insight", "architecture"):
            bootstrap.release_organization_plan_claim(SESSION, plan_id, member_name)
            bootstrap._proxy_backends.pop((SESSION, member_name), None)
            task = bootstrap._queued_plans.pop((SESSION, plan_id, member_name), None)
            if task is not None and not task.done():
                task.cancel()


@pytest.mark.asyncio
async def test_a_later_plan_waits_instead_of_joining_the_older_run(monkeypatch, tmp_path):
    _clear_queued_plan_claims()
    now = bootstrap._now_ms()
    older = {
        "plan_id": "plan-1",
        "members": ["business", "insight"],
        "owner_member": "business",
        "status": "running",
        "created_at": now,
        "organization_id": ORG,
        "body": "任务一",
    }
    newer = {
        "plan_id": "plan-2",
        "members": ["business", "insight"],
        "owner_member": "business",
        "status": "pending",
        "created_at": now + 1,
        "organization_id": "gorg-new",
        "body": "任务二",
    }
    group = _MemoryGroup(monkeypatch, organization_plans=[older, newer])
    history = tmp_path / "history.jsonl"

    class _Conversation:
        history_path = history

    async def _conversation():
        return _Conversation()

    calls = []

    async def _organization(**kwargs):
        calls.append(kwargs["plan"]["plan_id"])
        return "joined"

    monkeypatch.setattr(bootstrap, "run_organization_member", _organization)
    tool = group_chat.RunTeam(
        SimpleNamespace(
            member_name="business",
            conversation_mode="group_chat",
            team_name="outer",
            group_conversation=_conversation,
        ),
        SimpleNamespace(session_id=SESSION),
        {},
    )
    history.write_text(
        json.dumps(
            {
                "client_message_id": "plan-1",
                "sender": "user",
                "mentions": ["business", "insight"],
            }
        )
        + "\n",
        encoding="utf-8",
    )
    await tool.invoke({"run_id": "retry", "task": "任务一"})
    assert calls == ["plan-1"]

    history.write_text(
        history.read_text(encoding="utf-8")
        + json.dumps(
            {
                "client_message_id": "plan-2",
                "sender": "user",
                "mentions": ["business", "insight"],
            }
        )
        + "\n",
        encoding="utf-8",
    )
    queued = await tool.invoke({"run_id": "next", "task": "任务二"})
    assert queued.data["status"] == "queued"
    assert queued.data["plan_id"] == "plan-2"
    assert calls == ["plan-1"]
    group.state["organization_plans"][0]["status"] = "done"
    bootstrap._plan_event(SESSION, "plan-1").set()
    waiter = bootstrap._queued_plans[(SESSION, "plan-2", "business")]
    await waiter
    assert calls == ["plan-1", "plan-2"]


@pytest.mark.asyncio
async def test_waiting_on_a_signalled_but_live_plan_yields_to_the_loop(monkeypatch):
    """A set event whose plan still reads live must not spin the waiter.

    ``event.wait()`` on a set event returns without suspending, so a waiter that
    kept awaiting it would never yield and would starve every other task. This
    happens when a plan's status write fails after its event was set.
    """
    _clear_queued_plan_claims()
    monkeypatch.setattr(bootstrap, "POLL_SECONDS", 0.05)
    now = bootstrap._now_ms()
    older = {
        "plan_id": "plan-1",
        "members": ["business", "insight"],
        "owner_member": "business",
        "status": "running",
        "created_at": now,
        "organization_id": ORG,
    }
    newer = {
        "plan_id": "plan-2",
        "members": ["business", "insight"],
        "owner_member": "business",
        "status": "pending",
        "created_at": now + 1,
        "organization_id": "gorg-new",
    }
    group = _MemoryGroup(monkeypatch, organization_plans=[older, newer])
    bootstrap._plan_event(SESSION, "plan-1").set()

    waiter = asyncio.create_task(
        bootstrap.wait_for_earlier_organization_plans(SESSION, "business", newer)
    )
    try:
        await asyncio.wait_for(asyncio.sleep(0.2), timeout=2)
        assert not waiter.done()

        group.state["organization_plans"][0]["status"] = "done"
        bootstrap._plan_event(SESSION, "plan-1").set()
        await asyncio.wait_for(waiter, timeout=2)
    finally:
        if not waiter.done():
            waiter.cancel()
        _clear_queued_plan_claims()


@pytest.mark.asyncio
async def test_a_late_run_team_joins_the_older_plan_before_queueing(monkeypatch, tmp_path):
    _clear_queued_plan_claims()
    now = bootstrap._now_ms()
    older = {
        "plan_id": "plan-1",
        "members": ["business", "insight"],
        "owner_member": "business",
        "status": "pending",
        "created_at": now,
        "organization_id": ORG,
        "body": "任务一",
    }
    newer = {
        "plan_id": "plan-2",
        "members": ["business", "insight"],
        "owner_member": "business",
        "status": "pending",
        "created_at": now + 1,
        "organization_id": ORG,
        "body": "任务二",
    }
    _MemoryGroup(monkeypatch, organization_plans=[older, newer])
    history = tmp_path / "history.jsonl"
    history.write_text(
        "\n".join(
            json.dumps(
                {
                    "client_message_id": plan_id,
                    "sender": "user",
                    "mentions": ["business", "insight"],
                }
            )
            for plan_id in ("plan-1", "plan-2")
        )
        + "\n",
        encoding="utf-8",
    )

    class _Conversation:
        history_path = history

    async def _conversation():
        return _Conversation()

    calls = []

    async def _organization(**kwargs):
        calls.append(kwargs["plan"]["plan_id"])
        return "joined"

    monkeypatch.setattr(bootstrap, "run_organization_member", _organization)
    tool = group_chat.RunTeam(
        SimpleNamespace(
            member_name="business",
            conversation_mode="group_chat",
            team_name="outer",
            group_conversation=_conversation,
        ),
        SimpleNamespace(session_id=SESSION),
        {},
    )
    first = await tool.invoke({"run_id": "late", "task": "任务一"})
    assert calls == ["plan-1"]
    assert getattr(first, "data", {}).get("status") != "queued"

    queued = await tool.invoke({"run_id": "next", "task": "任务二"})
    assert queued.data["status"] == "queued"
    assert queued.data["plan_id"] == "plan-2"
    assert calls == ["plan-1"]


def _roster_with_architecture() -> list[dict]:
    return [
        *MEMBERS,
        {
            "kind": "agent_group",
            "id": "software-architecture-design",
            "member_name": "architecture",
            "display_name": "代码架构设计专家团",
        },
    ]


@pytest.mark.asyncio
async def test_overlapping_plan_queues_the_owner_when_it_is_recorded(monkeypatch, tmp_path):
    _clear_queued_plan_claims()
    now = bootstrap._now_ms()
    older = {
        "plan_id": "plan-1",
        "members": ["business", "insight"],
        "owner_member": "business",
        "status": "running",
        "created_at": now,
        "organization_id": ORG,
        "body": "上一问",
    }
    group = _MemoryGroup(
        monkeypatch,
        members=_roster_with_architecture(),
        organization_plans=[older],
    )
    calls = []

    async def _run(**kwargs):
        calls.append((kwargs["plan"]["plan_id"], kwargs["ensure_members"]))
        return SimpleNamespace(success=True)

    monkeypatch.setattr(bootstrap, "run_organization_member", _run)
    owner = SimpleNamespace(member_name="architecture")
    bootstrap.remember_proxy_backend(SESSION, owner)
    plan = bootstrap.record_organization_plan(
        SESSION,
        mentions=["architecture", "business", "insight"],
        body="后一问",
        plan_id="plan-next",
    )
    assert plan["status"] == "pending"
    assert plan["owner_member"] == "architecture"
    waiter = bootstrap._queued_plans[(SESSION, "plan-next", "architecture")]
    await asyncio.sleep(0)
    assert calls == []

    history = tmp_path / "history.jsonl"
    history.write_text(
        json.dumps(
            {
                "client_message_id": "plan-next",
                "sender": "user",
                "mentions": ["architecture", "business", "insight"],
            }
        )
        + "\n",
        encoding="utf-8",
    )

    async def _conversation():
        return SimpleNamespace(history_path=history)

    tool = group_chat.RunTeam(
        SimpleNamespace(
            member_name="architecture",
            conversation_mode="group_chat",
            team_name="outer",
            group_conversation=_conversation,
        ),
        SimpleNamespace(session_id=SESSION),
        {},
    )
    queued = await tool.invoke({"run_id": "next", "task": "后一问"})
    assert queued.data["status"] == "queued"
    assert queued.data["plan_id"] == "plan-next"
    assert calls == []
    assert bootstrap._queued_plans[(SESSION, "plan-next", "architecture")] is waiter

    group.state["organization_plans"][0]["status"] = "done"
    bootstrap._plan_event(SESSION, "plan-1").set()
    await waiter
    assert calls == [("plan-next", True)]
    assert group.state["organization_plans"][1]["status"] == "pending"


@pytest.mark.asyncio
async def test_early_bind_failure_keeps_the_overlapping_plan_pending(monkeypatch):
    now = bootstrap._now_ms()
    older = {
        "plan_id": "plan-1",
        "members": ["business", "insight"],
        "owner_member": "business",
        "status": "running",
        "created_at": now,
        "organization_id": ORG,
        "body": "上一问",
    }
    newer = {
        "plan_id": "plan-next",
        "members": ["architecture", "business", "insight"],
        "owner_member": "business",
        "status": "pending",
        "created_at": now + 1,
        "organization_id": "gorg-next",
        "body": "后一问",
    }
    group = _MemoryGroup(
        monkeypatch,
        members=_roster_with_architecture(),
        organization_plans=[older, newer],
    )

    async def _ensure(**_kwargs):
        return "org-expert-business"

    async def _sync(**_kwargs):
        raise RuntimeError("team already belongs to a live organization: " + ORG)

    async def _quiet(*_args, **_kwargs):
        return None

    monkeypatch.setattr(
        bootstrap, "_organization_runtime", lambda: (object(), object(), object())
    )
    monkeypatch.setattr(bootstrap, "ensure_member_instance", _ensure)
    monkeypatch.setattr(bootstrap, "sync_organization_membership", _sync)
    monkeypatch.setattr(bootstrap, "_record_team_run", _quiet)
    monkeypatch.setattr(bootstrap, "_set_member_instance_silence", _quiet)
    monkeypatch.setattr(bootstrap, "_block_template_expert_creation", _quiet)
    monkeypatch.setattr(group_service, "upsert_group_organization_team", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(group_service, "group_organization_teams", lambda _session_id, _organization_id=None: [])

    result = await bootstrap._run_organization_member_once(
        backend=SimpleNamespace(member_name="business"),
        session_id=SESSION,
        plan=newer,
    )
    assert result.success is False
    assert "live organization" in result.error
    assert group.state["organization_plans"][1]["status"] == "pending"


@pytest.mark.asyncio
async def test_duplicate_proxy_tool_calls_join_one_member_run(monkeypatch):
    entered = asyncio.Event()
    release = asyncio.Event()
    calls = 0

    async def _once(**_kwargs):
        nonlocal calls
        calls += 1
        entered.set()
        await release.wait()
        return "done"

    monkeypatch.setattr(bootstrap, "_run_organization_member_once", _once)
    backend = SimpleNamespace(member_name="business")
    plan = {"plan_id": "same-plan"}

    first = asyncio.create_task(
        bootstrap.run_organization_member(
            backend=backend, session_id=SESSION, plan=plan
        )
    )
    await entered.wait()
    second = asyncio.create_task(
        bootstrap.run_organization_member(
            backend=backend, session_id=SESSION, plan=plan
        )
    )
    await asyncio.sleep(0)
    release.set()

    assert await asyncio.gather(first, second) == ["done", "done"]
    assert calls == 1


@pytest.mark.asyncio
async def test_first_instance_creates_org_and_outer_team_is_not_invited():
    pool = _Pool()
    runtime = SimpleNamespace(pool=pool)
    org_runtime = _OrgRuntime(pool)
    owner_id = bootstrap.instance_team_id(SESSION, "business")
    member_id = bootstrap.instance_team_id(SESSION, "insight")
    pool.add("outer-team")
    pool.add(owner_id)
    pool.add(member_id)
    teams = [
        {
            "member_name": "business",
            "team_id": owner_id,
            "role": "owner",
        },
        {
            "member_name": "insight",
            "team_id": member_id,
            "role": "member",
        },
    ]

    await bootstrap.sync_organization_membership(
        runtime=runtime,
        org_runtime=org_runtime,
        session_id=SESSION,
        organization_id=ORG,
        owner_member="business",
        owner_display_name="商业策划专家团",
        teams=teams,
    )
    assert [item["owner_team_id"] for item in org_runtime.created] == [owner_id]
    assert [
        (item["inviter_team_id"], item["target_team_id"])
        for item in org_runtime.invites
    ] == [(owner_id, member_id)]
    assert pool.entries["outer-team"].agent.team_backend.org_task_manager is None

    # Already-bound teams are not invited twice.
    await bootstrap.sync_organization_membership(
        runtime=runtime,
        org_runtime=org_runtime,
        session_id=SESSION,
        organization_id=ORG,
        owner_member="business",
        owner_display_name="商业策划专家团",
        teams=teams,
    )
    assert len(org_runtime.created) == 1
    assert len(org_runtime.invites) == 1


@pytest.mark.asyncio
async def test_summary_is_paused_only_when_completion_is_confirmed(
    monkeypatch,
):
    paused = []

    async def _pause(**kwargs):
        paused.append(kwargs["team_name"])
        return True

    monkeypatch.setattr("openjiuwen.core.runner.Runner.pause_agent_team", _pause)
    pool = _TaskPool(
        tasks=[_task("root")],
        incomplete=["running-summary"],
        summary_team_id="summary-team",
    )
    await bootstrap.pause_organization_instances(
        session_id=SESSION,
        task_pool=pool,
        team_ids=["owner", "member"],
        include_summary=False,
    )
    assert paused == ["owner", "member"]

    paused.clear()
    pool.incomplete = []
    await bootstrap.pause_organization_instances(
        session_id=SESSION,
        task_pool=pool,
        team_ids=["owner", "member"],
        include_summary=True,
    )
    assert paused == ["owner", "member", "summary-team"]


@pytest.mark.asyncio
async def test_non_owner_receives_only_its_completed_subtasks():
    pool = _TaskPool(
        tasks=[
            _task("mine", root_id="root", team_id="insight"),
            _task(
                "old",
                root_id="old-root",
                team_id="insight",
                created_at=1,
            ),
            _task("other", root_id="root", team_id="architecture"),
            _task(
                "open",
                root_id="root",
                team_id="insight",
                status=OrgTaskStatus.IN_PROGRESS,
            ),
        ]
    )
    result = await bootstrap.team_contribution(pool, "insight", 2000)
    assert [item["task_id"] for item in result] == ["mine"]


@pytest.mark.asyncio
async def test_single_team_run_team_path_is_unchanged(monkeypatch):
    calls = []
    tool = group_chat.RunTeam(
        SimpleNamespace(
            conversation_mode="group_chat",
            team_name="outer-team",
            member_name="insight",
        ),
        SimpleNamespace(session_id=SESSION),
        {},
    )

    async def _private(key, task, *, execution=None):
        calls.append(("private", task))
        return "private-result"

    async def _organization(**kwargs):
        calls.append(("organization", kwargs["plan"]["plan_id"]))
        return "organization-result"

    monkeypatch.setattr(tool, "_run", _private)
    monkeypatch.setattr(bootstrap, "run_organization_member", _organization)
    monkeypatch.setattr(bootstrap, "pending_organization_plan", lambda *_args: None)
    result = await tool.invoke({"run_id": "r1", "task": "调研"})
    assert result == "private-result"

    monkeypatch.setattr(
        bootstrap,
        "pending_organization_plan",
        lambda *_args: {"plan_id": "message-1"},
    )
    result = await tool.invoke({"run_id": "r2", "task": "联合调研"})
    assert result == "organization-result"
    assert calls == [
        ("private", "调研"),
        ("organization", "message-1"),
    ]


def _stale_plan() -> dict:
    return {
        "plan_id": "plan-1",
        "members": ["business", "insight"],
        "owner_member": "business",
        "status": "running",
        "created_at": 0,
        "body": "联合调研",
    }


@pytest.mark.asyncio
async def test_live_owner_run_is_not_expired_into_a_private_team(monkeypatch):
    plan = _stale_plan()
    _MemoryGroup(monkeypatch, organization_plans=[plan])
    hold = asyncio.Event()
    task = asyncio.create_task(hold.wait())
    bootstrap._owner_runs[(SESSION, plan["plan_id"])] = task
    calls = []
    tool = group_chat.RunTeam(
        SimpleNamespace(
            conversation_mode="group_chat",
            team_name="outer-team",
            member_name="insight",
        ),
        SimpleNamespace(session_id=SESSION),
        {},
    )

    async def _private(key, task_text, *, execution=None):
        calls.append(("private", task_text))
        return "private-result"

    async def _organization(**kwargs):
        calls.append(("organization", kwargs["plan"]["plan_id"]))
        return "organization-result"

    monkeypatch.setattr(tool, "_run", _private)
    monkeypatch.setattr(bootstrap, "run_organization_member", _organization)
    try:
        found = bootstrap.pending_organization_plan(SESSION, "insight")
        assert found["plan_id"] == "plan-1"
        assert plan["status"] == "running"
        result = await tool.invoke({"run_id": "retry", "task": "再次挂接"})
        assert result == "organization-result"
        assert calls == [("organization", "plan-1")]
    finally:
        hold.set()
        task.cancel()
        bootstrap._owner_runs.pop((SESSION, plan["plan_id"]), None)


@pytest.mark.asyncio
async def test_stale_plan_without_a_live_owner_run_expires(monkeypatch):
    plan = _stale_plan()
    _MemoryGroup(monkeypatch, organization_plans=[plan])
    bootstrap._owner_runs.pop((SESSION, plan["plan_id"]), None)
    bootstrap._queued_plans.pop((SESSION, plan["plan_id"], "business"), None)

    assert bootstrap.pending_organization_plan(SESSION, "insight") is None
    assert plan["status"] == "expired"


@pytest.mark.asyncio
async def test_queued_plan_is_not_expired_while_an_older_round_runs(monkeypatch):
    plan = _stale_plan()
    plan["status"] = "pending"
    _MemoryGroup(monkeypatch, organization_plans=[plan])
    bootstrap._owner_runs.pop((SESSION, plan["plan_id"]), None)
    hold = asyncio.Event()
    task = asyncio.create_task(hold.wait())
    bootstrap._queued_plans[(SESSION, plan["plan_id"], "business")] = task
    try:
        found = bootstrap.pending_organization_plan(SESSION, "insight")
        assert found["plan_id"] == "plan-1"
        assert plan["status"] == "pending"
    finally:
        hold.set()
        task.cancel()
        bootstrap._queued_plans.pop((SESSION, plan["plan_id"], "business"), None)


@pytest.mark.asyncio
async def test_run_team_returns_before_the_owner_finishes(monkeypatch):
    _MemoryGroup(monkeypatch)
    started = asyncio.Event()
    release = asyncio.Event()
    owner_calls = 0

    async def _owner(**_kwargs):
        nonlocal owner_calls
        owner_calls += 1
        started.set()
        await release.wait()

    async def _ready(**_kwargs):
        return "org-expert-business"

    async def _noop(*_args, **_kwargs):
        return None

    monkeypatch.setattr(bootstrap, "_organization_runtime", lambda: (None, None, None))
    monkeypatch.setattr(bootstrap, "ensure_member_instance", _ready)
    monkeypatch.setattr(bootstrap, "_record_team_run", _noop)
    monkeypatch.setattr(bootstrap, "sync_organization_membership", _noop)
    monkeypatch.setattr(bootstrap, "_run_owner_proxy", _owner)
    plan = _stale_plan()
    plan["created_at"] = int(time.time() * 1000)
    backend = SimpleNamespace(member_name="business")
    try:
        result = await bootstrap._run_organization_member_once(
            backend=backend, session_id=SESSION, plan=plan
        )
        assert result.success is True
        assert result.data["posted_to_group"] is False
        assert result.data["accepted"] is True
        assert result.data["role"] == "owner"
        assert "Do not call run_team again" in result.data["content"]
        await asyncio.wait_for(started.wait(), timeout=1)
        member = await bootstrap._run_organization_member_once(
            backend=SimpleNamespace(member_name="insight"),
            session_id=SESSION,
            plan=plan,
        )
        assert member.data["role"] == "member"
        assert member.data["posted_to_group"] is False
        again = await bootstrap._run_organization_member_once(
            backend=backend, session_id=SESSION, plan=plan
        )
        assert again.data["status"] == "running"
        assert owner_calls == 1
    finally:
        release.set()
        task = bootstrap._owner_runs.get((SESSION, plan["plan_id"]))
        if task is not None and not task.done():
            await task
        bootstrap._owner_runs.pop((SESSION, plan["plan_id"]), None)
        bootstrap._member_runs.clear()


class _CardStore:
    def __init__(self, _group_id):
        self.records = {}
        self.calls = []

    def read(self):
        return self.records

    async def upsert_organization_card(self, execution_id, **kwargs):
        self.calls.append((execution_id, kwargs))
        self.records[execution_id] = kwargs
        return kwargs


def _install_card_store(monkeypatch) -> _CardStore:
    store = _CardStore(SESSION)
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.group_execution.GroupExecutions",
        lambda group_id: store,
    )
    return store


@pytest.mark.asyncio
async def test_organization_card_title_progresses_with_its_root(monkeypatch):
    from unittest.mock import AsyncMock

    _MemoryGroup(monkeypatch)
    store = _install_card_store(monkeypatch)
    plan = _stale_plan()
    plan["body"] = "@商业策划 @小红书 原始请求"
    root = SimpleNamespace(
        task_id=bootstrap._root_task_id(plan["plan_id"]),
        title="Swarm group request", description="", parent_task_id=None,
    )
    foreign_root = SimpleNamespace(
        task_id="another-root", title="其他请求的标题", parent_task_id=None,
    )
    pool = SimpleNamespace(list_tasks=AsyncMock(return_value=[foreign_root]))

    async def publish(task_pool=None, status="running"):
        await bootstrap.publish_organization_card(
            session_id=SESSION, plan=plan, organization_id=ORG,
            team_id="owner", task_pool=task_pool, status=status,
        )
        fields = store.calls[-1][1]
        assert fields["task"] == plan["body"]
        assert len(store.records) == 1
        return fields["title"]

    assert await publish() == plan["body"]
    assert await publish(pool) == plan["body"]
    pool.list_tasks.return_value = [root, foreign_root]
    assert await publish(pool) == plan["body"]
    root.description = "团队创建与招募方案\n交付要求"
    assert await publish(pool) == root.description
    root.title = "十人团队商业可行性评估"
    assert await publish(pool) == root.title
    # A missing snapshot during cleanup must not revert the resolved heading.
    assert await publish() == root.title
    pool.list_tasks.return_value = []
    assert await publish(pool) == root.title
    pool.list_tasks.return_value = [root]
    root.output_abstract = "最终报告正文，不是任务标题"
    assert await publish(pool, status="completed") == root.title


@pytest.mark.asyncio
async def test_early_card_only_after_multi_team_owner_acceptance(monkeypatch):
    from jiuwenswarm.server.runtime.agent_adapter.team_helpers import _record_group_organization_plan

    group = _MemoryGroup(monkeypatch)
    store = _install_card_store(monkeypatch)
    for mentions in [["writer"], ["business"], ["writer", "business"], ["writer", "business", "insight"]]:
        await _record_group_organization_plan(SESSION, {"mentions": mentions, "body": "Task", "client_message_id": "ordinary"})
        assert not store.calls
    request = {"mentions": ["business", "insight"], "body": "Task", "client_message_id": "org"}
    await _record_group_organization_plan(SESSION, request)
    assert not store.calls
    assert not group.state.get("organization_plans")
    await _accept_organization_plan(SESSION, request)
    assert len(store.calls) == 1
    assert store.calls[0][1]["organization_stage"] == "starting"
    assert store.calls[0][1]["only_if_missing"] is True


@pytest.mark.asyncio
async def test_unstarted_round_closes_and_live_rounds_stay(monkeypatch):
    _record_group_organization_plan = _accept_organization_plan

    _MemoryGroup(monkeypatch)
    store = _install_card_store(monkeypatch)
    await _record_group_organization_plan(
        SESSION, {"mentions": ["business", "insight"], "body": "Task", "client_message_id": "org"},
    )
    plan_id = "org"
    bootstrap.note_organization_turn_started(SESSION, "business", plan_id)
    bootstrap.note_organization_turn_started(SESSION, "insight", plan_id)
    await bootstrap.finish_organization_member_turn(SESSION, "business")
    assert bootstrap._plan_record(SESSION, plan_id)["status"] == "pending"
    await bootstrap.finish_organization_member_turn(SESSION, "insight")
    assert bootstrap._plan_record(SESSION, plan_id)["status"] == "failed"
    assert store.calls[-1][1]["status"] == "failed"
    assert store.calls[-1][1]["phase"] == "failed"
    assert store.calls[-1][1]["organization_stage"] is None

    await _record_group_organization_plan(
        SESSION, {"mentions": ["business", "insight"], "body": "Live", "client_message_id": "live"},
    )
    hold = asyncio.create_task(asyncio.Event().wait())
    bootstrap._owner_runs[(SESSION, "live")] = hold
    bootstrap.note_organization_turn_started(SESSION, "business", "live")
    bootstrap.note_organization_turn_started(SESSION, "insight", "live")
    await bootstrap.finish_organization_member_turn(SESSION, "business")
    await bootstrap.finish_organization_member_turn(SESSION, "insight")
    assert bootstrap._plan_record(SESSION, "live")["status"] == "pending"
    hold.cancel()
    with pytest.raises(asyncio.CancelledError):
        await hold
    bootstrap._owner_runs.pop((SESSION, "live"), None)

    await _record_group_organization_plan(
        SESSION, {"mentions": ["business", "insight"], "body": "Queued", "client_message_id": "queued"},
    )
    queued = asyncio.create_task(asyncio.Event().wait())
    bootstrap._queued_plans[(SESSION, "queued", "business")] = queued
    bootstrap.note_organization_turn_started(SESSION, "business", "queued")
    bootstrap.note_organization_turn_started(SESSION, "insight", "queued")
    await bootstrap.finish_organization_member_turn(SESSION, "business")
    await bootstrap.finish_organization_member_turn(SESSION, "insight")
    assert bootstrap._plan_record(SESSION, "queued")["status"] == "pending"
    assert "queued" in bootstrap._member_turns[(SESSION, "business")]
    queued.cancel()
    with pytest.raises(asyncio.CancelledError):
        await queued
    bootstrap._queued_plans.pop((SESSION, "queued", "business"), None)

    await _record_group_organization_plan(
        SESSION, {"mentions": ["business", "insight"], "body": "Retry", "client_message_id": "retry"},
    )
    bootstrap.note_organization_turn_started(SESSION, "business", "retry")
    bootstrap.note_organization_run_attempt(SESSION, "business", "retry")
    # An attempt protects a live turn, but does not promise a future retry.
    assert not bootstrap._unstarted_plan_can_close(SESSION, "retry")
    await bootstrap.finish_organization_member_turn(SESSION, "business")
    assert not bootstrap._plan_has_run_attempt(SESSION, "retry")
    # Earlier live/queued plans still block this request independently of attempts.
    await bootstrap.fail_unstarted_organization_round(SESSION, "retry")
    assert bootstrap._plan_record(SESSION, "retry")["status"] == "pending"


@pytest.mark.asyncio
async def test_failed_recording_round_closes_before_proxy_turns(monkeypatch):
    from jiuwenswarm.agents.swarm.group_org_bootstrap import fail_unstarted_organization_round
    _record_group_organization_plan = _accept_organization_plan

    _MemoryGroup(monkeypatch)
    store = _install_card_store(monkeypatch)
    await _record_group_organization_plan(
        SESSION, {"mentions": ["business", "insight"], "body": "Task", "client_message_id": "org"},
    )
    bootstrap.note_organization_turn_started(SESSION, "business", "org")
    await fail_unstarted_organization_round(SESSION, "org")
    assert bootstrap._plan_record(SESSION, "org")["status"] == "pending"
    bootstrap._open_organization_turns.clear()
    await fail_unstarted_organization_round(SESSION, "org")
    assert bootstrap._plan_record(SESSION, "org")["status"] == "failed"
    assert store.calls[-1][1]["status"] == "failed"
    assert store.calls[-1][1]["phase"] == "failed"
    assert bootstrap.peek_member_turn(SESSION, "business") is None


@pytest.mark.asyncio
@pytest.mark.parametrize("task_type,status,expected", [
    ("work", "OPEN", "processing"),
    ("work", "CLAIMED", "executing"),
    ("organization.summary", "IN_PROGRESS", "summarizing"),
])
async def test_organization_stage_follows_real_tasks(monkeypatch, task_type, status, expected):
    from unittest.mock import AsyncMock

    plan = _stale_plan()
    _MemoryGroup(monkeypatch)
    store = _install_card_store(monkeypatch)
    task = SimpleNamespace(task_id="child", task_type=task_type, status=status,
                           parent_task_id=bootstrap._root_task_id(plan["plan_id"]),
                           root_task_id=bootstrap._root_task_id(plan["plan_id"]))
    listed = [task]
    if task_type == "organization.summary":
        listed.append(SimpleNamespace(
            task_id="source", task_type="work", status="COMPLETED", created_at=1,
            parent_task_id=bootstrap._root_task_id(plan["plan_id"]),
        ))
    pool = SimpleNamespace(
        list_tasks=AsyncMock(return_value=listed),
        get_task_review=AsyncMock(return_value=SimpleNamespace(review_status="ACCEPTED")),
    )
    await bootstrap.publish_organization_card(session_id=SESSION, plan=plan, organization_id=ORG,
                                               team_id="owner", task_pool=pool)
    assert store.calls[-1][1]["organization_stage"] == expected
    pool.list_tasks.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("source_status,review_status", [
    ("OPEN", None),
    ("IN_PROGRESS", None),
    ("COMPLETED", None),
    ("COMPLETED", "PENDING"),
    ("COMPLETED", "REJECTED"),
    ("COMPLETED", "NEEDS_REVISION"),
    ("IN_PROGRESS", "ACCEPTED"),
])
async def test_summary_card_waits_for_all_three_sources_to_be_accepted(
    monkeypatch, source_status, review_status,
):
    from unittest.mock import AsyncMock

    _MemoryGroup(monkeypatch)
    store = _install_card_store(monkeypatch)
    plan = _stale_plan()
    root_id = bootstrap._root_task_id(plan["plan_id"])
    sources = [SimpleNamespace(
        task_id=f"source-{index}", parent_task_id=root_id, root_task_id=root_id,
        title=f"Expert {index}", task_type=None, status="COMPLETED", created_at=index,
    ) for index in range(3)]
    sources[-1].status = source_status
    summary = SimpleNamespace(
        task_id="org-summary-early", parent_task_id=None, root_task_id=root_id,
        title="Report", task_type="organization.summary", status="WAITING_SOURCES",
        created_at=4,
    )
    reviews = {task.task_id: SimpleNamespace(review_status="ACCEPTED") for task in sources}
    reviews[sources[-1].task_id] = SimpleNamespace(review_status=review_status)
    pool = SimpleNamespace(
        list_tasks=AsyncMock(return_value=[*sources, summary]),
        get_task_review=AsyncMock(side_effect=lambda task_id: reviews.get(task_id)),
    )

    async def publish():
        await bootstrap.publish_organization_card(
            session_id=SESSION, plan=plan, organization_id=ORG,
            team_id="owner", task_pool=pool,
        )
        return store.calls[-1][1]

    fields = await publish()
    assert len(fields["tasks"]) == 3
    assert summary.task_id not in fields["tasks"]
    assert summary.task_id not in fields["task_details"]
    assert fields["organization_stage"] == "executing"
    assert summary.status == "WAITING_SOURCES"

    sources[-1].status = "COMPLETED"
    reviews[sources[-1].task_id].review_status = "ACCEPTED"
    summary.status = "IN_PROGRESS"
    fields = await publish()
    assert list(fields["tasks"]) == [task.task_id for task in sources] + [summary.task_id]
    assert fields["organization_stage"] == "summarizing"
    assert fields["task_details"][summary.task_id]["member_id"] == "Summary Team"

    summary.status = "COMPLETED"
    fields = await publish()
    assert all(status == "completed" for status in fields["tasks"].values())

    pool.list_tasks.return_value = [summary]
    fields = await publish()
    assert fields["tasks"] == {}
    assert fields["task_details"] == {}
    assert fields["organization_stage"] == "processing"


@pytest.mark.asyncio
async def test_card_write_failure_does_not_block_proxy_launch(monkeypatch):
    from unittest.mock import AsyncMock

    _MemoryGroup(monkeypatch)
    store = _install_card_store(monkeypatch)
    store.upsert_organization_card = AsyncMock(side_effect=RuntimeError("card unavailable"))
    await bootstrap.publish_pending_organization_card(SESSION, {**_stale_plan(), "status": "pending"})
    store.upsert_organization_card.assert_awaited_once()


@pytest.mark.asyncio
async def test_organization_card_rows_follow_expert_children_only(monkeypatch):
    plan = _stale_plan()
    root_id = bootstrap._root_task_id(plan["plan_id"])
    accepted = SimpleNamespace(
        task_id="child-business",
        parent_task_id=root_id,
        title="用户价值及第一版功能范围",
        status="COMPLETED",
        task_type=None,
        created_at=2,
        assignment=SimpleNamespace(team_id="org-expert-business"),
    )
    claimed = SimpleNamespace(
        task_id="child-insight",
        parent_task_id=root_id,
        title="技术路线及主要风险",
        status="CLAIMED",
        task_type=None,
        created_at=3,
        assignment=SimpleNamespace(team_id="org-expert-insight"),
    )
    listed = [
        SimpleNamespace(
            task_id=root_id,
            parent_task_id=None,
            title="Swarm group request",
            status="IN_PROGRESS",
            task_type=None,
            created_at=1,
            assignment=SimpleNamespace(team_id="org-expert-business"),
        ),
        accepted,
        claimed,
        SimpleNamespace(
            task_id="internal-teammate",
            parent_task_id="child-business",
            title="团内拆分",
            status="IN_PROGRESS",
            task_type=None,
            created_at=4,
            assignment=SimpleNamespace(team_id="org-expert-business"),
        ),
        SimpleNamespace(
            task_id="org-summary-1",
            parent_task_id=None,
            root_task_id=root_id,
            title="可行性报告汇总",
            status="IN_PROGRESS",
            task_type="organization.summary",
            created_at=5,
            assignment=SimpleNamespace(team_id="org-summary"),
        ),
    ]
    reviews = {"child-business": SimpleNamespace(review_status="ACCEPTED")}

    class _Pool:
        async def list_tasks(self, **_kwargs):
            return listed

        async def get_task_review(self, task_id):
            return reviews.get(task_id)

    _MemoryGroup(
        monkeypatch,
        organization_teams=[
            {"member_name": "business", "team_id": "org-expert-business", "role": "owner"},
            {"member_name": "insight", "team_id": "org-expert-insight", "role": "member"},
        ],
    )
    rows, details = await bootstrap._organization_rows(
        SESSION, plan, _Pool(), fail_unfinished=False
    )
    assert list(rows) == ["child-business", "child-insight"]
    assert rows["child-business"] == "completed"
    assert rows["child-insight"] == "in_progress"
    assert "org-summary-1" not in details
    assert details["child-business"]["title"] == "用户价值及第一版功能范围"
    assert details["child-business"]["member_id"] == "商业策划专家团"
    assert details["child-insight"]["title"] == "技术路线及主要风险"
    assert details["child-insight"]["member_id"] == "技术洞察专家团"
    failed_rows, _failed_details = await bootstrap._organization_rows(
        SESSION, plan, _Pool(), fail_unfinished=True
    )
    assert failed_rows["child-business"] == "completed"
    assert failed_rows["child-insight"] == "failed"
    assert "org-summary-1" not in failed_rows

    claimed.status = "COMPLETED"
    reviews["child-insight"] = SimpleNamespace(review_status="ACCEPTED")
    rows, details = await bootstrap._organization_rows(
        SESSION, plan, _Pool(), fail_unfinished=False
    )
    assert list(rows) == ["child-business", "child-insight", "org-summary-1"]
    assert rows["org-summary-1"] == "in_progress"
    assert details["org-summary-1"]["title"] == "可行性报告汇总"
    assert details["org-summary-1"]["member_id"] == "Summary Team"

    store = _install_card_store(monkeypatch)
    await bootstrap.publish_organization_card(
        session_id=SESSION,
        plan=plan,
        organization_id=ORG,
        team_id="org-expert-business",
        task_pool=_Pool(),
    )
    execution_id, fields = store.calls[0]
    assert execution_id == bootstrap.organization_execution_id(SESSION, plan["plan_id"])
    assert fields["title"] == "联合调研"
    assert fields["status"] == "running"
    assert fields["owner_member"] == "business"
    assert fields["root_task_id"] == root_id
    assert fields["task_details"]["child-business"]["title"] == "用户价值及第一版功能范围"
    claimed.status = "CLAIMED"
    reviews.pop("child-insight")
    await bootstrap.publish_organization_card(
        session_id=SESSION,
        plan=plan,
        organization_id=ORG,
        team_id="org-expert-business",
        task_pool=_Pool(),
        status="failed",
        fail_unfinished=True,
        create=False,
    )
    assert store.calls[-1][1]["status"] == "failed"
    assert store.calls[-1][1]["tasks"]["child-insight"] == "failed"
    assert store.calls[-1][1]["tasks"]["child-business"] == "completed"
    store.records.clear()
    await bootstrap.publish_organization_card(
        session_id=SESSION,
        plan=plan,
        organization_id=ORG,
        team_id="org-expert-business",
        status="failed",
        fail_unfinished=True,
        create=False,
    )
    assert len(store.calls) == 2


@pytest.mark.asyncio
async def test_completed_expert_child_without_a_verdict_is_in_review():
    task = SimpleNamespace(task_id="child-ppt", status="COMPLETED", task_type=None)

    class _Pool:
        def __init__(self, review):
            self._review = review

        async def get_task_review(self, _task_id):
            return self._review

    assert await bootstrap._expert_row_status(_Pool(SimpleNamespace(review_status="PENDING")), task) == "in_review"
    assert await bootstrap._expert_row_status(_Pool(None), task) == "in_review"
    assert (
        await bootstrap._expert_row_status(_Pool(SimpleNamespace(review_status="ACCEPTED")), task) == "completed"
    )
    assert await bootstrap._expert_row_status(_Pool(SimpleNamespace(review_status="REJECTED")), task) == "failed"
    claimed = SimpleNamespace(task_id="child-ppt", status="CLAIMED", task_type=None)
    assert await bootstrap._expert_row_status(_Pool(None), claimed) == "in_progress"


@pytest.mark.asyncio
async def test_card_rows_keep_names_after_another_round_replaces_the_roster(monkeypatch):
    plan = _stale_plan()
    root_id = bootstrap._root_task_id(plan["plan_id"])
    business = bootstrap.instance_team_id(SESSION, "business")
    insight = bootstrap.instance_team_id(SESSION, "insight")
    listed = [
        SimpleNamespace(
            task_id="child-business",
            parent_task_id=root_id,
            title="第一批内测使用对象",
            status="COMPLETED",
            task_type=None,
            created_at=2,
            assignment=SimpleNamespace(team_id=business),
        ),
        SimpleNamespace(
            task_id="child-insight",
            parent_task_id=root_id,
            title="上线首日最关键环节",
            status="CLAIMED",
            task_type=None,
            created_at=3,
            assignment=SimpleNamespace(team_id=insight),
        ),
    ]

    class _Pool:
        async def list_tasks(self, **_kwargs):
            return listed

        async def get_task_review(self, task_id):
            if task_id == "child-business":
                return SimpleNamespace(review_status="ACCEPTED")
            return None

    _MemoryGroup(
        monkeypatch,
        organization_id="gorg-next",
        organization_teams=[
            {"member_name": "writer", "team_id": "org-expert-other", "role": "member"},
        ],
    )
    _rows, details = await bootstrap._organization_rows(
        SESSION, plan, _Pool(), fail_unfinished=False
    )
    assert details["child-business"]["member_id"] == "商业策划专家团"
    assert details["child-insight"]["member_id"] == "技术洞察专家团"


@pytest.mark.asyncio
async def test_hierarchical_summary_row_names_the_owner_team(monkeypatch):
    plan = _stale_plan()
    root_id = bootstrap._root_task_id(plan["plan_id"])
    root = SimpleNamespace(
        task_id=root_id,
        parent_task_id=None,
        root_task_id=root_id,
        title="Swarm group request",
        status="IN_PROGRESS",
        task_type=None,
        created_at=1,
        assignment=SimpleNamespace(team_id="org-expert-business"),
        aggregation=SimpleNamespace(
            mode="HIERARCHICAL",
            controller_team_id="org-expert-business",
        ),
        output_context=None,
    )
    child = SimpleNamespace(
        task_id="child-business",
        parent_task_id=root_id,
        title="用户价值及第一版功能范围",
        status="CLAIMED",
        task_type=None,
        created_at=2,
        assignment=SimpleNamespace(team_id="org-expert-business"),
    )

    class _Pool:
        def __init__(self, tasks):
            self._tasks = tasks

        async def list_tasks(self, **_kwargs):
            return self._tasks

        async def get_task_review(self, task_id):
            if task_id == "child-business":
                return SimpleNamespace(review_status="ACCEPTED")
            return None

    _MemoryGroup(
        monkeypatch,
        organization_teams=[
            {
                "member_name": "business",
                "team_id": "org-expert-business",
                "role": "owner",
            }
        ],
    )
    early_rows, _early_details = await bootstrap._organization_rows(
        SESSION, plan, _Pool([root, child]), fail_unfinished=False
    )
    assert root_id not in early_rows

    child.status = "COMPLETED"
    waiting_rows, waiting_details = await bootstrap._organization_rows(
        SESSION, plan, _Pool([root, child]), fail_unfinished=False
    )
    assert list(waiting_rows) == ["child-business", root_id]
    assert waiting_rows[root_id] == "in_progress"
    assert waiting_details[root_id]["title"] == "汇总：联合调研"
    assert waiting_details[root_id]["member_id"] == "商业策划专家团"

    root.status = "COMPLETED"
    root.output_context = SimpleNamespace(
        description="# 《10人团队内部知识问答助手》可行性报告（约500字）\n\n正文"
    )
    rows, details = await bootstrap._organization_rows(
        SESSION, plan, _Pool([root, child]), fail_unfinished=False
    )
    assert list(rows) == ["child-business", root_id]
    assert details[root_id]["title"] == "汇总：联合调研"
    assert details[root_id]["member_id"] == "商业策划专家团"
    assert rows[root_id] == "completed"

    root.aggregation.mode = "SUMMARY_TEAM"
    plain_rows, _plain_details = await bootstrap._organization_rows(
        SESSION, plan, _Pool([root, child]), fail_unfinished=False
    )
    assert root_id not in plain_rows


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["HIERARCHICAL", "SUMMARY_TEAM"])
async def test_accepted_repair_opens_the_summary_row(monkeypatch, mode):
    plan = _stale_plan()
    root_id = bootstrap._root_task_id(plan["plan_id"])
    root = SimpleNamespace(
        task_id=root_id,
        parent_task_id=None,
        root_task_id=root_id,
        title="Swarm group request",
        status="COMPLETED",
        task_type=None,
        created_at=1,
        assignment=SimpleNamespace(team_id="org-expert-business"),
        aggregation=SimpleNamespace(
            mode=mode,
            controller_team_id="org-expert-business",
        ),
        output_context=SimpleNamespace(description="10人团队内部知识问答助手 · 可行性报告（简）"),
    )
    original = SimpleNamespace(
        task_id="child-tech",
        parent_task_id=root_id,
        title="技术洞察章节",
        status="COMPLETED",
        task_type=None,
        created_at=2,
        assignment=SimpleNamespace(team_id="org-expert-insight"),
        metadata={},
    )
    repair = SimpleNamespace(
        task_id="repair-tech",
        parent_task_id=root_id,
        title="修复：技术洞察章节",
        status="CLAIMED",
        task_type=None,
        created_at=3,
        assignment=SimpleNamespace(team_id="org-expert-insight"),
        metadata={"repairs_task_id": "child-tech"},
    )
    reviews = {"child-tech": SimpleNamespace(review_status="NEEDS_REVISION")}
    listed = [root, original, repair]
    summary_id = root_id
    if mode == "SUMMARY_TEAM":
        summary_id = "org-summary-repair"
        listed.append(SimpleNamespace(
            task_id=summary_id, parent_task_id=None, root_task_id=root_id,
            title="汇总：联合调研", status="COMPLETED", task_type="organization.summary",
            created_at=4, assignment=SimpleNamespace(team_id="org-summary"),
        ))

    class _Pool:
        async def list_tasks(self, **_kwargs):
            return listed

        async def get_task_review(self, task_id):
            return reviews.get(task_id)

    _MemoryGroup(
        monkeypatch,
        organization_teams=[
            {"member_name": "business", "team_id": "org-expert-business", "role": "owner"},
            {"member_name": "insight", "team_id": "org-expert-insight", "role": "member"},
        ],
    )
    hidden, _hidden_details = await bootstrap._organization_rows(
        SESSION, plan, _Pool(), fail_unfinished=False
    )
    assert root_id not in hidden
    assert summary_id not in hidden
    assert hidden["child-tech"] == "failed"

    repair.status = "COMPLETED"
    reviews["repair-tech"] = SimpleNamespace(review_status="ACCEPTED")
    rows, details = await bootstrap._organization_rows(
        SESSION, plan, _Pool(), fail_unfinished=False
    )
    assert rows["child-tech"] == "failed"
    assert rows["repair-tech"] == "completed"
    assert rows[summary_id] == "completed"
    assert details[summary_id]["title"] == "汇总：联合调研"
    assert details[summary_id]["member_id"] == (
        "商业策划专家团" if mode == "HIERARCHICAL" else "Summary Team"
    )


@pytest.mark.asyncio
async def test_card_appears_only_after_the_owner_organization_is_bound(monkeypatch):
    plan = _stale_plan()
    plan["created_at"] = int(time.time() * 1000)
    _MemoryGroup(monkeypatch, organization_plans=[plan])
    published = []

    async def _publish(**kwargs):
        published.append(kwargs)

    async def _ready(**_kwargs):
        return "org-expert-business"

    async def _noop(*_args, **_kwargs):
        return None

    async def _owner(**_kwargs):
        return None

    async def _bound(*_args, **_kwargs):
        return SimpleNamespace(org_task_manager=SimpleNamespace(organization_id=ORG))

    async def _unbound(*_args, **_kwargs):
        return SimpleNamespace(org_task_manager=SimpleNamespace(organization_id="other"))

    monkeypatch.setattr(bootstrap, "_organization_runtime", lambda: (object(), None, None))
    monkeypatch.setattr(bootstrap, "ensure_member_instance", _ready)
    monkeypatch.setattr(bootstrap, "_record_team_run", _noop)
    monkeypatch.setattr(bootstrap, "sync_organization_membership", _noop)
    monkeypatch.setattr(bootstrap, "_run_owner_proxy", _owner)
    monkeypatch.setattr(bootstrap, "publish_organization_card", _publish)
    monkeypatch.setattr(bootstrap, "_live_backend", _unbound)
    try:
        await bootstrap._run_organization_member_once(
            backend=SimpleNamespace(member_name="business"),
            session_id=SESSION,
            plan=plan,
        )
        assert published == []
        monkeypatch.setattr(bootstrap, "_live_backend", _bound)
        await bootstrap._run_organization_member_once(
            backend=SimpleNamespace(member_name="business"),
            session_id=SESSION,
            plan=plan,
        )
        await bootstrap._run_organization_member_once(
            backend=SimpleNamespace(member_name="insight"),
            session_id=SESSION,
            plan=plan,
        )
        assert len(published) == 1
        assert published[0]["organization_id"] == ORG
        assert published[0]["team_id"] == "org-expert-business"
    finally:
        await asyncio.sleep(0)
        task = bootstrap._owner_runs.get((SESSION, plan["plan_id"]))
        if task is not None and not task.done():
            await task
        bootstrap._owner_runs.pop((SESSION, plan["plan_id"]), None)
        bootstrap._member_runs.clear()


@pytest.mark.asyncio
async def test_swarm_dissolve_erases_rows_without_stopping_experts(monkeypatch):
    plan = {"plan_id": "plan-1", "status": "done"}
    group = _MemoryGroup(
        monkeypatch,
        organization_id=ORG,
        organization_teams=[
            {"team_id": "org-expert-business", "role": "owner", "member_name": "business"}
        ],
        organization_plans=[plan],
    )
    calls = []

    class _Runtime:
        async def dissolve_organization(self, **kwargs):
            calls.append(("runtime_dissolve", kwargs))

        async def release_membership(self, **kwargs):
            calls.append(("release", kwargs))

    class _Pool:
        async def get_summary_team(self):
            return None

        async def dissolve_organization(self):
            calls.append(("pool_dissolve", None))

        async def release_membership(self):
            calls.append(("pool_release", None))

    await bootstrap.dissolve_completed_swarm_organization(
        org_runtime=_Runtime(),
        task_pool=_Pool(),
        session_id=SESSION,
        organization_id=ORG,
        owner_team_id="org-expert-business",
    )

    assert [name for name, _ in calls] == ["release", "pool_dissolve"]
    assert calls[0][1]["organization_id"] == ORG
    assert calls[0][1]["owner_team_id"] == "org-expert-business"
    assert "organization_id" not in group.state
    assert group.state["organization_teams"] == []
    assert group.state["organization_plans"] == [plan]


@pytest.mark.asyncio
async def test_swarm_dissolve_still_clears_the_group_when_live_release_fails(monkeypatch):
    group = _MemoryGroup(
        monkeypatch,
        organization_id=ORG,
        organization_teams=[{"team_id": "org-expert-business"}],
        organization_plans=[{"plan_id": "plan-1"}],
    )
    calls = []

    class _Runtime:
        async def release_membership(self, **_kwargs):
            raise RuntimeError("owner runtime is gone")

    class _Pool:
        async def get_summary_team(self):
            return None

        async def dissolve_organization(self):
            calls.append("pool_dissolve")

    await bootstrap.dissolve_completed_swarm_organization(
        org_runtime=_Runtime(),
        task_pool=_Pool(),
        session_id=SESSION,
        organization_id=ORG,
        owner_team_id="org-expert-business",
    )

    assert calls == ["pool_dissolve"]
    assert "organization_id" not in group.state
    assert group.state["organization_plans"][0]["plan_id"] == "plan-1"


@pytest.mark.asyncio
async def test_owner_completion_updates_the_card_without_finish(monkeypatch):
    plan = _stale_plan()
    group = _MemoryGroup(
        monkeypatch,
        organization_id=ORG,
        organization_teams=[
            {"team_id": "org-expert-business", "role": "owner", "member_name": "business"}
        ],
        organization_plans=[plan],
    )
    calls = []
    posts = []
    released = []

    async def _publish(**kwargs):
        calls.append(kwargs)
        future = group_chat._results.get(bootstrap.result_key(SESSION, "business"))
        if future is not None and not future.done():
            future.set_result("final report")

    async def _round(*_args, **_kwargs):
        return "completed", []

    async def _wait(*_args, **_kwargs):
        return []

    async def _prime(**_kwargs):
        return None

    async def _quiet(**_kwargs):
        return None

    class _Pool:
        async def get_summary_team(self):
            return None

        async def dissolve_organization(self):
            released.append("pool_dissolve")

        async def release_membership(self):
            released.append("pool_release")

    class _Runtime:
        async def dissolve_organization(self, **_kwargs):
            raise AssertionError(
                "swarm completion must not call runtime dissolve that stops experts"
            )

        async def release_membership(self, **kwargs):
            released.append(kwargs)

    async def _backend(*_args, **_kwargs):
        return SimpleNamespace(org_task_manager=_Pool())

    async def _post(*_args, **kwargs):
        posts.append(kwargs)
        return SimpleNamespace(message=SimpleNamespace(message_id="msg-1"))

    async def _forbid_finish(*_args, **_kwargs):
        raise AssertionError("organization completion must not call finish")

    monkeypatch.setattr(bootstrap, "publish_organization_card", _publish)
    monkeypatch.setattr(bootstrap, "_round_state", _round)
    monkeypatch.setattr(bootstrap, "_wait_for_members", _wait)
    monkeypatch.setattr(bootstrap, "_owner_primes_root_task", _prime)
    monkeypatch.setattr(bootstrap, "_queue_owner_start_reminder", _quiet)
    monkeypatch.setattr(bootstrap, "pause_organization_instances", _quiet)
    monkeypatch.setattr(bootstrap, "_live_backend", _backend)
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.group_execution.GroupExecutions.finish",
        _forbid_finish,
    )
    result = await bootstrap._run_owner_proxy(
        backend=SimpleNamespace(member_name="business", append_group_message=_post),
        runtime=object(),
        org_runtime=_Runtime(),
        session_id=SESSION,
        plan=plan,
        organization_id=ORG,
        team_id="org-expert-business",
    )
    assert result.data["posted_to_group"] is True
    assert result.data["message_id"] == "msg-1"
    assert posts[0]["client_message_id"] == "expert-result-plan-1"
    assert posts[0]["attachments"] == []
    assert calls[-1]["status"] == "completed"
    assert calls[-1]["message_id"] == "msg-1"
    assert plan["status"] == "done"
    assert released[0]["organization_id"] == ORG
    assert released[1] == "pool_dissolve"
    assert "organization_id" not in group.state
    assert group.state["organization_teams"] == []
    assert group.state["organization_plans"] == [plan]


@pytest.mark.asyncio
async def test_next_plan_joins_only_after_the_finished_round_unregisters(monkeypatch):
    now = bootstrap._now_ms()
    older = {
        "plan_id": "plan-1",
        "members": ["business", "insight"],
        "owner_member": "business",
        "status": "running",
        "created_at": now,
        "organization_id": ORG,
        "body": "任务一",
    }
    newer = {
        "plan_id": "plan-2",
        "members": ["business", "insight"],
        "owner_member": "business",
        "status": "pending",
        "created_at": now + 1,
        "organization_id": ORG,
        "body": "任务二",
    }
    _MemoryGroup(
        monkeypatch,
        organization_id=ORG,
        organization_teams=[
            {"team_id": "org-expert-business", "role": "owner", "member_name": "business"}
        ],
        organization_plans=[older, newer],
    )
    bootstrap._plan_events.pop((SESSION, "plan-1"), None)
    bootstrap._plan_events.pop((SESSION, "plan-2"), None)
    order = []

    async def _publish(**_kwargs):
        future = group_chat._results.get(bootstrap.result_key(SESSION, "business"))
        if future is not None and not future.done():
            future.set_result("final report")

    async def _round(*_args, **_kwargs):
        return "completed", []

    async def _members(*_args, **_kwargs):
        return []

    async def _noop(**_kwargs):
        return None

    async def _pause(**_kwargs):
        order.append("pause")

    async def _release(**_kwargs):
        order.append("release")
        await asyncio.sleep(0)

    class _Pool:
        async def get_summary_team(self):
            return None

        async def dissolve_organization(self):
            order.append("pool_dissolve")

        async def release_membership(self):
            order.append("pool_release")

    class _Runtime:
        async def release_membership(self, **kwargs):
            await _release(**kwargs)

    async def _backend(*_args, **_kwargs):
        return SimpleNamespace(org_task_manager=_Pool())

    async def _post(*_args, **_kwargs):
        return SimpleNamespace(message=SimpleNamespace(message_id="msg-1"))

    async def _join(**kwargs):
        order.append("join")
        assert older["status"] == "done"
        assert kwargs["plan"]["plan_id"] == "plan-2"
        return "joined"

    monkeypatch.setattr(bootstrap, "publish_organization_card", _publish)
    monkeypatch.setattr(bootstrap, "_round_state", _round)
    monkeypatch.setattr(bootstrap, "_wait_for_members", _members)
    monkeypatch.setattr(bootstrap, "_owner_primes_root_task", _noop)
    monkeypatch.setattr(bootstrap, "_queue_owner_start_reminder", _noop)
    monkeypatch.setattr(bootstrap, "pause_organization_instances", _pause)
    monkeypatch.setattr(bootstrap, "_live_backend", _backend)
    monkeypatch.setattr(bootstrap, "run_organization_member", _join)

    async def _queued():
        await bootstrap.wait_for_earlier_organization_plans(SESSION, "business", newer)
        await bootstrap.run_organization_member(
            backend=SimpleNamespace(member_name="business"),
            session_id=SESSION,
            plan=newer,
        )

    waiter = asyncio.create_task(_queued())
    await asyncio.sleep(0)
    await bootstrap._run_owner_proxy(
        backend=SimpleNamespace(member_name="business", append_group_message=_post),
        runtime=object(),
        org_runtime=_Runtime(),
        session_id=SESSION,
        plan=older,
        organization_id=ORG,
        team_id="org-expert-business",
    )
    await waiter
    assert order.index("join") > order.index("pool_dissolve")
    assert order.index("pool_dissolve") > order.index("release")
    assert order.index("release") > order.index("pause")


@pytest.mark.asyncio
async def test_missing_run_team_fails_before_the_root_is_created(monkeypatch):
    plan = _stale_plan()
    _MemoryGroup(monkeypatch, organization_id=ORG, organization_plans=[plan])
    primed = []

    async def _publish(**_kwargs):
        return None

    async def _wait(*_args, **_kwargs):
        return ["insight"]

    async def _prime(**_kwargs):
        primed.append(True)

    class _Pool:
        pass

    async def _backend(*_args, **_kwargs):
        return SimpleNamespace(org_task_manager=_Pool())

    async def _post(*_args, **_kwargs):
        raise AssertionError("a round missing run_team must not post")

    monkeypatch.setattr(bootstrap, "publish_organization_card", _publish)
    monkeypatch.setattr(bootstrap, "_wait_for_members", _wait)
    monkeypatch.setattr(bootstrap, "_owner_primes_root_task", _prime)
    monkeypatch.setattr(bootstrap, "_live_backend", _backend)
    with pytest.raises(RuntimeError, match="did not call run_team: insight"):
        await bootstrap._run_owner_proxy(
            backend=SimpleNamespace(member_name="business", append_group_message=_post),
            runtime=object(),
            org_runtime=object(),
            session_id=SESSION,
            plan=plan,
            organization_id=ORG,
            team_id="org-expert-business",
        )
    assert primed == []
    assert plan["status"] == "failed"
    assert "insight" in plan["error"]


@pytest.mark.asyncio
async def test_queued_owner_launches_members_before_the_join_wait(monkeypatch):
    plan = _stale_plan()
    plan["status"] = "pending"
    _MemoryGroup(monkeypatch, organization_id=ORG, organization_plans=[plan])
    order = []

    async def _publish(**_kwargs):
        return None

    async def _ensure(**kwargs):
        order.append("ensure")
        assert kwargs["plan"]["members"] == ["business", "insight"]
        assert kwargs["organization_id"] == ORG

    async def _wait(*_args, **_kwargs):
        order.append("wait")
        return ["insight"]

    async def _prime(**_kwargs):
        raise AssertionError("missing members must not prime the root")

    class _Pool:
        pass

    async def _backend(*_args, **_kwargs):
        return SimpleNamespace(org_task_manager=_Pool())

    async def _post(*_args, **_kwargs):
        raise AssertionError("a round missing run_team must not post")

    monkeypatch.setattr(bootstrap, "publish_organization_card", _publish)
    monkeypatch.setattr(bootstrap, "_ensure_mentioned_member_instances", _ensure)
    monkeypatch.setattr(bootstrap, "_wait_for_members", _wait)
    monkeypatch.setattr(bootstrap, "_owner_primes_root_task", _prime)
    monkeypatch.setattr(bootstrap, "_live_backend", _backend)
    with pytest.raises(RuntimeError, match="did not call run_team: insight"):
        await bootstrap._run_owner_proxy(
            backend=SimpleNamespace(member_name="business", append_group_message=_post),
            runtime=object(),
            org_runtime=SimpleNamespace(_expert_team_launcher=object()),
            session_id=SESSION,
            plan=plan,
            organization_id=ORG,
            team_id="org-expert-business",
            ensure_members=True,
        )
    assert order == ["ensure", "wait"]


@pytest.mark.asyncio
async def test_queued_plan_ensures_a_member_that_skipped_run_team(monkeypatch):
    plan = _stale_plan()
    group = _MemoryGroup(monkeypatch, organization_id=ORG, organization_plans=[plan])
    launched = []
    synced = []

    async def _ensure(**kwargs):
        launched.append(kwargs["member"]["member_name"])
        return bootstrap.instance_team_id(SESSION, kwargs["member"]["member_name"])

    async def _sync(**kwargs):
        synced.append([item["member_name"] for item in kwargs["teams"]])

    async def _record(*_args, **_kwargs):
        return None

    async def _silence(*_args, **_kwargs):
        return None

    async def _block(*_args, **_kwargs):
        return None

    teams = []

    def _upsert(_session_id, _organization_id, team):
        teams.append(team)
        group.state["organization_teams"] = teams

    monkeypatch.setattr(bootstrap, "ensure_member_instance", _ensure)
    monkeypatch.setattr(bootstrap, "sync_organization_membership", _sync)
    monkeypatch.setattr(bootstrap, "_record_team_run", _record)
    monkeypatch.setattr(bootstrap, "_set_member_instance_silence", _silence)
    monkeypatch.setattr(bootstrap, "_block_template_expert_creation", _block)
    monkeypatch.setattr(group_service, "upsert_group_organization_team", _upsert)
    monkeypatch.setattr(
        group_service, "group_organization_teams", lambda _session_id, _organization_id=None: list(teams)
    )

    await bootstrap._ensure_mentioned_member_instances(
        runtime=object(),
        org_runtime=object(),
        launcher=object(),
        session_id=SESSION,
        plan=plan,
        organization_id=ORG,
        record_backend=SimpleNamespace(member_name="business"),
    )

    assert launched == ["business", "insight"]
    assert [item["role"] for item in teams] == ["owner", "member"]
    assert synced == [["business", "insight"]]


@pytest.mark.asyncio
async def test_queued_owner_join_ensures_members_after_the_older_plan(monkeypatch):
    plan = _stale_plan()
    plan["owner_member"] = "business"
    seen = []

    async def _wait(*_args, **_kwargs):
        return None

    async def _run(**kwargs):
        seen.append(kwargs["ensure_members"])
        return SimpleNamespace(success=True)

    monkeypatch.setattr(bootstrap, "wait_for_earlier_organization_plans", _wait)
    monkeypatch.setattr(
        bootstrap, "organization_plan_for_member", lambda *_args, **_kwargs: plan
    )
    monkeypatch.setattr(bootstrap, "run_organization_member", _run)

    await bootstrap._join_queued_organization_plan(
        backend=SimpleNamespace(member_name="business"),
        session_id=SESSION,
        member_name="business",
        plan_id=plan["plan_id"],
    )
    await bootstrap._join_queued_organization_plan(
        backend=SimpleNamespace(member_name="insight"),
        session_id=SESSION,
        member_name="insight",
        plan_id=plan["plan_id"],
    )
    assert seen == [True, False]


@pytest.mark.asyncio
async def test_swarm_owner_loses_template_team_creation(monkeypatch):
    removed = []

    class _Harness:
        def remove_tool(self, name):
            removed.append(name)

    class _Pool:
        async def get(self, _team_id):
            return SimpleNamespace(
                current_session_id=SESSION,
                agent=SimpleNamespace(harness=_Harness()),
            )

    await bootstrap._block_template_expert_creation(
        SimpleNamespace(pool=_Pool()), "org-expert-business", SESSION
    )
    assert removed == ["org_create_and_invite_expert_team"]


@pytest.mark.asyncio
async def test_owner_failure_marks_unfinished_card_rows_failed(monkeypatch):
    plan = _stale_plan()
    group = _MemoryGroup(
        monkeypatch,
        organization_id=ORG,
        organization_teams=[
            {"team_id": "org-expert-business", "role": "owner", "member_name": "business"}
        ],
        organization_plans=[plan],
    )
    calls = []
    released = []

    async def _publish(**kwargs):
        calls.append(kwargs)

    async def _round(*_args, **_kwargs):
        return "failed", []

    async def _wait(*_args, **_kwargs):
        return []

    async def _prime(**_kwargs):
        return None

    async def _quiet(**_kwargs):
        return None

    class _Pool:
        async def get_summary_team(self):
            return None

        async def dissolve_organization(self):
            released.append("pool_dissolve")

        async def release_membership(self):
            released.append("pool_release")

    class _Runtime:
        async def dissolve_organization(self, **_kwargs):
            raise AssertionError(
                "swarm failure must not call runtime dissolve that stops experts"
            )

        async def release_membership(self, **_kwargs):
            released.append(plan["status"])

    async def _backend(*_args, **_kwargs):
        return SimpleNamespace(org_task_manager=_Pool())

    posts = []

    async def _post(sender, content, **kwargs):
        posts.append((sender, content, kwargs["client_message_id"]))

    monkeypatch.setattr(bootstrap, "publish_organization_card", _publish)
    monkeypatch.setattr(bootstrap, "_round_state", _round)
    monkeypatch.setattr(bootstrap, "_wait_for_members", _wait)
    monkeypatch.setattr(bootstrap, "_owner_primes_root_task", _prime)
    monkeypatch.setattr(bootstrap, "_queue_owner_start_reminder", _quiet)
    monkeypatch.setattr(bootstrap, "pause_organization_instances", _quiet)
    monkeypatch.setattr(bootstrap, "_live_backend", _backend)
    with pytest.raises(RuntimeError, match="organization root task failed"):
        await bootstrap._run_owner_proxy(
            backend=SimpleNamespace(member_name="business", append_group_message=_post),
            runtime=object(),
            org_runtime=_Runtime(),
            session_id=SESSION,
            plan=plan,
            organization_id=ORG,
            team_id="org-expert-business",
        )
    assert calls[-1]["status"] == "failed"
    assert calls[-1]["fail_unfinished"] is True
    assert plan["status"] == "failed"
    assert plan.get("error") == "organization root task failed"
    # The Owner tells the group the organization failed instead of going silent.
    assert posts == [("business", "执行失败：organization root task failed", f"expert-error-{plan['plan_id']}")]
    assert released == ["running", "pool_dissolve"]
    assert "organization_id" not in group.state
    assert group.state["organization_teams"] == []


@pytest.mark.asyncio
async def test_failed_round_keeps_a_binding_that_already_moved(monkeypatch):
    plan = _stale_plan()
    group = _MemoryGroup(
        monkeypatch,
        organization_id="gorg-next",
        organization_teams=[
            {"team_id": "org-expert-next", "role": "owner", "member_name": "business"}
        ],
        organization_plans=[plan],
    )
    released = []

    async def _publish(**_kwargs):
        return None

    async def _round(*_args, **_kwargs):
        return "failed", []

    async def _wait(*_args, **_kwargs):
        return []

    async def _quiet(**_kwargs):
        return None

    class _Runtime:
        async def release_membership(self, **_kwargs):
            released.append("release")

    async def _backend(*_args, **_kwargs):
        return SimpleNamespace(
            org_task_manager=SimpleNamespace(organization_id="gorg-next")
        )

    async def _post(*_args, **_kwargs):
        raise AssertionError("a failed organization must not post")

    monkeypatch.setattr(bootstrap, "publish_organization_card", _publish)
    monkeypatch.setattr(bootstrap, "_round_state", _round)
    monkeypatch.setattr(bootstrap, "_wait_for_members", _wait)
    monkeypatch.setattr(bootstrap, "_owner_primes_root_task", _quiet)
    monkeypatch.setattr(bootstrap, "_queue_owner_start_reminder", _quiet)
    monkeypatch.setattr(bootstrap, "pause_organization_instances", _quiet)
    monkeypatch.setattr(bootstrap, "_live_backend", _backend)
    with pytest.raises(RuntimeError, match="organization root task failed"):
        await bootstrap._run_owner_proxy(
            backend=SimpleNamespace(member_name="business", append_group_message=_post),
            runtime=object(),
            org_runtime=_Runtime(),
            session_id=SESSION,
            plan=plan,
            organization_id=ORG,
            team_id="org-expert-business",
        )
    assert released == []
    assert group.state["organization_id"] == "gorg-next"
    assert group.state["organization_teams"][0]["team_id"] == "org-expert-next"


def test_followup_policy_lets_the_model_choose_proxy_or_instance():
    from jiuwenswarm.agents.swarm.group_execution import TASK_RULES

    assert "when one agent can do it" in TASK_RULES
    assert "loads the context from its earlier child task" in TASK_RULES
    assert "already in this team" in bootstrap._FOLLOWUP_PROMPT_SUFFIX


@pytest.mark.asyncio
async def test_saved_organization_instance_matches_the_stable_team(tmp_path):
    member = "insight"
    team_id = bootstrap.instance_team_id(SESSION, member)
    path = tmp_path / "team-runs" / f"organization-{member}.json"
    path.parent.mkdir()
    path.write_text(
        json.dumps(
            {
                "kind": "organization",
                "team_name": team_id,
                "session_id": SESSION,
                "member_name": member,
            }
        ),
        encoding="utf-8",
    )

    class _Conversation:
        history_path = tmp_path / "history.jsonl"

    async def _conversation():
        return _Conversation()

    backend = SimpleNamespace(group_conversation=_conversation)
    found = await bootstrap.saved_organization_instance(backend, member, SESSION)
    assert found["team_name"] == team_id
    assert await bootstrap.saved_organization_instance(backend, member, "other-session") is None


@pytest.mark.asyncio
async def test_run_team_resumes_the_organization_instance(monkeypatch):
    calls = []

    def _pending(*_args, **_kwargs):
        return None

    async def _saved(*_args, **_kwargs):
        return {"kind": "organization"}

    async def _follow(**kwargs):
        calls.append(kwargs)
        from openjiuwen.core.foundation.tool import ToolOutput

        return ToolOutput(success=True, data={"resumed_instance": True})

    async def _private(*_args, **_kwargs):
        raise AssertionError("follow-up must not open a private team")

    monkeypatch.setattr(bootstrap, "pending_organization_plan", _pending)
    monkeypatch.setattr(bootstrap, "saved_organization_instance", _saved)
    monkeypatch.setattr(bootstrap, "run_instance_followup", _follow)
    tool = group_chat.RunTeam(
        SimpleNamespace(
            member_name="insight",
            conversation_mode="group_chat",
            team_name="outer",
        ),
        SimpleNamespace(session_id=SESSION),
        {},
    )
    monkeypatch.setattr(tool, "_run", _private)
    result = await tool.invoke({"action": "continue", "run_id": "follow-1", "content": "举个例子"})
    assert result.data["resumed_instance"] is True
    assert calls[0]["task"] == "举个例子"
    assert calls[0]["session_id"] == SESSION


@pytest.mark.asyncio
async def test_run_team_without_an_organization_instance_stays_private(monkeypatch):
    calls = []

    def _pending(*_args, **_kwargs):
        return None

    async def _saved(*_args, **_kwargs):
        return None

    async def _follow(**_kwargs):
        raise AssertionError("a first private run must not resume an organization instance")

    async def _private(*_args, **_kwargs):
        calls.append(_args[-1] if _args else _kwargs.get("task"))
        from openjiuwen.core.foundation.tool import ToolOutput

        return ToolOutput(success=True, data={"private": True})

    monkeypatch.setattr(bootstrap, "pending_organization_plan", _pending)
    monkeypatch.setattr(bootstrap, "saved_organization_instance", _saved)
    monkeypatch.setattr(bootstrap, "run_instance_followup", _follow)
    monkeypatch.setattr(group_service, "read_group", lambda _group_id: None)
    tool = group_chat.RunTeam(
        SimpleNamespace(
            member_name="insight",
            conversation_mode="group_chat",
            team_name="outer",
        ),
        SimpleNamespace(session_id=SESSION),
        {},
    )
    monkeypatch.setattr(tool, "_run", _private)
    result = await tool.invoke({"run_id": "solo-1", "task": "单独做一份研究"})
    assert result.data["private"] is True
    assert calls == ["单独做一份研究"]


def _run_team(tmp_path, member_name="insight"):
    history = tmp_path / "history.jsonl"

    class _Conversation:
        history_path = history

    async def _conversation():
        return _Conversation()

    tool = group_chat.RunTeam(
        SimpleNamespace(
            member_name=member_name,
            conversation_mode="group_chat",
            team_name="outer",
            group_conversation=_conversation,
        ),
        SimpleNamespace(session_id=SESSION),
        {},
    )
    return tool, history


@pytest.mark.asyncio
async def test_a_finished_multi_mention_does_not_open_a_private_team(
    monkeypatch, tmp_path
):
    _MemoryGroup(
        monkeypatch,
        organization_plans=[
            {
                "plan_id": "plan-closed",
                "members": ["business", "insight"],
                "owner_member": "business",
                "status": "failed",
                "created_at": bootstrap._now_ms(),
                "organization_id": ORG,
                "body": "联合调研",
            }
        ],
    )

    async def _forbidden(*_args, **_kwargs):
        raise AssertionError("a finished multi-@ must not join, resume, or go private")

    monkeypatch.setattr(bootstrap, "run_organization_member", _forbidden)
    monkeypatch.setattr(bootstrap, "saved_organization_instance", _forbidden)
    monkeypatch.setattr(bootstrap, "run_instance_followup", _forbidden)
    tool, history = _run_team(tmp_path)
    monkeypatch.setattr(tool, "_run", _forbidden)
    history.write_text(
        json.dumps(
            {
                "client_message_id": "plan-closed",
                "sender": "user",
                "mentions": ["business", "insight"],
            }
        )
        + "\n",
        encoding="utf-8",
    )
    result = await tool.invoke({"run_id": "late", "task": "联合调研"})
    assert result.success is True
    assert result.data["posted_to_group"] is False
    assert result.data["plan_id"] == "plan-closed"
    assert result.data["status"] == "failed"
    assert "already ended" in result.data["content"]


@pytest.mark.asyncio
async def test_a_later_message_still_uses_the_private_team(monkeypatch, tmp_path):
    failed = {
        "plan_id": "plan-closed",
        "members": ["business", "insight"],
        "owner_member": "business",
        "status": "failed",
        "created_at": bootstrap._now_ms(),
        "organization_id": ORG,
    }
    calls = []

    async def _saved(*_args, **_kwargs):
        return None

    async def _private(*args, **_kwargs):
        calls.append(args[1])
        from openjiuwen.core.foundation.tool import ToolOutput

        return ToolOutput(success=True, data={"private": True})

    monkeypatch.setattr(bootstrap, "saved_organization_instance", _saved)
    monkeypatch.setattr(group_service, "group_organization_plans", lambda _group_id: [failed])
    monkeypatch.setattr(group_service, "read_group", lambda _group_id: None)
    tool, history = _run_team(tmp_path)
    monkeypatch.setattr(tool, "_run", _private)
    history.write_text(
        json.dumps(
            {
                "client_message_id": "solo-later",
                "sender": "user",
                "mentions": ["insight"],
            }
        )
        + "\n",
        encoding="utf-8",
    )
    result = await tool.invoke({"run_id": "solo-later", "task": "单独做一份研究"})
    assert result.data["private"] is True
    assert calls == ["单独做一份研究"]


@pytest.mark.asyncio
async def test_join_wait_holds_while_the_proxy_turn_is_active(monkeypatch):
    monkeypatch.setattr(bootstrap, "MEMBER_JOIN_TIMEOUT_SECONDS", 0.05)
    monkeypatch.setattr(bootstrap, "_JOIN_POLL_SECONDS", 0.01)
    state = {"active": True, "bound": False}

    async def _backend(*_args, **_kwargs):
        if state["bound"]:
            return SimpleNamespace(org_task_manager=SimpleNamespace(organization_id=ORG))
        return None

    async def _active(_session_id, _member_name):
        return state["active"]

    monkeypatch.setattr(bootstrap, "_live_backend", _backend)
    monkeypatch.setattr(bootstrap, "_proxy_turn_active", _active)

    async def _finish_turn():
        await asyncio.sleep(0.12)
        state["active"] = False

    started = time.monotonic()
    waiter = asyncio.create_task(_finish_turn())
    missing = await bootstrap._wait_for_members(
        SimpleNamespace(),
        session_id=SESSION,
        organization_id=ORG,
        members=["insight"],
    )
    await waiter
    assert missing == ["insight"]
    assert time.monotonic() - started >= 0.12

    state["active"] = True

    async def _bind():
        await asyncio.sleep(0.12)
        state["bound"] = True

    waiter = asyncio.create_task(_bind())
    missing = await bootstrap._wait_for_members(
        SimpleNamespace(),
        session_id=SESSION,
        organization_id=ORG,
        members=["insight"],
    )
    await waiter
    assert missing == []


@pytest.mark.asyncio
async def test_join_wait_fails_after_the_proxy_turn_ends(monkeypatch):
    monkeypatch.setattr(bootstrap, "MEMBER_JOIN_TIMEOUT_SECONDS", 0.05)
    monkeypatch.setattr(bootstrap, "_JOIN_POLL_SECONDS", 0.01)

    async def _backend(*_args, **_kwargs):
        return None

    async def _active(_session_id, _member_name):
        return False

    monkeypatch.setattr(bootstrap, "_live_backend", _backend)
    monkeypatch.setattr(bootstrap, "_proxy_turn_active", _active)
    started = time.monotonic()
    missing = await bootstrap._wait_for_members(
        SimpleNamespace(),
        session_id=SESSION,
        organization_id=ORG,
        members=["insight"],
    )
    elapsed = time.monotonic() - started
    assert missing == ["insight"]
    assert elapsed < 0.4


@pytest.mark.asyncio
async def test_result_wait_continues_until_the_round_finishes(monkeypatch):
    monkeypatch.setattr(bootstrap, "POLL_SECONDS", 0.01)
    state = {"round": "running"}

    async def _round_state(_pool, _plan_id):
        if state["round"] == "running":
            return "running", []
        return "completed", [SimpleNamespace(output="unused")]

    monkeypatch.setattr(bootstrap, "_round_state", _round_state)
    future = asyncio.get_running_loop().create_future()

    async def _finish():
        await asyncio.sleep(0.05)
        future.set_result("report")
        state["round"] = "completed"

    waiter = asyncio.create_task(_finish())
    result, files = await asyncio.wait_for(
        bootstrap._await_completed_result(future, object(), "plan-1"),
        timeout=1.0,
    )
    await waiter
    assert result == "report"
    assert files == []


@pytest.mark.asyncio
async def test_result_wait_retries_when_the_status_pool_is_busy(monkeypatch):
    from sqlalchemy.exc import TimeoutError as PoolTimeout

    monkeypatch.setattr(bootstrap, "POLL_SECONDS", 0.01)
    calls = {"n": 0}

    async def _round_state(_pool, _plan_id):
        calls["n"] += 1
        if calls["n"] == 1:
            raise PoolTimeout(
                "QueuePool limit of size 8 overflow 0 reached, connection timed out, timeout 10.00"
            )
        return "completed", []

    monkeypatch.setattr(bootstrap, "_round_state", _round_state)
    future = asyncio.get_running_loop().create_future()
    future.set_result("report")
    result, files = await asyncio.wait_for(
        bootstrap._await_completed_result(
            future, object(), "plan-1", session_id=SESSION
        ),
        timeout=1.0,
    )
    assert result == "report"
    assert files == []
    assert calls["n"] == 2


@pytest.mark.asyncio
async def test_result_wait_still_fails_on_a_real_status_error(monkeypatch):
    monkeypatch.setattr(bootstrap, "POLL_SECONDS", 0.01)

    async def _round_state(_pool, _plan_id):
        raise RuntimeError("organization root task failed")

    monkeypatch.setattr(bootstrap, "_round_state", _round_state)
    future = asyncio.get_running_loop().create_future()
    with pytest.raises(RuntimeError, match="organization root task failed"):
        await bootstrap._await_completed_result(future, object(), "plan-1")


def test_root_output_inlines_utf8_and_skips_a_binary_file(tmp_path):
    note = tmp_path / "note.md"
    note.write_text("正文", encoding="utf-8")
    deck = tmp_path / "1024-game-architecture-sharing.pptx"
    deck.write_bytes(b"PK\x03\x04\x14\x00\x00\x00\x00\x00\x00\x86" + b"\x00" * 16)
    text = bootstrap._root_output([
        SimpleNamespace(
            output_abstract="摘要",
            output_context=SimpleNamespace(result_uri=str(note)),
        ),
        SimpleNamespace(
            output_abstract="",
            output_context=SimpleNamespace(result_uri=str(deck)),
        ),
    ])
    assert text == "摘要\n\n正文"


@pytest.mark.asyncio
async def test_grace_fallback_posts_a_binary_result_file(monkeypatch, tmp_path):
    """A finished PPTX is attached after the grace window, not decoded as text."""
    from openjiuwen.agent_teams.paths import (
        organization_workspace_dir,
        reset_task_openjiuwen_home,
        set_task_openjiuwen_home,
    )

    monkeypatch.setattr(bootstrap, "POLL_SECONDS", 0.01)
    monkeypatch.setattr(bootstrap, "RESULT_GRACE_SECONDS", 0.05)
    token = set_task_openjiuwen_home(tmp_path)
    try:
        summary = organization_workspace_dir(ORG, SESSION) / "summary"
        summary.mkdir(parents=True)
        deck = summary / "1024-game-architecture-sharing.pptx"
        deck.write_bytes(b"PK\x03\x04\x14\x00\x00\x00\x00\x00\x00\x86" + b"\x00" * 16)

        async def _round_state(_pool, _plan_id):
            return "completed", [
                SimpleNamespace(
                    output_abstract="已交付 PPT",
                    output_context=SimpleNamespace(result_uri=str(deck)),
                )
            ]

        monkeypatch.setattr(bootstrap, "_round_state", _round_state)
        future = asyncio.get_running_loop().create_future()
        result, files = await asyncio.wait_for(
            bootstrap._await_completed_result(
                future,
                object(),
                "plan-1",
                session_id=SESSION,
                organization_id=ORG,
            ),
            timeout=1.0,
        )
    finally:
        reset_task_openjiuwen_home(token)

    assert result == "已交付 PPT"
    assert files == [{"name": deck.name, "path": str(deck.resolve())}]


def test_owner_skips_attachments_when_shared_workspace_is_unavailable(monkeypatch, tmp_path):
    from openjiuwen.agent_teams import paths

    def unavailable(session_id):
        raise ValueError("saved distributed organization configuration is unavailable")

    local = tmp_path / "final.md"
    local.write_text("local", encoding="utf-8")
    monkeypatch.setattr(paths, "get_agent_teams_home", lambda: tmp_path)
    monkeypatch.setattr(paths, "organization_shared_workspace_root", unavailable)
    assert bootstrap._owner_final_files([{"path": str(local)}], [], session_id=SESSION, organization_id=ORG) == []


@pytest.mark.asyncio
async def test_result_keeps_only_the_owner_final_files(monkeypatch, tmp_path):
    from openjiuwen.agent_teams.paths import (
        organization_workspace_dir,
        reset_task_openjiuwen_home,
        set_task_openjiuwen_home,
    )

    token = set_task_openjiuwen_home(tmp_path)
    try:
        owner_outputs = tmp_path / ".agent_teams" / "org-expert-business" / "outputs"
        owner_outputs.mkdir(parents=True)
        final = owner_outputs / "final.md"
        final.write_text("final", encoding="utf-8")
        (owner_outputs / "section_business.md").write_text("draft", encoding="utf-8")
        summary_dir = organization_workspace_dir(ORG, SESSION) / "summary"
        summary_dir.mkdir(parents=True)
        (summary_dir / "report.md").write_text("summary", encoding="utf-8")
        outside = tmp_path / "elsewhere.md"
        outside.write_text("x", encoding="utf-8")

        async def _round_state(_pool, _plan_id):
            root = SimpleNamespace(
                output_context=SimpleNamespace(
                    result_uri=f".organization/{ORG}/summary/report.md"
                ),
                output_abstract="",
            )
            return "completed", [root]

        monkeypatch.setattr(bootstrap, "_round_state", _round_state)
        future = asyncio.get_running_loop().create_future()
        future.set_result(
            {
                "result": "report",
                "attachments": [
                    {"name": "final.md", "path": str(final)},
                    {"name": "final.md", "path": str(final)},
                    {"name": "elsewhere.md", "path": str(outside)},
                    {"name": "missing.md", "path": str(owner_outputs / "missing.md")},
                ],
            }
        )
        result, files = await bootstrap._await_completed_result(
            future, object(), "plan-1", session_id=SESSION, organization_id=ORG
        )
    finally:
        reset_task_openjiuwen_home(token)

    assert result == "report"
    assert files == [
        {"name": "final.md", "path": str(final.resolve())},
        {"name": "report.md", "path": str((summary_dir / "report.md").resolve())},
    ]


@pytest.mark.asyncio
async def test_result_omits_a_copy_of_the_summary_file(monkeypatch, tmp_path):
    from openjiuwen.agent_teams.paths import (
        organization_workspace_dir,
        reset_task_openjiuwen_home,
        set_task_openjiuwen_home,
    )

    token = set_task_openjiuwen_home(tmp_path)
    try:
        owner_outputs = tmp_path / ".agent_teams" / "org-expert-business" / "outputs"
        owner_outputs.mkdir(parents=True)
        summary_dir = organization_workspace_dir(ORG, SESSION) / "summary"
        summary_dir.mkdir(parents=True)
        report = summary_dir / "knowledge-qa-assistant-feasibility-report.md"
        report.write_text("same report", encoding="utf-8")
        copied = owner_outputs / "knowledge-qa-assistant-feasibility-report.md"
        copied.write_bytes(report.read_bytes())
        other = owner_outputs / "notes.md"
        other.write_text("different", encoding="utf-8")

        async def _round_state(_pool, _plan_id):
            root = SimpleNamespace(
                output_context=SimpleNamespace(
                    result_uri=f".organization/{ORG}/summary/{report.name}"
                ),
                output_abstract="",
            )
            return "completed", [root]

        monkeypatch.setattr(bootstrap, "_round_state", _round_state)
        future = asyncio.get_running_loop().create_future()
        future.set_result(
            {
                "result": "report",
                "attachments": [
                    {"name": copied.name, "path": str(copied)},
                    {"name": other.name, "path": str(other)},
                ],
            }
        )
        result, files = await bootstrap._await_completed_result(
            future, object(), "plan-1", session_id=SESSION, organization_id=ORG
        )
    finally:
        reset_task_openjiuwen_home(token)

    assert result == "report"
    assert files == [
        {"name": copied.name, "path": str(copied.resolve())},
        {"name": other.name, "path": str(other.resolve())},
    ]


@pytest.mark.asyncio
async def test_fallback_root_output_skips_binary_deliverable(monkeypatch, tmp_path):
    from openjiuwen.agent_teams.paths import (
        organization_workspace_dir,
        reset_task_openjiuwen_home,
        set_task_openjiuwen_home,
    )

    monkeypatch.setattr(bootstrap, "POLL_SECONDS", 0.01)
    monkeypatch.setattr(bootstrap, "RESULT_GRACE_SECONDS", 0)
    token = set_task_openjiuwen_home(tmp_path)
    try:
        summary_dir = organization_workspace_dir(ORG, SESSION) / "summary"
        summary_dir.mkdir(parents=True)
        report = summary_dir / "report.md"
        report.write_text("architecture report", encoding="utf-8")
        deck = summary_dir / "deck.pptx"
        # A zip local file header: byte 11 (0x86) is not valid UTF-8.
        deck.write_bytes(b"PK\x03\x04\x14\x00\x06\x00\x08\x00\x00\x86\x00\x00")

        def _root(abstract: str, path) -> SimpleNamespace:
            return SimpleNamespace(
                output_abstract=abstract,
                output_context=SimpleNamespace(result_uri=str(path)),
            )

        async def _round_state(_pool, _plan_id):
            return "completed", [_root("text root", report), _root("deck root", deck)]

        monkeypatch.setattr(bootstrap, "_round_state", _round_state)
        # The Owner never submits, so the grace fallback reads root outputs.
        future = asyncio.get_running_loop().create_future()
        result, files = await asyncio.wait_for(
            bootstrap._await_completed_result(
                future, object(), "plan-1", session_id=SESSION, organization_id=ORG
            ),
            timeout=1.0,
        )
    finally:
        reset_task_openjiuwen_home(token)

    assert result == "text root\n\narchitecture report\n\ndeck root"
    assert files == [
        {"name": "report.md", "path": str(report.resolve())},
        {"name": "deck.pptx", "path": str(deck.resolve())},
    ]


@pytest.mark.asyncio
async def test_cancelled_owner_wait_marks_the_plan_failed(monkeypatch):
    plan = _stale_plan()
    plan["status"] = "running"
    _MemoryGroup(monkeypatch, organization_plans=[plan])

    async def _round(*_args, **_kwargs):
        return "running", []

    async def _empty(*_args, **_kwargs):
        return []

    async def _noop(*_args, **_kwargs):
        return None

    async def _backend(*_args, **_kwargs):
        return SimpleNamespace(org_task_manager=object())

    cards: list[dict] = []

    async def _card(**kwargs):
        cards.append(kwargs)

    monkeypatch.setattr(bootstrap, "publish_organization_card", _card)
    monkeypatch.setattr(bootstrap, "_round_state", _round)
    monkeypatch.setattr(bootstrap, "_wait_for_members", _empty)
    monkeypatch.setattr(bootstrap, "_owner_primes_root_task", _noop)
    monkeypatch.setattr(bootstrap, "_queue_owner_start_reminder", _noop)
    monkeypatch.setattr(bootstrap, "pause_organization_instances", _noop)
    monkeypatch.setattr(bootstrap, "dissolve_completed_swarm_organization", _noop)
    monkeypatch.setattr(bootstrap, "_live_backend", _backend)
    task = asyncio.create_task(
        bootstrap._run_owner_proxy(
            backend=SimpleNamespace(member_name="business"),
            runtime=object(),
            org_runtime=SimpleNamespace(),
            session_id=SESSION,
            plan=plan,
            organization_id=ORG,
            team_id="org-expert-business",
        )
    )
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert plan["status"] == "failed"
    assert plan["error"] == "organization wait ended before the round finished"
    assert cards[-1]["status"] == "failed"
    assert cards[-1]["fail_unfinished"] is True


@pytest.mark.asyncio
async def test_unbound_owner_marks_the_plan_failed(monkeypatch):
    plan = _stale_plan()
    plan["status"] = "pending"
    _MemoryGroup(monkeypatch, organization_plans=[plan])

    async def _backend(*_args, **_kwargs):
        return SimpleNamespace(org_task_manager=None)

    async def _card(**_kwargs):
        return None

    monkeypatch.setattr(bootstrap, "_live_backend", _backend)
    monkeypatch.setattr(bootstrap, "publish_organization_card", _card)
    with pytest.raises(RuntimeError, match="not bound"):
        await bootstrap._run_owner_proxy(
            backend=SimpleNamespace(member_name="business"),
            runtime=object(),
            org_runtime=object(),
            session_id=SESSION,
            plan=plan,
            organization_id=ORG,
            team_id="org-expert-business",
        )
    assert plan["status"] == "failed"
    assert "not bound" in plan["error"]


@pytest.mark.asyncio
async def test_queue_task_error_marks_the_plan_failed(monkeypatch):
    plan = _stale_plan()
    plan["status"] = "pending"
    _MemoryGroup(monkeypatch, organization_plans=[plan])

    async def _wait(*_args, **_kwargs):
        return None

    async def _run(**_kwargs):
        raise RuntimeError("queue broke")

    monkeypatch.setattr(bootstrap, "wait_for_earlier_organization_plans", _wait)
    monkeypatch.setattr(
        bootstrap, "organization_plan_for_member", lambda *_args, **_kwargs: plan
    )
    monkeypatch.setattr(bootstrap, "run_organization_member", _run)
    await bootstrap._join_queued_organization_plan(
        backend=SimpleNamespace(member_name="business"),
        session_id=SESSION,
        member_name="business",
        plan_id=plan["plan_id"],
    )
    assert plan["status"] == "failed"
    assert "queue broke" in plan["error"]
    assert bootstrap._plan_event(SESSION, plan["plan_id"]).is_set()
    bootstrap._plan_events.pop((SESSION, plan["plan_id"]), None)


@pytest.mark.asyncio
async def test_cancelled_queue_wait_fails_the_plan_and_unblocks_the_next(monkeypatch):
    older = _stale_plan()
    older["status"] = "pending"
    newer = {
        "plan_id": "plan-2",
        "members": ["business", "insight"],
        "owner_member": "business",
        "status": "pending",
        "created_at": 1,
        "body": "后一问",
    }
    _MemoryGroup(monkeypatch, organization_plans=[older, newer])
    bootstrap._accepted_plans.add(
        bootstrap._acceptance_key(SESSION, older["plan_id"], "business")
    )
    task = asyncio.create_task(
        bootstrap._owner_queue_entry(SESSION, older["plan_id"], "business")
    )
    await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert older["status"] == "failed"
    assert older["error"] == "queued organization wait ended before the round started"
    assert not bootstrap.organization_plan_accepted(
        SESSION, older["plan_id"], "business"
    )
    assert bootstrap._plan_event(SESSION, older["plan_id"]).is_set()
    assert bootstrap._blocking_earlier_plans(SESSION, newer) == []
    bootstrap._plan_events.pop((SESSION, older["plan_id"]), None)


@pytest.mark.asyncio
async def test_cancelled_queue_leaves_a_started_plan_to_its_owner(monkeypatch):
    plan = _stale_plan()
    plan["status"] = "running"
    _MemoryGroup(monkeypatch, organization_plans=[plan])
    hold = asyncio.Event()
    owner = asyncio.create_task(hold.wait())
    bootstrap._owner_runs[(SESSION, plan["plan_id"])] = owner
    task = asyncio.create_task(
        bootstrap._owner_queue_entry(SESSION, plan["plan_id"], "business")
    )
    await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert plan["status"] == "running"
    hold.set()
    await owner
    bootstrap._owner_runs.pop((SESSION, plan["plan_id"]), None)


@pytest.mark.asyncio
async def test_instance_followup_reuses_the_organization_session(monkeypatch):
    _MemoryGroup(monkeypatch)
    launched = []
    turns = []
    posts = []
    team_id = bootstrap.instance_team_id(SESSION, "insight")

    class _Builder:
        def __init__(self):
            self.names = []

        def remove_section(self, name):
            self.names = [item for item in self.names if item != name]

        def add_section(self, section):
            self.names.append(section.name)

    class _Harness:
        def __init__(self):
            self.tools = []
            self.removed = []
            self.system_prompt_builder = _Builder()

        def add_tool(self, tool):
            self.tools.append(tool.key)

        def remove_tool(self, name):
            self.removed.append(name)

    harness = _Harness()
    agent = SimpleNamespace(harness=harness)

    class _Pool:
        async def get(self, _team_id):
            return SimpleNamespace(agent=agent)

    class _Runtime:
        def __init__(self):
            self.pool = _Pool()

        async def run_organization_turn(self, **kwargs):
            turns.append(kwargs)
            key = bootstrap._digest(
                "group-instance-followup", SESSION, "insight", "follow-1"
            )
            group_chat._results[key].set_result("沿用上一轮子任务")
            return True

    async def _ensure(**kwargs):
        launched.append(kwargs)
        return team_id

    async def _post(*args, **kwargs):
        posts.append((args, kwargs))
        return SimpleNamespace(message=SimpleNamespace(message_id="msg-follow"))

    monkeypatch.setattr(bootstrap, "ensure_member_instance", _ensure)
    monkeypatch.setattr(bootstrap, "_organization_runtime", lambda: (_Runtime(), object(), object()))
    output = await bootstrap.run_instance_followup(
        backend=SimpleNamespace(member_name="insight", append_group_message=_post),
        session_id=SESSION,
        run_id="follow-1",
        task="举个出域例子",
    )
    worker = bootstrap._followup_runs[(SESSION, "insight")]
    await worker

    assert output.data["resumed_instance"] is True
    assert output.data["instance_team_id"] == team_id
    assert launched[0]["enable_organization"] is False
    assert launched[0]["session_id"] == SESSION
    assert "already in this team" in launched[0]["leader_prompt_suffix"]
    assert turns[0]["team_name"] == team_id
    assert turns[0]["session_id"] == SESSION
    assert "举个出域例子" in turns[0]["inputs"]["query"]
    assert "existing conversation" in turns[0]["inputs"]["query"]
    assert posts[0][0][1] == "沿用上一轮子任务"
    assert harness.removed == ["complete_team_run"]


@pytest.mark.asyncio
async def test_followup_after_an_organization_opens_a_team_card(monkeypatch):
    _MemoryGroup(monkeypatch)
    team_id = bootstrap.instance_team_id(SESSION, "insight")
    seen = []

    class _Store:
        def __init__(self, session_id):
            self.session_id = session_id

        async def create(self, members, task, token, *, defer_card=False):
            seen.append(("create", members, task, defer_card))
            return [{
                "execution_id": "exec-follow",
                "status": "queued",
                "presentation": "message",
                "member_name": members[0],
            }]

        async def update(self, execution_id, **changes):
            seen.append(("update", execution_id, changes))
            return {
                "execution_id": execution_id,
                "status": changes.get("status", "running"),
                "presentation": "message",
                "member_name": "insight",
                **changes,
            }

        async def begin_task(self, execution_id, member_name):
            seen.append(("begin", execution_id, member_name))
            return {
                "execution_id": execution_id,
                "status": "running",
                "presentation": "card",
                "member_name": member_name,
            }

        async def task_event(self, execution_id, payload):
            seen.append(("task", execution_id, payload["event"]["member_id"]))

        async def finish(self, execution_id, backend, result, attachments):
            seen.append(("finish", execution_id, result, attachments))
            return {"execution_id": execution_id, "status": "completed"}

        def get(self, execution_id):
            return {"execution_id": execution_id, "status": "running"}

    class _Runtime:
        def __init__(self):
            self.pool = SimpleNamespace(get=self._get)

        async def _get(self, _team_id):
            return None

        async def run_organization_turn(self, **kwargs):
            await kwargs["on_payload"]({
                "event_type": "team.task",
                "event": {
                    "task_id": "child-1",
                    "status": "in_progress",
                    "title": "检索质量",
                    "member_id": "trend_analyst",
                },
            })
            key = bootstrap._digest(
                "group-instance-followup", SESSION, "insight", "follow-card"
            )
            group_chat._results[key].set_result({
                "result": "团队结论",
                "attachments": [],
            })
            return True

    async def _ensure(**_kwargs):
        return team_id

    async def _post(*_args, **_kwargs):
        raise AssertionError("the card finish publishes the group result")

    monkeypatch.setattr(group_execution, "GroupExecutions", _Store)
    monkeypatch.setattr(bootstrap, "ensure_member_instance", _ensure)
    monkeypatch.setattr(bootstrap, "_organization_runtime", lambda: (_Runtime(), object(), object()))
    output = await bootstrap.run_instance_followup(
        backend=SimpleNamespace(member_name="insight", append_group_message=_post),
        session_id=SESSION,
        run_id="follow-card",
        task="交给专家团评估检索质量",
    )
    await bootstrap._followup_runs[(SESSION, "insight")]

    assert output.data["resumed_instance"] is True
    assert seen[0][0] == "create"
    assert seen[0][3] is True
    assert ("update", "exec-follow", {
        "execution_kind": "team",
        "team_id": team_id,
        "background": True,
    }) in seen
    assert ("begin", "exec-follow", "insight") in seen
    assert ("task", "exec-follow", "trend_analyst") in seen
    assert ("finish", "exec-follow", "团队结论", []) in seen


@pytest.mark.asyncio
async def test_followup_card_copies_child_tasks_from_the_team_monitor(monkeypatch):
    _MemoryGroup(monkeypatch)
    team_id = bootstrap.instance_team_id(SESSION, "insight")
    seen = []

    class _Store:
        def __init__(self, session_id):
            self.session_id = session_id

        async def create(self, members, task, token, *, defer_card=False):
            return [{
                "execution_id": "exec-monitor",
                "status": "queued",
                "presentation": "message",
                "member_name": members[0],
            }]

        async def update(self, execution_id, **changes):
            return {"execution_id": execution_id, "status": "running", "member_name": "insight", **changes}

        async def begin_task(self, execution_id, member_name):
            return {"execution_id": execution_id, "status": "running", "presentation": "card", "member_name": member_name}

        async def task_event(self, execution_id, payload):
            seen.append((execution_id, payload["event"]["member_id"], payload["event"]["task_id"]))

        async def finish(self, execution_id, backend, result, attachments):
            seen.append(("finish", execution_id, result))
            return {"execution_id": execution_id, "status": "completed"}

        def get(self, execution_id):
            return {"execution_id": execution_id, "status": "running"}

    class _Monitor:
        def __init__(self):
            self.stopped = False

        async def events(self):
            yield {
                "event_type": "team.member",
                "event": {"member_id": "trend_analyst", "type": "team.member.status_changed"},
            }
            yield {
                "event_type": "team.task",
                "event": {
                    "task_id": "child-1",
                    "status": "in_progress",
                    "title": "检索质量从哪来",
                    "member_id": "trend_analyst",
                },
            }
            while not self.stopped:
                await asyncio.sleep(0.01)

        async def stop(self):
            self.stopped = True

    class _Runtime:
        def __init__(self):
            self.pool = SimpleNamespace(get=self._get)

        async def _get(self, _team_id):
            return None

        async def run_organization_turn(self, **kwargs):
            await kwargs["on_activated"]()
            await asyncio.sleep(0.05)
            key = bootstrap._digest(
                "group-instance-followup", SESSION, "insight", "follow-monitor"
            )
            group_chat._results[key].set_result({"result": "团队结论", "attachments": []})
            return True

    async def _ensure(**_kwargs):
        return team_id

    async def _post(*_args, **_kwargs):
        raise AssertionError("the card finish publishes the group result")

    async def _start(session_id, execution_id, watched_team_id):
        assert session_id == SESSION
        assert execution_id == "exec-monitor"
        assert watched_team_id == team_id
        monitor = _Monitor()

        async def _watch():
            async for event in monitor.events():
                await bootstrap._record_followup_task(session_id, execution_id, event)

        return monitor, asyncio.create_task(_watch())

    monkeypatch.setattr(group_execution, "GroupExecutions", _Store)
    monkeypatch.setattr(bootstrap, "ensure_member_instance", _ensure)
    monkeypatch.setattr(bootstrap, "_organization_runtime", lambda: (_Runtime(), object(), object()))
    monkeypatch.setattr(bootstrap, "_start_followup_task_monitor", _start)
    output = await bootstrap.run_instance_followup(
        backend=SimpleNamespace(member_name="insight", append_group_message=_post),
        session_id=SESSION,
        run_id="follow-monitor",
        task="请团里分工评估检索质量",
    )
    await bootstrap._followup_runs[(SESSION, "insight")]

    assert output.data["resumed_instance"] is True
    assert ("exec-monitor", "trend_analyst", "child-1") in seen
    assert seen[-1] == ("finish", "exec-monitor", "团队结论")


def test_only_the_owner_can_reply_during_a_multi_mention(monkeypatch):
    now = bootstrap._now_ms()
    plan = {
        "plan_id": "round-2",
        "status": "running",
        "members": ["business", "insight"],
        "owner_member": "business",
        "created_at": now,
    }
    monkeypatch.setattr(group_service, "group_organization_plans", lambda _sid: [plan])
    monkeypatch.setattr(group_service, "update_group_organization_plan", lambda *_a, **_k: None)
    monkeypatch.setattr(
        group_service,
        "group_organization_teams",
        lambda _sid: [
            {"team_id": "org-expert-business", "role": "owner", "member_name": "business"},
            {"team_id": "org-expert-insight", "role": "member", "member_name": "insight"},
        ],
    )
    assert bootstrap.group_reply_block_reason(SESSION, "insight")
    assert bootstrap.group_reply_block_reason(SESSION, "business") is None
    assert bootstrap.group_reply_block_reason(
        SESSION, "team-leader", team_id="org-expert-insight"
    )
    assert (
        bootstrap.group_reply_block_reason(
            SESSION, "team-leader", team_id="org-expert-business"
        )
        is None
    )
    plan["status"] = "done"
    assert bootstrap.group_reply_block_reason(SESSION, "insight") is None


@pytest.mark.asyncio
async def test_member_instance_loses_group_reply_tools(monkeypatch):
    removed = []
    sections = []

    class _Builder:
        def remove_section(self, name):
            sections.append(("remove", name))

        def add_section(self, section):
            sections.append(("add", section.name))

    class _Harness:
        system_prompt_builder = _Builder()

        def remove_tool(self, name):
            removed.append(name)

    class _Pool:
        async def get(self, _team_id):
            return SimpleNamespace(
                current_session_id=SESSION, agent=SimpleNamespace(harness=_Harness())
            )

    runtime = SimpleNamespace(pool=_Pool())
    await bootstrap._set_member_instance_silence(
        runtime, "org-expert-insight", SESSION, silent=True
    )
    assert removed == ["group_send_message", "send_file"]
    assert ("add", "swarm_org_member_silence") in sections

    removed.clear()
    await bootstrap._set_member_instance_silence(
        runtime, "org-expert-insight", SESSION, silent=False
    )
    assert removed == []
    assert ("remove", "swarm_org_member_silence") in sections


@pytest.mark.asyncio
async def test_organization_record_uses_a_short_name_and_reads_back(tmp_path):
    from openjiuwen.agent_teams.paths import reset_task_openjiuwen_home, set_task_openjiuwen_home

    member = "member-97f673a6-1234-5678-9abc-def012345678"
    team_id = bootstrap.instance_team_id(SESSION, member)
    home = set_task_openjiuwen_home(tmp_path / "core")
    try:
        async def _conversation():
            return SimpleNamespace(history_path=tmp_path / "history" / "history.jsonl")

        backend = SimpleNamespace(team_name="outer-team", group_conversation=_conversation)
        await bootstrap._record_team_run(
            backend, member_name=member, team_id=team_id, session_id=SESSION, organization_id="org-1",
        )
        files = list(group_chat.group_runs_dir("outer-team").glob("*.json"))
        assert [item.name.startswith("org-") and len(item.name) == 21 for item in files] == [True]
        saved = await bootstrap.saved_organization_instance(backend, member, SESSION)
        assert saved["organization_id"] == "org-1"
    finally:
        reset_task_openjiuwen_home(home)


@pytest.mark.asyncio
@pytest.mark.parametrize("attempted", [False, True])
async def test_question_keeps_org_turn_until_answered(monkeypatch, attempted):
    from jiuwenswarm.agents.swarm import group_execution as policy
    from jiuwenswarm.server.runtime import group_questions
    _record_group_organization_plan = _accept_organization_plan

    group = _MemoryGroup(monkeypatch)
    store = _install_card_store(monkeypatch)
    monkeypatch.setattr(policy, "read_group", lambda _: group.state)
    monkeypatch.setattr(policy, "GroupExecutions", lambda _: SimpleNamespace(active=lambda _: None))
    waiting = {"business"}
    monkeypatch.setattr(group_questions, "GroupQuestions", lambda _: SimpleNamespace(
        pending=lambda name: ["question"] if name in waiting else [],
    ))
    await _record_group_organization_plan(
        SESSION, {"mentions": ["business", "insight"], "body": "Task", "client_message_id": "question"},
    )
    for name in ["business", "insight"]:
        bootstrap.note_organization_turn_started(SESSION, name, "question")
    if attempted:
        bootstrap.note_organization_run_attempt(SESSION, "business", "question")
    rail = policy.GroupTaskPolicyRail(SimpleNamespace(session_id=SESSION, member_name="business"))
    await rail.after_invoke(SimpleNamespace())
    await bootstrap.finish_organization_member_turn(SESSION, "insight")
    assert bootstrap._plan_record(SESSION, "question")["status"] == "pending"
    assert bootstrap._plan_has_open_turn(SESSION, "question")
    assert bootstrap.peek_member_turn(SESSION, "business") == "question"
    waiting.clear()
    await rail.after_invoke(SimpleNamespace())
    assert bootstrap._plan_record(SESSION, "question")["status"] == "failed"
    assert store.calls[-1][1]["status"] == "failed"
    assert not bootstrap._plan_has_run_attempt(SESSION, "question")


@pytest.mark.asyncio
@pytest.mark.parametrize("members", [("business", "insight"), ("insight", "business")])
async def test_failed_attempts_close_after_last_turn_without_stranded_bindings(monkeypatch, members):
    _record_group_organization_plan = _accept_organization_plan

    _MemoryGroup(monkeypatch)
    store = _install_card_store(monkeypatch)
    await _record_group_organization_plan(
        SESSION, {"mentions": list(members), "body": "Task", "client_message_id": "failed"},
    )
    for name in members:
        bootstrap.note_organization_turn_started(SESSION, name, "failed")
        bootstrap.note_organization_run_attempt(SESSION, name, "failed")
        bootstrap.claim_organization_plan(SESSION, "failed", name)
        bootstrap.release_organization_plan_claim(SESSION, "failed", name)
    await bootstrap.finish_organization_member_turn(SESSION, members[0])
    assert bootstrap._plan_record(SESSION, "failed")["status"] == "pending"
    assert bootstrap.peek_member_turn(SESSION, members[0]) is None
    await bootstrap.finish_organization_member_turn(SESSION, members[1])
    assert bootstrap._plan_record(SESSION, "failed")["status"] == "failed"
    assert store.calls[-1][1]["status"] == "failed"
    assert not bootstrap._plan_has_run_attempt(SESSION, "failed")
    assert bootstrap.peek_member_turn(SESSION, members[1]) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("protection", [None, "accepted", "open", "queued"])
async def test_cancel_during_initial_card_publish_cleans_only_unstarted_plan(monkeypatch, tmp_path, protection):
    from jiuwenswarm.server.runtime.agent_adapter import team_helpers

    _MemoryGroup(monkeypatch)
    monkeypatch.setattr(group_execution, "group_path", lambda _: tmp_path / "group.json")
    store = group_execution.GroupExecutions(SESSION)
    records = {}
    monkeypatch.setattr(store, "read", lambda: dict(records))
    monkeypatch.setattr(store, "save", lambda value: records.update(value))
    monkeypatch.setattr(group_execution, "GroupExecutions", lambda _: store)
    publishing = asyncio.Event()
    events = []

    async def publish(snapshot, event):
        if event == "created":
            publishing.set()
            await asyncio.Event().wait()
        events.append((snapshot, event))

    monkeypatch.setattr(store, "publish", publish)
    recorded = None

    async def record():
        nonlocal recorded
        recorded = await _accept_organization_plan(
            SESSION, {"mentions": ["business", "insight"], "body": "Task", "client_message_id": "cancel"},
        )

    task = asyncio.create_task(record())
    queued = None
    try:
        await asyncio.wait_for(publishing.wait(), 5)
        if protection == "accepted":
            bootstrap.claim_organization_plan(SESSION, "cancel", "business")
        elif protection == "open":
            bootstrap.note_organization_turn_started(SESSION, "business", "cancel")
        elif protection == "queued":
            queued = asyncio.create_task(asyncio.Event().wait())
            bootstrap._queued_plans[(SESSION, "cancel", "business")] = queued
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await asyncio.gather(*list(team_helpers._organization_close_tasks))
        assert recorded is None
        card = records[bootstrap.organization_execution_id(SESSION, "cancel")]
        if protection is None:
            assert bootstrap._plan_record(SESSION, "cancel")["status"] == "failed"
            assert card["status"] == "failed" and card["organization_stage"] is None
            assert events[-1][0]["status"] == "failed"
            assert all(bootstrap.peek_member_turn(SESSION, name) is None for name in ["business", "insight"])
        else:
            assert bootstrap._plan_record(SESSION, "cancel")["status"] == "pending"
            assert card["status"] == "running"
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        if queued is not None:
            queued.cancel()
            await asyncio.gather(queued, return_exceptions=True)
            bootstrap._queued_plans.pop((SESSION, "cancel", "business"), None)
