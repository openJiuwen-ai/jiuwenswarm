# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
from __future__ import annotations

import hashlib
import importlib.util
import inspect
import json
import logging
import os
import plistlib
import queue
import subprocess
import sys
import tarfile
import threading
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest


if importlib.util.find_spec("jiuwenswarm.common.rea_setup") is None:
    pytest.skip(
        "rea_setup is delivered by the preceding backend PR",
        allow_module_level=True,
    )

from jiuwenswarm.common import rea_setup


test_logger = logging.getLogger(__name__)


def _runtime(root: Path) -> rea_setup.NodeRuntime:
    node = root / "node.exe"
    npx = root / "npx.cmd"
    npx_cli = root / "node_modules" / "npm" / "bin" / "npx-cli.js"
    node.write_text("", encoding="utf-8")
    npx.write_text("", encoding="utf-8")
    npx_cli.parent.mkdir(parents=True)
    npx_cli.write_text("", encoding="utf-8")
    return rea_setup.NodeRuntime(node=node, npx=npx, npx_cli=npx_cli, version="26.13.0")


def test_supports_rea_node_uses_published_range() -> None:
    assert rea_setup.supports_rea_node("22.23.4")
    assert rea_setup.supports_rea_node("24.22.1")
    assert rea_setup.supports_rea_node("26.12.1")
    assert rea_setup.supports_rea_node("26.13.0")
    assert not rea_setup.supports_rea_node("22.23.3")
    assert not rea_setup.supports_rea_node("24.22.0")
    assert not rea_setup.supports_rea_node("26.12.0")
    assert not rea_setup.supports_rea_node("23.9.0")
    assert not rea_setup.supports_rea_node("25.0.0")


@pytest.mark.anyio
async def test_functional_probes_cover_multiple_provider_diagnostics() -> None:
    from jiuwenswarm.common.rea_mcp_probe import run_functional_tool_probes

    tools = [
        {"name": "list_frida_devices"},
        {"name": "list_cutter_sessions"},
        {"name": "inspect_adb_client"},
        {"name": "inspect_apktool_client"},
        {"name": "inspect_with_objdump"},
        {"name": "execute_rizin_command"},
        {"name": "list_browser_targets"},
        {"name": "list_electron_targets"},
        {"name": "list_javascript_runtime_targets"},
        {"name": "inspect_pcap_capture"},
        {"name": "inspect_pcap_client"},
        {"name": "inspect_wasm_artifact"},
        {"name": "capture_process_scenario"},
    ]
    calls = []
    wasm_payloads: list[bytes] = []
    pcap_payloads: list[bytes] = []

    async def call_tool(name: str, arguments: dict[str, object]):
        calls.append((name, arguments))
        if name == "inspect_wasm_artifact":
            wasm_payloads.append(Path(str(arguments["path"])).read_bytes())
        if name == "inspect_pcap_capture":
            pcap_payloads.append(Path(str(arguments["path"])).read_bytes())
        if name == "list_frida_devices":
            raise RuntimeError("bindings missing")
        if name == "inspect_apktool_client":
            return {
                "isError": True,
                "content": [{"text": "apktool executable missing"}],
            }
        if name in {
            "list_browser_targets",
            "list_electron_targets",
            "list_javascript_runtime_targets",
        }:
            return {
                "isError": True,
                "content": [{"text": "endpoint unreachable"}],
            }
        if name == "list_cutter_sessions":
            return {
                "isError": False,
                "structuredContent": {
                    "result": {
                        "sessions": [],
                        "discovery_status": "no_live_bridge_found",
                    },
                },
            }
        if name == "inspect_with_objdump":
            return {
                "isError": False,
                "structuredContent": {
                    "result": {
                        "raw_result": {
                            "exit_code": 0,
                            "stdout": "supported architectures",
                            "stderr": "",
                        }
                    }
                },
            }
        return {"isError": False}

    probes = await run_functional_tool_probes(call_tool, tools)

    assert {name for name, _arguments in calls} == {
        "list_frida_devices",
        "list_cutter_sessions",
        "inspect_adb_client",
        "inspect_apktool_client",
        "inspect_with_objdump",
        "execute_rizin_command",
        "list_browser_targets",
        "list_electron_targets",
        "list_javascript_runtime_targets",
        "inspect_pcap_capture",
        "inspect_pcap_client",
        "inspect_wasm_artifact",
        "capture_process_scenario",
    }
    assert probes["list_frida_devices"]["ok"] is False
    assert probes["list_cutter_sessions"]["ok"] is False
    assert "no_live_bridge_found" in probes["list_cutter_sessions"]["error"]
    assert probes["inspect_apktool_client"]["error"] == "apktool executable missing"
    assert probes["inspect_adb_client"]["ok"] is True
    assert probes["inspect_with_objdump"]["ok"] is True
    assert probes["list_browser_targets"]["ok"] is False
    assert probes["list_electron_targets"]["ok"] is False
    assert probes["list_javascript_runtime_targets"]["ok"] is False
    assert probes["inspect_pcap_capture"]["ok"] is True
    assert probes["inspect_pcap_client"]["ok"] is True
    assert probes["inspect_wasm_artifact"]["ok"] is True
    rizin_args = next(arguments for name, arguments in calls if name == "execute_rizin_command")
    assert rizin_args == {"path": str(Path(sys.executable)), "command": "iI"}
    process_args = next(
        arguments for name, arguments in calls if name == "capture_process_scenario"
    )
    objdump_args = next(
        arguments for name, arguments in calls if name == "inspect_with_objdump"
    )
    pcap_args = next(
        arguments for name, arguments in calls if name == "inspect_pcap_capture"
    )
    assert objdump_args == {
        "operation": "section_headers",
        "path": sys.executable,
    }
    assert pcap_payloads == [bytes.fromhex(
        "d4c3b2a1020004000000000000000000ffff000001000000"
    )]
    assert process_args["executable"] == sys.executable
    assert process_args["arguments"] == ["-c", "raise SystemExit(0)"]
    assert process_args["terminal"] == {"columns": 20, "rows": 5, "scrollback": 0}
    assert wasm_payloads == [b"\0asm\x01\0\0\0"]


def test_target_dependent_probe_failure_is_available_on_member() -> None:
    from jiuwenswarm.common.rea_capability import (
        _component_member_state,
        _component_state,
        _tool_member_state,
    )

    component = {"id": "chrome", "available": True}
    tool_states = {
        "list_browser_targets": {
            "available": False,
            "actual_reason": "target_required",
            "functional_verified": True,
        }
    }
    component_state = _component_state(
        component,
        ["list_browser_targets"],
        tool_states,
        {},
    )
    member_component_state = _component_member_state(
        component,
        ["list_browser_targets"],
        tool_states,
        {},
    )
    member_state = _tool_member_state(
        ["capture_browser_scenario", "list_browser_targets"],
        {
            "capture_browser_scenario": {
                "available": True,
                "actual_reason": "available",
            },
            "list_browser_targets": {
                "available": False,
                "actual_reason": "target_required",
            },
        },
    )

    assert component_state == "partial"
    assert member_component_state == "available"
    assert member_state == "available"


def test_tool_group_member_never_exposes_partial_state() -> None:
    from jiuwenswarm.common.rea_capability import _tool_member_state

    tool_states = {
        "capture_browser_scenario": {
            "available": True,
            "actual_reason": "available",
        },
        "list_electron_targets": {
            "available": False,
            "actual_reason": "target_required",
        },
    }

    assert _tool_member_state(
        ["capture_browser_scenario", "list_electron_targets"],
        tool_states,
    ) == "available"

    tool_states["capture_browser_scenario"] = {
        "available": False,
        "actual_reason": "target_required",
    }
    assert _tool_member_state(
        ["capture_browser_scenario", "list_electron_targets"],
        tool_states,
    ) == "available"


def test_objdump_probe_rejects_non_gnu_or_empty_output() -> None:
    from jiuwenswarm.common.rea_mcp_probe import normalize_functional_probe_result

    failed = normalize_functional_probe_result(
        "inspect_with_objdump",
        {
            "isError": False,
            "structuredContent": {
                "result": {
                    "raw_result": {
                        "exit_code": 1,
                        "stdout": "",
                        "stderr": "unknown argument '-i'",
                    }
                }
            },
        },
    )
    empty = normalize_functional_probe_result(
        "inspect_with_objdump",
        {
            "isError": False,
            "structuredContent": {
                "result": {
                    "raw_result": {
                        "exit_code": 0,
                        "stdout": "",
                        "stderr": "",
                    }
                }
            },
        },
    )

    assert failed["ok"] is False
    assert "unknown argument" in failed["error"]
    assert empty["ok"] is False
    assert "without producing output" in empty["error"]


@pytest.mark.anyio
async def test_gdb_probe_starts_and_closes_an_owned_session(monkeypatch) -> None:
    from jiuwenswarm.common import rea_mcp_probe

    monkeypatch.setattr(rea_mcp_probe.sys, "platform", "linux")
    calls = []

    async def call_tool(name: str, arguments: dict[str, object]):
        calls.append((name, arguments))
        if name == "start_gdb_session":
            return {
                "isError": False,
                "structuredContent": {
                    "result": {
                        "session_id": "00000000-0000-4000-8000-000000000001",
                        "mi_version": "mi3",
                    }
                },
            }
        return {
            "isError": False,
            "structuredContent": {"result": {"target_state": "none_observed"}},
        }

    probes = await rea_mcp_probe.run_functional_tool_probes(
        call_tool,
        [{"name": name} for name in rea_mcp_probe.GDB_TOOL_NAMES],
    )

    assert calls == [
        ("start_gdb_session", {}),
        (
            "close_gdb_session",
            {"session_id": "00000000-0000-4000-8000-000000000001"},
        ),
    ]
    assert all(probes[name]["ok"] is True for name in rea_mcp_probe.GDB_TOOL_NAMES)


def test_hopper_probe_requires_open_analysis_and_cleanup() -> None:
    from jiuwenswarm.common.rea_mcp_probe import (
        HOPPER_PROBE_PLATFORMS,
        combine_hopper_probe_results,
        probe_rea_mcp_inventory,
    )

    failed = {"ok": False, "error": "license expired"}
    succeeded = {"ok": True, "error": None}

    assert combine_hopper_probe_results(failed, None, succeeded)["ok"] is False
    assert combine_hopper_probe_results(succeeded, failed, succeeded)["ok"] is False
    assert combine_hopper_probe_results(succeeded, succeeded, failed)["ok"] is False
    assert combine_hopper_probe_results(
        succeeded,
        succeeded,
        succeeded,
        application_running=True,
    ) == {
        "ok": True,
        "reason": "available",
        "error": None,
        "application_running": True,
    }
    assert HOPPER_PROBE_PLATFORMS == {"darwin", "linux"}
    assert inspect.signature(probe_rea_mcp_inventory).parameters["timeout"].default == 360.0


def test_hopper_process_detection_distinguishes_running_application(monkeypatch) -> None:
    from jiuwenswarm.common import rea_mcp_probe

    monkeypatch.setattr(rea_mcp_probe.sys, "platform", "darwin")
    monkeypatch.setattr(rea_mcp_probe.shutil, "which", lambda _name: "/usr/bin/ps")

    def fake_run(argv, **_kwargs):
        assert argv[0] == "/usr/bin/ps"
        return subprocess.CompletedProcess(
            argv,
            0,
            "/Applications/Hopper Disassembler.app/Contents/MacOS/hopper\n",
            "",
        )

    monkeypatch.setattr(
        rea_mcp_probe.subprocess,
        "run",
        fake_run,
    )
    assert rea_mcp_probe._hopper_application_running() is True

    monkeypatch.setattr(
        rea_mcp_probe.subprocess,
        "run",
        lambda argv, **_kwargs: subprocess.CompletedProcess(argv, 0, "Finder\nTerminal\n", ""),
    )
    assert rea_mcp_probe._hopper_application_running() is False


def test_mcp_probe_receive_normalizes_queue_timeout() -> None:
    from jiuwenswarm.common.rea_mcp_probe import _receive

    with pytest.raises(TimeoutError, match="response 7"):
        _receive(queue.Queue(), time.monotonic() + 0.01, 7)


def test_frozen_process_probe_uses_a_platform_noop(monkeypatch) -> None:
    from jiuwenswarm.common import rea_mcp_probe

    monkeypatch.setattr(rea_mcp_probe.sys, "frozen", True, raising=False)
    monkeypatch.setattr(rea_mcp_probe.sys, "platform", "darwin")
    monkeypatch.setattr(rea_mcp_probe.Path, "is_file", lambda _path: True)
    assert rea_mcp_probe._process_probe_command() == ("/usr/bin/true", [])

    monkeypatch.setattr(rea_mcp_probe.sys, "platform", "win32")
    monkeypatch.setenv("COMSPEC", "C:\\Windows\\System32\\cmd.exe")
    assert rea_mcp_probe._process_probe_command() == (
        "C:\\Windows\\System32\\cmd.exe",
        ["/d", "/c", "exit 0"],
    )


def test_temporary_mcp_probe_uses_registered_record_environment(monkeypatch) -> None:
    from jiuwenswarm.common.rea_mcp_probe import mcp_record_environment

    monkeypatch.setenv("GHIDRA_INSTALL_DIR", "D:/host-only/ghidra")
    monkeypatch.setenv("JAVA_HOME", "D:/host-only/jdk")
    monkeypatch.setattr(rea_setup, "resolve_node_runtime", lambda _command: None)

    env = mcp_record_environment(
        {
            "command": "node.exe",
            "env": {"PATH": "C:/managed/node", "REA_RIZIN_COMMAND": "C:/rizin.exe"},
        }
    )

    assert env["PATH"] == "C:/managed/node"
    assert env["REA_RIZIN_COMMAND"] == "C:/rizin.exe"
    assert "GHIDRA_INSTALL_DIR" not in env
    assert "JAVA_HOME" not in env


def test_functional_probe_failure_downgrades_component_without_manifest_tool_mapping() -> None:
    from jiuwenswarm.common.rea_capability import build_capability_cards

    scan = {
        "platform_id": "windows-x64",
        "enhanced": [
            {"id": "java", "available": True, "install_mode": "managed"},
            {"id": "jadx", "available": True, "install_mode": "managed"},
            {"id": "adb", "available": True, "install_mode": "managed"},
            {"id": "apktool", "available": True, "install_mode": "managed"},
        ],
    }
    tool_names = [
        "inspect_android_package",
        "inspect_android_class",
        "inspect_android_method",
        "inspect_adb_client",
        "decode_android_resources",
    ]
    binary_session = {
        "tool_availability": {
            "groups": [
                {
                    "surface": "adb-provider",
                    "names": tool_names,
                    "available": True,
                    "reason": "available",
                }
            ]
        },
        "functional_probes": {
            "inspect_adb_client": {
                "ok": False,
                "reason": "functional_probe_failed",
                "error": "adb unavailable",
            }
        },
    }

    cards, _diagnostics = build_capability_cards(
        scan,
        binary_session,
        [{"name": name} for name in tool_names],
    )
    android = next(card for card in cards if card["id"] == "android")
    adb = next(member for member in android["members"] if member["id"] == "adb")

    assert adb["state"] == "missing"
    assert adb["tool_names"] == ["inspect_adb_client"]


def test_functional_probe_failure_overrides_available_provider_candidate() -> None:
    from jiuwenswarm.common.rea_capability import build_capability_cards

    scan = {
        "platform_id": "windows-x64",
        "enhanced": [
            {"id": "cutter", "available": True, "install_mode": "managed"},
        ],
    }
    binary_session = {
        "tool_availability": {
            "groups": [
                {
                    "surface": "native-provider",
                    "names": ["cutter_command", "list_cutter_sessions"],
                    "available": True,
                    "reason": "available",
                }
            ]
        },
        "analysis_provider_candidates": [
            {
                "provider": {"id": "cutter"},
                "availability": {"status": "available", "code": "ready"},
            }
        ],
        "functional_probes": {
            "list_cutter_sessions": {
                "ok": False,
                "reason": "functional_probe_failed",
                "error": "Cutter bridge is not running",
            }
        },
    }

    cards, _diagnostics = build_capability_cards(
        scan,
        binary_session,
        [{"name": "cutter_command"}, {"name": "list_cutter_sessions"}],
    )
    dynamic = next(card for card in cards if card["id"] == "dynamic")
    cutter = next(member for member in dynamic["members"] if member["id"] == "cutter")

    assert cutter["state"] == "missing"


def test_hopper_real_analysis_failure_keeps_installed_card_available() -> None:
    from jiuwenswarm.common.rea_capability import build_capability_cards

    scan = {
        "platform_id": "macos-arm64",
        "enhanced": [
            {
                "id": "hopper",
                "available": True,
                "install_mode": "rea_setup",
                "inventory": {"state": "configured"},
            },
        ],
    }
    binary_session = {
        "tool_availability": {
            "groups": [
                {
                    "surface": "hopper-provider",
                    "names": ["open_binary", "binary_overview", "close_binary"],
                    "available": True,
                    "reason": "available",
                }
            ]
        },
        "analysis_provider_candidates": [
            {
                "provider": {"id": "hopper"},
                "availability": {"status": "available", "code": None},
            }
        ],
        "functional_probes": {
            "hopper": {
                "ok": False,
                "reason": "functional_probe_failed",
                "error": "binary_overview: Hopper license expired",
            }
        },
    }

    cards, _diagnostics = build_capability_cards(
        scan,
        binary_session,
        [
            {"name": "open_binary"},
            {"name": "binary_overview"},
            {"name": "close_binary"},
        ],
    )
    hopper = next(card for card in cards if card["id"] == "hopper")

    assert hopper["state"] == "available"
    assert hopper["members"][0]["state"] == "available"
    assert hopper["members"][0]["reason"] == ""


def test_hopper_installed_without_probe_is_available() -> None:
    from jiuwenswarm.common.rea_capability import build_capability_cards

    scan = {
        "platform_id": "macos-arm64",
        "enhanced": [
            {
                "id": "hopper",
                "available": True,
                "install_mode": "rea_setup",
                "inventory": {"state": "configured"},
            },
        ],
    }
    binary_session = {
        "tool_availability": {
            "groups": [
                {
                    "surface": "hopper-provider",
                    "names": ["list_documents", "procedure_assembly"],
                    "available": True,
                    "reason": "available",
                }
            ]
        },
        "analysis_provider_candidates": [
            {
                "provider": {"id": "hopper"},
                "availability": {"status": "available", "code": None},
            }
        ],
    }

    cards, _diagnostics = build_capability_cards(
        scan,
        binary_session,
        [{"name": "list_documents"}, {"name": "procedure_assembly"}],
    )
    hopper = next(card for card in cards if card["id"] == "hopper")

    assert hopper["state"] == "available"
    assert hopper["members"][0]["state"] == "available"
    assert hopper["members"][0]["reason"] == ""


def test_hopper_installed_but_not_running_is_available() -> None:
    from jiuwenswarm.common.rea_capability import build_capability_cards

    scan = {
        "platform_id": "macos-arm64",
        "enhanced": [
            {
                "id": "hopper",
                "available": True,
                "install_mode": "rea_setup",
                "inventory": {"state": "configured"},
            },
        ],
    }
    binary_session = {
        "functional_probes": {
            "hopper": {
                "ok": False,
                "reason": "functional_probe_failed",
                "error": "Cannot launch Hopper! Connection is invalid.",
                "application_running": False,
            }
        },
    }

    cards, _diagnostics = build_capability_cards(scan, binary_session, [])
    hopper = next(card for card in cards if card["id"] == "hopper")

    assert hopper["state"] == "available"
    assert hopper["members"][0]["state"] == "available"
    assert hopper["members"][0]["reason"] == ""


def test_hopper_status_preserves_unsupported_and_missing_install() -> None:
    from jiuwenswarm.common.rea_capability import build_capability_cards

    binary_session = {
        "tool_availability": {
            "groups": [
                {
                    "surface": "hopper-provider",
                    "names": ["open_binary", "binary_overview", "close_binary"],
                    "available": True,
                    "reason": "available",
                }
            ]
        },
        "analysis_provider_candidates": [
            {
                "provider": {"id": "hopper"},
                "availability": {"status": "available", "code": None},
            }
        ],
    }
    tools = [
        {"name": "open_binary"},
        {"name": "binary_overview"},
        {"name": "close_binary"},
    ]
    unsupported_scan = {
        "platform_id": "windows-x64",
        "enhanced": [
            {
                "id": "hopper",
                "available": False,
                "state": "unsupported",
                "install_mode": "rea_setup",
            },
        ],
    }
    missing_scan = {"platform_id": "macos-arm64", "enhanced": []}
    failed_scan = {
        "platform_id": "macos-arm64",
        "enhanced": [
            {
                "id": "hopper",
                "available": False,
                "state": "failed",
                "install_mode": "rea_setup",
                "inventory": {"state": "discovered"},
            },
        ],
    }
    discovered_scan = {
        "platform_id": "macos-arm64",
        "enhanced": [
            {
                "id": "hopper",
                "available": True,
                "install_mode": "rea_setup",
                "inventory": {"state": "discovered"},
            },
        ],
    }

    unsupported_cards, _ = build_capability_cards(
        unsupported_scan,
        binary_session,
        tools,
    )
    missing_cards, _ = build_capability_cards(
        missing_scan,
        binary_session,
        tools,
    )
    failed_cards, _ = build_capability_cards(
        failed_scan,
        binary_session,
        tools,
    )
    discovered_cards, _ = build_capability_cards(
        discovered_scan,
        binary_session,
        tools,
    )

    assert next(card for card in unsupported_cards if card["id"] == "hopper")[
        "state"
    ] == "unsupported"
    assert next(card for card in missing_cards if card["id"] == "hopper")[
        "state"
    ] == "needs_action"
    failed_hopper = next(card for card in failed_cards if card["id"] == "hopper")
    assert failed_hopper["state"] == "needs_action"
    assert failed_hopper["members"][0]["state"] == "needs_action"
    assert next(card for card in discovered_cards if card["id"] == "hopper")[
        "state"
    ] == "needs_action"


