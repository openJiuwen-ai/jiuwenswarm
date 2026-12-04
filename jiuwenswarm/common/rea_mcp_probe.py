"""Synchronous REA MCP inventory probe for setup and coverage diagnostics."""

from __future__ import annotations

import asyncio
import json
import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Awaitable, Callable, Iterable
from pathlib import Path
from typing import Any


PROTOCOL_VERSION = "2025-11-25"
FUNCTIONAL_PROBE_TIMEOUT_SECONDS = 10.0
HOPPER_PROBE_PLATFORMS = {"darwin", "linux"}
GDB_TOOL_NAMES = (
    "start_gdb_session",
    "gdb_console",
    "gdb_session_status",
    "close_gdb_session",
)
TARGET_REQUIRED_PROBES = {
    "list_browser_targets",
    "list_cutter_sessions",
    "list_electron_targets",
    "list_javascript_runtime_targets",
}
FUNCTIONAL_TOOL_PROBES: dict[str, dict[str, Any]] = {
    "list_frida_devices": {},
    "list_cutter_sessions": {},
    "inspect_adb_client": {},
    "inspect_apktool_client": {},
    "inspect_with_objdump": {"operation": "section_headers"},
    "execute_rizin_command": {},
    "list_browser_targets": {"cdp_endpoint": "http://127.0.0.1:9222"},
    "list_electron_targets": {"cdp_endpoint": "http://127.0.0.1:9222"},
    "list_javascript_runtime_targets": {
        "inspector_endpoint": "http://127.0.0.1:9229",
    },
    "inspect_pcap_capture": {"detail": "summary"},
    "inspect_pcap_client": {},
    "inspect_wasm_artifact": {},
    "capture_process_scenario": {
        "working_directory": tempfile.gettempdir(),
        "terminal": {"columns": 20, "rows": 5, "scrollback": 0},
        "timeout_ms": 10000,
        "idle_timeout_ms": 10000,
        "settle_ms": 50,
    },
}


