# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from __future__ import annotations

import base64
from pathlib import Path

import pytest

from jiuwenswarm.server.runtime.attachments.document_attachments import (
    FORBIDDEN_DOCUMENT_EXTENSIONS,
    _MAX_DOCUMENT_BYTES,
    forbidden_formats,
    is_forbidden_document,
    is_supported_document,
    persist_and_parse_documents,
)


@pytest.mark.asyncio
async def test_persist_caps_document_count_at_max(tmp_path: Path):
    documents = []
    for idx in range(25):
        doc = tmp_path / f"doc-{idx}.md"
        doc.write_text(f"# doc {idx}", encoding="utf-8")
        documents.append(
            {
                "filename": doc.name,
                "mime_type": "text/markdown",
                "path": str(doc),
            }
        )
    result = persist_and_parse_documents({"documents": documents})

    items = result.get("media_items") or []
    # _MAX_DOCUMENT_COUNT=8 truncates the batch to the first 8 documents.
    assert len(items) == 8
    # 超出上限的文档不再静默丢弃，回显 document_errors 让前端可知。
    errors = result.get("document_errors") or []
    assert len(errors) == 25 - 8
    assert all("exceeds max document count" in e["error"] for e in errors)
    assert [e["index"] for e in errors] == list(range(8, 25))


def test_forbidden_formats_include_executables():
    formats = set(forbidden_formats())
    assert formats == set(FORBIDDEN_DOCUMENT_EXTENSIONS)
    assert ".exe" in formats
    assert ".dll" in formats
    assert ".ps1" in formats
    assert ".dmg" in formats
    assert ".pdf" not in formats


def test_document_blacklist_helpers():
    assert is_supported_document(filename="note.ipynb")
    assert is_supported_document(filename="report.docx")
    assert not is_supported_document(filename="a.exe")
    assert is_forbidden_document(filename="malware.bin")
    assert is_forbidden_document(suffix=".ps1")
    assert not is_forbidden_document(filename="readme.md")


@pytest.mark.parametrize("extra_bytes", [0, 1])
def test_browser_document_100_mib_boundary(tmp_path: Path, monkeypatch, extra_bytes):
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.attachments.document_attachments.get_agent_sessions_dir",
        lambda: tmp_path,
    )
    content = b"x" * (100 * 1024 * 1024 + extra_bytes)
    result = persist_and_parse_documents(
        {"documents": [{"filename": "boundary.txt", "base64_data": base64.b64encode(content).decode("ascii")}]},
        session_id="size-boundary",
    )
    if extra_bytes:
        assert not result.get("media_items")
        assert "Document too large" in result["document_errors"][0]["error"]
        assert not list(tmp_path.rglob("boundary.txt"))
    else:
        assert not result.get("document_errors")
        assert Path(result["media_items"][0]["path"]).read_bytes() == content


def test_local_document_reference_above_100_mib_remains_unlimited(tmp_path: Path):
    source = tmp_path / "large-local.txt"
    with source.open("wb") as stream:
        stream.truncate(_MAX_DOCUMENT_BYTES + 1)
    result = persist_and_parse_documents({"documents": [{"filename": source.name, "path": str(source)}]})
    assert not result.get("document_errors")
    assert result["media_items"][0]["path"] == str(source)
    assert result["media_items"][0]["size_bytes"] == source.stat().st_size


@pytest.mark.asyncio
async def test_persist_documents_returns_original_path_without_writing(tmp_path: Path):
    content = "# uploaded doc\n\ncontent"
    source = tmp_path / "readme.md"
    source.write_text(content, encoding="utf-8")

    payload = {
        "documents": [
            {
                "filename": "readme.md",
                "mime_type": "text/markdown",
                "path": str(source),
            }
        ]
    }
    result = persist_and_parse_documents(payload)

    items = result.get("media_items") or []
    assert len(items) == 1
    assert items[0]["type"] == "document"
    assert Path(items[0]["path"]) == source.resolve()
    assert items[0]["original_path"] == items[0]["path"]
    assert "text" not in items[0]
    assert "parser" not in items[0]
    assert result["files"]["uploaded_documents"][0]["path"] == items[0]["path"]


