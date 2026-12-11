# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Product policy publication through the native MoA skill loader."""

import asyncio
from dataclasses import replace
import json
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from openjiuwen.core.foundation.llm import Model, ModelClientConfig, ModelRequestConfig
from openjiuwen.core.foundation.llm.schema.message import AssistantMessage
from openjiuwen.core.foundation.llm.schema.message_chunk import AssistantMessageChunk
from openjiuwen.core.foundation.llm.schema.tool_call import ToolCall
from openjiuwen.core.foundation.llm.system_one import JevSystemOneClient
from openjiuwen.core.session.agent import Session
from openjiuwen.core.single_agent.rail.base import RunKind
from openjiuwen.core.sys_operation import SysOperation, SysOperationCard
from openjiuwen.harness import Workspace, create_deep_agent
from openjiuwen.harness.moa import JevConfig, MoAConfig, VerifierConfig, skillopt
from openjiuwen.harness.moa.builtin_skills import get_builtin_skill_dir
from openjiuwen.harness.moa.skillopt import PolicyEdit, apply_policy_edit
from openjiuwen.harness.schema.interaction import SendInputRequest

from jiuwenswarm.server.runtime import moa_policy_evolution as evolution
from jiuwenswarm.server.runtime.moa_policy import SKILL_NAME, ConsultationPolicyStore, PolicyBaselineRail


@pytest.fixture
def policy(tmp_path):
    store = ConsultationPolicyStore(tmp_path / "moa")
    store.initialize()
    return store


@pytest.fixture
def edits():
    return PolicyEdit("early_direction", "check_then_consult")


def _model():
    return Model(
        model_client_config=ModelClientConfig(
            client_provider="OpenAI", api_key="fake", api_base="http://localhost:1",
        ),
        model_config=ModelRequestConfig(model="test", max_tokens=1024),
    )


def _tool_call(name, args):
    return AssistantMessage(tool_calls=[
        ToolCall(id=uuid4().hex, type="function", name=name, arguments=json.dumps(args)),
    ])


@pytest.mark.parametrize("smart", [False, True])
def test_policy_capture_only_runs_on_the_root_agent(policy, smart):
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter

    capture = evolution.PolicyCaptureRail(evolution.PolicyTaskOwner(policy, _model()))
    shared_rail = SimpleNamespace()
    child_rails = JiuWenSwarmDeepAdapter()._general_purpose_rails([shared_rail, capture], smart=smart)

    assert capture not in child_rails
    assert shared_rail in child_rails


