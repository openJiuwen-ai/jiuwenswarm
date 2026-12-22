"""Cold-start import budget tests for the sandbox launcher and daemon."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from jiuwenbox.models.policy import SecurityPolicy
from jiuwenbox.supervisor.landlock import encode_landlock_payload
from jiuwenbox.supervisor.landlock_launcher import _decode_payload

_SRC_ROOT = Path(__file__).resolve().parents[2] / "src"
_DAEMON_SOURCE = (
    Path(__file__).resolve().parents[2]
    / "src"
    / "jiuwenbox"
    / "supervisor"
    / "sandbox_daemon.py"
)


def test_legacy_json_base64_payload_still_decodes() -> None:
    policy = SecurityPolicy()
    decoded = _decode_payload(encode_landlock_payload(policy))
    assert decoded["compatibility"] == policy.landlock.compatibility
    assert "/proc" in decoded["read_only"]
    assert "/dev" in decoded["read_write"]


def test_launcher_and_daemon_defer_heavy_imports_until_after_ready() -> None:
    script = f"""
import sys
sys.path.insert(0, {str(_SRC_ROOT)!r})
from jiuwenbox.supervisor import landlock_launcher  # noqa: F401
heavy = ("logging", "json", "base64", "dataclasses", "typing", "contextlib", "datetime")
loaded = [name for name in heavy if name in sys.modules]
assert not loaded, loaded
code = compile(open({str(_DAEMON_SOURCE)!r}, "rb").read(), "sandbox-daemon.py", "exec")
globals_dict = {{"__name__": "deferred_probe", "__file__": "sandbox-daemon.py"}}
exec(code, globals_dict)
loaded = [name for name in heavy if name in sys.modules]
assert not loaded, loaded
print("ok")
"""
    result = subprocess.run(
        [sys.executable, "-S", "-c", script],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ok"


def test_fastpath_resident_modules_cover_worker_transitive_deps() -> None:
    script = f"""
import sys
sys.path.insert(0, {str(_SRC_ROOT)!r})
code = compile(open({str(_DAEMON_SOURCE)!r}, "rb").read(), "sandbox-daemon.py", "exec")
globals_dict = {{"__name__": "deferred_probe", "__file__": "sandbox-daemon.py"}}
exec(code, globals_dict)
required = {{
    "re", "_sre", "enum", "functools", "collections", "itertools",
    "keyword", "operator", "heapq", "bisect", "linecache", "token",
    "tokenize", "_tokenize", "string", "textwrap", "warnings", "weakref",
    "copyreg", "contextlib", "types", "traceback", "json", "_json",
    "importlib",
}}
missing = sorted(required - globals_dict["_FASTPATH_RESIDENT_MODULES"])
assert not missing, missing
print("ok")
"""
    result = subprocess.run(
        [sys.executable, "-S", "-c", script],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ok"



def test_worker_sets_script_sys_path_before_importlib(tmp_path) -> None:
    workdir = tmp_path
    (workdir / "importlib.py").write_text(
        "raise RuntimeError('workdir importlib shadow loaded')\n",
        encoding="utf-8",
    )
    script_dir = workdir / "sub"
    script_dir.mkdir()
    (script_dir / "ok.py").write_text("print('script-ok')\n", encoding="utf-8")
    driver = f"""
import sys
sys.path.append({str(_SRC_ROOT)!r})
from jiuwenbox.supervisor import sandbox_daemon
namespace = {{"__name__": "worker_probe", "__file__": "sandbox-daemon-worker.py"}}
exec(compile(sandbox_daemon.FORKSERVER_WORKER_SOURCE, "<worker>", "exec"), namespace)
namespace["_exec_script_in_child"]({{
    "path": {str(script_dir / "ok.py")!r},
    "argv": ["sub/ok.py"],
    "dir": {str(script_dir)!r},
    "interp_name": "python3",
    "env_extra": {{}},
}})
print("driver-ok")
"""
    result = subprocess.run(
        [sys.executable, "-S", "-c", driver],
        cwd=workdir,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "script-ok" in result.stdout
    assert "driver-ok" in result.stdout
