from __future__ import annotations

import importlib.util
from types import SimpleNamespace

import pytest


if importlib.util.find_spec("jiuwenswarm.common.rea_setup") is None:
    pytest.skip(
        "rea_setup is delivered by the preceding backend PR",
        allow_module_level=True,
    )

from jiuwenswarm.gateway.channel_manager.web import rea_setup_handlers


def test_base_steps_do_not_include_enhanced_components() -> None:
    steps = rea_setup_handlers._base_steps()

    assert [step["id"] for step in steps] == [
        "node_npx",
        "rea_package",
        "write_config",
        "verify_mcp",
        "final_scan",
    ]
    assert not any(step["id"].startswith("component_") for step in steps)
    assert all(
        step["expected_seconds_min"] <= step["expected_seconds_max"]
        for step in steps
    )


def test_enhanced_steps_include_dependency_detail_and_theoretical_time() -> None:
    plan = [
        {
            "id": "java",
            "label": "Java",
            "install_mode": "managed",
            "auto_install": True,
        },
        {
            "id": "ghidra",
            "label": "Ghidra",
            "install_mode": "managed",
            "auto_install": True,
        },
        {
            "id": "jadx",
            "label": "JADX",
            "install_mode": "managed",
            "auto_install": True,
        },
        {
            "id": "ida",
            "label": "IDA",
            "install_mode": "manual_license",
            "auto_install": False,
        },
        {
            "id": "pwntools",
            "label": "pwntools",
            "install_mode": "python_venv",
            "auto_install": True,
        },
        {
            "id": "gdb",
            "label": "GDB",
            "install_mode": "system",
            "auto_install": False,
        },
    ]

    steps = rea_setup_handlers._enhanced_steps(plan)
    ids = {step["id"] for step in steps}

    assert "enhanced_plan" in ids
    assert "component_java_download" in ids
    assert "component_ghidra_download" in ids
    assert "component_jadx_verified" in ids
    assert "component_pwntools_download" in ids
    assert "component_pwntools_verified" in ids
    assert not any(step_id.startswith("component_ida_") for step_id in ids)
    assert not any(step_id.startswith("component_gdb_") for step_id in ids)
    ghidra_download = next(step for step in steps if step["id"] == "component_ghidra_download")
    assert ghidra_download["expected_seconds_min"] == 120
    assert ghidra_download["expected_seconds_max"] == 2400


def test_transition_steps_marks_running_and_completed_phases() -> None:
    plan = [
        {
            "id": "jadx",
            "label": "JADX",
            "install_mode": "managed",
            "auto_install": True,
        }
    ]
    job = {
        "kind": "enhanced",
        "steps": rea_setup_handlers._enhanced_steps(plan),
        "current_step_id": None,
    }

    rea_setup_handlers._transition_steps(job, "enhanced_plan", "planning", None)
    rea_setup_handlers._transition_steps(
        job,
        "component_jadx_download",
        "downloading",
        {
            "phase": "downloading",
            "downloaded_bytes": 4,
            "total_bytes": 8,
            "bytes_per_second": 2,
            "eta_seconds": 2,
        },
    )

    steps = {step["id"]: step for step in job["steps"]}
    assert steps["enhanced_plan"]["status"] == "succeeded"
    assert steps["component_jadx_planning"]["status"] == "succeeded"
    assert steps["component_jadx_download"]["status"] == "running"
    assert job["current_step_id"] == "component_jadx_download"


