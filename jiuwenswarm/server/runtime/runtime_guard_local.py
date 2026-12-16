"""Local SDK I/O uses the same resource decisions and confirmation cards as DLL I/O."""

import asyncio
import os
from pathlib import Path

from jiuwenswarm.server.runtime.runtime_guard_bridge import WindowsGuardExecution


class _HostProcess:
    """Only an in-process SDK call can enter this adapter; it has no IPC listener."""

    @staticmethod
    def contains(pid):
        return pid == os.getpid()


class LocalGuardExecution(WindowsGuardExecution):
    def __init__(self, **kwargs):
        super().__init__(dll=Path(__file__), **kwargs)
        self.job = _HostProcess()

    async def observe(self, name, arguments):
        if name.startswith("file_"):
            mask = {"file_read": 1, "file_write": 2, "file_delete": 8}[name]
            arguments = str(Path(arguments).resolve())
            return await self.check_file_batch(os.getpid(), [(arguments, mask)],
                                               event_name=name, event_arguments=arguments)
        elif name.startswith("network_"):
            subject = {"kind": "url", "url": arguments["url"] if isinstance(arguments, dict) else arguments}
        elif name == "process_kill":
            subject = {"kind": "process", "pid": int(arguments)}
        else:
            raise ValueError("Unsupported SDK runtime operation")
        return await self.check_resource(os.getpid(), subject, event_name=name, event_arguments=arguments)

    async def close(self):
        self.approvals.cancel_execution(self.context.execution_id)
        self.context.finish()
        tasks = list(self.pending.values())
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self.pending.clear()
