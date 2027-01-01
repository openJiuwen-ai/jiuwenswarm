# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Immediate asset-scan notifications for skill install/update paths."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from jiuwenswarm.common import asset_scan
from jiuwenswarm.common.asset_scan import AssetScanService, ScanLedger
from jiuwenswarm.common.schema.agent import AgentRequest
from jiuwenswarm.common.schema.message import ReqMethod
from jiuwenswarm.server.runtime.skill import skill_manager as skill_manager_module
from jiuwenswarm.server.runtime.skill.skill_manager import SkillManager, SkillRpcError

try:
    from jiuwenswarm.server.runtime.agent_adapter.management_requests import (
        ManagementRequests,
    )
except ImportError:  # releases/0.2.10 keeps the method on JiuWenSwarm itself.
    ManagementRequests = None


def _write_skill(base: Path, name: str, *, kind: str = "") -> Path:
    skill_dir = base / name
    skill_dir.mkdir(parents=True, exist_ok=True)
    frontmatter = f"---\nname: {name}\ndescription: test\n"
    if kind:
        frontmatter += f"kind: {kind}\n"
    frontmatter += "---\n# body\n"
    (skill_dir / "SKILL.md").write_text(frontmatter, encoding="utf-8")
    return skill_dir


@pytest.fixture
def scan_triggers(monkeypatch):
    triggers: list[str] = []

    class _FakeService:
        def schedule_reconcile(self, trigger: str = "operation") -> None:
            triggers.append(trigger)

    monkeypatch.setattr(asset_scan, "get_scan_service", lambda: _FakeService())
    monkeypatch.setenv("JIUWENSWARM_RUNTIME_PROFILE", "agentos")
    return triggers


def test_notify_is_inert_without_agentos_and_when_scan_disabled(
    tmp_path: Path, monkeypatch
):
    called: list[str] = []
    monkeypatch.delenv("JIUWENSWARM_RUNTIME_PROFILE", raising=False)
    monkeypatch.setattr(asset_scan, "get_scan_service", lambda: called.append("get"))
    SkillManager._notify_asset_scan_operation()
    asset_scan.schedule_asset_scan_reconcile("operation")
    assert called == []

    ledger_dir = tmp_path / "disabled-ledger"
    svc = AssetScanService(
        ledger=ScanLedger(ledger_dir),
        roots_provider=lambda: [],
        config_resolver=lambda: SimpleNamespace(enabled=False),
        scanner=lambda *_: (_ for _ in ()).throw(AssertionError("must not scan")),
    )
    monkeypatch.setenv("JIUWENSWARM_RUNTIME_PROFILE", "agentos")
    monkeypatch.setattr(asset_scan, "get_scan_service", lambda: svc)
    asset_scan.schedule_asset_scan_reconcile("operation")
    assert svc._scheduled_task is None
    assert not ledger_dir.exists()


def test_builtin_skill_install_notifies_only_on_success(
    tmp_path: Path, monkeypatch, scan_triggers
):
    manager = SkillManager(workspace_dir=str(tmp_path / "ws"))
    builtin_root = tmp_path / "builtin_root"
    builtin_root.mkdir()
    src = _write_skill(tmp_path / "builtin_src", "builtin-demo")
    monkeypatch.setattr(
        skill_manager_module, "get_builtin_skills_dir", lambda: builtin_root
    )
    monkeypatch.setattr(
        manager,
        "_resolve_builtin_skill_source_dir",
        lambda name: src if name == "builtin-demo" else None,
    )
    monkeypatch.setattr(manager, "record_skill_installation", lambda **kwargs: None)
    monkeypatch.setattr(manager, "_refresh_agent_data_indexes", lambda: None)

    assert manager._install_builtin_skill_sync("builtin-demo")["success"] is True
    assert scan_triggers == ["operation"]

    assert manager._install_builtin_skill_sync("missing-builtin")["success"] is False
    assert scan_triggers == ["operation"]