@pytest.mark.asyncio
async def test_persist_rejects_forbidden_extension(tmp_path: Path):
    exe = tmp_path / "setup.exe"
    exe.write_bytes(b"MZ")
    result = persist_and_parse_documents(
        {
            "documents": [
                {
                    "filename": "setup.exe",
                    "path": str(exe),
                }
            ]
        }
    )
    assert not result.get("media_items")
    errors = result.get("document_errors") or []
    assert len(errors) == 1
    assert "forbidden" in errors[0]["error"].lower()


@pytest.mark.asyncio
async def test_persist_missing_path_without_content_is_rejected():
    result = persist_and_parse_documents(
        {
            "documents": [
                {
                    "filename": "readme.md",
                    "mime_type": "text/markdown",
                }
            ]
        }
    )
    assert not result.get("media_items")
    errors = result.get("document_errors") or []
    assert len(errors) == 1
    assert "path" in errors[0]["error"].lower() or "base64" in errors[0]["error"].lower()


@pytest.mark.asyncio
async def test_persist_base64_document_writes_to_upload_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.attachments.document_attachments.get_agent_sessions_dir",
        lambda: tmp_path,
    )
    result = persist_and_parse_documents(
        {
            "documents": [
                {
                    "filename": "readme.md",
                    "mime_type": "text/markdown",
                    "base64_data": "IyB1cGxvYWRlZCBkb2M=",  # b"# uploaded doc"
                }
            ]
        },
        session_id="sess-1",
    )
    items = result.get("media_items") or []
    assert len(items) == 1
    assert items[0]["type"] == "document"
    stored = Path(items[0]["path"])
    assert stored.is_file()
    assert stored.read_bytes() == b"# uploaded doc"
    assert stored.name == "readme.md"
    assert result["files"]["uploaded_documents"][0]["path"] == items[0]["path"]


@pytest.mark.asyncio
async def test_persist_base64_document_rejects_forbidden_extension(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.attachments.document_attachments.get_agent_sessions_dir",
        lambda: tmp_path,
    )
    result = persist_and_parse_documents(
        {
            "documents": [
                {
                    "filename": "setup.exe",
                    "base64_data": "TQ==",  # b"M"
                }
            ]
        },
        session_id="sess-1",
    )
    assert not result.get("media_items")
    errors = result.get("document_errors") or []
    assert len(errors) == 1
    assert "forbidden" in errors[0]["error"].lower()


@pytest.mark.asyncio
async def test_persist_base64_document_rejects_trailing_space_in_forbidden_extension(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """末尾空格/点的 .exe 不能绕过黑名单：先归一化文件名再校验。"""
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.attachments.document_attachments.get_agent_sessions_dir",
        lambda: tmp_path,
    )
    for evil_name in ("setup.exe ", "setup.exe."):
        result = persist_and_parse_documents(
            {
                "documents": [
                    {
                        "filename": evil_name,
                        "base64_data": "TQ==",  # b"M"
                    }
                ]
            },
            session_id="sess-1",
        )
        assert not result.get("media_items"), f"{evil_name!r} should be rejected"
        errors = result.get("document_errors") or []
        assert len(errors) == 1
        assert "forbidden" in errors[0]["error"].lower()


@pytest.mark.asyncio
async def test_persist_base64_document_strips_content_from_response(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """The persisted response must not echo base64 content back (WS frame size)."""
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.attachments.document_attachments.get_agent_sessions_dir",
        lambda: tmp_path,
    )
    result = persist_and_parse_documents(
        {
            "documents": [
                {
                    "filename": "notes.md",
                    "mime_type": "text/markdown",
                    "base64_data": "IyB1cGxvYWRlZCBkb2M=",  # b"# uploaded doc"
                }
            ]
        },
        session_id="sess-1",
    )
    # Original documents list is echoed back as the response payload; the base64
    # payload must be dropped so the response stays small.
    docs = result.get("documents") or []
    assert len(docs) == 1
    assert "base64_data" not in docs[0]
    assert "base64Data" not in docs[0]
    # media_items likewise only carry the server-side path metadata.
    items = result.get("media_items") or []
    assert len(items) == 1
    assert "base64_data" not in items[0]
    assert "base64Data" not in items[0]


