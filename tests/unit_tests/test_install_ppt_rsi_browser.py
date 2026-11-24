import runpy
import subprocess
import sys
from pathlib import Path

import pytest


SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "install_ppt_rsi_browser.py"


@pytest.mark.parametrize("installer_status", [0, 7])
def test_browser_install_uses_current_python_and_propagates_status(
    installer_status, monkeypatch, tmp_path
):
    monkeypatch.chdir(tmp_path)
    calls = []

    def install(command):
        calls.append(command)
        return installer_status

    monkeypatch.setattr(subprocess, "call", install)
    with pytest.raises(SystemExit) as result:
        runpy.run_path(str(SCRIPT), run_name="__main__")

    assert calls == [[sys.executable, "-m", "playwright", "install", "--only-shell", "chromium"]]
    assert result.value.code == installer_status
    assert not list(tmp_path.iterdir())
