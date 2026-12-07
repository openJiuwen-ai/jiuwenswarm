"""Smoke coverage for the SDK and protocol APIs required by meeting startup."""

import subprocess
import sys
from pathlib import Path


def test_installed_sdk_supports_worker_and_gateway_meeting_imports() -> None:
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "from jiuwenswarm.server.worker.execution_host import WorkerExecutionHost; "
            "from jiuwenswarm.extensions.meeting.gateway_binding import MeetingGatewayBinding; "
            "from openjiuwen.agent_teams.meeting import MeetingCoordinator, MeetingRoute, MeetingState; "
            "print('worker and gateway meeting imports ready')",
        ],
        cwd=Path(__file__).resolve().parents[2],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert "worker and gateway meeting imports ready" in result.stdout
