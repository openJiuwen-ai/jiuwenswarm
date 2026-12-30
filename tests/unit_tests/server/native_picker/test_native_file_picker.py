from pathlib import Path

from jiuwenswarm.common.native_picker import file_picker, picker_dir_state


def test_remember_and_resolve_last_file_picker_dir(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(
        picker_dir_state, "_last_dir_state_path", lambda: tmp_path / "last_file_picker_dir.txt"
    )
    target = tmp_path / "uploads"
    target.mkdir()
    nested = target / "notes.txt"
    nested.write_text("x", encoding="utf-8")

    picker_dir_state.remember_file_picker_dir(nested)
    assert picker_dir_state.get_last_file_picker_dir() == str(target.resolve())
    assert picker_dir_state.resolve_file_picker_initial_dir(None) == str(target.resolve())
    override = tmp_path / "other"
    override.mkdir()
    assert picker_dir_state.resolve_file_picker_initial_dir(str(override)) == str(override.resolve())


def test_describe_local_file_document(tmp_path: Path):
    path = tmp_path / "notes.txt"
    path.write_text("hello", encoding="utf-8")

    item = file_picker.describe_local_file(path)

    assert item is not None
    assert item["kind"] == "document"
    assert item["filename"] == "notes.txt"
    assert item["path"] == str(path.resolve())
    assert item["size"] == 5
    assert "base64" not in item
    assert "error" not in item


def test_describe_local_file_image_includes_base64(tmp_path: Path):
    path = tmp_path / "pic.png"
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + b"x" * 16)

    item = file_picker.describe_local_file(path)

    assert item is not None
    assert item["kind"] == "image"
    assert item["filename"] == "pic.png"
    assert item["base64"]
    assert "error" not in item


def test_describe_local_file_forbidden_extension(tmp_path: Path):
    path = tmp_path / "setup.exe"
    path.write_bytes(b"MZ")

    item = file_picker.describe_local_file(path)

    assert item is not None
    assert item["kind"] == "document"
    assert item["error"] == "forbidden"


def test_webp_keeps_image_mime_when_stdlib_guess_misses(tmp_path: Path, monkeypatch):
    """Python 3.11 mimetypes has no .webp; Windows 10 registry often doesn't either."""
    import mimetypes
    monkeypatch.setattr(mimetypes, "guess_type", lambda _filename: (None, None))
    payload = b"RIFF\x1a\x00\x00\x00WEBPVP8 " + b"x" * 16
    path = tmp_path / "sample.webp"
    path.write_bytes(payload)

    item = file_picker.describe_local_file(path)

    assert item is not None
    assert item["kind"] == "image"
    assert item["mime_type"] == "image/webp"
    assert item["filename"] == "sample.webp"
    assert item["base64"]
    assert "error" not in item


def test_missing_mimetypes_guess_uses_image_extension(monkeypatch):
    import mimetypes
    monkeypatch.setattr(mimetypes, "guess_type", lambda _filename: (None, None))
    assert set(file_picker.IMAGE_EXTENSIONS) == set(picker_dir_state._IMAGE_MIME_BY_EXTENSION)
    for ext in file_picker.IMAGE_EXTENSIONS:
        mime = file_picker.attachment_mime_type(f"sample{ext}")
        assert mime.startswith("image/")


def test_attachment_mime_keeps_mimetypes_guess(monkeypatch):
    import mimetypes
    monkeypatch.setattr(mimetypes, "guess_type", lambda _filename: ("image/png", None))
    assert file_picker.attachment_mime_type("sample.webp") == "image/png"
    assert file_picker.attachment_mime_type("notes.txt") == "image/png"


def test_attachment_dialog_extensions_exclude_blacklist():
    for ext in (".exe", ".dll", ".msi", ".bat", ".ps1", ".dmg", ".app"):
        assert ext not in file_picker.ATTACHMENT_DIALOG_EXTENSIONS
    assert ".txt" in file_picker.ATTACHMENT_DIALOG_EXTENSIONS
    assert ".png" in file_picker.ATTACHMENT_DIALOG_EXTENSIONS


