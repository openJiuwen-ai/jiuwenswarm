# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Web RPC handlers for the two-phase REA setup flow."""

from __future__ import annotations

import asyncio
import sys
import threading
import time
import uuid
from typing import Any

from jiuwenswarm.common.rea_capability import build_capability_cards
from jiuwenswarm.common.rea_mcp_probe import (
    binary_session_from_call_result,
    probe_rea_mcp_inventory,
    validate_tool_inventory,
)
from jiuwenswarm.common.rea_setup import (
    InstallCancelled,
    REA_MCP_NAME,
    configure_component,
    enhanced_component_plan,
    install_enhanced_components,
    install_rea_base,
    mark_rea_mcp_state,
    open_rea_component,
    persist_detected_component_env,
    rea_mcp_record,
    scan_rea_setup,
)

_JOBS: dict[str, dict[str, Any]] = {}
_JOB_TASKS: set[asyncio.Task[Any]] = set()
# Job ids whose runner task has been created. A reused job stays "queued" until
# its runner first runs, so the status alone cannot tell whether to start one.
_JOB_RUNNER_IDS: set[str] = set()
_JOB_CANCEL_EVENTS: dict[str, threading.Event] = {}
_JOB_LOCK = threading.Lock()

_BASE_STEPS: tuple[tuple[str, str, int, int], ...] = (
    ("node_npx", "检查兼容的 Node.js 与 npx", 1, 5),
    ("rea_package", "下载或核对固定版本 rea-agents", 3, 180),
    ("write_config", "写入 Workswarm 的 REA MCP 配置", 1, 5),
    ("verify_mcp", "启动临时 MCP 并校验 tools/list 与 binary_session", 3, 120),
    ("final_scan", "验证基础能力并生成增强计划", 2, 30),
)

_COMPONENT_TIME_ESTIMATES: dict[str, dict[str, tuple[int, int]]] = {
    "java": {
        "planning": (1, 3),
        "connect": (1, 15),
        "download": (30, 900),
        "verify": (2, 20),
        "install": (5, 90),
        "verified": (3, 30),
    },
    "ghidra": {
        "planning": (1, 3),
        "connect": (1, 15),
        "download": (120, 2400),
        "verify": (5, 30),
        "install": (10, 180),
        "verified": (10, 60),
    },
    "jadx": {
        "planning": (1, 3),
        "connect": (1, 15),
        "download": (10, 300),
        "verify": (1, 15),
        "install": (2, 20),
        "verified": (3, 30),
    },
    "adb": {
        "planning": (1, 3),
        "connect": (1, 15),
        "download": (5, 180),
        "verify": (1, 15),
        "install": (2, 30),
        "verified": (2, 30),
    },
    "apktool": {
        "planning": (1, 3),
        "connect": (1, 15),
        "download": (5, 240),
        "verify": (1, 15),
        "install": (2, 30),
        "verified": (2, 30),
    },
    "pcap": {
        "planning": (1, 3),
        "connect": (1, 15),
        "download": (30, 900),
        "verify": (2, 20),
        "install": (10, 180),
        "verified": (3, 30),
    },
    "hopper": {
        "planning": (1, 3),
        "connect": (1, 15),
        "download": (30, 900),
        "verify": (2, 20),
        "install": (10, 180),
        "verified": (5, 60),
    },
}


def _base_steps() -> list[dict[str, Any]]:
    return _steps_from_specs(_BASE_STEPS)


def _steps_from_specs(
    specs: list[tuple[str, str, int, int]] | tuple[tuple[str, str, int, int], ...],
) -> list[dict[str, Any]]:
    return [
        {
            "id": step_id,
            "label": label,
            "status": "pending",
            "expected_seconds_min": minimum,
            "expected_seconds_max": maximum,
            "started_at": None,
            "finished_at": None,
            "detail": None,
        }
        for step_id, label, minimum, maximum in specs
    ]


def _component_phase_specs(
    component_id: str,
    label: str,
    install_mode: str,
) -> list[tuple[str, str, int, int]]:
    estimates = _COMPONENT_TIME_ESTIMATES.get(
        component_id,
        {
            "planning": (1, 3),
            "connect": (1, 30),
            "download": (10, 600),
            "verify": (2, 30),
            "install": (5, 180),
            "verified": (3, 60),
        },
    )
    if install_mode == "package_manager":
        phases = ("planning", "connect", "install", "verified")
    elif install_mode in {"managed", "rea_setup", "python_venv", "python_tool"}:
        phases = ("planning", "connect", "download", "verify", "install", "verified")
    else:
        phases = ("planning", "verified")
    phase_labels = {
        "planning": "检查本地版本与缓存",
        "connect": "连接下载源或安装器",
        "download": "下载并显示速度与剩余时间",
        "verify": "校验文件哈希",
        "install": "安装文件并写入环境",
        "verified": "使用 REA 原生探针验证能力",
    }
    return [
        (
            f"component_{component_id}_{phase}",
            f"{label}：{phase_labels[phase]}",
            estimates[phase][0],
            estimates[phase][1],
        )
        for phase in phases
    ]


