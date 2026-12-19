# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""PTC runtime abstractions (Protocol seam + lazy in-process V8 implementation).

INV-01: Importing this package never imports ``jiuwenswarm_ptc_v8``.
"""

from __future__ import annotations

from jiuwenswarm.agents.harness.ptc.runtime.base import (
    ConsoleSink,
    PTCProgramStore,
    PTCExecutionSession,
    PTCStoreError,
    PTCStoreErrorCode,
    PTCScriptRuntime,
    PTCSubCallError,
    PTCSubCallInvoker,
    ScriptErrorInfo,
    ScriptExecutionOutcome,
    ScriptExecutionRequest,
    SessionMetrics,
    StoreIndexEntry,
    StoreRunTelemetry,
    ToolCallErrorCode,
    YieldCallback,
)
from jiuwenswarm.agents.harness.ptc.runtime.inprocess_v8_runtime import (
    InProcessV8Runtime,
    InProcessV8Session,
)

__all__ = [
    "ConsoleSink",
    "InProcessV8Runtime",
    "InProcessV8Session",
    "PTCProgramStore",
    "PTCExecutionSession",
    "PTCStoreError",
    "PTCStoreErrorCode",
    "PTCScriptRuntime",
    "PTCSubCallError",
    "PTCSubCallInvoker",
    "ScriptErrorInfo",
    "ScriptExecutionOutcome",
    "ScriptExecutionRequest",
    "SessionMetrics",
    "StoreIndexEntry",
    "StoreRunTelemetry",
    "ToolCallErrorCode",
    "YieldCallback",
]
