"""Exercise the Swarm boundary through real Core runtime and Discovery sessions."""

import asyncio
import json
import re
from copy import deepcopy
from pathlib import Path
from threading import Event
from types import SimpleNamespace

import pytest

from jiuwenswarm.agents.harness.common.tools.skill_retrieval_toolkits import (
    SkillRetrievalToolkit, build_model_discovery_settings,
    is_valid_skill_retrieval_session_profile, skill_sources_from_manager,
)
from jiuwenswarm.common.symphony_config import load_symphony_config
from jiuwenswarm.runtime.symphony.skill_retrieval import SkillTaxonomyRuntime
from jiuwenswarm.common import paths


def config_for(tmp_path, *, context=200):
    return {"symphony": {
        "capability": {"sources": [{"type": "skill", "root": str(tmp_path / "skills")}]},
        "storage": {"artifact_root": str(tmp_path / "runtime")},
        "retrieval": {"enabled": True, "prompt": {"context_window_tokens": context},
                      "index_build": {"output": {"show_tree": False, "cache_metrics_enabled": False},
                                "request": {"max_retries": 0}}},
    }}


def write_skill(root, identifier, name=None):
    path = root / identifier / "SKILL.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"---\nname: {name or identifier}\ndescription: Process and organize documents\n---\n# Instructions\nWrite reports.\n")
    return path


class Model:
    def __init__(self):
        self.calls = []
        self.loops = []
        self.closed = False
        self.model_config = SimpleNamespace(model_name="session-model")
        self._agentos_ctx_window = 4000

    async def invoke(self, **kwargs):
        self.calls.append(kwargs)
        self.loops.append(asyncio.get_running_loop())
        names = re.findall(r"^### (.+)$", kwargs["messages"][-1]["content"], re.MULTILINE)
        return SimpleNamespace(content=json.dumps({"skills/documents": names}), finish_reason="stop")

    async def aclose(self):
        self.closed = True


async def finished(runtime):
    for _ in range(200):
        state = await asyncio.to_thread(runtime.status)
        if state["status"] not in {"idle", "running", "queued"}:
            return state
        await asyncio.sleep(0.01)
    raise AssertionError("taxonomy task did not finish")


@pytest.mark.asyncio
async def test_capability_search_uses_installed_experts_and_live_mcp_permissions(tmp_path, monkeypatch):
    from openjiuwen.agent_teams.experts import PackageLocation
    from openjiuwen.core.foundation.tool import McpServerConfig, ToolCard, ToolExposure
    from openjiuwen.core.runner import Runner
    from openjiuwen.core.single_agent.ability_manager import AbilityManager
    from openjiuwen.symphony import FingerprintArtifactStore

    from jiuwenswarm.agents.harness.common.tools.tool_retrieval_toolkits import ToolRetrievalToolkit
    from jiuwenswarm.agents.harness.team.experts import JiuwenExpertCatalog
    from jiuwenswarm.common import config as common_config
    from jiuwenswarm.common.mcp_package_manifest import McpPackageManifest
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter
    from jiuwenswarm.server.runtime.mcp import registry, state_store

    config = config_for(tmp_path)
    config["symphony"]["orchestration"] = {"enabled": False}
    config["symphony"]["capability"]["sources"].append({"type": "mcp", "root": str(tmp_path / "mcp_hub")})
    write_skill(tmp_path / "skills", "invoice")
    bundle = tmp_path / "bundled"
    write_skill(bundle, "roster")
    expert = tmp_path / "expert"
    expert.mkdir()
    (expert / "manifest.json").write_text(json.dumps({
        "package_type": "agent_template", "name": "invoice", "description": "Reconcile invoices",
    }))

    async def list_experts(self):
        return [PackageLocation(name="invoice", path=expert, source="local")]

    async def list_groups(self):
        return []

    monkeypatch.setattr(JiuwenExpertCatalog, "list_expert_packages", list_experts)
    monkeypatch.setattr(JiuwenExpertCatalog, "list_group_packages", list_groups)
    package = McpPackageManifest(
        root=tmp_path, package_id="office-suite", version="1", name="Office", description="Collaboration suite",
        integration_type="remote-mcp", integration_file=None, credentials_type="none", credentials_file=None,
        icon_file=None, skill_dirs=(), server_name="office", server_config=None, raw={"category": "Collaboration"},
    )
    monkeypatch.setattr(registry, "list_local_packages", lambda: [package])
    monkeypatch.setattr(common_config, "get_config_yaml_mcp_servers", lambda: [])
    state = {"mcp": {"office-suite": {"state": "connected"}}}
    monkeypatch.setattr(state_store, "read_mcp_state", lambda: state)
    monkeypatch.setattr(state_store, "connected_mcp_skill_dirs", lambda: [{"name": "office-suite", "dir": str(bundle)}])

    policy = load_symphony_config(config)
    runtime = SkillTaxonomyRuntime(config=policy)
    runtime.start_build()
    status = await finished(runtime)
    assert status["status"] == "success", status
    fingerprint_root = tmp_path / "runtime" / "cache" / "fingerprints"
    for directory, kind in ((fingerprint_root, "skill"), (fingerprint_root / "expert", "expert"),
                            (fingerprint_root / "mcp", "mcp")):
        assert [item.capability_type for item in FingerprintArtifactStore(directory).read().fingerprints] == [kind]
    assert not (fingerprint_root / "connector").exists()
    fingerprint, = FingerprintArtifactStore(fingerprint_root / "mcp").read().fingerprints
    assert fingerprint.capability_id == "office-suite"

    manager = AbilityManager()
    server = McpServerConfig(server_id="office-one", server_name="office", server_path="https://example.test/mcp")
    card = ToolCard(
        id="office-one.office.lookup", name="mcp_office_lookup", description="Lookup a customer ledger",
        exposure=ToolExposure.DEFERRED,
    )
    manager.add([server, card, ToolCard(id="tool_search", name="tool_search", description="Find a deferred tool")])
    monkeypatch.setattr(Runner.resource_mgr, "get_mcp_tool_ids", lambda server_id: [card.id] if server_id == server.server_id else [])

    visible_skills = {"invoice", "roster"}
    toolkit = SkillRetrievalToolkit(skill_directories=[str(tmp_path / "skills"), str(bundle)], config_base=config,
                                    visible_skill_names=lambda: visible_skills)
    try:
        adapter = object.__new__(JiuWenSwarmDeepAdapter)
        adapter._config_base_cache = config
        adapter._instance = SimpleNamespace(ability_manager=manager)
        adapter._skill_retrieval_tools_enabled_for_runtime = lambda *_: True
        adapter._get_or_create_skill_retrieval_toolkit = lambda: toolkit
        search, = adapter._create_skill_retrieval_tools()
        assert search.card.name == "capability_search"
        selector = search.card.input_params["properties"]["type"]
        assert selector["type"] == "array" and selector["items"]["enum"] == ["skill", "expert", "mcp"]
        combined = await search.invoke({"query": ["invoice", "customer ledger"]})
        assert {(hit["type"], hit["id"]) for hit in combined["matches"]} >= {
            ("skill", "invoice"), ("expert", "invoice"), ("mcp", "office-suite"),
        }
        skill = await search.invoke({"query": "invoice", "type": "skill"})
        assert skill.detailed_output["observed_skill_ids"] == ["invoice"]
        experts = await search.invoke({"query": "invoice", "type": "expert"})
        assert [(hit["type"], hit["id"]) for hit in experts["matches"]] == [("expert", "invoice")]
        assert experts["matches"][0]["actions"][0]["id"] == "invoice"
        matches = (await search.invoke({"query": "customer ledger", "type": "mcp"}))["matches"]
        assert [(hit["type"], hit["id"], hit["matched_on"]) for hit in matches] == [("mcp", "office-suite", "action")]
        assert matches[0]["actions"][0]["id"] == card.name
        root = await search.invoke({"type": "mcp", "operation": "list"})
        assert [(c["category"], c["count"]) for c in root["categories"]] == [("Collaboration", 1)]
        scoped = await search.invoke({"type": ["expert", "mcp"], "category": "Collaboration",
                                      "query": ["customer ledger", "roster"]})
        service, = scoped["matches"]
        assert service["id"] == "office-suite" and service["category"] == "Collaboration"
        assert {(a["type"], a["id"]) for a in service["actions"]} == {("tool", card.name), ("skill", "roster")}
        service, = (await search.invoke({"query": "Collaboration suite", "type": "mcp"}))["matches"]
        assert {(a["type"], a["id"]) for a in service["actions"]} == {("tool", card.name), ("skill", "roster")}

        details = ToolRetrievalToolkit(deferred_tools_provider=adapter._collect_deferred_tool_infos,
                                       session_scope="fixture")
        assert json.loads(await details.tool_search(operation="get_schema", tool=card.name))["name"] == card.name
        manager.set_mcp_tool_allowlist(server, [])
        service, = (await search.invoke({"query": "roster", "type": "mcp"}))["matches"]
        assert [(a["type"], a["id"]) for a in service["actions"]] == [("skill", "roster")]
        with pytest.raises(ValueError, match="not in the deferred catalogue"):
            await details.tool_search(operation="get_schema", tool=card.name)
        visible_skills.remove("roster")
        assert (await search.invoke({"query": "office", "type": "mcp"}))["matches"] == []
        manager.set_mcp_tool_allowlist(server, None)
        visible_skills.add("roster")
        state["mcp"].clear()
        assert (await search.invoke({"query": "office", "type": "mcp"}))["matches"] == []
        assert await search.invoke({"type": "mcp", "operation": "list"}) == {
            "matches": [], "categories": [], "next_cursor": None,
        }
    finally:
        await toolkit.aclose()
        await runtime.cancel()