def _enhanced_steps(plan: list[dict[str, Any]]) -> list[dict[str, Any]]:
    specs: list[tuple[str, str, int, int]] = [
        ("enhanced_plan", "读取当前平台的增强能力清单", 1, 5)
    ]
    for item in plan:
        if not item.get("auto_install"):
            continue
        specs.extend(
            _component_phase_specs(
                str(item.get("id") or ""),
                str(item.get("label") or item.get("id") or ""),
                str(item.get("install_mode") or ""),
            )
        )
    specs.append(("enhanced_scan", "刷新最终能力状态", 2, 30))
    return _steps_from_specs(specs)


def _job_estimate(steps: list[dict[str, Any]]) -> tuple[int, int]:
    return (
        sum(int(step["expected_seconds_min"]) for step in steps),
        sum(int(step["expected_seconds_max"]) for step in steps),
    )


def _transition_steps(
    job: dict[str, Any],
    stage: str,
    message: str,
    details: dict[str, Any] | None,
) -> None:
    steps = job.get("steps")
    if not isinstance(steps, list):
        return
    now = time.time()
    aliases = {
        "resolving_node": "node_npx",
        "preparing_rea": "rea_package",
        "writing_config": "write_config",
        "verifying_mcp": "verify_mcp",
        "managed_plan": "enhanced_plan",
        "scanning": "enhanced_scan" if job.get("kind") == "enhanced" else "final_scan",
    }
    step_id = aliases.get(stage, stage)
    component_id = ""
    component_phase = ""
    if stage.startswith("component_"):
        parts = stage.split("_", 2)
        if len(parts) == 3:
            component_id = parts[1]
            component_phase = parts[2]

    if component_id and component_phase in {"cached", "complete"}:
        component_steps = [
            step
            for step in steps
            if str(step.get("id") or "").startswith(f"component_{component_id}_")
        ]
        for step in component_steps:
            if step.get("status") in {"pending", "running"}:
                phase = str(step.get("id") or "").rsplit("_", 1)[-1]
                step["status"] = (
                    "skipped"
                    if component_phase == "cached"
                    and phase in {"connect", "download", "verify"}
                    else "succeeded"
                )
            step["finished_at"] = now
        job["current_step_id"] = None
        return

    if component_id and component_phase in {"failed", "skipped"}:
        target = next(
            (
                step
                for step in steps
                if step.get("id") == f"component_{component_id}_{component_phase}"
            ),
            None,
        )
        if target is None:
            target = next(
                (
                    step
                    for step in steps
                    if step.get("id") == f"component_{component_id}_verified"
                ),
                None,
            )
        for step in steps:
            if (
                step is not target
                and str(step.get("id") or "").startswith(f"component_{component_id}_")
                and step.get("status") in {"pending", "running"}
            ):
                # Finalize this component's own unfinished steps: phases
                # that already ran read as succeeded, phases never reached
                # read as skipped.  Other components' steps stay untouched.
                if component_phase == "skipped" or step.get("status") == "pending":
                    step["status"] = "skipped"
                else:
                    step["status"] = "succeeded"
                step["finished_at"] = now
        if target is not None:
            target["status"] = "failed" if component_phase == "failed" else "skipped"
            target["detail"] = message
            target["finished_at"] = now
            job["current_step_id"] = str(target["id"])
        return

    if component_id and component_phase == "verified":
        step_id = f"component_{component_id}_verified"
    elif component_id and component_phase == "planning":
        step_id = f"component_{component_id}_planning"

    target = next((step for step in steps if step.get("id") == step_id), None)
    if target is None and component_id:
        step_id = f"component_{component_id}_{component_phase}"
        target = next((step for step in steps if step.get("id") == step_id), None)
    if target is not None and component_id:
        target_index = steps.index(target)
        for step in steps[:target_index]:
            if (
                str(step.get("id") or "").startswith(f"component_{component_id}_")
                and step.get("status") in {"pending", "running"}
            ):
                step["status"] = "succeeded"
                step["finished_at"] = now
    if component_id:
        # Parallel installs run up to four components at once.  This
        # component's stage transition finalizes its own predecessor steps
        # above and job-level (non-component) steps below, but must never
        # touch another component's running step: that step ends only when
        # its own component reports its next stage.
        for step in steps:
            if (
                step is not target
                and step.get("status") == "running"
                and not str(step.get("id") or "").startswith("component_")
            ):
                step["status"] = "succeeded"
                step["finished_at"] = now
    elif target is not None:
        # Sequential job-level flow: a new registered stage implies the
        # previous running step finished.  Unregistered stages (e.g.
        # node_runtime_download, base_snapshot) extend the step they belong
        # to and must not finalize it while still in progress.
        for step in steps:
            if step is not target and step.get("status") == "running":
                step["status"] = "succeeded"
                step["finished_at"] = now
    if target is not None:
        if target.get("status") == "pending":
            target["status"] = "running"
            target["started_at"] = now
        target["detail"] = message
        job["current_step_id"] = step_id


def _update_job(job_id: str, **changes: Any) -> None:
    with _JOB_LOCK:
        job = _JOBS.get(job_id)
        if job is None:
            return
        job.update(changes)
        job["updated_at"] = time.time()