def test_negative_pcap_and_wabt_probes_override_tool_catalog() -> None:
    from jiuwenswarm.common.rea_capability import build_capability_cards

    scan = {
        "platform_id": "macos-arm64",
        "enhanced": [
            {"id": "pcap", "available": True, "install_mode": "managed"},
            {"id": "wabt", "available": True, "install_mode": "managed"},
        ],
    }
    binary_session = {
        "tool_availability": {
            "groups": [
                {
                    "surface": "pcap-provider",
                    "names": ["inspect_pcap_client"],
                    "available": True,
                    "reason": "available",
                },
                {
                    "surface": "wabt-provider",
                    "names": ["inspect_wasm_artifact"],
                    "available": True,
                    "reason": "available",
                },
            ]
        },
        "functional_probes": {
            "inspect_pcap_client": {
                "ok": False,
                "reason": "functional_probe_failed",
                "error": "tshark missing",
            },
            "inspect_wasm_artifact": {
                "ok": False,
                "reason": "functional_probe_failed",
                "error": "wasm-validate missing",
            },
        },
    }

    cards, _diagnostics = build_capability_cards(
        scan,
        binary_session,
        [{"name": "inspect_pcap_client"}, {"name": "inspect_wasm_artifact"}],
    )
    network = next(card for card in cards if card["id"] == "network_firmware")
    script_formats = next(card for card in cards if card["id"] == "script_formats")
    pcap = next(member for member in network["members"] if member["id"] == "pcap")
    wabt = next(member for member in script_formats["members"] if member["id"] == "wabt")

    assert pcap["state"] == "missing"
    assert wabt["state"] == "missing"


def test_windows_rizin_available_on_any_supported_tool() -> None:
    from jiuwenswarm.common.rea_capability import (
        _actual_tool_states,
        _tool_states,
        build_capability_cards,
    )

    tools = [
        "start_rizin_debug_session",
        "execute_rizin_command",
        "rizin_debug_command",
        "rizin_debug_session_status",
        "close_rizin_debug_session",
    ]
    scan = {
        "platform_id": "windows-x64",
        "enhanced": [
            {"id": "rizin", "available": True, "install_mode": "managed"},
        ],
    }
    binary_session = {
        "tool_availability": {
            "groups": [
                {
                    "surface": "native-provider",
                    "names": tools,
                    "available": True,
                    "reason": "available",
                }
            ]
        },
        "functional_probes": {
            "execute_rizin_command": {
                "ok": True,
                "reason": "available",
                "error": None,
            }
        },
    }

    cards, _diagnostics = build_capability_cards(
        scan,
        binary_session,
        [{"name": name} for name in tools],
    )
    dynamic = next(card for card in cards if card["id"] == "dynamic")
    rizin = next(member for member in dynamic["members"] if member["id"] == "rizin")
    raw_states, _availability = _tool_states(binary_session)
    states = _actual_tool_states(
        raw_states,
        {},
        {},
        binary_session["functional_probes"],
        "windows-x64",
    )

    assert rizin["state"] == "available"
    assert states["execute_rizin_command"]["available"] is True
    assert states["start_rizin_debug_session"]["actual_reason"] == "unsupported_host"


def test_ensure_node_runtime_replaces_incompatible_managed_runtime(
    tmp_path: Path,
    monkeypatch,
) -> None:
    workspace = tmp_path / "workspace"
    root = workspace / "rea" / "runtimes" / "node" / "26.13.0"
    old_pkg = root / "node-runtime"
    old_pkg.mkdir(parents=True)
    for name in ("node.exe", "npx.cmd", "npx-cli.js"):
        (old_pkg / name).write_text("old", encoding="utf-8")
    (old_pkg / "version.txt").write_text("25.0.0", encoding="utf-8")

    platform_data = {
        "url": "https://example.invalid/node.zip",
        "sha256": "0" * 64,
        "destination": "rea/cache/node.zip",
        "extract_to": "rea/runtimes/node/26.13.0",
        "node": "node-runtime/node.exe",
        "npx": "node-runtime/npx.cmd",
        "npx_cli": "node-runtime/npx-cli.js",
        "archive_type": "zip",
    }
    manifest = {
        "version": "26.13.0",
        "npm_version": "11.20.0",
        "platforms": {"test-platform": platform_data},
    }
    archive = workspace / "rea" / "cache" / "node.zip"
    archive.parent.mkdir(parents=True)
    archive.write_bytes(b"archive")

    monkeypatch.setattr(rea_setup, "resolve_node_runtime", lambda *_args: None)
    monkeypatch.setattr(rea_setup, "_platform_id", lambda: "test-platform")
    monkeypatch.setattr(rea_setup, "load_node_runtime_manifest", lambda: manifest)
    monkeypatch.setattr(
        rea_setup,
        "_download_component_artifact",
        lambda *_args, **_kwargs: archive,
    )

    def fake_extract(_archive: Path, destination: Path, _archive_type: str) -> None:
        package = destination / "node-runtime"
        package.mkdir(parents=True)
        for name in ("node.exe", "npx.cmd", "npx-cli.js"):
            (package / name).write_text("new", encoding="utf-8")
        (package / "version.txt").write_text("26.13.0", encoding="utf-8")

    def fake_node_version(node: Path) -> str:
        return (node.parent / "version.txt").read_text(encoding="utf-8")

    monkeypatch.setattr(rea_setup, "_extract_archive_safely", fake_extract)
    monkeypatch.setattr(rea_setup, "_node_version", fake_node_version)

    runtime = rea_setup.ensure_node_runtime(workspace)

    assert runtime.version == "26.13.0"
    assert runtime.node == (root / "node-runtime" / "node.exe").resolve()
    assert (root / "node-runtime" / "version.txt").read_text(encoding="utf-8") == "26.13.0"
    assert not list(root.parent.glob(".26.13.0.staging-*"))
    assert not list(root.parent.glob(".26.13.0.backup-*"))


def test_ensure_node_runtime_repairs_missing_npm_tree_from_bound_runtime(
    tmp_path: Path,
    monkeypatch,
) -> None:
    workspace = tmp_path / "workspace"
    root = workspace / "rea" / "runtimes" / "node" / "26.13.0"
    node = root / "node-runtime" / "node.exe"
    npx = node.with_name("npx.cmd")
    node.parent.mkdir(parents=True)
    node.write_text("old", encoding="utf-8")
    npx.write_text("old", encoding="utf-8")
    (node.parent / "version.txt").write_text("26.13.0", encoding="utf-8")

    platform_data = {
        "url": "https://example.invalid/node.zip",
        "sha256": "0" * 64,
        "destination": "rea/cache/node.zip",
        "extract_to": "rea/runtimes/node/26.13.0",
        "node": "node-runtime/node.exe",
        "npx": "node-runtime/npx.cmd",
        "npx_cli": "node-runtime/node_modules/npm/bin/npx-cli.js",
        "archive_type": "zip",
    }
    manifest = {
        "version": "26.13.0",
        "npm_version": "11.20.0",
        "platforms": {"test-platform": platform_data},
    }
    archive = workspace / "rea" / "cache" / "node.zip"
    archive.parent.mkdir(parents=True)
    archive.write_bytes(b"archive")
    downloads = 0

    monkeypatch.setattr(rea_setup, "_candidate_node_paths", lambda: [])
    monkeypatch.setattr(rea_setup, "_platform_id", lambda: "test-platform")
    monkeypatch.setattr(rea_setup, "load_node_runtime_manifest", lambda: manifest)

    def download(*_args, **_kwargs) -> Path:
        nonlocal downloads
        downloads += 1
        return archive

    def fake_extract(_archive: Path, destination: Path, _archive_type: str) -> None:
        package = destination / "node-runtime"
        package.mkdir(parents=True)
        (package / "node.exe").write_text("new", encoding="utf-8")
        (package / "npx.cmd").write_text("new", encoding="utf-8")
        npx_cli = package / "node_modules" / "npm" / "bin" / "npx-cli.js"
        npx_cli.parent.mkdir(parents=True)
        npx_cli.write_text("new", encoding="utf-8")
        (package / "version.txt").write_text("26.13.0", encoding="utf-8")

    def fake_node_version(candidate: Path) -> str:
        return (candidate.parent / "version.txt").read_text(encoding="utf-8")

    monkeypatch.setattr(rea_setup, "_download_component_artifact", download)
    monkeypatch.setattr(rea_setup, "_extract_archive_safely", fake_extract)
    monkeypatch.setattr(rea_setup, "_node_version", fake_node_version)

    runtime = rea_setup.ensure_node_runtime(workspace, str(node))

    assert downloads == 1
    assert runtime.npx_cli.is_file()
    assert runtime.npx_cli == (
        root / "node-runtime" / "node_modules" / "npm" / "bin" / "npx-cli.js"
    ).resolve()


def test_ensure_node_runtime_uses_platform_specific_version(
    tmp_path: Path,
    monkeypatch,
) -> None:
    workspace = tmp_path / "workspace"
    root = workspace / "rea" / "runtimes" / "node" / "24.22.1"
    package = root / "node-runtime"
    package.mkdir(parents=True)
    for name in ("node", "npx", "npx-cli.js"):
        (package / name).write_text("runtime", encoding="utf-8")
    (package / "version.txt").write_text("24.22.1", encoding="utf-8")

    platform_data = {
        "version": "24.22.1",
        "npm_version": "11.19.1",
        "extract_to": "rea/runtimes/node/24.22.1",
        "node": "node-runtime/node",
        "npx": "node-runtime/npx",
        "npx_cli": "node-runtime/npx-cli.js",
    }
    manifest = {
        "version": "26.13.0",
        "npm_version": "11.20.0",
        "platforms": {"linux-arm64": platform_data},
    }

    monkeypatch.setattr(rea_setup, "resolve_node_runtime", lambda *_args: None)
    monkeypatch.setattr(rea_setup, "_platform_id", lambda: "linux-arm64")
    monkeypatch.setattr(rea_setup, "load_node_runtime_manifest", lambda: manifest)
    monkeypatch.setattr(
        rea_setup,
        "_node_version",
        lambda node: (node.parent / "version.txt").read_text(encoding="utf-8"),
    )

    runtime = rea_setup.ensure_node_runtime(workspace)

    assert runtime.version == "24.22.1"
    assert runtime.npm_version == "11.19.1"
    assert runtime.node == (package / "node").resolve()


def test_repair_missing_managed_node_files_preserves_existing_files(
    tmp_path: Path,
) -> None:
    root = tmp_path / "runtime"
    staging = tmp_path / "staging"
    node = root / "node-runtime" / "node.exe"
    package = staging / "node-runtime"
    node.parent.mkdir(parents=True)
    package.mkdir(parents=True)
    node.write_text("existing-node", encoding="utf-8")
    (node.parent / "npx.cmd").write_text("existing-npx", encoding="utf-8")
    (package / "node.exe").write_text("replacement-node", encoding="utf-8")
    (package / "npx.cmd").write_text("replacement-npx", encoding="utf-8")
    npx_cli = package / "node_modules" / "npm" / "bin" / "npx-cli.js"
    npx_cli.parent.mkdir(parents=True)
    npx_cli.write_text("replacement-npm", encoding="utf-8")

    rea_setup._repair_missing_managed_node_files(root, staging)

    assert node.read_text(encoding="utf-8") == "existing-node"
    assert (node.parent / "npx.cmd").read_text(encoding="utf-8") == "existing-npx"
    assert (
        root / "node-runtime" / "node_modules" / "npm" / "bin" / "npx-cli.js"
    ).read_text(encoding="utf-8") == "replacement-npm"


def test_run_preserves_windows_process_options(monkeypatch, mocker) -> None:
    monkeypatch.setattr(rea_setup, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)
    run = mocker.patch.object(subprocess, "run")
    argv = ["node.exe", "--version"]
    env = {"PATH": "C:/node"}

    rea_setup._run(argv, env=env, timeout=10)

    run.assert_called_once_with(
        argv,
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=10,
        env=env,
        creationflags=0x08000000,
    )


def test_ghidra_skips_native_build_on_windows(tmp_path: Path, monkeypatch, mocker) -> None:
    monkeypatch.setattr(rea_setup, "_platform_id", lambda: "windows-x64")
    run = mocker.patch.object(subprocess, "run")

    rea_setup._build_ghidra_macos_natives(tmp_path, {})

    run.assert_not_called()


