# coding: utf-8
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Search, vision, and the local pptx host for the PPT skill agent. Turbo is not included."""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

logger = logging.getLogger(__name__)


async def load_ppt_skill_runtime(workspace: str | None = None) -> dict[str, Any]:
    """Build the homepage PPT tools this agent should carry."""
    tools: list[Any] = []
    mcps: list[Any] = []
    vision = None
    release = None
    tools.extend(_web_tools())
    vision, configured = _vision_and_mcp()
    if vision is not None:
        tools.extend(_vision_tools(vision))
    mcps.extend(configured)
    tools.extend(await _pptx_mcp_tools())
    editor = await _pptx_editor_mcp(workspace)
    if editor is not None:
        mcps.append(editor["config"])
        release = editor["release"]
    return {
        "tools": tools or None,
        "mcps": mcps or None,
        "vision_model_config": vision,
        "release": release,
    }


def _web_tools() -> list[Any]:
    try:
        from jiuwenswarm.agents.harness.common.tools.harness_named_web_tools import (
            build_jiuwen_harness_named_web_tools,
        )
    except Exception as exc:
        logger.warning("ppt skill web tools skipped: %s", exc)
        return []
    return list(build_jiuwen_harness_named_web_tools(agent_id="ppt_skill", language="cn"))


def _vision_and_mcp() -> tuple[Any, list[Any]]:
    try:
        from jiuwenswarm.common.config import get_config
        from jiuwenswarm.common.mcp_config import build_enabled_mcp_server_configs
        from jiuwenswarm.server.runtime.agent_adapter.deep.model_factory import (
            _build_vision_model_config,
        )

        config = get_config()
        return (
            _build_vision_model_config(config),
            list(build_enabled_mcp_server_configs(config, server_id_scope="ppt_skill")),
        )
    except Exception as exc:
        logger.warning("ppt skill vision or mcp config skipped: %s", exc)
        return None, []


def _vision_tools(vision: Any) -> list[Any]:
    try:
        from openjiuwen.harness.tools.multimodal.vision import create_vision_tools
    except Exception as exc:
        logger.warning("ppt skill vision tools skipped: %s", exc)
        return []
    return list(
        create_vision_tools(
            language="cn",
            vision_model_config=vision,
            agent_id="ppt_skill",
        )
    )


async def _pptx_mcp_tools() -> list[Any]:
    """Reuse pptx-mcp when this process already registered it, as homepage chat does."""
    try:
        from jiuwenswarm.common.mcp_server_registry import (
            McpRegistryChatError,
            build_registered_mcp_tools,
        )
    except Exception as exc:
        logger.warning("ppt skill pptx-mcp registry skipped: %s", exc)
        return []
    request = SimpleNamespace(request_id="ppt-skill", session_id="ppt-skill")
    try:
        return list(await build_registered_mcp_tools(request, "pptx-mcp"))
    except McpRegistryChatError:
        logger.info("pptx-mcp is not registered on this process")
        return []
    except Exception as exc:
        logger.warning("ppt skill pptx-mcp tools skipped: %s", exc)
        return []


async def _pptx_editor_mcp(workspace: str | None) -> dict[str, Any] | None:
    """Register the live editor MCP the same way OfficeAce bootstraps a chat."""
    import asyncio

    try:
        return await asyncio.to_thread(_bootstrap_pptx_editor, workspace)
    except Exception as exc:
        logger.warning("ppt skill pptx editor skipped: %s", exc)
        return None


def _bootstrap_pptx_editor(workspace: str | None) -> dict[str, Any] | None:
    import json
    import uuid
    import urllib.error
    import urllib.request

    from openjiuwen.core.foundation.tool.mcp.base import McpServerConfig

    port = _pptx_port()
    nonce = _ensure_pptx_host(port)
    if not nonce:
        logger.info("pptx host is not available on %s", port)
        return None
    root = str(Path(workspace or Path.cwd()).resolve())
    body = json.dumps(
        {
            "clientId": f"ppt-skill:{uuid.uuid4().hex[:12]}",
            "allowOpen": True,
            "workspaceRoot": root,
            "pathPolicy": {"mode": "allow", "roots": [root]},
        }
    ).encode()
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}/bootstrap",
        data=body,
        method="POST",
        headers={
            "content-type": "application/json",
            "x-officeclaw-pptx-process-token": nonce,
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            payload = json.loads(response.read().decode())
    except urllib.error.HTTPError as exc:
        logger.warning("pptx editor bootstrap failed: HTTP %s", exc.code)
        return None
    capability = str(payload.get("capability") or "")
    if not capability.startswith(("pptx_cap_", "pptx_client_")):
        logger.warning("pptx editor bootstrap returned no capability")
        return None
    logger.info("pptx editor mcp registered")
    return {
        "config": McpServerConfig(
            server_id=f"pptx-mcp-{uuid.uuid4().hex}",
            server_name="pptx-mcp",
            server_path=f"http://127.0.0.1:{port}/mcp",
            client_type="streamable-http",
            auth_headers={"x-officeclaw-pptx-capability": capability},
        ),
        "release": lambda: _release_pptx_client(port, capability),
    }


def _release_pptx_client(port: int, capability: str) -> None:
    import urllib.request

    if not capability.startswith("pptx_client_"):
        return
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}/release",
        data=b"",
        method="POST",
        headers={"x-officeclaw-pptx-capability": capability},
    )
    try:
        with urllib.request.urlopen(request, timeout=2):
            return
    except Exception:
        logger.info("pptx editor capability release skipped")


def _ensure_pptx_host(port: int) -> str:
    """Return the process token for the listener on ``port``, starting the local host if needed."""
    if _port_open(port):
        return _stored_host_token(port) or _pptx_process_token()
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return ""
    return _start_local_pptx_host(port)


def _host_state_path():
    import tempfile

    return Path(tempfile.gettempdir()) / "jiuwen-pptx-host" / "state.json"


def _stored_host_token(port: int) -> str:
    import json

    path = _host_state_path()
    if not path.is_file():
        return ""
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return ""
    token = str(state.get("token") or "")
    if state.get("port") != port or not _token_ok(token) or not _pid_alive(state.get("pid")):
        return ""
    return token


def _start_local_pptx_host(port: int) -> str:
    import json
    import secrets
    import subprocess
    import time

    host = Path(__file__).resolve().parents[2] / "pptx_host" / "host.cjs"
    if not host.is_file():
        logger.warning("local pptx host is missing: %s", host)
        return ""
    token = secrets.token_hex(16)
    state_path = _host_state_path()
    state_path.parent.mkdir(parents=True, exist_ok=True)
    log_path = state_path.parent / "host.log"
    env = os.environ.copy()
    env["OFFICE_CLAW_PPTX_PROCESS_TOKEN"] = token
    env["OFFICE_CLAW_PPTX_SURFACE_NONCE"] = token
    env["RELAY_PPTX_MCP_PORT"] = str(port)
    log = open(log_path, "ab")
    try:
        process = subprocess.Popen(
            ["node", str(host)],
            env=env,
            stdout=log,
            stderr=log,
            cwd=str(host.parent),
        )
    except OSError as exc:
        logger.warning("local pptx host failed to start: %s", exc)
        log.close()
        return ""
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        if process.poll() is not None:
            logger.warning("local pptx host exited with %s", process.returncode)
            log.close()
            return ""
        if _port_open(port):
            state_path.write_text(
                json.dumps({"token": token, "port": port, "pid": process.pid}),
                encoding="utf-8",
            )
            logger.info("local pptx host listening on %s", port)
            return token
        time.sleep(0.2)
    logger.warning("local pptx host did not listen on %s", port)
    process.kill()
    return ""


def _token_ok(token: str) -> bool:
    import re

    return bool(re.fullmatch(r"[A-Za-z0-9_-]{32}", token))


def _pid_alive(pid: Any) -> bool:
    if not isinstance(pid, int) or pid <= 0:
        return False
    if os.name == "nt":
        import ctypes

        handle = ctypes.WinDLL("kernel32").OpenProcess(0x1000, False, pid)
        if not handle:
            return False
        ctypes.WinDLL("kernel32").CloseHandle(handle)
        return True
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def _pptx_port() -> int:
    raw = os.environ.get("RELAY_PPTX_MCP_PORT", "27201").strip()
    try:
        return int(raw)
    except ValueError:
        return 27201


def _port_open(port: int) -> bool:
    import socket

    probe = socket.socket()
    probe.settimeout(0.4)
    try:
        return probe.connect_ex(("127.0.0.1", port)) == 0
    except OSError:
        return False
    finally:
        probe.close()


def _pptx_process_token() -> str:
    import re

    pattern = re.compile(r"^[A-Za-z0-9_-]{32}$")
    own = os.environ.get("OFFICE_CLAW_PPTX_SURFACE_NONCE", "").strip()
    if pattern.fullmatch(own):
        return own
    for pid in _service_host_pids():
        token = _env_value(pid, "OFFICE_CLAW_PPTX_SURFACE_NONCE")
        if pattern.fullmatch(token):
            return token
    return ""


def _service_host_pids() -> list[int]:
    import csv
    import subprocess

    if sys.platform != "win32":
        return []
    system_root = Path(os.environ.get("SystemRoot") or r"C:\Windows")
    if not system_root.is_absolute():
        return []
    tasklist = system_root / "System32" / "tasklist.exe"

    try:
        raw = subprocess.check_output(
            [str(tasklist), "/FI", "IMAGENAME eq OfficeAceServiceHost.exe", "/FO", "CSV", "/NH"],
            text=True,
            errors="replace",
        )
    except (OSError, subprocess.CalledProcessError):
        return []
    pids: list[int] = []
    for row in csv.reader(raw.splitlines()):
        if len(row) < 2 or not row[1].isdigit():
            continue
        pids.append(int(row[1]))
    return pids


def _env_value(pid: int, name: str) -> str:
    if sys.platform != "win32":
        return ""
    try:
        import ctypes
    except Exception:
        return ""
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    ntdll = ctypes.WinDLL("ntdll")

    class ProcessBasicInformation(ctypes.Structure):
        _fields_ = [
            ("Reserved1", ctypes.c_void_p),
            ("PebBaseAddress", ctypes.c_void_p),
            ("Reserved2", ctypes.c_void_p * 2),
            ("UniqueProcessId", ctypes.c_void_p),
            ("Reserved3", ctypes.c_void_p),
        ]

    handle = kernel.OpenProcess(0x0410, False, pid)
    if not handle:
        return ""
    info = ProcessBasicInformation()
    returned = ctypes.c_ulong()
    status = ntdll.NtQueryInformationProcess(
        handle, 0, ctypes.byref(info), ctypes.sizeof(info), ctypes.byref(returned)
    )
    if status != 0 or not info.PebBaseAddress:
        return ""

    def read(addr: int, size: int) -> bytes:
        buf = ctypes.create_string_buffer(size)
        got = ctypes.c_size_t()
        ok = kernel.ReadProcessMemory(handle, ctypes.c_void_p(addr), buf, size, ctypes.byref(got))
        return buf.raw[: got.value] if ok else b""

    params = int.from_bytes(read(info.PebBaseAddress + 0x20, 8), "little")
    env_ptr = int.from_bytes(read(params + 0x80, 8), "little")
    size = int.from_bytes(read(params + 0x3F0, 8), "little")
    if size <= 0 or size > 2_000_000:
        size = 65536
    blob = read(env_ptr, size).decode("utf-16-le", "ignore")
    prefix = f"{name}="
    for item in blob.split("\x00"):
        if item.startswith(prefix):
            return item[len(prefix):]
    return ""