def test_parallel_component_failure_survives_final_scan(monkeypatch) -> None:
    plan = [
        {"id": name, "auto_install": True, "install_mode": "managed"}
        for name in ("java", "adb")
    ]
    job = {"kind": "enhanced", "steps": rea_setup_handlers._enhanced_steps(plan)}
    monkeypatch.setitem(rea_setup_handlers._JOBS, "parallel", job)
    steps = {step["id"]: step for step in job["steps"]}

    def progress(stage: str) -> None:
        rea_setup_handlers._update_progress("parallel", stage, 50, stage)

    progress("enhanced_plan")
    progress("component_java_download")
    progress("component_adb_connect")
    download = steps["component_java_download"]
    assert download["status"] == "running"
    assert download["finished_at"] is None
    assert steps["component_adb_planning"]["status"] == "succeeded"

    progress("component_java_download")
    progress("component_java_failed")
    assert download["status"] == "failed"
    assert download["finished_at"] is not None
    assert job["current_step_id"] == download["id"]
    assert steps["component_java_connect"]["status"] == "succeeded"
    for phase in ("verify", "install", "verified"):
        assert steps[f"component_java_{phase}"]["status"] == "skipped"
    assert steps["component_adb_connect"]["status"] == "running"

    # The worker and the collector can both report the same failure.
    failed = download.copy()
    progress("component_java_failed")
    progress("component_adb_download")
    progress("component_adb_complete")
    progress("enhanced_scan")
    progress("verifying_mcp")
    rea_setup_handlers._finish_steps("parallel", ok=True)
    assert download == failed
    assert steps["component_java_verified"]["status"] == "skipped"
    assert steps["component_adb_download"]["status"] == "succeeded"
    assert steps["enhanced_scan"]["status"] == "succeeded"


@pytest.mark.parametrize("phase", ["cached", "complete", "skipped"])
def test_component_terminal_event_preserves_parallel_verification(phase: str) -> None:
    plan = [
        {"id": name, "auto_install": True, "install_mode": "managed"}
        for name in ("java", "adb")
    ]
    job = {"kind": "enhanced", "steps": rea_setup_handlers._enhanced_steps(plan)}
    steps = {step["id"]: step for step in job["steps"]}
    rea_setup_handlers._transition_steps(job, "component_java_verified", "probe", None)
    rea_setup_handlers._transition_steps(job, f"component_adb_{phase}", phase, None)

    assert steps["component_java_verified"]["status"] == "running"
    if phase == "skipped":
        assert steps["component_adb_verified"]["status"] == "skipped"
    else:
        expected = "skipped" if phase == "cached" else "succeeded"
        assert steps["component_adb_download"]["status"] == expected
        assert steps["component_adb_verified"]["status"] == "succeeded"

    rea_setup_handlers._transition_steps(job, "enhanced_scan", "scan", None)
    assert steps["component_java_verified"]["status"] == "succeeded"
    assert steps["enhanced_scan"]["status"] == "running"


def test_component_probe_failure_after_install_preserves_download() -> None:
    plan = [{"id": "java", "auto_install": True, "install_mode": "managed"}]
    job = {"kind": "enhanced", "steps": rea_setup_handlers._enhanced_steps(plan)}
    for phase in ("download", "install", "complete", "failed"):
        rea_setup_handlers._transition_steps(job, f"component_java_{phase}", phase, None)

    steps = {step["id"]: step for step in job["steps"]}
    assert steps["component_java_download"]["status"] == "succeeded"
    assert steps["component_java_install"]["status"] == "succeeded"
    assert steps["component_java_verified"]["status"] == "failed"


def test_parallel_component_progress_never_moves_backwards() -> None:
    job = {
        "job_id": "job-1",
        "kind": "enhanced",
        "status": "running",
        "percent": 45,
        "steps": rea_setup_handlers._enhanced_steps(
            [
                {
                    "id": "java",
                    "label": "Java",
                    "install_mode": "managed",
                    "auto_install": True,
                },
                {
                    "id": "adb",
                    "label": "ADB",
                    "install_mode": "managed",
                    "auto_install": True,
                },
            ]
        ),
        "current_step_id": None,
        "updated_at": 1,
    }
    rea_setup_handlers._JOBS["job-1"] = job

    rea_setup_handlers._update_progress(
        "job-1",
        "component_adb_download",
        24,
        "ADB downloading",
        {
            "phase": "downloading",
            "component_result": {
                "id": "adb",
                "state": "installed",
                "ok": True,
                "verified": True,
            },
        },
    )

    assert rea_setup_handlers._JOBS["job-1"]["percent"] == 45
    assert rea_setup_handlers._JOBS["job-1"]["component_results"]["adb"]["verified"] is True
    rea_setup_handlers._JOBS.pop("job-1", None)


