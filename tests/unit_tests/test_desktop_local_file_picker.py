import inspect
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

pytest.importorskip("webview")

from jiuwenswarm.channels.desktop import desktop_app


def _runtime() -> desktop_app.DesktopRuntime:
    return desktop_app.DesktopRuntime(
        frontend_host="127.0.0.1",
        ports={
            "app": 19001,
            "web": 19000,
            "frontend": 5173,
            "tui": 19002,
            "third_party": 19003,
        },
    )


def test_describe_local_file_document(tmp_path: Path):
    path = tmp_path / "notes.txt"
    path.write_text("hello", encoding="utf-8")

    item = desktop_app.DesktopRuntime._describe_local_file(path)

    assert item is not None
    assert item["kind"] == "document"
    assert item["filename"] == "notes.txt"
    assert item["path"] == str(path.resolve())
    assert item["size"] == 5
    assert item["base64"] == "aGVsbG8="
    assert "error" not in item


def test_describe_local_file_image_includes_base64(tmp_path: Path):
    path = tmp_path / "pic.png"
    # Minimal valid-enough bytes for base64 packaging (not a real PNG decode check).
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + b"x" * 16)

    item = desktop_app.DesktopRuntime._describe_local_file(path)

    assert item is not None
    assert item["kind"] == "image"
    assert item["filename"] == "pic.png"
    assert item["base64"]
    assert "error" not in item


def test_describe_local_file_webp_mime_without_stdlib_mapping(tmp_path: Path, monkeypatch):
    from jiuwenswarm.channels.desktop import picker_dir_state

    import mimetypes
    monkeypatch.setattr(mimetypes, "guess_type", lambda _filename: (None, None))
    path = tmp_path / "sample.webp"
    path.write_bytes(b"RIFF\x1a\x00\x00\x00WEBP" + b"x" * 8)

    item = desktop_app.DesktopRuntime._describe_local_file(path)

    assert item is not None
    assert item["kind"] == "image"
    assert item["mime_type"] == "image/webp"
    assert item["base64"]
    assert "error" not in item


def test_describe_local_file_forbidden_extension(tmp_path: Path):
    path = tmp_path / "setup.exe"
    path.write_bytes(b"MZ")

    item = desktop_app.DesktopRuntime._describe_local_file(path)

    assert item is not None
    assert item["kind"] == "document"
    assert item["error"] == "forbidden"


def test_attachment_open_file_types_excludes_blacklist():
    file_types = desktop_app.attachment_open_file_types()
    assert len(file_types) == 1
    filter_text = file_types[0]
    assert filter_text.startswith("Allowed files (")
    assert "*.*" not in filter_text
    assert "*.txt" in filter_text
    assert "*.png" in filter_text
    for ext in (".exe", ".dll", ".msi", ".bat", ".ps1", ".dmg", ".app"):
        assert f"*{ext}" not in filter_text
    for ext in desktop_app.FORBIDDEN_DOCUMENT_EXTENSIONS:
        assert f"*{ext}" not in filter_text


def test_select_local_files_uses_allowed_file_types(monkeypatch, tmp_path: Path):
    from jiuwenswarm.channels.desktop import picker_dir_state

    monkeypatch.setattr(
        desktop_app.webview,
        "FileDialog",
        SimpleNamespace(OPEN="open"),
        raising=False,
    )
    runtime = _runtime()
    doc = tmp_path / "a.md"
    doc.write_text("# hi", encoding="utf-8")
    captured: dict[str, object] = {}
    monkeypatch.setattr(picker_dir_state, "_last_dir_state_path", lambda: tmp_path / "last_file_picker_dir.txt")

    class FakeWindow:
        def create_file_dialog(self, *args, **kwargs):
            captured["file_types"] = kwargs.get("file_types")
            captured["directory"] = kwargs.get("directory")
            return [str(doc)]

    runtime.window = FakeWindow()
    results = runtime.select_local_files(allow_multiple=True)

    assert len(results) == 1
    assert results[0]["filename"] == "a.md"
    assert captured["file_types"] == desktop_app.attachment_open_file_types()
    # First open with no memory → user home; selection remembers the file's parent.
    assert captured["directory"] == str(Path.home())
    assert picker_dir_state.get_last_file_picker_dir() == str(tmp_path.resolve())

    # Next open should start in the remembered directory.
    captured.clear()
    runtime.select_local_files(allow_multiple=True)
    assert captured["directory"] == str(tmp_path.resolve())


