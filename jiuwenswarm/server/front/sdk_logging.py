# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Configure SDK logging at its first control-plane use, before any SDK logger."""

from __future__ import annotations

import logging
import threading

logger = logging.getLogger(__name__)
_lock = threading.Lock()
_configured = False


def ensure_configured() -> None:
    global _configured
    with _lock:
        if not _configured:
            _configure_openjiuwen_logging()
            _configured = True


def _configure_openjiuwen_logging() -> None:
    """Bind OpenJiuwen logging to the writable workspace before Front serves.

    Front handles control-plane requests (``history.get`` among them) whose
    todo snapshot lazily imports OpenJiuwen. Without an explicit configuration
    OpenJiuwen falls back to its relative default ``./logs/``, resolved against
    the process CWD. AgentOS sandboxes run with CWD=/ on a read-only root, so
    logger creation raises and the history stream aborts before its done frame.

    Both branches are guarded: a missing or malformed ``logging.yaml`` (or an
    unwritable path inside it) must not crash Front startup, so the workspace
    fallback config is tried next and only if that also fails does the function
    give up with a warning, leaving Front's default logging intact.

    The fallback config keeps OpenJiuwen at ``INFO``; do not silence its
    loggers here, or control-plane failures (``history.get`` included) would
    disappear from Front's logs.

    OpenJiuwen's own logs of this process go into the AgentServer's own log,
    ``logs/server/agent_server.log``: the Front logs little through OpenJiuwen,
    so it gets no file of its own. Only the ``common`` category follows that
    file name; every other category keeps its own ``<category>.log``.

    When enterprise cold load stored a valid ``logging_config.harness`` value,
    that value is the root level and ``logging.yaml`` is not read. The log
    directory stays the Front workspace path. An empty or invalid column keeps
    the branches below.
    """
    from jiuwenswarm.common.paths import get_server_logs_dir
    from jiuwenswarm.common.utils import configure_openjiuwen_logging

    try:
        from jiuwenswarm.enterprise.capabilities.logging.policy_reload import explicit_harness_log_level

        harness_level = explicit_harness_log_level()
    except Exception:  # noqa: BLE001 - use workspace logging if the policy is unavailable
        harness_level = None

    try:
        configure_openjiuwen_logging(
            get_server_logs_dir(),
            service="server",
            log_file="agent_server.log",
            output=("file",),
            harness_level=harness_level,
        )
    except Exception:  # noqa: BLE001
        logger.warning(
            "[AgentServer] openjiuwen log config failed; Front keeps default logging",
            exc_info=True,
        )
