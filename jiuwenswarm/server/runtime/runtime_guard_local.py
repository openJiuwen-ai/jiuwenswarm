"""Local SDK I/O uses the same resource decisions and confirmation cards as DLL I/O."""

import asyncio
import ctypes as ct
from ctypes import wintypes as wt
import os
from pathlib import Path
import sys

from jiuwenswarm.server.runtime.runtime_guard_bridge import WindowsGuardExecution


class _HostProcess:
    """Only an in-process SDK call can enter this adapter; it has no IPC listener."""

    _creation_time = None

    @staticmethod
    def contains(pid):
        return pid == os.getpid()

    @classmethod
    def process_start_time(cls, pid):
        if pid != os.getpid() or sys.platform != "win32":
            raise OSError("The SDK host process identity is unavailable")
        if cls._creation_time is None:
            kernel32 = ct.WinDLL("kernel32", use_last_error=True)
            get_current = kernel32.GetCurrentProcess
            get_current.restype = wt.HANDLE
            query = kernel32.GetProcessTimes
            query.restype = wt.BOOL
            query.argtypes = [wt.HANDLE, *[ct.POINTER(wt.FILETIME)] * 4]
            creation, exit_, kernel, user = (wt.FILETIME() for _ in range(4))
            if not query(get_current(), ct.byref(creation), ct.byref(exit_), ct.byref(kernel), ct.byref(user)):
                raise ct.WinError(ct.get_last_error())
            cls._creation_time = (creation.dwHighDateTime << 32) | creation.dwLowDateTime
        return cls._creation_time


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
        self.end_tool_call()
        self.approvals.cancel_execution(self.context.execution_id)
        self.context.finish()
        tasks = list(self.pending.values())
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self.pending.clear()
