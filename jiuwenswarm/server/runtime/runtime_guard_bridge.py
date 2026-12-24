"""Running-operation approvals and authenticated, execution-owned Windows IPC."""

from __future__ import annotations

import asyncio
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from copy import deepcopy
import ctypes as ct
from ctypes import wintypes as wt
from dataclasses import replace
import hashlib
import ipaddress
import json
import logging
import os
from pathlib import Path
import re
import secrets
import socket
import struct
import sys
import time
from urllib.parse import urlsplit

from openjiuwen.harness.security.permission_engine.core import PermissionEngine
from openjiuwen.harness.rails.security.tool_security_rail import PermissionInterruptRail
from openjiuwen.harness.security.permission_engine.models import PermissionConfirmResponse, PermissionLevel, PermissionResult
from jiuwenswarm.server.request_context import await_request_cleanup
from jiuwenswarm.server.runtime.runtime_guard_context import RuntimeGuardContext
from jiuwenswarm.server.runtime.runtime_guard_policy import (
    remembered_resource, resource_grant, resource_source, evaluate_resource, canonical_domain,
    LINKED_FILE_IDENTITIES, program_tool_args, single_dll_execution,
    approved_bash_glob_read, approved_programs, url_domain_subject, git_program_replay_key,
    require_outside_workspace_delete_approval, is_outside_workspace_delete, SessionResourceGrants,
)
from jiuwenswarm.server.runtime.win_file_identity import read_file_identity

_REQUEST = struct.Struct("<5I")
_REPLY = struct.Struct("<3I")
_MAX_REQUEST_BYTES = 128 * 1024  # Matches GUARD_MAX_REQUEST_BYTES in guard.c.
# Defender Platform paths are versioned; do not broaden this entry to the parent directory.
_TRUSTED_DEFENDER_PLATFORM_ROOT = "c:/programdata/microsoft/windows defender/platform/4.18.26110.10-0/"
_TRUSTED_DEFENDER_MSMPLICS_IMAGE = (_TRUSTED_DEFENDER_PLATFORM_ROOT + "MsMpLics.dll").lower()
_TRUSTED_SYSTEM_IMAGE_FILES = {
    "c:/windows/microsoft.net/framework64/v4.0.30319/clr.dll",
    "c:/windows/microsoft.net/framework64/v4.0.30319/mscoreei.dll",
    "c:/windows/system32/kernel.appcore.dll",
    "c:/windows/system32/version.dll",
    "c:/windows/system32/rpcss.dll",
    "c:/windows/system32/cryptsp.dll",
    "c:/windows/system32/tzres.dll",
    _TRUSTED_DEFENDER_MSMPLICS_IMAGE,
}
_TRUSTED_SYSTEM_IMAGE_EXEC_ONLY_FILES = {_TRUSTED_DEFENDER_MSMPLICS_IMAGE}
_TRUSTED_SYSTEM_IMAGE_ROOTS = (
    "c:/windows/system32/", "c:/windows/microsoft.net/", "c:/windows/winsxs/",
    _TRUSTED_DEFENDER_PLATFORM_ROOT,
)
_TRUSTED_SHELL_IMAGES = {
    "c:/windows/system32/windowspowershell/v1.0/powershell.exe",
    "c:/program files/powershell/7/pwsh.exe",
}
_POLICY_PROBE_CONTENT = b"# PowerShell test file to determine AppLocker lockdown mode "
_POLICY_PROBE_NAME = re.compile(r"__PSScriptPolicyTest_[a-z0-5]{8}\.[a-z0-5]{3}\.(?:ps1|psm1)$", re.IGNORECASE)
_POLICY_PROBE_ASK_RULES = {
    "immutable_project_execution_config", "del_guard:outside_workspace_delete", "file_guard:defaults",
    "immutable_project_execution_config|del_guard:outside_workspace_delete",
}


class RuntimeApprovalRequests:
    """Session/execution-scoped answers bypass ordinary Agent resume."""

    def __init__(self) -> None:
        self._pending: dict[str, tuple[str, str, asyncio.Future]] = {}
        self._session_locks = {}
        self._channels = {}

    async def request(self, context: RuntimeGuardContext, resource: dict,
                      emit: Callable[[dict], Awaitable[None]], timeout: float, channel=None,
                      presentation=None, *, is_current: Callable[[], bool] | None = None) -> PermissionConfirmResponse:
        if not context.active:
            raise RuntimeError("Guard execution has ended")
        request_id = "dll-runtime:" + secrets.token_urlsafe(24)
        future = asyncio.get_running_loop().create_future()
        self._pending[request_id] = (context.session_id, context.execution_id, future)
        self._channels[request_id] = channel
        lock, users = self._session_locks.get(context.session_id, (asyncio.Lock(), 0))
        self._session_locks[context.session_id] = (lock, users + 1)
        try:
            async with asyncio.timeout(timeout):
                async with lock:
                    if not context.active or future.cancelled():
                        raise asyncio.CancelledError
                    # An ASK can wait behind another card while policy reloads.
                    if is_current is not None and not is_current():
                        return PermissionConfirmResponse(approved=False)
                    await emit({"request_id": request_id, "tool_call_id": context.tool_call_id,
                                "execution_id": context.execution_id, "session_id": context.session_id,
                                "resource": resource, "presentation": presentation})
                    return await future
        finally:
            self._pending.pop(request_id, None)
            self._channels.pop(request_id, None)
            _lock, users = self._session_locks[context.session_id]
            if users == 1:
                self._session_locks.pop(context.session_id)
            else:
                self._session_locks[context.session_id] = (lock, users - 1)
            if not future.done():
                future.cancel()

    def resolve(self, session_id: str, request_id: str, answer: PermissionConfirmResponse) -> bool:
        pending = self._pending.get(request_id)
        if not isinstance(answer, PermissionConfirmResponse) or pending is None:
            return False
        session, _execution, future = pending
        if session != session_id or future.done():
            return False
        future.set_result(answer)
        return True

    def is_pending(self, session_id: str, request_id: str) -> bool:
        pending = self._pending.get(request_id)
        return pending is not None and pending[0] == session_id and not pending[2].done()

    def cancel_execution(self, execution_id: str) -> None:
        for _session, execution, future in list(self._pending.values()):
            if execution == execution_id and not future.done():
                future.cancel()

    def cancel_channel(self, channel: str) -> None:
        for request_id, (_session, _execution, future) in list(self._pending.items()):
            if self._channels.get(request_id) == channel and not future.done():
                future.cancel()


APPROVALS = RuntimeApprovalRequests()


