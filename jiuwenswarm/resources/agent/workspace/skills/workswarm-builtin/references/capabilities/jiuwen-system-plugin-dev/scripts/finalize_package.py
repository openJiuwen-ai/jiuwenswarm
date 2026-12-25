"""Build one system plugin ZIP and run its focused tests before delivery."""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import sys
import tempfile
from pathlib import Path
from typing import TextIO
from unittest.mock import patch

from build_package import build_package, package_paths
from run_tests import main as run_tests

ZIP_ENV = "JIUWEN_SYSTEM_PLUGIN_ZIP"
SOURCE_ENV = "JIUWEN_SYSTEM_PLUGIN_SOURCE"
SKILL_ENV = "JIUWEN_SYSTEM_PLUGIN_SKILL_ROOT"
UI_SLOT_ENV = "JIUWEN_SYSTEM_PLUGIN_UI_SLOT"
UI_TEXT_ENV = "JIUWEN_SYSTEM_PLUGIN_UI_TEXT"
UI_ROOT_ENV = "JIUWEN_SYSTEM_PLUGIN_UI_ROOT"
UI_ACTION_ENV = "JIUWEN_SYSTEM_PLUGIN_UI_ACTION"
SKILL_ROOT = Path(__file__).resolve().parent.parent
UI_CHECK = SKILL_ROOT / "scripts" / "checks" / "test_ui_ready.py"


def _emit(stream: TextIO, message: str, *, level: int = logging.INFO) -> None:
    """Write one stable UTF-8 friendly line without host logger configuration."""
    handler = logging.StreamHandler(stream)
    handler.setFormatter(logging.Formatter("%(message)s"))
    record = logging.LogRecord(__name__, level, __file__, 0, message, (), None)
    try:
        handler.emit(record)
    finally:
        handler.close()


def _temporary_zip(output: Path) -> Path:
    """Reserve a short-lived path next to the final artifact for atomic delivery."""
    output.parent.mkdir(parents=True, exist_ok=True)
    descriptor, name = tempfile.mkstemp(prefix=".extension-validation-", suffix=".zip", dir=output.parent)
    os.close(descriptor)
    path = Path(name)
    path.unlink()
    return path


def _archive_digest(archive: Path) -> bytes:
    with archive.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").digest()


def _ui_data(value: str) -> dict[str, object]:
    """Validate user input before building the archive."""
    data = json.loads(value)
    if not isinstance(data, dict):
        raise argparse.ArgumentTypeError("--ui-data 必须是 JSON 对象")
    return data


def main(argv: list[str] | None = None) -> int:
    """Build a temporary ZIP, run plugin-owned tests once, then publish it unchanged."""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")

    parser = argparse.ArgumentParser(description="测试系统插件的最终 ZIP，并在通过后生成交付文件")
    parser.add_argument("source", type=Path, help="系统插件源码目录")
    parser.add_argument("output", type=Path, help="源码目录之外的最终 ZIP")
    parser.add_argument("tests", type=Path, nargs="*", help="本系统插件的测试目录或测试文件")
    parser.add_argument("--ui-slot", help="预期收到渲染结果的会话槽位")
    expectation = parser.add_mutually_exclusive_group()
    expectation.add_argument("--ui-text", help="根组件为 Text 时的完整文案")
    expectation.add_argument("--ui-root", help="预期根组件类型，如 Box 或 Panel")
    parser.add_argument(
        "--ui-action", nargs=3, metavar=("SLOT", "EVENT", "ID"),
        help="检查结果前，触发指定槽位中控件声明的一次操作",
    )
    parser.add_argument("--ui-data", type=_ui_data, help="操作输入，JSON 对象，默认 {}")
    parser.add_argument("--force", action="store_true", help="通过全部验证后覆盖已有最终 ZIP")
    arguments = parser.parse_intermixed_args(argv)

    try:
        source, output = package_paths(arguments.source, arguments.output, overwrite=arguments.force)
    except (OSError, ValueError) as error:
        parser.error(str(error))
    tests = [path.expanduser().resolve() for path in arguments.tests]
    action = arguments.ui_action
    if arguments.ui_data is not None and not action:
        parser.error("--ui-data 需配合 --ui-action")
    if action and not all(part.strip() for part in action):
        parser.error("--ui-action 的槽位、事件名和动作 ID 不能为空")
    expected = arguments.ui_text if arguments.ui_text is not None else arguments.ui_root
    check_ui = arguments.ui_slot is not None or expected is not None or action is not None
    if check_ui:
        if not (arguments.ui_slot or "").strip() or not (expected or "").strip():
            parser.error("--ui-slot 需配合 --ui-text 或 --ui-root，且参数不能为空")
        tests.insert(0, UI_CHECK)
    if not tests:
        parser.error("请指定测试路径或会话界面检查参数。仅检查结构时使用 build_package.py")
    missing = [str(path) for path in tests if not path.exists()]
    if missing:
        parser.error(f"测试路径不存在：{', '.join(missing)}")

    temporary = _temporary_zip(output)
    environment = {
        ZIP_ENV: str(temporary),
        SOURCE_ENV: str(source),
        SKILL_ENV: str(SKILL_ROOT),
        UI_SLOT_ENV: arguments.ui_slot or "",
        UI_TEXT_ENV: arguments.ui_text or "",
        UI_ROOT_ENV: arguments.ui_root or "",
        UI_ACTION_ENV: json.dumps([*action, arguments.ui_data or {}]) if action else "",
    }
    try:
        build_package(source, temporary)
        digest = _archive_digest(temporary)
        with patch.dict(os.environ, environment):
            result = run_tests([str(path) for path in tests], require_all=True)
        if result != 0:
            _emit(sys.stderr, "系统插件测试失败，未生成最终 ZIP。", level=logging.ERROR)
            return result
        if temporary.is_symlink() or _archive_digest(temporary) != digest:
            raise ValueError("测试期间 ZIP 发生变化，请重新打包验证")
        os.replace(temporary, output)
        validated = ["core_manifest", "entry_paths", "zip_layout"]
        if check_ui:
            validated.append("ui_ready")
        if action:
            validated.append("ui_action")
        if arguments.tests:
            validated.append("plugin_tests")
        _emit(sys.stdout, json.dumps({
            "zip": str(output),
            "tests": [str(path) for path in tests],
            "validated": validated,
        }, ensure_ascii=False))
        return 0
    except Exception as error:
        _emit(sys.stderr, f"最终验证失败：{error}", level=logging.ERROR)
        return 1
    finally:
        if temporary.exists():
            temporary.unlink()


if __name__ == "__main__":
    raise SystemExit(main())
