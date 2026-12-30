from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import jiuwenswarm


def _run_isolated(code: str) -> None:
    repo_root = Path(jiuwenswarm.__file__).resolve().parents[1]
    env = dict(os.environ)
    env["PYTHONPATH"] = str(repo_root) + os.pathsep + env.get("PYTHONPATH", "")
    result = subprocess.run(
        [sys.executable, "-c", code],
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stderr


def test_gateway_package_defers_channel_and_handler_imports():
    _run_isolated(
        "import sys\n"
        "import jiuwenswarm.gateway as gateway\n"
        "assert 'jiuwenswarm.gateway.channel_manager' not in sys.modules\n"
        "assert 'jiuwenswarm.gateway.message_handler' not in sys.modules\n"
        "assert 'jiuwenswarm.gateway.heartbeat' not in sys.modules\n"
        "assert set(gateway.__all__) <= set(dir(gateway))\n"
        "client_cls = gateway.AgentServerClient\n"
        "assert client_cls is not None\n"
        "assert gateway.AgentServerClient is client_cls\n"
    )


def test_cron_package_defers_scheduler_and_controller_imports():
    _run_isolated(
        "import sys\n"
        "import jiuwenswarm.gateway.cron as cron\n"
        "assert 'jiuwenswarm.gateway.cron.scheduler' not in sys.modules\n"
        "assert 'jiuwenswarm.gateway.cron.controller' not in sys.modules\n"
        "assert 'jiuwenswarm.gateway.channel_manager' not in sys.modules\n"
        "assert cron.CronTargetChannel.WEB.value == 'web'\n"
        "assert 'jiuwenswarm.gateway.cron.scheduler' not in sys.modules\n"
    )


def test_channel_manager_defers_im_platform_imports():
    _run_isolated(
        "import sys\n"
        "import jiuwenswarm.gateway.channel_manager as cm\n"
        "telegram = 'jiuwenswarm.gateway.channel_manager.im_platforms.telegram.telegram_connect'\n"
        "assert telegram not in sys.modules\n"
        "from jiuwenswarm.gateway.channel_manager import BaseChannel\n"
        "assert BaseChannel is not None\n"
        "assert telegram not in sys.modules\n"
        "assert set(cm.__all__) <= set(dir(cm))\n"
    )


def test_runtime_tool_context_default_channel_matches_cron_enum():
    from jiuwenswarm.gateway.cron.models import CronTargetChannel
    from jiuwenswarm.server.runtime.agent_adapter.deep.runtime_tool_context import (
        _DEFAULT_CRON_CHANNEL_ID,
        _RuntimeCronToolContext,
    )

    assert _DEFAULT_CRON_CHANNEL_ID == CronTargetChannel.WEB.value == "web"
    context = _RuntimeCronToolContext("test")
    assert context._fallback_channel_id == "web"