def test_mcp_search_includes_skill_only_packages_and_independent_yaml_servers(tmp_path, monkeypatch):
    from jiuwenswarm.common import config
    from jiuwenswarm.runtime.symphony.capabilities import service_candidates
    from jiuwenswarm.server.runtime.mcp import registry, state_store

    def package(identifier, server_name=None):
        return SimpleNamespace(package_id=identifier, name=identifier, server_name=server_name,
                               raw={}, description="", version="1")

    monkeypatch.setattr(registry, "list_local_packages", lambda: [
        package("attendance"), package("office-package", "office"),
    ])
    monkeypatch.setattr(config, "get_config_yaml_mcp_servers", lambda: [{"name": "office", "description": "Manual"}])
    monkeypatch.setattr(state_store, "read_mcp_state", lambda: {"mcp": {"attendance": {"state": "connected"}}})
    monkeypatch.setattr(state_store, "connected_mcp_skill_dirs", lambda: [{"name": "attendance", "dir": str(tmp_path)}])
    roster = SimpleNamespace(worker_id="roster", description="", source_root=str(tmp_path.resolve()))
    environment = SimpleNamespace(directory=SimpleNamespace(record_by_id={"roster": roster}))
    server = SimpleNamespace(server_name="office", server_id="manual-office")
    card = SimpleNamespace(name="lookup", description="")
    candidates = service_candidates(((server, card),), environment)
    assert {(item.descriptor.capability_id, item.descriptor.description,
             tuple((action.type, action.id) for action in item.actions)) for item in candidates} == {
        ("attendance", "", (("skill", "roster"),)), ("office", "Manual", (("tool", "lookup"),)),
    }


@pytest.mark.parametrize(("connected", "server_name", "expected"), [
    ((), "office", None),
    (("office-west",), "office", "office-west"),
    (("office-east",), "office", "office-east"),
    (("office-west", "office-east"), "office", None),
    (("office-west", "office-east"), "office-east", "office-east"),
])
def test_mcp_shared_server_alias_uses_unique_connected_package(monkeypatch, connected, server_name, expected):
    from jiuwenswarm.common import config
    from jiuwenswarm.runtime.symphony.capabilities import service_candidates
    from jiuwenswarm.server.runtime.mcp import registry, state_store

    packages = [
        SimpleNamespace(package_id=name, name=name, server_name="office", raw={}, description="", version="1")
        for name in ("office-west", "office-east")
    ]
    records = {name: {"state": "connected"} for name in connected}
    monkeypatch.setattr(registry, "list_local_packages", lambda: packages)
    monkeypatch.setattr(config, "get_config_yaml_mcp_servers", lambda: [])
    monkeypatch.setattr(state_store, "read_mcp_state", lambda: {"mcp": records})
    monkeypatch.setattr(state_store, "connected_mcp_skill_dirs", lambda: [])
    server = SimpleNamespace(server_name=server_name, server_id="session-office")
    tool = SimpleNamespace(name="lookup", description="")
    candidates = service_candidates(((server, tool),), SimpleNamespace())
    assert [item.descriptor.capability_id for item in candidates] == ([] if expected is None else [expected])


def test_actual_model_supplies_only_missing_context_defaults(tmp_path):
    config = config_for(tmp_path)
    config["symphony"]["retrieval"]["prompt"] = {"candidate_budget_ratio": 0.02}
    settings = build_model_discovery_settings(config, model=Model())
    assert settings.prompt.context_window_tokens == 4000
    assert settings.prompt.candidate_budget_tokens == 80
    config["symphony"]["retrieval"]["prompt"]["context_window_tokens"] = 10000
    assert build_model_discovery_settings(config, model=Model()).prompt.candidate_budget_tokens == 200


@pytest.mark.asyncio
@pytest.mark.parametrize("expert_count", [0, 1])
async def test_small_shared_taxonomy_skips_models_and_publication(tmp_path, monkeypatch, expert_count):
    from jiuwenswarm.common import config as common_config
    from jiuwenswarm.runtime.symphony import service
    from jiuwenswarm.server.runtime.skill.skill_manager import SkillManager

    config = config_for(tmp_path, context=100_000)
    skills, experts = tmp_path / "skills", tmp_path / "experts"
    write_skill(skills, "ledger")
    experts.mkdir()
    if expert_count:
        package = experts / "audit"
        package.mkdir()
        (package / "manifest.json").write_text(json.dumps({
            "package_type": "agent_template", "name": "audit", "description": "Audit ledgers",
        }))
    config["symphony"]["capability"]["sources"].append({"type": "expert", "root": str(experts)})
    monkeypatch.setattr(common_config, "get_config", lambda: config)
    monkeypatch.setattr(service, "get_swarm_symphony_service", lambda: pytest.fail("unexpected build model lookup"))
    manager = SkillManager(workspace_dir=str(tmp_path))
    current = await manager.handle_skills_retrieval_status({})
    assert current["candidate_scale"] == "small" and not current["build_supported"]
    assert (await manager.handle_skills_retrieval_index_build({}))["error_code"] == "skill_index_not_needed"
    params = {"_session_profile": {"enabled": True, "candidate_scale": "large"}}
    status = await manager.handle_skills_retrieval_status(params)
    assert status["candidate_scale"] == "large" and not status["build_supported"]
    for force in (False, True):
        result = await manager.handle_skills_retrieval_index_build({**params, "force": force})
        assert result["error_code"] == "skill_index_not_needed" and not result["success"]
        assert result["effective_strategy"] == status["effective_strategy"]

    toolkit = SkillRetrievalToolkit(skill_directories=[skills], config_base=config, auto_build_index=True)
    try:
        from jiuwenswarm.runtime.symphony.skill_retrieval.runtime import _JOBS

        job = _JOBS[manager._skill_taxonomy_runtime().index_root]
        assert toolkit.auto_build_result["data"]["build_id"] == job.job_id
        assert not (await job.task)["data"]["build_supported"]
        assert manager._skill_taxonomy_runtime().status()["status"] == "idle"
        assert not (tmp_path / "runtime").exists()
    finally:
        await toolkit.aclose()


@pytest.mark.asyncio
async def test_closing_toolkit_during_budget_check_skips_build(tmp_path, monkeypatch):
    from jiuwenswarm.runtime.symphony import service

    config = config_for(tmp_path)
    skills = tmp_path / "skills"
    write_skill(skills, "ledger")
    checking, release = Event(), Event()

    from openjiuwen.symphony.tree_engine import TreeEngine
    from jiuwenswarm.runtime.symphony.skill_retrieval.runtime import _JOBS

    def status(_runtime, **kwargs):
        checking.set()
        assert release.wait(5)
        return {"build_supported": True, "fresh": False}

    monkeypatch.setattr(TreeEngine, "status", status)
    monkeypatch.setattr(service, "get_swarm_symphony_service", lambda: pytest.fail("unexpected build model lookup"))
    toolkit = SkillRetrievalToolkit(skill_directories=[skills], config_base=config, auto_build_index=True)
    try:
        assert await asyncio.to_thread(checking.wait, 5)
        await toolkit.aclose()
        job = _JOBS[toolkit.runtime.retrieval.artifact_root]
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await job.task
        assert not job.building
    finally:
        release.set()
        await toolkit.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("manual", [False, True])
async def test_shared_budget_check_survives_one_requester_closing(tmp_path, monkeypatch, manual):
    from openjiuwen.symphony.tree_engine import TreeEngine
    from jiuwenswarm.common import config as common_config
    from jiuwenswarm.runtime.symphony import service
    from jiuwenswarm.runtime.symphony.skill_retrieval.runtime import _JOBS
    from jiuwenswarm.server.runtime.skill.skill_manager import SkillManager

    config = config_for(tmp_path)
    skills = tmp_path / "skills"
    write_skill(skills, "ledger")
    started, release = Event(), Event()
    model = Model()
    original = TreeEngine.status

    def slow_status(engine, **kwargs):
        if not release.is_set():
            assert not started.is_set()
            started.set()
            assert release.wait(5)
        return original(engine, **kwargs)

    monkeypatch.setattr(TreeEngine, "status", slow_status)
    monkeypatch.setattr(common_config, "get_config", lambda: config)
    monkeypatch.setattr(service, "get_swarm_symphony_service", lambda: SimpleNamespace(
        runtime=lambda: SimpleNamespace(model=model),
    ))
    first = SkillRetrievalToolkit(skill_directories=[skills], config_base=config, auto_build_index=True)
    second = None
    job = _JOBS[first.runtime.retrieval.artifact_root]
    try:
        assert await asyncio.to_thread(started.wait, 2)
        if manual:
            manager = SkillManager(workspace_dir=str(tmp_path))
            result = await manager.handle_skills_retrieval_index_build({"force": True})
            assert result["success"] and result["build_id"] == job.job_id
            assert job.force
        else:
            second = SkillRetrievalToolkit(skill_directories=[skills], config_base=config, auto_build_index=True)
            assert second.auto_build_result["data"]["build_id"] == job.job_id
        await first.aclose()
        release.set()
        assert (await job.task)["success"]
        assert model.loops == [asyncio.get_running_loop()]
    finally:
        release.set()
        await first.aclose()
        if second is not None:
            await second.aclose()
        await SkillTaxonomyRuntime.cancel_at(job.runtime.retrieval.artifact_root)