def _update_progress(
    job_id: str,
    stage: str,
    percent: float,
    message: str,
    details: dict[str, Any] | None = None,
) -> None:
    with _JOB_LOCK:
        job = _JOBS.get(job_id)
        if job is None:
            return
        _transition_steps(job, stage, message, details)
        component_result = (details or {}).get("component_result")
        if isinstance(component_result, dict):
            component_id = str(component_result.get("id") or "").strip()
            if component_id:
                component_results = job.setdefault("component_results", {})
                if isinstance(component_results, dict):
                    component_results[component_id] = dict(component_result)
        next_percent = max(
            float(job.get("percent") or 0),
            max(1.0, min(99.0, float(percent))),
        )
        job.update(
            {
                "stage": stage,
                "percent": next_percent,
                "message": message,
                "detail": details or {},
                "updated_at": time.time(),
            }
        )


def _finish_steps(job_id: str, *, ok: bool) -> None:
    with _JOB_LOCK:
        job = _JOBS.get(job_id)
        steps = job.get("steps") if job else None
        if not isinstance(steps, list):
            return
        now = time.time()
        for step in steps:
            status = step.get("status")
            if status == "running":
                step["status"] = "succeeded" if ok else "failed"
                step["finished_at"] = now
            elif status == "pending":
                step["status"] = "skipped"
                step["finished_at"] = now
        if isinstance(job, dict):
            job["current_step_id"] = None
            job["updated_at"] = now


def _job_payload(job_id: str) -> dict[str, Any]:
    with _JOB_LOCK:
        job = _JOBS.get(job_id)
        return dict(job) if job else {}