def test_window_api_select_local_files_delegates(monkeypatch, tmp_path: Path):
    runtime = _runtime()
    called = {}

    def fake_select(allow_multiple: bool = True, initial_dir: str | None = None):
        called["allow_multiple"] = allow_multiple
        called["initial_dir"] = initial_dir
        return [{"path": str(tmp_path / "x.txt"), "filename": "x.txt", "kind": "document"}]

    monkeypatch.setattr(runtime, "select_local_files", fake_select)
    api = desktop_app._WindowApi(runtime)

    out = api.select_local_files(False)

    assert called["allow_multiple"] is False
    assert called["initial_dir"] is None
    assert out[0]["filename"] == "x.txt"

    picker = Mock(return_value=None)
    monkeypatch.setattr(runtime, "select_local_file_path", picker)
    # pywebview strips the receiver before exposing the zero-argument method to JavaScript.
    assert inspect.ismethod(api.supports_file_dialog_extensions)
    assert inspect.getfullargspec(api.supports_file_dialog_extensions).args[1:] == []
    assert api.supports_file_dialog_extensions()
    assert api.select_local_file_path("agent", "Select CLI") is None
    picker.assert_called_once_with(initial_path="agent", title="Select CLI")
    assert api.select_local_file_path("data", "Import", ["csv"]) is None
    picker.assert_called_with(initial_path="data", title="Import", extensions=["csv"])


@pytest.mark.parametrize("platform", ["win32", "darwin", "linux"])
def test_single_file_picker_keeps_directory_and_resets_filters(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    platform: str,
) -> None:
    runtime = _runtime()
    data = tmp_path / "data.csv"
    data.mkdir()
    sheet = data / "Report.XLSX"
    sheet.touch()
    cli = data / "agent.cmd"
    cli.touch()
    dialog = Mock(side_effect=[(str(sheet),), str(cli), None])
    runtime.window = SimpleNamespace(create_file_dialog=dialog)
    monkeypatch.setattr(desktop_app, "sys", SimpleNamespace(platform=platform))

    picked = runtime.select_local_file_path(str(data), "Import", [".XLSX", "csv ", ".Csv"])
    assert picked == str(sheet.resolve())
    patterns = "*.xlsx;*.csv;*.XLSX;*.CSV" if platform == "linux" else "*.xlsx;*.csv"
    dialog.assert_called_once_with(
        desktop_app.webview.FileDialog.OPEN,
        directory=str(data),
        allow_multiple=False,
        file_types=(f"Allowed files ({patterns})",),
    )

    assert runtime.select_local_file_path(str(cli), "Select CLI") == str(cli.resolve())
    defaults = ("Executable files (*.exe)", "All files (*.*)") if platform == "win32" else ()
    dialog.assert_called_with(
        desktop_app.webview.FileDialog.OPEN,
        directory=str(data),
        allow_multiple=False,
        file_types=defaults,
    )
    assert runtime.select_local_file_path(str(data / "missing" / "file"), None, []) is None
    assert dialog.call_args.kwargs["directory"] == str(Path.home())
    assert dialog.call_args.kwargs["file_types"] == defaults


@pytest.mark.parametrize(
    "invalid",
    ["csv", [None], [3], [""], [" * "], ["..csv"], ["csv", "../xlsx"], ["csv;*.exe"]],
)
def test_invalid_single_file_filters_do_not_open_a_dialog(invalid: object) -> None:
    runtime = _runtime()
    dialog = Mock()
    runtime.window = SimpleNamespace(create_file_dialog=dialog)
    with pytest.raises(ValueError, match="Invalid file extension"):
        runtime.select_local_file_path(extensions=invalid)
    dialog.assert_not_called()


def test_single_file_filter_never_retries_without_restrictions(tmp_path: Path) -> None:
    runtime = _runtime()
    dialog = Mock(side_effect=[str(tmp_path / ".csv"), str(tmp_path / "a.csv.exe"), None])
    runtime.window = SimpleNamespace(create_file_dialog=dialog)
    with pytest.raises(ValueError, match="UNSUPPORTED_FILE_FILTER"):
        runtime.select_local_file_path(extensions=["c++"])
    dialog.assert_not_called()
    for _ in range(2):
        with pytest.raises(ValueError, match="does not match"):
            runtime.select_local_file_path(extensions=["csv"])
    assert runtime.select_local_file_path(extensions=["csv"]) is None
    assert dialog.call_count == 3


def test_single_file_dialog_error_is_logged_without_exposing_the_path(monkeypatch: pytest.MonkeyPatch) -> None:
    runtime = _runtime()
    dialog = Mock(side_effect=OSError("failed to open /private/data.csv"))
    runtime.window = SimpleNamespace(create_file_dialog=dialog)
    log_error = Mock()
    monkeypatch.setattr(desktop_app.logger, "error", log_error)

    with pytest.raises(RuntimeError, match="^FILE_DIALOG_FAILED$") as failure:
        runtime.select_local_file_path(extensions=["csv"])
    assert failure.value.__suppress_context__
    log_error.assert_called_once_with("[desktop] local file path picker failed: %s", "OSError")
    assert dialog.call_count == 1

    assert runtime.select_local_file_path(None, "Select CLI") is None
    assert dialog.call_count == 2