@pytest.mark.asyncio
@pytest.mark.parametrize("interaction", [False, True])
async def test_completed_task_updates_skill_in_same_running_agent(policy, edits, tmp_path, monkeypatch, interaction):
    model = _model()
    entered = asyncio.Event()
    release = asyncio.Event()
    tool_calls = []
    rewrites = 0
    optimization_requests = 0
    optimize = skillopt.optimize_consultation_skill

    async def rewriter(base, events, used_model):
        nonlocal rewrites
        assert used_model is model
        rewrites += 1
        if rewrites != 1:
            return None
        assert any(json.loads(item)["type"] == "tool_result" for item in events)
        assert "private@example.com" not in str(events)
        entered.set()
        await release.wait()
        return await optimize(base, events, used_model)

    monkeypatch.setattr(skillopt, "optimize_consultation_skill", rewriter)

    async def complete(messages, **kwargs):
        nonlocal optimization_requests
        rendered = str(messages)
        if "Choose at most one consultation timing change" in rendered:
            optimization_requests += 1
            if any(message.role == "tool" for message in messages):
                return AssistantMessage(content=json.dumps({"rule": edits.rule, "action": edits.action}))
            return _tool_call("read_task_trajectory", {"offset": 0})
        if "tool" in rendered and "When to Consult" in rendered and (
            not tool_calls or tool_calls[-1] is None
        ):
            if tool_calls:
                tool_calls[-1] = rendered
                return AssistantMessage(content="Done")
        tool_calls.append(None)
        return _tool_call("skill_tool", {"skill_name": SKILL_NAME})

    async def stream_reply(messages, **kwargs):
        answer = await complete(messages)
        yield AssistantMessageChunk(content=answer.content, tool_calls=answer.tool_calls)

    model.invoke = AsyncMock(side_effect=complete)
    model.stream = stream_reply
    client = JevSystemOneClient(api_base="http://localhost:1", api_key="fake", model_name="jev")
    monkeypatch.delenv("JIUWENSWARM_MOA_ISOLATED", raising=False)
    marker = policy.root / ".host-execution"
    legacy_candidate = policy.root / "candidate.json"
    if interaction:
        marker.write_text("previous deployment", encoding="utf-8")
        legacy_candidate.write_text("previous candidate", encoding="utf-8")
        monkeypatch.setenv("JIUWENSWARM_MOA_ISOLATED", "0")
    owner = evolution.PolicyTaskOwner(policy, model)
    rail = evolution.PolicyCaptureRail(owner)
    agent = create_deep_agent(
        model=model, rails=[PolicyBaselineRail(policy.directory), rail],
        moa=MoAConfig(
            mode="jev_routed", jev=JevConfig(client=client, interval=10),
            reference_models=(SimpleNamespace(invoke=AsyncMock()),),
            consultation_skill_dir=str(policy.directory),
        ),
        workspace=Workspace(root_path=tmp_path / "workspace"),
        sys_operation=SysOperation(SysOperationCard(id=uuid4().hex)),
        auto_create_workspace=False, enable_task_loop=interaction, enable_read_image_multimodal=False,
        enable_model_anomaly_detection_rail=False, enable_tool_resilience_rail=False,
    )
    agent._moa_scope_owner = owner
    session = Session(session_id=uuid4().hex, card=agent.card)
    old = policy.read()

    async def execute(query, current_session):
        if not interaction:
            result = await agent.invoke({"query": query, "run": {"kind": "normal"}}, session=current_session)
            assert result["output"] == "Done"
            return
        stream = await agent.attach_output()
        assert stream is not None
        await agent.send_input(SendInputRequest(request_id=uuid4().hex, inputs={"query": query}))
        async for _ in stream:
            pass

    try:
        if interaction:
            await session.pre_run(inputs={})
            session.update_state({"skill_use": {"schema_version": 1, "baseline_skills": [{
                "name": SKILL_NAME, "description": "Previous built-in description",
                "directory": str(get_builtin_skill_dir(SKILL_NAME)),
            }]}})
            await agent.start(session=session)
        async with asyncio.timeout(10):
            await execute("Read the skill for private@example.com", session)
            await entered.wait()
            assert policy.read() == old
            release.set()
            while policy.read() == old or evolution._workers:
                await asyncio.sleep(0.01)
            assert "moa-timing:early_direction" not in tool_calls[0]
            assert optimization_requests == 2
            if interaction:
                assert marker.read_text(encoding="utf-8") == "previous deployment"
                assert legacy_candidate.read_text(encoding="utf-8") == "previous candidate"
            await execute("Read the skill again", session)
            assert "moa-timing:early_direction" in tool_calls[-1]
            if not interaction:
                new_session = Session(session_id=uuid4().hex, card=agent.card)
                await execute("Read in a new session", new_session)
                assert "moa-timing:early_direction" in tool_calls[-1]
            await evolution.stop_policy_workers()
    finally:
        release.set()
        await session.close_stream()
        for installed_rail in reversed(agent.find_rails_by_type((object,))):
            await agent.unregister_rail(installed_rail)
        agent.ability_manager.teardown_tools()
        await agent.stop()
        await client.aclose()


def test_publication_rolls_back_and_rejects_stale_candidate(policy, edits):
    revision, original = policy.snapshot()
    candidate = apply_policy_edit(original, edits)
    same_deployment = ConsultationPolicyStore(policy.root)
    assert policy.publish(revision, edits)
    assert same_deployment.initialize() == policy.directory
    assert same_deployment.read() == candidate
    assert same_deployment.rollback()
    assert policy.read() == original
    assert same_deployment.snapshot()[0] == revision + 2
    assert not same_deployment.publish(revision, edits)
    with pytest.raises(ValueError, match="Unknown consultation"):
        same_deployment.publish(revision + 2, PolicyEdit(edits.rule, "arbitrary text"))