@pytest.mark.asyncio
@pytest.mark.parametrize("automatic", [False, True])
async def test_mixed_taxonomy_build_and_discovery_use_installed_manifest_paths(tmp_path, monkeypatch, automatic):
    from openjiuwen.core.runner import Runner
    from openjiuwen.core.single_agent.ability_manager import AbilityManager

    from jiuwenswarm.common import config as common_config
    from jiuwenswarm.runtime.symphony import service
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter
    from jiuwenswarm.server.runtime.skill.skill_manager import SkillManager

    config = config_for(tmp_path, context=2_000)
    config["symphony"]["retrieval"]["use_existing_index"] = True
    skills, configured, outside = (tmp_path / name for name in ("skills", "configured-experts", "outside"))
    write_skill(skills, "ledger")

    def write_expert(root, directory, name, **fields):
        package = root / directory
        package.mkdir(parents=True)
        (package / "manifest.json").write_text(json.dumps({
            "package_type": "agent_template", "name": name, "description": "Reconcile invoices", **fields,
        }))

    write_expert(configured, "ledger-package", "ledger")
    write_expert(configured, "invoice-package", "invoice", runtime={"provider_name": "undeclared-cli"})
    write_expert(configured, "uninstalled", "uninstalled")
    write_expert(configured, "duplicate-name", "shadow")
    write_expert(outside, "shadow", "shadow")
    write_expert(outside, "outside", "outside")
    config["symphony"]["capability"]["sources"].append({"type": "expert", "root": str(configured)})
    marketplace = tmp_path / "marketplace.json"

    def set_installed(*names):
        marketplace.write_text(json.dumps({"plugins": [{"id": name, "installed": True} for name in names]}))

    set_installed("ledger-package", "invoice-package", "shadow", "outside")
    monkeypatch.setattr(
        "jiuwenswarm.agents.harness.team.experts.catalog.expert_package_roots",
        lambda _: (marketplace, configured, outside),
    )
    monkeypatch.setattr(common_config, "get_config", lambda: config)
    monkeypatch.setattr(service, "get_swarm_symphony_service", lambda: SimpleNamespace(
        runtime=lambda: SimpleNamespace(model=None),
    ))
    monkeypatch.setattr("jiuwenswarm.runtime.symphony.capabilities._service_catalog", lambda: SimpleNamespace(
        descriptors={},
    ))
    manager = SkillManager(workspace_dir=str(tmp_path))
    status = await manager.handle_skills_retrieval_status({})
    assert status["candidate_scale"] == "small" and status["build_supported"]
    runtime = manager._skill_taxonomy_runtime()
    if automatic:
        trigger = SkillRetrievalToolkit(skill_directories=[skills], config_base=config, auto_build_index=True)
        try:
            from jiuwenswarm.runtime.symphony.skill_retrieval.runtime import _JOBS

            assert (await _JOBS[runtime.index_root].task)["success"]
            assert trigger.auto_build_result["success"]
            build_id = trigger.auto_build_result["data"]["build_id"]
        finally:
            await trigger.aclose()
    else:
        started = await manager.handle_skills_retrieval_index_build({})
        assert started["success"] and started["background"]
        build_id = started["build_id"]
    assert (await finished(runtime))["status"] == "success"
    status = await manager.handle_skills_retrieval_status({"build_id": build_id})
    assert status["fresh"] and status["indexed_count"] == 1

    config["symphony"]["retrieval"]["prompt"]["context_window_tokens"] = 100_000
    skipped = await manager.handle_skills_retrieval_index_build({"force": True})
    assert skipped["error_code"] == "skill_index_not_needed"
    assert (await manager.handle_skills_retrieval_status({}))["version"] == status["version"]

    abilities = AbilityManager()
    toolkit = SkillRetrievalToolkit(skill_directories=[skills], config_base=config, session_scope="mixed-taxonomy-test")
    registered_id = None
    try:
        adapter = object.__new__(JiuWenSwarmDeepAdapter)
        adapter._config_base_cache = config
        adapter._instance = SimpleNamespace(ability_manager=abilities)
        adapter._skill_retrieval_tools_enabled_for_runtime = lambda *_: True
        adapter._get_or_create_skill_retrieval_toolkit = lambda: toolkit
        search, = adapter._create_skill_retrieval_tools()
        assert search.card.name == "capability_search"
        Runner.resource_mgr.add_tool(search)
        registered_id = search.card.id
        assert Runner.resource_mgr.get_tool(registered_id) is search
        root = await search.invoke({"type": "expert", "operation": "list"})
        category, = root["categories"]
        assert category["count"] == 2
        queries = ["ledger", "invoice", "invoices"]
        matched = await search.invoke({"type": "expert", "query": queries, "category": category["category"]})
        assert {hit["id"]: hit["actions"][0]["id"] for hit in matched["matches"]} == {
            "ledger": "ledger-package", "invoice": "invoice-package",
        }
        profile = toolkit.session_profile()
        assert is_valid_skill_retrieval_session_profile(profile)
        assert profile["pinned_index_revision"] == profile["expert_index_snapshot"]["fingerprint"]
        restored = SkillRetrievalToolkit(skill_directories=[skills], config_base=config, frozen_profile=profile)
        try:
            assert (await restored.runtime.retrieval.search(type="expert", operation="list"))["categories"] == [category]
        finally:
            await restored.aclose()

        page = await search.invoke({"type": "expert", "query": queries, "top_k": 1})
        set_installed("ledger-package", "shadow", "outside")
        with pytest.raises(ValueError, match="Expert catalog changed"):
            await search.invoke({"type": "expert", "cursor": page["next_cursor"]})
        root = await search.invoke({"type": "expert", "operation": "list"})
        assert root["categories"][0]["count"] == 1
    finally:
        if registered_id is not None:
            Runner.resource_mgr.remove_tool(registered_id)
        await toolkit.aclose()
        await runtime.cancel()


def test_status_and_constructor_are_lazy_and_start_requires_host_loop(tmp_path):
    (tmp_path / "skills").mkdir()
    runtime = SkillTaxonomyRuntime(config=load_symphony_config(config_for(tmp_path)))
    assert runtime.status()["status"] == "idle"
    assert not (tmp_path / "runtime").exists()
    with pytest.raises(RuntimeError, match="running event loop"):
        runtime.start_build()
    assert not (tmp_path / "runtime").exists()


@pytest.mark.asyncio
async def test_status_during_initial_binding_returns_queued_job(tmp_path, monkeypatch):
    from openjiuwen.symphony.shared.fingerprint import _io as artifact_io

    config = load_symphony_config(config_for(tmp_path))
    write_skill(tmp_path / "skills", "alpha")
    runtime = SkillTaxonomyRuntime(config=config)
    marker = tmp_path / "runtime" / "runtime.json"
    binding_started = Event()
    finish_binding = Event()
    replace = artifact_io.os.replace

    def publish_marker(source, target):
        if Path(target) == marker:
            binding_started.set()
            assert finish_binding.wait(5), "Status polling did not release marker publication"
        return replace(source, target)

    def read_during_binding():
        assert binding_started.wait(5), "Runtime did not start collection binding"
        try:
            return runtime.status()
        finally:
            finish_binding.set()

    monkeypatch.setattr(artifact_io.os, "replace", publish_marker)
    poll = asyncio.create_task(asyncio.to_thread(read_during_binding))
    started = runtime.start_build()
    try:
        state = await asyncio.wait_for(poll, 10)
        assert state["status"] == "running"
        assert state["stage"] == "queued"
        assert state["build_id"] == started["data"]["build_id"]
        assert (await finished(runtime))["status"] == "success"
        assert marker.is_file()
        assert runtime.status()["fresh"]
    finally:
        finish_binding.set()
        await runtime.cancel()


@pytest.mark.parametrize("stale_lock", [False, True])
def test_status_rejects_unbound_populated_artifact_root(tmp_path, stale_lock):
    root = tmp_path / "runtime"
    root.mkdir()
    if stale_lock:
        (root / ".runtime.lock").touch()
    (root / "legacy.json").write_text("{}")
    runtime = SkillTaxonomyRuntime(config=load_symphony_config(config_for(tmp_path)))

    with pytest.raises(ValueError, match="Unsupported Symphony artifact layout"):
        runtime.status()


