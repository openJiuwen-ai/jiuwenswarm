"""Transport-independent contracts for tools requested by duplex backends."""

from .coordinator import ToolCallCoordinator
from .types import (
    ManagedToolCallAdapter, ToolCall, ToolCallAdapter, ToolEvent, ToolExecution, ToolExecutionContext,
    ToolExecutor, ToolInvocation, ToolResult,
)

__all__ = [
    "ToolCall", "ToolCallAdapter", "ToolCallCoordinator", "ToolEvent", "ToolExecution",
    "ToolExecutionContext", "ToolExecutor", "ToolInvocation", "ManagedToolCallAdapter", "ToolResult",
]