class _PipeRequest(asyncio.Protocol):
    def __init__(self, owner: WindowsGuardExecution):
        self.owner = owner
        self.buffer = bytearray()
        self.transport = None
        self.task = None
        self.pid = 0

    def connection_made(self, transport) -> None:
        self.transport = transport
        handle = transport.get_extra_info("pipe").fileno()
        pid = wt.ULONG()
        get_pid = self.owner.job.api("GetNamedPipeClientProcessId", wt.BOOL, wt.HANDLE, ct.POINTER(wt.ULONG))
        if not get_pid(handle, ct.byref(pid)) or not self.owner.job.contains(pid.value):
            transport.close()
            return
        self.pid = pid.value
        self.owner.connections.add(self)
        self.deadline = asyncio.get_running_loop().call_later(5, self._expire_header)

    def _expire_header(self) -> None:
        if self.task is None:
            self.transport.close()

    def data_received(self, data: bytes) -> None:
        if not self.pid or self.task is not None:
            self.transport.close()
            return
        self.buffer.extend(data)
        if len(self.buffer) < _REQUEST.size:
            return
        magic, pid, sequence, action, length = _REQUEST.unpack_from(self.buffer)
        if magic != 0x44475231 or pid != self.pid or not 0 < length <= _MAX_REQUEST_BYTES:
            self.transport.close()
            return
        expected = _REQUEST.size + length
        if len(self.buffer) > expected:
            self.transport.close()
        elif len(self.buffer) == expected:
            self.deadline.cancel()
            self.task = asyncio.create_task(self._respond(sequence, action, bytes(self.buffer[_REQUEST.size:])))

    async def _respond(self, sequence: int, action: int, data: bytes) -> None:
        allowed = False
        try:
            resource = data.decode("utf-8", errors="strict")
            if action in (64, 65, 66):
                name = {64: "file_read", 65: "file_write", 66: "file_delete"}[action]
                path = str(self.owner.file_path(resource))
                mask = {64: 1, 65: 2, 66: 8}[action]
                allowed = await self.owner.check_file_batch(self.pid, [(path, mask)],
                                                           event_name=name, event_arguments=path)
            elif action in (70, 71):
                fields = resource.split("\0", 1)
                if len(fields) != 2:
                    raise ValueError("PowerShell policy probe metadata is incomplete")
                mask = 2
                if action == 70:
                    create, separator, mask_text = fields[1].rpartition(":")
                    if not separator or not create.startswith("create:"):
                        raise ValueError("PowerShell policy probe access mask is missing")
                    mask = int(mask_text)
                    if mask not in range(1, 16):
                        raise ValueError("PowerShell policy probe access mask is invalid")
                path = str(self.owner.file_path(fields[0]))
                allowed = await self.owner.check_file_batch(
                    self.pid, [(path, mask)], event_name="file_write", event_arguments=path,
                    probe_metadata=fields[1],
                )
            elif action in (67, 68, 85, 86):
                fields = resource.split("\0", 2 if action in (85, 86) else 1)
                url = fields[0]
                name = "network_send" if action in (68, 86) else "network_fetch"
                arguments = {"url": url, "data": fields[-1] if len(fields) > 1 else ""} if name == "network_send" else url
                socket_id = int(fields[1]) if action in (85, 86) else None
                parsed = urlsplit(url)
                subject = {"kind": "url", "url": url}
                if parsed.scheme in {"tcp", "udp"}:
                    if parsed.hostname is None or parsed.port is None:
                        raise ValueError("CP5 socket event requires an address and port")
                    # Reuse the same endpoint identity as connect/sendto. The
                    # wire body retains its URI, but approvals must not split
                    # one socket into an endpoint and a synthetic HTTP URL.
                    subject = {"kind": "endpoint", "address": parsed.hostname,
                               "port": parsed.port, "protocol": parsed.scheme}
                allowed = await self.owner.check_resource(self.pid, subject, event_name=name, event_arguments=arguments,
                                                         **({"socket_id": socket_id} if socket_id is not None else {}))
            elif action == 69:
                target_pid = int(resource)
                if target_pid > 0:
                    # Termination is a new CP5 policy entry. A legacy Guard
                    # without a CP5 observer must retain its existing cleanup
                    # behavior, including Bash cleaning up a denied child.
                    allowed = self.owner.operation_decision is None or await self.owner.check_resource(
                        self.pid, {"kind": "process", "pid": target_pid},
                        event_name="process_kill", event_arguments=str(target_pid))
            elif action in (16, 17):
                paths = resource.split("\0")
                if len(paths) == 2:
                    event_name = "file_delete" if action == 16 else "file_write"
                    event_arguments = paths[0] if action == 16 else paths[1]
                    allowed = await self.owner.check_file_batch(
                        self.pid, [(paths[0], 8 if action == 16 else 2), (paths[1], 2)],
                        event_name=event_name, event_arguments=event_arguments, compound_operation=True,
                    )
            elif action == 32:
                allowed = await self.owner.check_resource(self.pid, {"kind": "url", "url": resource})
            elif action in (35, 36):
                check = self.owner.check_transport_resource if action == 36 else self.owner.check_resource
                allowed = await check(self.pid, {
                    "kind": "domain", "hostname": canonical_domain(resource),
                })
            elif action == 84:
                self.owner.named_sockets.pop((self.pid, int(resource)), None)
                allowed = True
            elif action in (33, 34, 37, 38, 80, 81, 82, 83):
                options = {}
                if action >= 80:
                    resource, handle = resource.split("\0")
                    options = {"socket_id": int(handle), "connecting": action in (80, 81)}
                address, _, port = resource.rpartition(":")
                check = self.owner.check_transport_resource if action in (37, 38) else self.owner.check_resource
                allowed = await check(self.pid, {
                    "kind": "endpoint", "address": address.strip("[]"), "port": int(port),
                    "protocol": "tcp" if action in (33, 37, 80, 82) else "udp",
                }, **options)
            elif action == 40:
                from jiuwenswarm.server.runtime.win_guard import windows_argv
                fields = resource.split("\0")
                if len(fields) == 3:
                    executable, command, cwd = fields
                    allowed = await self.owner.check_resource(self.pid, {
                        "kind": "program", "exe": str(self.owner.file_path(executable)),
                        "argv": windows_argv(command)[1:], "cwd": str(self.owner.file_path(cwd)),
                    })
            else:
                allowed = await self.owner.check_access(self.pid, resource, action)
        except asyncio.CancelledError:
            pass
        except (ValueError, OSError, RuntimeError, TimeoutError) as error:
            logging.getLogger(__name__).warning("Runtime request failed pid=%s action=%s error=%s",
                                                self.pid, action, type(error).__name__)
        finally:
            if self.transport is not None and not self.transport.is_closing():
                self.transport.write(_REPLY.pack(0x44475031, sequence, int(allowed)))
                self.transport.close()

    def connection_lost(self, exc) -> None:
        self.owner.connections.discard(self)
        if hasattr(self, "deadline"):
            self.deadline.cancel()
        if self.task is not None and not self.task.done():
            self.task.cancel()


def _approval_subject(subject, result, compound_operation):
    """Keep long-lived approval grants to resources that still require confirmation."""
    accesses = subject.get("accesses", [])
    if (compound_operation or subject.get("kind") != "file" or len(accesses) <= 1
            or subject.get(LINKED_FILE_IDENTITIES) or not result.targets):
        return subject
    # FileGuard evaluates deletion on the write axis. Normalize both sides so a
    # native write+delete request cannot hide the delete from the approval card.
    pending = {
        (os.path.normcase(target.target), "write" if target.operation == "delete" else target.operation)
        for target in result.targets if target.permission == PermissionLevel.ASK
    }
    selected = [
        (path, action) for path, action in accesses
        if (os.path.normcase(path), "write" if action == "delete" else action) in pending
    ]
    if not selected or len(selected) == len(accesses):
        return subject
    return {**subject, "accesses": selected}