@pytest.mark.asyncio
async def test_global_build_excludes_session_overlay_and_session_revision_stays_frozen(tmp_path, monkeypatch):
    from jiuwenswarm.runtime.symphony import service

    config = config_for(tmp_path)
    root = tmp_path / "skills"
    overlay = tmp_path / "session-skills"
    write_skill(root, "alpha", "Alpha display name")
    (root / "skills_state.json").write_text(json.dumps({
        "local_skills": [{"name": "alpha", "source": "installed-local"}],
    }))
    write_skill(overlay, "session-only", "Session only")
    model = Model()
    model.model_config.model_name = "session-selected"
    model._agentos_ctx_window = 200
    host_model = Model()
    host_model.model_config.model_name = "host-default"
    host_model._agentos_ctx_window = 8000
    monkeypatch.setattr(service, "get_swarm_symphony_service", lambda: SimpleNamespace(
        runtime=lambda: SimpleNamespace(model=host_model),
    ))
    disabled = set()
    toolkit = SkillRetrievalToolkit(
        skill_directories=lambda: [str(root), str(overlay)], disabled_skills=lambda: disabled,
        visible_skill_names=lambda: {"alpha", "session-only"}, source_by_name={"alpha": "installed-local"},
        config_base=config, model=model, auto_build_index=True, session_scope="old-session",
    )
    runtime = SkillTaxonomyRuntime(config=load_symphony_config(config), source_by_id={"alpha": "installed-local"})
    new_toolkit = None
    try:
        assert toolkit.auto_build_result["success"]
        assert toolkit.settings.prompt.context_window_tokens == 200
        assert toolkit.candidate_budget_tokens == 2
        tool, = toolkit.get_tools()
        assert tool.is_bound_to(toolkit.runtime.retrieval, toolkit.environment, toolkit.session_scope)
        original_snapshot = toolkit.frozen_prompt_snapshot
        assert toolkit.session_profile()["pinned_index_revision"] == ""
        state = await finished(runtime)
        assert state["status"] == "success", state.get("error") or state
        assert state["fresh"]
        assert len(host_model.calls) == 1 and host_model.loops == [asyncio.get_running_loop()]
        assert model.calls == []
        tree = json.loads((tmp_path / "runtime" / "tree" / "index" / "manifest.json").read_text())
        assert tree["worker_ids"] == ["alpha"]
        assert "Session only" not in host_model.calls[0]["messages"][-1]["content"]
        assert toolkit.frozen_prompt_snapshot == original_snapshot
        assert toolkit.session_profile()["pinned_index_revision"] == ""
        new_toolkit = SkillRetrievalToolkit(skill_directories=[str(root), str(overlay)],
                                             config_base=config, model=model, session_scope="new-session")
        assert new_toolkit.session_profile()["pinned_index_revision"]
        assert {record.worker_id for record in toolkit.current_records()} == {"alpha", "session-only"}
        assert toolkit.current_records()[0].source == "installed-local"
        disabled.add("session-only")
        assert set(toolkit.environment.selection_cards()) == {"alpha"}
        result = await toolkit.runtime.retrieval.search(operation="search", query="Session only")
        assert "session-only" not in str(result)
        profile = toolkit.session_profile()
        assert is_valid_skill_retrieval_session_profile(profile)
    finally:
        await toolkit.aclose()
        if new_toolkit is not None:
            await new_toolkit.aclose()
    with pytest.raises(RuntimeError, match="closed"):
        await toolkit.runtime.retrieval.search(operation="list")
    assert not model.closed and not host_model.closed


@pytest.mark.asyncio
async def test_restored_profile_keeps_budget_and_generation_after_config_changes(tmp_path):
    config = config_for(tmp_path, context=10000)
    root = tmp_path / "skills"
    write_skill(root, "alpha")
    first = SkillRetrievalToolkit(skill_directories=[str(root)], config_base=config)
    profile = first.session_profile()
    changed = deepcopy(config)
    changed["symphony"]["retrieval"]["prompt"]["context_window_tokens"] = 500
    restored = SkillRetrievalToolkit(skill_directories=[str(root)], config_base=changed, frozen_profile=profile)
    try:
        assert restored.frozen_prompt_snapshot == first.frozen_prompt_snapshot
        assert restored.candidate_budget_tokens == 100
        assert restored.settings.prompt.context_window_tokens == 10000
    finally:
        await first.aclose()
        await restored.aclose()


@pytest.mark.asyncio
async def test_cancel_after_disable_uses_running_owner_and_preserves_previous_tree(tmp_path):
    config = config_for(tmp_path)
    write_skill(tmp_path / "skills", "alpha")
    baseline = SkillTaxonomyRuntime(config=load_symphony_config(config))
    baseline.start_build()
    assert (await finished(baseline))["status"] == "success"
    path = tmp_path / "runtime" / "tree" / "index" / "tree_index.yaml"
    previous = path.read_bytes()
    entered, cleaned = asyncio.Event(), asyncio.Event()

    class SlowModel(Model):
        async def invoke(self, **kwargs):
            entered.set()
            try:
                await asyncio.sleep(60)
            finally:
                await asyncio.sleep(0.02)
                cleaned.set()

    model = SlowModel()
    runtime = SkillTaxonomyRuntime(config=load_symphony_config(config), model=model)
    runtime.start_build(force=True)
    await asyncio.wait_for(entered.wait(), 2)
    disabled = deepcopy(config)
    disabled["symphony"]["retrieval"]["enabled"] = False
    other = SkillTaxonomyRuntime(config=load_symphony_config(disabled))
    result = await other.cancel()
    assert result["success"] and result["data"]["state"] == "cancelled"
    assert cleaned.is_set()
    assert path.read_bytes() == previous
    assert not model.closed


def test_installation_sources_are_keyed_by_capability_id():
    manager = SimpleNamespace(get_local_skills=lambda: [
        {"name": "Alpha display name", "dir_name": "alpha", "source": "local"},
    ], get_installed_plugins=lambda: [])
    assert skill_sources_from_manager(manager) == {"alpha": "local"}


@pytest.mark.asyncio
async def test_status_with_model_checks_identity_but_read_only_status_can_omit_it(tmp_path):
    config = load_symphony_config(config_for(tmp_path))
    write_skill(tmp_path / "skills", "alpha")
    first = SkillTaxonomyRuntime(config=config, model=Model())
    first.start_build()
    assert (await finished(first))["fresh"]
    changed_model = Model()
    changed_model.model_config.model_name = "different-model"
    changed = SkillTaxonomyRuntime(config=config, model=changed_model)
    assert not changed.status()["fresh"]
    assert changed.status()["model_identity_checked"]
    reader = SkillTaxonomyRuntime(config=config)
    assert reader.status()["fresh"]
    assert not reader.status()["model_identity_checked"]
    await first.cancel()


@pytest.mark.asyncio
async def test_immediate_queued_cancellation_never_starts_the_model(tmp_path):
    config = load_symphony_config(config_for(tmp_path))
    write_skill(tmp_path / "skills", "alpha")
    model = Model()
    runtime = SkillTaxonomyRuntime(config=config, model=model)
    started = runtime.start_build()
    assert started["data"]["build_id"]
    assert runtime.status()["build_id"] == started["data"]["build_id"]
    result = await runtime.cancel(build_id=started["data"]["build_id"])
    assert result["data"]["build_id"] == started["data"]["build_id"]
    assert result["success"]
    assert runtime.status()["status"] == "cancelled"
    assert model.calls == []
    assert not (tmp_path / "runtime" / "tree" / "index").exists()
    assert not model.closed


@pytest.mark.asyncio
async def test_manager_build_status_and_search_use_configured_global_collection(tmp_path, monkeypatch):
    from openjiuwen.symphony.tree_engine import TreeEngine
    from jiuwenswarm.common import config as common_config
    from jiuwenswarm.agents.harness.common.tools import skill_retrieval_toolkits as toolkits
    from jiuwenswarm.runtime.symphony import service
    from jiuwenswarm.server.runtime.skill.skill_manager import SkillManager

    bind = TreeEngine.bind_search

    def check_thread(self, **kwargs):
        with pytest.raises(RuntimeError):
            asyncio.get_running_loop()
        return bind(self, **kwargs)

    monkeypatch.setattr(TreeEngine, "bind_search", check_thread)
    config = config_for(tmp_path)
    config["symphony"]["orchestration"] = {"enabled": False}
    write_skill(tmp_path / "skills", "alpha", "Configured alpha")
    manager = SkillManager(workspace_dir=str(tmp_path))
    model = Model()
    monkeypatch.setattr(common_config, "get_config", lambda: config)
    monkeypatch.setattr(toolkits, "get_config", lambda: config)
    monkeypatch.setattr(service, "get_swarm_symphony_service", lambda: SimpleNamespace(
        runtime=lambda: SimpleNamespace(model=model),
    ))
    status = await manager.handle_skills_retrieval_status({})
    assert status["enabled"] and status["build_supported"]
    assert status["tool_name"] == "capability_search"
    assert status["installed_count"] == 1 and status["installed_enabled_count"] == 1
    started = await manager.handle_skills_retrieval_index_build({})
    assert started["success"] and started["background"] and started["build_id"]
    queued = await manager.handle_skills_retrieval_status({"build_id": started["build_id"]})
    assert queued["build_id"] == started["build_id"]
    completion = await finished(manager._skill_taxonomy_runtime())
    assert completion["status"] == "success", completion
    status = await manager.handle_skills_retrieval_status({})
    assert status["fresh"] and status["indexed_count"] == 1
    assert status["build_id"] == started["build_id"]
    assert status["core_build_id"] == status["version"]
    assert status["core_build_id"] and status["core_build_id"] != status["build_id"]
    assert model.loops == [asyncio.get_running_loop()]
    result = await manager.handle_skills_retrieval_search({"query": "Configured alpha"})
    assert result["success"] and "alpha" in result["result"]
    manager.set_skill_enabled("alpha", False)
    result = await manager.handle_skills_retrieval_search({"query": "Configured alpha"})
    assert result["success"] and "Configured alpha" not in result["result"]
    config["symphony"]["retrieval"]["enabled"] = False
    assert (await manager.handle_skills_retrieval_index_cancel({}))["success"]
    disabled_search = await manager.handle_skills_retrieval_search({"query": "alpha"})
    assert not disabled_search["success"]
    assert disabled_search["error_code"] == "skill_retrieval_disabled"
    assert not model.closed


