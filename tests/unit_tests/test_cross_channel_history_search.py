"""Exercise the bundled cross-channel history search command."""

import json
from pathlib import Path
import subprocess
import sys

import pytest


SCRIPT = (
    Path(__file__).resolve().parents[2]
    / "jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin/references/capabilities"
    / "cross-channel-history-retrieval/scripts/search_history.py"
)


@pytest.mark.parametrize("timestamp", [float("nan"), 10**400], ids=["nan", "oversized-integer"])
def test_invalid_numeric_timestamp_does_not_hide_valid_history(tmp_path: Path, timestamp: int | float) -> None:
    session = tmp_path / "web_chat"
    session.mkdir()
    records = [
        {"timestamp": timestamp, "content": "invalid record"},
        {"timestamp": 1704067200, "content": "first message"},
        {"timestamp": 1704067201000, "content": "second message"},
    ]
    (session / "history.json").write_text(json.dumps(records), encoding="utf-8")

    result = subprocess.run(
        [
            sys.executable, "-X", "utf8", str(SCRIPT),
            "--sessions-root", str(tmp_path), "--timezone", "UTC",
            "--start", "2024-01-01", "--end", "2024-01-01T00:00:01Z",
        ],
        capture_output=True,
        encoding="utf-8",
        timeout=30,
    )

    assert result.returncode == 0, result.stderr
    report = result.stderr
    assert "scanned_records=3" in report and "hit_count=2" in report
    assert "invalid record" not in report
    assert report.index("second message") < report.index("first message")
    assert "HISTORY_CONTEXT_BLOCK_END" in report