def test_scope_accumulates_interruption_and_skips_non_user_work(policy, monkeypatch):
    publish = Mock()
    monkeypatch.setattr(evolution, "_enqueue", publish)
    owner = evolution.PolicyTaskOwner(policy, _model())

    def drive(binding, result, kind=RunKind.NORMAL):
        tokens = owner.activate(binding.identity)
        try:
            if owner.start_capture(kind):
                owner.record(binding.identity, "user", {"parts": [binding.origin]})
            owner.finish_work(binding.identity, result=result, succeeded=result["result_type"] != "error")
        finally:
            owner.reset(tokens)

    drive(owner.begin_work("user"), {"result_type": "interrupt"})
    publish.assert_not_called()
    drive(owner.begin_work("user", interaction_response=True), {"result_type": "answer"})
    publish.assert_called_once()
    captured = [json.loads(item)["parts"][0] for item in publish.call_args.args[-1]]
    assert captured == ["user_request", "interaction_response"]
    drive(owner.begin_work("cron"), {"result_type": "answer"}, RunKind.CRON)
    drive(owner.begin_work("automatic"), {"result_type": "answer"}, None)
    drive(owner.begin_work("failed"), {"result_type": "error"})
    assert publish.call_count == 1


def test_migrates_only_previously_managed_skill_baseline(policy):
    old = get_builtin_skill_dir(SKILL_NAME)
    unrelated = Path("/another-library") / SKILL_NAME
    state = {"schema_version": 1, "baseline_skills": [
        {"name": SKILL_NAME, "directory": str(old), "description": "Original"},
        {"name": SKILL_NAME, "directory": str(unrelated)},
    ]}
    session = SimpleNamespace(get_state=lambda key: state, update_state=Mock())
    rail = PolicyBaselineRail(policy.directory)
    rail._migrate_skill_baseline(session)
    updated = session.update_state.call_args.args[0]["skill_use"]["baseline_skills"]
    assert updated == [{**state["baseline_skills"][0], "directory": str(policy.directory)}, state["baseline_skills"][1]]
    state["baseline_skills"] = [state["baseline_skills"][1]]
    session.update_state.reset_mock()
    rail._migrate_skill_baseline(session)
    session.update_state.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("legacy_version", [False, True], ids=["builtin", "versioned"])
async def test_fallback_reads_published_skill_without_starting_references_or_optimization(
    policy, edits, tmp_path, monkeypatch, legacy_version,
):
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter

    old = get_builtin_skill_dir(SKILL_NAME)
    if legacy_version:
        legacy_root = tmp_path / "legacy" / SKILL_NAME
        monkeypatch.setattr("jiuwenswarm.server.runtime.moa_policy.legacy_policy_root", lambda: legacy_root)
        old = legacy_root / "v1" / SKILL_NAME

    assert policy.publish(1, edits)
    optimization = Mock()
    monkeypatch.setattr(evolution, "_enqueue", optimization)
    owner = Mock()
    monkeypatch.setattr(evolution, "PolicyTaskOwner", owner)
    model = _model()
    on_demand = hasattr(VerifierConfig, "consultation_on_demand")
    responses = []
    verifier = VerifierConfig(interval=10, n_evaluations=3)
    if on_demand:
        verifier = replace(verifier, consultation_on_demand=True)
        responses.append(_tool_call("skill_tool", {"skill_name": SKILL_NAME}))
    responses.append(AssistantMessage(content="Done"))
    model.invoke = AsyncMock(side_effect=responses)

    async def stream_reply(messages, **kwargs):
        answer = await model.invoke(messages, **kwargs)
        yield AssistantMessageChunk(content=answer.content, tool_calls=answer.tool_calls)

    model.stream = stream_reply
    reference = SimpleNamespace(invoke=AsyncMock(return_value=AssistantMessage(content="Reference")))
    config = MoAConfig(
        mode="verifier_routed",
        scorer=AsyncMock(),
        verifier=verifier,
        reference_models=(reference,),
        consultation_skill_dir=str(policy.directory) if on_demand else None,
    )
    agent = create_deep_agent(
        model=model, moa=config,
        workspace=Workspace(root_path=tmp_path / "workspace"),
        sys_operation=SysOperation(SysOperationCard(id=uuid4().hex)),
        auto_create_workspace=False, enable_read_image_multimodal=False,
        enable_model_anomaly_detection_rail=False, enable_tool_resilience_rail=False,
    )
    adapter = JiuWenSwarmDeepAdapter()
    adapter._instance = agent
    adapter._moa_runtime = SimpleNamespace(config=config, aggregator=model)
    await adapter._attach_moa_product_rails()
    if on_demand:
        assert len(adapter._moa_root_rails) == 1
        assert isinstance(adapter._moa_root_rails[0], PolicyBaselineRail)
    else:
        assert adapter._moa_root_rails == ()

    session = Session(session_id=uuid4().hex, card=agent.card)
    await session.pre_run(inputs={})
    session.update_state({"skill_use": {"schema_version": 1, "baseline_skills": [{
        "name": SKILL_NAME, "description": "Previous description", "directory": str(old),
    }]}})
    result = await agent.invoke({"query": "Read the policy", "run": {"kind": "normal"}}, session=session)

    assert result["output"] == "Done"
    if on_demand:
        assert "moa-timing:early_direction" in str(model.invoke.call_args_list[-1])
        assert session.get_state("skill_use")["baseline_skills"][0]["directory"] == str(policy.directory.resolve())
        reference.invoke.assert_not_awaited()
    else:
        reference.invoke.assert_awaited_once()
    config.scorer.assert_not_awaited()
    owner.assert_not_called()
    optimization.assert_not_called()
    assert policy.revision_hint() == 2


