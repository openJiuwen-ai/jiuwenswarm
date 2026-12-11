"""Identity, execution and protocol ports for one duplex connection."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Generic, Protocol, TypeVar


@dataclass(frozen=True, slots=True)
class ToolCall:
    backend_session_id: str
    generation: str
    call_id: str
    name: str
    arguments: dict[str, Any]

    @property
    def command_id(self) -> str:
        identity = json.dumps([self.backend_session_id, self.generation, self.call_id])
        return "duplex:" + hashlib.sha256(identity.encode()).hexdigest()

    @property
    def signature(self) -> str:
        return json.dumps([self.name, self.arguments], sort_keys=True, allow_nan=False)


@dataclass(frozen=True, slots=True)
class ToolExecutionContext:
    owner_id: str
    scope: str


@dataclass(frozen=True, slots=True)
class ToolResult:
    success: bool
    content: str = ""


@dataclass(frozen=True, slots=True)
class ToolEvent:
    kind: str
    call_id: str = ""
    call: ToolCall | None = None


CallT = TypeVar("CallT")
ResultT = TypeVar("ResultT")
CallIn = TypeVar("CallIn", contravariant=True)
ResultOut = TypeVar("ResultOut", covariant=True)


class ToolExecution(Protocol[ResultOut]):
    async def wait(self) -> ResultOut:
        ...

    async def cancel(self, reason: str) -> None:
        ...


class ToolExecutor(Protocol[CallIn, ResultOut]):
    async def start(self, call: CallIn, context: ToolExecutionContext) -> ToolExecution[ResultOut]:
        ...


class ToolCallAdapter(Protocol[ResultOut]):
    def normalize(self, event: Mapping[str, object]) -> ResultOut:
        ...


class ManagedToolCallAdapter(ToolCallAdapter[tuple[ToolEvent, ...]], Protocol):
    """Lifecycle commands for a server-owned connection to the model."""

    async def submit_result(self, call: ToolCall, result: ToolResult) -> bool:
        ...

    async def cancel_call(self, call: ToolCall, reason: str) -> None:
        ...

    async def continue_after_result(self, call: ToolCall) -> None:
        ...

    async def close(self) -> None:
        ...


class ToolInvocation(Generic[CallT, ResultT]):
    """Own the execution handle for one call, including cleanup on interruption."""

    def __init__(self, executor: ToolExecutor[CallT, ResultT]) -> None:
        self.executor = executor
        self.execution: ToolExecution[ResultT] | None = None

    async def run(self, call: CallT, context: ToolExecutionContext) -> ResultT:
        self.execution = await self.executor.start(call, context)
        return await self.execution.wait()

    async def close(self) -> None:
        if self.execution is not None:
            await self.execution.cancel("call_finished")