async def test_cancel_handler_requests_cooperative_cancellation() -> None:
    class FakeChannel:
        def __init__(self) -> None:
            self.methods = {}
            self.response = None

        def register_method(self, name, handler) -> None:
            self.methods[name] = handler

        async def send_response(self, _ws, _req_id, **kwargs) -> None:
            self.response = kwargs

    channel = FakeChannel()
    rea_setup_handlers.register_rea_setup_handlers(channel)
    job = rea_setup_handlers._create_job(
        kind="base",
        steps=rea_setup_handlers._base_steps(),
    )
    job_id = job["job_id"]

    await channel.methods["rea.setup.cancel"](object(), "req-1", {"job_id": job_id}, "sess")

    assert channel.response["ok"] is True
    assert rea_setup_handlers._JOB_CANCEL_EVENTS[job_id].is_set()

    rea_setup_handlers._JOBS.pop(job_id, None)
    rea_setup_handlers._JOB_CANCEL_EVENTS.pop(job_id, None)


async def test_open_component_handler_requires_id_and_forwards(monkeypatch) -> None:
    class FakeChannel:
        def __init__(self) -> None:
            self.methods = {}
            self.response = None

        def register_method(self, name, handler) -> None:
            self.methods[name] = handler

        async def send_response(self, _ws, _req_id, **kwargs) -> None:
            self.response = kwargs

    opened = []
    monkeypatch.setattr(
        rea_setup_handlers,
        "open_rea_component",
        lambda component_id: opened.append(component_id) or {
            "opened": True,
            "component_id": component_id,
            "path": "/Applications/Hopper Disassembler.app",
        },
    )
    channel = FakeChannel()
    rea_setup_handlers.register_rea_setup_handlers(channel)

    await channel.methods["rea.component.open"](object(), "req-bad", {}, "sess")
    assert channel.response == {
        "ok": False,
        "error": "id is required",
        "code": "BAD_REQUEST",
    }

    await channel.methods["rea.component.open"](
        object(),
        "req-open",
        {"id": "hopper"},
        "sess",
    )
    assert opened == ["hopper"]
    assert channel.response["ok"] is True
    assert channel.response["payload"]["opened"] is True


async def test_base_status_scope_skips_enhanced_inventory(monkeypatch) -> None:
    class FakeChannel:
        def __init__(self) -> None:
            self.methods = {}
            self.response = None

        def register_method(self, name, handler) -> None:
            self.methods[name] = handler

        async def send_response(self, _ws, _req_id, **kwargs) -> None:
            self.response = kwargs

    calls = {}

    def fake_scan(**kwargs):
        calls.update(kwargs)
        return {
            "ready": True,
            "base": [],
            "enhanced": [],
            "enhanced_plan": [],
            "capability_cards": [],
        }

    async def fake_verify(*_args, **_kwargs):
        return {"ok": True, "tool_count": 207, "error": None}

    async def fail_attach(_scan, _verification):
        raise AssertionError("base detection must not build enhanced capability cards")

    monkeypatch.setattr(rea_setup_handlers, "scan_rea_setup", fake_scan)
    monkeypatch.setattr(rea_setup_handlers, "_verify_rea_mcp", fake_verify)
    monkeypatch.setattr(rea_setup_handlers, "_attach_capability_cards", fail_attach)

    channel = FakeChannel()
    rea_setup_handlers.register_rea_setup_handlers(channel)
    await channel.methods["rea.status.get"](
        object(),
        "req-base",
        {"scope": "base"},
        "sess",
    )

    assert calls["include_enhanced"] is False
    assert channel.response["payload"]["capability_cards"] == []