@pytest.mark.asyncio
async def test_competing_publishers_only_accept_one_rewrite(policy, edits):
    original = policy.read()
    alternate = PolicyEdit("before_delivery", "consult_first")
    candidates = [apply_policy_edit(original, variant) for variant in (edits, alternate)]
    results = await asyncio.gather(*(
        asyncio.to_thread(ConsultationPolicyStore(policy.root).publish, 1, edit)
        for edit in (edits, alternate)
    ))
    assert results.count(True) == 1
    assert policy.read() == candidates[results.index(True)]


def test_pending_publication_recovers_from_the_active_file(policy, edits):
    original = policy.read()
    candidate = apply_policy_edit(original, edits)
    assert policy.publish(1, edits)
    transaction = policy._state.read_bytes()
    policy._pending.write_bytes(transaction)
    policy._state.unlink()
    restarted = ConsultationPolicyStore(policy.root)
    assert restarted.initialize() == policy.directory
    assert restarted.revision_hint() == 2
    assert not policy._pending.exists()
    assert policy.rollback()
    assert policy.read() == original


@pytest.mark.asyncio
@pytest.mark.parametrize("read_only", [False, True], ids=["ordinary-bind", "legacy-readonly-bind"])
async def test_running_host_network_sandbox_reads_automatic_publication(policy, edits, monkeypatch, read_only):
    import shutil
    import subprocess

    import yaml
    from jiuwenswarm.server.runtime.agent_adapter import sysop_builder as builder

    image = os.environ.get("MOA_RESOURCE_DOCKER_IMAGE")
    if not image:
        pytest.skip("Explicit local Docker fixture image is required")
    docker = shutil.which("docker")
    assert docker
    policy_path = Path(__file__).resolve().parents[3] / "jiuwenbox/src/jiuwenbox/configs/code-agent-policy.yaml"
    shipped_policy = yaml.safe_load(policy_path.read_text(encoding="utf-8"))
    network = shipped_policy["network"]["mode"]
    assert network == "host"
    monkeypatch.setattr(builder, "get_sandbox_network_mode", lambda: network)
    card = builder.create_sandbox_sysop_card(
        "http://unused", "jiuwenbox", consultation_skill_dir=str(policy.directory),
    )
    sandbox_policy = card.gateway_config.launcher_config.extra_params["policy"]
    assert sandbox_policy["network"]["mode"] == "host"
    mount = next(item for item in sandbox_policy["filesystem_policy"]["bind_mounts"]
                 if item["host_path"] == str(policy.directory))
    assert mount["mode"] == "rw"
    bind = f"type=bind,source={mount['host_path']},target={mount['sandbox_path']}"
    if read_only:
        bind += ",readonly"
    container = subprocess.run([
        docker, "run", "-d", "--rm", "--network", network, "--read-only", "--cap-drop", "ALL",
        "--user", f"{os.getuid()}:{os.getgid()}", "--mount", bind,
        image, "python3", "-B", "-c", "import time; time.sleep(120)",
    ], capture_output=True, text=True, check=True, timeout=30).stdout.strip()
    file = str(policy.path)
    read = [docker, "exec", container, "cat", file]
    try:
        original = policy.read()
        assert subprocess.check_output(read, timeout=10).decode() == original
        optimize = AsyncMock(return_value=edits)
        monkeypatch.setattr(skillopt, "optimize_consultation_skill", optimize)
        owner = evolution.PolicyTaskOwner(policy, _model())
        binding = owner.begin_work("host-network-task")
        tokens = owner.activate(binding.identity)
        try:
            assert owner.start_capture(RunKind.NORMAL)
            owner.record(binding.identity, "user", {"parts": ["Complete the task"]})
            owner.finish_work(binding.identity, result={"result_type": "answer"}, succeeded=True)
        finally:
            owner.reset(tokens)
        worker = evolution._workers[(asyncio.get_running_loop(), policy.root.resolve())]
        await worker.task
        optimize.assert_awaited_once()
        updated = apply_policy_edit(original, edits)
        assert subprocess.check_output(read, timeout=10).decode() == updated
        manual = updated + "\nUser workspace note.\n"
        write = subprocess.run(
            [docker, "exec", "-i", container, "sh", "-c", 'cat > "$1"', "sh", file],
            input=manual.encode(), capture_output=True, timeout=10,
        )
        assert (write.returncode == 0) is not read_only, write.stderr
        assert policy.read() == (updated if read_only else manual)
    finally:
        subprocess.run([docker, "rm", "-f", container], capture_output=True, timeout=10, check=False)


