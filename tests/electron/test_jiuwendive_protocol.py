"""Exercise the worker protocol and platform name resolution without a live desktop."""

from __future__ import annotations

import base64
import sys
from importlib.util import find_spec
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest

HAS_OPENSKYDIVE = find_spec("openskydive") is not None
pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not HAS_OPENSKYDIVE, reason="Requires the optional Open Skydive runtime"),
]

if HAS_OPENSKYDIVE:
    from openskydive.commands import Command, parse_line
    from openskydive.safety import KillSwitch

    from jiuwenswarm.channels.desktop.electron import jiuwendive_worker as worker


def test_worker_flushes_each_status_before_reading_another_command() -> None:
    output = Mock()
    worker.write_status(output, "ready")
    worker.write_status(output, '{"question":"请选择"}')
    assert output.method_calls == [
        call.write("ready\n"),
        call.flush(),
        call.write('{"question":"请选择"}\n'),
        call.flush(),
    ]


@pytest.mark.parametrize("tail", [b"", b"broken\n", b"42", b"0" * 65536 + b"\n"])
def test_invalid_or_incomplete_input_stops_the_session(tail: bytes) -> None:
    stream = BytesIO(b'{"listening":true}\n' + tail)
    accept = Mock()
    stop = Mock()
    worker.read_commands(stream, accept, stop)
    accept.assert_called_once_with({"listening": True})
    stop.assert_called_once_with()
    assert stream.closed


@pytest.mark.parametrize(("spoken", "label"), [
    ("chrome", "google chrome"),
    ("ms excel", "excel"),
    ("vs code", "visual studio code"),
    ("企业微信", "企业微信"),
])
def test_shortcut_resolution_has_no_launch_side_effect(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, spoken: str, label: str,
) -> None:
    from openskydive.act import windows

    start = Mock()
    monkeypatch.setattr(windows, "os", SimpleNamespace(environ={"APPDATA": str(tmp_path)}, startfile=start))
    menu = tmp_path / "Microsoft" / "Windows" / "Start Menu" / "Programs"
    menu.mkdir(parents=True)
    shortcut = menu / f"{label}.lnk"
    shortcut.touch()
    launch = worker.windows_launcher(spoken)
    start.assert_not_called()
    launch()
    start.assert_called_once_with(str(shortcut))


def test_unidentified_foreground_window_rejects_input_before_ui_query(monkeypatch: pytest.MonkeyPatch) -> None:
    automation = Mock()
    monkeypatch.setattr(worker, "windows_automation", lambda: automation)
    monkeypatch.setitem(sys.modules, "win32gui", Mock(GetForegroundWindow=Mock(return_value=0)))
    processes = Mock()
    monkeypatch.setitem(sys.modules, "win32process", processes)
    assert worker.windows_focus().secure
    automation.GetFocusedElement.assert_not_called()
    processes.GetWindowThreadProcessId.assert_not_called()


@pytest.mark.parametrize("speech", [
    "停止录制，保存文件", "打开应用，停止播放音乐。", "Stop recording, save the file.", "Search for bus stops.",
])
def test_stop_inside_a_task_does_not_cancel_the_session(speech: str) -> None:
    assert not worker.stop_requested(speech)


def test_streaming_asr_bounds_quiet_lead_in_and_keeps_soft_onset_and_pauses(monkeypatch: pytest.MonkeyPatch) -> None:
    np = pytest.importorskip("numpy")
    recognizer = Mock()
    recognizer.create_stream.side_effect = Mock
    recognizer.is_ready.return_value = False
    recognizer.get_result.return_value = "识别结果"
    model = SimpleNamespace(from_paraformer=Mock(return_value=recognizer))
    monkeypatch.setitem(sys.modules, "sherpa_onnx", SimpleNamespace(OnlineRecognizer=model))
    transcriber = worker.LocalTranscriber(Path("unused"))

    def feed(samples: list[int], final: bool = False) -> str:
        data = np.asarray(samples, dtype="<i2").tobytes()
        return transcriber.decode(base64.b64encode(data).decode("ascii"), final)

    first = transcriber.stream
    assert feed([8, -8] * 8000 + [12, -10]) == ""
    first.accept_waveform.assert_not_called()
    assert feed([16, -16, -32768, 500]) == "识别结果"
    rate, wave = first.accept_waveform.call_args.args
    assert rate == 16000 and len(wave) == 2560 + 2
    assert not np.any(wave[:-322])
    np.testing.assert_array_equal(wave[-6:] * 32768, [12, -10, 16, -16, -32768, 500])
    assert feed([0, 8, -8, 0], final=True) == "识别结果"
    np.testing.assert_array_equal(first.accept_waveform.call_args_list[1].args[1] * 32768, [0, 8, -8, 0])
    first.input_finished.assert_called_once()

    following = transcriber.stream
    assert following is not first
    assert feed([8, -8] * 1000, final=True) == ""
    following.accept_waveform.assert_not_called()
    assert feed([24, 500]) == "识别结果"
    _, wave = following.accept_waveform.call_args.args
    assert len(wave) == 2562 and not np.any(wave[:2560])


@pytest.mark.parametrize("spelling", ["return", "enter", "Return"])
def test_upstream_normalizes_submit_key_to_one_return(spelling: str) -> None:
    command = parse_line(f"press {spelling}", width=160, height=100)
    assert isinstance(command, Command)
    assert command.args["keys"] == ["return"]


async def test_mac_activation_requires_unambiguous_foreground_app(monkeypatch: pytest.MonkeyPatch) -> None:
    workspace = Mock()
    app_kit = Mock(NSApplicationActivateIgnoringOtherApps=1)
    app_kit.NSWorkspace.sharedWorkspace.return_value = workspace
    monkeypatch.setitem(sys.modules, "AppKit", app_kit)
    foundation = Mock()
    run_loop = foundation.NSRunLoop.currentRunLoop.return_value
    monkeypatch.setitem(sys.modules, "Foundation", foundation)
    editor = Mock()
    editor.bundleURL.return_value.path.return_value = "/Applications/TextEdit.app"
    editor.localizedName.return_value = "文本编辑"
    missing_path = Mock()
    missing_path.bundleURL.return_value.path.return_value = None
    workspace.runningApplications.return_value = [missing_path, editor, editor]
    assert not await worker.activate_app("TextEdit", KillSwitch())
    assert not await worker.activate_app("/Applications/TextEdit.app", KillSwitch())
    editor.activateWithOptions_.assert_not_called()
    workspace.launchApplication_.assert_not_called()
    workspace.runningApplications.return_value = [missing_path, editor]
    workspace.frontmostApplication.side_effect = [None, editor]
    assert await worker.activate_app("文本编辑", KillSwitch())
    editor.activateWithOptions_.assert_called_once()
    assert run_loop.runUntilDate_.call_count == 2
    kill = KillSwitch()
    run_loop.runUntilDate_.side_effect = lambda date: kill.trigger("interrupted")
    workspace.frontmostApplication.side_effect = [editor]
    assert not await worker.activate_app("TextEdit", kill)