async def test_status_skips_mcp_verification_when_base_is_not_ready(monkeypatch) -> None:
    class FakeChannel:
        def __init__(self) -> None:
            self.methods = {}
            self.response = None

        def register_method(self, name, handler) -> None:
            self.methods[name] = handler

        async def send_response(self, _ws, _req_id, **kwargs) -> None:
            self.response = kwargs

    async def fail_verify(*_args, **_kwargs):
        raise AssertionError("MCP verification must wait until the base environment is ready")

    monkeypatch.setattr(
        rea_setup_handlers,
        "scan_rea_setup",
        lambda **_kwargs: {
            "ready": False,
            "base": [],
            "enhanced": [],
            "enhanced_plan": [],
        },
    )
    monkeypatch.setattr(rea_setup_handlers, "_verify_rea_mcp", fail_verify)

    channel = FakeChannel()
    rea_setup_handlers.register_rea_setup_handlers(channel)
    await channel.methods["rea.status.get"](
        object(),
        "req-base-missing",
        {"scope": "all"},
        "sess",
    )

    assert channel.response["ok"] is True
    assert channel.response["payload"]["ready"] is False
    assert channel.response["payload"]["capability_cards"] == []
    assert channel.response["payload"]["rea_inventory_diagnostics"] == {
        "error": "REA base environment is not ready"
    }


async def test_status_handler_forwards_explicit_hopper_probe(monkeypatch) -> None:
    class FakeChannel:
        def __init__(self) -> None:
            self.methods = {}
            self.response = None

        def register_method(self, name, handler) -> None:
            self.methods[name] = handler

        async def send_response(self, _ws, _req_id, **kwargs) -> None:
            self.response = kwargs

    probed = []

    async def fake_verify(*_args, **kwargs):
        probed.append(kwargs.get("probe_hopper"))
        return {"ok": True, "tool_count": 229, "error": None}

    monkeypatch.setattr(
        rea_setup_handlers,
        "persist_detected_component_env",
        lambda component_id: probed.append(component_id) or {},
    )
    monkeypatch.setattr(rea_setup_handlers, "scan_rea_setup", lambda **_kwargs: {
        "ready": True,
        "base": [],
        "enhanced": [],
        "enhanced_plan": [],
    })
    monkeypatch.setattr(rea_setup_handlers, "_verify_rea_mcp", fake_verify)

    channel = FakeChannel()
    rea_setup_handlers.register_rea_setup_handlers(channel)
    await channel.methods["rea.status.get"](
        object(),
        "req-probe",
        {"scope": "base", "probe_hopper": True},
        "sess",
    )

    assert probed == ["hopper", True]
    assert channel.response["ok"] is True


async def test_attach_capability_cards_keeps_hopper_readiness(monkeypatch) -> None:
    monkeypatch.setattr(
        rea_setup_handlers,
        "build_capability_cards",
        lambda *_args, **_kwargs: ([], {"inventory_contract_ok": True}),
    )

    scan = await rea_setup_handlers._attach_capability_cards(
        {},
        {
            "inventory": {"binary_session": {}, "tools": []},
            "hopper_ready": True,
            "hopper_probe_error": None,
        },
    )

    assert scan["rea_inventory_diagnostics"]["hopper_ready"] is True
    assert scan["rea_inventory_diagnostics"]["hopper_probe_error"] is None


async def test_verify_rea_mcp_downgrades_state_when_probe_returns_no_tools(
    monkeypatch,
) -> None:
    record = {"command": "node", "args": ["npx", "rea", "mcp"]}
    marks = []

    monkeypatch.setattr(
        rea_setup_handlers,
        "rea_mcp_record",
        lambda _workspace: record,
    )
    monkeypatch.setattr(
        rea_setup_handlers,
        "probe_rea_mcp_inventory",
        lambda _record: {"tools": []},
    )
    monkeypatch.setattr(
        rea_setup_handlers,
        "mark_rea_mcp_state",
        lambda *args, **kwargs: marks.append((args, kwargs)),
    )

    result = await rea_setup_handlers._verify_rea_mcp()

    assert result["ok"] is False
    assert marks == [(("registered", None), {})]