def test_native_file_dialogs_are_serialized(monkeypatch):
    monkeypatch.setattr(
        desktop_app.webview,
        "FileDialog",
        SimpleNamespace(OPEN="open", FOLDER="folder", SAVE="save"),
        raising=False,
    )
    runtime = _runtime()
    first_dialog_started = threading.Event()
    release_first_dialog = threading.Event()
    calls = 0

    class FakeWindow:
        def create_file_dialog(self, *_args, **_kwargs):
            nonlocal calls
            calls += 1
            first_dialog_started.set()
            release_first_dialog.wait()
            return []

    runtime.window = FakeWindow()
    first_result: list[list[dict[str, object]]] = []
    worker = threading.Thread(
        target=lambda: first_result.append(runtime.select_local_files(allow_multiple=True)),
        daemon=True,
    )
    worker.start()

    assert first_dialog_started.wait(timeout=10)
    try:
        assert runtime.select_local_files(allow_multiple=False) == []
        assert runtime.select_project_directory() is None
        assert calls == 1
    finally:
        release_first_dialog.set()
    worker.join(timeout=5)
    assert not worker.is_alive()
    assert first_result == [[]]
    assert calls == 1


@pytest.mark.parametrize("cancelled", [False, True])
def test_windows_project_directory_dialog_dispatches_to_window_thread(monkeypatch, tmp_path, cancelled):
    monkeypatch.setattr(desktop_app.sys, "platform", "win32")
    monkeypatch.setitem(sys.modules, "System", SimpleNamespace(Action=lambda callback: callback))
    monkeypatch.setattr(desktop_app.webview, "FileDialog", SimpleNamespace(FOLDER="folder"))
    runtime = _runtime()
    dispatched = False

    def invoke(callback):
        nonlocal dispatched
        dispatched = True
        callback()

    def create_file_dialog(dialog_type, *, directory, allow_multiple):
        assert dispatched
        assert dialog_type == "folder"
        assert directory == str(Path.home())
        assert allow_multiple is False
        return None if cancelled else (str(tmp_path),)

    runtime.window = SimpleNamespace(
        native=SimpleNamespace(InvokeRequired=True, Invoke=invoke),
        create_file_dialog=create_file_dialog,
    )

    assert runtime.select_project_directory() == (None if cancelled else str(tmp_path.resolve()))
    assert dispatched


def test_desktop_drag_script_rejects_directories_before_dom_bridge():
    runtime = _runtime()
    scripts: list[str] = []

    class FakeWindow:
        def run_js(self, script: str):
            scripts.append(script)

    runtime.window = FakeWindow()
    runtime._mark_desktop_shell()

    script = "\n".join(scripts)
    assert "function hasDirectory(dt)" in script
    assert "item.webkitGetAsEntry" in script
    assert "e.stopImmediatePropagation()" in script
    assert "jiuwen-desktop-directory-drop-rejected" in script


def test_desktop_drag_script_rejects_virtual_files_before_dom_bridge():
    runtime = _runtime()
    scripts: list[str] = []

    class FakeWindow:
        def run_js(self, script: str):
            scripts.append(script)

    runtime.window = FakeWindow()
    runtime._mark_desktop_shell()

    script = "\n".join(scripts)
    assert "function hasVirtualFiles(dt)" in script
    assert "item.webkitGetAsEntry() === null" in script
    assert "jiuwen-desktop-virtual-file-drop-rejected" in script


def test_desktop_drop_rejects_directory_path_without_describing_files(tmp_path: Path):
    runtime = _runtime()
    scripts: list[str] = []

    class FakeWindow:
        def run_js(self, script: str):
            scripts.append(script)

    runtime.window = FakeWindow()
    folder = tmp_path / "dragged-from-archive"
    folder.mkdir()

    runtime._on_desktop_drop(
        {
            "dataTransfer": {
                "files": [{"pywebviewFullPath": str(folder)}],
            },
        }
    )

    assert len(scripts) == 1
    assert "jiuwen-desktop-directory-drop-rejected" in scripts[0]


def test_picker_dir_state_mime_map_matches_gateway_copy():
    """漂移守护：desktop 本地副本与 gateway 侧 file_picker 的 MIME 表逐键一致。

    M0-b review：副本曾漏 .jfif（server 侧会静默丢弃 jfif 图片）并多出
    gateway 侧没有的键——两侧任一漂移本测试即失败。
    """
    from jiuwenswarm.channels.desktop import picker_dir_state
    from agent_gateway.channel_manager.web import file_picker as gateway_picker

    assert picker_dir_state._IMAGE_MIME_BY_EXTENSION == (
        gateway_picker._IMAGE_MIME_BY_EXTENSION
    )
    # desktop 声明接受的图片扩展名必须有回退 mime
    assert desktop_app.IMAGE_EXTENSIONS <= set(
        picker_dir_state._IMAGE_MIME_BY_EXTENSION
    )
