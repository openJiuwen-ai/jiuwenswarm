# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""文件选择器 Linux / macOS 对话框后端的参数拼装与输出处理。"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from agent_gateway.channel_manager.web import dialog_capture, tk_dialog
from jiuwenswarm.common.native_picker import file_picker


def _completed(returncode: int, stdout: str = "", stderr: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(
        args=["dialog"], returncode=returncode, stdout=stdout, stderr=stderr,
    )


def _capture(monkeypatch: pytest.MonkeyPatch, completed: subprocess.CompletedProcess[str]) -> list:
    calls: list = []

    def _run(command, **kwargs):
        normalized = {k: v for k, v in kwargs.items() if not (k == "deadline" and v is None)}
        calls.append((list(command), normalized))
        return completed

    monkeypatch.setattr(file_picker, "run_dialog_capture", _run)
    monkeypatch.setattr(dialog_capture, "run_dialog_capture", _run)
    return calls


def _expected_base(program: str, select_flag: str, initial_dir: str) -> list[str]:
    return [
        program,
        select_flag,
        f"--title={file_picker._DIALOG_TITLE}",
        f"--filename={initial_dir.rstrip(os.sep) + os.sep}",
        f"--file-filter={file_picker._zenity_file_filter()}",
    ]


@pytest.mark.parametrize("allow_multiple", [False, True])
def test_zenity_command_shape(monkeypatch, allow_multiple: bool) -> None:
    calls = _capture(monkeypatch, _completed(1))
    initial_dir = f"{os.sep}work{os.sep}"

    selected = file_picker._try_zenity_files(initial_dir=initial_dir, allow_multiple=allow_multiple)

    expected = _expected_base("zenity", "--file-selection", initial_dir)
    if allow_multiple:
        expected += ["--multiple", "--separator=\n"]
    assert selected is None
    assert calls == [(expected, {})]


@pytest.mark.parametrize("allow_multiple", [False, True])
def test_yad_command_shape(monkeypatch, allow_multiple: bool) -> None:
    calls = _capture(monkeypatch, _completed(1))
    initial_dir = f"{os.sep}work"

    selected = file_picker._try_yad_files(initial_dir=initial_dir, allow_multiple=allow_multiple)

    expected = _expected_base("yad", "--file", initial_dir)
    if allow_multiple:
        expected.append("--multiple")
    assert selected is None
    assert calls == [(expected, {})]


def test_zenity_selection_is_normalized_and_blank_lines_are_dropped(monkeypatch, tmp_path: Path) -> None:
    first = tmp_path / "one.txt"
    second = tmp_path / "two.txt"
    first.write_text("1", encoding="utf-8")
    second.write_text("2", encoding="utf-8")
    _capture(monkeypatch, _completed(0, stdout=f'  {first}{os.sep}\n\n   \n"{second}"\n'))

    selected = file_picker._try_zenity_files(initial_dir=str(tmp_path), allow_multiple=True)

    assert selected == [str(first.resolve()), str(second.resolve())]


@pytest.mark.parametrize("func_name", [
    "_try_zenity_files",
    "_try_yad_files",
])
def test_empty_stdout_is_treated_as_no_selection(monkeypatch, func_name: str) -> None:
    _capture(monkeypatch, _completed(0, stdout="\n \n"))

    func = getattr(file_picker, func_name)
    assert func(initial_dir=os.getcwd(), allow_multiple=False) is None


def test_tkinter_subprocess_empty_json_selection_returns_none(monkeypatch) -> None:
    _capture(monkeypatch, _completed(0, stdout='{"cancelled": true, "paths": []}'))

    assert file_picker._try_tkinter_subprocess_files(
        initial_dir=os.getcwd(), allow_multiple=False,
    ) is None


@pytest.mark.parametrize("func_name", [
    "_try_zenity_files",
    "_try_kdialog_files",
    "_try_yad_files",
])
def test_cancel_returns_none(monkeypatch, func_name: str) -> None:
    _capture(monkeypatch, _completed(1, stdout="ignored"))

    func = getattr(file_picker, func_name)
    assert func(initial_dir=os.getcwd(), allow_multiple=True) is None


@pytest.mark.parametrize(("func_name", "label"), [
    ("_try_zenity_files", "zenity failed"),
    ("_try_kdialog_files", "kdialog failed"),
    ("_try_yad_files", "yad failed"),
    ("_try_tkinter_subprocess_files", "tkinter subprocess unavailable"),
])
def test_backend_failure_raises_its_own_label(monkeypatch, func_name: str, label: str) -> None:
    _capture(monkeypatch, _completed(2, stderr=""))

    func = getattr(file_picker, func_name)
    with pytest.raises(RuntimeError, match=label):
        func(initial_dir=os.getcwd(), allow_multiple=False)


def test_yad_splits_a_pipe_separated_single_line(monkeypatch, tmp_path: Path) -> None:
    first = tmp_path / "one.txt"
    second = tmp_path / "two.txt"
    first.write_text("1", encoding="utf-8")
    second.write_text("2", encoding="utf-8")
    _capture(monkeypatch, _completed(0, stdout=f"{first}|{second}\n"))

    selected = file_picker._try_yad_files(initial_dir=str(tmp_path), allow_multiple=True)

    assert selected == [str(first.resolve()), str(second.resolve())]


def test_kdialog_keeps_its_own_argument_shape(monkeypatch) -> None:
    calls = _capture(monkeypatch, _completed(1))
    initial_dir = f"{os.sep}work"
    patterns = " ".join(f"*{ext}" for ext in file_picker.ATTACHMENT_DIALOG_EXTENSIONS)

    selected = file_picker._try_kdialog_files(initial_dir=initial_dir, allow_multiple=True)

    assert selected is None
    assert calls == [(
        [
            "kdialog",
            "--getopenfilename",
            initial_dir,
            "--title",
            file_picker._DIALOG_TITLE,
            "--multiple",
            f"{patterns}|Allowed files",
        ],
        {},
    )]


def test_kdialog_prefers_newline_separated_output(monkeypatch, tmp_path: Path) -> None:
    first = tmp_path / "one.txt"
    second = tmp_path / "two.txt"
    first.write_text("1", encoding="utf-8")
    second.write_text("2", encoding="utf-8")
    _capture(monkeypatch, _completed(0, stdout=f"{first}\n{second}\n"))

    selected = file_picker._try_kdialog_files(initial_dir=str(tmp_path), allow_multiple=True)

    assert selected == [str(first.resolve()), str(second.resolve())]


def test_macos_stdout_is_normalized(monkeypatch, tmp_path: Path) -> None:
    target = tmp_path / "picked.txt"
    target.write_text("x", encoding="utf-8")
    calls: list = []

    def _osascript(scripts, *, picker_label, **kwargs):
        calls.append((scripts, picker_label))
        return f"{target}\n\n"

    monkeypatch.setattr(file_picker, "run_osascript_dialog", _osascript)

    selected = file_picker._select_files_macos(initial_dir=str(tmp_path), allow_multiple=True)

    assert selected == [str(target.resolve())]
    assert calls[0][1] == "file picker"
    assert "with multiple selections allowed" in calls[0][0][0]


def test_macos_cancel_returns_none(monkeypatch) -> None:
    monkeypatch.setattr(
        file_picker, "run_osascript_dialog",
        lambda scripts, *, picker_label, **kwargs: None,
    )

    assert file_picker._select_files_macos(initial_dir=os.getcwd(), allow_multiple=False) is None


def test_macos_scripts_escape_title_and_initial_dir(monkeypatch) -> None:
    from agent_gateway.channel_manager.web import directory_picker

    captured: list[tuple[str, ...]] = []

    def _fake_osascript(scripts, *, picker_label, **kwargs):
        captured.append(tuple(scripts))
        return None

    monkeypatch.setattr(directory_picker, "run_osascript_dialog", _fake_osascript)
    monkeypatch.setattr(file_picker, "run_osascript_dialog", _fake_osascript)
    raw_dir = '/tmp/a"b\\c'
    escaped_dir = 'POSIX file "/tmp/a\\"b\\\\c"'
    raw_title = 'x" & (do shell script "id") & "'
    escaped_prompt = 'with prompt "x\\" & (do shell script \\"id\\") & \\""'

    directory_picker._select_file_macos(raw_dir, raw_title)
    directory_picker._select_directory_macos(raw_dir)
    file_picker._select_files_macos(initial_dir=raw_dir, allow_multiple=False)

    assert len(captured) == 3
    for script_with_default, script_plain in captured:
        assert escaped_dir in script_with_default
        assert "POSIX file" not in script_plain
        assert raw_dir not in script_with_default
    for script in captured[0]:
        assert escaped_prompt in script
        assert raw_title not in script


def test_tkinter_subprocess_forwards_env_and_normalizes(monkeypatch, tmp_path: Path) -> None:
    target = tmp_path / "picked.txt"
    target.write_text("x", encoding="utf-8")
    calls = _capture(
        monkeypatch,
        _completed(0, stdout=json.dumps({"cancelled": False, "paths": [str(target)]})),
    )

    selected = file_picker._try_tkinter_subprocess_files(
        initial_dir=str(tmp_path), allow_multiple=True,
    )

    assert selected == [str(target.resolve())]
    command, kwargs = calls[0]
    assert command[:3] == [
        file_picker.sys.executable, "-m", "agent_gateway.channel_manager.web.tk_dialog",
    ]
    payload = json.loads(kwargs["env"][tk_dialog.REQUEST_ENV_KEY])
    assert payload["mode"] == "attachments"
    assert payload["initial_dir"] == str(tmp_path)
    assert payload["allow_multiple"] is True
    assert kwargs["env"]["PYTHONIOENCODING"] == "utf-8"


def test_tkinter_subprocess_uses_shared_deadline(monkeypatch) -> None:
    deadline = file_picker.DialogDeadline(10.0)
    calls = _capture(monkeypatch, _completed(0, stdout='{"cancelled": true, "paths": []}'))

    file_picker._try_tkinter_subprocess_files(
        initial_dir=os.getcwd(), allow_multiple=False, deadline=deadline,
    )

    assert calls[0][1]["deadline"] is deadline


def test_capture_errors_propagate(monkeypatch) -> None:
    def _run(command, **kwargs):
        raise subprocess.TimeoutExpired(cmd=command, timeout=1)

    monkeypatch.setattr(file_picker, "run_dialog_capture", _run)

    with pytest.raises(subprocess.TimeoutExpired):
        file_picker._try_zenity_files(initial_dir=os.getcwd(), allow_multiple=False)


def test_linux_chain_uses_the_first_available_backend(monkeypatch) -> None:
    calls = _capture(monkeypatch, _completed(1))
    monkeypatch.setattr(
        file_picker.shutil,
        "which",
        lambda binary: "/usr/bin/yad" if binary == "yad" else None,
    )

    selected = file_picker._select_files_linux(initial_dir=f"{os.sep}work", allow_multiple=False)

    assert selected is None
    assert calls[0][0][0] == "yad"


def test_linux_chain_falls_back_to_the_tkinter_subprocess(monkeypatch) -> None:
    calls = _capture(
        monkeypatch,
        _completed(0, stdout='{"cancelled": true, "paths": []}'),
    )
    monkeypatch.setattr(file_picker.shutil, "which", lambda binary: None)

    selected = file_picker._select_files_linux(initial_dir=f"{os.sep}work", allow_multiple=False)

    assert selected is None
    assert calls[0][0][:3] == [
        file_picker.sys.executable, "-m", "agent_gateway.channel_manager.web.tk_dialog",
    ]


def test_linux_chain_reports_the_failing_backends(monkeypatch) -> None:
    def _run(command, **kwargs):
        raise RuntimeError("display missing")

    monkeypatch.setattr(file_picker, "run_dialog_capture", _run)
    monkeypatch.setattr(dialog_capture, "run_dialog_capture", _run)
    monkeypatch.setattr(file_picker.shutil, "which", lambda binary: f"/usr/bin/{binary}")

    with pytest.raises(RuntimeError, match="file picker unavailable on Linux"):
        file_picker._select_files_linux(initial_dir=f"{os.sep}work", allow_multiple=False)