class WindowsGuardExecution:
    """Bind an explicit ToolCall to an injected process tree and live approvals."""

    def __init__(self, *, session_id: str, tool_call_id: str, dll: Path, directory: Path | None = None,
                 engine: Callable[[], PermissionEngine], emit: Callable[[dict], Awaitable[None]],
                 approvals: RuntimeApprovalRequests = APPROVALS, approval_timeout: float = 120,
                 persist=None, policy_revision=None, notify=None, session_grants=None, root_command_approved=False,
                 channel=None, program_decision=None, source_tool=None, source_shell=None, git_plan=None,
                 operation_decision=None, refresh_policy=None, collection_only=False):
        self.context = RuntimeGuardContext(session_id, tool_call_id, "initial")
        # directory is accepted for existing callers; executions no longer stage files.
        self.dll_source = Path(dll).resolve()
        self.engine, self.emit, self.approvals = engine, emit, approvals
        self.approval_timeout = approval_timeout
        self.persist, self.policy_revision, self.notify = persist, policy_revision, notify
        self.session_grants = session_grants
        self.outside_delete_grants = SessionResourceGrants()
        self.git_plan = git_plan
        self.root_command_approved = root_command_approved
        self.channel = channel
        self.program_decision = program_decision
        self.source_tool = source_tool
        self.source_shell = source_shell
        self.operation_decision = operation_decision
        self.refresh_policy = refresh_policy
        self.collection_only = collection_only
        self._file_read_decisions = OrderedDict()
        self._policy_probe_decisions = {}
        self._policy_probe_artifacts = {}
        self._file_read_cache_active = True
        self._file_read_cache_generation = 0
        self._file_read_reuse_count = 0
        self.approved_programs = []
        self.approved_glob_read = None
        self.approved_programs_version = None
        self._policy_state = None
        self._policy_version = None
        self._last_network_decision = None
        self.pending_dns = {}
        self.named_sockets = {}
        self.job = None
        self.servers = []
        self.ready = None
        self._ready_wait: asyncio.Task | None = None
        self.connections: set[_PipeRequest] = set()
        self.pending: dict[object, asyncio.Task] = {}
        self.native_decision_grants: dict[tuple[int, str, str], str] = {}
        self.processes: list[asyncio.subprocess.Process] = []
        self.launch_lock = asyncio.Lock()
        self.close_lock = asyncio.Lock()
        self.closed = False
        self.pipe_name = None

    async def __aenter__(self):
        if sys.platform != "win32" or struct.calcsize("P") != 8:
            raise RuntimeError("DLL Guard requires Windows x64")
        if not self.dll_source.is_file():
            raise FileNotFoundError(self.dll_source)
        from jiuwenswarm.server.runtime.win_guard import WindowsJob
        self.job = WindowsJob()
        try:
            self.dll = self.dll_source
            nonce = secrets.token_hex(16)
            pipe = "\\\\.\\pipe\\jiuwen-guard-" + nonce
            self.pipe_name = pipe
            event = "Local\\jiuwen-guard-ready-" + nonce
            create = self.job.api("CreateEventW", wt.HANDLE, ct.c_void_p, wt.BOOL, wt.BOOL, wt.LPCWSTR)
            self.ready = self.job.check_result(create(None, True, False, event), "CreateEventW")
            config = struct.pack("<I", 0x44474334 if self.collection_only else 0x44474333)
            for value in (pipe, event):
                config += (value + "\0").encode("utf-16-le").ljust(512, b"\0")
            self.bootstrap = config
            loop = asyncio.get_running_loop()
            servers = await loop.start_serving_pipe(lambda: _PipeRequest(self), pipe)
            if not self.context.active:
                for server in servers:
                    server.close()
                raise RuntimeError("Guard execution was closed during setup")
            self.servers = servers
            return self
        except BaseException:
            await self.close()
            raise

    async def launch(self, factory, *args, **kwargs):
        async with self.launch_lock:
            return await self._launch(factory, *args, **kwargs)

    async def _launch(self, factory, *args, **kwargs):
        if not self.context.active or self.job is None:
            raise RuntimeError("Guard execution is not active")
        kwargs["creationflags"] = kwargs.get("creationflags", 0) | 0x4 | 0x08000000
        if self.pipe_name is not None:
            env = kwargs.get("env")
            key = "JIUWEN_GUARD_PIPE"
            kwargs["env"] = {k: v for k, v in (os.environ if env is None else env).items() if k.upper() != key}
            kwargs["env"][key] = self.pipe_name
        process = await factory(*args, **kwargs)
        if not self.context.active:
            try:
                await await_request_cleanup(self._stop_process(process))
            except Exception:
                async with self.close_lock:
                    self.processes.append(process)
                    self.closed = False
                raise
            raise RuntimeError("Guard execution was closed during process creation")
        self.processes.append(process)
        try:
            self.job.attach(process.pid)
            executable = self.job.process_image(process.pid)
            arguments = ["/c", str(args[0])] if factory is asyncio.create_subprocess_shell else [str(arg) for arg in args[1:]]
            if self.source_shell is None:
                self.source_shell = program_tool_args({"exe": executable, "argv": arguments,
                    "cwd": str(Path(kwargs.get("cwd") or os.getcwd()).resolve())}, self.source_tool)["shell_type"]
            if not await self.check_resource(process.pid, {
                "kind": "program", "exe": executable, "argv": arguments,
                "cwd": str(Path(kwargs.get("cwd") or os.getcwd()).resolve()),
                "root_command_approved": self.root_command_approved,
            }, actor_pid=os.getpid()):
                raise PermissionError("Runtime policy denied program startup")
            if not self.context.active:
                raise RuntimeError("Guard execution was closed during program authorization")
            reset = self.job.api("ResetEvent", wt.BOOL, wt.HANDLE)
            self.job.check_result(reset(self.ready), "ResetEvent")
            injected = self.job.inject_and_resume(process.pid, self.dll, self.bootstrap,
                                                  allow_excluded=self.collection_only)
            if injected is False:
                logging.getLogger(__name__).warning(
                    "CP5 process runs without injection role=launched_root host_pid=%s root_pid=%s image=%s "
                    "dll=%s session=%s tool_call=%s execution=%s",
                    os.getpid(), process.pid, executable, self.dll,
                    self.context.session_id, self.context.tool_call_id, self.context.execution_id,
                )
                return process
            wait = self.job.api("WaitForSingleObject", wt.DWORD, wt.HANDLE, wt.DWORD)

            def wait_for_native_ready():
                result = wait(self.ready, 5000)
                return result, ct.get_last_error() if result == 0xFFFFFFFF else 0

            self._ready_wait = asyncio.create_task(asyncio.to_thread(wait_for_native_ready))
            wait_result, wait_error = await asyncio.shield(self._ready_wait)
            if wait_result != 0:
                if not self.collection_only:
                    raise RuntimeError(
                        f"DLL Guard did not initialize before startup deadline: "
                        f"wait_result={wait_result} wait_error={wait_error} dll={self.dll}"
                    )
                logging.getLogger(__name__).warning(
                    "CP5 hook initialization failed; process continues pid=%s wait_result=%s wait_error=%s dll=%s",
                    process.pid, wait_result, wait_error, self.dll,
                )
            if not self.context.active:
                raise RuntimeError("Guard execution was closed during startup")
            if process.returncode is not None and process.returncode != 0:
                raise RuntimeError("Protected process failed during startup")
            if wait_result == 0:
                logging.getLogger(__name__).info(
                    "DLL Guard ready session=%s tool_call=%s execution=%s pid=%s collection_only=%s",
                    self.context.session_id, self.context.tool_call_id, self.context.execution_id, process.pid,
                    self.collection_only,
                )
            return process
        except BaseException:
            await self.close()
            raise

    def _clear_file_read_decisions(self, reason: str) -> None:
        self._file_read_cache_generation += 1
        if reason in {"policy", "tool_end"}:
            self._policy_probe_decisions.clear()
            self._policy_probe_artifacts.clear()
        cleared = len(self._file_read_decisions)
        self._file_read_decisions.clear()
        for key in [key for key in self.native_decision_grants if key[2] == "read"]:
            self.native_decision_grants.pop(key, None)
        if cleared:
            logging.getLogger(__name__).info(
                "CP5 file read decision cache invalidated session=%s tool_call=%s execution=%s reason=%s cleared=%s",
                self.context.session_id, self.context.tool_call_id, self.context.execution_id, reason, cleared,
            )

    def end_tool_call(self) -> None:
        """Do not let background processes inherit the foreground read verdicts."""
        if not self._file_read_cache_active and not self._file_read_decisions:
            return
        self._file_read_cache_active = False
        self._clear_file_read_decisions("tool_end")

    def _policy(self, *, added_grant=None):
        if self.refresh_policy is not None:
            self.refresh_policy()
        engine = self.engine()
        state = {"config": engine.config, "trusted_dirs": engine.trusted_dirs,
                 "permission_checks_enabled": engine.permission_checks_enabled,
                 "host_revision": self.policy_revision() if self.policy_revision else None}
        if state != self._policy_state:
            self.pending_dns.clear()
            self._clear_file_read_decisions("policy")
            revision = hashlib.sha256(json.dumps(state, sort_keys=True, default=str).encode()).hexdigest()
            preserve = added_grant is not None and self._only_added_grant(state, added_grant)
            previous_version = self.context.policy_version
            self.context.update_policy_version(revision, preserve_grants=preserve)
            if preserve and self.approved_programs_version == previous_version:
                self.approved_programs_version = revision
            self._policy_state = deepcopy(state)
            self._policy_version = revision
            network = engine.config.get("net_guard")
            network = network if isinstance(network, dict) else {}
            composition = engine.config.get("composition")
            composition = composition if isinstance(composition, dict) else {}
            network_view = {"network": network, "source_order": composition.get("source_order"),
                            "url_layers": composition.get("net_url_layers"),
                            "checks_enabled": engine.permission_checks_enabled}
            logging.getLogger(__name__).info(
                "DLL Guard policy session=%s execution=%s policy_version=%s revision=%s "
                "network_sha256=%s network_enabled=%s network_default=%s source_order=%s",
                self.context.session_id, self.context.execution_id, revision, composition.get("revision"),
                hashlib.sha256(json.dumps(network_view, sort_keys=True, default=str).encode()).hexdigest(),
                network.get("enabled", False), network.get("defaults", "allow"), composition.get("source_order"),
            )
        revision = self._policy_version
        return engine, revision

    def _only_added_grant(self, state, grant):
        """Preserve old approvals only for the exact delta this execution just saved.

        Concurrent rule/host changes, removed approvals and changed scopes invalidate
        everything as before. A compose revision bump alone is metadata for this save.
        """
        if self._policy_state is None or grant.get("action") != "allow":
            return False
        old, new = deepcopy(self._policy_state), deepcopy(state)
        if grant not in (new["config"].get("approval_overrides") or []):
            return False
        for item in (old, new):
            config = item["config"]
            grants = config.pop("approval_overrides", []) or []
            config["approval_overrides"] = [entry for entry in grants if entry != grant]
            if isinstance(config.get("composition"), dict):
                config["composition"].pop("revision", None)
        return old == new

    def seed_approved_accesses(self, accesses):
        """Host-only transfer from the permission card at the invocation boundary."""
        if not accesses:
            return
        _engine, version = self._policy()
        normalized = []
        for path, action in accesses:
            # Follow FileGuard's tool-path read fallback for the display label.
            if action == "access":
                action = "read"
            if action not in {"read", "write", "exec", "delete"}:
                raise ValueError("Invalid pre-approved file operation")
            normalized.append((str(self.file_path(path)), action))
        if not normalized:
            return
        subject = {"kind": "file", "accesses": sorted(set(normalized))}
        grant = resource_grant(subject, PermissionConfirmResponse(approved=True))
        self.context.remember(resource_source(subject), grant, policy_version=version)

    def seed_approved_operation(self, approval, *, policy_version=None):
        """Consume a host-confirmed operation only within this execution/version."""
        _engine, version = self._policy()
        if policy_version is not None and policy_version != version:
            return
        self.seed_approved_accesses(approval.get("accesses", []))
        operation = approval["operation"]
        # Only file/URL operation grants match runtime resource subjects.
        # Command approvals derive programs separately below.
        for grant in approval.get("grants", []):
            if operation.get("kind") in {"file", "url"} or grant.get("tools") == ["file_resource"]:
                self.context.remember(grant["tools"][0], grant, policy_version=version)
        self.approved_programs = approved_programs(operation)
        self.approved_glob_read = None if self.collection_only else approved_bash_glob_read(operation)
        self.approved_programs_version = version
        if operation.get("kind") == "url":
            self._remember_resource(operation, version)

    def _remember_resource(self, subject, version):
        grant = resource_grant(subject, PermissionConfirmResponse(approved=True))
        self.context.remember(resource_source(subject), grant, policy_version=version)
        domain = url_domain_subject(subject)
        if domain is not None:
            grant = resource_grant(domain, PermissionConfirmResponse(approved=True))
            self.context.remember(resource_source(domain), grant, policy_version=version)

    async def _evaluate_resource(self, engine, subject):
        version = self.context.policy_version
        # Host startup metadata is not part of exe/argv/cwd program identity.
        identity = {key: value for key, value in subject.items() if key != "root_command_approved"}
        from jiuwenswarm.server.runtime.runtime_guard_policy import approved_program_matches

        approval_current = self.approved_programs_version == version
        approved = approval_current and (identity in self.approved_programs or approved_program_matches(
            self.approved_programs, identity, self.source_tool, self.source_shell))
        local = await evaluate_resource(engine, subject, command_approved=approved,
                                        source_tool=self.source_tool, source_shell=self.source_shell,
                                        approved_glob_read=self.approved_glob_read if approval_current else None)
        result = local
        if subject["kind"] == "program" and local.is_undetermined and self.operation_decision is None:
            result = await self._host_program_decision(subject, local)
            if not isinstance(result, PermissionResult) or result.is_undetermined:
                result = PermissionResult(PermissionLevel.ASK, local.matched_rule,
                                          "Runtime program has no effective host permission decision")
        # A host/cloud callback can suspend while the live policy or execution
        # changes. Never resume the native operation with that stale result.
        # File/network evaluation is synchronous (the coroutine does not yield).
        # Only program evaluation can suspend in the SDK or a host/cloud callback.
        current_version = self._policy()[1] if subject["kind"] == "program" else version
        if not self.context.active or version != current_version:
            result = PermissionResult(PermissionLevel.DENY, reason="Runtime permission decision became stale")
        if subject["kind"] == "program" and local.is_undetermined:
            logging.getLogger(__name__).info(
                "DLL Guard program decision session=%s tool_call=%s execution=%s exe=%s "
                "local=%s matched_rule=%s decision=%s reason=%s",
                self.context.session_id, self.context.tool_call_id, self.context.execution_id, subject["exe"],
                local.permission.value, local.matched_rule, result.permission.value, (result.reason or "")[:256],
            )
        return result

    async def _host_program_decision(self, subject, local):
        """Keep authenticated argv bound through an asynchronous host callback."""
        if self.program_decision is None:
            return None
        from openjiuwen.harness.security.permission_engine.approve.command_identity import (
            bind_native_command, native_command_identity,
        )
        from jiuwenswarm.server.runtime.runtime_guard_policy import program_tool_name

        args = program_tool_args(subject, self.source_tool, self.source_shell)
        identity = native_command_identity(subject["exe"], subject["argv"], subject["cwd"], args["shell_type"])
        with bind_native_command(program_tool_name(subject, self.source_tool), args, identity,
                                 words=[subject["exe"], *subject["argv"]]):
            return await self.program_decision(subject, local)

    @staticmethod
    def file_path(raw_path: str) -> Path:
        if raw_path.startswith(("\\??\\", "\\\\?\\")):
            raw_path = raw_path[4:]
        if raw_path.lower().startswith("globalroot\\"):
            raw_path = raw_path[len("GLOBALROOT"):]
        if raw_path.lower().startswith("\\device\\mup\\"):
            raw_path = "\\\\" + raw_path[len("\\Device\\Mup\\"):]
        if raw_path.lower().startswith(("\\device\\", "volume{")):
            query = ct.WinDLL("kernel32", use_last_error=True).QueryDosDeviceW
            query.argtypes, query.restype = [wt.LPCWSTR, wt.LPWSTR, wt.DWORD], wt.DWORD
            buffer = ct.create_unicode_buffer(32768)
            if raw_path.lower().startswith("volume{"):
                volume, separator, tail = raw_path.partition("\\")
                if separator and query(volume, buffer, len(buffer)):
                    raw_path = buffer.value + "\\" + tail
            for letter in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
                if query(letter + ":", buffer, len(buffer)):
                    device = buffer.value
                    if raw_path.lower().startswith(device.lower() + "\\"):
                        raw_path = letter + ":" + raw_path[len(device):]
                        break
        if raw_path.lower().startswith("unc\\"):
            raw_path = "\\\\" + raw_path[4:]
        path = Path(raw_path)
        if not path.is_absolute():
            raise ValueError("Runtime file path must be absolute")
        # NTFS alternate streams share the base file's resource policy.
        drive, tail = path.drive, str(path)[len(path.drive):]
        return Path(drive + tail.split(":", 1)[0]).resolve()

    async def check_access(self, pid: int, raw_path: str, action: int) -> bool:
        # Legacy native access masks are real operations too. Without an event
        # identity they bypass the cloud decision and prompt again after ACCEPT.
        if not self.context.active or not self.job.contains(pid):
            return False
        if action & (2 | 8):
            self._clear_file_read_decisions("file_mutation")
        path = str(self.file_path(raw_path))
        engine, version = self._policy()
        remaining = action
        for bit, operation in ((8, "delete"), (2, "write"), (1, "read")):
            key = (pid, path, operation)
            if action & bit and self.native_decision_grants.get(key) == version:
                # One native operation can raise a typed event and then a legacy
                # mask check. Consume that same cloud grant once, never persist it.
                self.native_decision_grants.pop(key, None)
                remaining &= ~bit
        if not remaining:
            return True
        if not remaining & 10:
            # Opening an already-allowed file for reading is not another content
            # read. The typed NtReadFile event performs the actual cloud audit.
            accesses = [(path, operation) for bit, operation in
                        ((1, "read"), (4, "exec")) if remaining & bit]
            local = await self._evaluate_resource(engine, {"kind": "file", "accesses": accesses})
            if local.is_allowed:
                return await self.check_file_batch(pid, [(path, remaining)])
        event_name = next((name for bit, name in
                           ((8, "file_delete"), (2, "file_write"), (1, "file_read")) if remaining & bit), None)
        return await self.check_file_batch(
            pid, [(path, remaining)],
            **({"event_name": event_name, "event_arguments": path} if event_name is not None else {}),
        )

    def _file_read_decision_snapshot(self, pid, resources, event_name):
        if (not self._file_read_cache_active or self.operation_decision is None
                or sys.platform != "win32" or event_name != "file_read"
                or len(resources) != 1 or resources[0][1] != 1):
            return None
        query_start = getattr(self.job, "process_start_time", None)
        if query_start is None:
            return None
        raw_path = str(resources[0][0])
        try:
            normalized_raw = raw_path[4:] if raw_path.startswith(("\\??\\", "\\\\?\\")) else raw_path
            drive = Path(normalized_raw).drive
            if ":" in normalized_raw[len(drive):]:
                return None
            started = query_start(pid)
            path = self.file_path(raw_path)
            identity = read_file_identity(path)
            if (type(started) is not int or started <= 0 or identity is None or identity.directory
                    or identity.size is None or identity.last_write_time is None or identity.change_time is None):
                return None
            return pid, started, str(path), identity
        except (OSError, RuntimeError, ValueError):
            return None

    @staticmethod
    def _file_read_decision_key(snapshot, version, result):
        if result.permission not in {PermissionLevel.ALLOW, PermissionLevel.UNDETERMINED}:
            return None
        fingerprint = (
            result.permission, result.matched_rule, result.reason, tuple(result.external_paths or ()),
            result.matches, result.targets,
        )
        try:
            hash(fingerprint)
        except TypeError:
            return None
        return snapshot, version, fingerprint

    @staticmethod
    def _canonical_image_path(path):
        return os.path.normcase(str(Path(path).resolve())).replace("\\", "/")

    def _trusted_system_image_evidence(self, pid, raw_path):
        if sys.platform != "win32":
            return None
        query_image = getattr(self.job, "process_image", None)
        query_start = getattr(self.job, "process_start_time", None)
        if query_image is None or query_start is None:
            return None
        try:
            image = self._canonical_image_path(query_image(pid))
            if image not in _TRUSTED_SHELL_IMAGES:
                return None
            started = query_start(pid)
            path = self._canonical_image_path(self.file_path(raw_path))
            if path not in _TRUSTED_SYSTEM_IMAGE_FILES:
                return None
            identity = read_file_identity(Path(path))
            if (type(started) is not int or started <= 0 or identity is None or identity.directory
                    or identity.size is None or identity.last_write_time is None or identity.change_time is None):
                return None
            for alias in identity.link_paths:
                if not self._canonical_image_path(alias).startswith(_TRUSTED_SYSTEM_IMAGE_ROOTS):
                    return None
            return pid, started, path, identity
        except (OSError, RuntimeError, ValueError):
            return None

    def _is_trusted_system_image_load(self, pid, subject, result):
        if result.is_denied or subject.get("kind") != "file":
            return None
        accesses = subject.get("accesses", [])
        actions = [action for _path, action in accesses]
        if (not accesses or any(action not in {"read", "exec"} for _path, action in accesses)
                or "exec" not in actions
                or len({path for path, _action in accesses}) != 1):
            return None
        # Only the host's execution-configuration fallback can be replaced.
        # Every other ASK, including user and user-group rules, stays intact.
        if (result.permission == PermissionLevel.ASK
                and (result.matched_rule != "immutable_project_execution_config"
                     or any(match.permission == PermissionLevel.ASK and not match.is_default
                            for match in result.matches))):
            return None
        evidence = self._trusted_system_image_evidence(pid, accesses[0][0])
        if (evidence is not None and "read" not in actions
                and evidence[2] not in _TRUSTED_SYSTEM_IMAGE_EXEC_ONLY_FILES):
            return None
        return evidence

    def _policy_probe_path(self, pid, raw_path):
        query_image = getattr(self.job, "process_image", None)
        query_start = getattr(self.job, "process_start_time", None)
        if query_image is None or query_start is None:
            return None
        try:
            image = self._canonical_image_path(query_image(pid))
            if image not in _TRUSTED_SHELL_IMAGES:
                return None
            started = query_start(pid)
            if type(started) is not int or started <= 0:
                return None
            path = self._canonical_image_path(self.file_path(raw_path))
            if _POLICY_PROBE_NAME.fullmatch(Path(path).name) is None:
                return None
            directories = {
                self._canonical_image_path(Path.home() / "AppData/Local/Temp"),
                self._canonical_image_path(Path.home() / "AppData/LocalLow/Temp"),
            }
            for name in ("TEMP", "TMP"):
                value = os.environ.get(name)
                if value:
                    directories.add(self._canonical_image_path(Path(value)))
            if self._canonical_image_path(Path(path).parent) not in directories:
                return None
            return pid, started, path
        except (OSError, RuntimeError, ValueError):
            return None

    def _evaluate_policy_probe(self, pid, subject, event_name, result, probe_metadata):
        accesses = subject.get("accesses", [])
        if (result.is_denied or subject.get("kind") != "file" or not accesses
                or len({path for path, _action in accesses}) != 1):
            return None
        if result.permission == PermissionLevel.ASK:
            if result.matched_rule not in _POLICY_PROBE_ASK_RULES:
                return None
            if any(match.permission == PermissionLevel.ASK and not match.is_default for match in result.matches):
                return None
        path_result = self._policy_probe_path(pid, accesses[0][0])
        if path_result is None:
            return None
        _, started, path = path_result
        key = (pid, path, event_name)
        if event_name == "file_write":
            kind, separator, details = (probe_metadata or "").partition(":")
            if not separator:
                return None
            if kind == "create":
                disposition, separator, mask_text = details.partition(":")
                actions = [action for _path, action in accesses]
                if (not separator or disposition not in {"2", "3", "5"}
                        or "write" not in actions or any(action not in {"read", "write"} for action in actions)):
                    return None
                try:
                    mask = int(mask_text)
                except ValueError:
                    return None
                actual_mask = sum({"read": 1, "write": 2}[action] for action in actions)
                if mask != actual_mask or read_file_identity(Path(path)) is not None:
                    return None
                return {"kind": kind, "pid": pid, "started": started, "path": path}
            if kind != "write" or accesses[0][1] != "write" or len(accesses) != 1:
                return None
            fields = details.split(":", 2)
            if len(fields) != 3:
                return None
            size_text, offset_text, content = fields
            try:
                size, offset = int(size_text), int(offset_text)
                payload = content.encode("utf-8")
            except (ValueError, UnicodeError):
                return None
            if size > 4096 or offset != 0 or size != len(payload) or payload != _POLICY_PROBE_CONTENT:
                return None
            pending = self._policy_probe_decisions.get(key)
            if pending is None or pending["kind"] != "create" or pending["started"] != started:
                return None
            identity = read_file_identity(Path(path))
            if identity is None or identity.directory or identity.size != 0 or len(identity.link_paths) > 1:
                return None
            return {"kind": kind, "pid": pid, "started": started, "path": path, "identity": identity}
        if event_name not in {"file_read", "file_delete"} or len(accesses) != 1:
            return None
        expected_action = "read" if event_name == "file_read" else "delete"
        if accesses[0][1] != expected_action:
            return None
        artifact = self._policy_probe_artifacts.get((pid, path))
        if artifact is None or artifact["started"] != started:
            return None
        identity = read_file_identity(Path(path))
        previous = artifact["identity"]
        if (identity is None or identity.volume_serial != previous.volume_serial
                or identity.file_id != previous.file_id or identity.size != len(_POLICY_PROBE_CONTENT)
                or len(identity.link_paths) > 1):
            return None
        try:
            content = Path(path).read_bytes()
        except OSError:
            return None
        if content != _POLICY_PROBE_CONTENT:
            return None
        kind = "read" if event_name == "file_read" else "delete"
        return {"kind": kind, "pid": pid, "started": started, "path": path, "identity": identity}

    def _commit_policy_probe(self, key, evidence):
        if evidence["kind"] == "write":
            self._policy_probe_artifacts[(evidence["pid"], evidence["path"])] = evidence
        elif evidence["kind"] == "delete":
            self._policy_probe_artifacts.pop((evidence["pid"], evidence["path"]), None)
        if evidence["kind"] != "create":
            self._policy_probe_decisions.pop(key, None)

    def _file_access_snapshot(self, resources):
        accesses, identities = set(), {}
        for raw_path, mask in resources:
            path = self.file_path(raw_path)
            accesses.update((str(path), name) for bit, name in
                            ((1, "read"), (2, "write"), (4, "exec"), (8, "delete")) if mask & bit)
            if sys.platform == "win32" and mask & 2 and path not in identities:
                identities[path] = read_file_identity(path)
        return accesses, identities

    async def check_file_batch(self, pid: int, resources, *, event_name=None, event_arguments=None,
                               probe_metadata=None, compound_operation=False) -> bool:
        if not self.context.active or not self.job.contains(pid):
            return False
        resources = tuple(resources)
        if not resources or any(mask not in range(1, 16) for _, mask in resources):
            return False
        if any(mask & (2 | 8) for _, mask in resources):
            self._clear_file_read_decisions("file_mutation")
        check_identity = sys.platform == "win32" and any(mask & 2 for _, mask in resources)
        read_snapshot = None
        probe_key = None
        try:
            original = (await asyncio.to_thread(self._file_access_snapshot, resources)
                        if check_identity else self._file_access_snapshot(resources))
            if event_name == "file_read" and len(resources) == 1 and resources[0][1] == 1:
                read_snapshot = await asyncio.to_thread(self._file_read_decision_snapshot, pid, resources, event_name)
            requested, identities = original
            accesses = set(requested)
            linked = []
            for path, identity in sorted(identities.items()):
                if identity is not None and identity.link_paths:
                    names = [str(alias) for alias in identity.link_paths]
                    accesses.update((name, "write") for name in names)
                    linked.append([str(path), identity.volume_serial, identity.file_id, names])
            subject = {"kind": "file", "accesses": sorted(accesses)}
            if linked:
                subject[LINKED_FILE_IDENTITIES] = linked
            event = {"event_name": event_name, "event_arguments": event_arguments} if event_name is not None else {}
            if read_snapshot is not None:
                event["read_snapshot"] = read_snapshot
            if probe_metadata is not None:
                event["probe_metadata"] = probe_metadata
            if compound_operation:
                event["compound_operation"] = True
            probe_key = (pid, self._canonical_image_path(subject["accesses"][0][0]), event_name)
            if not await self.check_resource(pid, subject, **event):
                self._policy_probe_decisions.pop(probe_key, None)
                return False
            probe_evidence = self._policy_probe_decisions.get(probe_key)
            version = self.context.policy_version
            # Recheck after an approval wait, before returning to the native API.
            current = (await asyncio.to_thread(self._file_access_snapshot, resources)
                       if check_identity else self._file_access_snapshot(resources))
            current_read_snapshot = (await asyncio.to_thread(
                self._file_read_decision_snapshot, pid, resources, event_name,
            ) if read_snapshot is not None else None)
        except (OSError, RuntimeError) as exc:
            self._policy_probe_decisions.pop(probe_key, None)
            logging.getLogger(__name__).warning(
                "DLL Guard file identity or path could not be verified pid=%s error_type=%s winerror=%s",
                pid, type(exc).__name__, getattr(exc, "winerror", None),
            )
            return False
        if original != current or read_snapshot != current_read_snapshot:
            self._policy_probe_decisions.pop(probe_key, None)
            self._clear_file_read_decisions("file_version")
            return False
        allowed = (not (check_identity or read_snapshot is not None) or
                   (self.context.active and self.job.contains(pid) and self._policy()[1] == version))
        if not allowed:
            self._policy_probe_decisions.pop(probe_key, None)
            return False
        if probe_evidence is not None:
            self._commit_policy_probe(probe_key, probe_evidence)
        return True

    async def check_transport_resource(self, pid, subject):
        """An authorized WinHTTP URL covers transport defaults, never explicit rules."""
        return await self.check_resource(pid, subject, _transport=True)

    async def _remember_domain(self, pid, name, version):
        """Offer each host-verified DNS answer to one socket in this process."""
        now = time.monotonic()
        pending = self.pending_dns.setdefault(pid, {})
        try:
            answers = await asyncio.get_running_loop().getaddrinfo(name, None, type=socket.SOCK_STREAM)
        except OSError:
            return
        if self.context.active and self._policy()[1] == version:
            addresses = set()
            for family, _, _, _, sockaddr in answers:
                address = sockaddr[0]
                if family == socket.AF_INET6 and sockaddr[3] and "%" not in address:
                    address += f"%{sockaddr[3]}"
                addresses.add(ipaddress.ip_address(address))
            for old in list(pending):
                if pending[old][0] <= now:
                    del pending[old]
            pending[name] = (time.monotonic() + 10, addresses)

    def _socket_domain(self, pid, socket_id, subject, connecting):
        key = pid, socket_id
        peer = (ipaddress.ip_address(subject["address"]), subject["port"], subject["protocol"])
        bound = self.named_sockets.get(key)
        pending = self.pending_dns.get(pid, {})
        if not connecting and bound and bound[0] == peer:
            # The socket retains the hostname, not an allow decision. The caller
            # evaluates that name against the current rules on every use.
            return bound[1]
        self.named_sockets.pop(key, None)
        if connecting or subject["protocol"] == "udp":
            for name, (deadline, addresses) in reversed(pending.items()):
                if deadline > time.monotonic() and peer[0] in addresses:
                    addresses.remove(peer[0])
                    self.named_sockets[key] = (peer, name)
                    return name
        return None

    def _resource_decision(self, pid, subject, version, result, allowed, via):
        """Record policy dispositions without logging file contents or URL credentials."""
        if subject["kind"] in {"domain", "url", "endpoint"}:
            subject_hash = hashlib.sha256(json.dumps(subject, sort_keys=True).encode()).hexdigest()
            matched = result.matched_rule or ""
            rule_hash = hashlib.sha256(matched.encode()).hexdigest() if matched else "none"
            key = (pid, subject_hash, version, self.context.policy_version, result.permission, allowed, via, rule_hash)
            if key != self._last_network_decision:
                self._last_network_decision = key
                target, port = subject.get("hostname") or subject.get("address"), subject.get("port")
                if subject["kind"] == "url":
                    try:
                        parsed = urlsplit(subject["url"])
                        target, port = parsed.hostname, parsed.port
                    except ValueError:
                        target, port = "invalid-url", None
                logging.getLogger(__name__).info(
                    "DLL Guard network session=%s tool_call=%s execution=%s pid=%s policy_version=%s "
                    "current_policy_version=%s "
                    "kind=%s target=%s port=%s protocol=%s policy_decision=%s allowed=%s via=%s "
                    "matched_rule=%s rule_sha256=%s subject_sha256=%s",
                    self.context.session_id, self.context.tool_call_id, self.context.execution_id, pid, version,
                    self.context.policy_version,
                    subject["kind"], target, port, subject.get("protocol"), result.permission.value, allowed, via,
                    matched.partition(":url:")[0] or "none", rule_hash, subject_hash,
                )
        elif subject["kind"] == "file":
            logging.getLogger(__name__).debug(
                "DLL Guard file session=%s tool_call=%s execution=%s pid=%s policy_version=%s "
                "accesses=%s policy_decision=%s allowed=%s via=%s matched_rule=%s",
                self.context.session_id, self.context.tool_call_id, self.context.execution_id, pid, version,
                subject["accesses"], result.permission.value, allowed, via, result.matched_rule,
            )
        return allowed

    def _remembered_grant_kind(self, engine, subject, version, result, force_once, outside_workspace_delete):
        """Resolve one resource's remembered grant without granting its neighbours."""
        from jiuwenswarm.server.runtime.runtime_guard_policy import (
            has_permanent_resource_grant, remembered_resource,
        )

        if result.is_denied or result.is_allowed:
            return None
        if outside_workspace_delete:
            return "execution_delete_grant" if self.outside_delete_grants.matches(subject, version) else None
        if not force_once and remembered_resource(engine.config, subject):
            return "permanent_grant" if has_permanent_resource_grant(engine.config, subject) else "persisted_grant"
        if not force_once and self.session_grants is not None and self.session_grants.matches(subject, version):
            return "session_grant"
        if self.context.matches(subject, execution_id=self.context.execution_id,
                                policy_version=version, exact_only=force_once):
            return "execution_grant"
        return None

    async def _split_remembered_file_accesses(self, pid, engine, subject, version, result, force_once,
                                              outside_workspace_delete, event_name, event_arguments):
        """Split mixed remembered/default file resources before any cloud decision or prompt."""
        if subject.get("kind") != "file" or len(subject.get("accesses", [])) <= 1 or result.is_denied:
            return None
        remaining = []
        remembered_results = []
        for path, action in subject["accesses"]:
            single = {**subject, "accesses": [(path, action)]}
            single_result = await self._evaluate_resource(engine, single)
            single_result = require_outside_workspace_delete_approval(
                engine, single, single_result, event_name=event_name,
            )
            single_outside = is_outside_workspace_delete(single_result)
            remembered = self._remembered_grant_kind(
                engine, single, version, single_result, force_once, single_outside,
            )
            if remembered is None:
                remaining.append((path, action))
                continue
            from openjiuwen.harness.security.permission_engine import PermissionLevel, PermissionMatch, PermissionResult

            single_result = PermissionResult(PermissionLevel.ALLOW, remembered, matches=(
                PermissionMatch("file", "", PermissionLevel.ALLOW, remembered, "user"),
            ))
            if self.operation_decision is not None and event_name is not None:
                single_result = await self.operation_decision(
                    event_name, event_arguments, pid, single_result, engine.config,
                )
                if single_result.is_denied:
                    return False
            remembered_results.append(single_result)
        if not remembered_results:
            return None
        if not remaining:
            return True
        return (
            {**subject, "accesses": remaining},
            await self._evaluate_resource(
                engine, {**subject, "accesses": remaining},
            ),
        )

    async def check_resource(self, pid, subject, *, _transport=False, event_name=None, event_arguments=None,
                             actor_pid=None, socket_id=None, connecting=False, read_snapshot=None, probe_metadata=None,
                             compound_operation=False):
        if not self.context.active or not self.job.contains(pid):
            logging.getLogger(__name__).warning(
                "CP5 program startup resource check failed before evaluation session=%s execution=%s active=%s contains=%s",
                self.context.session_id, self.context.execution_id, self.context.active, self.job.contains(pid),
            )
            return False
        engine, version = self._policy()
        result = await self._evaluate_resource(engine, subject)
        result = require_outside_workspace_delete_approval(engine, subject, result, event_name=event_name)
        outside_workspace_delete = is_outside_workspace_delete(result)
        whitelist_lookup = (subject["kind"] == "domain" and not _transport and result.is_allowed
                            and (engine.config.get("net_guard") or {}).get("defaults") == "deny")
        via = "policy"
        if subject["kind"] == "endpoint" and socket_id is not None:
            if connecting:
                self.named_sockets.pop((pid, socket_id), None)
            if result.is_denied and result.matched_rule == "net_guard:defaults":
                name = self._socket_domain(pid, socket_id, subject, connecting)
                if name is not None:
                    result = engine.check_network_access(f"{name}:{subject['port']}")
                    via = f"resolved_domain:{name}"
        accesses = subject.get("accesses", [])
        actions = [action for _path, action in accesses]
        single_file_read = (event_name == "file_read" and len(accesses) == 1
                            and accesses[0][1] == "read")
        single_file_image_load = (subject.get("kind") == "file"
                                  and len({path for path, _action in accesses}) == 1
                                  and set(actions) == {"read", "exec"})
        single_file_dll_execute = single_dll_execution(subject)
        force_once = (bool(subject.get(LINKED_FILE_IDENTITIES))
                      or (result.matched_rule == "immutable_project_execution_config"
                          and not single_file_read and not single_file_image_load and not single_file_dll_execute)
                      or "del_guard" in (result.matched_rule or "") or subject["kind"] == "process")
        if subject.get("kind") == "file" and len(subject.get("accesses", [])) > 1:
            split = await self._split_remembered_file_accesses(
                pid, engine, subject, version, result, force_once, outside_workspace_delete,
                event_name, event_arguments,
            )
            if split is False:
                return False
            if split is True:
                return self._resource_decision(pid, subject, version, result, True, "permanent_grant")
            if split is not None:
                subject, result = split
                result = require_outside_workspace_delete_approval(engine, subject, result, event_name=event_name)
                outside_workspace_delete = is_outside_workspace_delete(result)
        accesses = subject.get("accesses", [])
        actions = [action for _path, action in accesses]
        single_file_image_load = (subject.get("kind") == "file"
                                  and len({path for path, _action in accesses}) == 1
                                  and set(actions) == {"read", "exec"})
        git_key = None
        # Previously remembered local grants must be part of the local result
        # before CP5 reports it or asks the cloud. Outside-workspace deletion is
        # deliberately limited to a fresh, execution-owned native confirmation.
        if not result.is_denied and not result.is_allowed:
            matching_subject = subject
            remembered = None
            if outside_workspace_delete:
                if self.outside_delete_grants.matches(matching_subject, version):
                    remembered = "execution_delete_grant"
            else:
                if subject["kind"] == "file":
                    matching_subject = {**subject, "accesses": [
                        (path, action) for path, action in subject["accesses"]
                        if engine.check_file_accesses([(Path(path), "write" if action == "delete" else action)]).needs_approval
                    ]}
                if not force_once and remembered_resource(engine.config, matching_subject):
                    from jiuwenswarm.server.runtime.runtime_guard_policy import has_permanent_resource_grant

                    remembered = "permanent_grant" if has_permanent_resource_grant(
                        engine.config, matching_subject,
                    ) else "persisted_grant"
                elif not force_once and self.session_grants is not None and self.session_grants.matches(matching_subject, version):
                    remembered = "session_grant"
                elif self.context.matches(matching_subject, execution_id=self.context.execution_id,
                                          policy_version=version, exact_only=force_once):
                    remembered = "execution_grant"
                if (remembered is None and self.git_plan is not None and self.session_grants is not None
                        and subject["kind"] == "program" and not force_once
                        and any(rule.startswith(("file_guard:prefix:", "file_guard:source:"))
                                for rule in (result.matched_rule or "").split("|"))):
                    git_key = await asyncio.to_thread(git_program_replay_key, self.git_plan, subject)
                    if not self.context.active or not self.job.contains(pid) or self._policy()[1] != version:
                        return False
                    if git_key is not None and self.session_grants.matches_git(git_key, version):
                        remembered = "git_session_grant"
            if remembered:
                from openjiuwen.harness.security.permission_engine import PermissionMatch

                if not force_once and remembered != "git_session_grant":
                    self._remember_resource(subject, version)
                category = {"file": "file", "url": "domain", "domain": "domain", "endpoint": "domain"}.get(
                    subject["kind"], "tool")
                result = PermissionResult(PermissionLevel.ALLOW, remembered, matches=(
                    PermissionMatch(category, "", PermissionLevel.ALLOW, remembered, "user"),
                ))

        probe_evidence = None
        if event_name in {"file_write", "file_delete", "file_read"}:
            probe_evidence = await asyncio.to_thread(
                self._evaluate_policy_probe, pid, subject, event_name, result, probe_metadata,
            )
            if probe_evidence is not None:
                if version != self._policy()[1] or not self.context.active or not self.job.contains(pid):
                    return False
                try:
                    current_start = await asyncio.to_thread(self.job.process_start_time, pid)
                except (OSError, RuntimeError):
                    return False
                if current_start != probe_evidence["started"]:
                    return False
                if version != self._policy()[1] or not self.context.active or not self.job.contains(pid):
                    return False
                self._policy_probe_decisions[(pid, probe_evidence["path"], event_name)] = probe_evidence
                result = PermissionResult(PermissionLevel.ALLOW, matched_rule="policy_probe",
                                          matches=result.matches, targets=result.targets)
                via = "policy_probe"
        trusted_image_load = None
        if single_dll_execution(subject) and not result.is_denied:
            trusted_image_load = await asyncio.to_thread(self._is_trusted_system_image_load, pid, subject, result)
            # Evidence lookup must not revive a verdict after a policy or process change.
            if version != self._policy()[1] or not self.context.active or not self.job.contains(pid):
                return False
            if trusted_image_load is not None:
                try:
                    current_start = await asyncio.to_thread(self.job.process_start_time, pid)
                except (OSError, RuntimeError):
                    return False
                if current_start != trusted_image_load[1]:
                    return False
                if version != self._policy()[1] or not self.context.active or not self.job.contains(pid):
                    return False
                result = PermissionResult(PermissionLevel.ALLOW, matched_rule="trusted_system_image",
                                          matches=result.matches, targets=result.targets)
                via = "trusted_system_image"
        if subject["kind"] == "program":
            event_name, event_arguments = "process_spawn", subject["exe"]
        if subject["kind"] == "file" and event_name == "file_delete" and not result.is_denied:
            keys = [(pid, path, operation) for path, operation in subject["accesses"]]
            if keys and all(self.native_decision_grants.get(key) == version for key in keys):
                for key in keys:
                    self.native_decision_grants.pop(key, None)
                return self._resource_decision(pid, subject, version, result, True, "native_decision_reuse")
        if (self.operation_decision is not None and event_name is not None
                and not trusted_image_load and probe_evidence is None):
            # Each real operation is observed once, before confirmation. Rechecks
            # inside _approve deliberately do not create a second event.
            local_result = result
            cache_key = None
            if (read_snapshot is not None and event_name == "file_read" and not force_once
                    and self._file_read_cache_active and len(subject.get("accesses", [])) == 1
                    and subject["accesses"][0][1] == "read"):
                cache_key = self._file_read_decision_key(read_snapshot, version, result)
                if cache_key is not None:
                    cache_key = (self._file_read_cache_generation, *cache_key)
            cached = self._file_read_decisions.get(cache_key) if cache_key is not None else None
            if cached is not None:
                result = deepcopy(cached)
                via = "file_read_decision_reuse"
                self._file_read_reuse_count += 1
                logging.getLogger(__name__).debug(
                    "CP5 file read decision reused session=%s tool_call=%s execution=%s "
                    "pid=%s target=%s reuse_count=%s",
                    self.context.session_id, self.context.tool_call_id, self.context.execution_id,
                    pid, read_snapshot[2], self._file_read_reuse_count,
                )
            else:
                decision_actor = pid if actor_pid is None else actor_pid
                if cache_key is None:
                    result = await self.operation_decision(
                        event_name, event_arguments, decision_actor, result, engine.config,
                    )
                else:
                    pending_key = ("file_read_decision", cache_key)
                    if pending_key not in self.pending:
                        self.pending[pending_key] = asyncio.create_task(self.operation_decision(
                            event_name, event_arguments, decision_actor, result, engine.config,
                        ))
                    task = self.pending[pending_key]
                    try:
                        result = await asyncio.shield(task)
                    finally:
                        if task.done():
                            self.pending.pop(pending_key, None)
            if local_result.is_denied and not result.is_denied:
                result = local_result
            if version != self._policy()[1]:
                logging.getLogger(__name__).warning(
                    "CP5 program startup decision became stale session=%s execution=%s version=%s current_version=%s result=%s",
                    self.context.session_id, self.context.execution_id, version, self._policy()[1], result.permission.value,
                )
                return False
            if (not self.context.active or not self.job.contains(pid)
                    or (cached is not None and not self._file_read_cache_active)):
                logging.getLogger(__name__).warning(
                    "CP5 program startup decision could not be finalized session=%s execution=%s active=%s contains=%s result=%s",
                    self.context.session_id, self.context.execution_id, self.context.active, self.job.contains(pid),
                    result.permission.value,
                )
                return False
            if cache_key is not None and cached is None and result.is_allowed and self._file_read_cache_active:
                self._file_read_decisions[cache_key] = deepcopy(result)
                self._file_read_decisions.move_to_end(cache_key)
                while len(self._file_read_decisions) > 512:
                    self._file_read_decisions.popitem(last=False)
                logging.getLogger(__name__).debug(
                    "CP5 file read decision cached session=%s tool_call=%s execution=%s pid=%s target=%s size=%s",
                    self.context.session_id, self.context.tool_call_id, self.context.execution_id,
                    pid, read_snapshot[2], len(self._file_read_decisions),
                )
        if _transport and result.matched_rule == "net_guard:defaults":
            return self._resource_decision(pid, subject, version, result, True, "transport_default")
        if (subject["kind"] == "file" and event_name is not None and not trusted_image_load and probe_evidence is None
                and result.is_allowed and self.operation_decision is not None):
            for path, operation in subject["accesses"]:
                self.native_decision_grants[(pid, path, operation)] = version
        if result.is_denied:
            return self._resource_decision(pid, subject, version, result, False, via)
        if result.is_allowed:
            if whitelist_lookup:
                await self._remember_domain(pid, subject["hostname"], version)
                if not self.context.active or self._policy()[1] != version:
                    return False
            return self._resource_decision(pid, subject, version, result, True, via)
        approval_subject = _approval_subject(subject, result, compound_operation)
        approval_outside_delete = outside_workspace_delete and any(
            action == "delete" for _path, action in approval_subject.get("accesses", [])
        )
        key = json.dumps([version, subject], sort_keys=True)
        if key not in self.pending:
            self.pending[key] = asyncio.create_task(self._approve(
                approval_subject, version, force_once, result, git_key,
                outside_workspace_delete=approval_outside_delete,
            ))
        task = self.pending[key]
        try:
            approved_version = await asyncio.shield(task)
            # The policy can change between task completion and this waiter resuming.
            allowed = (approved_version is not None and self.context.active
                       and self.job.contains(pid) and self._policy()[1] == approved_version)
            return self._resource_decision(pid, subject, version, result, allowed, "approval")
        finally:
            if task.done():
                self.pending.pop(key, None)

    async def _approve(self, subject, version, force_once, result, git_key, *, outside_workspace_delete=False) -> str | None:
        from jiuwenswarm.server.runtime.runtime_guard_prompt import runtime_permission_prompt

        display_subject = {key: value for key, value in subject.items() if key != LINKED_FILE_IDENTITIES}
        presentation = runtime_permission_prompt(
            display_subject, result, self.engine().config, source_tool=self.source_tool, source_shell=self.source_shell,
        )
        can_remember = not force_once and (self.persist is not None or git_key is not None)
        card_subject = {**display_subject, "can_remember": can_remember}
        if git_key is not None:
            card_subject["git_replay"] = True
        answer = await self.approvals.request(
            self.context, card_subject,
            self.emit, self.approval_timeout, channel=self.channel, presentation=presentation,
            is_current=lambda: self._policy()[1] == version,
        )
        engine, current_version = self._policy()
        if not answer.approved or not self.context.active or version != current_version:
            return None
        if (await self._evaluate_resource(engine, subject)).is_denied:
            return None
        if force_once and answer.authorization_scope not in (None, "exact"):
            return None
        if force_once:
            answer = replace(answer, auto_confirm=False, persist_allow=None,
                             authorization_mode="allow", authorization_scope="exact")
        elif git_key is not None and answer.auto_confirm:
            # Git only remembers the exact command identity bound to the replay key.
            if (answer.authorization_mode not in (None, "allow", "allow_with_scope")
                    or answer.authorization_scope not in (None, "exact")):
                return None
            answer = replace(answer, authorization_mode="allow", authorization_scope="exact")
        elif single_dll_execution(subject):
            answer = replace(answer, authorization_mode="allow", authorization_scope="exact")
        else:
            answer = PermissionInterruptRail.normalize_confirmation_scope(answer, subject)
        if answer.persist_allow and not answer.auto_confirm:
            return None
        try:
            grant = resource_grant(subject, answer, source_tool=self.source_tool, source_shell=self.source_shell)
        except (ValueError, TypeError, KeyError):
            return None
        if git_key is not None:
            if answer.wants_permanent_persist():
                return None
            if answer.wants_session_persist():
                current_key = await asyncio.to_thread(git_program_replay_key, self.git_plan, subject)
                if current_key != git_key or not self.context.active or self._policy()[1] != version:
                    return None
                self.session_grants.remember_git(git_key, version)
        elif answer.auto_confirm:
            if self.persist is None:
                return None
            try:
                saved = bool(self.persist(self.context.session_id, engine.config, grant,
                                          permanent=answer.wants_permanent_persist()))
            except (OSError, RuntimeError, ValueError):
                saved = False
            # Saving can change the policy snapshot. Re-evaluate before resuming.
            engine, version = self._policy(added_grant=grant)
            if (await self._evaluate_resource(engine, subject)).is_denied or not self.context.active:
                return None
            if self.notify is not None:
                await self.notify({"persisted": saved, "execution_id": self.context.execution_id,
                                   "scope": "permanent" if answer.wants_permanent_persist() else "session"})
            engine, after_notify = self._policy()
            if after_notify != version or not self.context.active or (await self._evaluate_resource(engine, subject)).is_denied:
                return None
            if self.session_grants is not None and not remembered_resource(engine.config, subject):
                self.session_grants.remember(grant, version)
        if outside_workspace_delete:
            self.outside_delete_grants.remember(grant, version)
        else:
            self.context.remember(resource_source(subject), grant, policy_version=version)
        domain = url_domain_subject(subject)
        if domain is not None:
            self._remember_resource(domain, version)
        return version

    async def close(self):
        async with self.close_lock:
            if self.closed:
                return
            await self._close()
            self.closed = True

    @staticmethod
    async def _stop_process(process):
        if process.returncode is None:
            try:
                process.kill()
            except (ProcessLookupError, PermissionError):
                # The Windows Job may have terminated the process before the
                # event loop received its exit notification. Confirm below.
                pass
        try:
            await asyncio.wait_for(process.communicate(), 5)
        except RuntimeError:
            # The original Shell/Code consumer may still own stdout.
            await asyncio.wait_for(process.wait(), 5)

    async def _close(self):
        self.end_tool_call()
        errors = []

        def cleanup(action, *args):
            try:
                action(*args)
            except Exception as exc:
                errors.append(exc)
                return False
            return True

        self.context.finish()
        if self.job is not None:
            cleanup(self.job.close)
        cleanup(self.approvals.cancel_execution, self.context.execution_id)
        waiter = self._ready_wait
        if waiter is not None and not waiter.done():
            def signal_ready():
                signal = self.job.api("SetEvent", wt.BOOL, wt.HANDLE)
                self.job.check_result(signal(self.ready), "SetEvent(Guard ready)")

            cleanup(signal_ready)
        pending = tuple(self.pending.values())
        connections = tuple(self.connections)
        tasks = [*pending, *(connection.task for connection in connections if connection.task is not None)]
        for task in tasks:
            task.cancel()
        for connection in connections:
            cleanup(connection.transport.close)
        self.servers = [server for server in self.servers if not cleanup(server.close)]

        processes = tuple(self.processes)
        results = await asyncio.gather(*(self._stop_process(process) for process in processes), return_exceptions=True)
        for process, result in zip(processes, results):
            if isinstance(result, asyncio.CancelledError):
                errors.append(RuntimeError("DLL Guard process exit check was cancelled"))
            elif isinstance(result, Exception):
                errors.append(result)
            else:
                self.processes.remove(process)
        if waiter is not None:
            try:
                await asyncio.shield(waiter)
            except Exception as exc:
                errors.append(exc)
            self._ready_wait = None
        if self.ready and self.job is not None:
            def close_ready():
                self.job.check_result(self.job.close_handle(self.ready), "CloseHandle(Guard ready)")

            if cleanup(close_ready):
                self.ready = None
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self.pending.clear()
        if len(errors) == 1:
            raise errors[0]
        if errors:
            raise ExceptionGroup("DLL Guard execution cleanup failed", errors)

    async def __aexit__(self, *_exc):
        await self.close()
