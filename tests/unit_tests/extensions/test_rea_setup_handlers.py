from __future__ import annotations

import asyncio
import importlib.util
import time
from types import SimpleNamespace

import pytest


if importlib.util.find_spec("jiuwenswarm.common.rea_setup") is None:
    pytest.skip(
        "rea_setup is delivered by the preceding backend PR",
        allow_module_level=True,
    )

from jiuwenswarm.extensions.rea_setup import handlers as rea_setup_handlers

# Module default captured at import time, before any handler has run: the
# boot-fresh sentinel this module pins its first-probe test to.
_PRISTINE_LAST_PROBE_AT = rea_setup_handlers._last_stale_probe_at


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


def test_parallel_transition_keeps_other_components_running() -> None:
    """并行增强安装中，一个组件切换阶段不得把其它组件正在 running 的步骤标成 succeeded。"""
    plan = [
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
    job = {
        "kind": "enhanced",
        "steps": rea_setup_handlers._enhanced_steps(plan),
        "current_step_id": None,
    }
    rea_setup_handlers._transition_steps(job, "enhanced_plan", "planning", None)
    rea_setup_handlers._transition_steps(job, "component_java_download", "downloading", None)
    rea_setup_handlers._transition_steps(job, "component_adb_download", "downloading", None)

    # Java finishes its download and moves to verify; ADB must stay downloading.
    rea_setup_handlers._transition_steps(job, "component_java_verify", "verifying", None)

    steps = {step["id"]: step for step in job["steps"]}
    assert steps["component_java_download"]["status"] == "succeeded"
    assert steps["component_java_verify"]["status"] == "running"
    assert steps["component_adb_download"]["status"] == "running"


def test_unregistered_stage_does_not_finalize_running_step() -> None:
    """未注册 stage（node_runtime_download/base_snapshot）是所属步骤的延伸，不得提前收尾它。"""
    job = {
        "kind": "base",
        "steps": rea_setup_handlers._base_steps(),
        "current_step_id": None,
    }
    rea_setup_handlers._transition_steps(job, "resolving_node", "resolving", None)
    rea_setup_handlers._transition_steps(job, "node_runtime_download", "downloading", None)

    steps = {step["id"]: step for step in job["steps"]}
    assert steps["node_npx"]["status"] == "running"


def test_failed_component_finalizes_only_its_own_steps() -> None:
    """组件失败时收尾自己的前序步骤（跑过的 succeeded、没跑的 skipped），别的组件不受影响。"""
    plan = [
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
    job = {
        "kind": "enhanced",
        "steps": rea_setup_handlers._enhanced_steps(plan),
        "current_step_id": None,
    }
    rea_setup_handlers._transition_steps(job, "enhanced_plan", "planning", None)
    rea_setup_handlers._transition_steps(job, "component_java_download", "downloading", None)
    rea_setup_handlers._transition_steps(job, "component_adb_download", "downloading", None)
    rea_setup_handlers._transition_steps(job, "component_java_failed", "download failed", None)

    steps = {step["id"]: step for step in job["steps"]}
    assert steps["component_java_download"]["status"] == "succeeded"
    assert steps["component_java_install"]["status"] == "skipped"
    assert steps["component_java_verified"]["status"] == "failed"
    assert steps["component_adb_download"]["status"] == "running"


def test_sequential_flow_still_finalizes_previous_stage() -> None:
    """守卫：顺序作业流在注册阶段切换时仍收尾上一阶段（既有行为不变）。"""
    job = {
        "kind": "base",
        "steps": rea_setup_handlers._base_steps(),
        "current_step_id": None,
    }
    rea_setup_handlers._transition_steps(job, "resolving_node", "resolving", None)
    rea_setup_handlers._transition_steps(job, "preparing_rea", "preparing", None)

    steps = {step["id"]: step for step in job["steps"]}
    assert steps["node_npx"]["status"] == "succeeded"
    assert steps["rea_package"]["status"] == "running"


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


async def test_status_probe_failure_does_not_downgrade_connected_state(monkeypatch) -> None:
    class FakeChannel:
        def __init__(self) -> None:
            self.methods = {}
            self.response = None

        def register_method(self, name, handler) -> None:
            self.methods[name] = handler

        async def send_response(self, _ws, _req_id, **kwargs) -> None:
            self.response = kwargs

    record = {"command": "node", "args": ["npx", "rea", "mcp"]}
    marks = []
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

    def fail_probe(_record, **_kwargs):
        raise RuntimeError("probe failed")

    monkeypatch.setattr(
        rea_setup_handlers,
        "rea_mcp_record",
        lambda _workspace: record,
    )
    monkeypatch.setattr(rea_setup_handlers, "scan_rea_setup", fake_scan)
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

    channel = FakeChannel()
    rea_setup_handlers.register_rea_setup_handlers(channel)
    await channel.methods["rea.status.get"](
        object(),
        "req-transient",
        {"scope": "base"},
        "sess",
    )

    # A transient probe failure during a status query must not persist a
    # state downgrade; the next query must still probe a healthy install.
    assert marks == []
    assert channel.response["ok"] is True
    diagnostics = channel.response["payload"]["rea_inventory_diagnostics"]
    assert diagnostics["mcp_verified"] is False
    assert diagnostics["error"] == "probe failed"


async def test_status_probes_stale_registered_mcp_and_recovers(monkeypatch) -> None:
    class FakeChannel:
        def __init__(self) -> None:
            self.methods = {}
            self.response = None

        def register_method(self, name, handler) -> None:
            self.methods[name] = handler

        async def send_response(self, _ws, _req_id, **kwargs) -> None:
            self.response = kwargs

    scans = []
    verify_calls = []

    def fake_scan(**kwargs):
        scans.append(kwargs)
        if len(scans) == 1:
            return {
                "ready": False,
                "base": [
                    {"id": "node_npx", "ok": True},
                    {"id": "rea_dependencies", "ok": True},
                    {"id": "rea_mcp", "ok": False, "state": "config_drift"},
                ],
                "enhanced": [],
                "enhanced_plan": [],
            }
        return {
            "ready": True,
            "base": [],
            "enhanced": [],
            "enhanced_plan": [],
            "capability_cards": [],
        }

    async def fake_verify(**kwargs):
        verify_calls.append(kwargs)
        return {"ok": True, "tool_count": 207, "error": None}

    monkeypatch.setattr(rea_setup_handlers, "scan_rea_setup", fake_scan)
    monkeypatch.setattr(
        rea_setup_handlers,
        "rea_mcp_record",
        lambda workspace=None: {"state": "registered"},
    )
    monkeypatch.setattr(rea_setup_handlers, "_last_stale_probe_at", None)
    monkeypatch.setattr(rea_setup_handlers, "_verify_rea_mcp", fake_verify)

    channel = FakeChannel()
    rea_setup_handlers.register_rea_setup_handlers(channel)
    await channel.methods["rea.status.get"](
        object(),
        "req-heal",
        {"scope": "all"},
        "sess",
    )

    # A registered record downgraded by an earlier transient failure gets one
    # recovery probe per status query; a healthy probe flips it back to
    # connected without a reinstall.
    assert len(verify_calls) == 1
    assert verify_calls[0]["persist_downgrade"] is False
    assert len(scans) == 2
    assert channel.response["ok"] is True
    assert channel.response["payload"]["ready"] is True


async def test_status_does_not_probe_when_mcp_record_is_missing(monkeypatch) -> None:
    class FakeChannel:
        def __init__(self) -> None:
            self.methods = {}
            self.response = None

        def register_method(self, name, handler) -> None:
            self.methods[name] = handler

        async def send_response(self, _ws, _req_id, **kwargs) -> None:
            self.response = kwargs

    async def fail_verify(*_args, **_kwargs):
        raise AssertionError("a missing REA MCP record must not trigger a probe")

    monkeypatch.setattr(
        rea_setup_handlers,
        "rea_mcp_record",
        lambda workspace=None: None,
    )
    monkeypatch.setattr(rea_setup_handlers, "_last_stale_probe_at", None)
    monkeypatch.setattr(
        rea_setup_handlers,
        "scan_rea_setup",
        lambda **_kwargs: {
            "ready": False,
            "base": [
                {"id": "node_npx", "ok": True},
                {"id": "rea_dependencies", "ok": True},
                {"id": "rea_mcp", "ok": False, "state": "missing"},
            ],
            "enhanced": [],
            "enhanced_plan": [],
        },
    )
    monkeypatch.setattr(rea_setup_handlers, "_verify_rea_mcp", fail_verify)

    channel = FakeChannel()
    rea_setup_handlers.register_rea_setup_handlers(channel)
    await channel.methods["rea.status.get"](
        object(),
        "req-missing",
        {"scope": "all"},
        "sess",
    )

    assert channel.response["ok"] is True
    assert channel.response["payload"]["ready"] is False
    assert channel.response["payload"]["capability_cards"] == []
    assert channel.response["payload"]["rea_inventory_diagnostics"] == {
        "error": "REA base environment is not ready"
    }


async def test_status_does_not_probe_connected_record_with_drifted_config(
    monkeypatch,
) -> None:
    class FakeChannel:
        def __init__(self) -> None:
            self.methods = {}
            self.response = None

        def register_method(self, name, handler) -> None:
            self.methods[name] = handler

        async def send_response(self, _ws, _req_id, **kwargs) -> None:
            self.response = kwargs

    async def fail_verify(*_args, **_kwargs):
        raise AssertionError(
            "a connected record with version/command drift is not a transient "
            "downgrade and must not trigger a recovery probe"
        )

    monkeypatch.setattr(
        rea_setup_handlers,
        "rea_mcp_record",
        lambda workspace=None: {"state": "connected"},
    )
    monkeypatch.setattr(rea_setup_handlers, "_last_stale_probe_at", None)
    monkeypatch.setattr(
        rea_setup_handlers,
        "scan_rea_setup",
        lambda **_kwargs: {
            "ready": False,
            "base": [
                {"id": "node_npx", "ok": True},
                {"id": "rea_dependencies", "ok": True},
                {"id": "rea_mcp", "ok": False, "state": "config_drift"},
            ],
            "enhanced": [],
            "enhanced_plan": [],
        },
    )
    monkeypatch.setattr(rea_setup_handlers, "_verify_rea_mcp", fail_verify)

    channel = FakeChannel()
    rea_setup_handlers.register_rea_setup_handlers(channel)
    await channel.methods["rea.status.get"](
        object(),
        "req-drift",
        {"scope": "all"},
        "sess",
    )

    assert channel.response["ok"] is True
    assert channel.response["payload"]["ready"] is False
    assert channel.response["payload"]["rea_inventory_diagnostics"] == {
        "error": "REA base environment is not ready"
    }


async def test_status_stale_probe_respects_cooldown(monkeypatch) -> None:
    class FakeChannel:
        def __init__(self) -> None:
            self.methods = {}
            self.responses = []

        def register_method(self, name, handler) -> None:
            self.methods[name] = handler

        async def send_response(self, _ws, _req_id, **kwargs) -> None:
            self.responses.append(kwargs)

    verify_calls = []

    async def fake_verify(**kwargs):
        verify_calls.append(kwargs)
        # The probe keeps failing, so the record stays "registered" and every
        # query would be a fresh recovery candidate without a cooldown.
        return {"ok": False, "tool_count": 0, "error": "probe failed"}

    monkeypatch.setattr(
        rea_setup_handlers,
        "rea_mcp_record",
        lambda workspace=None: {"state": "registered"},
    )
    monkeypatch.setattr(rea_setup_handlers, "_last_stale_probe_at", None)
    monkeypatch.setattr(
        rea_setup_handlers,
        "scan_rea_setup",
        lambda **_kwargs: {
            "ready": False,
            "base": [
                {"id": "node_npx", "ok": True},
                {"id": "rea_dependencies", "ok": True},
                {"id": "rea_mcp", "ok": False, "state": "config_drift"},
            ],
            "enhanced": [],
            "enhanced_plan": [],
        },
    )
    monkeypatch.setattr(rea_setup_handlers, "_verify_rea_mcp", fake_verify)

    channel = FakeChannel()
    rea_setup_handlers.register_rea_setup_handlers(channel)
    for req_id in ("req-cool-1", "req-cool-2"):
        await channel.methods["rea.status.get"](
            object(),
            req_id,
            {"scope": "all"},
            "sess",
        )

    assert len(verify_calls) == 1
    assert verify_calls[0]["persist_downgrade"] is False
    assert [r["payload"]["ready"] for r in channel.responses] == [False, False]


async def test_status_stale_probe_is_not_duplicated_while_in_flight(
    monkeypatch,
) -> None:
    class FakeChannel:
        def __init__(self) -> None:
            self.methods = {}
            self.responses = []

        def register_method(self, name, handler) -> None:
            self.methods[name] = handler

        async def send_response(self, _ws, _req_id, **kwargs) -> None:
            self.responses.append(kwargs)

    verify_calls = []
    release = asyncio.Event()

    async def slow_verify(**kwargs):
        verify_calls.append(kwargs)
        # Holds the probe open so a second query lands while it is in flight.
        await release.wait()
        return {"ok": False, "tool_count": 0, "error": "probe failed"}

    monkeypatch.setattr(
        rea_setup_handlers,
        "rea_mcp_record",
        lambda workspace=None: {"state": "registered"},
    )
    # 0.0 with the advancing clock means the first probe is due immediately.
    monkeypatch.setattr(rea_setup_handlers, "_last_stale_probe_at", None)
    monkeypatch.setattr(
        rea_setup_handlers, "_stale_probe_in_flight", False, raising=False
    )
    monkeypatch.setattr(
        rea_setup_handlers,
        "scan_rea_setup",
        lambda **_kwargs: {
            "ready": False,
            "base": [
                {"id": "node_npx", "ok": True},
                {"id": "rea_dependencies", "ok": True},
                {"id": "rea_mcp", "ok": False, "state": "config_drift"},
            ],
            "enhanced": [],
            "enhanced_plan": [],
        },
    )
    monkeypatch.setattr(rea_setup_handlers, "_verify_rea_mcp", slow_verify)

    # A real probe outlives the cooldown window (its handshakes time out well
    # past 60s), so the clock advances past one window per module call: once
    # the first probe has written its timestamp, the next query already sits
    # outside the cooldown again.
    clock = {"t": 1000.0}

    class _AdvanceClock:
        def monotonic(self) -> float:
            clock["t"] += 61.0
            return clock["t"]

    monkeypatch.setattr(rea_setup_handlers, "time", _AdvanceClock())

    channel = FakeChannel()
    rea_setup_handlers.register_rea_setup_handlers(channel)

    first = asyncio.create_task(
        channel.methods["rea.status.get"](
            object(), "req-flight-1", {"scope": "all"}, "sess"
        )
    )
    while not verify_calls:
        await asyncio.sleep(0)
    second = asyncio.create_task(
        channel.methods["rea.status.get"](
            object(), "req-flight-2", {"scope": "all"}, "sess"
        )
    )
    await asyncio.sleep(0.1)
    release.set()
    await asyncio.gather(first, second)

    # The in-flight probe must absorb the second query instead of the cooldown
    # clock: a second concurrent probe would spawn duplicate subprocesses.
    assert len(verify_calls) == 1
    assert verify_calls[0]["persist_downgrade"] is False


async def test_status_cooldown_skips_stale_probe_record_read(monkeypatch) -> None:
    class FakeChannel:
        def __init__(self) -> None:
            self.methods = {}
            self.response = None

        def register_method(self, name, handler) -> None:
            self.methods[name] = handler

        async def send_response(self, _ws, _req_id, **kwargs) -> None:
            self.response = kwargs

    record_reads = []

    def fake_record(workspace=None):
        record_reads.append(workspace)
        return {"state": "registered"}

    async def fail_verify(*_args, **_kwargs):
        raise AssertionError("a query inside the cooldown window must not probe")

    monkeypatch.setattr(rea_setup_handlers, "rea_mcp_record", fake_record)
    monkeypatch.setattr(
        rea_setup_handlers,
        "_last_stale_probe_at",
        time.monotonic(),
    )
    monkeypatch.setattr(
        rea_setup_handlers, "_stale_probe_in_flight", False, raising=False
    )
    monkeypatch.setattr(
        rea_setup_handlers,
        "scan_rea_setup",
        lambda **_kwargs: {
            "ready": False,
            "base": [
                {"id": "node_npx", "ok": True},
                {"id": "rea_dependencies", "ok": True},
                {"id": "rea_mcp", "ok": False, "state": "config_drift"},
            ],
            "enhanced": [],
            "enhanced_plan": [],
        },
    )
    monkeypatch.setattr(rea_setup_handlers, "_verify_rea_mcp", fail_verify)

    channel = FakeChannel()
    rea_setup_handlers.register_rea_setup_handlers(channel)
    await channel.methods["rea.status.get"](
        object(), "req-cool-read", {"scope": "all"}, "sess"
    )

    # The record lives on disk; reading it on every cooldown-window query
    # blocks the event loop thread for nothing.
    assert record_reads == []
    assert channel.response["payload"]["ready"] is False


async def test_status_stale_probe_fires_on_fresh_boot(monkeypatch) -> None:
    class FakeChannel:
        def __init__(self) -> None:
            self.methods = {}
            self.response = None

        def register_method(self, name, handler) -> None:
            self.methods[name] = handler

        async def send_response(self, _ws, _req_id, **kwargs) -> None:
            self.response = kwargs

    verify_calls = []

    async def fake_verify(**kwargs):
        verify_calls.append(kwargs)
        return {"ok": False, "tool_count": 0, "error": "probe failed"}

    monkeypatch.setattr(
        rea_setup_handlers,
        "rea_mcp_record",
        lambda workspace=None: {"state": "registered"},
    )
    monkeypatch.setattr(
        rea_setup_handlers, "_last_stale_probe_at", _PRISTINE_LAST_PROBE_AT
    )
    monkeypatch.setattr(
        rea_setup_handlers, "_stale_probe_in_flight", False, raising=False
    )
    monkeypatch.setattr(
        rea_setup_handlers,
        "scan_rea_setup",
        lambda **_kwargs: {
            "ready": False,
            "base": [
                {"id": "node_npx", "ok": True},
                {"id": "rea_dependencies", "ok": True},
                {"id": "rea_mcp", "ok": False, "state": "config_drift"},
            ],
            "enhanced": [],
            "enhanced_plan": [],
        },
    )
    monkeypatch.setattr(rea_setup_handlers, "_verify_rea_mcp", fake_verify)

    # A probe-less process less than one cooldown window old: the sentinel
    # must mean "never probed", not "probed at monotonic zero".
    class _FreshBootClock:
        def monotonic(self) -> float:
            return 30.0

    monkeypatch.setattr(rea_setup_handlers, "time", _FreshBootClock())

    channel = FakeChannel()
    rea_setup_handlers.register_rea_setup_handlers(channel)
    await channel.methods["rea.status.get"](
        object(), "req-boot", {"scope": "all"}, "sess"
    )

    assert len(verify_calls) == 1
    assert verify_calls[0]["persist_downgrade"] is False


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
