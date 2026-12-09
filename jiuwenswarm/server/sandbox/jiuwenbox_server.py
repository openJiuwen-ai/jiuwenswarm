# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Entry point for the JiuwenBox process owned by Swarm."""

import os
import sys
from dataclasses import replace
from inspect import signature
from pathlib import Path


def _read_policy_text(path: str | Path) -> str:
    """Read the same UTF-8 policy used by the JiuwenBox server."""
    return Path(path).read_text(encoding="utf-8-sig")


def _adapt_windows_jiuwenbox() -> None:
    """Bridge the Windows policy and create contracts in the pinned release."""
    from jiuwenbox.server import policy_engine
    from jiuwenbox.models.sandbox import ExecResult
    from jiuwenbox.server.runtime.base import RuntimeExecRequest
    from jiuwenbox.server.runtime.errors import SandboxCreateError
    from jiuwenbox.server.runtime.windows.runtime import WindowsRuntime

    # The Windows ACL preflight still imports the removed policy helper.
    if not hasattr(policy_engine, "read_policy_text"):
        policy_engine.read_policy_text = _read_policy_text

    execute = WindowsRuntime.exec

    async def exec_with_windows_shell(
        self: WindowsRuntime,
        sandbox_id: str,
        request: RuntimeExecRequest,
    ) -> ExecResult:
        # Use JiuwenBox's native shell resolver instead of Windows finding the WSL stub.
        command = request.command
        if len(command) == 3 and command[0] == "bash" and command[1] in {"-c", "-lc"}:
            request = replace(request, command=["/bin/bash", command[1], command[2]])
        # Give native shells access to system commands even if the caller omitted PATH.
        environment = request.env or {}
        system_root = os.environ.get("SystemRoot")
        if system_root and not any(key.upper() == "PATH" for key in environment):
            request = replace(request, env={**environment, "PATH": str(Path(system_root) / "System32")})
        return await execute(self, sandbox_id, request)

    WindowsRuntime.exec = exec_with_windows_shell

    create = WindowsRuntime.create
    if "stdout" in signature(create).parameters:
        return

    async def create_with_manager_contract(
        self: WindowsRuntime,
        sandbox_id: str,
        policy_path: Path,
        env: dict[str, str] | None = None,
        *,
        stdout: str = "",
        stderr: str = "",
    ) -> int | None:
        # The manager passes redirects and stores the returned PID directly.
        if stdout or stderr:
            raise SandboxCreateError("Windows JiuwenBox does not support host stdout/stderr redirects")
        instance = await create(self, sandbox_id, policy_path, env)
        return instance.pid

    WindowsRuntime.create = create_with_manager_contract


def main() -> None:
    """Run the installed JiuwenBox server in the current process."""
    if sys.platform == "win32":
        _adapt_windows_jiuwenbox()

    from uvicorn import main as run_uvicorn

    run_uvicorn()


if __name__ == "__main__":
    main()
