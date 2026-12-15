"""Optional Worker-owned local execution provider for system plugins."""

from __future__ import annotations

import asyncio
import os
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from pathlib import Path

from openjiuwen.core.events import HandlerLevel, OPS_BUILD_EVENT_TYPE


@dataclass(frozen=True)
class Workspace:
    session_id: str
    user_id: str
    project_id: str
    workspace: str
    generation: int


@contextmanager
def _workspace(context, expected=None):
    # The same project/session order and tenant checks as session metadata updates.
    from agent_gateway.common.mode_matrix import is_single_agent_mode
    from jiuwenswarm.enterprise import is_enterprise
    from jiuwenswarm.server.runtime.session import lifecycle
    from jiuwenswarm.server.runtime.session.session_tags import _locked_metadata, _metadata

    # Status reads must not wait behind the native operation whose state they report.
    with _locked_metadata(context) if expected else nullcontext(_metadata(context)) as (_, meta):
        path = Path(meta.get("project_dir") or "")
        sid = context.session_id
        user = context.metadata.get("user_id") or ""
        lifecycle.guard(sid)
        if (not user and is_enterprise()) or not path.is_absolute() or not path.is_dir():
            raise ValueError("No accessible project")
        if meta.get("team_name") or not is_single_agent_mode(meta.get("mode")):
            raise ValueError("Single-agent session required")
        root = str(path.resolve(strict=True))
        expected_root = context.metadata.get("project_root")
        if not expected_root or os.path.realpath(expected_root) != root:
            raise ValueError("Workspace mismatch")
        binding = Workspace(
            sid,
            user,
            lifecycle.project_id_for(meta),
            root,
            lifecycle.state("session", sid).get("generation", 0),
        )
        if expected is not None and binding != expected:
            raise ValueError("Session binding changed")
        lifecycle.assert_runtime_owner(sid)
        yield binding


class ExecutionHost:
    """Allow one deployment-selected extension; no provider by default."""

    def __init__(self, manager, server):
        self.manager = manager
        self.server = server
        self.package = os.getenv("JIUWENSWARM_EXECUTION_EXTENSION", "").strip()
        self.provider = None
        self.generation = None
        self.local = {}

    def register_handlers(self, bus):
        async def build(event, ops, next_handler):
            builder = await next_handler(event)
            builder.add_namespace("execution")
            builder.add_method("execution", "bind", self.bind)
            builder.add_method("execution", "session", self.session)
            return builder

        if self.package:
            bus.register_event_handler(OPS_BUILD_EVENT_TYPE, build, {}, HandlerLevel.BUILTIN)

    def _generation(self, ops):
        packages = self.manager.registry.runtime
        if self.package != ops.package_metadata.package_id or not packages.is_active_invocation(ops):
            raise PermissionError("Execution provider is not authorized")
        record = packages.get_active(self.package)
        if not record or packages.invocation_generation(ops) != record.generation:
            raise PermissionError("Execution provider is no longer active")
        return record.generation

    async def bind(self, ops, provider):
        generation = self._generation(ops)
        from openjiuwen.core.sys_operation.execution_runtime import runtime

        runtime.register(self.package, provider, lease=self.lease)
        self.provider, self.generation = provider, generation

    @contextmanager
    def lease(self):
        packages = self.manager.registry.runtime
        packages.begin_calls((self.package,))
        try:
            yield
        finally:
            packages.end_calls((self.package,))

    async def cleanup(self, package_id, generation, reason):
        if self.package == package_id and self.generation == generation:
            from openjiuwen.core.sys_operation.execution_runtime import runtime

            runtime.unregister(package_id)
            self.provider = self.generation = None
            self.local.clear()

    def prepare(self, owner, request, inputs):
        if not self.provider or not self.provider.supports(request.channel_id):
            return inputs
        if not owner._is_host_permission_update_input(request):
            return inputs
        self.local.pop(request.session_id, None)
        if getattr(getattr(owner, "_sys_operation_card", None), "mode", None) != "local":
            return inputs
        paths = owner.get_session_workspace_paths(request.session_id)
        if paths is None or paths.is_projectless:
            return inputs
        self.local[request.session_id] = (request.user_id or "", str(paths.runtime_workspace_root))
        return {**inputs, "capture_execution": True}

    async def session(self, ops):
        """Resolve the caller during this event; never retain the event's Ops."""
        self._generation(ops)
        context = ops.session_context
        runtime = getattr(self.server, "_runtime", None)
        if not context or not callable(getattr(runtime, "is_session_running", None)):
            raise ValueError("Worker unavailable")

        def read():
            with _workspace(context) as binding:
                return binding

        binding = await asyncio.to_thread(read)
        self._generation(ops)
        if self.local.get(binding.session_id) != (binding.user_id, binding.workspace):
            raise ValueError("No bound local execution")
        return Access(binding, context, runtime.is_session_running, self.lease)


@dataclass(frozen=True)
class Access:
    binding: Workspace
    context: object
    busy: object
    lease: object

    def locked(self):
        return _workspace(self.context, self.binding)
