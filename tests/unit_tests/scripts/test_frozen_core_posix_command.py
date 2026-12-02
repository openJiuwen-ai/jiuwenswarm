# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Exercise the frozen entry point's Core helper dispatch in a child process."""

import os
from pathlib import Path
import subprocess
import sys

import pytest

_ROOT = Path(__file__).resolve().parents[3]
_ENTRY = _ROOT / "scripts" / "jiuwenswarm_exe_entry.py"
_FROZEN_BOOTSTRAP = """
import runpy
import sys
from pathlib import Path

entry, sys._MEIPASS = sys.argv[1:3]
sys.frozen = True
sys.argv = [entry, *sys.argv[3:]]
sys.path.insert(0, str(Path(entry).parents[1]))
runpy.run_path(entry, run_name="__main__")
"""

pytestmark = pytest.mark.skipif(os.name != "posix", reason="Core uses this helper on POSIX only")


@pytest.mark.parametrize("case", ["exec", "relative-exec", "missing", "outside-bundle", "no-command"])
def test_frozen_core_posix_command(tmp_path: Path, case: str) -> None:
    bundle = tmp_path / "bundle"
    helper = bundle / "openjiuwen/core/sys_operation/_posix_command.py"
    helper.parent.mkdir(parents=True)
    if case == "outside-bundle":
        helper = tmp_path / helper.name
    if case != "missing":
        helper.write_text("import os, sys\nos.execv(sys.argv[1], sys.argv[1:])\n", encoding="utf-8")

    executable = "/bin/sh"
    if case == "relative-exec":
        (tmp_path / "bin").mkdir()
        (tmp_path / "bin/sh").symlink_to(executable)
        executable = "bin/sh"
    args = [] if case == "no-command" else [executable, "-c", "pwd -P; echo failed >&2; exit 7"]
    data_dir = tmp_path / "desktop-data"
    result = subprocess.run(
        [sys.executable, "-c", _FROZEN_BOOTSTRAP, str(_ENTRY), str(bundle), "-I", "-S", str(helper), *args],
        cwd=tmp_path,
        env={**os.environ, "JIUWENSWARM_DATA_DIR": str(data_dir)},
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )

    assert not data_dir.exists()
    if case in {"exec", "relative-exec"}:
        assert (result.returncode, result.stdout.strip(), result.stderr.strip()) == (7, str(tmp_path), "failed")
    else:
        assert result.returncode == 1
        assert "Core POSIX command helper" in result.stderr
