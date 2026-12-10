"""Evaluation-mode switches shared by assembly code and history writers.

``JIUWENSWARM_EVAL_SKIP_PROCESS_HISTORY=1`` used to only skip three process
history events. It is now the single evaluation-mode switch: assembly trims
memory, review/approval, evolution, research, multi-agent and skill-library
capabilities, while the history writer keeps its original skip behaviour.
"""
from __future__ import annotations

import os

EVAL_MODE_ENV = "JIUWENSWARM_EVAL_SKIP_PROCESS_HISTORY"
NORMAL_MODE = "normal"


def is_normal_mode(mode: object) -> bool:
    """Recognize the server evaluation mode and its legacy persisted name."""
    return isinstance(mode, str) and mode.strip().lower() in {NORMAL_MODE, "minimal"}


def is_eval_mode() -> bool:
    """Return whether this process runs in evaluation mode.

    Returns:
        True when the evaluation-mode environment variable is set to "1".
    """
    return os.getenv(EVAL_MODE_ENV) == "1"