def test_trajectory_redacts_nested_json_identity_and_reasoning():
    visible = evolution._evidence({
        "reasoning_content": "private reasoning text",
        "parts": [{"type": "thinking", "text": "internal message"}],
        "content": '{"Set-Cookie":"sid=DEMO_PRIVATE_314","arguments":{"passwd":"anotherSyntheticValue"},'
                   '"sessionId":"sessionFromAnotherTenant","message":"keep this"}',
    })
    assert "DEMO_PRIVATE_314" not in visible
    assert "anotherSyntheticValue" not in visible
    assert "sessionFromAnotherTenant" not in visible
    assert "private reasoning text" not in visible
    assert "internal message" not in visible
    assert "keep this" in visible


@pytest.mark.asyncio
async def test_background_timeout_leaves_the_active_policy_untouched(policy, monkeypatch):
    original = policy.read()
    timeout = AsyncMock(side_effect=TimeoutError)
    monkeypatch.setattr(skillopt, "optimize_consultation_skill", timeout)
    evolution._enqueue(policy, _model(), ('{"type":"assistant","content":"Done"}',))
    worker = evolution._workers[(asyncio.get_running_loop(), policy.root.resolve())]
    await worker.task
    timeout.assert_awaited_once()
    assert policy.read() == original


@pytest.mark.asyncio
async def test_rollback_invalidates_inflight_and_already_queued_edits(policy, monkeypatch):
    assert policy.publish(1, PolicyEdit("early_direction", "check_then_consult"))
    started = asyncio.Event()
    release = asyncio.Event()
    calls = []

    async def rewrite(base, records, model):
        calls.append(base)
        started.set()
        await release.wait()
        return PolicyEdit("before_delivery", "consult_first")

    monkeypatch.setattr(skillopt, "optimize_consultation_skill", rewrite)
    for _ in range(2):
        evolution._enqueue(policy, _model(), ('{"type":"assistant","content":"Done"}',))
    worker = evolution._workers[(asyncio.get_running_loop(), policy.root.resolve())]
    async with asyncio.timeout(5):
        await started.wait()
        assert await asyncio.to_thread(policy.rollback)
        restored = policy.snapshot()
        release.set()
        await worker.task
    assert restored[0] == 3
    assert policy.snapshot() == restored
    assert len(calls) == 1



@pytest.mark.asyncio
async def test_ordinary_edit_becomes_the_next_base_and_is_preserved_during_inflight_optimization(
    policy, edits, monkeypatch,
):
    edited = policy.read() + "\nA visible ordinary edit.\n"
    next_edit = edited + "\nA later ordinary edit.\n"
    operation = SysOperation(SysOperationCard(id=uuid4().hex))
    assert (await operation.fs().write_file(str(policy.path), edited, prepend_newline=False)).code == 0
    called = asyncio.Event()
    release = asyncio.Event()

    async def delayed(base, records, model):
        assert base == edited
        called.set()
        await release.wait()
        return edits

    monkeypatch.setattr(skillopt, "optimize_consultation_skill", delayed)
    records = ('{"type":"assistant","content":"Done"}',)
    evolution._enqueue(policy, _model(), records)
    worker = evolution._workers[(asyncio.get_running_loop(), policy.root.resolve())]
    async with asyncio.timeout(5):
        try:
            await called.wait()
            assert (await operation.fs().write_file(str(policy.path), next_edit, prepend_newline=False)).code == 0
        finally:
            release.set()
        await worker.task
    assert policy.snapshot() == (3, next_edit)
    optimize = AsyncMock(return_value=edits)
    monkeypatch.setattr(skillopt, "optimize_consultation_skill", optimize)
    evolution._enqueue(policy, _model(), records)
    await evolution._workers[(asyncio.get_running_loop(), policy.root.resolve())].task
    assert optimize.await_args.args[0] == next_edit
    assert policy.read() == apply_policy_edit(next_edit, edits)
    assert policy.rollback()
    assert policy.read() == next_edit


