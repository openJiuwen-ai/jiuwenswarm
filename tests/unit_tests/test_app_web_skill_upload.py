# Copyright (c) Huawei Technologies Co., Ltd. 2025-2026. All rights reserved.

"""Production static-server upload contract used by the packaged desktop app."""

from __future__ import annotations

import io
import json
import os
import tempfile
import threading
import time
import zipfile
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from jiuwenswarm.channels.web.app_web import _SpaStaticHandler
from jiuwenswarm.server.runtime.skill import skill_manager as skill_manager_module
from jiuwenswarm.server.runtime.skill.skill_manager import (
    ERROR_SKILL_ALREADY_EXISTS,
    ERROR_SKILL_FILE_TOO_LARGE,
    ERROR_SKILL_INVALID_PACKAGE,
    ERROR_SKILL_KNOWLEDGE_INPUT_CONFLICT,
    ERROR_SKILL_UNSAFE_PATH,
    SkillManager,
    SkillRpcError,
)
from jiuwenswarm.server.runtime.skill.skills_multipart_http import (
    KNOWLEDGE_UPLOAD_PREFIX,
    SKILL_UPLOAD_DISCARD_MAX_REQUEST_BYTES,
    SKILL_UPLOAD_PREFIX,
    cleanup_stale_skill_uploads,
    discard_knowledge_input_upload,
    discard_skill_upload,
    handle_skills_create_from_knowledge_http,
)


@pytest.fixture
def upload_server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    upload_root = tmp_path / "临时 文件"
    upload_root.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(upload_root))

    class Handler(_SpaStaticHandler):
        project_root = tmp_path
        workspace_root = tmp_path / "agent"
        agent_teams_root = tmp_path / "agent-teams"
        logs_root = tmp_path / "logs"
        auto_harness_root = tmp_path / "auto-harness"
        api_target = ""
        ws_target = ""

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    try:
        yield server.server_port, upload_root
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