def test_platform_id_uses_manifest_macos_names(monkeypatch) -> None:
    monkeypatch.setattr(rea_setup.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(rea_setup.platform, "machine", lambda: "arm64")
    assert rea_setup._platform_id() == "macos-arm64"

    monkeypatch.setattr(rea_setup.platform, "machine", lambda: "x86_64")
    assert rea_setup._platform_id() == "macos-x64"


def test_macos_12_is_the_minimum_supported_release(monkeypatch) -> None:
    monkeypatch.setattr(rea_setup.sys, "platform", "darwin")
    monkeypatch.setattr(rea_setup.platform, "mac_ver", lambda: ("11.7.10", (), ""))
    assert rea_setup._macos_version_supported() is False

    monkeypatch.setattr(rea_setup.platform, "mac_ver", lambda: ("12.0", (), ""))
    assert rea_setup._macos_version_supported() is True


def test_resolve_node_runtime_includes_bound_node_outside_search_paths(
    tmp_path: Path,
    monkeypatch,
) -> None:
    runtime = _runtime(tmp_path)
    monkeypatch.setattr(rea_setup, "_candidate_node_paths", lambda: [])
    monkeypatch.setattr(rea_setup, "_node_version", lambda _node: "26.13.0")

    resolved = rea_setup.resolve_node_runtime(runtime.node)

    assert resolved is not None
    assert resolved.node == runtime.node.resolve()
    assert resolved.npx_cli == runtime.npx_cli.resolve()


def test_resolve_node_runtime_accepts_bound_npx_path(
    tmp_path: Path,
    monkeypatch,
) -> None:
    runtime = _runtime(tmp_path)
    node_name = "node.exe" if os.name == "nt" else "node"
    npx_sibling = runtime.node.with_name(node_name)
    npx_sibling.write_text("", encoding="utf-8")
    monkeypatch.setattr(rea_setup, "_candidate_node_paths", lambda: [])
    monkeypatch.setattr(rea_setup, "_node_version", lambda _node: "26.13.0")

    resolved = rea_setup.resolve_node_runtime(runtime.npx)

    assert resolved is not None
    assert resolved.node == npx_sibling.resolve()

    resolved_from_cli = rea_setup.resolve_node_runtime(runtime.npx_cli)

    assert resolved_from_cli is not None
    assert resolved_from_cli.node == npx_sibling.resolve()


def test_resolve_node_runtime_uses_standard_unix_npx_cli_layout(
    tmp_path: Path,
    monkeypatch,
) -> None:
    prefix = tmp_path / "node-prefix"
    node = prefix / "bin" / "node"
    npx = prefix / "bin" / "npx"
    npx_cli = prefix / "lib" / "node_modules" / "npm" / "bin" / "npx-cli.js"
    package_json = npx_cli.parent.parent / "package.json"
    node.parent.mkdir(parents=True)
    node.write_text("", encoding="utf-8")
    npx.write_text("", encoding="utf-8")
    npx_cli.parent.mkdir(parents=True)
    npx_cli.write_text("", encoding="utf-8")
    package_json.write_text('{"version": "11.20.0"}', encoding="utf-8")
    monkeypatch.setattr(rea_setup, "_candidate_node_paths", lambda: [])
    monkeypatch.setattr(rea_setup, "_node_version", lambda _node: "26.13.0")

    resolved = rea_setup.resolve_node_runtime(node)

    assert resolved is not None
    assert resolved.npx_cli == npx_cli.resolve()
    assert resolved.npm_version == "11.20.0"


def test_scan_accepts_connected_npx_record_without_npx_cli(
    tmp_path: Path,
    monkeypatch,
) -> None:
    node = tmp_path / "bin" / "node"
    npx = tmp_path / "bin" / "npx"
    node.parent.mkdir(parents=True)
    node.write_text("", encoding="utf-8")
    npx.write_text("", encoding="utf-8")
    runtime = rea_setup.NodeRuntime(
        node=node,
        npx=npx,
        npx_cli=node.parent / "node_modules" / "npm" / "bin" / "npx-cli.js",
        version="26.13.0",
    )
    workspace = tmp_path / "workspace"
    state_path = workspace / "mcp" / "state.json"
    state_path.parent.mkdir(parents=True)
    state_path.write_text(
        json.dumps(
            {
                "mcp": {
                    "rea": {
                        "transport": "stdio",
                        "command": str(npx),
                        "args": ["-y", "rea-agents@6.8.0", "mcp"],
                        "env": {"PATH": str(npx.parent)},
                        "state": "connected",
                        "tool_count": 229,
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(rea_setup, "resolve_node_runtime", lambda *_args: runtime)
    monkeypatch.setattr(rea_setup, "_installed_rea_version", lambda _runtime: "6.8.0")
    monkeypatch.setattr(rea_setup, "ensure_rea_skill", lambda *_args: {})

    scan = rea_setup.scan_rea_setup(workspace, include_enhanced=False)

    assert scan["ready"] is True
    assert scan["base"][2]["ok"] is True
    assert scan["base"][2]["state"] == "connected"


def test_scan_requires_base_rea_mcp(tmp_path: Path, monkeypatch) -> None:
    runtime = _runtime(tmp_path)
    monkeypatch.setattr(rea_setup, "resolve_node_runtime", lambda *_args: runtime)
    monkeypatch.setattr(rea_setup, "_installed_rea_version", lambda _runtime: "6.8.0")

    scan = rea_setup.scan_rea_setup(tmp_path / "workspace")

    assert scan["ready"] is False
    assert [item["id"] for item in scan["base"]] == ["node_npx", "rea_dependencies", "rea_mcp"]
    assert scan["base"][0]["ok"] is True
    assert scan["base"][1]["ok"] is True
    assert scan["base"][2]["ok"] is False
    assert scan["enhanced_blocked_by_base"] is True
    assert scan["enhanced"] == []
    assert scan["enhanced_plan"]


def test_component_environment_ignores_unregistered_host_tool_paths(
    tmp_path: Path,
    monkeypatch,
) -> None:
    ghidra = tmp_path / "ghidra_12.1.4_PUBLIC"
    (ghidra / "Ghidra").mkdir(parents=True)
    (ghidra / "Ghidra" / "application.properties").write_text(
        "application.version=12.1.4\n",
        encoding="utf-8",
    )
    (ghidra / "support").mkdir()
    (ghidra / "support" / "analyzeHeadless.bat").write_text("", encoding="utf-8")
    monkeypatch.setenv("GHIDRA_INSTALL_DIR", str(ghidra))

    assert rea_setup._configured_component("ghidra", {})[0] is True

    with rea_setup._component_env_scope(
        rea_setup._record_process_env(None, {"PATH": os.environ.get("PATH", "")})
    ):
        assert rea_setup._configured_component("ghidra", {})[0] is False


def test_enhanced_scan_uses_registered_mcp_environment(
    tmp_path: Path,
    monkeypatch,
) -> None:
    runtime = _runtime(tmp_path)
    monkeypatch.setenv("GHIDRA_INSTALL_DIR", "D:/host-only/ghidra")
    monkeypatch.setattr(rea_setup, "_manifest_components", lambda: {})
    observed = {}

    def fake_scan(_runtime, _extra_env):
        observed.update(rea_setup._base_process_env())
        return []

    monkeypatch.setattr(rea_setup, "_scan_enhancements_via_rea", fake_scan)

    assert rea_setup._scan_enhancements(
        runtime,
        {"PATH": str(runtime.bin_dir)},
        tmp_path / "workspace",
    ) == []
    assert "GHIDRA_INSTALL_DIR" not in observed
    assert observed["PATH"].startswith(str(runtime.bin_dir))


def test_capability_card_requires_live_mcp_tool_not_only_component_discovery() -> None:
    from jiuwenswarm.common.rea_capability import build_capability_cards

    scan = {
        "platform_id": "windows-x64",
        "enhanced": [
            {"id": "java", "available": True},
            {"id": "ghidra", "available": True},
        ],
    }
    binary_session = {
        "analysis_provider_candidates": [
            {
                "provider": {"id": "ghidra", "name": "Ghidra"},
                "availability": {
                    "status": "unavailable",
                    "code": "not_configured",
                },
                "capabilities": [
                    {
                        "groups": [
                            {
                                "operations": [
                                    "binary_overview",
                                    "decompile_all",
                                    "procedure_pseudo_code",
                                    "procedure_assembly",
                                    "analyze_function",
                                ]
                            }
                        ]
                    }
                ],
            }
        ],
        "tool_availability": {
            "groups": [
                {
                    "surface": "native-provider",
                    "names": [
                        "binary_overview",
                        "decompile_all",
                        "procedure_pseudo_code",
                        "procedure_assembly",
                        "analyze_function",
                    ],
                    "available": False,
                    "reason": "target_required",
                }
            ]
        }
    }
    tools = [
        {"name": name}
        for name in binary_session["tool_availability"]["groups"][0]["names"]
    ]

    cards, _diagnostics = build_capability_cards(scan, binary_session, tools)
    ghidra = next(card for card in cards if card["id"] == "ghidra")

    assert ghidra["state"] == "not_installed"
    assert {member["state"] for member in ghidra["members"]} == {"missing"}


def test_target_required_is_available_only_when_provider_is_live() -> None:
    from jiuwenswarm.common.rea_capability import build_capability_cards

    scan = {
        "platform_id": "windows-x64",
        "enhanced": [{"id": "ghidra", "available": False}],
    }
    binary_session = {
        "analysis_provider_candidates": [
            {
                "provider": {"id": "ghidra", "name": "Ghidra"},
                "availability": {"status": "available", "code": None},
                "capabilities": [
                    {
                        "groups": [
                            {
                                "operations": [
                                    "binary_overview",
                                    "decompile_all",
                                    "procedure_pseudo_code",
                                    "procedure_assembly",
                                    "analyze_function",
                                ]
                            }
                        ]
                    }
                ],
            }
        ],
        "tool_availability": {
            "groups": [
                {
                    "surface": "native-provider",
                    "names": [
                        "binary_overview",
                        "decompile_all",
                        "procedure_pseudo_code",
                        "procedure_assembly",
                        "analyze_function",
                    ],
                    "available": False,
                    "reason": "target_required",
                }
            ]
        },
    }
    tools = [
        {"name": name}
        for name in binary_session["tool_availability"]["groups"][0]["names"]
    ]

    cards, _diagnostics = build_capability_cards(scan, binary_session, tools)
    ghidra = next(card for card in cards if card["id"] == "ghidra")

    assert ghidra["state"] == "available"
    assert next(
        member for member in ghidra["members"] if member["id"] == "ghidra"
    )["state"] == "available"


def test_target_free_native_capabilities_make_apple_provider_available() -> None:
    from jiuwenswarm.common.rea_capability import build_capability_cards

    native_tools = [
        "capture_native_ui_scenario",
        "demangle_swift",
        "inspect_macho",
        "inspect_plist",
        "list_architectures",
        "inspect_asset_catalog",
        "inspect_signature",
        "observe_native_ui",
        "observe_native_calls",
    ]
    binary_session = {
        "capabilities": [
            {
                "provider": {"id": "native-macos", "name": "macOS native"},
                "groups": [
                    {
                        "operations": native_tools,
                        "available": True,
                    }
                ],
            }
        ],
        "tool_availability": {
            "groups": [
                {
                    "surface": "native-provider",
                    "names": native_tools,
                    "available": False,
                    "reason": "target_required",
                }
            ]
        },
    }

    cards, _diagnostics = build_capability_cards(
        {"platform_id": "macos-arm64", "enhanced": []},
        binary_session,
        [{"name": name} for name in native_tools],
    )
    apple = next(card for card in cards if card["id"] == "apple")

    assert apple["state"] == "available"
    assert apple["members"][0]["state"] == "available"


def test_live_status_tool_cannot_promote_unavailable_components_to_partial() -> None:
    from jiuwenswarm.common.rea_capability import build_capability_cards

    scan = {
        "platform_id": "windows-x64",
        "enhanced": [
            {"id": "pcap", "available": False},
            {"id": "mitmproxy", "available": False},
            {"id": "firmware", "available": False},
            {"id": "sigrok", "available": False},
        ],
    }
    names = [
        "inspect_pcap_capture",
        "inspect_packet_capture",
        "inspect_packet_fields",
        "inspect_web_network_capture",
        "inspect_firmware_regions",
        "extract_firmware",
        "decode_signal_recording",
        "inspect_signal_decoders",
    ]
    binary_session = {
        "tool_availability": {
            "groups": [
                {
                    "surface": "native-provider",
                    "names": ["inspect_web_network_capture"],
                    "available": True,
                    "reason": "available",
                },
                {
                    "surface": "application",
                    "names": [
                        name
                        for name in names
                        if name != "inspect_web_network_capture"
                    ],
                    "available": False,
                    "reason": "provider_missing",
                },
            ]
        }
    }

    cards, _diagnostics = build_capability_cards(
        scan,
        binary_session,
        [{"name": name} for name in names],
    )
    network_firmware = next(
        card for card in cards if card["id"] == "network_firmware"
    )

    assert network_firmware["state"] == "not_installed"


def test_managed_component_uses_live_confirmation_tools() -> None:
    from jiuwenswarm.common.rea_capability import _component_state

    chrome = {
        "id": "chrome",
        "install_mode": "managed",
        "available": False,
        "status": "discovered",
        "inventory": {"state": "discovered"},
    }
    tool_states = {
        "list_browser_targets": {"available": True, "actual_reason": "available"},
        "capture_web_screenshot": {"available": True, "actual_reason": "available"},
    }

    assert _component_state(
        chrome,
        ["list_browser_targets", "capture_web_screenshot"],
        tool_states,
    ) == "available"


def test_rizin_available_on_any_tool_does_not_change_other_components() -> None:
    from jiuwenswarm.common.rea_capability import _component_state

    component = {
        "id": "rizin",
        "install_mode": "managed",
        "available": True,
        "status": "configured",
        "inventory": {"state": "configured"},
    }
    tool_states = {
        "execute_rizin_command": {
            "available": True,
            "actual_reason": "available",
            "functional_verified": True,
        },
        "start_rizin_debug_session": {
            "available": False,
            "actual_reason": "unsupported_host",
            "functional_verified": True,
        },
    }
    tools = list(tool_states)

    assert _component_state(
        component,
        tools,
        tool_states,
        available_on_any_tool=True,
    ) == "available"
    assert _component_state(
        {**component, "id": "cutter"},
        tools,
        tool_states,
    ) == "partial"


def test_frida_component_uses_live_device_probe() -> None:
    from jiuwenswarm.common.rea_capability import _component_state

    component = {
        "id": "frida",
        "install_mode": "managed",
        "available": True,
        "status": "configured",
        "inventory": {"state": "configured"},
    }

    assert _component_state(
        component,
        ["list_frida_devices"],
        {
            "list_frida_devices": {
                "available": True,
                "actual_reason": "available",
                "functional_verified": True,
            }
        },
    ) == "available"
    assert _component_state(
        component,
        ["list_frida_devices"],
        {
            "list_frida_devices": {
                "available": False,
                "actual_reason": "functional_probe_failed",
                "functional_verified": True,
            }
        },
    ) == "missing"


def test_discovered_managed_component_is_uninstalled_not_needing_config() -> None:
    from jiuwenswarm.common.rea_capability import _component_state

    chrome = {
        "id": "chrome",
        "install_mode": "managed",
        "available": False,
        "status": "discovered",
        "inventory": {"state": "discovered"},
    }

    assert _component_state(chrome, [], {}) == "missing"


def test_managed_component_with_unmet_dependency_is_uninstalled() -> None:
    from jiuwenswarm.common.rea_capability import _component_state

    component = {
        "id": "jadx",
        "install_mode": "managed",
        "install_supported": False,
        "available": False,
        "status": "not_configured",
        "inventory": {"state": "missing"},
    }

    assert _component_state(component, [], {}) == "missing"


def test_configured_manual_component_is_available_after_user_setup() -> None:
    from jiuwenswarm.common.rea_capability import _component_state

    component = {
        "id": "hopper",
        "install_mode": "manual",
        "install_supported": False,
        "available": True,
        "status": "configured",
        "inventory": {"state": "configured"},
    }

    assert _component_state(component, [], {}) == "available"
    assert _component_state(
        {
            **component,
            "available": False,
            "status": "missing",
            "inventory": {"state": "missing"},
        },
        [],
        {},
    ) == "missing"


def test_all_unavailable_components_follow_fixed_status_taxonomy() -> None:
    from jiuwenswarm.common.rea_capability import _component_state

    checked = 0
    for component_id, component in rea_setup._manifest_components().items():
        if not rea_setup._platform_supported(component):
            continue
        mode = str(component.get("install_mode") or "manual")
        state = _component_state(
            {
                "id": component_id,
                "install_mode": mode,
                "available": False,
                "status": "discovered",
                "inventory": {"state": "discovered"},
            },
            [],
            {},
        )
        assert state == "missing"
        checked += 1
    assert checked > 0


@pytest.mark.parametrize("inventory_state", ["discovered", "partial", "cached"])
def test_local_inventory_never_makes_component_available(
    tmp_path: Path,
    monkeypatch,
    inventory_state: str,
) -> None:
    monkeypatch.setattr(
        rea_setup,
        "_component_inventory",
        lambda *_args, **_kwargs: {
            "state": inventory_state,
            "detected": inventory_state == "discovered",
            "configured": False,
            "path": "/tmp/component",
            "paths": ["/tmp/component"],
            "reason": inventory_state,
        },
    )

    enriched = rea_setup._with_component_inventory(
        {
            "id": "hopper",
            "available": True,
            "status": "available",
        },
        {},
        tmp_path,
    )

    assert enriched["available"] is False
    assert enriched["local_state"] == inventory_state


def test_card_with_unsupported_member_cannot_be_fully_available() -> None:
    from jiuwenswarm.common.rea_capability import _card_state

    members = [
        {"id": "rizin", "state": "available"},
        {"id": "frida", "state": "available"},
        {"id": "gdb", "state": "unsupported"},
    ]

    assert _card_state(members, platform_matches=True) == "partial"
    assert _card_state(
        [{"id": "gdb", "state": "unsupported"}],
        platform_matches=True,
    ) == "unsupported"


def test_capability_card_projects_manifest_open_action() -> None:
    from jiuwenswarm.common.rea_capability import build_capability_cards

    cards, _diagnostics = build_capability_cards(
        {"platform_id": "macos-arm64", "enhanced": []},
        {},
        [],
    )
    hopper = next(card for card in cards if card["id"] == "hopper")

    assert hopper["open_component_id"] == "hopper"


def test_available_non_prerequisite_member_makes_card_partial() -> None:
    from jiuwenswarm.common.rea_capability import _card_state

    members = [
        {"id": "java", "state": "available", "prerequisite": True},
        {"id": "jadx", "state": "missing"},
        {"id": "adb", "state": "available"},
        {"id": "apktool", "state": "missing"},
    ]

    assert _card_state(members, platform_matches=True) == "partial"


def test_base_only_scan_skips_enhanced_probes(tmp_path: Path, monkeypatch) -> None:
    runtime = _runtime(tmp_path)
    monkeypatch.setattr(rea_setup, "resolve_node_runtime", lambda *_args: runtime)
    monkeypatch.setattr(rea_setup, "_installed_rea_version", lambda _runtime: "6.8.0")
    monkeypatch.setattr(
        rea_setup,
        "_mcp_registration_check",
        lambda *_args: {
            "id": "rea_mcp",
            "label": "REA MCP",
            "ok": True,
            "required": True,
            "state": "connected",
            "detail": "verified",
        },
    )
    monkeypatch.setattr(rea_setup, "ensure_rea_skill", lambda *_args: {})
    monkeypatch.setattr(
        rea_setup,
        "_scan_enhancements",
        lambda *_args: (_ for _ in ()).throw(
            AssertionError("base-only scans must not probe enhanced components")
        ),
    )

    scan = rea_setup.scan_rea_setup(tmp_path / "workspace", include_enhanced=False)

    assert scan["ready"] is True
    assert scan["base"]
    assert scan["enhanced"] == []
    assert scan["enhanced_plan"] == []


def test_component_inventory_distinguishes_detection_states(
    tmp_path: Path,
    monkeypatch,
) -> None:
    monkeypatch.setattr(rea_setup, "_platform_id", lambda: "windows-x64")
    workspace = tmp_path / "workspace"
    component = rea_setup._manifest_components()["adb"]
    artifact = rea_setup._component_artifact(component)
    cache = workspace / str(artifact["destination"])
    cache.parent.mkdir(parents=True)
    cache.write_bytes(b"downloaded")

    monkeypatch.setattr(rea_setup, "_configured_component", lambda *_args: (False, {}, None))
    monkeypatch.setattr(rea_setup, "_reuse_existing_component", lambda *_args: None)
    monkeypatch.setattr(rea_setup, "_partial_component_path", lambda *_args: None)

    cached = rea_setup._component_inventory("adb", {}, workspace)
    assert cached["state"] == "cached"
    assert cached["path"] == str(cache)

    monkeypatch.setattr(
        rea_setup,
        "_partial_component_path",
        lambda *_args: (str(cache), "found only part of the component"),
    )
    cache.unlink()
    partial = rea_setup._component_inventory("adb", {}, workspace)
    assert partial["state"] == "partial"

    discovered_path = tmp_path / "other" / "adb.exe"
    discovered_path.parent.mkdir()
    discovered_path.write_text("", encoding="utf-8")
    monkeypatch.setattr(
        rea_setup,
        "_reuse_existing_component",
        lambda *_args: ({"REA_ADB_PATH": str(discovered_path)}, "installed"),
    )
    discovered = rea_setup._component_inventory("adb", {}, workspace)
    assert discovered["state"] == "discovered"
    assert discovered["configured"] is False

    monkeypatch.setattr(
        rea_setup,
        "_configured_component",
        lambda *_args: (True, {"REA_ADB_PATH": str(discovered_path)}, str(discovered_path)),
    )
    configured = rea_setup._component_inventory(
        "adb",
        {"REA_ADB_PATH": str(discovered_path)},
        workspace,
    )
    assert configured["state"] == "configured"
    assert configured["configured"] is True


def test_component_inventory_rejects_unsupported_and_missing(
    tmp_path: Path,
    monkeypatch,
) -> None:
    monkeypatch.setattr(rea_setup, "_platform_id", lambda: "windows-x64")
    unsupported = rea_setup._component_inventory("firmware", {}, tmp_path / "workspace")
    assert unsupported["state"] == "unsupported"

    monkeypatch.setattr(rea_setup, "_configured_component", lambda *_args: (False, {}, None))
    monkeypatch.setattr(rea_setup, "_reuse_existing_component", lambda *_args: None)
    monkeypatch.setattr(rea_setup, "_partial_component_path", lambda *_args: None)
    missing = rea_setup._component_inventory("ida", {}, tmp_path / "workspace")
    assert missing["state"] == "missing"

    try:
        rea_setup.configure_component(
            "hopper",
            {"launcher_path": str(missing["path"] or "")},
            tmp_path / "workspace",
        )
    except ValueError as exc:
        assert "当前平台不支持" in str(exc)
    else:
        raise AssertionError("unsupported components must not accept configuration")


def test_component_inventory_contract_covers_manifest(
    tmp_path: Path,
    monkeypatch,
) -> None:
    monkeypatch.setattr(rea_setup, "_configured_component", lambda *_args: (False, {}, None))
    monkeypatch.setattr(rea_setup, "_reuse_existing_component", lambda *_args: None)
    monkeypatch.setattr(rea_setup, "_partial_component_path", lambda *_args: None)

    allowed_states = {"missing", "cached", "unsupported"}
    for component_id in rea_setup._manifest_components():
        inventory = rea_setup._component_inventory(component_id, {}, tmp_path / component_id)
        assert inventory["state"] in allowed_states
        assert isinstance(inventory["detected"], bool)
        assert isinstance(inventory["configured"], bool)


def test_component_inventory_detects_managed_tools_without_env(
    tmp_path: Path,
    monkeypatch,
) -> None:
    monkeypatch.setattr(rea_setup, "_platform_id", lambda: "windows-x64")
    workspace = tmp_path / "workspace"
    ghidra = workspace / "rea" / "tools" / "ghidra" / "12.1.4" / "ghidra_12.1.4_PUBLIC"
    (ghidra / "Ghidra").mkdir(parents=True)
    (ghidra / "Ghidra" / "application.properties").write_text(
        "application.version=12.1.4\n",
        encoding="utf-8",
    )
    (ghidra / "support").mkdir()
    (ghidra / "support" / "analyzeHeadless").write_text("", encoding="utf-8")

    adb = workspace / "rea" / "tools" / "adb" / "37.0.1" / "platform-tools" / "adb.exe"
    adb.parent.mkdir(parents=True)
    adb.write_text("", encoding="utf-8")

    jadx = workspace / "rea" / "tools" / "jadx" / "0.7.1" / "jadx-headless-mcp-0.7.1-all.jar"
    jadx.parent.mkdir(parents=True)
    jadx.write_bytes(b"jar")
    components = dict(rea_setup._manifest_components())
    jadx_component = dict(components["jadx"])
    jadx_artifact = dict(jadx_component["artifact"])
    jadx_artifact["size_bytes"] = len(b"jar")
    jadx_artifact["sha256"] = hashlib.sha256(b"jar").hexdigest()
    jadx_component["artifact"] = jadx_artifact
    components["jadx"] = jadx_component
    monkeypatch.setattr(rea_setup, "_manifest_components", lambda: components)

    apktool = workspace / "rea" / "tools" / "apktool" / "3.0.3" / "apktool.cmd"
    apktool.parent.mkdir(parents=True)
    apktool.write_text("", encoding="utf-8")

    pcap = workspace / "rea" / "tools" / "pcap" / "4.6.9" / "Wireshark"
    pcap.mkdir(parents=True)
    (pcap / "tshark.exe").write_text("", encoding="utf-8")
    (pcap / "capinfos.exe").write_text("", encoding="utf-8")

    monkeypatch.setattr(rea_setup, "_configured_component", lambda *_args: (False, {}, None))
    monkeypatch.setattr(rea_setup, "_find_pcap_tools", lambda *_args: None)
    for component_id in ("ghidra", "adb", "jadx", "apktool", "pcap"):
        inventory = rea_setup._component_inventory(component_id, {}, workspace)
        assert inventory["state"] == "discovered", component_id
        assert inventory["configured"] is False
        assert inventory["path"]


def test_new_managed_tools_are_detected_from_workspace_without_env(
    tmp_path: Path,
    monkeypatch,
) -> None:
    workspace = tmp_path / "workspace"
    paths = {
        "wabt": workspace
        / "rea"
        / "tools"
        / "wabt"
        / "1.0.42"
        / "wabt-1.0.42"
        / "bin"
        / "wasm-validate.exe",
        "kuna": workspace
        / "rea"
        / "tools"
        / "kuna"
        / "1.833"
        / "kuna.exe",
        "rizin": workspace
        / "rea"
        / "tools"
        / "rizin"
        / "0.9.1"
        / "bin"
        / "rizin.exe",
        "cutter": workspace
        / "rea"
        / "tools"
        / "cutter"
        / "2.5.0"
        / "cutter.exe",
    }
    for path in paths.values():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("", encoding="utf-8")
    monkeypatch.setattr(rea_setup, "_configured_component", lambda *_args: (False, {}, None))
    monkeypatch.setattr(rea_setup, "_cutter_bridge_readiness", lambda _path: (True, "ready"))
    monkeypatch.setattr(rea_setup, "_platform_id", lambda: "linux-x64")

    for component_id in paths:
        inventory = rea_setup._component_inventory(component_id, {}, workspace)
        assert inventory["state"] == "discovered", component_id
        assert inventory["configured"] is False
        assert inventory["path"]


def test_manifest_marks_jadx_installable_with_full_jdk(monkeypatch) -> None:
    monkeypatch.setattr(rea_setup, "_platform_id", lambda: "windows-x64")
    monkeypatch.setattr(rea_setup, "_java_full_jdk", lambda *_args, **_kwargs: True)

    item = rea_setup._apply_manifest_overlay({"id": "jadx"})
    adb = rea_setup._apply_manifest_overlay({"id": "adb"})
    apktool = rea_setup._apply_manifest_overlay({"id": "apktool"})
    java = rea_setup._apply_manifest_overlay({"id": "java"})
    ghidra = rea_setup._apply_manifest_overlay({"id": "ghidra"})
    pcap = rea_setup._apply_manifest_overlay({"id": "pcap"})

    assert item["install_mode"] == "managed"
    assert item["install_supported"] is True
    assert item["default_selected"] is True
    assert adb["install_supported"] is True
    assert apktool["install_supported"] is True
    assert java["install_supported"] is True
    assert ghidra["install_supported"] is True
    assert pcap["install_supported"] is True
    assert pcap["install_mode"] == "managed"


def test_macos_java_home_uses_bundle_contents_home(monkeypatch) -> None:
    monkeypatch.setattr(rea_setup, "_platform_id", lambda: "macos-arm64")

    env = rea_setup._component_env(rea_setup._manifest_components()["java"])

    assert env["JAVA_HOME"].endswith("jdk-21.0.13.1+2/Contents/Home")

    monkeypatch.setattr(rea_setup, "_platform_id", lambda: "windows-x64")

    windows_env = rea_setup._component_env(rea_setup._manifest_components()["java"])

    assert windows_env["JAVA_HOME"].endswith("jdk-21.0.13+9")


def test_macos_java_mirror_update_does_not_change_windows_artifact(monkeypatch) -> None:
    java = rea_setup._manifest_components()["java"]

    monkeypatch.setattr(rea_setup, "_platform_id", lambda: "macos-arm64")
    macos = rea_setup._component_artifact(java)
    assert macos["version"] == "21.0.13.1+2"
    assert macos["fallback_urls"][-1].endswith(
        "/Adoptium/21/jdk/aarch64/mac/"
        "OpenJDK21U-jdk_aarch64_mac_hotspot_21.0.13.1_2.tar.gz"
    )

    monkeypatch.setattr(rea_setup, "_platform_id", lambda: "windows-x64")
    windows = rea_setup._component_artifact(java)
    assert windows["version"] == "21.0.13+9"
    assert windows["url"].endswith(
        "/jdk-21.0.13%2B9/OpenJDK21U-jdk_x64_windows_hotspot_21.0.13_9.zip"
    )


def test_reuses_compatible_local_jdk_and_ghidra(
    tmp_path: Path,
    monkeypatch,
) -> None:
    ghidra = tmp_path / "ghidra_12.1.4_PUBLIC"
    (ghidra / "support").mkdir(parents=True)
    (ghidra / "support" / "analyzeHeadless").write_text("", encoding="utf-8")
    (ghidra / "Ghidra").mkdir()
    (ghidra / "Ghidra" / "application.properties").write_text(
        "application.version=12.1.4\n",
        encoding="utf-8",
    )
    java_home = tmp_path / "jdk-21"
    monkeypatch.setattr(rea_setup, "_java_full_jdk_home", lambda *_args, **_kwargs: java_home)

    java = rea_setup._reuse_existing_component(
        "java",
        {"GHIDRA_INSTALL_DIR": str(ghidra)},
    )
    found_ghidra = rea_setup._reuse_existing_component(
        "ghidra",
        {"GHIDRA_INSTALL_DIR": str(ghidra), "JAVA_HOME": str(java_home)},
    )

    assert java == ({"JAVA_HOME": str(java_home)}, "jdk-21")
    assert found_ghidra == ({"GHIDRA_INSTALL_DIR": str(ghidra.resolve())}, "12.1.4")


def test_ghidra_builds_macos_native_decompiler_through_gradle(
    tmp_path: Path,
    monkeypatch,
) -> None:
    ghidra = tmp_path / "ghidra_12.1.4_PUBLIC"
    gradle_dir = ghidra / "support" / "gradle"
    gradle_dir.mkdir(parents=True)
    gradlew = gradle_dir / "gradlew"
    gradlew.write_text("#!/bin/sh\n", encoding="utf-8")
    gradle_dir.joinpath("gradle-wrapper.properties").write_text(
        "distributionUrl=https\\://services.gradle.org/distributions/"
        "gradle-9.7.1-bin.zip\nnetworkTimeout=10000\n",
        encoding="utf-8",
    )

    def fake_run(argv, **kwargs):
        assert argv == [str(gradlew), "buildNatives"]
        assert kwargs["cwd"] == gradle_dir
        decompiler = (
            ghidra
            / "Ghidra"
            / "Features"
            / "Decompiler"
            / "build"
            / "os"
            / "mac_arm_64"
            / "decompile"
        )
        decompiler.parent.mkdir(parents=True)
        decompiler.write_text("", encoding="utf-8")
        decompiler.chmod(0o755)
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(rea_setup, "_platform_id", lambda: "macos-arm64")
    monkeypatch.setattr(subprocess, "run", fake_run)

    rea_setup._build_ghidra_macos_natives(
        ghidra,
        {"JAVA_HOME": str(tmp_path / "jdk")},
    )

    wrapper = (gradle_dir / "gradle-wrapper.properties").read_text(encoding="utf-8")
    assert "mirrors.cloud.tencent.com/gradle/gradle-9.7.1-bin.zip" in wrapper
    assert "networkTimeout=60000" in wrapper


def test_hopper_is_manual_on_macos_and_automatic_on_linux(monkeypatch) -> None:
    monkeypatch.setattr(rea_setup, "_platform_id", lambda: "macos-arm64")

    hopper = rea_setup._apply_manifest_overlay({"id": "hopper"})
    macos_plan = {
        item["id"]: item for item in rea_setup.enhanced_component_plan(["hopper"])
    }

    assert hopper["install_mode"] == "rea_setup"
    assert hopper["default_selected"] is True
    assert hopper["install_supported"] is False
    assert hopper["assisted_setup"]["inputs"][0]["env_key"] == "HOPPER_LAUNCHER_PATH"
    assert hopper["assisted_setup"]["inputs"][0]["placeholder"].endswith(
        "/Contents/MacOS/hopper"
    )
    assert hopper["assisted_setup"]["instructions"][-1] == (
        "点击路径输入框右侧的文件按钮，选择 Hopper 可执行文件。"
    )
    assert macos_plan["hopper"]["state"] == "needs_action"
    assert macos_plan["hopper"]["auto_install"] is False

    monkeypatch.setattr(rea_setup, "_platform_id", lambda: "linux-arm64")
    linux_plan = {
        item["id"]: item for item in rea_setup.enhanced_component_plan(["hopper"])
    }
    assert linux_plan["hopper"]["install_mode"] == "rea_setup"
    assert linux_plan["hopper"]["state"] == "planned"
    assert linux_plan["hopper"]["auto_install"] is True


def test_macos_hopper_is_skipped_by_enhanced_auto_install_without_changing_windows(
    tmp_path: Path,
    monkeypatch,
) -> None:
    hopper = next(
        component
        for component in rea_setup.load_component_manifest().get("components") or []
        if component.get("id") == "hopper"
    )
    monkeypatch.setattr(rea_setup, "_manifest_components", lambda: {"hopper": hopper})
    monkeypatch.setattr(rea_setup, "rea_mcp_record", lambda _workspace=None: None)
    monkeypatch.setattr(
        rea_setup,
        "_install_rea_hopper",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("Hopper must not enter enhanced auto install")
        ),
    )

    monkeypatch.setattr(rea_setup, "_platform_id", lambda: "macos-arm64")
    macos = rea_setup.install_managed_enhancements(
        tmp_path / "macos-workspace",
        selected_ids=["hopper"],
    )

    assert macos == {"env": {}, "results": []}

    monkeypatch.setattr(rea_setup, "_platform_id", lambda: "windows-x64")
    windows = rea_setup.install_managed_enhancements(
        tmp_path / "windows-workspace",
        selected_ids=["hopper"],
    )

    assert windows["results"][0]["state"] == "unsupported"


def test_macos_hopper_prefers_writable_system_applications(
    tmp_path: Path,
    monkeypatch,
) -> None:
    system_applications = tmp_path / "Applications"
    user_home = tmp_path / "home"
    system_applications.mkdir()
    user_home.mkdir()
    monkeypatch.setattr(
        rea_setup,
        "_MACOS_SYSTEM_APPLICATIONS",
        system_applications,
    )
    monkeypatch.setattr(rea_setup.Path, "home", lambda: user_home)
    monkeypatch.setattr(rea_setup.os, "access", lambda *_args: True)

    assert rea_setup._macos_hopper_install_root() == system_applications

    monkeypatch.setattr(rea_setup.os, "access", lambda *_args: False)
    assert rea_setup._macos_hopper_install_root() == user_home / "Applications"


def test_macos_hopper_uses_native_bundle_installer(
    tmp_path: Path,
    monkeypatch,
) -> None:
    monkeypatch.setattr(rea_setup, "_platform_id", lambda: "macos-arm64")
    monkeypatch.setattr(
        rea_setup,
        "_install_macos_hopper",
        lambda _workspace, **_kwargs: {
            "HOPPER_LAUNCHER_PATH": "/Applications/Hopper"
        },
    )

    env = rea_setup._install_rea_hopper(
        {},
        tmp_path / "workspace",
        None,
        component_start=0,
        component_end=1,
        label="Hopper",
    )

    assert env == {"HOPPER_LAUNCHER_PATH": "/Applications/Hopper"}


def test_macos_hopper_installer_places_signed_bundle_without_opening_it(
    tmp_path: Path,
    monkeypatch,
) -> None:
    home = tmp_path / "home"
    package = tmp_path / "Hopper-6.6.2-demo.dmg"
    package.write_bytes(b"dmg")
    commands: list[list[str]] = []
    download_artifacts: list[dict[str, object]] = []
    release = {
        "OS X": {
            "version": "6.6.2",
            "filename": (
                "https://www.hopperapp.com:443/downloader/public/"
                "Hopper-6.6.2-demo.dmg"
            ),
            "file_length": 3,
            "file_hash": "a" * 40,
        }
    }

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def read(self, _size):
            return json.dumps(release).encode("utf-8")

    def fake_run(argv, **_kwargs):
        commands.append(list(argv))
        if argv[0] == "hdiutil" and argv[1] == "attach":
            mount = Path(argv[argv.index("-mountpoint") + 1])
            app = mount / "Hopper Disassembler.app"
            launcher = app / "Contents" / "MacOS" / "hopper"
            launcher.parent.mkdir(parents=True)
            launcher.write_text("", encoding="utf-8")
            launcher.chmod(0o755)
        elif argv[0] == "ditto":
            staged = Path(argv[2])
            launcher = staged / "Contents" / "MacOS" / "hopper"
            launcher.parent.mkdir(parents=True)
            launcher.write_text("", encoding="utf-8")
            launcher.chmod(0o755)
        return subprocess.CompletedProcess(argv, 0, "", "")

    def fake_download(_component, _workspace, artifact, *_args, **_kwargs):
        download_artifacts.append(dict(artifact))
        return package

    monkeypatch.setattr(rea_setup.urllib.request, "urlopen", lambda *_args, **_kwargs: Response())
    monkeypatch.setattr(rea_setup, "_download_component_artifact", fake_download)
    monkeypatch.setattr(rea_setup, "_run", fake_run)
    monkeypatch.setattr(rea_setup.Path, "home", lambda: home)
    monkeypatch.setattr(
        rea_setup,
        "_macos_hopper_install_root",
        lambda: home / "Applications",
    )

    env = rea_setup._install_macos_hopper(tmp_path / "workspace")

    launcher = home / "Applications" / "Hopper Disassembler.app" / "Contents" / "MacOS" / "hopper"
    assert env == {"HOPPER_LAUNCHER_PATH": str(launcher)}
    assert launcher.is_file()
    assert all(command[0] != "open" for command in commands)
    assert download_artifacts[0]["retry_attempts"] == 3
    assert download_artifacts[0]["primary_timeout_seconds"] == 3600
    assert download_artifacts[0]["fallback_timeout_seconds"] == 3600


def test_macos_hopper_verification_accepts_configured_launcher(
    tmp_path: Path,
    monkeypatch,
) -> None:
    launcher = tmp_path / "hopper"
    launcher.write_text("", encoding="utf-8")
    monkeypatch.setattr(rea_setup, "_platform_id", lambda: "macos-arm64")
    monkeypatch.setattr(
        rea_setup,
        "_rea_cli_json",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("macOS Hopper verification must not require a GUI launch")
        ),
    )

    verification = rea_setup._verify_component(
        "hopper",
        None,
        {"HOPPER_LAUNCHER_PATH": str(launcher)},
    )

    assert verification["ok"] is True
    assert "Demo" in verification["detail"]


def test_open_rea_component_requires_manifest_authorization(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="不支持"):
        rea_setup.open_rea_component("ida", tmp_path / "workspace")


def test_open_rea_component_opens_macos_app_bundle(
    tmp_path: Path,
    monkeypatch,
) -> None:
    launcher = (
        tmp_path
        / "Hopper Disassembler.app"
        / "Contents"
        / "MacOS"
        / "Hopper"
    )
    launcher.parent.mkdir(parents=True)
    launcher.write_text("", encoding="utf-8")
    commands: list[list[str]] = []
    monkeypatch.setattr(rea_setup, "_platform_id", lambda: "macos-arm64")
    monkeypatch.setattr(rea_setup.sys, "platform", "darwin")
    monkeypatch.setattr(rea_setup, "_macos_version_supported", lambda: True)
    monkeypatch.setattr(rea_setup, "rea_mcp_record", lambda _workspace=None: None)
    monkeypatch.setattr(
        rea_setup,
        "_configured_component",
        lambda *_args: (True, {"HOPPER_LAUNCHER_PATH": str(launcher)}, str(launcher)),
    )
    monkeypatch.setattr(
        rea_setup,
        "_run",
        lambda argv, **_kwargs: (
            commands.append(list(argv))
            or subprocess.CompletedProcess(argv, 0, "", "")
        ),
    )

    result = rea_setup.open_rea_component("hopper", tmp_path / "workspace")

    app_bundle = tmp_path / "Hopper Disassembler.app"
    assert result["opened"] is True
    assert result["path"] == str(app_bundle)
    assert commands == [["open", str(app_bundle)]]


def test_open_rea_component_uses_manifest_discovered_launcher(
    tmp_path: Path,
    monkeypatch,
) -> None:
    launcher = (
        tmp_path
        / "Hopper Disassembler.app"
        / "Contents"
        / "MacOS"
        / "Hopper"
    )
    launcher.parent.mkdir(parents=True)
    launcher.write_text("", encoding="utf-8")
    monkeypatch.setattr(rea_setup, "_platform_id", lambda: "macos-arm64")
    monkeypatch.setattr(rea_setup.sys, "platform", "darwin")
    monkeypatch.setattr(rea_setup, "_macos_version_supported", lambda: True)
    monkeypatch.setattr(rea_setup, "rea_mcp_record", lambda _workspace=None: None)
    monkeypatch.setattr(
        rea_setup,
        "_configured_component",
        lambda *_args: (False, {}, None),
    )
    monkeypatch.setattr(
        rea_setup,
        "_reuse_existing_component",
        lambda *_args: ({"HOPPER_LAUNCHER_PATH": str(launcher)}, "installed"),
    )
    monkeypatch.setattr(
        rea_setup,
        "_run",
        lambda argv, **_kwargs: subprocess.CompletedProcess(argv, 0, "", ""),
    )

    result = rea_setup.open_rea_component("hopper", tmp_path / "workspace")

    assert result["opened"] is True
    assert result["path"] == str(tmp_path / "Hopper Disassembler.app")


def test_persist_detected_component_env_writes_discovered_hopper(
    tmp_path: Path,
    monkeypatch,
) -> None:
    workspace = tmp_path / "workspace"
    launcher = (
        tmp_path
        / "Hopper Disassembler.app"
        / "Contents"
        / "MacOS"
        / "Hopper"
    )
    launcher.parent.mkdir(parents=True)
    launcher.write_text("", encoding="utf-8")
    persisted = []
    monkeypatch.setattr(rea_setup, "_platform_supported", lambda *_args: True)
    monkeypatch.setattr(rea_setup, "_auto_install_supported", lambda *_args: True)
    monkeypatch.setattr(
        rea_setup,
        "rea_mcp_record",
        lambda _workspace=None: {"command": "node", "env": {}},
    )
    monkeypatch.setattr(
        rea_setup,
        "_configured_component",
        lambda *_args: (False, {}, None),
    )
    monkeypatch.setattr(
        rea_setup,
        "_reuse_existing_component",
        lambda *_args: ({"HOPPER_LAUNCHER_PATH": str(launcher)}, "installed"),
    )
    monkeypatch.setattr(
        rea_setup,
        "_persist_rea_env",
        lambda path, env: persisted.append((path, env)),
    )

    result = rea_setup.persist_detected_component_env("hopper", workspace)

    assert result == {"HOPPER_LAUNCHER_PATH": str(launcher)}
    assert persisted == [
        (workspace, {"HOPPER_LAUNCHER_PATH": str(launcher)}),
    ]


def test_pcap_is_automatically_installed_from_verified_macos_dmg(monkeypatch) -> None:
    monkeypatch.setattr(rea_setup, "_platform_id", lambda: "macos-arm64")

    pcap = rea_setup._apply_manifest_overlay({"id": "pcap", "detected": False})
    artifact = rea_setup._component_artifact(rea_setup._manifest_components()["pcap"])

    assert pcap["install_supported"] is True
    assert pcap.get("code") != "unsupported_host"
    assert artifact["url"].startswith("https://mirrors.tuna.tsinghua.edu.cn/")
    assert any("mirror.nju.edu.cn" in url for url in artifact["fallback_urls"])
    assert artifact["archive_type"] == "dmg"
    assert artifact["sha256"] == (
        "10bd54ccdc3f40457f6a1f0c517bc93703fcb327c4cd4b93002e7a623dacbf38"
    )
    assert rea_setup._component_installer(
        rea_setup._manifest_components()["pcap"]
    ) is None


def test_pcap_windows_keeps_existing_msi_installer(monkeypatch) -> None:
    monkeypatch.setattr(rea_setup, "_platform_id", lambda: "windows-x64")
    component = rea_setup._manifest_components()["pcap"]

    artifact = rea_setup._component_artifact(component)
    installer = rea_setup._component_installer(component)

    assert artifact["url"] == (
        "https://2.na.dl.wireshark.org/win64/all-versions/"
        "Wireshark-4.6.9-x64.msi"
    )
    assert artifact["fallback_urls"] == [
        "https://1.na.dl.wireshark.org/win64/all-versions/Wireshark-4.6.9-x64.msi",
        "https://www.wireshark.org/download/win64/all-versions/Wireshark-4.6.9-x64.msi",
        "https://mirrors.tuna.tsinghua.edu.cn/wireshark/win64/all-versions/Wireshark-4.6.9-x64.msi",
    ]
    assert installer == {
        "type": "msi_admin",
        "target": "rea/tools/pcap/4.6.9",
        "timeout_seconds": 600,
    }


def test_msi_admin_install_discovers_pcap_tools(tmp_path: Path, monkeypatch) -> None:
    target = tmp_path / "workspace" / "rea" / "tools" / "pcap" / "4.6.9"
    tshark = target / "Wireshark" / "tshark.exe"
    capinfos = target / "Wireshark" / "capinfos.exe"
    tshark.parent.mkdir(parents=True)
    tshark.write_text("", encoding="utf-8")
    capinfos.write_text("", encoding="utf-8")
    monkeypatch.setattr(
        rea_setup,
        "_run",
        lambda *_args, **_kwargs: subprocess.CompletedProcess([], 0, "", ""),
    )
    monkeypatch.setattr(rea_setup, "_platform_id", lambda: "windows-x64")
    component = rea_setup._manifest_components()["pcap"]

    env = rea_setup._install_msi_admin_component(
        component,
        tmp_path / "Wireshark.msi",
        tmp_path / "workspace",
        None,
        component_id="pcap",
        component_start=30,
        component_end=40,
        label="PCAP 分析",
    )

    assert env == {
        "REA_TSHARK_COMMAND": str(tshark),
        "REA_CAPINFOS_COMMAND": str(capinfos),
    }


def test_managed_macos_wireshark_is_discovered_without_env(
    tmp_path: Path,
    monkeypatch,
) -> None:
    workspace = tmp_path / "workspace"
    binaries = (
        workspace
        / "rea"
        / "tools"
        / "pcap"
        / "4.6.9"
        / "Wireshark.app"
        / "Contents"
        / "MacOS"
    )
    binaries.mkdir(parents=True)
    tshark = binaries / "tshark"
    capinfos = binaries / "capinfos"
    tshark.write_text("", encoding="utf-8")
    capinfos.write_text("", encoding="utf-8")
    monkeypatch.setattr(rea_setup, "_find_pcap_tools", lambda *_args: None)

    reused = rea_setup._reuse_existing_component("pcap", {}, workspace)

    assert reused == (
        {
            "REA_TSHARK_COMMAND": str(tshark),
            "REA_CAPINFOS_COMMAND": str(capinfos),
        },
        "installed",
    )


def test_manifest_exposes_component_specific_guidance() -> None:
    ghidra = rea_setup._apply_manifest_overlay({"id": "ghidra"})
    ida = rea_setup._apply_manifest_overlay({"id": "ida"})
    hopper = rea_setup._apply_manifest_overlay({"id": "hopper"})
    adb = rea_setup._apply_manifest_overlay({"id": "adb"})
    apktool = rea_setup._apply_manifest_overlay({"id": "apktool"})

    assert ghidra["assisted_setup"]["inputs"][0]["type"] == "directory"
    assert "support/analyzeHeadless" in ghidra["assisted_setup"]["inputs"][0]["probe_files"]
    assert ida["assisted_setup"]["required_any"] == ["ida_config_path", "registration_json"]
    assert any("ida-pro-mcp" in link["url"] for link in ida["assisted_setup"]["links"])
    assert hopper["assisted_setup"]["inputs"][0]["expect"] == "executable"
    assert any("hopperapp.com" in link["url"] for link in hopper["assisted_setup"]["links"])
    assert adb["assisted_setup"]["inputs"][0]["env_key"] == "REA_ADB_PATH"
    assert apktool["assisted_setup"]["inputs"][0]["env_key"] == "REA_APKTOOL_COMMAND"


def test_install_writes_pinned_mcp_record(tmp_path: Path, monkeypatch) -> None:
    runtime = _runtime(tmp_path)
    workspace = tmp_path / "workspace"
    monkeypatch.setattr(rea_setup, "_platform_id", lambda: "windows-x64")
    monkeypatch.setattr(rea_setup, "resolve_node_runtime", lambda *_args: runtime)
    monkeypatch.setattr(
        rea_setup,
        "_npx_command",
        lambda *_args, **_kwargs: subprocess.CompletedProcess(
            args=[],
            returncode=0,
            stdout="6.8.0\n",
            stderr="",
        ),
    )
    monkeypatch.setattr(rea_setup, "_installed_rea_version", lambda _runtime: "6.8.0")
    monkeypatch.setenv("JAVA_HOME", "D:/existing/jdk")
    monkeypatch.setenv("GHIDRA_INSTALL_DIR", "D:/existing/ghidra")
    monkeypatch.setattr(rea_setup, "_scan_enhancements", lambda *_args: [])
    enhanced_calls: list[bool] = []
    monkeypatch.setattr(
        rea_setup,
        "install_managed_enhancements",
        lambda *_args, **_kwargs: enhanced_calls.append(True) or {"env": {}, "results": []},
    )

    scan = rea_setup.install_rea_base(workspace)

    assert enhanced_calls == []
    assert scan["base"][2]["ok"] is False
    state_path = workspace / "mcp" / "state.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    record = state["mcp"]["rea"]
    assert record["command"] == str(runtime.node)
    assert str(runtime.npx_cli) in record["args"]
    assert "rea-agents@6.8.0" in record["args"]
    assert record["args"][-1] == "mcp"
    assert record["state"] == "registered"
    assert set(record["env"]) == {"PATH"}
    rea_setup.mark_rea_mcp_state("connected", workspace, tool_count=229)
    refreshed = rea_setup.scan_rea_setup(workspace)
    assert refreshed["base"][2]["ok"] is True
    assert refreshed["base"][2]["tool_count"] == 229


def test_macos_base_install_defers_frida_to_enhanced_capability(
    tmp_path: Path,
    monkeypatch,
) -> None:
    runtime = _runtime(tmp_path)
    workspace = tmp_path / "workspace"
    npx_envs: list[dict[str, str] | None] = []
    monkeypatch.setattr(rea_setup, "_platform_id", lambda: "macos-arm64")
    monkeypatch.setattr(rea_setup, "_macos_version_supported", lambda: True)
    monkeypatch.setattr(rea_setup, "ensure_node_runtime", lambda *_args: runtime)

    def fake_npx(*_args, **kwargs):
        npx_envs.append(kwargs.get("extra_env"))
        return subprocess.CompletedProcess([], 0, "6.8.0\n", "")

    monkeypatch.setattr(rea_setup, "_npx_command", fake_npx)
    monkeypatch.setattr(rea_setup, "scan_rea_setup", lambda _workspace=None: {"ready": True})
    monkeypatch.setattr(
        rea_setup,
        "_install_rea_macos_frida_prebuild",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("base install must not install Frida")
        ),
    )

    result = rea_setup.install_rea_base(workspace)

    assert result == {"ready": True, "enhanced_install_results": []}
    assert npx_envs == [{"npm_config_ignore_scripts": "true"}]


def test_old_macos_fails_base_install_before_writing(
    tmp_path: Path,
    monkeypatch,
) -> None:
    monkeypatch.setattr(rea_setup, "_platform_id", lambda: "macos-arm64")
    monkeypatch.setattr(rea_setup, "_macos_version_supported", lambda: False)
    workspace = tmp_path / "workspace"

    try:
        rea_setup.install_rea_base(workspace)
    except RuntimeError as exc:
        assert "macOS 12" in str(exc)
    else:
        raise AssertionError("macOS versions below 12 must be rejected")

    assert not (workspace / "mcp" / "state.json").exists()


def test_cancelled_base_install_stops_before_writing(tmp_path: Path, monkeypatch) -> None:
    runtime = _runtime(tmp_path)
    workspace = tmp_path / "workspace"
    monkeypatch.setattr(rea_setup, "resolve_node_runtime", lambda *_args: runtime)
    monkeypatch.setattr(
        rea_setup,
        "_npx_command",
        lambda *_args, **_kwargs: subprocess.CompletedProcess([], 0, "6.8.0\n", ""),
    )

    try:
        rea_setup.install_rea_base(workspace, cancel_check=lambda: True)
    except rea_setup.InstallCancelled:
        pass
    else:
        raise AssertionError("cancelled base install must stop")

    assert not (workspace / "mcp" / "state.json").exists()


def test_enhanced_install_parallelizes_independent_wave_then_java_dependents(
    tmp_path: Path,
    monkeypatch,
) -> None:
    workspace = tmp_path / "workspace"
    state_path = workspace / "mcp" / "state.json"
    state_path.parent.mkdir(parents=True)
    state_path.write_text(
        json.dumps(
            {
                "version": 1,
                "mcp": {
                    "rea": {
                        "transport": "stdio",
                        "command": "node.exe",
                        "args": ["rea-agents@6.8.0", "mcp"],
                        "env": {},
                        "state": "connected",
                    }
                },
                "mounts": {},
            }
        ),
        encoding="utf-8",
    )
    components = {
        "java": {
            "display_name": "Java",
            "install_mode": "managed",
            "default_selected": True,
        },
        "adb": {
            "display_name": "ADB",
            "install_mode": "managed",
            "default_selected": True,
        },
        "apktool": {
            "display_name": "Apktool",
            "install_mode": "managed",
            "default_selected": True,
        },
        "ghidra": {
            "display_name": "Ghidra",
            "install_mode": "managed",
            "default_selected": True,
            "requires": ["java-full-jdk-21"],
        },
        "ida": {
            "display_name": "IDA",
            "install_mode": "manual_license",
            "default_selected": True,
        },
    }
    barrier = threading.Barrier(3)
    lock = threading.Lock()
    started: list[str] = []
    ghidra_seed: list[dict[str, str]] = []

    monkeypatch.setattr(rea_setup, "_manifest_components", lambda: components)
    monkeypatch.setattr(rea_setup, "resolve_node_runtime", lambda *_args: object())
    monkeypatch.setattr(
        rea_setup,
        "_requirement_satisfied",
        lambda _name, env=None: bool((env or {}).get("JAVA_HOME")),
    )

    def fake_install(
        _workspace,
        _progress=None,
        selected_ids=None,
        seed_env=None,
        progress_start=None,
        progress_end=None,
        cancel_check=None,
    ):
        del progress_start, progress_end, cancel_check
        component_id = selected_ids[0]
        with lock:
            started.append(component_id)
        if component_id in {"java", "adb", "apktool"}:
            barrier.wait(timeout=5)
        if component_id == "ghidra":
            ghidra_seed.append(dict(seed_env or {}))
            component_env = {"GHIDRA_INSTALL_DIR": "D:/tools/ghidra"}
        else:
            component_env = {f"{component_id.upper()}_PATH": f"D:/tools/{component_id}"}
            if component_id == "java":
                component_env = {"JAVA_HOME": "D:/tools/java"}
        return {
            "env": component_env,
            "results": [
                {
                    "id": component_id,
                    "ok": True,
                    "state": "installed",
                    "path": next(iter(component_env.values())),
                }
            ],
        }

    monkeypatch.setattr(rea_setup, "install_managed_enhancements", fake_install)
    monkeypatch.setattr(
        rea_setup,
        "_verify_component",
        lambda *_args: {"ok": True, "detail": "verified"},
    )
    monkeypatch.setattr(rea_setup, "scan_rea_setup", lambda _workspace=None: {"ready": True})

    progress_events: list[tuple[str, dict[str, object]]] = []
    result = rea_setup.install_enhanced_components(
        workspace,
        progress_callback=lambda stage, _percent, _message, details=None: (
            progress_events.append((stage, dict(details or {})))
        ),
    )

    assert {"java", "adb", "apktool"}.issubset(set(started))
    assert started.index("ghidra") > started.index("java")
    assert ghidra_seed[0]["JAVA_HOME"] == "D:/tools/java"
    by_id = {item["id"]: item for item in result["results"]}
    assert by_id["java"]["state"] == "installed"
    assert by_id["ghidra"]["state"] == "installed"
    assert "ida" not in by_id
    completed_ids = {
        str((details.get("component_result") or {}).get("id"))
        for _stage, details in progress_events
        if isinstance(details.get("component_result"), dict)
    }
    assert {"java", "adb", "apktool", "ghidra"}.issubset(completed_ids)
    written = json.loads(state_path.read_text(encoding="utf-8"))
    assert written["mcp"]["rea"]["env"]["JAVA_HOME"] == "D:/tools/java"
    assert written["mcp"]["rea"]["env"]["GHIDRA_INSTALL_DIR"] == "D:/tools/ghidra"


def test_enhanced_install_persists_env_before_later_cancellation(
    tmp_path: Path,
    monkeypatch,
) -> None:
    workspace = tmp_path / "workspace"
    state_path = workspace / "mcp" / "state.json"
    state_path.parent.mkdir(parents=True)
    state_path.write_text(
        json.dumps(
            {
                "version": 1,
                "mcp": {
                    "rea": {
                        "transport": "stdio",
                        "command": "node.exe",
                        "args": ["rea-agents@6.8.0", "mcp"],
                        "env": {"PATH": "C:/Windows"},
                        "state": "connected",
                    }
                },
                "mounts": {},
            }
        ),
        encoding="utf-8",
    )
    components = {
        "java": {
            "id": "java",
            "display_name": "Java",
            "install_mode": "managed",
            "default_selected": True,
        },
    }

    monkeypatch.setattr(rea_setup, "_manifest_components", lambda: components)
    monkeypatch.setattr(rea_setup, "resolve_node_runtime", lambda *_args: object())
    def fake_install(*_args, **_kwargs):
        return {
            "env": {"JAVA_HOME": "D:/tools/java"},
            "results": [
                {
                    "id": "java",
                    "ok": True,
                    "state": "installed",
                    "path": "D:/tools/java",
                }
            ],
        }

    monkeypatch.setattr(rea_setup, "install_managed_enhancements", fake_install)
    monkeypatch.setattr(
        rea_setup,
        "_verify_component",
        lambda *_args: (_ for _ in ()).throw(rea_setup.InstallCancelled("cancelled")),
    )

    with pytest.raises(rea_setup.InstallCancelled):
        rea_setup.install_enhanced_components(
            workspace,
            selected_ids=["java"],
        )

    written = json.loads(state_path.read_text(encoding="utf-8"))
    assert written["mcp"]["rea"]["env"]["JAVA_HOME"] == "D:/tools/java"
    assert written["mcp"]["rea"]["env"]["PATH"] == "C:/Windows"
    assert written["mcp"]["rea"]["state"] == "connected"


def test_enhanced_install_skips_component_confirmed_by_live_mcp(
    tmp_path: Path,
    monkeypatch,
) -> None:
    workspace = tmp_path / "workspace"
    state_path = workspace / "mcp" / "state.json"
    state_path.parent.mkdir(parents=True)
    state_path.write_text(
        json.dumps(
            {
                "version": 1,
                "mcp": {
                    "rea": {
                        "transport": "stdio",
                        "command": "node.exe",
                        "args": ["rea-agents@6.8.0", "mcp"],
                        "env": {},
                        "state": "connected",
                    }
                },
                "mounts": {},
            }
        ),
        encoding="utf-8",
    )
    components = {
        "cutter": {
            "display_name": "Cutter",
            "install_mode": "managed",
            "default_selected": True,
        },
        "ghidra": {
            "display_name": "Ghidra",
            "install_mode": "managed",
            "default_selected": True,
        },
    }
    installed: list[str] = []

    monkeypatch.setattr(rea_setup, "_manifest_components", lambda: components)
    monkeypatch.setattr(rea_setup, "resolve_node_runtime", lambda *_args: object())
    monkeypatch.setattr(
        rea_setup,
        "_reuse_existing_component",
        lambda component_id, *_args: (
            ({"REA_CUTTER_COMMAND": "D:/tools/cutter.exe"}, "2.5.0")
            if component_id == "cutter"
            else None
        ),
    )

    def fake_install(*args, **kwargs):
        selected_ids = kwargs.get("selected_ids")
        if selected_ids is None and len(args) >= 3:
            selected_ids = args[2]
        component_id = selected_ids[0]
        installed.append(component_id)
        return {
            "env": {"GHIDRA_INSTALL_DIR": "D:/tools/ghidra"},
            "results": [
                {
                    "id": component_id,
                    "ok": True,
                    "state": "installed",
                    "path": "D:/tools/ghidra",
                }
            ],
        }

    monkeypatch.setattr(rea_setup, "install_managed_enhancements", fake_install)
    monkeypatch.setattr(
        rea_setup,
        "_verify_component",
        lambda *_args: {"ok": True, "detail": "verified"},
    )
    monkeypatch.setattr(rea_setup, "scan_rea_setup", lambda _workspace=None: {"ready": True})

    result = rea_setup.install_enhanced_components(
        workspace,
        selected_ids=["cutter", "ghidra"],
        available_component_ids=["cutter"],
    )

    assert installed == ["ghidra"]
    by_id = {item["id"]: item for item in result["results"]}
    assert by_id["cutter"]["state"] == "reused"
    assert by_id["cutter"]["source"] == "live-mcp"
    assert by_id["cutter"]["verified"] is True
    assert by_id["ghidra"]["state"] == "installed"
    written = json.loads(state_path.read_text(encoding="utf-8"))
    assert written["mcp"]["rea"]["env"]["REA_CUTTER_COMMAND"] == "D:/tools/cutter.exe"


def test_enhanced_install_default_workspace_keeps_mcp_state_on_tenant_root(
    tmp_path: Path,
    monkeypatch,
) -> None:
    process_workspace = tmp_path / "process-workspace"
    tenant_workspace = tmp_path / "tenant-workspace"
    tenant_state = tenant_workspace / "mcp" / "state.json"
    tenant_state.parent.mkdir(parents=True)
    tenant_state.write_text(
        json.dumps(
            {
                "version": 1,
                "mcp": {
                    "rea": {
                        "transport": "stdio",
                        "command": "node.exe",
                        "args": ["rea-agents@6.8.0", "mcp"],
                        "env": {"PATH": "C:/Windows"},
                        "state": "connected",
                    }
                },
                "mounts": {},
            }
        ),
        encoding="utf-8",
    )
    components = {
        "java": {
            "id": "java",
            "display_name": "Java",
            "install_mode": "managed",
            "default_selected": True,
        },
    }
    seen: dict[str, object] = {"install": []}

    monkeypatch.setattr(rea_setup, "get_workspace_dir", lambda: process_workspace)
    monkeypatch.setattr(
        rea_setup,
        "resolve_mcp_workspace_dir",
        lambda _getter=None: tenant_workspace,
    )
    monkeypatch.setattr(rea_setup, "_manifest_components", lambda: components)
    monkeypatch.setattr(rea_setup, "resolve_node_runtime", lambda *_args: object())

    def fake_install(workspace=None, *_args, **_kwargs):
        seen["install"].append(workspace)
        seen["install_record"] = rea_setup.rea_mcp_record(workspace)
        return {
            "env": {"JAVA_HOME": "D:/tools/java"},
            "results": [
                {
                    "id": "java",
                    "ok": True,
                    "state": "installed",
                    "path": "D:/tools/java",
                }
            ],
        }

    def fake_scan(workspace=None, **_kwargs):
        seen["scan"] = workspace
        return {"ready": True, "workspace": str(workspace) if workspace else None}

    monkeypatch.setattr(rea_setup, "install_managed_enhancements", fake_install)
    monkeypatch.setattr(
        rea_setup,
        "_verify_component",
        lambda *_args: {"ok": True, "detail": "verified"},
    )
    monkeypatch.setattr(rea_setup, "scan_rea_setup", fake_scan)

    result = rea_setup.install_enhanced_components(selected_ids=["java"])

    assert seen["install"] == [None]
    assert isinstance(seen["install_record"], dict)
    assert seen["scan"] is None
    assert result["scan"]["ready"] is True
    written = json.loads(tenant_state.read_text(encoding="utf-8"))
    assert written["mcp"]["rea"]["env"]["JAVA_HOME"] == "D:/tools/java"
    assert not (process_workspace / "mcp" / "state.json").exists()


def test_enhanced_install_scopes_component_detection_to_registered_env(
    tmp_path: Path,
    monkeypatch,
) -> None:
    workspace = tmp_path / "workspace"
    state_path = workspace / "mcp" / "state.json"
    state_path.parent.mkdir(parents=True)
    state_path.write_text(
        json.dumps(
            {
                "version": 1,
                "mcp": {
                    "rea": {
                        "transport": "stdio",
                        "command": "node.exe",
                        "args": ["rea-agents@6.8.0", "mcp"],
                        "env": {"PATH": "C:/Windows"},
                        "state": "connected",
                    }
                },
                "mounts": {},
            }
        ),
        encoding="utf-8",
    )
    runtime_dir = tmp_path / "runtime"
    runtime_dir.mkdir()
    runtime = _runtime(runtime_dir)
    monkeypatch.setenv("GHIDRA_INSTALL_DIR", "D:/host-only/ghidra")
    monkeypatch.setattr(rea_setup, "resolve_node_runtime", lambda *_args: runtime)
    monkeypatch.setattr(
        rea_setup,
        "_install_enhanced_components",
        lambda *_args, **_kwargs: rea_setup._base_process_env(),
    )

    scoped = rea_setup.install_enhanced_components(workspace)

    assert scoped["PATH"].startswith(str(runtime.bin_dir))
    assert "GHIDRA_INSTALL_DIR" not in scoped


def test_enhanced_plan_is_os_aware_and_lists_manual_and_unsupported(monkeypatch) -> None:
    monkeypatch.setattr(rea_setup, "_platform_id", lambda: "windows-x64")
    windows = {item["id"]: item for item in rea_setup.enhanced_component_plan()}
    assert windows["java"]["state"] == "planned"
    assert windows["ghidra"]["state"] == "planned"
    assert windows["kuna"]["state"] == "unsupported"
    assert windows["ida"]["state"] == "planned"
    assert windows["jeb"]["state"] == "planned"
    assert windows["hopper"]["state"] == "unsupported"
    assert windows["firmware"]["state"] == "unsupported"
    assert windows["objdump"]["state"] == "planned"
    assert windows["objdump"]["auto_install"] is True
    assert windows["frida"]["state"] == "planned"
    assert windows["frida"]["auto_install"] is True

    monkeypatch.setattr(rea_setup, "_platform_id", lambda: "macos-arm64")
    macos = {item["id"]: item for item in rea_setup.enhanced_component_plan()}
    assert macos["hopper"]["state"] == "needs_action"
    assert macos["hopper"]["auto_install"] is False
    assert macos["pcap"]["state"] == "planned"
    assert macos["ida"]["state"] == "planned"
    assert macos["kuna"]["state"] == "planned"
    assert macos["firmware"]["state"] == "unsupported"
    assert macos["objdump"]["state"] == "planned"
    assert macos["frida"]["state"] == "planned"
    assert macos["gdb"]["state"] == "unsupported"

    monkeypatch.setattr(rea_setup, "_platform_id", lambda: "linux-arm64")
    linux_arm = {item["id"]: item for item in rea_setup.enhanced_component_plan()}
    assert linux_arm["java"]["state"] == "planned"
    assert linux_arm["ghidra"]["state"] == "planned"
    assert linux_arm["hopper"]["state"] == "planned"
    assert linux_arm["hopper"]["auto_install"] is True
    assert linux_arm["jadx"]["state"] == "unsupported"
    assert linux_arm["adb"]["state"] == "unsupported"
    assert linux_arm["apktool"]["state"] == "unsupported"
    assert linux_arm["objdump"]["state"] == "planned"
    assert linux_arm["frida"]["state"] == "planned"
    assert linux_arm["gdb"]["state"] == "planned"


def test_versions_are_pinned_and_enhanced_manifest_covers_product_cards() -> None:
    manifest = rea_setup.load_component_manifest()
    node_manifest = rea_setup.load_node_runtime_manifest()
    card_manifest = json.loads(
        rea_setup._CAPABILITY_CARD_MANIFEST.read_text(encoding="utf-8")
    )
    components = {item["id"]: item for item in manifest["components"]}

    assert rea_setup.REA_PACKAGE_VERSION == "6.8.0"
    assert manifest["rea_versions"] == ">=6.8 <7"
    assert node_manifest["version"] == "26.13.0"
    assert node_manifest["npm_version"] == "11.20.0"
    linux_arm64 = node_manifest["platforms"]["linux-arm64"]
    assert linux_arm64["version"] == "24.22.1"
    assert linux_arm64["npm_version"] == "11.19.1"
    assert "node-v24.22.1-linux-arm64.tar.xz" in linux_arm64["url"]
    assert linux_arm64["extract_to"] == "rea/runtimes/node/24.22.1"
    assert card_manifest["rea_inventory"]["version"] == "6.8.0"
    assert card_manifest["rea_inventory"]["tool_count"] == 229
    assert len(card_manifest["cards"]) == 10
    assert {
        "ghidra",
        "ida",
        "kuna",
        "hopper",
        "android",
        "jeb",
        "apple",
        "dynamic",
        "network_firmware",
        "script_formats",
    } == {item["id"] for item in card_manifest["cards"]}
    assert components["kuna"]["artifact_by_platform"]["linux-x64"]["version"] == "1.833"
    assert components["rizin"]["artifact_by_platform"]["linux-x64"]["version"] == "0.9.1"
    assert components["cutter"]["artifact_by_platform"]["windows-x64"]["version"] == "2.5.0"
    assert components["wabt"]["artifact_by_platform"]["windows-x64"]["version"] == "1.0.42"
    objdump = components["objdump"]
    assert objdump["default_selected"] is True
    assert objdump["install_mode"] == "system"
    assert objdump["install_mode_by_platform"] == {"windows-x64": "managed"}
    assert objdump["auto_platforms"] == ["windows-x64"]
    assert objdump["artifact_by_platform"]["windows-x64"]["version"] == "2.47-5"
    assert len(objdump["artifact_by_platform"]["windows-x64"]["companions"]) == 4
    frida = components["frida"]
    assert frida["default_selected"] is True
    assert frida["install_mode"] == "managed"
    assert frida["env_key"] == "REA_FRIDA_BINDING"
    for platform_id, artifact in frida["artifact_by_platform"].items():
        assert artifact["version"] == rea_setup.REA_FRIDA_VERSION
        assert artifact["sha256"]
        assert frida["installer_by_platform"][platform_id]["type"] == "frida_binding"
    assert components["pwntools"]["python_packages"] == {
        "pwntools": "4.15.0",
        "pyelftools": "0.33",
        "unicorn": "2.1.2",
    }


def test_frida_binding_installs_into_the_rea_owned_package(
    tmp_path: Path,
    monkeypatch,
) -> None:
    rea_package = tmp_path / "node_modules" / "rea-agents"
    frida_package = rea_package.parent / "frida"
    rea_package.mkdir(parents=True)
    (frida_package / "build" / "src").mkdir(parents=True)
    (rea_package / "package.json").write_text(
        json.dumps({"name": "rea-agents", "version": "6.8.0"}),
        encoding="utf-8",
    )
    (frida_package / "package.json").write_text(
        json.dumps({"name": "frida", "version": "17.23.2"}),
        encoding="utf-8",
    )
    (frida_package / "build" / "src" / "frida.js").write_text(
        "export {};",
        encoding="utf-8",
    )
    binding_source = tmp_path / "frida_binding.node"
    binding_source.write_bytes(b"frida binding")
    archive = tmp_path / "frida.tar.gz"
    with tarfile.open(archive, "w:gz") as tarball:
        tarball.add(binding_source, arcname="build/frida_binding.node")
    monkeypatch.setattr(
        rea_setup,
        "_rea_skill_source_candidates",
        lambda: [rea_package],
    )

    env = rea_setup._install_rea_frida_binding(tmp_path / "workspace", archive)

    binding = frida_package / "build" / "frida_binding.node"
    assert binding.read_bytes() == b"frida binding"
    assert env == {"REA_FRIDA_BINDING": str(binding.resolve())}
    assert rea_setup._configured_component("frida")[0] is True
    assert rea_setup._reuse_existing_component("frida") == (
        env,
        rea_setup.REA_FRIDA_VERSION,
    )


def test_frida_verification_loads_the_installed_module(
    tmp_path: Path,
    monkeypatch,
) -> None:
    rea_package = tmp_path / "node_modules" / "rea-agents"
    frida_package = rea_package.parent / "frida"
    (rea_package).mkdir(parents=True)
    (frida_package / "build" / "src").mkdir(parents=True)
    (rea_package / "package.json").write_text(
        json.dumps({"name": "rea-agents", "version": "6.8.0"}),
        encoding="utf-8",
    )
    (frida_package / "package.json").write_text(
        json.dumps({"name": "frida", "version": "17.23.2"}),
        encoding="utf-8",
    )
    (frida_package / "build" / "src" / "frida.js").write_text(
        "export {};",
        encoding="utf-8",
    )
    (frida_package / "build" / "frida_binding.node").write_bytes(b"binding")
    monkeypatch.setattr(
        rea_setup,
        "_rea_skill_source_candidates",
        lambda: [rea_package],
    )
    monkeypatch.setattr(
        rea_setup,
        "_run",
        lambda argv, **_kwargs: subprocess.CompletedProcess(argv, 0, "", ""),
    )
    runtime_root = tmp_path / "runtime"
    runtime_root.mkdir()

    verification = rea_setup._verify_component(
        "frida",
        _runtime(runtime_root),
        {},
    )

    assert verification["ok"] is True
    assert verification["version"] == rea_setup.REA_FRIDA_VERSION


def test_objdump_install_mode_is_managed_only_on_windows(monkeypatch) -> None:
    component = {
        "install_mode": "system",
        "install_mode_by_platform": {"windows-x64": "managed"},
    }

    monkeypatch.setattr(rea_setup, "_platform_id", lambda: "windows-x64")
    assert rea_setup._component_install_mode(component) == "managed"

    monkeypatch.setattr(rea_setup, "_platform_id", lambda: "linux-x64")
    assert rea_setup._component_install_mode(component) == "system"


def test_extract_tar_zst_uses_node_and_safe_tar_members(
    tmp_path: Path,
    monkeypatch,
) -> None:
    archive = tmp_path / "package.pkg.tar.zst"
    archive.write_bytes(b"compressed")
    destination = tmp_path / "extract"
    payload = tmp_path / "payload.tar"
    source = tmp_path / "objdump.exe"
    source.write_bytes(b"exe")
    with tarfile.open(payload, "w") as tarball:
        tarball.add(source, arcname="mingw64/bin/objdump.exe")

    def fake_decompress(_archive: Path, output: Path, _node: Path) -> None:
        output.write_bytes(payload.read_bytes())

    monkeypatch.setattr(rea_setup, "_decompress_zstd_with_node", fake_decompress)
    rea_setup._extract_archive_safely(
        archive,
        destination,
        "tar.zst",
        node_command=tmp_path / "node.exe",
    )

    assert (destination / "mingw64" / "bin" / "objdump.exe").read_bytes() == b"exe"


def test_objdump_companion_packages_share_the_managed_runtime_directory(
    tmp_path: Path,
    monkeypatch,
) -> None:
    manifest = rea_setup.load_component_manifest()
    component = next(item for item in manifest["components"] if item["id"] == "objdump")
    artifact = component["artifact_by_platform"]["windows-x64"]
    primary = tmp_path / "binutils.pkg.tar.zst"
    companions = [
        (tmp_path / f"dependency-{index}.pkg.tar.zst", "tar.zst")
        for index in range(len(artifact["companions"]))
    ]
    calls = []

    def fake_extract(
        archive: Path,
        destination: Path,
        archive_type: str,
        *,
        node_command: Path | None = None,
    ) -> None:
        calls.append((archive, archive_type, node_command))
        output = destination / "mingw64" / "bin"
        output.mkdir(parents=True, exist_ok=True)
        (output / archive.name.split(".")[0]).write_bytes(b"managed")
        if archive == primary:
            (output / "objdump.exe").write_bytes(b"exe")

    monkeypatch.setattr(rea_setup, "_zstd_node_command", lambda _env=None: tmp_path / "node.exe")
    monkeypatch.setattr(rea_setup, "_extract_archive_safely", fake_extract)

    env = rea_setup._apply_component_files(
        component,
        artifact,
        primary,
        tmp_path / "workspace",
        {},
        companions,
    )

    objdump = (
        tmp_path
        / "workspace"
        / "rea"
        / "tools"
        / "objdump"
        / "2.47-5"
        / "mingw64"
        / "bin"
        / "objdump.exe"
    )
    assert env["REA_OBJDUMP_COMMAND"] == str(objdump)
    assert len(calls) == 1 + len(companions)
    assert all(item[1] == "tar.zst" for item in calls)
    assert all(item[2] == tmp_path / "node.exe" for item in calls)


def test_browser_runtime_requires_installed_browser_component() -> None:
    from jiuwenswarm.common.rea_capability import build_capability_cards

    tool_names = [
        "analyze_javascript_application",
        "analyze_web_bundle",
        "capture_browser_scenario",
        "capture_electron_scenario",
        "inspect_electron_page",
        "list_browser_targets",
        "list_electron_targets",
        "list_javascript_runtime_targets",
    ]
    scan = {
        "platform_id": "windows-x64",
        "enhanced": [
            {
                "id": "chrome",
                "state": "discovered",
                "available": False,
                "install_mode": "managed",
                "requires_install_evidence": True,
                "inventory": {"state": "discovered"},
            }
        ],
    }
    binary_session = {
        "tool_availability": {
            "groups": [
                {
                    "surface": "browser-provider",
                    "names": tool_names,
                    "available": True,
                    "reason": "available",
                }
            ]
        }
    }

    cards, _diagnostics = build_capability_cards(
        scan,
        binary_session,
        [{"name": name} for name in tool_names],
    )
    dynamic = next(card for card in cards if card["id"] == "dynamic")
    chrome = next(member for member in dynamic["members"] if member["id"] == "chrome")
    browser_electron = next(
        member for member in dynamic["members"] if member["id"] == "browser_electron"
    )

    assert chrome["state"] == "missing"
    assert browser_electron["state"] == "missing"

    scan["enhanced"][0].update(
        {
            "state": "configured",
            "available": True,
            "inventory": {"state": "configured"},
        }
    )
    cards, _diagnostics = build_capability_cards(
        scan,
        binary_session,
        [{"name": name} for name in tool_names],
    )
    dynamic = next(card for card in cards if card["id"] == "dynamic")
    browser_electron = next(
        member for member in dynamic["members"] if member["id"] == "browser_electron"
    )
    assert browser_electron["state"] == "available"


def test_rea_skill_is_installed_into_workspace_and_reused(
    tmp_path: Path,
    monkeypatch,
) -> None:
    source = tmp_path / "rea-package" / "skills" / rea_setup.REA_SKILL_NAME
    source.mkdir(parents=True)
    (source / "SKILL.md").write_text(
        "---\n"
        f"name: {rea_setup.REA_SKILL_NAME}\n"
        "metadata:\n"
        '  version: "49"\n'
        "---\n",
        encoding="utf-8",
    )
    (source / "references").mkdir()
    (source / "references" / "guide.md").write_text("guide\n", encoding="utf-8")
    monkeypatch.setattr(
        rea_setup,
        "_find_rea_skill_source",
        lambda: (source, rea_setup.REA_PACKAGE_VERSION),
    )
    workspace = tmp_path / "workspace"

    first = rea_setup.ensure_rea_skill(workspace)
    second = rea_setup.ensure_rea_skill(workspace)

    installed = workspace / "skills" / rea_setup.REA_SKILL_NAME
    assert first["installed"] is True
    assert first["updated"] is True
    assert second["installed"] is True
    assert second["updated"] is False
    assert (installed / "SKILL.md").is_file()
    assert (installed / "references" / "guide.md").read_text(encoding="utf-8") == "guide\n"


def test_install_rea_macos_frida_prebuild_uses_verified_archive(
    tmp_path: Path,
    monkeypatch,
) -> None:
    package = tmp_path / "npx" / "node_modules" / "rea-agents"
    package.mkdir(parents=True)
    (package / "package.json").write_text(
        json.dumps({"version": "6.8.0"}),
        encoding="utf-8",
    )
    frida = package.parent / "frida"
    (frida / "build").mkdir(parents=True)
    (frida / "package.json").write_text(
        json.dumps({"version": rea_setup.REA_FRIDA_VERSION}),
        encoding="utf-8",
    )
    binding_source = tmp_path / "frida_binding.node"
    binding_source.write_bytes(b"native binding")
    archive = tmp_path / "frida-prebuilt.tar.gz"
    with tarfile.open(archive, "w:gz") as tarball:
        tarball.add(binding_source, arcname="build/frida_binding.node")

    monkeypatch.setattr(rea_setup, "_platform_id", lambda: "macos-arm64")
    monkeypatch.setattr(rea_setup, "_rea_skill_source_candidates", lambda: [package])
    monkeypatch.setattr(
        rea_setup,
        "_download_component_artifact",
        lambda *_args: archive,
    )

    rea_setup._install_rea_macos_frida_prebuild(tmp_path / "workspace")

    assert (frida / "build" / "frida_binding.node").read_bytes() == b"native binding"


def test_manual_components_remain_installable_controls_without_member_state(
    monkeypatch,
) -> None:
    monkeypatch.setattr(rea_setup, "_platform_id", lambda: "linux-x64")
    plan = {item["id"]: item for item in rea_setup.enhanced_component_plan()}

    for component_id in ("ida", "jeb"):
        assert plan[component_id]["state"] == "planned"
        assert plan[component_id]["auto_install"] is False
    for component_id in ("gdb", "objdump", "sigrok"):
        assert plan[component_id]["state"] == "planned"
        assert plan[component_id]["auto_install"] is False


def test_uninstalled_system_component_is_not_configured_state() -> None:
    from jiuwenswarm.common.rea_capability import build_capability_cards

    scan = {
        "platform_id": "macos-arm64",
        "enhanced": [
            {
                "id": "objdump",
                "available": False,
                "install_mode": "system",
                "inventory": {"state": "missing"},
            }
        ],
    }
    cards, _diagnostics = build_capability_cards(scan, {}, [])
    script_formats = next(card for card in cards if card["id"] == "script_formats")
    objdump = next(member for member in script_formats["members"] if member["id"] == "objdump")

    assert objdump["state"] == "missing"


def test_only_hardcoded_cards_need_action_and_members_never_do() -> None:
    from jiuwenswarm.common.rea_capability import build_capability_cards

    components = rea_setup.load_component_manifest().get("components") or []
    scan = {
        "platform_id": "macos-arm64",
        "enhanced": [
            {
                "id": str(component.get("id") or ""),
                "available": False,
                "install_mode": str(component.get("install_mode") or ""),
                "inventory": {"state": "missing"},
            }
            for component in components
            if isinstance(component, dict) and component.get("id")
        ],
    }

    cards, _diagnostics = build_capability_cards(scan, {}, [])
    by_id = {str(card["id"]): card for card in cards}

    assert by_id["ida"]["state"] == "needs_action"
    assert by_id["jeb"]["state"] == "needs_action"
    assert by_id["hopper"]["state"] == "needs_action"
    for card_id, card in by_id.items():
        if card_id not in {"ida", "jeb", "hopper"}:
            assert card["state"] != "needs_action", card_id
        for member in card["members"]:
            if (card_id, member["id"]) != ("hopper", "hopper"):
                assert member["state"] != "needs_action", (card_id, member["id"])


def test_upgrade_backup_preserves_existing_provider_env(tmp_path: Path, monkeypatch) -> None:
    runtime = _runtime(tmp_path)
    workspace = tmp_path / "workspace"
    monkeypatch.setattr(rea_setup, "_platform_id", lambda: "windows-x64")
    state_path = workspace / "mcp" / "state.json"
    state_path.parent.mkdir(parents=True)
    old_env = {
        "PATH": "old-path",
        "JAVA_HOME": "D:/existing/jdk",
        "REA_PWNTOOLS_PYTHON": "/existing/python",
    }
    state_path.write_text(
        json.dumps(
            {
                "version": 1,
                "mcp": {
                    "rea": {
                        "transport": "stdio",
                        "command": str(runtime.node),
                        "args": ["rea-agents@6.7.0", "mcp"],
                        "env": old_env,
                        "state": "connected",
                    }
                },
                "mounts": {},
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(rea_setup, "resolve_node_runtime", lambda *_args: runtime)
    monkeypatch.setattr(rea_setup, "ensure_node_runtime", lambda *_args, **_kwargs: runtime)
    monkeypatch.setattr(
        rea_setup,
        "_npx_command",
        lambda *_args, **_kwargs: subprocess.CompletedProcess([], 0, "6.8.0\n", ""),
    )
    monkeypatch.setattr(rea_setup, "_installed_rea_version", lambda _runtime: "6.8.0")
    monkeypatch.setattr(rea_setup, "_scan_enhancements", lambda *_args: [])

    rea_setup.install_rea_base(workspace)

    record = json.loads(state_path.read_text(encoding="utf-8"))["mcp"]["rea"]
    assert "rea-agents@6.8.0" in record["args"]
    assert record["env"]["JAVA_HOME"] == "D:/existing/jdk"
    assert record["env"]["REA_PWNTOOLS_PYTHON"] == "/existing/python"
    assert list((workspace / "mcp").glob("state.json.rea-setup-*.bak"))


def test_concurrent_env_updates_preserve_every_component(tmp_path: Path, monkeypatch) -> None:
    workspace = tmp_path / "workspace"
    state_path = workspace / "mcp" / "state.json"
    state_path.parent.mkdir(parents=True)
    state_path.write_text(
        json.dumps(
            {
                "version": 1,
                "mcp": {
                    "rea": {
                        "transport": "stdio",
                        "command": "node.exe",
                        "args": ["rea-agents@6.8.0", "mcp"],
                        "env": {"PATH": "node"},
                        "state": "connected",
                    }
                },
                "mounts": {},
            }
        ),
        encoding="utf-8",
    )
    original_read = rea_setup._read_state_unlocked

    def delayed_read(workspace_arg=None):
        payload = original_read(workspace_arg)
        time.sleep(0.02)
        return payload

    monkeypatch.setattr(rea_setup, "_read_state_unlocked", delayed_read)
    with ThreadPoolExecutor(max_workers=8) as executor:
        futures = [
            executor.submit(
                rea_setup._persist_rea_env,
                workspace,
                {f"REA_COMPONENT_{index}": str(index)},
            )
            for index in range(16)
        ]
        for future in futures:
            future.result()

    record = json.loads(state_path.read_text(encoding="utf-8"))["mcp"]["rea"]
    assert record["env"]["PATH"] == "node"
    for index in range(16):
        assert record["env"][f"REA_COMPONENT_{index}"] == str(index)


def test_state_write_retries_permission_denied(tmp_path: Path, monkeypatch) -> None:
    workspace = tmp_path / "workspace"
    state_path = workspace / "mcp" / "state.json"
    state_path.parent.mkdir(parents=True)
    state_path.write_text('{"version":1,"mcp":{},"mounts":{}}', encoding="utf-8")
    original_replace = rea_setup.os.replace
    attempts = 0

    def flaky_replace(source, destination):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise PermissionError(5, "Access denied", str(destination))
        return original_replace(source, destination)

    monkeypatch.setattr(rea_setup.os, "replace", flaky_replace)

    rea_setup._write_state(
        {"version": 1, "mcp": {"test": {"state": "connected"}}, "mounts": {}},
        workspace,
    )

    assert attempts == 2
    updated = json.loads(state_path.read_text(encoding="utf-8"))
    assert updated["mcp"]["test"]["state"] == "connected"


def test_state_write_cleans_unique_temp_when_replace_fails(tmp_path: Path, monkeypatch) -> None:
    workspace = tmp_path / "workspace"
    state_path = workspace / "mcp" / "state.json"
    state_path.parent.mkdir(parents=True)
    state_path.write_text('{"version":1,"mcp":{},"mounts":{}}', encoding="utf-8")

    def denied_replace(_source, destination):
        raise PermissionError(5, "Access denied", str(destination))

    monkeypatch.setattr(rea_setup.os, "replace", denied_replace)

    with pytest.raises(PermissionError):
        rea_setup._write_state(
            {"version": 1, "mcp": {"test": {"state": "connected"}}, "mounts": {}},
            workspace,
        )

    assert not list((workspace / "mcp").glob("*.tmp"))


def test_reset_removes_only_workswarm_rea_configuration(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    state_path = workspace / "mcp" / "state.json"
    state_path.parent.mkdir(parents=True)
    state_path.write_text(
        json.dumps(
            {
                "version": 1,
                "mcp": {
                    "rea": {"transport": "stdio", "command": "node", "state": "connected"},
                    "harmonyos-mcp": {"transport": "stdio", "command": "npx"},
                },
                "mounts": {},
            }
        ),
        encoding="utf-8",
    )
    managed_tool = workspace / "rea" / "tools" / "jadx" / "bridge.jar"
    managed_tool.parent.mkdir(parents=True)
    managed_tool.write_bytes(b"jar")
    (workspace / "mcp" / "state.json.rea-setup-1.bak").write_text("{}", encoding="utf-8")

    result = rea_setup.reset_rea_setup(workspace)

    state = json.loads(state_path.read_text(encoding="utf-8"))
    assert result["removed_record"] is True
    assert result["removed_managed_tools"] is True
    assert "rea" not in state["mcp"]
    assert "harmonyos-mcp" in state["mcp"]
    assert not (workspace / "rea").exists()
    assert not list((workspace / "mcp").glob("state.json.rea-setup-*.bak"))


def _write_rea_state(state_path: Path) -> None:
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(
        json.dumps(
            {
                "version": 1,
                "mcp": {
                    "rea": {"transport": "stdio", "command": "node", "state": "connected"},
                    "harmonyos-mcp": {"transport": "stdio", "command": "npx"},
                },
                "mounts": {},
            }
        ),
        encoding="utf-8",
    )


def test_personal_reset_without_workspace_still_removes_managed_tools(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jiuwenswarm.common.paths import get_workspace_dir

    monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)
    workspace = get_workspace_dir()
    state_path = workspace / "mcp" / "state.json"
    _write_rea_state(state_path)
    managed_tool = workspace / "rea" / "tools" / "jadx" / "bridge.jar"
    managed_tool.parent.mkdir(parents=True)
    managed_tool.write_bytes(b"jar")

    result = rea_setup.reset_rea_setup()

    state = json.loads(state_path.read_text(encoding="utf-8"))
    assert result["removed_record"] is True
    assert result["removed_managed_tools"] is True
    assert "rea" not in state["mcp"]
    assert not (workspace / "rea").exists()


def test_enterprise_reset_clears_tenant_state_without_deleting_shared_rea(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jiuwenswarm.common.paths import get_agent_workspace_dir, get_workspace_dir
    from jiuwenswarm.enterprise.tenant.tenant_context import TenantContext

    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    TenantContext.clear()
    process_workspace = get_workspace_dir()
    shared_tool = process_workspace / "rea" / "tools" / "jadx" / "bridge.jar"
    shared_tool.parent.mkdir(parents=True)
    shared_tool.write_bytes(b"jar")

    try:
        with TenantContext.scoped(
            "tenant-a", group_id="org-a", bot_id="agent-1", user_id="user-a"
        ):
            tenant_state = get_agent_workspace_dir() / "mcp" / "state.json"
            _write_rea_state(tenant_state)
            (tenant_state.parent / "state.json.rea-setup-1.bak").write_text("{}", encoding="utf-8")
            result = rea_setup.reset_rea_setup()
            state = json.loads(tenant_state.read_text(encoding="utf-8"))
            assert result["removed_record"] is True
            assert result["removed_managed_tools"] is False
            assert "rea" not in state["mcp"]
            assert "harmonyos-mcp" in state["mcp"]
            assert not list(tenant_state.parent.glob("state.json.rea-setup-*.bak"))

        with TenantContext.scoped(
            "tenant-b", group_id="org-b", bot_id="agent-1", user_id="user-b"
        ):
            tenant_b_state = get_agent_workspace_dir() / "mcp" / "state.json"
            _write_rea_state(tenant_b_state)
            assert json.loads(tenant_b_state.read_text(encoding="utf-8"))["mcp"]["rea"]["state"] == "connected"

        assert shared_tool.is_file()
        assert (process_workspace / "rea").is_dir()
    finally:
        TenantContext.clear()


def test_configure_component_writes_validated_json_and_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Validate and persist JSON independently of the host platform."""
    monkeypatch.setattr(rea_setup, "_platform_id", lambda: "linux-x64")
    workspace = tmp_path / "workspace"
    state_path = workspace / "mcp" / "state.json"
    state_path.parent.mkdir(parents=True)
    state_path.write_text(
        json.dumps(
            {
                "version": 1,
                "mcp": {
                    "rea": {
                        "transport": "stdio",
                        "command": "node",
                        "args": ["rea-agents@6.8.0", "mcp"],
                        "env": {},
                        "state": "connected",
                    }
                },
                "mounts": {},
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(rea_setup, "scan_rea_setup", lambda _workspace=None: {"ready": True})

    result = rea_setup.configure_component(
        "ida",
        {"registration_json": '{"command":"python","args":["server.py"]}'},
        workspace,
    )

    config_path = workspace / "rea" / "config" / "ida-mcp.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    assert result["ready"] is True
    assert json.loads(config_path.read_text(encoding="utf-8"))["command"] == "python"
    assert state["mcp"]["rea"]["env"]["REA_IDA_MCP_CONFIG"] == str(config_path.resolve())
    assert state["mcp"]["rea"]["state"] == "connected"
    test_logger.info("Validated and persisted IDA configuration on a supported platform")


def test_configure_component_rejects_invalid_json(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Reject malformed registration content on a supported component platform."""
    monkeypatch.setattr(rea_setup, "_platform_id", lambda: "linux-x64")
    workspace = tmp_path / "workspace"
    state_path = workspace / "mcp" / "state.json"
    state_path.parent.mkdir(parents=True)
    state_path.write_text(
        json.dumps({"version": 1, "mcp": {"rea": {"env": {}, "state": "connected"}}, "mounts": {}}),
        encoding="utf-8",
    )
    monkeypatch.setattr(rea_setup, "scan_rea_setup", lambda _workspace=None: {"ready": True})

    try:
        rea_setup.configure_component("ida", {"registration_json": "not-json"}, workspace)
    except ValueError as exc:
        assert "不是有效 JSON" in str(exc)
    else:
        raise AssertionError("invalid JSON must be rejected")

    try:
        rea_setup.configure_component(
            "ida",
            {"registration_json": '{"1":"1"}'},
            workspace,
        )
    except ValueError as exc:
        assert "command 或 mcpServers" in str(exc)
    else:
        raise AssertionError("a JSON object without a registration shape must be rejected")
    test_logger.info("Rejected invalid JSON and invalid IDA registration shapes")


def test_configure_component_rejects_unsupported_platform(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reject unsupported hosts before writing component configuration."""
    monkeypatch.setattr(rea_setup, "_platform_id", lambda: "linux-arm64")
    workspace = tmp_path / "workspace"

    with pytest.raises(ValueError, match="当前平台不支持此能力"):
        rea_setup.configure_component(
            "ida",
            {"registration_json": '{"command":"python"}'},
            workspace,
        )

    assert not workspace.exists()
    test_logger.info("Rejected unsupported Linux ARM64 without writing configuration")


def test_configure_jeb_validates_and_writes_url(tmp_path: Path, monkeypatch) -> None:
    workspace = tmp_path / "workspace"
    state_path = workspace / "mcp" / "state.json"
    state_path.parent.mkdir(parents=True)
    state_path.write_text(
        json.dumps({"version": 1, "mcp": {"rea": {"env": {}, "state": "connected"}}, "mounts": {}}),
        encoding="utf-8",
    )
    monkeypatch.setattr(rea_setup, "scan_rea_setup", lambda _workspace=None: {"ready": True})

    rea_setup.configure_component(
        "jeb",
        {"jeb_mcp_url": "http://127.0.0.1:8425/mcp"},
        workspace,
    )
    state = json.loads(state_path.read_text(encoding="utf-8"))
    assert state["mcp"]["rea"]["env"]["REA_JEB_MCP_URL"] == "http://127.0.0.1:8425/mcp"

    try:
        rea_setup.configure_component("jeb", {"jeb_mcp_url": "not-a-url"}, workspace)
    except ValueError as exc:
        assert "HTTP(S) URL" in str(exc)
    else:
        raise AssertionError("invalid JEB URL must be rejected")

    try:
        rea_setup.configure_component("jeb", {"jeb_mcp_url": "http://"}, workspace)
    except ValueError as exc:
        assert "HTTP(S) URL" in str(exc)
    else:
        raise AssertionError("URL without a host must be rejected")


def test_configured_manual_components_revalidate_existing_values(
    tmp_path: Path,
    monkeypatch,
) -> None:
    invalid_json = tmp_path / "ida-mcp.json"
    invalid_json.write_text('{"1":"1"}', encoding="utf-8")
    monkeypatch.setattr(rea_setup, "_platform_id", lambda: "windows-x64")

    assert rea_setup._configured_component(
        "ida",
        {"REA_IDA_MCP_CONFIG": str(invalid_json)},
    )[0] is False
    assert rea_setup._configured_component(
        "jeb",
        {"REA_JEB_MCP_URL": "http://"},
    )[0] is False


def test_configure_component_validates_required_any_and_directory_probe(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Check required fields and directory probes on a supported platform."""
    monkeypatch.setattr(rea_setup, "_platform_id", lambda: "linux-x64")
    workspace = tmp_path / "workspace"
    state_path = workspace / "mcp" / "state.json"
    state_path.parent.mkdir(parents=True)
    state_path.write_text(
        json.dumps(
            {
                "version": 1,
                "mcp": {"rea": {"env": {}, "state": "connected"}},
                "mounts": {},
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(rea_setup, "scan_rea_setup", lambda _workspace=None: {"ready": True})

    try:
        rea_setup.configure_component("ida", {}, workspace)
    except ValueError as exc:
        assert "至少填写一个" in str(exc)
    else:
        raise AssertionError("empty IDA configuration must be rejected")

    wrong_ghidra = tmp_path / "ghidra"
    wrong_ghidra.mkdir()
    try:
        rea_setup.configure_component("ghidra", {"ghidra_dir": str(wrong_ghidra)}, workspace)
    except ValueError as exc:
        assert "不像是正确的安装目录" in str(exc)
    else:
        raise AssertionError("Ghidra directory without analyzeHeadless must be rejected")

    valid_ghidra = tmp_path / "ghidra-public"
    (valid_ghidra / "support").mkdir(parents=True)
    (valid_ghidra / "support" / "analyzeHeadless").write_text("", encoding="utf-8")
    result = rea_setup.configure_component(
        "ghidra",
        {"ghidra_dir": str(valid_ghidra)},
        workspace,
    )

    state = json.loads(state_path.read_text(encoding="utf-8"))
    assert result["ready"] is True
    assert state["mcp"]["rea"]["env"]["GHIDRA_INSTALL_DIR"] == str(valid_ghidra.resolve())
    test_logger.info("Validated required inputs and Ghidra installation directory probes")


def test_managed_install_reports_download_detail(
    tmp_path: Path,
    monkeypatch,
) -> None:
    artifact = tmp_path / "fixture.jar"
    artifact.write_bytes(b"fixture")
    component = {
        "id": "jadx",
        "display_name": "JADX / Android",
        "install_mode": "managed",
        "default_selected": True,
        "artifact": {"size_bytes": 7},
    }
    monkeypatch.setattr(rea_setup, "rea_mcp_record", lambda _workspace=None: None)
    monkeypatch.setattr(rea_setup, "_manifest_components", lambda: {"jadx": component})

    def fake_download(
        _component,
        _workspace,
        _artifact,
        progress_callback,
        **_kwargs,
    ):
        progress_callback(
            0.5,
            {
                "phase": "downloading",
                "source": "https://example.invalid/jadx.jar",
                "downloaded_bytes": 4,
                "total_bytes": 7,
                "bytes_per_second": 2,
                "eta_seconds": 2,
            },
        )
        return artifact

    monkeypatch.setattr(rea_setup, "_download_component_artifact", fake_download)
    monkeypatch.setattr(
        rea_setup,
        "_apply_component_files",
        lambda *_args: {"REA_JADX_MCP_JAR": str(artifact)},
    )
    progress: list[tuple[str, float, str, dict | None]] = []

    result = rea_setup.install_managed_enhancements(
        tmp_path / "workspace",
        progress_callback=lambda stage, percent, message, details: progress.append(
            (stage, percent, message, details)
        ),
    )

    stages = [item[0] for item in progress]
    assert "component_jadx_download" in stages
    assert "component_jadx_verify" not in stages
    assert "component_jadx_install" in stages
    assert "component_jadx_complete" in stages
    download = next(item for item in progress if item[0] == "component_jadx_download")
    assert "4 B / 7 B" in download[2]
    assert download[3]["eta_seconds"] == 2
    assert result["env"]["REA_JADX_MCP_JAR"] == str(artifact)
    assert result["results"][0]["source"] == "https://example.invalid/jadx.jar"


def test_download_detail_marks_mirror_fallback() -> None:
    detail = rea_setup._download_detail(
        phase="downloading",
        source="https://mirror.example/archive.zip",
        downloaded_bytes=50,
        total_bytes=100,
        started_at=time.monotonic() - 1,
        source_index=1,
        source_count=3,
    )

    assert detail["mirror_fallback"] is True
    assert detail["source_index"] == 1
    assert detail["source_count"] == 3


def test_download_sources_use_macos_verified_order_on_all_platforms(monkeypatch) -> None:
    sources = [
        "https://github.com/example/project/release.zip",
        "https://1.na.dl.wireshark.org/osx/Wireshark.dmg",
        "https://mirrors.aliyun.com/wireshark/osx/Wireshark.dmg",
        "https://mirror.nju.edu.cn/wireshark/osx/Wireshark.dmg",
        "https://gh-proxy.org/https://github.com/example/project/release.zip",
        "https://gh-proxy.com/https://github.com/example/project/release.zip",
        "https://mirrors.cloud.tencent.com/tools/release.zip",
        "https://mirrors.tuna.tsinghua.edu.cn/tools/release.zip",
        "https://ghfast.top/https://github.com/example/project/release.zip",
    ]
    monkeypatch.setattr(rea_setup, "_platform_id", lambda: "macos-arm64")

    assert rea_setup._preferred_download_sources(sources) == [
        "https://mirrors.tuna.tsinghua.edu.cn/tools/release.zip",
        "https://mirror.nju.edu.cn/wireshark/osx/Wireshark.dmg",
        "https://mirrors.aliyun.com/wireshark/osx/Wireshark.dmg",
        "https://mirrors.cloud.tencent.com/tools/release.zip",
        "https://gh-proxy.org/https://github.com/example/project/release.zip",
        "https://ghfast.top/https://github.com/example/project/release.zip",
        "https://gh-proxy.com/https://github.com/example/project/release.zip",
        "https://github.com/example/project/release.zip",
        "https://1.na.dl.wireshark.org/osx/Wireshark.dmg",
    ]

    monkeypatch.setattr(rea_setup, "_platform_id", lambda: "windows-x64")
    assert rea_setup._preferred_download_sources(sources) == [
        "https://mirrors.tuna.tsinghua.edu.cn/tools/release.zip",
        "https://mirror.nju.edu.cn/wireshark/osx/Wireshark.dmg",
        "https://mirrors.aliyun.com/wireshark/osx/Wireshark.dmg",
        "https://mirrors.cloud.tencent.com/tools/release.zip",
        "https://gh-proxy.org/https://github.com/example/project/release.zip",
        "https://ghfast.top/https://github.com/example/project/release.zip",
        "https://gh-proxy.com/https://github.com/example/project/release.zip",
        "https://github.com/example/project/release.zip",
        "https://1.na.dl.wireshark.org/osx/Wireshark.dmg",
    ]


@pytest.mark.parametrize(
    ("component_id", "official_fragment"),
    [
        ("objdump", "https://repo.msys2.org/"),
        ("pcap", "https://www.wireshark.org/download/"),
    ],
)
def test_windows_download_order_preserves_official_fallbacks(
    monkeypatch,
    component_id: str,
    official_fragment: str,
) -> None:
    monkeypatch.setattr(rea_setup, "_platform_id", lambda: "windows-x64")
    component = rea_setup._manifest_components()[component_id]
    artifact = rea_setup._component_artifact(component)
    sources = [
        artifact["url"],
        *(artifact.get("fallback_urls") or []),
    ]

    ordered = rea_setup._preferred_download_sources(sources)

    assert ordered[0].startswith("https://mirrors.tuna.tsinghua.edu.cn/")
    assert set(ordered) == set(sources)
    assert any(source.startswith(official_fragment) for source in ordered)


@pytest.mark.parametrize("component_id", ["ghidra", "jadx"])
def test_large_github_artifact_prefers_gh_proxy_org_on_all_platforms(
    tmp_path: Path,
    monkeypatch,
    component_id: str,
) -> None:
    payload = b"verified-github-release"
    seen: list[list[str]] = []

    class FakeProcess:
        def __init__(self, argv, **_kwargs):
            seen.append(argv)
            Path(argv[argv.index("--output") + 1]).write_bytes(payload)
            self.returncode = 0

        def poll(self):
            return self.returncode

        def communicate(self):
            return "", ""

    artifact = {
        "url": f"https://github.com/example/{component_id}/release.zip",
        "fallback_urls": [
            f"https://gh-proxy.com/https://github.com/example/{component_id}/release.zip",
            f"https://ghfast.top/https://github.com/example/{component_id}/release.zip",
        ],
        "sha256": hashlib.sha256(payload).hexdigest(),
        "size_bytes": len(payload),
        "destination": f"cache/{component_id}.zip",
        "max_bytes": 1024,
        "resume": False,
    }
    component = {"id": component_id, "artifact": artifact}
    monkeypatch.setattr(rea_setup.shutil, "which", lambda _name: "/usr/bin/curl")
    monkeypatch.setattr(rea_setup.subprocess, "Popen", FakeProcess)

    monkeypatch.setattr(rea_setup, "_platform_id", lambda: "macos-arm64")
    rea_setup._download_component_artifact(component, tmp_path, artifact)
    macos_url = next(arg for arg in seen[-1] if arg.startswith("https://"))
    assert macos_url == (
        f"https://gh-proxy.org/https://github.com/example/{component_id}/release.zip"
    )

    artifact["destination"] = f"cache/{component_id}-windows.zip"
    monkeypatch.setattr(rea_setup, "_platform_id", lambda: "windows-x64")
    rea_setup._download_component_artifact(component, tmp_path, artifact)
    windows_urls = [
        arg for arg in seen[-1] if arg.startswith("https://")
    ]
    assert windows_urls == [
        f"https://gh-proxy.org/https://github.com/example/{component_id}/release.zip"
    ]


def test_macos_wireshark_mirror_order_does_not_change_windows(monkeypatch) -> None:
    pcap = rea_setup._manifest_components()["pcap"]

    monkeypatch.setattr(rea_setup, "_platform_id", lambda: "macos-arm64")
    macos = rea_setup._component_artifact(pcap)
    assert macos["url"].startswith("https://mirrors.tuna.tsinghua.edu.cn/")
    assert macos["fallback_urls"][0].startswith("https://mirror.nju.edu.cn/")
    assert macos["fallback_urls"][1].startswith("https://mirrors.aliyun.com/")

    monkeypatch.setattr(rea_setup, "_platform_id", lambda: "windows-x64")
    windows = rea_setup._component_artifact(pcap)
    assert windows["url"].startswith("https://2.na.dl.wireshark.org/")
    assert windows["fallback_urls"][:2] == [
        "https://1.na.dl.wireshark.org/win64/all-versions/Wireshark-4.6.9-x64.msi",
        "https://www.wireshark.org/download/win64/all-versions/Wireshark-4.6.9-x64.msi",
    ]


def test_resumed_download_attempts_always_get_the_fallback_timeout() -> None:
    assert rea_setup._download_attempt_timeout(0, 45, 900) == 45
    assert rea_setup._download_attempt_timeout(1, 45, 900) == 900
    assert rea_setup._download_attempt_timeout(2, 1800, 900) == 1800


def test_cutter_allows_slow_resumed_downloads(monkeypatch) -> None:
    monkeypatch.setattr(rea_setup, "_platform_id", lambda: "windows-x64")

    artifact = rea_setup._component_artifact(rea_setup._manifest_components()["cutter"])

    assert artifact["primary_timeout_seconds"] == 120
    assert artifact["fallback_timeout_seconds"] == 900


def test_download_supports_http11_user_agent_without_range_resume(
    tmp_path: Path,
    monkeypatch,
) -> None:
    payload = b"hopper-dmg"
    seen: list[list[str]] = []

    class FakeProcess:
        def __init__(self, argv, **_kwargs):
            seen.append(argv)
            Path(argv[argv.index("--output") + 1]).write_bytes(payload)
            self.returncode = 0

        def poll(self):
            return self.returncode

        def communicate(self):
            return "", ""

    artifact = {
        "url": "https://example.invalid/hopper.dmg",
        "sha1": hashlib.sha1(payload).hexdigest(),
        "size_bytes": len(payload),
        "destination": "cache/hopper.dmg",
        "max_bytes": 1024,
        "user_agent": "Workswarm-Hopper-Test",
        "resume": False,
        "http1_1": True,
    }
    monkeypatch.setattr(rea_setup.shutil, "which", lambda _name: "/usr/bin/curl")
    monkeypatch.setattr(rea_setup.subprocess, "Popen", FakeProcess)

    downloaded = rea_setup._download_component_artifact(
        {"artifact": artifact},
        tmp_path,
        artifact,
    )

    assert downloaded.read_bytes() == payload
    assert "--http1.1" in seen[0]
    assert "--continue-at" not in seen[0]
    assert seen[0][seen[0].index("--user-agent") + 1] == "Workswarm-Hopper-Test"


def test_download_cancellation_kills_active_curl(
    tmp_path: Path,
    monkeypatch,
) -> None:
    class _BlockingProcess:
        killed = False
        returncode = None

        def poll(self):
            return None

        def kill(self):
            self.killed = True
            self.returncode = -9

        def wait(self, timeout=None):
            del timeout
            return self.returncode

    payload = b"hopper-dmg"
    process = _BlockingProcess()
    checks = iter([False, False, True])

    artifact = {
        "url": "https://example.invalid/hopper.dmg",
        "sha1": hashlib.sha1(payload).hexdigest(),
        "size_bytes": len(payload),
        "destination": "cache/hopper.dmg",
        "max_bytes": 1024,
        "resume": False,
    }
    monkeypatch.setattr(rea_setup.shutil, "which", lambda _name: "/usr/bin/curl")
    monkeypatch.setattr(rea_setup.subprocess, "Popen", lambda *_args, **_kwargs: process)

    with pytest.raises(rea_setup.InstallCancelled):
        rea_setup._download_component_artifact(
            {"artifact": artifact},
            tmp_path,
            artifact,
            cancel_check=lambda: next(checks, True),
        )

    assert process.killed is True


def test_managed_executable_selection_prefers_declared_primary_name(
    tmp_path: Path,
    monkeypatch,
) -> None:
    workspace = tmp_path / "workspace"
    root = workspace / "rea" / "tools" / "cutter" / "2.5.0"
    wrong = root / "share" / "cons" / "cutter"
    expected = root / "Cutter-v2.5.0-Windows-x86_64" / "cutter.exe"

    def fake_extract(
        _archive: Path,
        destination: Path,
        _archive_type: str,
        *,
        node_command: Path | None = None,
    ) -> None:
        _ = node_command
        for path in (wrong, expected):
            portable = destination / path.relative_to(root)
            portable.parent.mkdir(parents=True, exist_ok=True)
            portable.write_text("", encoding="utf-8")

    monkeypatch.setattr(rea_setup, "_extract_archive_safely", fake_extract)
    component = {
        "id": "cutter",
        "env_key": "REA_CUTTER_COMMAND",
        "executable_names": ["Cutter.exe", "Cutter", "cutter"],
        "extract_to": "rea/tools/cutter/2.5.0",
    }

    result = rea_setup._apply_component_files(
        component,
        {"archive_type": "zip"},
        tmp_path / "cutter.zip",
        workspace,
        {},
    )

    assert result["REA_CUTTER_COMMAND"] == str(expected)


def test_cutter_bridge_install_adds_release_bridge_and_windows_runtime_fix(
    tmp_path: Path,
    monkeypatch,
) -> None:
    package = tmp_path / "rea-agents"
    bridge = package / "bridge" / "cutter" / "rea_bridge.py"
    bridge.parent.mkdir(parents=True)
    bridge.write_text("class ReaCutterPlugin: pass\n", encoding="utf-8")
    (package / "package.json").write_text(
        json.dumps({"version": "6.8.0"}),
        encoding="utf-8",
    )
    cutter = (
        tmp_path
        / "Cutter-v2.5.0-Windows-x86_64"
        / "cutter.exe"
    )
    cutter.parent.mkdir(parents=True)
    cutter.write_text("", encoding="utf-8")
    plugin_dir = tmp_path / "plugins" / "python"

    monkeypatch.setattr(rea_setup, "_rea_skill_source_candidates", lambda: [package])
    monkeypatch.setattr(rea_setup, "_cutter_user_plugin_dir", lambda: plugin_dir)
    monkeypatch.setattr(rea_setup, "_platform_id", lambda: "windows-x64")

    def fake_libffi(_workspace: Path, cutter_root: Path) -> Path:
        destination = cutter_root / "libffi-8.dll"
        destination.write_bytes(b"fixture")
        return destination

    monkeypatch.setattr(rea_setup, "_ensure_cutter_libffi", fake_libffi)

    installed = rea_setup._install_cutter_bridge(cutter, tmp_path / "workspace")

    assert (plugin_dir / "rea_bridge.py").is_file()
    assert (plugin_dir / "workswarm_rea_bridge.py").is_file()
    assert (cutter.parent / "libffi-8.dll").is_file()
    assert installed["bootstrap"] == str(plugin_dir / "workswarm_rea_bridge.py")
    ready, reason = rea_setup._cutter_bridge_readiness(cutter)
    assert ready is True
    assert "启动 Cutter 后可连接" in reason


def test_cutter_bridge_install_adds_macos_lifecycle_fix_without_windows_runtime(
    tmp_path: Path,
    monkeypatch,
) -> None:
    package = tmp_path / "rea-agents"
    bridge = package / "bridge" / "cutter" / "rea_bridge.py"
    bridge.parent.mkdir(parents=True)
    bridge.write_text("class ReaCutterPlugin: pass\n", encoding="utf-8")
    (package / "package.json").write_text(
        json.dumps({"version": "6.8.0"}),
        encoding="utf-8",
    )
    app = tmp_path / "Cutter.app"
    cutter = app / "Contents" / "MacOS" / "Cutter"
    cutter.parent.mkdir(parents=True)
    cutter.write_text("", encoding="utf-8")
    with (app / "Contents" / "Info.plist").open("wb") as stream:
        plistlib.dump({"CFBundleShortVersionString": "2.5.0"}, stream)
    plugin_dir = tmp_path / "plugins" / "python"

    monkeypatch.setattr(rea_setup, "_rea_skill_source_candidates", lambda: [package])
    monkeypatch.setattr(rea_setup, "_cutter_user_plugin_dir", lambda: plugin_dir)
    monkeypatch.setattr(rea_setup, "_platform_id", lambda: "macos-arm64")
    monkeypatch.setattr(
        rea_setup,
        "_ensure_cutter_libffi",
        lambda *_args: (_ for _ in ()).throw(AssertionError("must not download Windows runtime")),
    )

    installed = rea_setup._install_cutter_bridge(cutter, tmp_path / "workspace")

    assert installed["bootstrap"] == str(plugin_dir / "workswarm_rea_bridge.py")
    assert installed["libffi"] is None
    ready, reason = rea_setup._cutter_bridge_readiness(cutter)
    assert ready is True
    assert "启动 Cutter 后可连接" in reason


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="DMG extraction test requires macOS filesystem symlink semantics",
)
def test_dmg_extraction_uses_ditto_only_for_app_bundles(
    tmp_path: Path,
    monkeypatch,
) -> None:
    destination = tmp_path / "destination"
    calls: list[list[str]] = []

    def fake_run(argv, **_kwargs):
        calls.append(argv)
        command = argv[0]
        if command == "hdiutil" and argv[1] == "attach":
            mount = Path(argv[argv.index("-mountpoint") + 1])
            app = mount / "Cutter.app" / "Contents" / "MacOS"
            app.mkdir(parents=True)
            (app / "Cutter").write_text("", encoding="utf-8")
            (mount / ".background").mkdir()
            (mount / "Applications").symlink_to("/Applications", target_is_directory=True)
        elif command == "ditto":
            target = Path(argv[2])
            (target / "Contents" / "MacOS").mkdir(parents=True)
            (target / "Contents" / "MacOS" / "Cutter").write_text("", encoding="utf-8")
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(rea_setup, "_run", fake_run)

    rea_setup._extract_archive_safely(
        tmp_path / "Cutter.dmg",
        destination,
        "dmg",
    )

    assert (destination / "Cutter.app" / "Contents" / "MacOS" / "Cutter").is_file()
    assert not (destination / "Applications").exists()
    assert not (destination / ".background").exists()
    ditto_calls = [call for call in calls if call[0] == "ditto"]
    assert ditto_calls == [["ditto", str(destination / ".mount" / "Cutter.app"), str(destination / "Cutter.app")]]


def test_pkg_extraction_uses_nonexistent_staging_directory(
    tmp_path: Path,
    monkeypatch,
) -> None:
    destination = tmp_path / "tools" / "rizin" / "0.9.1"
    destination.mkdir(parents=True)
    (destination / "old.txt").write_text("old", encoding="utf-8")

    def fake_run(argv, **_kwargs):
        assert argv[:2] == ["pkgutil", "--expand-full"]
        staging = Path(argv[-1])
        assert not staging.exists()
        (staging / "payload" / "bin").mkdir(parents=True)
        (staging / "payload" / "bin" / "rizin").write_text("", encoding="utf-8")
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(rea_setup, "_run", fake_run)

    rea_setup._extract_archive_safely(
        tmp_path / "rizin.pkg",
        destination,
        "pkg",
    )

    assert (destination / "payload" / "bin" / "rizin").is_file()
    assert not (destination / "old.txt").exists()
    assert not list(destination.parent.glob(".0.9.1.*"))


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="Windows does not expose POSIX executable mode bits",
)
def test_zip_extraction_preserves_unix_executable_mode(
    tmp_path: Path,
    monkeypatch,
) -> None:
    archive = tmp_path / "tool.zip"
    with zipfile.ZipFile(archive, "w") as zipped:
        member = zipfile.ZipInfo("support/analyzeHeadless")
        member.external_attr = 0o100755 << 16
        zipped.writestr(member, "#!/bin/sh\n")
    monkeypatch.setattr(rea_setup.os, "name", "posix")

    rea_setup._extract_zip_safely(archive, tmp_path / "tool")

    executable = tmp_path / "tool" / "support" / "analyzeHeadless"
    assert executable.stat().st_mode & 0o111 == 0o111
    executable.chmod(0o644)

    rea_setup._restore_zip_file_modes(archive, tmp_path / "tool")

    assert executable.stat().st_mode & 0o111 == 0o111


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="macOS shell launchers cannot execute natively on Windows",
)
def test_macos_rizin_uses_private_dylib_launcher(
    tmp_path: Path,
    monkeypatch,
) -> None:
    workspace = tmp_path / "workspace"
    rizin = (
        workspace
        / "rea"
        / "tools"
        / "rizin"
        / "0.9.1"
        / "rizin.pkg"
        / "Payload"
        / "usr"
        / "local"
        / "bin"
        / "rizin"
    )

    def fake_extract(
        _archive: Path,
        _destination: Path,
        _archive_type: str,
        *,
        node_command: Path | None = None,
    ) -> None:
        _ = node_command
        rizin.parent.mkdir(parents=True)
        rizin.write_text("#!/bin/sh\necho 'rizin 0.9.1'\n", encoding="utf-8")
        rizin.chmod(0o755)

    monkeypatch.setattr(rea_setup, "_extract_archive_safely", fake_extract)
    monkeypatch.setattr(rea_setup, "_platform_id", lambda: "macos-arm64")
    component = {
        "id": "rizin",
        "env_key": "REA_RIZIN_COMMAND",
        "executable_names": ["rizin.exe", "rizin"],
        "extract_to": "rea/tools/rizin/0.9.1",
    }

    result = rea_setup._apply_component_files(
        component,
        {"archive_type": "pkg"},
        tmp_path / "rizin.pkg",
        workspace,
        {},
    )

    launcher = Path(result["REA_RIZIN_COMMAND"])
    launched = subprocess.run([str(launcher)], check=False, capture_output=True, text=True)
    assert launched.stdout.strip() == "rizin 0.9.1"


def test_cutter_libffi_is_extracted_with_inner_hash_check(tmp_path: Path) -> None:
    payload = b"official-libffi-fixture"
    archive = tmp_path / "python-embed.zip"
    with zipfile.ZipFile(archive, "w") as zipped:
        zipped.writestr("libffi-8.dll", payload)
    destination = tmp_path / "cutter" / "libffi-8.dll"

    rea_setup._extract_zip_member_atomically(
        archive,
        "libffi-8.dll",
        destination,
        hashlib.sha256(payload).hexdigest(),
    )

    assert destination.read_bytes() == payload


def test_cutter_verification_rejects_incomplete_bridge(
    tmp_path: Path,
    monkeypatch,
) -> None:
    runtime_root = tmp_path / "runtime"
    runtime_root.mkdir()
    runtime = _runtime(runtime_root)
    cutter = tmp_path / "cutter.exe"
    cutter.write_text("", encoding="utf-8")
    monkeypatch.setattr(
        rea_setup,
        "_cutter_bridge_readiness",
        lambda _path: (False, "REA Cutter 桥接插件尚未安装"),
    )

    result = rea_setup._verify_component(
        "cutter",
        runtime,
        {"REA_CUTTER_COMMAND": str(cutter)},
    )

    assert result["ok"] is False
    assert result["code"] == "cutter_bridge_incomplete"
    assert "桥接插件尚未安装" in result["detail"]


def test_client_verification_reports_rea_error_instead_of_success_fallback(
    tmp_path: Path,
    monkeypatch,
) -> None:
    runtime_root = tmp_path / "runtime"
    runtime_root.mkdir()
    runtime = _runtime(runtime_root)
    monkeypatch.setattr(
        rea_setup,
        "_rea_cli_json",
        lambda *_args, **_kwargs: {
            "ok": False,
            "error": {
                "code": "capability_unavailable",
                "message": "Execution denied (EACCES)",
            },
        },
    )

    result = rea_setup._verify_component(
        "adb",
        runtime,
        {"REA_ADB_PATH": str(tmp_path / "adb")},
    )

    assert result["ok"] is False
    assert result["code"] == "capability_unavailable"
    assert "EACCES" in result["detail"]


def test_hopper_verification_uses_scoped_doctor_check(
    tmp_path: Path,
    monkeypatch,
) -> None:
    runtime = _runtime(tmp_path)
    launcher = str(tmp_path / "hopper")
    monkeypatch.setattr(rea_setup, "_platform_id", lambda: "linux-x64")
    monkeypatch.setattr(
        rea_setup,
        "_rea_cli_json",
        lambda *_args, **_kwargs: {
            "ok": True,
            "data": {
                "healthy": True,
                "hopperPath": launcher,
                "scope_checks": [
                    {"name": "node", "ok": True},
                    {"name": "hopper", "ok": True, "detail": launcher},
                ],
                "providerInspections": [],
            },
        },
    )

    result = rea_setup._verify_component(
        "hopper",
        runtime,
        {"HOPPER_LAUNCHER_PATH": launcher},
    )

    assert result["ok"] is True
    assert result["code"] is None
    assert launcher in result["detail"]


def test_provider_verification_reads_doctor_error_envelope(
    tmp_path: Path,
    monkeypatch,
) -> None:
    runtime = _runtime(tmp_path)
    monkeypatch.setattr(
        rea_setup,
        "_rea_cli_json",
        lambda *_args, **_kwargs: {
            "ok": False,
            "error": {
                "providerInspections": [
                    {
                        "id": "ghidra",
                        "available": False,
                        "providerVersion": "12.1.4",
                        "checks": [
                            {
                                "name": "headless",
                                "ok": False,
                                "code": "executable_missing",
                                "detail": "support/analyzeHeadless is not executable",
                            }
                        ],
                    }
                ]
            },
        },
    )

    result = rea_setup._verify_component("ghidra", runtime, {})

    assert result["ok"] is False
    assert result["code"] == "executable_missing"
    assert "not executable" in result["detail"]


def test_managed_executable_can_configure_parent_directory(
    tmp_path: Path,
    monkeypatch,
) -> None:
    workspace = tmp_path / "workspace"
    root = workspace / "rea" / "tools" / "wabt" / "1.0.42"
    expected = root / "wabt-1.0.42" / "bin" / "wasm-validate.exe"

    def fake_extract(
        _archive: Path,
        destination: Path,
        _archive_type: str,
        *,
        node_command: Path | None = None,
    ) -> None:
        _ = node_command
        portable = destination / expected.relative_to(root)
        portable.parent.mkdir(parents=True)
        portable.write_text("", encoding="utf-8")

    monkeypatch.setattr(rea_setup, "_extract_archive_safely", fake_extract)
    component = {
        "id": "wabt",
        "env_key": "REA_WABT_BIN_DIRECTORY",
        "executable_names": ["wasm-validate.exe", "wasm-validate"],
        "env_directory": True,
        "extract_to": "rea/tools/wabt/1.0.42",
    }

    result = rea_setup._apply_component_files(
        component,
        {"archive_type": "tar.gz"},
        tmp_path / "wabt.tar.gz",
        workspace,
        {},
    )

    assert result["REA_WABT_BIN_DIRECTORY"] == str(expected.parent)


def test_managed_executable_map_marks_binary_executable(
    tmp_path: Path,
    monkeypatch,
) -> None:
    workspace = tmp_path / "workspace"
    android = workspace / "rea" / "tools" / "adb" / "37.0.1" / "platform-tools" / "adb"

    def fake_extract(
        _archive: Path,
        _destination: Path,
        _archive_type: str,
        *,
        node_command: Path | None = None,
    ) -> None:
        _ = node_command
        android.parent.mkdir(parents=True)
        android.write_text("", encoding="utf-8")

    monkeypatch.setattr(rea_setup, "_extract_archive_safely", fake_extract)
    monkeypatch.setattr(rea_setup, "_platform_id", lambda: "macos-arm64")
    monkeypatch.setattr(rea_setup.os, "name", "posix")
    component = {
        "id": "adb",
        "env_key": "REA_ADB_PATH",
        "executables": {"macos-arm64": "platform-tools/adb"},
        "extract_to": "rea/tools/adb/37.0.1",
    }

    result = rea_setup._apply_component_files(
        component,
        {"archive_type": "zip"},
        tmp_path / "platform-tools.zip",
        workspace,
        {},
    )

    assert result["REA_ADB_PATH"] == str(android)
    assert os.access(android, os.X_OK)


def test_pwntools_environment_reuses_only_exact_package_versions(
    tmp_path: Path,
    monkeypatch,
) -> None:
    python = tmp_path / "python.exe"
    python.write_text("", encoding="utf-8")
    outputs = iter(
        [
            '{"pwntools": "4.15.0", "pyelftools": "0.33", "unicorn": "2.1.2"}',
            '{"pwntools": "4.14.0", "pyelftools": "0.33", "unicorn": "2.1.2"}',
        ]
    )
    monkeypatch.setattr(
        rea_setup,
        "_run",
        lambda *_args, **_kwargs: subprocess.CompletedProcess(
            [],
            0,
            next(outputs),
            "",
        ),
    )

    assert rea_setup._python_component_compatible("pwntools", python) is True
    assert rea_setup._python_component_compatible("pwntools", python) is False


def test_managed_python_component_writes_rea_pwntools_python(
    tmp_path: Path,
    monkeypatch,
) -> None:
    workspace = tmp_path / "workspace"
    uv = tmp_path / "uv.exe"
    uv.write_text("", encoding="utf-8")
    component = rea_setup._manifest_components()["pwntools"]

    def fake_run(argv, **_kwargs):
        if "venv" in argv:
            python = workspace / "rea" / "tools" / "python" / "pwntools" / "Scripts" / "python.exe"
            python.parent.mkdir(parents=True)
            python.write_text("", encoding="utf-8")
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(rea_setup, "ensure_uv_runtime", lambda *_args, **_kwargs: uv)
    monkeypatch.setattr(rea_setup, "_run", fake_run)
    monkeypatch.setattr(rea_setup.os, "name", "nt")

    env = rea_setup._install_python_component(
        "pwntools",
        component,
        workspace,
        None,
        component_start=20,
        component_end=40,
        cancel_check=None,
    )

    assert env == {
        "REA_PWNTOOLS_PYTHON": str(
            workspace / "rea" / "tools" / "python" / "pwntools" / "Scripts" / "python.exe"
        )
    }


def test_reuse_jadx_jar_requires_manifest_hash(tmp_path: Path, monkeypatch) -> None:
    payload = b"corrupted-not-a-jar"
    jar = tmp_path / "Downloads" / "jadx-headless-mcp-0.6.0-all.jar"
    jar.parent.mkdir(parents=True)
    jar.write_bytes(payload)
    component = {
        "id": "jadx",
        "artifact": {
            "version": "9.9.9",
            "size_bytes": len(payload),
            "sha256": hashlib.sha256(payload).hexdigest(),
        },
    }
    monkeypatch.setattr(rea_setup, "_manifest_components", lambda: {"jadx": component})
    workspace = tmp_path / "workspace"

    reused = rea_setup._reuse_existing_component(
        "jadx", {"REA_JADX_MCP_JAR": str(jar)}, workspace,
    )

    assert reused == ({"REA_JADX_MCP_JAR": str(jar.resolve())}, "9.9.9")

    # Same size but different bytes: the manifest hash no longer matches.
    jar.write_bytes(b"x" * len(payload))
    assert rea_setup._reuse_existing_component(
        "jadx", {"REA_JADX_MCP_JAR": str(jar)}, workspace,
    ) is None

    # A zero-byte / truncated download is never reusable.
    jar.write_bytes(b"")
    assert rea_setup._reuse_existing_component(
        "jadx", {"REA_JADX_MCP_JAR": str(jar)}, workspace,
    ) is None


def test_reuse_jadx_jar_without_manifest_hash_is_rejected(tmp_path: Path, monkeypatch) -> None:
    jar = tmp_path / "jadx-headless-mcp-0.7.1-all.jar"
    jar.write_bytes(b"jar")
    component = {"id": "jadx", "artifact": {"version": "0.7.1", "size_bytes": 3}}
    monkeypatch.setattr(rea_setup, "_manifest_components", lambda: {"jadx": component})

    assert rea_setup._reuse_existing_component(
        "jadx", {"REA_JADX_MCP_JAR": str(jar)}, tmp_path / "workspace",
    ) is None



def test_reuse_jadx_scans_all_candidates(tmp_path: Path, monkeypatch) -> None:
    """A newer stale jar must not stop the scan: the pinned build is found next."""
    payload = b"pinned-jadx-jar"
    component = {
        "id": "jadx",
        "artifact": {
            "version": "0.7.1",
            "size_bytes": len(payload),
            "sha256": hashlib.sha256(payload).hexdigest(),
        },
    }
    monkeypatch.setattr(rea_setup, "_manifest_components", lambda: {"jadx": component})
    tools = tmp_path / "workspace" / "rea" / "tools" / "jadx"
    tools.mkdir(parents=True)
    (tools / "jadx-headless-mcp-9.9.9-all.jar").write_bytes(b"unrelated-jar")
    pinned = tools / "jadx-headless-mcp-0.6.0-all.jar"
    pinned.write_bytes(payload)

    reused = rea_setup._reuse_existing_component("jadx", {}, tmp_path / "workspace")

    assert reused == ({"REA_JADX_MCP_JAR": str(pinned.resolve())}, "0.7.1")


def test_configured_component_requires_manifest_for_jadx(tmp_path: Path, monkeypatch) -> None:
    """A persisted broken jar must not be reported as a configured component."""
    payload = b"pinned-jadx-jar"
    component = {
        "id": "jadx",
        "env_keys": ["REA_JADX_MCP_JAR"],
        "artifact": {
            "version": "0.7.1",
            "size_bytes": len(payload),
            "sha256": hashlib.sha256(payload).hexdigest(),
        },
    }
    monkeypatch.setattr(rea_setup, "_manifest_components", lambda: {"jadx": component})
    jar = tmp_path / "jadx-headless-mcp-0.7.1-all.jar"
    jar.write_bytes(b"truncated")

    configured, _values, value = rea_setup._configured_component(
        "jadx", {"REA_JADX_MCP_JAR": str(jar)},
    )
    assert configured is False
    assert value == str(jar)

    jar.write_bytes(payload)
    configured, values, value = rea_setup._configured_component(
        "jadx", {"REA_JADX_MCP_JAR": str(jar)},
    )
    assert configured is True
    assert values == {"REA_JADX_MCP_JAR": str(jar)}


def test_real_manifest_records_jadx_artifact_identity() -> None:
    """The reuse gate is only as good as the manifest identity it compares against."""
    artifact = rea_setup._manifest_components()["jadx"]["artifact"]

    assert str(artifact.get("version") or "").strip()
    assert isinstance(artifact.get("size_bytes"), int) and artifact["size_bytes"] > 0
    assert len(str(artifact.get("sha256") or "")) == 64
