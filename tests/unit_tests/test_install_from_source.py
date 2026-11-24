import runpy
import subprocess
import sys
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "install_from_source.py"


@pytest.mark.parametrize("use_uv", [False, True])
@pytest.mark.parametrize(
    ("python_status", "browser_status", "expected_status"),
    [(0, 0, 0), (5, 0, 5), (0, 7, 0), (0, OSError("could not start"), 0)],
)
def test_source_installer(use_uv, python_status, browser_status, expected_status, monkeypatch, capsys, tmp_path):
    calls = []

    def install(command, *, cwd):
        calls.append((command, cwd))
        if len(calls) == 1:
            return python_status
        if isinstance(browser_status, OSError):
            raise browser_status
        return browser_status

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(subprocess, "call", install)
    main = runpy.run_path(str(SCRIPT))["main"]

    assert main(["--use-uv"] if use_uv else []) == expected_status
    python_installer = (
        ["uv", "pip", "install", "--python", sys.executable]
        if use_uv else [sys.executable, "-m", "pip", "install"]
    )
    expected_calls = [([*python_installer, "-e", str(ROOT)], ROOT)]
    if python_status == 0:
        expected_calls.append(([sys.executable, str(ROOT / "scripts" / "install_ppt_rsi_browser.py")], ROOT))
    assert calls == expected_calls

    stderr = capsys.readouterr().err
    if python_status == 0 and browser_status:
        assert "PPT RSI is not ready" in stderr
        assert "python scripts/install_ppt_rsi_browser.py" in stderr
    else:
        assert not stderr