@pytest.mark.asyncio
async def test_adapter_reload_cancels_old_artifact_root_and_waits_for_model_cleanup(tmp_path):
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter

    config = config_for(tmp_path)
    write_skill(tmp_path / "skills", "alpha")
    entered, cleaned = asyncio.Event(), asyncio.Event()

    class WaitingModel(Model):
        async def invoke(self, **kwargs):
            entered.set()
            try:
                await asyncio.sleep(60)
            finally:
                await asyncio.sleep(0.01)
                cleaned.set()

    model = WaitingModel()
    runtime = SkillTaxonomyRuntime(config=load_symphony_config(config), model=model)
    runtime.start_build()
    await asyncio.wait_for(entered.wait(), 2)
    previous = JiuWenSwarmDeepAdapter._skill_retrieval_build_profile(config)
    changed = deepcopy(config)
    changed["symphony"]["storage"]["artifact_root"] = str(tmp_path / "changed-runtime")
    adapter = object.__new__(JiuWenSwarmDeepAdapter)
    await adapter._cancel_skill_retrieval_build_after_reload(previous, changed)
    assert cleaned.is_set()
    assert runtime.status()["status"] == "cancelled"
    assert not (tmp_path / "runtime" / "tree" / "index").exists()
    assert not model.closed


@pytest.mark.asyncio
async def test_adapter_disabled_tools_are_closed_and_joined_during_cleanup(tmp_path):
    from unittest.mock import AsyncMock
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter

    config = config_for(tmp_path)
    root = tmp_path / "skills"
    write_skill(root, "alpha")
    toolkit = SkillRetrievalToolkit(skill_directories=[str(root)], config_base=config)
    adapter = object.__new__(JiuWenSwarmDeepAdapter)
    adapter._idle_eviction_task = None
    adapter._skill_retrieval_toolkit = toolkit
    adapter._skill_retrieval_environment = toolkit.environment
    adapter._skill_retrieval_tools = toolkit.get_tools()
    adapter._skill_retrieval_tools_registered = True
    adapter._skill_retrieval_tools_enabled_for_runtime = lambda *args: False
    adapter._sync_tool_group = lambda **kwargs: ([], False)
    adapter._drop_tool_names_from_runtime = lambda *args: None
    adapter._cleanup_adapter_resources = AsyncMock()
    adapter.close_moa_runtime = AsyncMock()
    adapter._sync_skill_retrieval_tools_for_runtime(config)
    assert adapter._skill_retrieval_toolkit is None
    with pytest.raises(RuntimeError, match="closed"):
        await toolkit.runtime.retrieval.search(operation="list")
    await adapter.cleanup()
    assert toolkit._close_task.done()
    assert adapter._retired_skill_retrieval_toolkits == []


@pytest.mark.asyncio
async def test_adapter_persisted_profile_roundtrip_keeps_v2_discovery_schema(tmp_path, monkeypatch):
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter

    config = config_for(tmp_path, context=10000)
    root = tmp_path / "skills"
    write_skill(root, "alpha")
    toolkit = SkillRetrievalToolkit(skill_directories=[str(root)], config_base=config, session_scope="persisted")
    profile_path = tmp_path / "profile.json"
    monkeypatch.setattr(JiuWenSwarmDeepAdapter, "_skill_retrieval_profile_path",
                        staticmethod(lambda session_id: profile_path))
    adapter = object.__new__(JiuWenSwarmDeepAdapter)
    adapter._skill_retrieval_toolkit = toolkit
    adapter._is_session_scoped_adapter = True
    adapter._skill_retrieval_session_enabled = True
    adapter._parent_session_id = "persisted"
    adapter._initial_skill_retrieval_model_name = "actual-model"
    adapter._skill_retrieval_context_model_name = "actual-model"
    adapter._skill_retrieval_context_window_tokens = 10000
    try:
        adapter._persist_skill_retrieval_session_profile()
        restored = JiuWenSwarmDeepAdapter._load_skill_retrieval_session_profile("persisted")
        assert restored["enabled"] and restored["schema_version"] == 2
        assert set(restored["settings"]) == {"prompt", "output", "use_existing_index"}
        assert restored["settings"]["prompt"]["context_window_tokens"] == 10000
        settings = restored["settings"]
        for invalid_settings in (
            {**settings, "enabled": True},
            {**settings, "index_build": {}},
            {key: value for key, value in settings.items() if key != "output"},
            {**settings, "prompt": {"context_window_tokens": 10000}},
            {**settings, "use_existing_index": "true"},
        ):
            assert not is_valid_skill_retrieval_session_profile({**restored, "settings": invalid_settings})
        changed = json.loads(profile_path.read_text())
        changed["schema_version"] = 1
        profile_path.write_text(json.dumps(changed))
        rejected = JiuWenSwarmDeepAdapter._load_skill_retrieval_session_profile("persisted")
        assert not rejected["enabled"]
        assert rejected["profile_recovery_error"] == "invalid_profile_schema"
    finally:
        await toolkit.aclose()


@pytest.mark.asyncio
async def test_same_host_wrapper_can_build_again_after_completed_runtime_is_closed(tmp_path):
    config = load_symphony_config(config_for(tmp_path))
    write_skill(tmp_path / "skills", "alpha")
    model = Model()
    runtime = SkillTaxonomyRuntime(config=config, model=model)
    runtime.start_build()
    assert (await finished(runtime))["status"] == "success"
    await runtime.cancel()
    runtime.start_build(force=True)
    assert (await finished(runtime))["status"] == "success"
    assert len(model.calls) == 2
    assert model.loops == [asyncio.get_running_loop()] * 2
    await runtime.cancel()
    assert not model.closed


@pytest.mark.asyncio
async def test_manual_fallback_build_works_when_graph_flow_and_index_consumption_are_disabled(tmp_path, monkeypatch):
    from jiuwenswarm.common import config as common_config
    from jiuwenswarm.runtime.symphony import service
    from jiuwenswarm.server.runtime.skill.skill_manager import SkillManager

    config = config_for(tmp_path)
    config["symphony"]["orchestration"] = {"enabled": False}
    config["symphony"]["retrieval"]["use_existing_index"] = False
    write_skill(tmp_path / "skills", "alpha")
    manager = SkillManager(workspace_dir=str(tmp_path))
    monkeypatch.setattr(common_config, "get_config", lambda: config)

    def no_model():
        raise ValueError("No model is configured")

    monkeypatch.setattr(service, "get_swarm_symphony_service", lambda: SimpleNamespace(runtime=no_model))
    status = await manager.handle_skills_retrieval_status({})
    assert status["enabled"] and not status["index_enabled"]
    assert status["build_supported"]
    assert (await manager.handle_skills_retrieval_index_build({}))["success"]
    runtime = manager._skill_taxonomy_runtime()
    assert (await finished(runtime))["status"] == "success"
    assert (tmp_path / "runtime" / "tree" / "index" / "tree_index.yaml").is_file()
    await runtime.cancel()


@pytest.mark.asyncio
async def test_deep_adapter_discovery_and_execution_share_workspace_skills_and_selected_mcp(tmp_path, monkeypatch):
    from jiuwenswarm.server.runtime.agent_adapter import interface_deep

    config = config_for(tmp_path, context=10000)
    catalog, workspace, overlay, hidden = (
        tmp_path / name for name in ("skills", "workspace-skills", "selected-mcp", "hidden-mcp")
    )
    for directory, identifier in (
        (catalog, "catalog-only"), (workspace, "installed"), (overlay, "selected"), (hidden, "hidden"),
    ):
        write_skill(directory, identifier)
    monkeypatch.setattr(interface_deep, "get_agent_skills_dir", lambda: workspace)
    adapter = object.__new__(interface_deep.JiuWenSwarmDeepAdapter)
    adapter._instance_overrides = {}
    adapter._config_base_cache = config
    adapter._is_session_scoped_adapter = True
    adapter._session_selected_mcp = {"chosen"}
    adapter._pending_skill_scan_mcp_names = set()
    adapter._skill_retrieval_toolkit = None
    adapter._skill_manager = SimpleNamespace(
        _mcp_skills_dirs=lambda: [{"name": "chosen", "dir": str(overlay)}, {"name": "hidden", "dir": str(hidden)}],
        list_execution_disabled_skills=lambda: [],
    )
    adapter._skill_retrieval_session_scope = lambda: "workspace-root"
    adapter._persist_skill_retrieval_session_profile = lambda: None
    adapter._skill_retrieval_tools_enabled_for_runtime = lambda *args: True
    toolkit = adapter._get_or_create_skill_retrieval_toolkit()
    try:
        assert adapter._skill_scan_dirs() == [str(workspace), str(overlay)]
        assert {item.worker_id for item in toolkit.current_records()} == {"installed", "selected"}
        rail = adapter._build_skill_rail({})
        assert rail.skills_dir == [str(workspace), str(overlay)]
    finally:
        await toolkit.aclose()


