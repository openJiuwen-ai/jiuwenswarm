# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Shared error types for the Long Horizon libraries.

``RuntimeContractError`` keeps the name and base class the LH libraries were
written against (``pact_core.runtime.RuntimeContractError``), so ported modules
keep their ``except (RuntimeContractError, ValueError)`` handling unchanged
without depending on the PACT runtime.
"""

from __future__ import annotations


class RuntimeContractError(ValueError):
    """Raised when an LH input, plan or runtime contract is invalid."""


class LongHorizonHostError(RuntimeError):
    """Raised when the SwarmFlow host context is missing or unusable."""

    def __init__(self, message: str, *, code: str) -> None:
        super().__init__(message)
        self.code = code


try:  # The engine's token-budget stop is a BaseException; a run still delivers what exists.
    from openjiuwen.agent_teams.workflow.engine.errors import BudgetExhausted
except ImportError:  # pragma: no cover - defensive for older agent-core builds
    class BudgetExhausted(BaseException):  # type: ignore[no-redef]
        """Placeholder when agent-core does not expose the budget stop."""

# Failures a stage may turn into a delivered result. Pause, stop and
# cancellation (``WorkflowAborted``, ``CancelledError``) are not included.
RECOVERABLE: tuple[type[BaseException], ...] = (Exception, BudgetExhausted)


__all__ = ["RECOVERABLE", "BudgetExhausted", "LongHorizonHostError", "RuntimeContractError"]