@pytest.mark.asyncio
async def test_persist_base64_document_strips_data_uri_prefix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """react-dropzone/readAsDataURL 等Library会带 data:...;base64, 前缀，需剥离后解码。"""
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.attachments.document_attachments.get_agent_sessions_dir",
        lambda: tmp_path,
    )
    # b"# uploaded doc" 的 base64，带 data URI 前缀
    data_uri = "data:application/markdown;base64,IyB1cGxvYWRlZCBkb2M="
    result = persist_and_parse_documents(
        {
            "documents": [
                {
                    "filename": "notes.md",
                    "mime_type": "text/markdown",
                    "base64Data": data_uri,
                }
            ]
        },
        session_id="sess-1",
    )
    items = result.get("media_items") or []
    assert len(items) == 1
    assert items[0]["type"] == "document"
    # 落盘内容应为剥离前缀后解码出的原文
    assert Path(items[0]["path"]).read_bytes() == b"# uploaded doc"


@pytest.mark.asyncio
async def test_persist_passthrough_large_document_persisted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """A document already persisted by the gateway HTTP bridge is passed through."""
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.attachments.document_attachments.get_agent_sessions_dir",
        lambda: tmp_path,
    )
    upload_dir = tmp_path / "sess-1" / "uploads"
    upload_dir.mkdir(parents=True)
    big = upload_dir / "big.pdf"
    big.write_bytes(b"%PDF-1.4 " + b"x" * 1000)
    result = persist_and_parse_documents(
        {
            "documents": [
                {
                    "type": "document",
                    "filename": "big.pdf",
                    "mime_type": "application/pdf",
                    "path": str(big),
                    "_persisted": True,
                }
            ]
        },
        session_id="sess-1",
    )
    items = result.get("media_items") or []
    assert len(items) == 1
    assert items[0]["path"] == str(big)
    assert items[0]["size_bytes"] == big.stat().st_size


@pytest.mark.asyncio
async def test_persist_passthrough_missing_persisted_path_is_dropped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """A _persisted item whose file no longer exists is dropped, not errored."""
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.attachments.document_attachments.get_agent_sessions_dir",
        lambda: tmp_path,
    )
    result = persist_and_parse_documents(
        {
            "documents": [
                {
                    "type": "document",
                    "filename": "ghost.pdf",
                    "path": "/nonexistent/ghost.pdf",
                    "_persisted": True,
                }
            ]
        },
        session_id="sess-1",
    )
    assert not result.get("media_items")
    assert not result.get("document_errors")


def test_browser_upload_rejects_archive_disguised_as_document(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """An archive renamed to a document is rejected; under its archive name it is accepted."""
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.attachments.document_attachments.get_agent_sessions_dir",
        lambda: tmp_path,
    )
    archive = base64.b64encode(b"\x1f\x8b\x08\x00" + b"\x00" * 12).decode()
    disguised = {"documents": [{"filename": "ln_test.pdf", "base64_data": archive}]}

    result = persist_and_parse_documents(disguised, session_id="sess-1")

    assert not result.get("media_items")
    assert "archive or executable" in result["document_errors"][0]["error"]
    assert not (tmp_path / "sess-1" / "uploads" / "ln_test.pdf").exists()

    named = {"documents": [{"filename": "ln_test.tar.gz", "base64_data": archive}]}
    assert len(persist_and_parse_documents(named, session_id="sess-1")["media_items"]) == 1

    # An ODF document is a zip container and stays uploadable under its own name.
    odf = base64.b64encode(b"PK\x03\x04" + b"\x00" * 12).decode()
    office = {"documents": [{"filename": "report.odt", "base64_data": odf}]}
    assert len(persist_and_parse_documents(office, session_id="sess-1")["media_items"]) == 1