async def test_verify_rea_mcp_downgrades_state_when_probe_fails(monkeypatch) -> None:
    record = {"command": "node", "args": ["npx", "rea", "mcp"]}
    marks = []

    monkeypatch.setattr(
        rea_setup_handlers,
        "rea_mcp_record",
        lambda _workspace: record,
    )

    def fail_probe(_record, **_kwargs):
        raise RuntimeError("probe failed")

    monkeypatch.setattr(
        rea_setup_handlers,
        "probe_rea_mcp_inventory",
        fail_probe,
    )
    monkeypatch.setattr(
        rea_setup_handlers,
        "mark_rea_mcp_state",
        lambda *args, **kwargs: marks.append((args, kwargs)),
    )

    result = await rea_setup_handlers._verify_rea_mcp()

    assert result == {"ok": False, "tool_count": 0, "error": "probe failed"}
    assert marks == [(("registered", None), {})]


async def test_base_status_rescans_after_mcp_verification_fails(monkeypatch) -> None:
    class FakeChannel:
        def __init__(self) -> None:
            self.methods = {}
            self.response = None

        def register_method(self, name, handler) -> None:
            self.methods[name] = handler

        async def send_response(self, _ws, _req_id, **kwargs) -> None:
            self.response = kwargs

    scans = []

    def fake_scan(**kwargs):
        scans.append(kwargs)
        return {
            "ready": len(scans) == 1,
            "base": [],
            "enhanced": [],
            "enhanced_plan": [],
            "capability_cards": [],
        }

    async def failed_verify(*_args, **_kwargs):
        return {"ok": False, "tool_count": 0, "error": "probe failed"}

    monkeypatch.setattr(rea_setup_handlers, "scan_rea_setup", fake_scan)
    monkeypatch.setattr(rea_setup_handlers, "_verify_rea_mcp", failed_verify)

    channel = FakeChannel()
    rea_setup_handlers.register_rea_setup_handlers(channel)
    await channel.methods["rea.status.get"](
        object(),
        "req-base",
        {"scope": "base"},
        "sess",
    )

    assert len(scans) == 2
    assert channel.response["ok"] is True
    assert channel.response["payload"]["ready"] is False


async def test_base_install_runs_hopper_detection_after_reload(monkeypatch) -> None:
    import sys

    job = rea_setup_handlers._create_job(
        kind="base",
        steps=rea_setup_handlers._base_steps(),
    )
    job_id = job["job_id"]
    verification_probes: list[bool] = []
    persisted_components: list[str] = []

    def fake_install(**_kwargs):
        return {"ready": True}

    async def fake_verify(**kwargs):
        verification_probes.append(bool(kwargs.get("probe_hopper")))
        return {
            "ok": True,
            "tool_count": 229,
            "inventory": {},
            "hopper_ready": True,
            "hopper_probe_error": None,
        }

    def fake_scan():
        return {"ready": True}

    async def fake_attach(scan, verification):
        return {
            **scan,
            "capability_cards": [
                {
                    "id": "hopper",
                    "state": (
                        "available"
                        if verification.get("hopper_ready") is True
                        else "not_installed"
                    ),
                }
            ],
            "rea_inventory_diagnostics": {
                "hopper_ready": verification.get("hopper_ready"),
                "hopper_probe_error": verification.get("hopper_probe_error"),
            },
        }

    monkeypatch.setattr(rea_setup_handlers, "install_rea_base", fake_install)
    monkeypatch.setattr(
        rea_setup_handlers,
        "persist_detected_component_env",
        lambda component_id: persisted_components.append(component_id),
    )
    monkeypatch.setattr(
        rea_setup_handlers,
        "_reload_and_verify_rea_mcp",
        fake_verify,
    )
    monkeypatch.setattr(rea_setup_handlers, "scan_rea_setup", fake_scan)
    monkeypatch.setattr(
        rea_setup_handlers,
        "_attach_capability_cards",
        fake_attach,
    )

    await rea_setup_handlers._run_base_job(job_id)

    payload = rea_setup_handlers._job_payload(job_id)
    assert verification_probes == [True]
    assert persisted_components == (["hopper"] if sys.platform == "darwin" else [])
    assert payload["status"] == "succeeded"
    assert payload["result"]["scan"]["capability_cards"][0]["state"] == "available"
    assert payload["result"]["rea_inventory_diagnostics"]["hopper_ready"] is True

    rea_setup_handlers._JOBS.pop(job_id, None)
    rea_setup_handlers._JOB_CANCEL_EVENTS.pop(job_id, None)