@pytest.mark.asyncio
async def test_team_discovery_execution_and_seed_recovery_share_workspace_skills(tmp_path, monkeypatch):
    from openjiuwen.agent_teams.rails.elements import TEAM_SKILL_USE
    from openjiuwen.agent_teams.skill.rail_spec import complete_declared_team_skill_rails
    from openjiuwen.agent_teams.schema.deep_agent_spec import DeepAgentSpec
    from jiuwenswarm.agents.swarm.context import SwarmBuildContext
    from jiuwenswarm.agents.swarm.config_specs import build_member_deep_agent_spec
    from jiuwenswarm.agents.swarm.providers.tools import build_skill_retrieval, skill_retrieval_toolkit_for_context
    from jiuwenswarm.agents.swarm.registry import register_swarm_providers

    config = config_for(tmp_path, context=10000)
    catalog, workspace = tmp_path / "skills", tmp_path / "workspace-skills"
    write_skill(catalog, "catalog-only")
    write_skill(workspace, "installed")
    state_file = workspace / "skills_state.json"
    monkeypatch.setattr("openjiuwen.agent_teams.skill.rail_spec.global_skills_dir", lambda: workspace)
    monkeypatch.setattr("jiuwenswarm.server.runtime.skill.skilldev.state_utils.get_state_file", lambda: state_file)
    ctx = SwarmBuildContext(config=config, global_skills_dir=str(workspace), team_id="team", member_name="member",
                            workspace=SimpleNamespace(root_path=str(tmp_path / "member")))
    assert ctx.global_skills_dir == str(workspace)
    seed = ctx.to_seed()
    restored = SwarmBuildContext.from_seed(seed, config=config, trajectory_span_processor=None)
    assert restored.global_skills_dir == str(workspace)
    toolkit = skill_retrieval_toolkit_for_context(ctx)
    try:
        assert {item.worker_id for item in toolkit.current_records()} == {"installed"}
        search, = build_skill_retrieval({}, ctx)
        assert search.card.name == "capability_search"
        result = await search.invoke({"type": "skill", "operation": "list"})
        assert result.detailed_output["observed_skill_ids"] == ["installed"]
        register_swarm_providers()
        spec = build_member_deep_agent_spec(config, "team", "teammate", DeepAgentSpec())
        rails = complete_declared_team_skill_rails(spec.rails, team_name="team", member_name="member", config_skills=[],
                                                   member_workspace_path=str(tmp_path / "member"))
        declared = next(rail for rail in rails if rail.type == TEAM_SKILL_USE)
        execution = declared.build(language="cn", context=ctx)
        assert execution.skills_dir == [str(workspace)]

        async def read_file(path, **kwargs):
            return SimpleNamespace(code=0, data=SimpleNamespace(content=Path(path).read_text()))

        execution.set_sys_operation(SimpleNamespace(fs=lambda: SimpleNamespace(read_file=read_file)))
        await execution.reload_skills()
        assert [item.name for item in execution.get_skills_for_session()] == ["installed"]
        state_file.write_text(json.dumps({
            "local_skills": [{"name": "installed", "source": "workspace-library"}],
            "skill_configs": {"installed": {"enabled": False}},
        }))
        assert toolkit.current_records() == ()
        result = await search.invoke({"type": "skill", "operation": "list"})
        assert result.detailed_output["observed_skill_ids"] == []
        await execution.reload_skills()
        assert execution.get_skills_for_session() == []
        state_file.write_text(json.dumps({
            "local_skills": [{"name": "installed", "source": "workspace-library"}],
        }))
        assert toolkit.current_records()[0].source == "workspace-library"
        await execution.reload_skills()
        assert [item.name for item in execution.get_skills_for_session()] == ["installed"]
    finally:
        await toolkit.aclose()


@pytest.mark.asyncio
async def test_manager_job_id_stays_stable_through_running_status_and_cancel(tmp_path, monkeypatch):
    from jiuwenswarm.common import config as common_config
    from jiuwenswarm.runtime.symphony import service
    from jiuwenswarm.server.runtime.skill.skill_manager import SkillManager

    config = config_for(tmp_path)
    write_skill(tmp_path / "skills", "alpha")
    entered, cleaned = asyncio.Event(), asyncio.Event()

    class WaitingModel(Model):
        async def invoke(self, **kwargs):
            entered.set()
            try:
                await asyncio.sleep(60)
            finally:
                await asyncio.sleep(0.01)
                cleaned.set()

    model = WaitingModel()
    monkeypatch.setattr(common_config, "get_config", lambda: config)
    monkeypatch.setattr(service, "get_swarm_symphony_service", lambda: SimpleNamespace(runtime=lambda: SimpleNamespace(model=model)))
    manager = SkillManager(workspace_dir=str(tmp_path))
    started = await manager.handle_skills_retrieval_index_build({})
    assert started["success"] and started["build_id"]
    await asyncio.wait_for(entered.wait(), 2)
    status = await manager.handle_skills_retrieval_status({"build_id": started["build_id"]})
    assert status["build_status"] == "running" and status["build_id"] == started["build_id"]
    assert status["core_build_id"] and status["core_build_id"] != status["build_id"]
    mismatch = await manager.handle_skills_retrieval_index_cancel({"build_id": "wrong-id"})
    assert not mismatch["success"] and not cleaned.is_set()
    cancelled = await manager.handle_skills_retrieval_index_cancel({"build_id": started["build_id"]})
    assert cancelled["success"] and cancelled["build_id"] == started["build_id"]
    assert cleaned.is_set()
    status = await manager.handle_skills_retrieval_status({"build_id": started["build_id"]})
    assert status["build_status"] == "cancelled" and status["build_id"] == started["build_id"]
    assert not model.closed


def test_explicit_library_state_is_read_only_and_default_install_semantics_are_preserved(tmp_path, monkeypatch):
    from jiuwenswarm.server.runtime.skill.skilldev import state_utils
    from jiuwenswarm.agents.harness.common.tools.skill_retrieval_toolkits import skill_sources_from_directories

    default, configured, missing = (tmp_path / name for name in ("default", "configured", "missing"))
    default.mkdir()
    configured.mkdir()
    (default / "skills_state.json").write_text(json.dumps({
        "local_skills": [{"name": "default-skill"}],
        "skill_configs": {"default-skill": {"enabled": False}, "uninstalled": {"enabled": False}},
    }))
    (configured / "skills_state.json").write_text(json.dumps({
        "local_skills": [{"name": "Display", "dir_name": "configured-skill", "source": "custom"}],
        "skill_configs": {"configured-skill": {"enabled": False}, "unregistered-skill": {"enabled": False}},
    }))
    monkeypatch.setattr(state_utils, "get_state_file", lambda: default / "skills_state.json")
    monkeypatch.setattr(paths, "get_agent_skills_dir", lambda: default)
    assert state_utils.load_execution_disabled_skills() == ["default-skill"]
    assert state_utils.load_execution_disabled_skills(skills_dir=configured) == ["configured-skill", "unregistered-skill"]
    assert skill_sources_from_directories([configured]) == {"configured-skill": "custom"}
    assert state_utils.load_execution_disabled_skills(skills_dir=missing) == []
    assert skill_sources_from_directories([missing]) == {}
    assert not missing.exists()


@pytest.mark.asyncio
async def test_manager_reads_disabled_state_and_sources_from_configured_root_not_install_workspace(tmp_path, monkeypatch):
    from jiuwenswarm.common import config as common_config
    from jiuwenswarm.server.runtime.skill.skill_manager import SkillManager

    config = config_for(tmp_path)
    root = tmp_path / "skills"
    write_skill(root, "configured")
    write_skill(root, "blocked")
    (root / "skills_state.json").write_text(json.dumps({
        "local_skills": [{"name": "Configured display", "dir_name": "configured", "source": "custom-library"}],
        "skill_configs": {"blocked": {"enabled": False}},
    }))
    legacy_workspace = tmp_path / "legacy-workspace"
    write_skill(legacy_workspace / "skills", "legacy")
    write_skill(legacy_workspace / "skills", "legacy-second")
    manager = SkillManager(workspace_dir=str(legacy_workspace))
    monkeypatch.setattr(common_config, "get_config", lambda: config)
    status = await manager.handle_skills_retrieval_status({})
    assert status["installed_count"] == 2 and status["installed_enabled_count"] == 1
    search = await manager.handle_skills_retrieval_search({"query": "blocked"})
    assert search["success"] and "blocked/SKILL.md" not in search["result"]
    runtime = manager._skill_taxonomy_runtime()
    assert runtime._sources() == {"configured": "custom-library"}
    assert runtime._disabled() == ["blocked"]
    config["symphony"]["retrieval"]["enabled"] = False
    disabled = await manager.handle_skills_retrieval_status({})
    assert not disabled["enabled"]
    assert disabled["installed_count"] == 1 and disabled["installed_enabled_count"] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("overlay_disabled", [True, False])
