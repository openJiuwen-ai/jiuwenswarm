# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Resolve the workspace for standalone agent-creator scripts without importing JiuwenSwarm.

Prefer the workspace containing this installed skill, including nested catalog
installations. Ignore the source resources tree. Scripts running outside an
installed skills tree use the injected agent root or personal data directory.
This keeps each tenant's generated packages in its own workspace.
"""

from __future__ import annotations

import os
from pathlib import Path


def get_agent_workspace_dir() -> Path:
    """Resolve the workspace from the installed script location first.

    Otherwise use the workspace under JIUWENSWARM_AGENT_ROOT, or the
    profile/agent/workspace directory under JIUWENSWARM_DATA_DIR.
    The data root defaults to .jiuwenswarm under JIUWENSWARM_HOME or the user's home.
    """
    for parent in Path(__file__).resolve().parents:
        if parent.name == "skills":
            workspace = parent.parent
            if "resources" not in workspace.parts:
                return workspace
            break
    raw = os.environ.get("JIUWENSWARM_AGENT_ROOT", "").strip()
    if raw:
        return Path(raw).expanduser() / "workspace"
    raw = os.environ.get("JIUWENSWARM_DATA_DIR", "").strip()
    if raw:
        base = Path(raw).expanduser()
    else:
        home = os.environ.get("JIUWENSWARM_HOME", "").strip()
        base = (Path(home) if home else Path.home()) / ".jiuwenswarm"
    return base / "profile" / "agent" / "workspace"