def _hopper_application_running() -> bool | None:
    """Return whether the user-facing Hopper application is running."""

    if sys.platform not in HOPPER_PROBE_PLATFORMS:
        return None
    ps_path = shutil.which("ps")
    if ps_path is None:
        return None
    try:
        result = subprocess.run(
            [ps_path, "-axo", "comm="],
            check=False,
            capture_output=True,
            text=True,
            timeout=3,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    process_names = {
        Path(line.strip()).name.casefold()
        for line in result.stdout.splitlines()
        if line.strip()
    }
    return bool(process_names & {"hopper", "hopper disassembler"})


def _process_probe_command() -> tuple[str, list[str]]:
    """Return a bounded no-op command for both source and frozen runtimes."""

    if getattr(sys, "frozen", False):
        if sys.platform.startswith("win"):
            return os.environ.get("COMSPEC", "C:\\Windows\\System32\\cmd.exe"), [
                "/d",
                "/c",
                "exit 0",
            ]
        for executable in ("/usr/bin/true", "/bin/true"):
            if Path(executable).is_file():
                return executable, []
        return "/bin/sh", ["-c", "exit 0"]
    return sys.executable, ["-c", "raise SystemExit(0)"]


def _reader(stdout, messages: queue.Queue[dict[str, Any] | BaseException]) -> None:
    try:
        while True:
            line = stdout.readline()
            if not line:
                return
            text = line.strip()
            if not text:
                continue
            messages.put(json.loads(text))
    except BaseException as exc:  # noqa: BLE001
        messages.put(exc)


def _send(process: subprocess.Popen[str], payload: dict[str, Any]) -> None:
    if process.stdin is None:
        raise RuntimeError("REA MCP stdin is unavailable")
    process.stdin.write(json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n")
    process.stdin.flush()


def mcp_record_environment(record: dict[str, Any]) -> dict[str, str]:
    """Build the same restricted environment used by the registered REA MCP."""

    from jiuwenswarm.common.rea_setup import _record_process_env, resolve_node_runtime

    runtime = resolve_node_runtime(str(record.get("command") or "").strip() or None)
    record_env = record.get("env")
    return _record_process_env(
        runtime,
        record_env if isinstance(record_env, dict) else None,
    )


def _receive(
    messages: queue.Queue[dict[str, Any] | BaseException],
    deadline: float,
    request_id: int,
) -> dict[str, Any]:
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError(f"Timed out waiting for REA MCP response {request_id}")
        try:
            item = messages.get(timeout=remaining)
        except queue.Empty as exc:
            raise TimeoutError(
                f"Timed out waiting for REA MCP response {request_id}"
            ) from exc
        if isinstance(item, BaseException):
            raise RuntimeError(str(item)) from item
        if item.get("id") == request_id:
            return item


def validate_tool_inventory(
    tools: list[dict[str, Any]],
    binary_session: dict[str, Any],
) -> dict[str, Any]:
    """Validate that ``tools/list`` equals the binary-session tool union."""

    listed_names = {
        str(tool.get("name") or tool.get("id") or "")
        for tool in tools
        if isinstance(tool, dict) and str(tool.get("name") or tool.get("id") or "")
    }
    availability = binary_session.get("tool_availability")
    availability = availability if isinstance(availability, dict) else {}
    availability_names = set()
    for group in availability.get("groups") or []:
        if not isinstance(group, dict):
            continue
        for name in group.get("names") or []:
            if str(name):
                availability_names.add(str(name))
    if listed_names != availability_names:
        missing = sorted(listed_names - availability_names)
        extra = sorted(availability_names - listed_names)
        raise RuntimeError(
            "REA tool inventory mismatch between tools/list and binary_session: "
            f"missing={missing[:8]}, extra={extra[:8]}"
        )
    return {
        "tool_names": sorted(listed_names),
        "availability_tool_count": len(availability_names),
        "inventory_verified": True,
    }


def binary_session_from_call_result(call_result: dict[str, Any]) -> dict[str, Any]:
    """Extract ``binary_session`` from a raw MCP ``tools/call`` result."""

    if not isinstance(call_result, dict):
        raise RuntimeError("binary_session returned no structured result")
    structured = call_result.get("structuredContent")
    binary_session = structured.get("result") if isinstance(structured, dict) else None
    if isinstance(binary_session, dict):
        return binary_session
    content = call_result.get("content")
    if isinstance(content, list):
        for item in content:
            text = item.get("text") if isinstance(item, dict) else None
            if not isinstance(text, str):
                continue
            try:
                parsed = json.loads(text)
            except json.JSONDecodeError:
                continue
            candidate = parsed.get("result") if isinstance(parsed, dict) else None
            if isinstance(candidate, dict):
                return candidate
    raise RuntimeError("binary_session returned no structured result")


def _tool_names(tools: Iterable[dict[str, Any]]) -> set[str]:
    return {
        str(tool.get("name") or tool.get("id") or "")
        for tool in tools
        if isinstance(tool, dict) and str(tool.get("name") or tool.get("id") or "")
    }


def _functional_probe_arguments(
    name: str,
    arguments: dict[str, Any],
    probe_root: Path,
) -> dict[str, Any]:
    call_arguments = dict(arguments)
    if name == "execute_rizin_command":
        call_arguments = {
            "path": sys.executable,
            "command": "iI",
            **call_arguments,
        }
    elif name == "inspect_with_objdump":
        call_arguments.setdefault("path", sys.executable)
    elif name == "inspect_wasm_artifact":
        wasm_path = probe_root / "empty-module.wasm"
        if not wasm_path.is_file():
            wasm_path.write_bytes(b"\0asm\x01\0\0\0")
        call_arguments.update(
            {
                "path": str(wasm_path),
                "glue_paths": [],
                "candidate_paths": [],
                "command_timeout_ms": 5000,
            }
        )
    elif name == "inspect_pcap_capture":
        pcap_path = probe_root / "empty.pcap"
        if not pcap_path.is_file():
            pcap_path.write_bytes(
                bytes.fromhex(
                    "d4c3b2a102000400"
                    "0000000000000000"
                    "ffff000001000000"
                )
            )
        call_arguments.update({"path": str(pcap_path)})
    elif name == "capture_process_scenario":
        executable, arguments = _process_probe_command()
        call_arguments.update(
            {
                "executable": executable,
                "arguments": arguments,
            }
        )
    return call_arguments


def _probe_error_text(call_result: dict[str, Any]) -> str:
    content = call_result.get("content")
    if isinstance(content, list):
        texts = [
            str(item.get("text") or "").strip()
            for item in content
            if isinstance(item, dict) and str(item.get("text") or "").strip()
        ]
        if texts:
            return "; ".join(texts)[-2000:]
    structured = call_result.get("structuredContent")
    if structured:
        return json.dumps(structured, ensure_ascii=False)[-2000:]
    return "REA tool returned an error"


def _probe_payload(call_result: dict[str, Any]) -> dict[str, Any]:
    structured = call_result.get("structuredContent")
    if isinstance(structured, dict):
        result = structured.get("result")
        if isinstance(result, dict):
            return result
        return structured
    content = call_result.get("content")
    if isinstance(content, list):
        for item in content:
            text = item.get("text") if isinstance(item, dict) else None
            if not isinstance(text, str):
                continue
            try:
                parsed = json.loads(text)
            except json.JSONDecodeError:
                continue
            if isinstance(parsed, dict):
                result = parsed.get("result")
                return result if isinstance(result, dict) else parsed
    return {}


def _semantic_probe_failure(
    name: str,
    payload: dict[str, Any],
) -> str | None:
    error = payload.get("error")
    if error:
        if isinstance(error, dict):
            return str(
                error.get("message")
                or error.get("reason")
                or json.dumps(error, ensure_ascii=False)
            )
        return str(error)
    if name == "list_frida_devices":
        devices = payload.get("devices")
        if isinstance(devices, list) and not devices:
            return "Frida returned no local or remote devices"
    if name == "list_cutter_sessions":
        sessions = payload.get("sessions")
        if isinstance(sessions, list) and not sessions:
            discovery = str(payload.get("discovery_status") or "no_live_bridge_found")
            return f"Cutter has no live bridge session ({discovery})"
    if name == "inspect_with_objdump":
        raw = payload.get("raw_result")
        if not isinstance(raw, dict):
            return "objdump returned no execution evidence"
        exit_code = raw.get("exit_code")
        if exit_code not in {0, "0", None}:
            stderr = str(raw.get("stderr") or "").strip()
            return f"objdump exited with {exit_code}: {stderr[-1000:]}"
        if not str(raw.get("stdout") or "").strip():
            return "objdump completed without producing output"
    return None


def normalize_functional_probe_result(
    name: str,
    call_result: Any = None,
    *,
    error: str | None = None,
) -> dict[str, Any]:
    """Normalize a safe tools/call probe into capability evidence."""

    failure_reason = (
        "target_required"
        if name in TARGET_REQUIRED_PROBES
        else "functional_probe_failed"
    )
    if error:
        return {
            "ok": False,
            "reason": failure_reason,
            "error": error,
        }
    result = call_result if isinstance(call_result, dict) else {}
    if bool(result.get("isError")):
        return {
            "ok": False,
            "reason": failure_reason,
            "error": _probe_error_text(result),
        }
    semantic_failure = _semantic_probe_failure(name, _probe_payload(result))
    if semantic_failure:
        return {
            "ok": False,
            "reason": failure_reason,
            "error": semantic_failure,
        }
    return {
        "ok": True,
        "reason": "available",
        "error": None,
    }


def combine_hopper_probe_results(
    open_result: dict[str, Any],
    overview_result: dict[str, Any] | None,
    close_result: dict[str, Any] | None,
    *,
    application_running: bool | None = None,
) -> dict[str, Any]:
    """Require open, real analysis and cleanup before Hopper is ready."""

    errors = []
    if open_result.get("ok") is not True:
        errors.append(f"open_binary: {open_result.get('error') or 'failed'}")
    if overview_result is None:
        errors.append("binary_overview: not run because open_binary failed")
    elif overview_result.get("ok") is not True:
        errors.append(f"binary_overview: {overview_result.get('error') or 'failed'}")
    if close_result is None:
        errors.append("close_binary: not observed")
    elif close_result.get("ok") is not True:
        errors.append(f"close_binary: {close_result.get('error') or 'failed'}")
    if errors:
        return {
            "ok": False,
            "reason": "functional_probe_failed",
            "error": "; ".join(errors)[-2000:],
            "application_running": application_running,
        }
    return {
        "ok": True,
        "reason": "available",
        "error": None,
        "application_running": application_running,
    }


async def _run_gdb_probe(
    call_tool: Callable[[str, dict[str, Any]], Awaitable[Any]],
    *,
    timeout: float,
) -> dict[str, Any]:
    """Start and close one empty owned GDB session."""

    try:
        started = await asyncio.wait_for(
            call_tool("start_gdb_session", {}),
            timeout=timeout,
        )
    except Exception as exc:  # noqa: BLE001
        return normalize_functional_probe_result("start_gdb_session", error=str(exc))
    start_probe = normalize_functional_probe_result("start_gdb_session", started)
    if start_probe.get("ok") is not True:
        return start_probe
    session_id = str(_probe_payload(started).get("session_id") or "").strip()
    if not session_id:
        return normalize_functional_probe_result(
            "start_gdb_session",
            error="GDB session response omitted session_id",
        )
    try:
        closed = await asyncio.wait_for(
            call_tool("close_gdb_session", {"session_id": session_id}),
            timeout=timeout,
        )
    except Exception as exc:  # noqa: BLE001
        return normalize_functional_probe_result("close_gdb_session", error=str(exc))
    close_probe = normalize_functional_probe_result("close_gdb_session", closed)
    if close_probe.get("ok") is not True:
        return close_probe
    return {
        "ok": True,
        "reason": "available",
        "error": None,
    }


async def run_functional_tool_probes(
    call_tool: Callable[[str, dict[str, Any]], Awaitable[Any]],
    tools: list[dict[str, Any]],
    *,
    timeout: float = FUNCTIONAL_PROBE_TIMEOUT_SECONDS,
    argument_overrides: dict[str, dict[str, Any]] | None = None,
) -> dict[str, dict[str, Any]]:
    """Call target-free provider diagnostics and retain per-tool evidence."""

    available = _tool_names(tools)

    async def run_probe(
        name: str,
        arguments: dict[str, Any],
    ) -> tuple[str, dict[str, Any]]:
        call_arguments = dict(arguments)
        call_arguments.update((argument_overrides or {}).get(name) or {})
        if name == "execute_rizin_command":
            call_arguments = {
                "path": sys.executable,
                "command": "iI",
                **call_arguments,
            }
        try:
            call_result = await asyncio.wait_for(
                call_tool(name, call_arguments),
                timeout=timeout,
            )
        except Exception as exc:  # noqa: BLE001
            return (
                name,
                normalize_functional_probe_result(
                    name,
                    error=str(exc) or type(exc).__name__,
                ),
            )
        return name, normalize_functional_probe_result(name, call_result)

    with tempfile.TemporaryDirectory(prefix="workswarm-rea-probe-") as probe_dir:
        probe_root = Path(probe_dir)
        probes = [
            (name, arguments)
            for name, arguments in FUNCTIONAL_TOOL_PROBES.items()
            if name in available
        ]
        completed = await asyncio.gather(
            *(
                run_probe(
                    name,
                    _functional_probe_arguments(name, arguments, probe_root),
                )
                for name, arguments in probes
            )
        )
    results = dict(completed)
    if sys.platform.startswith("linux") and "start_gdb_session" in available:
        gdb_probe = await _run_gdb_probe(call_tool, timeout=timeout)
        for name in GDB_TOOL_NAMES:
            if name in available:
                results[name] = dict(gdb_probe)
    return results


def probe_rea_mcp_inventory(
    record: dict[str, Any],
    *,
    timeout: float = 360.0,
    probe_hopper: bool = False,
) -> dict[str, Any]:
    """Return ``tools/list`` and ``binary_session`` from a temporary REA MCP."""

    command = str(record.get("command") or "").strip()
    args = [str(item) for item in record.get("args") or []]
    if not command:
        raise RuntimeError("REA MCP command is missing")
    env = mcp_record_environment(record)
    process = subprocess.Popen(  # noqa: S603
        [command, *args],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
        env=env,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
    )
    messages: queue.Queue[dict[str, Any] | BaseException] = queue.Queue()
    reader = threading.Thread(
        target=_reader,
        args=(process.stdout, messages),
        name="rea-mcp-inventory-reader",
        daemon=True,
    )
    reader.start()
    deadline = time.monotonic() + timeout
    probe_temp = tempfile.TemporaryDirectory(prefix="workswarm-rea-probe-")
    probe_root = Path(probe_temp.name)
    try:
        _send(
            process,
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": PROTOCOL_VERSION,
                    "capabilities": {},
                    "clientInfo": {"name": "workswarm-rea-setup", "version": "1.0.0"},
                },
            },
        )
        initialized = _receive(messages, deadline, 1)
        if initialized.get("error"):
            raise RuntimeError(str(initialized["error"]))
        _send(
            process,
            {
                "jsonrpc": "2.0",
                "method": "notifications/initialized",
                "params": {},
            },
        )
        _send(
            process,
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/list",
                "params": {},
            },
        )
        listed = _receive(messages, deadline, 2)
        if listed.get("error"):
            raise RuntimeError(str(listed["error"]))
        _send(
            process,
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "binary_session", "arguments": {}},
            },
        )
        called = _receive(messages, deadline, 3)
        if called.get("error"):
            raise RuntimeError(str(called["error"]))
        result = called.get("result") if isinstance(called.get("result"), dict) else {}
        binary_session = binary_session_from_call_result(result)
        tools = listed.get("result", {}).get("tools")
        if not isinstance(tools, list):
            raise RuntimeError("tools/list returned no tools")
        functional_probes: dict[str, dict[str, Any]] = {}
        available_tools = _tool_names(tools)
        next_request_id = 4
        for name, arguments in FUNCTIONAL_TOOL_PROBES.items():
            if name not in available_tools:
                continue
            call_arguments = _functional_probe_arguments(name, arguments, probe_root)
            request_id = next_request_id
            next_request_id += 1
            _send(
                process,
                {
                    "jsonrpc": "2.0",
                    "id": request_id,
                    "method": "tools/call",
                    "params": {"name": name, "arguments": call_arguments},
                },
            )
            probe_deadline = min(
                deadline,
                time.monotonic() + FUNCTIONAL_PROBE_TIMEOUT_SECONDS,
            )
            try:
                probed = _receive(messages, probe_deadline, request_id)
            except TimeoutError as exc:
                functional_probes[name] = normalize_functional_probe_result(
                    name,
                    error=str(exc),
                )
                continue
            error = probed.get("error")
            if error:
                functional_probes[name] = normalize_functional_probe_result(
                    name,
                    error=str(error),
                )
            else:
                functional_probes[name] = normalize_functional_probe_result(
                    name,
                    probed.get("result"),
                )
        if sys.platform.startswith("linux") and "start_gdb_session" in available_tools:
            request_id = next_request_id
            next_request_id += 1
            _send(
                process,
                {
                    "jsonrpc": "2.0",
                    "id": request_id,
                    "method": "tools/call",
                    "params": {"name": "start_gdb_session", "arguments": {}},
                },
            )
            try:
                started = _receive(
                    messages,
                    min(deadline, time.monotonic() + FUNCTIONAL_PROBE_TIMEOUT_SECONDS),
                    request_id,
                )
                start_error = started.get("error")
                gdb_probe = normalize_functional_probe_result(
                    "start_gdb_session",
                    error=str(start_error) if start_error else None,
                    call_result=None if start_error else started.get("result"),
                )
                session_id = (
                    str(_probe_payload(started.get("result") or {}).get("session_id") or "").strip()
                    if gdb_probe.get("ok") is True
                    else ""
                )
                if gdb_probe.get("ok") is True and not session_id:
                    gdb_probe = normalize_functional_probe_result(
                        "start_gdb_session",
                        error="GDB session response omitted session_id",
                    )
                if session_id:
                    request_id = next_request_id
                    next_request_id += 1
                    _send(
                        process,
                        {
                            "jsonrpc": "2.0",
                            "id": request_id,
                            "method": "tools/call",
                            "params": {
                                "name": "close_gdb_session",
                                "arguments": {"session_id": session_id},
                            },
                        },
                    )
                    closed = _receive(
                        messages,
                        min(deadline, time.monotonic() + FUNCTIONAL_PROBE_TIMEOUT_SECONDS),
                        request_id,
                    )
                    close_error = closed.get("error")
                    gdb_probe = normalize_functional_probe_result(
                        "close_gdb_session",
                        error=str(close_error) if close_error else None,
                        call_result=None if close_error else closed.get("result"),
                    )
            except TimeoutError as exc:
                gdb_probe = normalize_functional_probe_result(
                    "start_gdb_session",
                    error=str(exc),
                )
            for name in GDB_TOOL_NAMES:
                if name in available_tools:
                    functional_probes[name] = dict(gdb_probe)
        hopper_ready: bool | None = None
        hopper_probe_error: str | None = None
        if (
            probe_hopper
            and sys.platform in HOPPER_PROBE_PLATFORMS
            and {"open_binary", "close_binary"} <= available_tools
        ):
            hopper_application_running = _hopper_application_running()
            # Use a thin executable so the probe exercises the same provider
            # analysis path as a real target instead of only validating launch.
            probe_path = sys.executable
            request_id = next_request_id
            next_request_id += 1
            _send(
                process,
                {
                    "jsonrpc": "2.0",
                    "id": request_id,
                    "method": "tools/call",
                    "params": {
                        "name": "open_binary",
                        "arguments": {"path": probe_path, "provider_id": "hopper"},
                    },
                },
            )
            # Match REA's default Hopper startup budget. A shorter client
            # deadline reports a healthy but cold provider as unavailable.
            probe_deadline = min(deadline, time.monotonic() + 150)
            try:
                probed = _receive(messages, probe_deadline, request_id)
                error = probed.get("error")
                if error:
                    hopper_open_probe = normalize_functional_probe_result(
                        "open_binary",
                        error=str(error),
                    )
                else:
                    hopper_open_probe = normalize_functional_probe_result(
                        "open_binary",
                        probed.get("result"),
                    )
            except TimeoutError as exc:
                hopper_open_probe = normalize_functional_probe_result(
                    "open_binary",
                    error=str(exc),
                )
            hopper_overview_probe: dict[str, Any] | None = None
            if hopper_open_probe.get("ok") is True:
                request_id = next_request_id
                next_request_id += 1
                _send(
                    process,
                    {
                        "jsonrpc": "2.0",
                        "id": request_id,
                        "method": "tools/call",
                        "params": {"name": "binary_overview", "arguments": {}},
                    },
                )
                try:
                    probed = _receive(
                        messages,
                        min(deadline, time.monotonic() + 120),
                        request_id,
                    )
                    error = probed.get("error")
                    hopper_overview_probe = normalize_functional_probe_result(
                        "binary_overview",
                        error=str(error) if error else None,
                        call_result=None if error else probed.get("result"),
                    )
                except TimeoutError as exc:
                    hopper_overview_probe = normalize_functional_probe_result(
                        "binary_overview",
                        error=str(exc),
                    )

            request_id = next_request_id
            next_request_id += 1
            _send(
                process,
                {
                    "jsonrpc": "2.0",
                    "id": request_id,
                    "method": "tools/call",
                    "params": {"name": "close_binary", "arguments": {}},
                },
            )
            hopper_close_probe: dict[str, Any] | None = None
            try:
                closed = _receive(
                    messages,
                    min(deadline, time.monotonic() + 15),
                    request_id,
                )
                error = closed.get("error")
                hopper_close_probe = normalize_functional_probe_result(
                    "close_binary",
                    error=str(error) if error else None,
                    call_result=None if error else closed.get("result"),
                )
            except TimeoutError as exc:
                hopper_close_probe = normalize_functional_probe_result(
                    "close_binary",
                    error=str(exc),
                )
            hopper_probe = combine_hopper_probe_results(
                hopper_open_probe,
                hopper_overview_probe,
                hopper_close_probe,
                application_running=hopper_application_running,
            )
            functional_probes["hopper"] = hopper_probe
            hopper_ready = hopper_probe.get("ok") is True
            hopper_probe_error = str(hopper_probe.get("error") or "") or None
        if functional_probes:
            binary_session["functional_probes"] = functional_probes
        validation = validate_tool_inventory(tools, binary_session)
        return {
            "tools": tools,
            "binary_session": binary_session,
            "server_info": initialized.get("result", {}).get("serverInfo"),
            "functional_probe_results": functional_probes,
            "hopper_ready": hopper_ready,
            "hopper_probe_error": hopper_probe_error,
            **validation,
        }
    finally:
        probe_temp.cleanup()
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