async def test_auto_build_never_publishes_session_overlay_denials_or_provenance(tmp_path, monkeypatch, overlay_disabled):
    from jiuwenswarm.server.runtime.agent_adapter import interface_deep
    from jiuwenswarm.runtime.symphony import service

    config = config_for(tmp_path)
    root, overlay = tmp_path / "skills", tmp_path / "overlay"
    write_skill(root, "alpha")
    write_skill(root, "beta")
    monkeypatch.setattr(interface_deep, "get_agent_skills_dir", lambda: root)
    write_skill(overlay, "alpha" if overlay_disabled else "overlay-only", "Overlay alpha")
    (overlay / "skills_state.json").write_text(json.dumps({
        "local_skills": [{"name": "alpha", "source": "session-overlay"}],
        "skill_configs": {"alpha": {"enabled": not overlay_disabled}},
    }))
    model = Model()
    monkeypatch.setattr(service, "get_swarm_symphony_service", lambda: SimpleNamespace(runtime=lambda: SimpleNamespace(model=model)))
    adapter = object.__new__(interface_deep.JiuWenSwarmDeepAdapter)
    adapter._instance_overrides = {}
    adapter._config_base_cache = config
    adapter._is_session_scoped_adapter = True
    adapter._session_selected_mcp = {"overlay"}
    adapter._pending_skill_scan_mcp_names = set()
    adapter._skill_retrieval_toolkit = None
    adapter._skill_manager = SimpleNamespace(_mcp_skills_dirs=lambda: [{"name": "overlay", "dir": str(overlay)}])
    adapter._skill_retrieval_session_scope = lambda: "overlap"
    adapter._persist_skill_retrieval_session_profile = lambda: None
    toolkit = adapter._get_or_create_skill_retrieval_toolkit()
    runtime = SkillTaxonomyRuntime(config=load_symphony_config(config))
    try:
        expected = {"beta"} if overlay_disabled else {"alpha", "beta", "overlay-only"}
        assert {item.worker_id for item in toolkit.current_records()} == expected
        assert toolkit.auto_build_result["success"]
        assert (await finished(runtime))["status"] == "success"
        manifest = json.loads((tmp_path / "runtime" / "tree" / "index" / "manifest.json").read_text())
        assert manifest["worker_ids"] == ["alpha", "beta"]
        assert runtime.status()["fresh"]
        assert len(model.calls) == 1
    finally:
        await toolkit.aclose()
        await runtime.cancel()


@pytest.mark.asyncio
async def test_auto_check_is_shared_and_drained_before_cancellation(tmp_path, monkeypatch):
    from openjiuwen.symphony.tree_engine import TreeEngine

    config = load_symphony_config(config_for(tmp_path))
    write_skill(tmp_path / "skills", "alpha")
    model = Model()
    runtime = SkillTaxonomyRuntime(config=config, model=model)
    started, release, exited = Event(), Event(), Event()
    checks = []

    def slow_status(self, **kwargs):
        checks.append(self)
        started.set()
        release.wait(3)
        exited.set()
        return {"fresh": False}

    monkeypatch.setattr(TreeEngine, "status", slow_status)
    first = runtime.start_build(only_if_stale=True)
    try:
        assert await asyncio.to_thread(started.wait, 1)
        assert not exited.is_set()
        other = SkillTaxonomyRuntime(config=config, model=model)
        assert other.start_build(only_if_stale=True)["data"] == first["data"]
        assert runtime.status()["stage"] == "checking"
        cancel = asyncio.create_task(runtime.cancel())
        await asyncio.sleep(0.02)
        assert not cancel.done()
        assert other.start_build(force=True)["error"]["code"] == "build_cancelling"
        assert len(checks) == 1
    finally:
        release.set()
    assert (await cancel)["success"]
    assert exited.is_set()
    assert not model.calls


@pytest.mark.asyncio
async def test_auto_check_skips_fresh_index_and_keeps_manual_force(tmp_path, monkeypatch):
    from openjiuwen.symphony.tree_engine import TreeEngine
    from jiuwenswarm.runtime.symphony.skill_retrieval.runtime import _JOBS

    config = load_symphony_config(config_for(tmp_path))
    write_skill(tmp_path / "skills", "alpha")
    model = Model()
    runtime = SkillTaxonomyRuntime(config=config, model=model)
    original = TreeEngine.status

    def status(self, **kwargs):
        with pytest.raises(RuntimeError):
            asyncio.get_running_loop()
        return original(self, **kwargs)

    monkeypatch.setattr(TreeEngine, "status", status)
    for auto, force, calls in ((True, False, 1), (True, False, 1), (False, True, 2)):
        runtime.start_build(only_if_stale=auto, force=force)
        result = await _JOBS[runtime.index_root].task
        assert result["success"], result
        assert len(model.calls) == calls
    await runtime.cancel()


@pytest.mark.asyncio
async def test_member_async_build_shares_one_scan_and_refreshes_visibility(tmp_path, monkeypatch):
    from openjiuwen.agent_teams.paths import configure_openjiuwen_home, reset_openjiuwen_home
    from openjiuwen.agent_teams.schema.blueprint import TeamAgentSpec
    from openjiuwen.harness.schema.deep_agent_spec import BuiltinToolSpec, DeepAgentSpec, RailSpec
    from openjiuwen.symphony.inventory import DirectoryInventory
    from jiuwenswarm.agents.harness.common.rails.skill_retrieval_prompt_rail import SkillRetrievalPromptRail
    from jiuwenswarm.agents.swarm.context import SwarmBuildContext
    from jiuwenswarm.agents.swarm.providers.member_rails import SKILL_RETRIEVAL_PROMPT
    from jiuwenswarm.agents.swarm.providers.tools import SKILL_RETRIEVAL
    from jiuwenswarm.agents.swarm.registry import register_swarm_providers

    register_swarm_providers()
    root = tmp_path / "skills"
    for index in range(32):
        write_skill(root, f"installed-{index}")
    config = config_for(tmp_path)
    ctx = SwarmBuildContext(config=config, global_skills_dir=str(root), team_id="research-team")
    spec = TeamAgentSpec(
        agents={"leader": DeepAgentSpec(
            rails=[RailSpec(type=SKILL_RETRIEVAL_PROMPT)],
            tools=[BuiltinToolSpec(type=SKILL_RETRIEVAL)],
        )},
        team_name=ctx.team_id, build_context=ctx,
    )
    state_file = root / "skills_state.json"
    monkeypatch.setattr("jiuwenswarm.server.runtime.skill.skilldev.state_utils.get_state_file", lambda: state_file)
    monkeypatch.setattr(SkillRetrievalToolkit, "_start_background_index_build", lambda self, generation=None: None)
    started, release = Event(), Event()
    scans = []
    original = DirectoryInventory._scan_source

    def scan(self, source):
        with pytest.raises(RuntimeError):
            asyncio.get_running_loop()
        scans.append(self)
        started.set()
        assert release.wait(3)
        return original(self, source)

    monkeypatch.setattr(DirectoryInventory, "_scan_source", scan)
    configure_openjiuwen_home(tmp_path / "home")
    toolkit = None
    try:
        build = asyncio.create_task(spec.build_async())
        try:
            assert await asyncio.to_thread(started.wait, 1)
            await asyncio.sleep(0.01)
            assert not build.done()
        finally:
            release.set()
        agent = await build
        native = agent.harness._native
        rail, = [item for item in (*native._pending_rails, *native._registered_rails)
                 if isinstance(item, SkillRetrievalPromptRail)]
        toolkit = rail._source_toolkit
        assert ctx.skill_retrieval_toolkit is None
        assert toolkit.candidate_scale == "large"
        assert toolkit.session_profile()["searchable_count"] == 32
        assert len(scans) == 1
        state_file.write_text(json.dumps({"skill_configs": {"installed-0": {"enabled": False}}}))
        result = await toolkit.runtime.retrieval.search(type="skill", query="installed-0")
        assert "installed-0" not in result.detailed_output["observed_skill_ids"]
        assert len(scans) == 2
    finally:
        release.set()
        if toolkit is not None:
            await toolkit.aclose()
        reset_openjiuwen_home()


