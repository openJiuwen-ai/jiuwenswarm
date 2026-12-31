# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Behavior-level tests for the frozen entry's ``python -c`` re-invocation.

test_desktop_electron_contract.py 只钉入口源码文本;本模块按
test_frozen_core_posix_command.py 的 bootstrap 手法在子进程里真实驱动冻结入口,
退出码保值、cwd 恢复、副作用发生与兜底留痕的回归会让这里变红,
即使全部字符串钉桩仍然匹配。
"""

import os
import subprocess
import sys
from pathlib import Path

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


def _run_frozen(
    tmp_path: Path, args: list[str], extra_env: dict[str, str] | None = None
) -> tuple[subprocess.CompletedProcess, Path, Path]:
    """Drive the frozen entry in a child process; return (result, caller_dir, data_dir)."""
    caller = tmp_path / "caller"
    caller.mkdir(parents=True, exist_ok=True)
    data_dir = tmp_path / "desktop-data"
    result = subprocess.run(
        [sys.executable, "-c", _FROZEN_BOOTSTRAP, str(_ENTRY), str(tmp_path / "bundle"), *args],
        cwd=caller,
        env={**os.environ, "JIUWENSWARM_DATA_DIR": str(data_dir), **(extra_env or {})},
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    return result, caller, data_dir


@pytest.mark.parametrize(
    ("code", "expected_code"),
    [
        ("import sys; sys.exit(3)", 3),
        ("import sys; sys.exit()", 0),
        ("pass", 0),
    ],
)
def test_system_exit_code_is_preserved(tmp_path: Path, code: str, expected_code: int) -> None:
    """SystemExit 经 BaseException 通道原样上抛,退出码与真实 ``python -c`` 一致。"""
    result, _, _ = _run_frozen(tmp_path, ["-u", "-c", code])
    assert result.returncode == expected_code, result.stderr


def test_inline_code_executes_with_visible_output(tmp_path: Path) -> None:
    """bash 工具冻结态假成功回归:代码串必须真实执行且 stdout 可见。"""
    result, _, _ = _run_frozen(tmp_path, ["-u", "-c", "print('inline-ran')"])
    assert result.returncode == 0, result.stderr
    assert "inline-ran" in result.stdout


def test_relative_side_effects_land_in_caller_cwd(tmp_path: Path) -> None:
    """重入代码的相对路径作用于调用方 cwd,而非冻结入口 chdir 的数据目录。"""
    code = "from pathlib import Path; Path('out.txt').write_text('x', encoding='utf-8')"
    result, caller, data_dir = _run_frozen(tmp_path, ["-u", "-c", code])
    assert result.returncode == 0, result.stderr
    assert (caller / "out.txt").is_file()
    assert not (data_dir / "out.txt").exists()


def test_inline_code_can_import_from_caller_cwd(tmp_path: Path) -> None:
    """真实 python -c 的 sys.path[0] 是 cwd:调用方目录的本地模块须可导入。"""
    caller = tmp_path / "caller"
    caller.mkdir(parents=True, exist_ok=True)
    (caller / "local_helper_mod.py").write_text("VALUE = 'imported-from-cwd'\n", encoding="utf-8")
    result, _, _ = _run_frozen(
        tmp_path, ["-u", "-c", "import local_helper_mod; print(local_helper_mod.VALUE)"]
    )
    assert result.returncode == 0, result.stderr
    assert "imported-from-cwd" in result.stdout


def test_inline_namespace_matches_python_c(tmp_path: Path) -> None:
    """命名空间六件套与真实 python -c 一致:无 __file__,__loader__ 为 BuiltinImporter。"""
    code = (
        "print(__name__, __doc__, __package__, __loader__, __spec__);"
        " assert '__file__' not in globals()"
    )
    result, _, _ = _run_frozen(tmp_path, ["-u", "-c", code])
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == (
        "__main__ None None <class '_frozen_importlib.BuiltinImporter'> None"
    )


def test_module_arg_is_not_hijacked_by_py_scan(tmp_path: Path) -> None:
    """python -m foo x.py 语义:x.py 是模块参数,不能被 .py 扫描劫持执行。"""
    caller = tmp_path / "caller"
    caller.mkdir(parents=True, exist_ok=True)
    (caller / "x.py").write_text("print('HIJACKED')\n", encoding="utf-8")
    result, _, _ = _run_frozen(tmp_path, ["-u", "-m", "json.tool", "--help", "x.py"])
    assert result.returncode == 0, result.stderr
    assert "HIJACKED" not in result.stdout
    assert "usage" in result.stdout.lower()


def test_str_system_exit_prints_to_stderr_and_returns_one(tmp_path: Path) -> None:
    result, _, _ = _run_frozen(tmp_path, ["-u", "-c", "import sys; sys.exit('boom-msg')"])
    assert result.returncode == 1, result.stderr
    assert "boom-msg" in result.stderr


def test_exception_returns_one_with_traceback(tmp_path: Path) -> None:
    result, _, _ = _run_frozen(tmp_path, ["-u", "-c", "raise ValueError('kaput')"])
    assert result.returncode == 1, result.stderr
    assert "ValueError" in result.stderr and "kaput" in result.stderr


def test_keyboard_interrupt_returns_130_not_swallowed(tmp_path: Path) -> None:
    """真实 python -c 中断退出 130;上抛会被 main() 吞成 0 假成功(行评 214873892)。"""
    result, _, _ = _run_frozen(tmp_path, ["-u", "-c", "raise KeyboardInterrupt"])
    assert result.returncode == 130, result.stderr
    assert "KeyboardInterrupt" in result.stderr


def test_module_keyboard_interrupt_returns_130(tmp_path: Path) -> None:
    """真实 python -m 中断退出 130;-m 路径同款假成功(CR-11864-R12-001)。"""
    mod = tmp_path / "kimod"
    mod.mkdir()
    (mod / "__init__.py").write_text("", encoding="utf-8")
    (mod / "__main__.py").write_text("raise KeyboardInterrupt\n", encoding="utf-8")
    result, _, _ = _run_frozen(tmp_path, ["-u", "-m", "kimod"], {"PYTHONPATH": str(tmp_path)})
    assert result.returncode == 130, result.stderr
    assert "KeyboardInterrupt" in result.stderr


def test_script_keyboard_interrupt_returns_130(tmp_path: Path) -> None:
    """真实 python script.py 中断退出 130;.py 路径同款假成功(CR-11864-R12-001)。"""
    caller = tmp_path / "caller"
    caller.mkdir(parents=True, exist_ok=True)
    (caller / "k.py").write_text("raise KeyboardInterrupt\n", encoding="utf-8")
    result, _, _ = _run_frozen(tmp_path, ["-u", "k.py"])
    assert result.returncode == 130, result.stderr
    assert "KeyboardInterrupt" in result.stderr


def test_interpreter_flags_are_stripped_before_dispatch(tmp_path: Path) -> None:
    """无操作开关(-u/-E/-s)先剥掉,-c 分支才能命中;否则落入兜底静默。"""
    result, _, _ = _run_frozen(tmp_path, ["-u", "-E", "-s", "-c", "print('flags-ok')"])
    assert result.returncode == 0, result.stderr
    assert "flags-ok" in result.stdout


def test_unrecognized_form_leaves_stderr_trace(tmp_path: Path) -> None:
    """未识别的重入形态退出码保持 0 兼容旧行为,但必须向 stderr 留痕。"""
    result, _, _ = _run_frozen(tmp_path, ["--bogus-reinvocation-flag"])
    assert result.returncode == 0, result.stderr
    assert "unhandled frozen re-invocation" in result.stderr