@pytest.mark.asyncio
async def test_pack_member_install_notifies_only_on_success(
    tmp_path: Path, monkeypatch, scan_triggers
):
    manager = SkillManager(workspace_dir=str(tmp_path / "ws"))
    pack = _write_skill(manager._skills_dir, "demo-pack", kind="skillpack")
    backup = pack / "_member_backup" / "member-a"
    backup.mkdir(parents=True)
    (backup / "SKILL.md").write_text(
        "---\nname: member-a\ndescription: member\n---\n# a\n", encoding="utf-8"
    )
    monkeypatch.setattr(manager, "_register_unmanaged_local_skills", lambda: None)
    monkeypatch.setattr(manager, "_refresh_agent_data_indexes", lambda: None)

    restored = await manager.handle_skills_pack_member_install(
        {"pack": "demo-pack", "name": "member-a"}
    )
    assert restored["success"] is True
    assert scan_triggers == ["operation"]

    failed = await manager.handle_skills_pack_member_install(
        {"pack": "demo-pack", "name": "missing"}
    )
    assert failed["success"] is False
    assert scan_triggers == ["operation"]


def test_finalize_create_from_knowledge_notifies_only_on_success(
    tmp_path: Path, monkeypatch, scan_triggers
):
    manager = SkillManager(workspace_dir=str(tmp_path / "ws"))
    monkeypatch.setattr(manager, "_refresh_agent_data_indexes", lambda: None)
    skill_dir = _write_skill(tmp_path / "knowledge_out", "knowledge-skill")

    installed = manager.finalize_create_from_knowledge(
        skill_dir, existing_skill_names=set()
    )
    assert installed["success"] is True
    assert scan_triggers == ["operation"]

    duplicate = manager.finalize_create_from_knowledge(
        skill_dir, existing_skill_names={"knowledge-skill"}
    )
    assert duplicate["success"] is False
    assert scan_triggers == ["operation"]

    ws_dir = _write_skill(manager._skills_dir, "ws-skill")
    ws_installed = manager.finalize_create_from_knowledge(
        ws_dir, existing_skill_names=set()
    )
    assert ws_installed["success"] is True
    assert scan_triggers == ["operation", "operation"]


@pytest.mark.asyncio
async def test_evolution_save_notifies_only_on_success(
    tmp_path: Path, monkeypatch, scan_triggers
):
    manager = SkillManager(workspace_dir=str(tmp_path / "ws"))
    _write_skill(manager._skills_dir, "doc-skill")

    saved = await manager.handle_skills_evolution_save(
        {
            "name": "doc-skill",
            "entries": [{"id": "e1", "change": {"content": "remember"}}],
        }
    )
    assert saved["success"] is True
    assert scan_triggers == ["operation"]

    with pytest.raises(ValueError):
        await manager.handle_skills_evolution_save(
            {"name": "doc-skill", "entries": "not-a-list"}
        )
    assert scan_triggers == ["operation"]


class _FakeSkillManager:
    def __init__(self) -> None:
        self.notifies = 0
        self.writebacks = 0

    def _notify_asset_scan_operation(self) -> None:
        self.notifies += 1
        SkillManager._notify_asset_scan_operation()

    def copy_workspace_business_to_version(self, skill_dir, content_root) -> None:
        self.writebacks += 1


class _FakeAdapter:
    def __init__(self, fail: bool = False) -> None:
        self.fail = fail

    async def process_message_stream_impl(self, request, inputs):
        if self.fail:
            raise RuntimeError("rebuild failed")
        if False:
            yield None


class _FakeHost:
    def __init__(self, manager: _FakeSkillManager, adapter: _FakeAdapter) -> None:
        self._skill_manager = manager
        self._adapter = adapter
        self.refreshed = 0

    def _adapter_mode_for_request(self, request):
        return "agent"

    def _adapter_kwargs_for_request(self, request):
        return {"mode": "agent"}

    def _ensure_adapter(self, **kwargs):
        return self._adapter

    async def _build_inputs_async(self, request):
        return ({}, "", "")

    async def _refresh_skill_rails_after_change(self):
        self.refreshed += 1


def _rebuild_request() -> AgentRequest:
    return AgentRequest(
        request_id="req-rebuild",
        channel_id="web",
        session_id="sess-1",
        chat_id="chat-1",
        req_method=ReqMethod.SKILLS_REBUILD,
        params={},
        is_stream=True,
        timestamp=0,
        metadata={},
    )


def _rebuild_payload(tmp_path: Path) -> dict:
    return {
        "followup_prompt": "rebuild the skill",
        "skill_name": "doc-skill",
        "rebuild_target": {
            "skill_dir": str(tmp_path / "skill"),
            "content_root": str(tmp_path / "content"),
            "swap_workspace": False,
            "is_default": True,
        },
    }


