# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Exercise the frozen entry point's Core helper dispatch in a child process."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[3]
_ENTRY = _ROOT / "scripts" / "jiuwenswarm_exe_entry.py"
_CORE_HELPER = "core/sys_operation/_posix_command.py"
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

def test_spec_collects_core_posix_command_as_data() -> None:
    spec = (_ROOT / "scripts" / "jiuwenswarm.spec").read_text(encoding="utf-8")
    assert f'"openjiuwen", include_py_files=True, includes=["{_CORE_HELPER}"]' in spec
    assert "datas += _core_posix_helper_datas" in spec


@pytest.mark.skipif(os.name != "posix", reason="Core uses this helper on POSIX only")
@pytest.mark.parametrize(
    "case",
    ["exec", "relative-exec", "symlink-bundle", "missing", "outside-bundle", "traversal",
     "symlink-outside", "no-helper-path", "no-command"],
)
def test_frozen_core_posix_command(tmp_path: Path, case: str) -> None:
    bundle = tmp_path / "bundle"
    helper = bundle / "openjiuwen" / _CORE_HELPER
    helper.parent.mkdir(parents=True)
    if case != "missing":
        helper.write_text("import os, sys\nos.execv(sys.argv[1], sys.argv[1:])\n", encoding="utf-8")

    requested_helper = helper
    if case == "symlink-bundle":
        alias = tmp_path / "linked-bundle"
        alias.symlink_to(bundle, target_is_directory=True)
        requested_helper = alias / helper.relative_to(bundle)
    if case in {"outside-bundle", "traversal", "symlink-outside"}:
        outside = tmp_path / helper.name
        outside.write_text('raise SystemExit("unexpected helper execution")\n', encoding="utf-8")
        requested_helper = outside
        if case == "traversal":
            requested_helper = bundle / ".." / outside.name
        if case == "symlink-outside":
            requested_helper = bundle / outside.name
            requested_helper.symlink_to(outside)

    executable = "/bin/sh"
    if case == "relative-exec":
        (tmp_path / "bin").mkdir()
        (tmp_path / "bin/sh").symlink_to(executable)
        executable = "bin/sh"
    args = ["-I", "-S"]
    if case != "no-helper-path":
        args.append(str(requested_helper))
        if case != "no-command":
            args.extend([executable, "-c", "pwd -P; echo failed >&2; exit 7"])
    data_dir = tmp_path / "desktop-data"
    result = subprocess.run(
        [sys.executable, "-c", _FROZEN_BOOTSTRAP, str(_ENTRY), str(bundle), *args],
        cwd=tmp_path,
        env={**os.environ, "JIUWENSWARM_DATA_DIR": str(data_dir)},
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )

    assert not data_dir.exists()
    if case in {"exec", "relative-exec", "symlink-bundle"}:
        assert (result.returncode, result.stdout.strip(), result.stderr.strip()) == (
            7, str(tmp_path.resolve()), "failed",
        )
    else:
        assert result.returncode == 1
        assert "Core POSIX command helper" in result.stderr
