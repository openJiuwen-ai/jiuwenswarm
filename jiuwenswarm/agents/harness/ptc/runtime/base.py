# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Deep-module seam protocols and value objects for PTC script execution."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Protocol, Sequence, runtime_checkable


class ToolCallErrorCode(str, Enum):
    """Structured error codes surfaced to JavaScript as ``ToolCallError.code``."""

    USER_REJECTED = "USER_REJECTED"
    PERMISSION_DENIED = "PERMISSION_DENIED"
    APPROVAL_REQUIRED_UNSUPPORTED = "APPROVAL_REQUIRED_UNSUPPORTED"
    PLAN_MODE_BLOCKED = "PLAN_MODE_BLOCKED"
    TOOL_NOT_FOUND = "TOOL_NOT_FOUND"
    INVALID_ARGUMENTS = "INVALID_ARGUMENTS"
    TOOL_EXECUTION_ERROR = "TOOL_EXECUTION_ERROR"
    TIMEOUT = "TIMEOUT"
    CANCELLED = "CANCELLED"


class PTCStoreErrorCode(str, Enum):
    """Stable error codes exposed by the PTC ``store``/``load`` primitives."""

    INVALID_INPUT = "PTC_STORE_INVALID_INPUT"
    QUOTA_EXCEEDED = "PTC_STORE_QUOTA_EXCEEDED"
    STORAGE_FAILED = "PTC_STORE_STORAGE_FAILED"
    SESSION_POISONED = "PTC_STORE_SESSION_POISONED"
    CANCELLED = "PTC_STORE_CANCELLED"


class PTCStoreError(Exception):
    """Recoverable host-side store error projected to a JavaScript exception."""

    def __init__(
        self,
        message: str,
        *,
        code: PTCStoreErrorCode = PTCStoreErrorCode.STORAGE_FAILED,
        error_name: str = "Error",
    ) -> None:
        super().__init__(message)
        self.code = code
        self.error_name = error_name


class PTCSubCallError(Exception):
    """Structured recoverable sub-call error projected to JS ``ToolCallError``."""

    def __init__(
        self,
        message: str,
        *,
        code: ToolCallErrorCode | str = ToolCallErrorCode.TOOL_EXECUTION_ERROR,
        tool_name: str = "",
        retryable: bool = False,
    ) -> None:
        super().__init__(message)
        self.code = code.value if isinstance(code, ToolCallErrorCode) else str(code)
        self.tool_name = tool_name
        self.retryable = bool(retryable)

    def to_payload(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "message": str(self),
            "toolName": self.tool_name,
            "retryable": self.retryable,
        }


@dataclass(frozen=True, slots=True)
class ScriptErrorInfo:
    """Structured JS or engine failure information."""

    name: str
    message: str
    stack: str | None = None


@dataclass(frozen=True, slots=True)
class SessionMetrics:
    """Telemetry metrics collected from a single V8 Isolate run."""

    v8_init_ms: float = 0.0
    v8_heap_peak_bytes: int = 0
    oom_terminated: bool = False


@dataclass(frozen=True, slots=True)
class StoreIndexEntry:
    """Lightweight metadata for one live stored key; never holds value bytes."""

    key: str
    value_type: str
    value_bytes: int
    desc: str = ""
    run_id: str = ""
    seq: int = 0
    ts: float = 0.0


@dataclass(frozen=True, slots=True)
class StoreRunTelemetry:
    """Store activity collected for one Script Run."""

    writes: int = 0
    write_keys: tuple[str, ...] = ()
    write_bytes: int = 0
    loads: int = 0
    staged_hits: int = 0
    rejected: int = 0
    session_store_bytes: int = 0


@runtime_checkable
class PTCProgramStore(Protocol):
    """Per-Script-Run transactional store seam."""

    async def prepare(self) -> None:
        ...

    def index(self) -> tuple[StoreIndexEntry, ...]:
        ...

    async def read(self, key: str) -> tuple[bool, str | None]:
        ...

    async def stage(self, key: str, value_json: str, desc: str | None = None) -> None:
        ...

    async def commit(self) -> StoreRunTelemetry:
        ...

    def discard(self) -> StoreRunTelemetry:
        ...

    def telemetry(self) -> StoreRunTelemetry:
        ...


@dataclass(frozen=True, slots=True)
class ScriptExecutionRequest:
    """Immutable inputs for one isolated PTC script execution."""

    run_id: str
    code: str
    tool_names: tuple[str, ...]
    all_tools: tuple[dict[str, str], ...] = ()
    memory_limit_mb: int = 256
    oom_headroom_mb: int = 16
    max_tool_result_bytes: int = 4_194_304
    store_enabled: bool = False
    store_max_key_length: int = 256
    store_max_value_bytes: int = 16_777_216


@dataclass(frozen=True, slots=True)
class ScriptExecutionOutcome:
    """Terminal result of one PTC script execution."""

    ok: bool
    return_value: Any = None
    has_return_value: bool = False
    error: ScriptErrorInfo | None = None
    oom_terminated: bool = False
    unawaited_store_ops: bool = False
    metrics: SessionMetrics = field(default_factory=SessionMetrics)


ConsoleSink = Callable[[str, str], None]
YieldCallback = Callable[[int], None]


@runtime_checkable
class PTCSubCallInvoker(Protocol):
    """Pre-registered Python async handler contract invoked by JS ``await tools.*``."""

    async def invoke_tool(
        self,
        tool_name: str,
        args: dict[str, Any] | None,
        *,
        call_id: str = "",
    ) -> Any:
        """Invoke a single host tool and return a JSON-serializable result."""
        ...


@runtime_checkable
class PTCExecutionSession(Protocol):
    """Per-run isolated JavaScript execution session (1:1 with ScriptRunHandler)."""

    async def start(
        self,
        request: ScriptExecutionRequest,
        bridge: PTCSubCallInvoker,
        *,
        console_sink: ConsoleSink | None = None,
        yield_cb: YieldCallback | None = None,
        store: PTCProgramStore | None = None,
    ) -> ScriptExecutionOutcome:
        """Run the script until completion, error, OOM, or cancellation."""
        ...

    async def terminate(self, reason: str, grace_ms: int = 500) -> None:
        """Immediately interrupt execution and cancel in-flight sub-call tasks."""
        ...

    async def close(self) -> None:
        """Deterministically reclaim the V8 Isolate, thread, and callback refs."""
        ...

    def metrics(self) -> SessionMetrics:
        """Return latest observed Isolate telemetry metrics."""
        ...


@runtime_checkable
class PTCPreparableRuntime(Protocol):
    """Optional asynchronous component preparation before session creation."""

    async def prepare(self) -> None:
        ...


@runtime_checkable
class PTCScriptRuntime(Protocol):
    """Process-level singleton factory producing isolated per-run sessions."""

    def create_session(
        self,
        *,
        memory_limit_mb: int = 256,
        oom_headroom_mb: int = 16,
        max_tool_result_bytes: int = 4_194_304,
    ) -> PTCExecutionSession:
        """Create a fresh, unshared execution session for one Script Run."""
        ...


__all__ = [
    "ConsoleSink",
    "PTCExecutionSession",
    "PTCScriptRuntime",
    "PTCSubCallError",
    "PTCSubCallInvoker",
    "PTCProgramStore",
    "PTCStoreError",
    "PTCStoreErrorCode",
    "ScriptErrorInfo",
    "ScriptExecutionOutcome",
    "ScriptExecutionRequest",
    "SessionMetrics",
    "StoreIndexEntry",
    "StoreRunTelemetry",
    "ToolCallErrorCode",
    "YieldCallback",
]