def test_file_edit_during_atomic_write_is_not_overwritten(policy, edits, monkeypatch):
    from jiuwenswarm.server.runtime import moa_policy

    revision, original = policy.snapshot()
    manual = original + "\nOrdinary edit while the candidate is being prepared.\n"
    atomic = moa_policy._atomic_text

    def with_edit(path, value, **kwargs):
        if path == policy.path:
            policy.path.write_text(manual, encoding="utf-8")
        return atomic(path, value, **kwargs)

    monkeypatch.setattr(moa_policy, "_atomic_text", with_edit)
    assert not policy.publish(revision, edits)
    assert policy.snapshot() == (revision + 1, manual)
    assert not policy._pending.exists()


def test_recovery_adopts_ordinary_edit_after_interrupted_publication(policy, edits):
    revision, original = policy.snapshot()
    assert policy.publish(revision, edits)
    pending = policy._state.read_bytes()
    policy._pending.write_bytes(pending)
    manual = policy.read() + "\nAn ordinary edit during restart.\n"
    policy.path.write_text(manual, encoding="utf-8")
    assert policy.initialize() == policy.directory
    assert policy.snapshot() == (revision + 2, manual)
    assert not policy._pending.exists()
    policy._pending.write_bytes(pending)
    assert policy.snapshot() == (revision + 2, manual)
    assert policy.rollback()
    assert policy.read() == apply_policy_edit(original, edits)


@pytest.mark.asyncio
async def test_readable_skill_without_optimization_sections_stays_in_place(policy, monkeypatch):
    manual = policy.read().split("## When to Consult", 1)[0] + "User-authored guidance.\n"
    policy.path.write_text(manual, encoding="utf-8")
    assert policy.initialize() == policy.directory
    model = _model()
    model.invoke = AsyncMock()
    evolution._enqueue(policy, model, ('{"type":"assistant","content":"Done"}',))
    await evolution._workers[(asyncio.get_running_loop(), policy.root.resolve())].task
    model.invoke.assert_not_awaited()
    assert policy.snapshot() == (2, manual)


@pytest.mark.skipif(not hasattr(os, "getuid"), reason="POSIX mode bits")
def test_publish_and_rollback_preserve_skill_file_permissions(policy, edits):
    group = policy.path.stat().st_gid
    alternate = next((gid for gid in os.getgroups() if gid != group), None)
    if alternate is not None:
        os.chown(policy.path, -1, alternate)
    policy.path.chmod(0o664)
    metadata = policy.path.stat()
    revision, original = policy.snapshot()
    assert policy.publish(revision, edits)
    assert policy.path.stat().st_mode & 0o777 == 0o664
    assert policy.path.stat().st_uid == metadata.st_uid
    assert policy.path.stat().st_gid == metadata.st_gid
    assert policy.rollback()
    assert policy.read() == original
    assert policy.path.stat().st_mode & 0o777 == 0o664
    assert policy.path.stat().st_uid == metadata.st_uid
    assert policy.path.stat().st_gid == metadata.st_gid


def test_operator_can_roll_back_a_skill_that_exceeds_the_optimizer_budget(policy):
    _, original = policy.snapshot()
    large = original + "\n" + "Large user-authored text.\n" * 8000
    policy.path.write_text(large, encoding="utf-8")
    assert policy.initialize() == policy.directory
    with pytest.raises(ValueError, match="Consultation skill is too large"):
        policy.snapshot()
    assert policy.rollback()
    assert policy.read() == original
    assert policy.rollback()
    assert policy.path.read_text(encoding="utf-8") == large


@pytest.mark.parametrize("operation", ["fsync", "replace"])
def test_failed_publication_cleans_staging_and_keeps_active_skill(policy, edits, monkeypatch, operation):
    from jiuwenswarm.server.runtime import moa_policy

    revision, original = policy.snapshot()

    def fail(*_args, **_kwargs):
        raise OSError("fixture publication failure")

    monkeypatch.setattr(moa_policy.os, operation, fail)
    with pytest.raises(OSError, match="fixture publication failure"):
        policy.publish(revision, edits)
    assert policy.read() == original
    assert not list(policy.root.rglob(".moa-*"))