@pytest.fixture
def manager(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SkillManager:
    skills_dir = tmp_path / "skills"
    skills_dir.mkdir()
    state_file = skills_dir / "skills_state.json"
    state_file.write_text(
        json.dumps(
            {
                "marketplaces": [],
                "installed_plugins": [],
                "local_skills": [],
                "skill_configs": {},
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(skill_manager_module, "get_agent_skills_dir", lambda: skills_dir)
    monkeypatch.setattr(
        skill_manager_module, "get_builtin_skills_dir", lambda: tmp_path / "builtin_missing"
    )
    monkeypatch.setattr(skill_manager_module, "_get_agent_root_dir", lambda: tmp_path)
    monkeypatch.setattr(
        skill_manager_module, "_get_marketplace_dir", lambda: skills_dir / "_marketplace"
    )
    monkeypatch.setattr(skill_manager_module, "_get_state_file", lambda: state_file)
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.skill.skilldev.state_utils.get_state_file",
        lambda: state_file,
    )
    return SkillManager()


def _post_upload(
    port: int, filename: str | None, content: bytes = b"",
    *, endpoint: str = "/file-api/skills/upload-temp",
):
    boundary = "----PackagedSkillUploadBoundary"
    body = (
        f"--{boundary}\r\n"
        'Content-Disposition: form-data; name="overwrite"\r\n\r\n'
        "false\r\n"
    ).encode()
    if filename is not None:
        quoted_filename = filename.replace("\\", "\\\\").replace('"', '\\"')
        body += (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="file"; filename="{quoted_filename}"\r\n'
            "Content-Type: application/octet-stream\r\n\r\n"
        ).encode("utf-8") + content + b"\r\n"
    body += f"--{boundary}--\r\n".encode()

    connection = HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        connection.request(
            "POST",
            endpoint,
            body=body,
            headers={"Content-Type": f'multipart/form-data; boundary="{boundary}"'},
        )
        response = connection.getresponse()
        assert response.headers["Content-Type"].startswith("application/json")
        return response.status, json.loads(response.read())
    finally:
        connection.close()


def _post_discard(port: int, raw_body: bytes):
    connection = HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        connection.request(
            "POST",
            "/file-api/skills/upload-discard",
            body=raw_body,
            headers={"Content-Type": "application/json"},
        )
        response = connection.getresponse()
        assert response.headers["Content-Type"].startswith("application/json")
        return response.status, json.loads(response.read())
    finally:
        connection.close()


def _skill_zip(asset: bytes) -> bytes:
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as package:
        package.writestr(
            "desktop-upload/SKILL.md",
            "---\nname: desktop-upload\ndescription: 桌面技能上传测试\n---\n# Upload\n",
        )
        package.writestr("desktop-upload/assets/数据.bin", asset)
    return archive.getvalue()


@pytest.mark.asyncio
async def test_uploaded_zip_remains_available_and_can_be_imported(upload_server, manager):
    port, upload_root = upload_server
    asset = b"\x00\xff\r\n----PackagedSkillUploadBoundary-inside-file\r\n"
    package = _skill_zip(asset)
    other_package = _skill_zip(b"second upload")

    status, payload = _post_upload(port, "中文技能.zip", package)
    assert status == 200, payload
    uploaded = Path(payload["path"])
    assert uploaded.is_absolute()
    assert uploaded.resolve().is_relative_to(upload_root.resolve())
    assert uploaded.name == "中文技能.zip"
    assert uploaded.parent.name.startswith(SKILL_UPLOAD_PREFIX)
    assert uploaded.read_bytes() == package

    status, second_payload = _post_upload(port, "中文技能.zip", other_package)
    assert status == 200, second_payload
    second_upload = Path(second_payload["path"])
    assert second_upload != uploaded
    assert second_upload.resolve().is_relative_to(upload_root.resolve())
    assert second_upload.read_bytes() == other_package
    assert uploaded.read_bytes() == package

    result = await manager.handle_skills_import_upload(
        {"path": str(uploaded), "overwrite": False}
    )
    assert result["success"] is True
    assert result["skill"]["name"] == "desktop-upload"
    workspace = Path(result["skill"]["workspace_path"])
    assert (workspace / "SKILL.md").is_file()
    assert (workspace / "assets" / "数据.bin").read_bytes() == asset
    # 导入成功后源 zip 及其专属目录被回收；未导入的另一份不受影响
    assert not uploaded.exists()
    assert not uploaded.parent.exists()
    assert second_upload.is_file()


@pytest.mark.asyncio
async def test_conflict_keeps_upload_until_overwrite(upload_server, manager):
    port, _ = upload_server
    package = _skill_zip(b"asset")

    status, payload = _post_upload(port, "dup.zip", package)
    assert status == 200, payload
    first = Path(payload["path"])
    await manager.handle_skills_import_upload({"path": str(first), "overwrite": False})
    assert not first.exists()

    status, payload = _post_upload(port, "dup.zip", package)
    assert status == 200, payload
    second = Path(payload["path"])
    with pytest.raises(SkillRpcError) as exc_info:
        await manager.handle_skills_import_upload({"path": str(second), "overwrite": False})
    assert exc_info.value.code == ERROR_SKILL_ALREADY_EXISTS
    # 同名冲突保留文件，等待覆盖确认后的二次导入
    assert second.is_file()

    result = await manager.handle_skills_import_upload(
        {"path": str(second), "overwrite": True}
    )
    assert result["success"] is True
    assert not second.exists()
    assert not second.parent.exists()


@pytest.mark.asyncio
async def test_invalid_package_import_failure_reclaims_upload(upload_server, manager):
    """非法包（非同名冲突）导入失败后，上传文件与专属目录都应被回收."""
    port, _ = upload_server
    status, payload = _post_upload(port, "broken.zip", b"not-a-zip")
    assert status == 200, payload
    uploaded = Path(payload["path"])
    assert uploaded.is_file()

    with pytest.raises(SkillRpcError) as exc_info:
        await manager.handle_skills_import_upload({"path": str(uploaded), "overwrite": False})
    assert exc_info.value.code == ERROR_SKILL_INVALID_PACKAGE
    assert not uploaded.exists()
    assert not uploaded.parent.exists()


@pytest.mark.asyncio
async def test_unexpected_import_error_reclaims_upload(upload_server, manager, monkeypatch):
    """解包阶段抛出非 SkillRpcError 时，兜底分支同样回收上传目录."""
    port, _ = upload_server
    status, payload = _post_upload(port, "pkg.zip", _skill_zip(b"asset"))
    assert status == 200, payload
    uploaded = Path(payload["path"])

    def _boom(*args, **kwargs):
        raise RuntimeError("extract failed")

    monkeypatch.setattr(manager, "_safe_extract_zip_to_dir", _boom)
    with pytest.raises(RuntimeError):
        await manager.handle_skills_import_upload({"path": str(uploaded), "overwrite": False})
    assert not uploaded.exists()
    assert not uploaded.parent.exists()


def test_discard_rejects_path_outside_upload_root(upload_server, tmp_path):
    outside = tmp_path / "outside.zip"
    outside.write_bytes(b"keep")
    assert discard_skill_upload(str(outside)) is False
    assert outside.is_file()


def test_upload_discard_rejects_nul_path(upload_server):
    port, _ = upload_server
    invalid_path = f"{SKILL_UPLOAD_PREFIX}bad\x00path"

    assert discard_skill_upload(invalid_path) is False
    status, result = _post_discard(port, json.dumps({"path": invalid_path}).encode())
    assert status == 200
    assert result == {"ok": True, "discarded": False}


def test_upload_discard_rejects_unprefixed_directory_in_upload_root(upload_server):
    port, upload_root = upload_server
    upload_dir = upload_root / "ordinary-directory"
    upload_dir.mkdir()
    uploaded = upload_dir / "keep.zip"
    uploaded.write_bytes(b"keep")

    assert discard_skill_upload(str(uploaded)) is False
    assert uploaded.is_file()
    status, result = _post_discard(port, json.dumps({"path": str(uploaded)}).encode())
    assert status == 200
    assert result == {"ok": True, "discarded": False}
    assert uploaded.is_file()


def test_stale_dangling_symlink_upload_dirs_are_cleaned(upload_server):
    _, upload_root = upload_server
    link = upload_root / f"{SKILL_UPLOAD_PREFIX}dangling"
    try:
        link.symlink_to(upload_root / "missing-target")
    except (OSError, NotImplementedError):
        pytest.skip("symlink creation is not permitted on this platform")

    # 负数 TTL 让所有候选直接过期，无需设置 symlink 自身的 mtime。
    assert cleanup_stale_skill_uploads(max_age_seconds=-1) == 1
    assert not link.is_symlink()


def test_stale_upload_dirs_are_cleaned(upload_server):
    _, upload_root = upload_server
    fresh = upload_root / f"{SKILL_UPLOAD_PREFIX}fresh"
    stale = upload_root / f"{SKILL_UPLOAD_PREFIX}stale"
    legacy = upload_root / f"{SKILL_UPLOAD_PREFIX}legacy"
    for directory in (fresh, stale, legacy):
        directory.mkdir()
        (directory / "pkg.zip").write_bytes(b"zip")

    expired = time.time() - 2 * 24 * 60 * 60
    for directory in (stale, legacy):
        os.utime(directory, (expired, expired))
        os.utime(directory / "pkg.zip", (expired, expired))

    assert cleanup_stale_skill_uploads() == 2
    assert fresh.is_dir()
    assert not stale.exists()
    assert not legacy.exists()


def test_upload_without_file_returns_actionable_error(upload_server):
    port, upload_root = upload_server
    status, payload = _post_upload(port, None)
    assert status == 400
    assert payload["code"] == "SKILL_INVALID_PACKAGE"
    assert payload["detail_key"] == "skills.errors.uploadMissingFileField"
    assert "path" not in payload
    assert list(upload_root.iterdir()) == []


@pytest.mark.parametrize("filename", ["../技能.zip", r"..\技能.zip", "C:技能.zip"])
def test_upload_rejects_filename_paths(upload_server, filename):
    port, upload_root = upload_server
    status, payload = _post_upload(port, filename, b"uploaded content")
    assert status == 400
    assert payload["code"] == "SKILL_UNSAFE_PATH"
    assert payload["detail_key"] == "skills.errors.uploadUnsafePath"
    assert "path" not in payload
    assert list(upload_root.iterdir()) == []


@pytest.mark.parametrize(
    ("frontmatter", "member", "expected_code"),
    [
        ("name: http-demo\ndescription: >-\n  HTTP skill\n  description", None, None),
        ("description: demo", None, "SKILL_INVALID_METADATA"),
        ("name: 42\ndescription: demo", None, "SKILL_INVALID_METADATA"),
        ("name: http-demo\ndescription: 42", None, "SKILL_INVALID_METADATA"),
        ("name: http-demo\ndescription: demo", "pkg/evXool.md", "SKILL_UNSAFE_PATH"),
        ("name: http-demo\ndescription: demo", "../escape.md", "SKILL_UNSAFE_PATH"),
    ],
)
def test_http_import_validates_before_installing(
    upload_server, manager, monkeypatch, frontmatter, member, expected_code,
):
    port, _ = upload_server
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.skill.skills_multipart_http.SkillManager", lambda: manager,
    )
    package = io.BytesIO()
    with zipfile.ZipFile(package, "w") as archive:
        archive.writestr("pkg/SKILL.md", f"\n---\n{frontmatter}\n---\nBody")
        if member is not None:
            archive.writestr(member, "unsafe")
    body = package.getvalue()
    if member == "pkg/evXool.md":
        body = body.replace(b"evXool.md", b"ev\x00ool.md")
    before = {path.relative_to(manager.skills_dir): path.read_bytes()
              for path in manager.skills_dir.rglob("*") if path.is_file()}
    before_dirs = set(manager.skills_dir.rglob("*"))
    status, payload = _post_upload(port, "skill.zip", body, endpoint="/file-api/skills/import")
    if expected_code is None:
        assert status == 200, payload
        assert payload["success"] is True
        assert payload["skill"]["name"] == "http-demo"
        assert payload["skill"]["description"] == "HTTP skill description"
        assert (manager.skills_dir / "http-demo" / "SKILL.md").is_file()
        state = json.loads((manager.skills_dir / "skills_state.json").read_text(encoding="utf-8"))
        assert any(item["name"] == "http-demo" for item in state["local_skills"])
    else:
        assert status == 400, payload
        assert payload["code"] == expected_code
        assert set(manager.skills_dir.rglob("*")) == before_dirs
        assert {path.relative_to(manager.skills_dir): path.read_bytes()
                for path in manager.skills_dir.rglob("*") if path.is_file()} == before


def test_upload_discard_removes_uploaded_path(upload_server):
    port, _ = upload_server
    status, payload = _post_upload(port, "temp.zip", b"zip-content")
    assert status == 200, payload
    uploaded = Path(payload["path"])
    assert uploaded.is_file()

    status, result = _post_discard(port, json.dumps({"path": str(uploaded)}).encode())
    assert status == 200
    assert result == {"ok": True, "discarded": True}
    assert not uploaded.exists()
    assert not uploaded.parent.exists()

    # 幂等：重复释放仍返回成功
    status, result = _post_discard(port, json.dumps({"path": str(uploaded)}).encode())
    assert status == 200
    assert result == {"ok": True, "discarded": False}


def test_upload_discard_rejects_oversized_body(upload_server, monkeypatch):
    port, _ = upload_server
    status, payload = _post_upload(port, "keep.zip", b"zip-content")
    assert status == 200, payload
    uploaded = Path(payload["path"])

    consumed: list[int] = []
    original = _SpaStaticHandler._discard_request_body

    def _record(self, length: int) -> None:
        consumed.append(length)
        original(self, length)

    monkeypatch.setattr(_SpaStaticHandler, "_discard_request_body", _record)

    oversized = b"{" + b" " * (SKILL_UPLOAD_DISCARD_MAX_REQUEST_BYTES + 1) + b"}"
    status, result = _post_discard(port, oversized)
    assert status == 413
    assert result["code"] == ERROR_SKILL_FILE_TOO_LARGE
    # 应答前先读完整段请求体，否则连接复位会让浏览器拿不到 413 JSON
    assert consumed == [len(oversized)]
    # 超限请求不产生任何删除副作用
    assert uploaded.is_file()


def test_upload_discard_rejects_malformed_payload(upload_server, tmp_path):
    port, _ = upload_server

    status, result = _post_discard(port, b"not-json")
    assert status == 400
    assert result["code"] == ERROR_SKILL_INVALID_PACKAGE

    status, result = _post_discard(port, b'{"path": 1}')
    assert status == 400
    assert result["code"] == ERROR_SKILL_UNSAFE_PATH

    outside = tmp_path / "outside.zip"
    outside.write_bytes(b"keep")
    status, result = _post_discard(port, json.dumps({"path": str(outside)}).encode())
    assert status == 200
    assert result["discarded"] is False
    assert outside.is_file()


def test_stale_knowledge_upload_dirs_are_cleaned(upload_server):
    """知识转技能 HTTP 直传的目录前缀同样纳入 TTL 回收."""
    _, upload_root = upload_server
    fresh = upload_root / f"{KNOWLEDGE_UPLOAD_PREFIX}fresh"
    stale = upload_root / f"{KNOWLEDGE_UPLOAD_PREFIX}stale"
    for directory in (fresh, stale):
        directory.mkdir()
        (directory / "doc.md").write_bytes(b"doc")

    expired = time.time() - 2 * 24 * 60 * 60
    os.utime(stale, (expired, expired))
    os.utime(stale / "doc.md", (expired, expired))

    assert cleanup_stale_skill_uploads() == 1
    assert fresh.is_dir()
    assert not stale.exists()


def test_discard_knowledge_input_upload_covers_both_prefixes(upload_server, tmp_path):
    """Agent 侧回收兼容两种上传前缀；临时目录布局之外的路径一律拒绝."""
    _, upload_root = upload_server
    knowledge_dir = upload_root / f"{KNOWLEDGE_UPLOAD_PREFIX}direct"
    knowledge_dir.mkdir()
    doc = knowledge_dir / "doc.md"
    doc.write_bytes(b"doc")

    assert discard_knowledge_input_upload(str(doc)) is True
    assert not knowledge_dir.exists()

    # Web 前端复用 upload-temp 的落点：skill 前缀目录走 discard 兜底
    skill_dir = upload_root / f"{SKILL_UPLOAD_PREFIX}ws"
    skill_dir.mkdir()
    skill_doc = skill_dir / "doc.md"
    skill_doc.write_bytes(b"doc")
    assert discard_knowledge_input_upload(str(skill_doc)) is True
    assert not skill_dir.exists()

    # 临时目录内无前缀目录拒绝
    ordinary = upload_root / "ordinary"
    ordinary.mkdir()
    keep = ordinary / "keep.md"
    keep.write_bytes(b"keep")
    assert discard_knowledge_input_upload(str(keep)) is False
    assert keep.is_file()

    # 路径中段含 knowledge 前缀子串但不在临时目录布局内的路径同样拒绝
    outside = tmp_path / f"keep_{KNOWLEDGE_UPLOAD_PREFIX}notes"
    outside.mkdir()
    outside_doc = outside / "note.md"
    outside_doc.write_bytes(b"note")
    assert discard_knowledge_input_upload(str(outside_doc)) is False
    assert outside_doc.is_file()

    assert discard_knowledge_input_upload("") is False
    assert discard_knowledge_input_upload("bad\x00path") is False


class _FakeKnowledgeManager:
    def __init__(self):
        self.last_params: dict | None = None
        self.error: SkillRpcError | None = None

    async def handle_skills_create_from_knowledge(self, params):
        self.last_params = dict(params)
        if self.error is not None:
            raise self.error
        return {"success": True, "skill_name": "knowledge-skill"}


def test_http_create_from_knowledge_local_path_reclaims_upload_dir(
    upload_server, monkeypatch,
):
    """HTTP 直传（本地准备路径）无论成败都在 finally 回收 knowledge 上传目录."""
    _, upload_root = upload_server
    fake = _FakeKnowledgeManager()
    monkeypatch.setattr(
        "jiuwenswarm.server.runtime.skill.skills_multipart_http.SkillManager",
        lambda: fake,
    )
    boundary = "----PackagedSkillUploadBoundary"
    body = (
        f"--{boundary}\r\n"
        'Content-Disposition: form-data; name="file"; filename="知识文档.md"\r\n'
        "Content-Type: text/markdown\r\n\r\n"
    ).encode("utf-8") + b"# doc" + f"\r\n--{boundary}--\r\n".encode()
    content_type = f'multipart/form-data; boundary="{boundary}"'

    status, payload = handle_skills_create_from_knowledge_http(
        content_type=content_type, body=body, use_local_manager=True,
    )
    assert status == 200, payload
    assert payload["success"] is True
    assert fake.last_params is not None and "file_path" in fake.last_params
    assert list(upload_root.iterdir()) == []

    # 领域准备抛 SkillRpcError 时同样回收
    fake.error = SkillRpcError(ERROR_SKILL_KNOWLEDGE_INPUT_CONFLICT, "prepare failed")
    status, payload = handle_skills_create_from_knowledge_http(
        content_type=content_type, body=body.replace(b"# doc", b"# doc2"),
        use_local_manager=True,
    )
    assert status == 400, payload
    assert payload["code"] == ERROR_SKILL_KNOWLEDGE_INPUT_CONFLICT
    assert list(upload_root.iterdir()) == []


def test_http_create_from_knowledge_write_failure_reclaims_upload_dir(upload_server):
    """mkdtemp 成功但写文件失败时立即回收空目录，不滞留到 TTL."""
    _, upload_root = upload_server
    boundary = "----PackagedSkillUploadBoundary"
    body = (
        f"--{boundary}\r\n"
        'Content-Disposition: form-data; name="file"; filename="bad\x00name.md"\r\n'
        "Content-Type: text/markdown\r\n\r\n"
    ).encode("utf-8") + b"# doc" + f"\r\n--{boundary}--\r\n".encode()
    content_type = f'multipart/form-data; boundary="{boundary}"'

    status, payload = handle_skills_create_from_knowledge_http(
        content_type=content_type, body=body, use_local_manager=True,
    )
    assert status == 500, payload
    assert payload["code"] == "SKILL_INVALID_PACKAGE"
    assert list(upload_root.iterdir()) == []
