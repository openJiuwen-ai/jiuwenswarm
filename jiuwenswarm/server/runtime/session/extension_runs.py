# coding: utf-8
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Live main-session generations owned by the process-local AgentServer."""

import asyncio
import logging
from dataclasses import dataclass
from pathlib import Path

from jiuwenswarm.common.utils import get_agent_sessions_dir

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True, eq=False)
class SessionRun:
    sessions_root: Path
    session_id: str
    project_root: Path | None
    cwd: Path | None


_runs: dict[tuple[Path, str], SessionRun] = {}


def active_run(session_id: str, sessions_root=None) -> SessionRun | None:
    return _runs.get((Path(sessions_root or get_agent_sessions_dir()).absolute(), session_id))


def begin_run(session_id: str, *, cwd: str, project_root: str | None) -> SessionRun:
    """Repeated requests refresh the same generation until the host ends it."""
    root = Path(get_agent_sessions_dir()).absolute()
    project = Path(project_root) if project_root and Path(project_root).is_absolute() else None
    directory = Path(cwd) if cwd and Path(cwd).is_absolute() else None
    previous = _runs.get((root, session_id))
    if previous is not None and (previous.project_root, previous.cwd) == (project, directory):
        return previous
    run = SessionRun(root, session_id, project, directory)
    _runs[root, session_id] = run
    return run


async def end_run(run: SessionRun | None, reason: str) -> None:
    """Claim once, even if the notification fails or the delete is retried."""
    if run is None or _runs.get((run.sessions_root, run.session_id)) is not run:
        return
    del _runs[run.sessions_root, run.session_id]
    try:
        from jiuwenswarm.extensions_v2.compat.host_api import notify_session_end

        await notify_session_end(
            run.session_id, reason=reason, sessions_root=run.sessions_root, project_root=run.project_root,
        )
    except Exception:
        logger.warning("[ExtensionsV2] session.end failed for %s", run.session_id, exc_info=True)


async def close_runs() -> None:
    """The host calls this after stopping requests, while packages are still active."""
    await asyncio.gather(*(end_run(run, "other") for run in tuple(_runs.values())))