async def test_verify_rea_mcp_uses_agentserver_live_inventory(monkeypatch) -> None:
    record = {"command": "node", "args": ["npx", "rea", "mcp"]}
    marks = []
    requests = []
    binary_session = {
        "tool_availability": {
            "groups": [
                {
                    "surface": "session",
                    "names": ["binary_session"],
                    "available": True,
                    "reason": "available",
                }
            ]
        }
    }

    monkeypatch.setattr(
        rea_setup_handlers,
        "rea_mcp_record",
        lambda _workspace: record,
    )
    monkeypatch.setattr(
        rea_setup_handlers,
        "probe_rea_mcp_inventory",
        lambda _record: (_ for _ in ()).throw(
            AssertionError("live verification must not start a temporary MCP")
        ),
    )
    monkeypatch.setattr(
        rea_setup_handlers,
        "mark_rea_mcp_state",
        lambda *args, **kwargs: marks.append((args, kwargs)),
    )

    async def fake_request(_services, _channel, params, **_kwargs):
        requests.append(params)
        return True, {
            "tools": [{"name": "binary_session"}],
            "binary_session_result": {
                "structuredContent": {"result": binary_session},
            },
        }

    monkeypatch.setattr(rea_setup_handlers, "_request_agent_mcp", fake_request)

    result = await rea_setup_handlers._verify_rea_mcp(
        services=SimpleNamespace(agent_client=object()),
        channel=SimpleNamespace(channel_id="web"),
    )

    assert result["ok"] is True
    assert result["tool_count"] == 1
    assert result["inventory"]["binary_session"] == binary_session
    assert requests == [{"action": "inspect_inventory", "name": "rea"}]
    assert marks == [(("connected", None), {"tool_count": 1})]


async def test_detected_component_ids_prefer_live_capability_cards(monkeypatch) -> None:
    async def fake_verify(**_kwargs):
        return {
            "ok": True,
            "tool_count": 229,
            "inventory": {"tools": [], "binary_session": {}},
        }

    def fake_scan():
        return {
            "enhanced": [
                {"id": "ghidra", "available": False},
                {"id": "java", "available": True},
            ]
        }

    async def fake_attach(_scan, _verification):
        return {
            "enhanced": [
                {"id": "ghidra", "available": False},
                {"id": "java", "available": True},
            ],
            "capability_cards": [
                {
                    "members": [
                        {"id": "cutter", "kind": "component", "state": "available"},
                        {"id": "frida", "kind": "tool_group", "state": "available"},
                    ]
                }
            ],
        }

    monkeypatch.setattr(rea_setup_handlers, "_verify_rea_mcp", fake_verify)
    monkeypatch.setattr(rea_setup_handlers, "scan_rea_setup", fake_scan)
    monkeypatch.setattr(rea_setup_handlers, "_attach_capability_cards", fake_attach)

    assert await rea_setup_handlers._detected_available_component_ids() == [
        "cutter",
        "java",
    ]