def _create_job(
    *,
    kind: str,
    steps: list[dict[str, Any]],
    plan: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    now = time.time()
    with _JOB_LOCK:
        for old_id, old in list(_JOBS.items()):
            if now - float(old.get("updated_at") or now) > 3600:
                _JOBS.pop(old_id, None)
                _JOB_CANCEL_EVENTS.pop(old_id, None)
        active = None
        for item in _JOBS.values():
            if (
                item.get("kind") == kind
                and item.get("status") in {"queued", "running"}
            ):
                active = item
                break
        if active is not None:
            return dict(active)
        job_id = uuid.uuid4().hex
        minimum, maximum = _job_estimate(steps)
        _JOB_CANCEL_EVENTS[job_id] = threading.Event()
        _JOBS[job_id] = {
            "job_id": job_id,
            "kind": kind,
            "status": "queued",
            "stage": "queued",
            "percent": 0,
            "message": "任务已创建",
            "started_at": now,
            "updated_at": now,
            "result": None,
            "error": None,
            "steps": steps,
            "current_step_id": None,
            "detail": {},
            "component_results": {},
            "plan": plan or [],
            "estimated_seconds_min": minimum,
            "estimated_seconds_max": maximum,
        }
        return dict(_JOBS[job_id])


async def _request_agent_mcp(
    services: Any,
    channel: Any,
    params: dict[str, Any],
    *,
    label: str,
    timeout_seconds: float = 120,
) -> tuple[bool, dict[str, Any]]:
    """Call the AgentServer MCP control plane through Gateway."""

    if services is None or channel is None:
        return False, {"error": "AgentServer services are unavailable"}
    agent_client = getattr(services, "agent_client", None)
    if agent_client is None:
        return False, {"error": "AgentServer client is unavailable"}
    from agent_gateway.common.request_method import parse_request_method
    from agent_gateway.routing.e2a_proxy import fetch_agent_unary

    req_method = parse_request_method("command.mcp")
    if req_method is None:
        return False, {"error": "command.mcp is unavailable"}
    return await fetch_agent_unary(
        agent_client=agent_client,
        req_method=req_method,
        params=params,
        session_id=None,
        user_id=None,
        channel_id=channel.channel_id,
        label=label,
        timeout_seconds=timeout_seconds,
    )


async def _verify_rea_mcp(
    workspace: str | None = None,
    *,
    services: Any = None,
    channel: Any = None,
    probe_hopper: bool = False,
    persist_downgrade: bool = True,
) -> dict[str, Any]:
    """Verify the REA MCP used by Workswarm, not a Gateway-only clone.

    ``persist_downgrade`` controls whether a failed verification writes the
    persistent "registered" state. Read-only callers such as status queries
    pass ``False`` so a transient probe failure cannot permanently downgrade
    a healthy install.
    """

    record = rea_mcp_record(workspace)
    if not record:
        return {"ok": False, "tool_count": 0, "error": "REA MCP record is missing"}

    async def inspect_live() -> tuple[dict[str, Any] | None, str | None]:
        if services is None or channel is None:
            return None, None
        try:
            ok, payload = await _request_agent_mcp(
                services,
                channel,
                {
                    "action": "inspect_inventory",
                    "name": REA_MCP_NAME,
                },
                label="rea.inspect_inventory",
            )
            if not ok:
                error = payload.get("error") if isinstance(payload, dict) else payload
                raise RuntimeError(str(error or "REA MCP inventory failed"))
            tools = payload.get("tools")
            if not isinstance(tools, list):
                raise RuntimeError("REA MCP returned no tools")
            binary_session = binary_session_from_call_result(
                payload.get("binary_session_result") or {}
            )
            functional_probes = payload.get("functional_probe_results")
            if isinstance(functional_probes, dict) and functional_probes:
                binary_session["functional_probes"] = functional_probes
            validation = validate_tool_inventory(tools, binary_session)
            return {
                "tools": tools,
                "binary_session": binary_session,
                **validation,
            }, None
        except Exception as exc:  # noqa: BLE001
            return None, str(exc)

    async def inspect_configured() -> tuple[dict[str, Any] | None, str | None]:
        try:
            return (
                await asyncio.wait_for(
                    asyncio.to_thread(
                        probe_rea_mcp_inventory,
                        record,
                        probe_hopper=probe_hopper,
                    ),
                    timeout=370,
                ),
                None,
            )
        except Exception as exc:  # noqa: BLE001
            return None, str(exc)

    (live_inventory, live_error), (configured_inventory, configured_error) = (
        await asyncio.gather(inspect_live(), inspect_configured())
    )

    # A long-lived AgentServer may still own a REA process launched with the
    # pre-install environment. The configured record is what a newly selected
    # session receives, so prefer it whenever it can be verified.
    inventory = configured_inventory or live_inventory
    verification_source = (
        "configured-record" if configured_inventory is not None else "agent-live"
    )
    if inventory is None:
        error = configured_error or live_error or "REA MCP inventory failed"
        if persist_downgrade:
            mark_rea_mcp_state("registered", workspace)
        return {"ok": False, "tool_count": 0, "error": error}
    try:
        tools = inventory["tools"]
        if not tools:
            if persist_downgrade:
                mark_rea_mcp_state("registered", workspace)
            return {"ok": False, "tool_count": 0, "error": "REA MCP returned no tools"}
        mark_rea_mcp_state("connected", workspace, tool_count=len(tools))
        return {
            "ok": True,
            "tool_count": len(tools),
            "tools": [str(tool.get("name") or tool.get("id") or "") for tool in tools[:8]],
            "inventory": inventory,
            "inventory_verified": inventory.get("inventory_verified") is True,
            "verification_source": verification_source,
            "agent_live_verified": live_inventory is not None,
            "agent_live_error": live_error,
            "configured_verified": configured_inventory is not None,
            "configured_error": configured_error,
            "hopper_ready": inventory.get("hopper_ready"),
            "hopper_probe_error": inventory.get("hopper_probe_error"),
            "error": None,
        }
    except Exception as exc:  # noqa: BLE001
        if persist_downgrade:
            mark_rea_mcp_state("registered", workspace)
        return {"ok": False, "tool_count": 0, "error": str(exc)}


async def _reload_and_verify_rea_mcp(
    workspace: str | None = None,
    *,
    services: Any = None,
    channel: Any = None,
    probe_hopper: bool = False,
) -> dict[str, Any]:
    """Reload the registered REA MCP once, then validate its live tools."""

    record = rea_mcp_record(workspace)
    if not record:
        return {"ok": False, "tool_count": 0, "error": "REA MCP record is missing"}
    if services is None or channel is None:
        return await _verify_rea_mcp(workspace, probe_hopper=probe_hopper)
    ok, payload = await _request_agent_mcp(
        services,
        channel,
        {
            "action": "add",
            "name": REA_MCP_NAME,
            "enabled": bool(record.get("enabled", False)),
            "transport": str(record.get("transport") or "stdio"),
            "command": str(record.get("command") or ""),
            "args": list(record.get("args") or []),
            "env": dict(record.get("env") or {}),
            "timeout_s": int(record.get("timeout_s") or 600),
            "force_reload": True,
        },
        label="rea.reload_mcp",
        timeout_seconds=180,
    )
    if not ok:
        error = payload.get("error") if isinstance(payload, dict) else payload
        mark_rea_mcp_state("registered", workspace)
        return {
            "ok": False,
            "tool_count": 0,
            "error": str(error or "REA MCP reload failed"),
        }
    if isinstance(payload, dict) and payload.get("applied") is False:
        mark_rea_mcp_state("registered", workspace)
        return {
            "ok": False,
            "tool_count": 0,
            "error": str(payload.get("error") or "REA MCP reload was not applied"),
        }
    return await _verify_rea_mcp(
        workspace,
        services=services,
        channel=channel,
        probe_hopper=probe_hopper,
    )


async def _attach_capability_cards(
    scan: dict[str, Any],
    verification: dict[str, Any],
) -> dict[str, Any]:
    inventory = verification.get("inventory")
    if not isinstance(inventory, dict):
        scan["capability_cards"] = []
        scan["rea_inventory_diagnostics"] = {
            "error": verification.get("error") or "REA inventory is unavailable",
            "inventory_contract_ok": False,
            "hopper_ready": verification.get("hopper_ready"),
            "hopper_probe_error": verification.get("hopper_probe_error"),
        }
        return scan
    cards, diagnostics = build_capability_cards(
        scan,
        inventory["binary_session"],
        inventory["tools"],
    )
    scan["capability_cards"] = cards
    diagnostics["hopper_ready"] = verification.get("hopper_ready")
    diagnostics["hopper_probe_error"] = verification.get("hopper_probe_error")
    scan["rea_inventory_diagnostics"] = diagnostics
    return scan


_STALE_PROBE_COOLDOWN_SECONDS = 60.0
# Monotonic timestamp of the last stale-recovery probe attempt; the status
# handler is the only writer and reads/writes it on the event loop thread.
# None means no probe has run yet in this process, so a fresh boot is never
# mistaken for a probe still inside the cooldown window.
_last_stale_probe_at: float | None = None
# Whether a stale-recovery probe is currently awaiting. One probe can take
# minutes (its subprocess handshakes time out well past the cooldown), so the
# window alone cannot stop concurrent probes; queries arriving while this is
# True skip the recovery path entirely.
_stale_probe_in_flight = False


def _should_probe_stale_mcp(scan: dict[str, Any]) -> bool:
    """Whether a not-ready scan should still probe the registered REA MCP once.

    A record downgraded to "registered" by an earlier probe failure blocks
    readiness only through the MCP state check, and "registered" is the only
    persistent signature of that downgrade, so the record state is read here
    to keep version/command drift (whose record stays "connected") out of the
    recovery path: probing cannot fix a drifted installation, and it would
    re-run on every status query. A missing record has nothing to verify.
    """

    base_checks = [
        item for item in scan.get("base") or [] if isinstance(item, dict)
    ]
    mcp_check = next(
        (item for item in base_checks if item.get("id") == "rea_mcp"), None
    )
    if mcp_check is None or mcp_check.get("ok"):
        return False
    # _mcp_registration_check reports "config_drift" whenever its check fails:
    # both for a record whose state is not "connected" (the downgrade case)
    # and for one whose transport/version/command no longer matches the
    # installer. The record state distinguishes the two.
    if mcp_check.get("state") != "config_drift":
        return False
    record = rea_mcp_record()
    if not record or record.get("state") != "registered":
        return False
    return all(
        item.get("ok") for item in base_checks if item.get("id") != "rea_mcp"
    )


async def _detected_available_component_ids(
    *,
    services: Any = None,
    channel: Any = None,
) -> list[str]:
    """Return components already usable through the live REA MCP."""

    verification = await _verify_rea_mcp(
        services=services,
        channel=channel,
    )
    if not verification.get("ok"):
        return []
    scan = await asyncio.to_thread(scan_rea_setup)
    scan = await _attach_capability_cards(scan, verification)
    available = {
        str(item.get("id") or "")
        for item in scan.get("enhanced") or []
        if isinstance(item, dict) and item.get("available") is True
    }
    for card in scan.get("capability_cards") or []:
        if not isinstance(card, dict):
            continue
        for member in card.get("members") or []:
            if (
                isinstance(member, dict)
                and member.get("kind") == "component"
                and member.get("state") == "available"
            ):
                available.add(str(member.get("id") or ""))
    return sorted(item for item in available if item)


async def _run_base_job(
    job_id: str,
    *,
    services: Any = None,
    channel: Any = None,
) -> None:
    cancel_event = _JOB_CANCEL_EVENTS[job_id]
    try:
        _update_job(
            job_id,
            status="running",
            stage="starting",
            percent=1,
            message="正在安装基础能力；不会自动安装增强能力",
        )

        def progress(
            stage: str,
            percent: float,
            message: str,
            details: dict[str, Any] | None = None,
        ) -> None:
            if cancel_event.is_set():
                raise InstallCancelled("安装已取消")
            _update_progress(job_id, stage, percent, message, details)

        installed = await asyncio.to_thread(
            install_rea_base,
            progress_callback=progress,
            cancel_check=cancel_event.is_set,
        )
        _update_progress(
            job_id,
            "verify_mcp",
            88,
            "重新加载 Workswarm 的 REA MCP 并校验实际工具与 binary_session",
            {"phase": "starting_mcp"},
        )
        if sys.platform == "darwin":
            await asyncio.to_thread(persist_detected_component_env, "hopper")
        verification = await _reload_and_verify_rea_mcp(
            services=services,
            channel=channel,
            probe_hopper=True,
        )
        if cancel_event.is_set():
            raise InstallCancelled("安装已取消")
        _update_progress(
            job_id,
            "final_scan",
            96,
            "MCP 工具合同已校验，正在刷新基础能力",
            {"phase": "scanning", "mcp_tool_count": verification["tool_count"]},
        )
        refreshed = await asyncio.to_thread(scan_rea_setup)
        refreshed = await _attach_capability_cards(refreshed, verification)
        if cancel_event.is_set():
            raise InstallCancelled("安装已取消")
        base_ready = bool(verification["ok"] and refreshed.get("ready"))
        _finish_steps(job_id, ok=base_ready)
        _update_job(
            job_id,
            status="succeeded" if base_ready else "failed",
            stage="completed" if base_ready else "failed",
            percent=100,
            message="基础能力已安装并通过 MCP 验证"
            if base_ready
            else "基础文件已处理，但 REA MCP 验证未通过",
            result={
                "kind": "base",
                "base_ready": base_ready,
                "mcp_verified": verification["ok"],
                "mcp_tool_count": verification["tool_count"],
                "mcp_tools": verification.get("tools", []),
                "tool_inventory_verified": verification.get(
                    "inventory_verified",
                    False,
                ),
                "verification_error": verification.get("error"),
                "enhanced_install_results": [],
                "capability_cards": refreshed.get("capability_cards", []),
                "rea_inventory_diagnostics": refreshed.get(
                    "rea_inventory_diagnostics",
                    {},
                ),
                "scan": refreshed,
                "previous_ready": installed.get("ready", False),
            },
            error=None if base_ready else verification.get("error"),
        )
    except InstallCancelled:
        _finish_steps(job_id, ok=False)
        _update_job(
            job_id,
            status="cancelled",
            stage="cancelled",
            percent=100,
            message="基础安装已取消",
            error=None,
            result={"kind": "base", "base_ready": False, "cancelled": True},
        )
    except Exception as exc:  # noqa: BLE001
        _finish_steps(job_id, ok=False)
        _update_job(
            job_id,
            status="failed",
            stage="failed",
            percent=100,
            message=str(exc),
            error=str(exc),
            result={"kind": "base", "base_ready": False},
        )


async def _run_enhanced_job(
    job_id: str,
    selected_ids: list[str] | None,
    *,
    services: Any = None,
    channel: Any = None,
) -> None:
    cancel_event = _JOB_CANCEL_EVENTS[job_id]
    verification: dict[str, Any] | None = None
    try:
        _update_job(
            job_id,
            status="running",
            stage="starting",
            percent=1,
            message="正在安装增强能力；手动配置项不会阻塞自动安装",
        )

        def progress(
            stage: str,
            percent: float,
            message: str,
            details: dict[str, Any] | None = None,
        ) -> None:
            if cancel_event.is_set():
                raise InstallCancelled("安装已取消")
            _update_progress(job_id, stage, percent, message, details)

        _update_progress(
            job_id,
            "enhanced_plan",
            8,
            "检测 Workswarm 已实际可用的增强能力",
            {"phase": "scanning"},
        )
        available_component_ids = await _detected_available_component_ids(
            services=services,
            channel=channel,
        )
        if cancel_event.is_set():
            raise InstallCancelled("安装已取消")
        installed = await asyncio.to_thread(
            install_enhanced_components,
            selected_ids=selected_ids,
            progress_callback=progress,
            cancel_check=cancel_event.is_set,
            available_component_ids=available_component_ids,
        )
        if cancel_event.is_set():
            raise InstallCancelled("安装已取消")
        _update_progress(
            job_id,
            "verifying_mcp",
            97,
            "增强环境已写入，正在重新验证 REA MCP",
            {"phase": "starting_mcp"},
        )
        verification = await _reload_and_verify_rea_mcp(
            services=services,
            channel=channel,
            probe_hopper=True,
        )
        if cancel_event.is_set():
            raise InstallCancelled("安装已取消")
        refreshed = await asyncio.to_thread(scan_rea_setup)
        refreshed = await _attach_capability_cards(refreshed, verification)
        if cancel_event.is_set():
            raise InstallCancelled("安装已取消")
        summary = dict(installed.get("summary") or {})
        completed = bool(verification["ok"])
        failed_count = int(summary.get("failed") or 0)
        needs_action = int(summary.get("needs_action") or 0)
        unsupported = int(summary.get("unsupported") or 0)
        _finish_steps(job_id, ok=completed)
        outcome = (
            "failed"
            if not completed
            else "partial"
            if failed_count or needs_action or unsupported
            else "complete"
        )
        _update_job(
            job_id,
            status="succeeded" if completed else "failed",
            stage="completed" if completed else "failed",
            percent=100,
            message=(
                "增强能力处理完成；部分能力需要手动配置或当前平台不支持"
                if completed and outcome == "partial"
                else "增强能力已安装并验证"
                if completed
                else "增强环境已写入，但 REA MCP 重新验证失败"
            ),
            result={
                "kind": "enhanced",
                "outcome": outcome,
                "mcp_verified": verification["ok"],
                "mcp_tool_count": verification["tool_count"],
                "mcp_tools": verification.get("tools", []),
                "verification_error": verification.get("error"),
                "enhanced_install_results": installed.get("results", []),
                "enhanced_plan": installed.get("plan", []),
                "summary": summary,
                "capability_cards": refreshed.get("capability_cards", []),
                "rea_inventory_diagnostics": refreshed.get(
                    "rea_inventory_diagnostics",
                    {},
                ),
                "tool_inventory_verified": verification.get(
                    "inventory_verified",
                    False,
                ),
                "scan": refreshed,
            },
            error=None if completed else verification.get("error"),
        )
    except InstallCancelled:
        _finish_steps(job_id, ok=False)
        verification_error: str | None = None
        refreshed: dict[str, Any] | None = None
        try:
            if verification is None or verification.get("ok") is not True:
                verification = await _reload_and_verify_rea_mcp(
                    services=services,
                    channel=channel,
                    probe_hopper=False,
                )
            scan = await asyncio.to_thread(scan_rea_setup)
            refreshed = await _attach_capability_cards(scan, verification)
        except Exception as exc:  # noqa: BLE001
            verification_error = str(exc)
        _update_job(
            job_id,
            status="cancelled",
            stage="cancelled",
            percent=100,
            message="增强能力安装已取消",
            error=None,
            result={
                "kind": "enhanced",
                "outcome": "cancelled",
                "cancelled": True,
                "scan": refreshed,
                "capability_cards": (refreshed or {}).get("capability_cards", []),
                "rea_inventory_diagnostics": (refreshed or {}).get(
                    "rea_inventory_diagnostics",
                    {},
                ),
                "verification_error": verification_error,
            },
        )
    except Exception as exc:  # noqa: BLE001
        _finish_steps(job_id, ok=False)
        _update_job(
            job_id,
            status="failed",
            stage="failed",
            percent=100,
            message=str(exc),
            error=str(exc),
            result={"kind": "enhanced", "outcome": "failed"},
        )


def register_rea_setup_handlers(channel: Any, services: Any = None) -> None:
    """Register status, base install, enhanced install, and assisted setup RPCs."""

    async def _rea_status_get(ws, req_id, params, session_id, user_id=None):
        del session_id, user_id
        try:
            scope = str((params or {}).get("scope") or "all").strip().lower()
            if scope not in {"all", "base", "enhanced"}:
                scope = "all"
            include_enhanced = scope != "base"
            probe_hopper = (params or {}).get("probe_hopper") is True
            if probe_hopper:
                await asyncio.to_thread(
                    persist_detected_component_env,
                    "hopper",
                )
            payload = await asyncio.to_thread(
                scan_rea_setup,
                include_enhanced=include_enhanced,
            )
            verification = None
            if payload.get("ready"):
                verification = await _verify_rea_mcp(
                    services=services,
                    channel=channel,
                    probe_hopper=probe_hopper,
                    # Status queries never persist a downgrade; a transient
                    # probe failure must not poison a healthy install.
                    persist_downgrade=False,
                )
                if not verification["ok"]:
                    payload = await asyncio.to_thread(
                        scan_rea_setup,
                        include_enhanced=include_enhanced,
                    )
            else:
                global _last_stale_probe_at, _stale_probe_in_flight
                if not _stale_probe_in_flight:
                    now = time.monotonic()
                    cooldown_expired = _last_stale_probe_at is None or (
                        now - _last_stale_probe_at
                        >= _STALE_PROBE_COOLDOWN_SECONDS
                    )
                    if cooldown_expired and _should_probe_stale_mcp(payload):
                        # The record read inside _should_probe_stale_mcp sits
                        # behind both gates above, so cooldown-window queries
                        # never block the event loop on a disk read.
                        _last_stale_probe_at = time.monotonic()
                        _stale_probe_in_flight = True
                        try:
                            verification = await _verify_rea_mcp(
                                services=services,
                                channel=channel,
                                probe_hopper=probe_hopper,
                                persist_downgrade=False,
                            )
                        finally:
                            _stale_probe_in_flight = False
                        if verification["ok"]:
                            payload = await asyncio.to_thread(
                                scan_rea_setup,
                                include_enhanced=include_enhanced,
                            )
                if not payload.get("ready"):
                    payload["capability_cards"] = []
                    payload["rea_inventory_diagnostics"] = {
                        "error": "REA base environment is not ready",
                    }
                    await channel.send_response(ws, req_id, ok=True, payload=payload)
                    return
            if include_enhanced:
                payload = await _attach_capability_cards(payload, verification)
            else:
                payload["capability_cards"] = []
                payload["rea_inventory_diagnostics"] = {
                    "mcp_tool_count": verification["tool_count"],
                    "mcp_verified": verification["ok"],
                    "error": verification.get("error"),
                    "hopper_ready": verification.get("hopper_ready"),
                    "hopper_probe_error": verification.get("hopper_probe_error"),
                }
            await channel.send_response(ws, req_id, ok=True, payload=payload)
        except Exception as exc:  # noqa: BLE001
            await channel.send_response(
                ws,
                req_id,
                ok=False,
                error=str(exc),
                code="REA_STATUS_FAILED",
            )

    async def _start_job(
        ws,
        req_id,
        *,
        kind: str,
        runner,
        steps: list[dict[str, Any]],
        plan: list[dict[str, Any]] | None = None,
    ) -> None:
        payload = _create_job(kind=kind, steps=steps, plan=plan)
        job_id = payload["job_id"]
        # Check and claim without an await in between so that concurrent
        # requests reusing the same queued job never start a second runner.
        # Keep this block await-free and on the event loop; the concurrency
        # tests in tests/unit_tests/extensions/test_rea_setup_handlers_job_dedupe.py
        # fail if either is broken.
        if payload["status"] == "queued" and job_id not in _JOB_RUNNER_IDS:
            _JOB_RUNNER_IDS.add(job_id)
            task = asyncio.create_task(runner(job_id))
            _JOB_TASKS.add(task)
            task.add_done_callback(_JOB_TASKS.discard)
            task.add_done_callback(lambda _task: _JOB_RUNNER_IDS.discard(job_id))
        await channel.send_response(ws, req_id, ok=True, payload=payload)

    async def _rea_base_install(ws, req_id, params, session_id, user_id=None):
        del params, session_id, user_id
        await _start_job(
            ws,
            req_id,
            kind="base",
            runner=lambda job_id: _run_base_job(
                job_id,
                services=services,
                channel=channel,
            ),
            steps=_base_steps(),
        )

    async def _rea_enhanced_install(ws, req_id, params, session_id, user_id=None):
        del session_id, user_id
        raw_ids = (params or {}).get("components")
        if raw_ids is None:
            selected_ids = None
        elif isinstance(raw_ids, list):
            selected_ids = [str(item).strip() for item in raw_ids if str(item).strip()]
        else:
            await channel.send_response(
                ws,
                req_id,
                ok=False,
                error="components must be an array",
                code="BAD_REQUEST",
            )
            return
        try:
            plan = await asyncio.to_thread(enhanced_component_plan, selected_ids)
            await _start_job(
                ws,
                req_id,
                kind="enhanced",
                runner=lambda job_id: _run_enhanced_job(
                    job_id,
                    selected_ids,
                    services=services,
                    channel=channel,
                ),
                steps=_enhanced_steps(plan),
                plan=plan,
            )
        except Exception as exc:  # noqa: BLE001
            await channel.send_response(
                ws,
                req_id,
                ok=False,
                error=str(exc),
                code="REA_ENHANCED_PLAN_FAILED",
            )

    async def _rea_setup_progress(ws, req_id, params, session_id, user_id=None):
        del session_id, user_id
        job_id = str((params or {}).get("job_id") or "").strip()
        payload = _job_payload(job_id)
        if not payload:
            await channel.send_response(
                ws,
                req_id,
                ok=False,
                error="REA install job not found",
                code="REA_SETUP_JOB_NOT_FOUND",
            )
            return
        await channel.send_response(ws, req_id, ok=True, payload=payload)

    async def _rea_component_configure(ws, req_id, params, session_id, user_id=None):
        del session_id, user_id
        component_id = str((params or {}).get("id") or "").strip()
        values = (params or {}).get("values")
        if not component_id or not isinstance(values, dict):
            await channel.send_response(
                ws,
                req_id,
                ok=False,
                error="id and values are required",
                code="BAD_REQUEST",
            )
            return
        try:
            await asyncio.to_thread(configure_component, component_id, values)
            verification = await _reload_and_verify_rea_mcp(
                services=services,
                channel=channel,
                probe_hopper=True,
            )
            scan = await asyncio.to_thread(scan_rea_setup)
            scan = await _attach_capability_cards(scan, verification)
            await channel.send_response(
                ws,
                req_id,
                ok=True,
                payload={
                    "configured": True,
                    "mcp_verified": verification["ok"],
                    "verification_error": verification.get("error"),
                    "scan": scan,
                },
            )
        except Exception as exc:  # noqa: BLE001
            await channel.send_response(
                ws,
                req_id,
                ok=False,
                error=str(exc),
                code="REA_COMPONENT_CONFIGURE_FAILED",
            )

    async def _rea_component_open(ws, req_id, params, session_id, user_id=None):
        del session_id, user_id
        component_id = str((params or {}).get("id") or "").strip()
        if not component_id:
            await channel.send_response(
                ws,
                req_id,
                ok=False,
                error="id is required",
                code="BAD_REQUEST",
            )
            return
        try:
            result = await asyncio.to_thread(open_rea_component, component_id)
            await channel.send_response(ws, req_id, ok=True, payload=result)
        except Exception as exc:  # noqa: BLE001
            await channel.send_response(
                ws,
                req_id,
                ok=False,
                error=str(exc),
                code="REA_COMPONENT_OPEN_FAILED",
            )

    async def _rea_setup_cancel(ws, req_id, params, session_id, user_id=None):
        del session_id, user_id
        job_id = str((params or {}).get("job_id") or "").strip()
        with _JOB_LOCK:
            job = _JOBS.get(job_id)
            cancel_event = _JOB_CANCEL_EVENTS.get(job_id)
            if job is None or cancel_event is None:
                payload = None
            else:
                cancel_event.set()
                job["message"] = "正在取消安装"
                job["updated_at"] = time.time()
                payload = dict(job)
        if payload is None:
            await channel.send_response(
                ws,
                req_id,
                ok=False,
                error="REA install job not found",
                code="REA_SETUP_JOB_NOT_FOUND",
            )
            return
        await channel.send_response(ws, req_id, ok=True, payload=payload)

    channel.register_method("rea.status.get", _rea_status_get)
    channel.register_method("rea.base.install", _rea_base_install)
    channel.register_method("rea.enhanced.install", _rea_enhanced_install)
    channel.register_method("rea.setup.install", _rea_base_install)
    channel.register_method("rea.setup.progress", _rea_setup_progress)
    channel.register_method("rea.setup.cancel", _rea_setup_cancel)
    channel.register_method("rea.component.configure", _rea_component_configure)
    channel.register_method("rea.component.open", _rea_component_open)


__all__ = ["register_rea_setup_handlers"]