@pytest.mark.asyncio
async def test_cancel_discovery_drains_binding_before_close(tmp_path, monkeypatch):
    from openjiuwen.symphony.tree_engine import TreeEngine

    started, release = Event(), Event()
    closed = []
    original = TreeEngine.bind_search
    close = TreeEngine.aclose

    def slow_bind(self, **kwargs):
        with pytest.raises(RuntimeError):
            asyncio.get_running_loop()
        started.set()
        assert release.wait(3)
        return original(self, **kwargs)

    async def track_close(self):
        closed.append(self)
        await close(self)

    monkeypatch.setattr(TreeEngine, "bind_search", slow_bind)
    monkeypatch.setattr(TreeEngine, "aclose", track_close)
    creation = asyncio.create_task(SkillRetrievalToolkit.create_async(
        lambda: SkillRetrievalToolkit(skill_directories=[str(tmp_path)], config_base=config_for(tmp_path)),
    ))
    try:
        assert await asyncio.to_thread(started.wait, 1)
        creation.cancel()
        await asyncio.sleep(0)
        creation.cancel()
        await asyncio.sleep(0.01)
        assert not creation.done()
        assert not closed
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await creation
    assert len(closed) == 1


@pytest.mark.asyncio
async def test_failed_auto_check_does_not_break_discovery_or_start_build(tmp_path, monkeypatch):
    from openjiuwen.symphony.tree_engine import TreeEngine
    from jiuwenswarm.runtime.symphony import service
    from jiuwenswarm.runtime.symphony.skill_retrieval.runtime import _JOBS

    root = tmp_path / "skills"
    write_skill(root, "alpha")
    config = config_for(tmp_path)
    model = Model()
    monkeypatch.setattr(service, "get_swarm_symphony_service", lambda: SimpleNamespace(
        runtime=lambda: SimpleNamespace(model=model),
    ))

    def unavailable(self, **kwargs):
        raise OSError("index unavailable")

    monkeypatch.setattr(TreeEngine, "status", unavailable)
    toolkit = await SkillRetrievalToolkit.create_async(
        lambda: SkillRetrievalToolkit(skill_directories=[str(root)], config_base=config),
        auto_build_index=True,
    )
    runtime = SkillTaxonomyRuntime(config=load_symphony_config(config))
    try:
        assert toolkit.auto_build_result["success"]
        job = _JOBS[runtime.index_root]
        assert not (await job.task)["success"]
        state = await asyncio.to_thread(runtime.status, build_id=toolkit.auto_build_result["data"]["build_id"])
        assert state["status"] == "failed" and "index unavailable" in state["error"]
        result = await toolkit.runtime.retrieval.search(type="skill", operation="list")
        assert result.detailed_output["observed_skill_ids"] == ["alpha"]
        assert not model.calls
    finally:
        await runtime.cancel()
        await toolkit.aclose()


@pytest.mark.asyncio
async def test_manual_force_during_freshness_check_runs_one_build(tmp_path, monkeypatch):
    from openjiuwen.symphony.tree_engine import TreeEngine
    from jiuwenswarm.runtime.symphony.skill_retrieval.runtime import _JOBS

    config = load_symphony_config(config_for(tmp_path))
    write_skill(tmp_path / "skills", "alpha")
    model = Model()
    runtime = SkillTaxonomyRuntime(config=config, model=model)
    started, release = Event(), Event()
    original = TreeEngine.status

    def slow_check(self, **kwargs):
        if not started.is_set():
            started.set()
            assert release.wait(3)
            return {"fresh": True, "status": "success"}
        return original(self, **kwargs)

    monkeypatch.setattr(TreeEngine, "status", slow_check)
    first = runtime.start_build(only_if_stale=True)
    try:
        assert await asyncio.to_thread(started.wait, 1)
        assert runtime.start_build(force=True)["data"]["build_id"] == first["data"]["build_id"]
        release.set()
        assert (await _JOBS[runtime.index_root].task)["success"]
        assert model.loops == [asyncio.get_running_loop()]
    finally:
        release.set()
        await runtime.cancel()


@pytest.mark.asyncio
async def test_force_after_core_entry_is_not_silently_accepted(tmp_path, monkeypatch):
    from openjiuwen.symphony.tree_engine import TreeEngine
    from jiuwenswarm.runtime.symphony.skill_retrieval.runtime import _JOBS

    entered, release = asyncio.Event(), asyncio.Event()
    original = TreeEngine.build

    async def delayed_build(self, **kwargs):
        entered.set()
        await release.wait()
        return await original(self, **kwargs)

    monkeypatch.setattr(TreeEngine, "build", delayed_build)
    write_skill(tmp_path / "skills", "alpha")
    runtime = SkillTaxonomyRuntime(config=load_symphony_config(config_for(tmp_path)), model=Model())
    first = runtime.start_build()
    try:
        await asyncio.wait_for(entered.wait(), 2)
        busy = runtime.start_build(force=True)
        assert not busy["success"] and busy["error"]["code"] == "build_in_progress"
        assert busy["data"]["build_id"] == first["data"]["build_id"]
    finally:
        release.set()
        await _JOBS[runtime.index_root].task
        await runtime.cancel()


@pytest.mark.asyncio
async def test_reload_during_discovery_invalidates_only_old_root(tmp_path, monkeypatch):
    from jiuwenswarm.runtime.symphony import service
    from jiuwenswarm.runtime.symphony.skill_retrieval.runtime import _JOBS

    started, release = Event(), Event()
    config = config_for(tmp_path)
    model = Model()
    monkeypatch.setattr(service, "get_swarm_symphony_service", lambda: SimpleNamespace(
        runtime=lambda: SimpleNamespace(model=model),
    ))
    root = tmp_path / "skills"
    write_skill(root, "alpha")
    runtime = SkillTaxonomyRuntime(config=load_symphony_config(config), model=model)

    def discover():
        started.set()
        assert release.wait(3)
        return SkillRetrievalToolkit(skill_directories=[str(root)], config_base=config)

    task = asyncio.create_task(SkillRetrievalToolkit.create_async(discover, auto_build_index=True))
    try:
        assert await asyncio.to_thread(started.wait, 2)
        await SkillTaxonomyRuntime.cancel_at(runtime.index_root)
    finally:
        release.set()
    toolkit = await task
    try:
        assert toolkit.auto_build_result["error"]["code"] == "build_invalidated"
        assert runtime.index_root not in _JOBS
        assert not model.calls
    finally:
        await toolkit.aclose()


@pytest.mark.asyncio
async def test_adapter_drops_late_discovery_after_reload(tmp_path, monkeypatch):
    from jiuwenswarm.server.runtime.agent_adapter.interface_deep import JiuWenSwarmDeepAdapter

    adapter = object.__new__(JiuWenSwarmDeepAdapter)
    adapter._skill_retrieval_toolkit = None
    config = config_for(tmp_path)
    previous = adapter._skill_retrieval_build_profile(config)
    changed = deepcopy(config)
    changed["symphony"]["retrieval"]["enabled"] = False
    started, release = Event(), Event()
    closed = asyncio.Event()
    scheduled = []

    async def close():
        closed.set()

    def discover(*, auto_build_index):
        assert not auto_build_index
        started.set()
        assert release.wait(3)
        return SimpleNamespace(aclose=close, schedule_auto_build=scheduled.append)

    monkeypatch.setattr(adapter, "_new_skill_retrieval_toolkit", discover)
    monkeypatch.setattr(adapter, "_skill_retrieval_tools_enabled_for_runtime", lambda cfg: True)
    task = asyncio.create_task(adapter._prepare_skill_retrieval_toolkit(config))
    try:
        assert await asyncio.to_thread(started.wait, 2)
        await adapter._cancel_skill_retrieval_build_after_reload(previous, changed)
    finally:
        release.set()
    await task
    assert closed.is_set() and not scheduled
    assert adapter._skill_retrieval_toolkit is None


@pytest.mark.asyncio
async def test_status_waits_for_first_artifact_marker_before_validating(tmp_path, monkeypatch):
    from openjiuwen.symphony.inventory import RuntimeStorage
    from openjiuwen.symphony.shared.fingerprint import _io as artifact_io
    from jiuwenswarm.common import config as common_config
    from jiuwenswarm.server.runtime.skill.skill_manager import SkillManager

    config = config_for(tmp_path)
    write_skill(tmp_path / "skills", "alpha")
    monkeypatch.setattr(common_config, "get_config", lambda: config)
    manager = SkillManager(workspace_dir=str(tmp_path))
    runtime = SkillTaxonomyRuntime(config=load_symphony_config(config), model=Model())
    publishing, observed, release = Event(), Event(), Event()
    replace, check = artifact_io.os.replace, RuntimeStorage.check

    def pause_publication(source, target):
        if Path(target) == tmp_path / "runtime" / "runtime.json":
            publishing.set()
            assert release.wait(5)
        return replace(source, target)

    def observe_check(self, *, write=False):
        try:
            return check(self, write=write)
        except ValueError:
            if not write:
                observed.set()
            raise

    monkeypatch.setattr(artifact_io.os, "replace", pause_publication)
    monkeypatch.setattr(RuntimeStorage, "check", observe_check)
    runtime.start_build()
    try:
        assert await asyncio.to_thread(publishing.wait, 2)
        poll = asyncio.create_task(manager.handle_skills_retrieval_status({}))
        try:
            assert await asyncio.to_thread(observed.wait, 2)
        finally:
            release.set()
        status = await poll
        assert status["installed_count"] == 1
        assert (await finished(runtime))["status"] == "success"
    finally:
        release.set()
        await runtime.cancel()