def test_tk_filetypes_omit_all_files_mask():
    filetypes = file_picker._tk_filetypes()
    assert len(filetypes) == 1
    assert filetypes[0][0] == "Allowed files"
    assert "*.*" not in filetypes[0][1]
    assert "*.txt" in filetypes[0][1]
    assert "*.exe" not in filetypes[0][1]


def test_remember_dir_debug_log_hides_exception_path(monkeypatch, caplog, tmp_path):
    import logging

    monkeypatch.setattr(
        picker_dir_state, "_last_dir_state_path",
        lambda: tmp_path / "secret-dir" / "last_file_picker_dir.txt",
    )

    def fail_write(*_args, **_kwargs):
        raise OSError("denied at /home/secret-user/private-dir")

    monkeypatch.setattr(Path, "write_text", fail_write)
    with caplog.at_level(logging.DEBUG, logger=picker_dir_state.__name__):
        file_picker.remember_file_picker_dir(str(tmp_path / "a.txt"))
    assert "secret-user" not in caplog.text


def test_describe_local_files_bounded_by_default(tmp_path: Path):
    import json

    first = tmp_path / "first.png"
    second = tmp_path / "second.png"
    first.write_bytes(b"\x89PNG" + b"a" * 512)
    second.write_bytes(b"\x89PNG" + b"b" * 512)

    items = file_picker.describe_local_files([str(first), str(second)])

    assert len(items) == 2
    assert all(item.get("base64") for item in items)
    assert len(json.dumps({"files": items, "cancelled": False}, ensure_ascii=False).encode("utf-8")) > 0


def test_describe_local_files_marks_budget_excess_without_reading(tmp_path: Path, monkeypatch):
    import json

    first = tmp_path / "first.png"
    second = tmp_path / "second.png"
    first.write_bytes(b"\x89PNG" + b"a" * 512)
    second.write_bytes(b"\x89PNG" + b"b" * 512)
    one_item = file_picker.describe_local_file(first)
    one_bytes = len(
        json.dumps({"files": [one_item], "cancelled": False}, ensure_ascii=False).encode("utf-8")
    )
    second_meta = file_picker.describe_local_file(second)
    second_meta.pop("base64", None)
    second_meta["error"] = "image_too_large"
    budget = (
        one_bytes
        + 2
        + len(json.dumps(second_meta, ensure_ascii=False).encode("utf-8"))
    )

    read_paths: list[str] = []
    original_read_bytes = Path.read_bytes

    def tracking_read(self: Path):
        read_paths.append(str(self))
        return original_read_bytes(self)

    monkeypatch.setattr(Path, "read_bytes", tracking_read)
    items = file_picker.describe_local_files([str(first), str(second)], budget_bytes=budget)

    assert items[0].get("base64") == one_item["base64"]
    assert "base64" not in items[1]
    assert items[1]["error"] == "image_too_large"
    assert read_paths == [str(first.resolve())]
    assert len(json.dumps({"files": items, "cancelled": False}, ensure_ascii=False).encode("utf-8")) <= budget


def test_describe_local_files_oversize_image_skips_read(tmp_path: Path, monkeypatch):
    big = tmp_path / "big.png"
    with big.open("wb") as handle:
        handle.seek(file_picker.MAX_IMAGE_BYTES)
        handle.write(b"x")

    def forbidden_read(self: Path):
        raise AssertionError("oversize image must not be read")

    monkeypatch.setattr(Path, "read_bytes", forbidden_read)
    item = file_picker.describe_local_files([str(big)])[0]
    assert item["error"] == "image_too_large"
    assert "base64" not in item


def test_describe_local_files_metadata_over_budget_fails_closed(tmp_path: Path):
    import pytest

    doc = tmp_path / "note.txt"
    doc.write_text("hello", encoding="utf-8")
    with pytest.raises(file_picker.PickerBudgetExceededError):
        file_picker.describe_local_files([str(doc)], budget_bytes=32)