async def test_enhanced_cancel_during_final_verification_wins(
    monkeypatch,
) -> None:
    job = rea_setup_handlers._create_job(
        kind="enhanced",
        steps=rea_setup_handlers._enhanced_steps([]),
    )
    job_id = job["job_id"]
    scans = []

    async def fake_available(**_kwargs):
        return []

    def fake_install(**_kwargs):
        return {
            "plan": [],
            "results": [],
            "summary": {},
        }

    async def cancel_during_verify(**kwargs):
        assert kwargs["probe_hopper"] is True
        rea_setup_handlers._JOB_CANCEL_EVENTS[job_id].set()
        return {"ok": True, "tool_count": 229}

    def fake_scan(*_args, **_kwargs):
        scans.append(True)
        return {"ready": True}

    async def fake_attach(scan, _verification):
        return {
            **scan,
            "capability_cards": [{"id": "android", "state": "partial"}],
            "rea_inventory_diagnostics": {"tool_count": 229},
        }

    monkeypatch.setattr(
        rea_setup_handlers,
        "_detected_available_component_ids",
        fake_available,
    )
    monkeypatch.setattr(
        rea_setup_handlers,
        "install_enhanced_components",
        fake_install,
    )
    monkeypatch.setattr(
        rea_setup_handlers,
        "_reload_and_verify_rea_mcp",
        cancel_during_verify,
    )
    monkeypatch.setattr(rea_setup_handlers, "scan_rea_setup", fake_scan)
    monkeypatch.setattr(
        rea_setup_handlers,
        "_attach_capability_cards",
        fake_attach,
    )

    await rea_setup_handlers._run_enhanced_job(job_id, None)

    payload = rea_setup_handlers._job_payload(job_id)
    assert payload["status"] == "cancelled"
    assert payload["result"]["cancelled"] is True
    assert scans == [True]
    assert payload["result"]["scan"]["capability_cards"][0]["state"] == "partial"

    rea_setup_handlers._JOBS.pop(job_id, None)
    rea_setup_handlers._JOB_CANCEL_EVENTS.pop(job_id, None)


async def test_enhanced_cancel_before_verification_refreshes_cards(
    monkeypatch,
) -> None:
    job = rea_setup_handlers._create_job(
        kind="enhanced",
        steps=rea_setup_handlers._enhanced_steps([]),
    )
    job_id = job["job_id"]
    verification_probes: list[bool] = []

    async def fake_available(**_kwargs):
        return []

    def fake_install(**_kwargs):
        rea_setup_handlers._JOB_CANCEL_EVENTS[job_id].set()
        return {"plan": [], "results": [], "summary": {}}

    async def fake_verify(**kwargs):
        verification_probes.append(bool(kwargs.get("probe_hopper")))
        return {"ok": True, "tool_count": 229}

    def fake_scan():
        return {"ready": True}

    async def fake_attach(scan, _verification):
        return {
            **scan,
            "capability_cards": [{"id": "android", "state": "partial"}],
            "rea_inventory_diagnostics": {"tool_count": 229},
        }

    monkeypatch.setattr(
        rea_setup_handlers,
        "_detected_available_component_ids",
        fake_available,
    )
    monkeypatch.setattr(
        rea_setup_handlers,
        "install_enhanced_components",
        fake_install,
    )
    monkeypatch.setattr(
        rea_setup_handlers,
        "_reload_and_verify_rea_mcp",
        fake_verify,
    )
    monkeypatch.setattr(rea_setup_handlers, "scan_rea_setup", fake_scan)
    monkeypatch.setattr(
        rea_setup_handlers,
        "_attach_capability_cards",
        fake_attach,
    )

    await rea_setup_handlers._run_enhanced_job(job_id, None)

    payload = rea_setup_handlers._job_payload(job_id)
    assert payload["status"] == "cancelled"
    assert verification_probes == [False]
    assert payload["result"]["scan"]["capability_cards"][0]["state"] == "partial"

    rea_setup_handlers._JOBS.pop(job_id, None)
    rea_setup_handlers._JOB_CANCEL_EVENTS.pop(job_id, None)