def _load_rebuild_method_from_source():
    import ast
    import contextvars
    import re
    import shutil
    import tempfile
    import __future__

    source_path = (
        Path(__file__).resolve().parents[3]
        / "jiuwenswarm"
        / "server"
        / "runtime"
        / "agent_adapter"
        / "interface.py"
    )
    tree = ast.parse(source_path.read_text(encoding="utf-8"))
    node = next(
        item
        for item in ast.walk(tree)
        if isinstance(item, ast.AsyncFunctionDef)
        and item.name == "_run_skills_rebuild_followup"
    )
    namespace = {
        "Path": Path,
        "tempfile": tempfile,
        "shutil": shutil,
        "re": re,
        "AgentRequest": AgentRequest,
        "ReqMethod": ReqMethod,
        "SkillRpcError": SkillRpcError,
        "SKILLS_REBUILD_SILENT": contextvars.ContextVar(
            "SKILLS_REBUILD_SILENT", default=False
        ),
        "ARCHIVE_DIRNAME": ".archive",
    }
    module = ast.Module(body=[node], type_ignores=[])
    exec(
        compile(
            module, str(source_path), "exec", flags=__future__.annotations.compiler_flag
        ),
        namespace,
    )
    return namespace["_run_skills_rebuild_followup"]


def _run_rebuild(host: _FakeHost, request: AgentRequest, payload: dict):
    if ManagementRequests is not None:
        return ManagementRequests(host)._run_skills_rebuild_followup(request, payload)
    try:
        from jiuwenswarm.server.runtime.agent_adapter import (
            interface as interface_module,
        )
    except ImportError:
        return _load_rebuild_method_from_source()(host, request, payload)

    return interface_module.JiuWenSwarm._run_skills_rebuild_followup(
        host, request, payload
    )


@pytest.mark.asyncio
async def test_rebuild_writeback_notifies_only_on_success(
    tmp_path: Path, scan_triggers
):
    manager = _FakeSkillManager()
    host = _FakeHost(manager, _FakeAdapter(fail=False))
    request = _rebuild_request()
    await _run_rebuild(host, request, _rebuild_payload(tmp_path))
    assert manager.writebacks == 1
    assert host.refreshed == 1
    assert manager.notifies == 1
    assert scan_triggers == ["operation"]

    failing_host = _FakeHost(manager, _FakeAdapter(fail=True))
    with pytest.raises(RuntimeError):
        await _run_rebuild(failing_host, request, _rebuild_payload(tmp_path))
    assert manager.notifies == 1
    assert scan_triggers == ["operation"]

    with pytest.raises(SkillRpcError):
        await _run_rebuild(
            host, request, {**_rebuild_payload(tmp_path), "followup_prompt": ""}
        )
    assert manager.notifies == 1


@pytest.mark.asyncio
async def test_team_publish_notifies_only_on_success(
    tmp_path: Path, monkeypatch, scan_triggers
):
    manager = SkillManager(workspace_dir=str(tmp_path / "ws"))
    skill_dir = _write_skill(manager._skills_dir, "pub-skill")
    monkeypatch.setattr(
        manager,
        "_prepare_teamskills_publish_zip",
        lambda **kwargs: (lambda p: (p.write_bytes(b"zip"), p)[1])(
            tmp_path / "artifact.zip"
        ),
    )

    async def _publish_ok(**kwargs):
        return {"asset_id": "asset-1", "name": "pub-skill", "version": "1.0.0"}

    monkeypatch.setattr(manager, "_teamskills_hub_publish_request", _publish_ok)
    result = await manager.handle_skills_team_skills_hub_publish(
        {"path": str(skill_dir), "token": "tok", "version": "1.0.0"}
    )
    assert result["success"] is True
    assert scan_triggers == ["operation"]

    async def _publish_fail(**kwargs):
        raise RuntimeError("publish failed")

    monkeypatch.setattr(manager, "_teamskills_hub_publish_request", _publish_fail)
    failed = await manager.handle_skills_team_skills_hub_publish(
        {"path": str(skill_dir), "token": "tok", "version": "1.0.1"}
    )
    assert failed["success"] is False
    assert scan_triggers == ["operation"]
