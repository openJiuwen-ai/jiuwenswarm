# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""kind 注册表、assets.export / assets.import 编排层与 WS 入口 handler 单测。

真实适配器（agent_template / agent_group / skill）由各自模块的测试覆盖；
本文件用 fake adapter 验证注册、分发、嗅探、暂存路径校验与错误收敛。
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import tempfile
import time
import uuid
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from jiuwenswarm.common.safe_archive import ArchiveLimits, SafeArchiveError
from jiuwenswarm.server.runtime.assets import registry, service
from jiuwenswarm.server.runtime.assets.contract import AssetKind
from jiuwenswarm.server.runtime.assets.errors import AssetError, AssetErrorCode
from jiuwenswarm.server.runtime.assets.registry import ExportSource, ImportOutcome
from jiuwenswarm.server.runtime.assets.staging import (
    STAGING_TTL_SECONDS,
    assets_export_root,
    assets_upload_root,
)


class _FakeAdapter:
    """按构造参数模拟各类适配器行为。"""

    def __init__(
        self,
        kind: AssetKind = AssetKind.AGENT_TEMPLATE,
        *,
        marker: str = "expert.json",
        source_dir: Path | None = None,
        version: str | None = None,
        display_name: str = "",
        extra_files: dict[str, bytes] | None = None,
        missing: bool = False,
        forbidden: bool = False,
        conflict_code: str | None = None,
    ) -> None:
        self.kind = kind
        self.marker = marker
        self.source_dir = source_dir
        self.version = version
        self.display_name = display_name
        self.extra_files = extra_files or {}
        self.missing = missing
        self.forbidden = forbidden
        self.conflict_code = conflict_code
        self.imported_from: Path | None = None
        self.imported_files: dict[str, bytes] = {}

    def locate_export(self, local_id: str, version: str | None) -> ExportSource:
        if self.missing:
            raise AssetError(AssetErrorCode.NOT_FOUND, f"资产不存在: {local_id}")
        if self.forbidden:
            raise AssetError(AssetErrorCode.EXPORT_FORBIDDEN, "受限资产不可导出")
        assert self.source_dir is not None
        return ExportSource(
            source_dir=self.source_dir,
            asset_id=local_id,
            version=self.version or version,
            display_name=self.display_name,
            extra_files=self.extra_files,
        )

    def sniff_package(self, package_dir: Path) -> bool:
        return (Path(package_dir) / self.marker).is_file()

    def import_package(self, package_dir: Path) -> ImportOutcome:
        if self.conflict_code:
            raise AssetError(self.conflict_code, "目标 <id> 冲突")
        package_dir = Path(package_dir)
        self.imported_from = package_dir
        # 契约要求：package_dir 返回后即销毁，适配器须在导入期间复制内容
        self.imported_files = {
            path.relative_to(package_dir).as_posix(): path.read_bytes()
            for path in sorted(package_dir.rglob("*"))
            if path.is_file()
        }
        return ImportOutcome(asset_id=package_dir.name, pending_connectors=("crm",))


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    root = tmp_path / "ws"
    root.mkdir()
    monkeypatch.setattr("jiuwenswarm.common.paths.get_workspace_dir", lambda: root)
    return root


@pytest.fixture
def isolated_registry(monkeypatch):
    monkeypatch.setattr(registry, "_ADAPTERS", {})
    return registry


@pytest.fixture
def agent_source(tmp_path):
    root = tmp_path / "agent-content"
    root.mkdir()
    (root / "expert.json").write_text('{"name": "demo"}')
    (root / "README.md").write_text("# demo\n")
    return root


def _stage_upload(zip_name: str, entries: dict[str, str], *, root_name: str | None = "my-expert") -> Path:
    """把测试 zip 放进受控上传根，模拟 upload-temp 的产物布局。

    子目录名沿用 store_staged_package 的 uuid4().hex 落位命名：服务端导入
    终态自清理按该命名校验，测试夹具与真实布局一致才能验证回收行为。
    """
    upload_dir = assets_upload_root() / uuid.uuid4().hex
    upload_dir.mkdir(parents=True, exist_ok=True)
    zip_path = upload_dir / zip_name
    with zipfile.ZipFile(zip_path, "w") as archive:
        for name, content in entries.items():
            arcname = f"{root_name}/{name}" if root_name else name
            archive.writestr(arcname, content)
    return zip_path


def _new_import_workdirs() -> set[Path]:
    return set(Path(tempfile.gettempdir()).glob("jiuwenswarm_asset_import_*"))


# ------------------------------------------------------------------ registry


def test_register_rejects_non_asset_kind():
    with pytest.raises(ValueError):
        registry.register_asset_adapter(SimpleNamespace(kind="agent_template"))


def test_register_duplicate_requires_replace(isolated_registry):
    first = _FakeAdapter()
    second = _FakeAdapter()
    registry.register_asset_adapter(first)
    with pytest.raises(ValueError):
        registry.register_asset_adapter(second)
    registry.register_asset_adapter(second, replace=True)
    assert registry.get_asset_adapter(AssetKind.AGENT_TEMPLATE) is second
    # 同一对象重复注册幂等
    registry.register_asset_adapter(second)


def test_registered_kinds_keep_order(isolated_registry):
    registry.register_asset_adapter(_FakeAdapter(AssetKind.SKILL, marker="SKILL.md"))
    registry.register_asset_adapter(_FakeAdapter(AssetKind.AGENT_GROUP, marker="group.json"))
    assert registry.registered_asset_kinds() == (AssetKind.SKILL, AssetKind.AGENT_GROUP)
    assert registry.get_asset_adapter(AssetKind.PLUGIN) is None


# -------------------------------------------------------------------- export


def test_export_happy_path(workspace, isolated_registry, agent_source, monkeypatch):
    """个人版导出走路径 token，并标记 PURPOSE_ASSET_EXPORT 短时效。"""
    captured: dict = {}

    def fake_download_info(file_path, file_name, session_id="", expires_in=None, user_id="", purpose=""):
        captured.update(
            file_path=file_path,
            file_name=file_name,
            session_id=session_id,
            expires_in=expires_in,
            purpose=purpose,
        )
        return {"download_url": f"/file-api/download?token=fake&path={file_path}"}

    monkeypatch.setattr("jiuwenswarm.enterprise.is_enterprise", lambda: False)
    monkeypatch.setattr(service, "build_file_download_info", fake_download_info)
    isolated_registry.register_asset_adapter(_FakeAdapter(source_dir=agent_source))

    payload = service.export_asset(
        {"kind": "agent_template", "local_id": "my-expert", "version": "1.2.0"},
        session_id="sess-1",
    )

    assert payload["filename"] == "my-expert-1.2.0.zip"
    assert captured["file_name"] == "my-expert-1.2.0.zip"
    assert captured["session_id"] == "sess-1"
    assert captured["expires_in"] == service.EXPORT_DOWNLOAD_EXPIRES_S
    # 短时效用途标记：下载端点据此强制校验过期（交付产物 token 无此字段）
    assert captured["purpose"] == "asset_export"
    zip_path = Path(captured["file_path"])
    # 落盘 basename 即契约文件名（下载端 Content-Disposition 用它），父目录随机防并发覆盖
    assert zip_path.name == "my-expert-1.2.0.zip"
    assert zip_path.parent != assets_export_root()
    assert payload["download_url"].startswith("/file-api/download?token=")
    assert payload["size_bytes"] == zip_path.stat().st_size
    assert payload["sha256"] == hashlib.sha256(zip_path.read_bytes()).hexdigest()
    with zipfile.ZipFile(zip_path) as archive:
        assert archive.namelist() == ["my-expert/README.md", "my-expert/expert.json"]


def test_export_enterprise_uses_verified_download(
    workspace, isolated_registry, agent_source, monkeypatch
):
    """企业版导出登记 verified download，不签发路径 token。"""
    captured: dict = {}

    def fake_verified(zip_path, filename, *, session_id="", user_id="", expires_in=0):
        captured.update(
            zip_path=zip_path,
            filename=filename,
            session_id=session_id,
            expires_in=expires_in,
        )
        return {"download_url": f"/file-api/download?token=verified&path={zip_path}"}

    monkeypatch.setattr("jiuwenswarm.enterprise.is_enterprise", lambda: True)
    monkeypatch.setattr(service, "_build_verified_export_download_info", fake_verified)
    isolated_registry.register_asset_adapter(_FakeAdapter(source_dir=agent_source))

    payload = service.export_asset(
        {"kind": "agent_template", "local_id": "my-expert", "version": "1.2.0"},
        session_id="sess-ent",
        user_id="u-1",
    )

    assert payload["filename"] == "my-expert-1.2.0.zip"
    assert captured["filename"] == "my-expert-1.2.0.zip"
    assert captured["session_id"] == "sess-ent"
    assert captured["expires_in"] == service.EXPORT_DOWNLOAD_EXPIRES_S
    assert payload["download_url"].startswith("/file-api/download?token=verified")


def test_build_verified_export_download_info_commits_staged_asset(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """verified 导出：stage → build → commit；成功路径不 revoke。"""
    zip_path = tmp_path / "pack.zip"
    zip_path.write_bytes(b"zip-bytes")
    fake_asset = SimpleNamespace(asset_id="staged-1")
    calls: list[tuple] = []

    class _FakeOwner:
        def stage(self, source_path, *, file_name, expires_at):
            calls.append(("stage", source_path, file_name, expires_at))
            return fake_asset

        def commit(self, asset):
            calls.append(("commit", asset))

        def revoke(self, asset):
            calls.append(("revoke", asset))

    monkeypatch.setattr(service, "get_verified_download_asset_owner", lambda: _FakeOwner())
    monkeypatch.setattr(
        service,
        "build_verified_asset_download_info",
        lambda asset, filename, session_id="", user_id="": {
            "download_url": "/file-api/download?token=v1",
            "download_token": "v1",
        },
    )

    info = service._build_verified_export_download_info(
        zip_path,
        "pack.zip",
        session_id="sess-v",
        user_id="u-v",
        expires_in=120,
    )

    assert info["download_url"] == "/file-api/download?token=v1"
    assert [name for name, *_ in calls] == ["stage", "commit"]
    assert calls[0][1] == zip_path
    assert calls[0][2] == "pack.zip"
    assert calls[0][3] > time.time()
    assert calls[1][1] is fake_asset


def test_build_verified_export_download_info_revokes_when_commit_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """commit 失败时 revoke 清理 staged 资产，并原样上抛。"""
    zip_path = tmp_path / "pack.zip"
    zip_path.write_bytes(b"zip-bytes")
    fake_asset = SimpleNamespace(asset_id="staged-2")
    calls: list[tuple] = []

    class _FakeOwner:
        def stage(self, source_path, *, file_name, expires_at):
            calls.append(("stage", source_path))
            return fake_asset

        def commit(self, asset):
            calls.append(("commit", asset))
            raise RuntimeError("commit boom")

        def revoke(self, asset):
            calls.append(("revoke", asset))

    monkeypatch.setattr(service, "get_verified_download_asset_owner", lambda: _FakeOwner())
    monkeypatch.setattr(
        service,
        "build_verified_asset_download_info",
        lambda *a, **k: {"download_url": "/u", "download_token": "t"},
    )

    with pytest.raises(RuntimeError, match="commit boom"):
        service._build_verified_export_download_info(zip_path, "pack.zip")

    assert [name for name, *_ in calls] == ["stage", "commit", "revoke"]
    assert calls[1][1] is fake_asset
    assert calls[2][1] is fake_asset


def test_export_includes_adapter_extra_files(
    workspace, isolated_registry, agent_source, monkeypatch
):
    """适配器补充的 extra_files（如导出链路代生成的 README）随单根打包
    进 zip，包内顶层目录仍为 asset id，产物摘要按最终包计算。"""
    captured: dict = {}

    def fake_download_info(file_path, file_name, **kwargs):
        captured.update(file_path=file_path)
        return {"download_url": "/file-api/download?token=fake"}

    monkeypatch.setattr(service, "_build_export_download_info", fake_download_info)
    (agent_source / "README.md").unlink()  # 模拟本地创建包：源内无 README
    readme = "# 示例专家\n\n示例描述\n".encode("utf-8")
    isolated_registry.register_asset_adapter(
        _FakeAdapter(source_dir=agent_source, extra_files={"README.md": readme})
    )

    payload = service.export_asset({"kind": "agent_template", "local_id": "my-expert"})

    zip_path = Path(captured["file_path"])
    with zipfile.ZipFile(zip_path) as archive:
        assert archive.namelist() == ["my-expert/README.md", "my-expert/expert.json"]
        assert archive.read("my-expert/README.md") == readme
    assert payload["size_bytes"] == zip_path.stat().st_size
    assert payload["sha256"] == hashlib.sha256(zip_path.read_bytes()).hexdigest()


def test_export_filename_prefers_display_name(
    workspace, isolated_registry, agent_source, monkeypatch
):
    """下载文件名优先 UI 显示名：包目录的 ``-<uuid>`` 内部后缀不进文件名，
    包内顶层目录名仍为 asset id（导入契约不受显示名影响）。"""
    captured: dict = {}

    def fake_download_info(file_path, file_name, **kwargs):
        captured.update(file_path=file_path)
        return {"download_url": "/file-api/download?token=fake"}

    monkeypatch.setattr(service, "_build_export_download_info", fake_download_info)
    isolated_registry.register_asset_adapter(
        _FakeAdapter(source_dir=agent_source, display_name="测试专家")
    )

    payload = service.export_asset(
        {"kind": "agent_template", "local_id": "test-expert-0f8fad5b-d9cb-469f"}
    )
    assert payload["filename"] == "测试专家.zip"
    assert Path(captured["file_path"]).name == "测试专家.zip"
    with zipfile.ZipFile(captured["file_path"]) as archive:
        assert all(
            name.startswith("test-expert-0f8fad5b-d9cb-469f/")
            for name in archive.namelist()
        )


def test_export_filename_version_and_display_name_matrix(
    workspace, isolated_registry, agent_source, monkeypatch
):
    """文件名矩阵：显示名 × 版本 四种组合全覆盖；显示名不可用时回退 asset_id。

    版本后缀只来自包 manifest 实际版本（source.version）：显示名与版本
    互不影响，包内顶层目录名始终为 asset_id（导入契约不受两者影响）。
    """
    captured: dict = {}

    def fake_download_info(file_path, file_name, **kwargs):
        captured.update(file_path=file_path, file_name=file_name)
        return {"download_url": "/file-api/download?token=fake"}

    monkeypatch.setattr(service, "_build_export_download_info", fake_download_info)

    def export(display_name: str, version: str | None) -> str:
        isolated_registry.register_asset_adapter(
            _FakeAdapter(
                source_dir=agent_source, display_name=display_name, version=version
            ),
            replace=True,
        )
        return service.export_asset(
            {"kind": "agent_template", "local_id": "my-expert"}
        )["filename"]

    # 有显示名 + 有版本：两者都进文件名
    assert export("测试专家", "1.0.1") == "测试专家-1.0.1.zip"
    assert Path(captured["file_path"]).name == "测试专家-1.0.1.zip"
    with zipfile.ZipFile(captured["file_path"]) as archive:
        assert all(name.startswith("my-expert/") for name in archive.namelist())
    # 有显示名 + 无版本
    assert export("测试专家", None) == "测试专家.zip"
    # 无显示名：回退 asset_id，版本后缀照常
    assert export("", "1.0.1") == "my-expert-1.0.1.zip"
    assert export("", None) == "my-expert.zip"
    # 显示名含文件名非法字符：清洗后仍可用
    assert export('专家A:B*C?"<>|', None) == "专家A_B_C.zip"
    # 显示名清洗后为空：回退 asset_id，版本后缀照常
    assert export("***", "2.0") == "my-expert-2.0.zip"
    # 显示名命中 Windows 保留设备名：回退 asset_id（否则 Windows 部署
    # 落盘抛 OSError 收敛成 INTERNAL_ERROR）；带版本时同样保守回退
    assert export("NUL", None) == "my-expert.zip"
    assert export("con.txt", None) == "my-expert.zip"
    assert export("nul", "1.0") == "my-expert-1.0.zip"
    # 形似保留名但不命中（首个点号前片段不是设备名）：照常使用
    assert export("CONN", None) == "CONN.zip"
    assert export("con-v1", None) == "con-v1.zip"


def test_export_filename_truncates_overlong_display_name(
    workspace, isolated_registry, agent_source, monkeypatch
):
    """超长显示名按字节预算截断：文件名不因用户自由输入超出文件名单段
    上限、导出不会到落盘时才抛 OSError；截断不切断多字节字符，包内顶层
    目录名仍为 asset_id（导入契约不受影响）。"""
    captured: dict = {}

    def fake_download_info(file_path, file_name, **kwargs):
        captured.update(file_path=file_path, file_name=file_name)
        return {"download_url": "/file-api/download?token=fake"}

    monkeypatch.setattr(service, "_build_export_download_info", fake_download_info)
    long_name = "专" * 200  # 600 字节 UTF-8，远超文件名单段上限
    isolated_registry.register_asset_adapter(
        _FakeAdapter(source_dir=agent_source, display_name=long_name, version="1.0.0")
    )

    payload = service.export_asset(
        {"kind": "agent_template", "local_id": "my-expert"}
    )

    expected_stem = (
        long_name.encode("utf-8")[: service._MAX_EXPORT_STEM_BYTES].decode(
            "utf-8", "ignore"
        )
    )
    assert payload["filename"] == f"{expected_stem}-1.0.0.zip"
    # 整个文件名（主干 + 版本后缀 + .zip）远在 255 字节单段上限内
    assert len(payload["filename"].encode("utf-8")) <= 255
    assert Path(captured["file_path"]).name == payload["filename"]
    with zipfile.ZipFile(captured["file_path"]) as archive:
        assert all(name.startswith("my-expert/") for name in archive.namelist())


def test_export_prunes_stale_entries(workspace, isolated_registry, agent_source, monkeypatch):
    monkeypatch.setattr(
        service, "_build_export_download_info",
        lambda *a, **kw: {"download_url": "/file-api/download?token=fake"},
    )
    stale = assets_export_root() / "stale-export"
    stale.mkdir()
    (stale / "old.zip").write_bytes(b"x")
    stale_ts = time.time() - STAGING_TTL_SECONDS - 60
    os.utime(stale, (stale_ts, stale_ts))

    isolated_registry.register_asset_adapter(_FakeAdapter(source_dir=agent_source))
    service.export_asset({"kind": "agent_template", "local_id": "my-expert"})

    assert not stale.exists()


def test_export_without_adapter_is_forbidden(workspace, isolated_registry):
    with pytest.raises(AssetError) as excinfo:
        service.export_asset({"kind": "plugin", "local_id": "whatever"})
    assert excinfo.value.code == AssetErrorCode.EXPORT_FORBIDDEN


def test_export_adapter_errors_propagate(workspace, isolated_registry):
    isolated_registry.register_asset_adapter(_FakeAdapter(missing=True))
    with pytest.raises(AssetError) as excinfo:
        service.export_asset({"kind": "agent_template", "local_id": "ghost"})
    assert excinfo.value.code == AssetErrorCode.NOT_FOUND


@pytest.mark.parametrize(
    "params",
    [
        {"kind": "agent_template"},  # 缺 local_id
        {"kind": "expert", "local_id": "x"},  # 未知 kind
        {"kind": "agent_template", "local_id": "x", "items": [{"kind": "skill"}]},
        "not-a-dict",
    ],
)
def test_export_bad_params_raise_value_error(workspace, isolated_registry, params):
    with pytest.raises(ValueError):
        service.export_asset(params)


def test_export_empty_source_cleans_export_dir(workspace, isolated_registry, tmp_path):
    empty = tmp_path / "filtered-out"
    empty.mkdir()
    (empty / ".env").write_text("TOKEN=synthetic")
    isolated_registry.register_asset_adapter(_FakeAdapter(source_dir=empty))
    with pytest.raises(SafeArchiveError) as excinfo:
        service.export_asset({"kind": "agent_template", "local_id": "my-expert"})
    assert excinfo.value.code == "EMPTY_SOURCE"
    assert list(assets_export_root().iterdir()) == []


def test_export_token_failure_cleans_export_dir(workspace, isolated_registry, agent_source, monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("token backend down")

    monkeypatch.setattr(service, "_build_export_download_info", boom)
    isolated_registry.register_asset_adapter(_FakeAdapter(source_dir=agent_source))
    with pytest.raises(RuntimeError):
        service.export_asset({"kind": "agent_template", "local_id": "my-expert"})
    assert list(assets_export_root().iterdir()) == []


# -------------------------------------------------------------------- import


def test_import_happy_path_sniffed_kind(workspace, isolated_registry):
    zip_path = _stage_upload(
        "my-expert.zip",
        {"expert.json": '{"name": "demo"}', "README.md": "# demo\n"},
    )
    adapter = _FakeAdapter()
    isolated_registry.register_asset_adapter(adapter)
    before = _new_import_workdirs()

    payload = service.import_asset({"path": zip_path.as_posix()})

    assert payload == {
        "kind": "agent_template",
        "id": "my-expert",
        "pending_connectors": ["crm"],
    }
    assert adapter.imported_from is not None
    assert adapter.imported_from.name == "my-expert"
    # 临时工作目录用后即毁（成功路径）
    assert _new_import_workdirs() == before


def test_import_explicit_kind_skips_sniff(workspace, isolated_registry):
    # 无标记文件、根名与 zip 名一致：显式 kind 时不依赖嗅探
    zip_path = _stage_upload("pkg.zip", {"data.txt": "x"}, root_name="pkg")
    adapter = _FakeAdapter(marker="expert.json")
    isolated_registry.register_asset_adapter(adapter)
    payload = service.import_asset({"path": zip_path.as_posix(), "kind": "agent_templates"})
    assert payload["kind"] == "agent_template"
    assert payload["id"] == "pkg"


def test_import_rejects_path_outside_upload_root(workspace, isolated_registry, tmp_path):
    outside = tmp_path / "outside.zip"
    with zipfile.ZipFile(outside, "w") as archive:
        archive.writestr("my-expert/expert.json", "{}")
    isolated_registry.register_asset_adapter(_FakeAdapter())
    with pytest.raises(AssetError) as excinfo:
        service.import_asset({"path": outside.as_posix()})
    assert excinfo.value.code == AssetErrorCode.UNSAFE_PATH


def test_import_rejects_symlinked_path(workspace, isolated_registry):
    real = _stage_upload("real.zip", {"expert.json": "{}"})
    link = assets_upload_root() / "link.zip"
    link.symlink_to(real)
    isolated_registry.register_asset_adapter(_FakeAdapter())
    with pytest.raises(AssetError) as excinfo:
        service.import_asset({"path": link.as_posix()})
    assert excinfo.value.code == AssetErrorCode.UNSAFE_PATH


def test_import_rejects_missing_or_non_zip(workspace, isolated_registry):
    upload_dir = assets_upload_root() / "fake-upload"
    upload_dir.mkdir(parents=True, exist_ok=True)
    (upload_dir / "notes.txt").write_text("x")
    isolated_registry.register_asset_adapter(_FakeAdapter())
    for bad in (upload_dir / "gone.zip", upload_dir / "notes.txt"):
        with pytest.raises(AssetError) as excinfo:
            service.import_asset({"path": bad.as_posix()})
        assert excinfo.value.code == AssetErrorCode.INVALID_PACKAGE


def test_import_rejects_multi_root_package(workspace, isolated_registry):
    zip_path = assets_upload_root() / "fake-upload" / "multi.zip"
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path, "w") as archive:
        archive.writestr("a/f.txt", "1")
        archive.writestr("b/f.txt", "2")
    isolated_registry.register_asset_adapter(_FakeAdapter())
    with pytest.raises(AssetError) as excinfo:
        service.import_asset({"path": zip_path.as_posix()})
    assert excinfo.value.code == AssetErrorCode.INVALID_PACKAGE


def test_import_zipslip_raises_internal_code_for_entry_convergence(workspace, isolated_registry):
    zip_path = assets_upload_root() / "fake-upload" / "slip.zip"
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path, "w") as archive:
        archive.writestr("../evil.txt", "payload")
    isolated_registry.register_asset_adapter(_FakeAdapter())
    before = _new_import_workdirs()
    with pytest.raises(SafeArchiveError) as excinfo:
        service.import_asset({"path": zip_path.as_posix()})
    assert excinfo.value.code == "UNSAFE_PATH"
    # 失败路径同样回收临时工作目录
    assert _new_import_workdirs() == before


def test_import_unsupported_kind_hint(workspace, isolated_registry):
    zip_path = _stage_upload("p.zip", {"manifest.json": "{}"})
    with pytest.raises(AssetError) as excinfo:
        service.import_asset({"path": zip_path.as_posix(), "kind": "plugin"})
    assert excinfo.value.code == AssetErrorCode.INVALID_PACKAGE


def test_import_sniff_no_match(workspace, isolated_registry):
    zip_path = _stage_upload("p.zip", {"unknown.bin": "x"})
    isolated_registry.register_asset_adapter(_FakeAdapter(marker="expert.json"))
    with pytest.raises(AssetError) as excinfo:
        service.import_asset({"path": zip_path.as_posix()})
    assert excinfo.value.code == AssetErrorCode.INVALID_PACKAGE


def test_import_conflict_propagates(workspace, isolated_registry):
    zip_path = _stage_upload("dup.zip", {"expert.json": "{}"})
    isolated_registry.register_asset_adapter(
        _FakeAdapter(conflict_code=AssetErrorCode.ALREADY_EXISTS)
    )
    with pytest.raises(AssetError) as excinfo:
        service.import_asset({"path": zip_path.as_posix()})
    assert excinfo.value.code == AssetErrorCode.ALREADY_EXISTS


def test_import_terminal_state_discards_staged_package(workspace, isolated_registry):
    # 成功终态后服务端自清理暂存子目录（与 skills.import_upload 服务端
    # 终态回收同构），不再依赖前端 discard 或 TTL
    zip_path = _stage_upload("pkg.zip", {"expert.json": "{}"})
    staged_dir = zip_path.parent
    isolated_registry.register_asset_adapter(_FakeAdapter())
    service.import_asset({"path": zip_path.as_posix()})
    assert not staged_dir.exists()


def test_import_failure_discards_staged_package(workspace, isolated_registry):
    # 业务失败终态（无 manifest）同样回收暂存子目录；前端超时/断连不释放
    # 暂存包时由本清理兜底，不再残留到 TTL
    zip_path = _stage_upload("pkg.zip", {"data.txt": "x"})
    staged_dir = zip_path.parent
    isolated_registry.register_asset_adapter(_FakeAdapter(marker="expert.json"))
    with pytest.raises(AssetError):
        service.import_asset({"path": zip_path.as_posix()})
    assert not staged_dir.exists()


# --------------------------------------------------------------- stage_local


def test_stage_local_happy_path(workspace, tmp_path):
    source = tmp_path / "pack.zip"
    source.write_bytes(b"zip-bytes")

    payload = service.stage_local_asset({"path": str(source)})

    staged = Path(payload["path"])
    assert staged.name == "pack.zip"
    assert staged.is_file()
    assert staged.read_bytes() == b"zip-bytes"
    assert staged.is_relative_to(assets_upload_root())
    # 每次上传独立子目录，同名不冲突
    again = service.stage_local_asset({"path": str(source)})
    assert again["path"] != payload["path"]


def test_stage_local_rejects_bad_params(workspace):
    for params in ({}, {"path": ""}, {"path": "pack.zip"}, {"path": "/tmp/../pack.zip"}):
        with pytest.raises(ValueError):
            service.stage_local_asset(params)


def test_stage_local_rejects_symlink_and_missing(workspace, tmp_path):
    real = tmp_path / "real.zip"
    real.write_bytes(b"x")
    link = tmp_path / "link.zip"
    link.symlink_to(real)
    with pytest.raises(AssetError) as excinfo:
        service.stage_local_asset({"path": str(link)})
    assert excinfo.value.code == AssetErrorCode.UNSAFE_PATH
    with pytest.raises(AssetError) as excinfo:
        service.stage_local_asset({"path": str(tmp_path / "gone.zip")})
    assert excinfo.value.code == AssetErrorCode.INVALID_PACKAGE


def test_stage_local_rejects_non_zip_and_reserved_name(workspace, tmp_path):
    tar = tmp_path / "pack.tar"
    tar.write_bytes(b"x")
    with pytest.raises(AssetError) as excinfo:
        service.stage_local_asset({"path": str(tar)})
    assert excinfo.value.code == AssetErrorCode.INVALID_PACKAGE
    reserved = tmp_path / "con.zip"
    reserved.write_bytes(b"x")
    with pytest.raises(AssetError) as excinfo:
        service.stage_local_asset({"path": str(reserved)})
    assert excinfo.value.code == AssetErrorCode.UNSAFE_PATH


def test_stage_local_rejects_oversize(workspace, tmp_path):
    source = tmp_path / "big.zip"
    source.write_bytes(b"x" * 64)
    with pytest.raises(AssetError) as excinfo:
        service.stage_local_asset(
            {"path": str(source)}, limits=ArchiveLimits(zip_bytes=32)
        )
    assert excinfo.value.code == AssetErrorCode.LIMIT_EXCEEDED


def test_stage_local_prunes_stale_entries(workspace, tmp_path):
    stale_dir = assets_upload_root() / "stale"
    stale_dir.mkdir(parents=True)
    stale = stale_dir / "old.zip"
    stale.write_bytes(b"old")
    old = time.time() - STAGING_TTL_SECONDS - 60
    os.utime(stale, (old, old))
    os.utime(stale_dir, (old, old))
    source = tmp_path / "pack.zip"
    source.write_bytes(b"x")

    service.stage_local_asset({"path": str(source)})

    assert not stale_dir.exists()


def test_stage_local_then_import_roundtrip(workspace, isolated_registry, tmp_path):
    # stage_local 返回的暂存路径可被 assets.import 直接消费（契约两端同构）
    source = tmp_path / "expert.zip"
    with zipfile.ZipFile(source, "w") as archive:
        archive.writestr("my-expert/expert.json", '{"name": "demo"}')
    isolated_registry.register_asset_adapter(_FakeAdapter())

    staged = service.stage_local_asset({"path": str(source)})
    payload = service.import_asset(staged)

    assert payload["kind"] == "agent_template"
    assert payload["id"] == "my-expert"


# ------------------------------------------------------------------- handler


class _FakeSink:
    def __init__(self) -> None:
        self.responses: list = []

    async def send_response(self, response) -> None:
        self.responses.append(response)


def _make_ctx(
    params: dict,
    *,
    session_id: str | None = None,
    user_id: str = "",
    metadata: dict | None = None,
) -> SimpleNamespace:
    return SimpleNamespace(
        request=SimpleNamespace(
            request_id="req-1",
            channel_id="chan-1",
            session_id=session_id,
            user_id=user_id,
            params=params,
            metadata=metadata,
        ),
        sink=_FakeSink(),
    )


def _run(coro):
    return asyncio.run(coro)


def test_handler_export_ok(workspace, isolated_registry, agent_source, monkeypatch):
    from jiuwenswarm.server.handlers.assets import handle_assets_export

    captured: dict = {}

    def fake_download_info(*args, **kwargs):
        captured.update(kwargs)
        return {"download_url": "/file-api/download?token=fake"}

    monkeypatch.setattr(service, "_build_export_download_info", fake_download_info)
    isolated_registry.register_asset_adapter(_FakeAdapter(source_dir=agent_source))
    ctx = _make_ctx(
        {"kind": "agent_template", "local_id": "my-expert"},
        session_id="sess-9",
        user_id="user-9",
        metadata={"trace-id": "t-9"},
    )
    _run(handle_assets_export(ctx))
    response = ctx.sink.responses[0]
    assert response.ok is True
    assert response.request_id == "req-1"
    assert response.channel_id == "chan-1"
    # 请求 metadata 原样透传进响应（与 session_assets 等兄弟 handler 一致）
    assert response.metadata == {"trace-id": "t-9"}
    assert response.payload["filename"] == "my-expert.zip"
    # 会话与用户身份进入 token 签发（AgentOS 下载代理依赖 user_id 查询参数）
    assert captured["session_id"] == "sess-9"
    assert captured["user_id"] == "user-9"


def test_handler_export_converges_errors(workspace, isolated_registry, monkeypatch):
    from jiuwenswarm.server.handlers.assets import handle_assets_export

    # 契约异常透传
    isolated_registry.register_asset_adapter(_FakeAdapter(missing=True))
    ctx = _make_ctx({"kind": "agent_template", "local_id": "ghost"})
    _run(handle_assets_export(ctx))
    payload = ctx.sink.responses[0].payload
    assert ctx.sink.responses[0].ok is False
    assert payload["code"] == "ASSET_NOT_FOUND"

    # 参数非法 → INVALID_PARAMS
    ctx = _make_ctx({"kind": "agent_template"})
    _run(handle_assets_export(ctx))
    assert ctx.sink.responses[0].payload["code"] == "INVALID_PARAMS"

    # 带内部码异常 → 查表收敛
    monkeypatch.setattr(
        service, "export_asset",
        lambda *a, **kw: (_ for _ in ()).throw(SafeArchiveError("UNSAFE_PATH")),
    )
    ctx = _make_ctx({"kind": "agent_template", "local_id": "x"})
    _run(handle_assets_export(ctx))
    assert ctx.sink.responses[0].payload["code"] == "ASSET_UNSAFE_PATH"

    # 未知异常 → INTERNAL_ERROR 兜底
    monkeypatch.setattr(
        service, "export_asset",
        lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("boom")),
    )
    ctx = _make_ctx({"kind": "agent_template", "local_id": "x"})
    _run(handle_assets_export(ctx))
    assert ctx.sink.responses[0].payload["code"] == "INTERNAL_ERROR"


def test_handler_import_ok_and_error(workspace, isolated_registry):
    from jiuwenswarm.server.handlers.assets import handle_assets_import

    zip_path = _stage_upload("my-expert.zip", {"expert.json": "{}"})
    isolated_registry.register_asset_adapter(_FakeAdapter())
    ctx = _make_ctx({"path": zip_path.as_posix()})
    _run(handle_assets_import(ctx))
    response = ctx.sink.responses[0]
    assert response.ok is True
    assert response.payload == {
        "kind": "agent_template",
        "id": "my-expert",
        "pending_connectors": ["crm"],
    }

    ctx = _make_ctx({"path": "/tmp/not-staged.zip"})
    _run(handle_assets_import(ctx))
    response = ctx.sink.responses[0]
    assert response.ok is False
    assert response.payload["code"] == "ASSET_UNSAFE_PATH"


def test_service_roundtrip_export_then_import(workspace, isolated_registry, agent_source, monkeypatch):
    """导出产物直接回灌导入：包格式、嗅探与 id 全链路一致。"""
    captured: dict = {}

    def fake_download_info(file_path, file_name, **kwargs):
        captured["file_path"] = file_path
        return {"download_url": "/file-api/download?token=fake"}

    monkeypatch.setattr(service, "_build_export_download_info", fake_download_info)
    adapter = _FakeAdapter(source_dir=agent_source)
    isolated_registry.register_asset_adapter(adapter)

    exported = service.export_asset(
        {"kind": "agent_template", "local_id": "my-expert", "version": "2.0.0"}
    )
    # 把导出产物挪进上传暂存根，模拟前端下载后再上传
    staged = assets_upload_root() / "roundtrip"
    staged.mkdir(parents=True, exist_ok=True)
    staged_zip = staged / exported["filename"]
    staged_zip.write_bytes(Path(captured["file_path"]).read_bytes())

    payload = service.import_asset({"path": staged_zip.as_posix()})
    assert payload == {
        "kind": "agent_template",
        "id": "my-expert",
        "pending_connectors": ["crm"],
    }
    assert adapter.imported_from is not None
    # 导入返回后临时目录已销毁，适配器只能在导入期间拿到内容
    assert not adapter.imported_from.exists()
    assert adapter.imported_files["expert.json"] == b'{"name": "demo"}'
    assert adapter.imported_files["README.md"] == b"# demo\n"
    assert hashlib.sha256(staged_zip.read_bytes()).hexdigest() == exported["sha256"]


# ---------------------------------------------------------- WS 适配器入口


def _make_ws_request(method, params: dict, *, session_id: str | None = "sess-ws", user_id: str = ""):
    from jiuwenswarm.common.schema.agent import AgentRequest

    return AgentRequest(
        request_id="req-ws",
        channel_id="chan-ws",
        session_id=session_id,
        req_method=method,
        params=params,
        user_id=user_id,
    )


def test_ws_adapter_export_then_import(workspace, isolated_registry, agent_source, monkeypatch):
    from jiuwenswarm.common.schema.message import ReqMethod
    from jiuwenswarm.server.runtime.agent_adapter import interface as interface_module

    captured: dict = {}

    def fake_download_info(file_path, file_name, **kwargs):
        captured["file_path"] = file_path
        captured.update(kwargs)
        return {"download_url": "/file-api/download?token=fake"}

    monkeypatch.setattr(service, "_build_export_download_info", fake_download_info)
    isolated_registry.register_asset_adapter(_FakeAdapter(source_dir=agent_source))
    swarm = interface_module.JiuWenSwarm()

    resp = _run(swarm._handle_assets_package_request(
        _make_ws_request(
            ReqMethod.ASSETS_EXPORT,
            {"kind": "agent_template", "local_id": "my-expert"},
            user_id="user-ws",
        )
    ))
    assert resp.ok is True
    assert resp.request_id == "req-ws"
    assert resp.channel_id == "chan-ws"
    assert resp.payload["filename"] == "my-expert.zip"
    # 会话与用户身份进入 token 签发（AgentOS 下载代理依赖 user_id 查询参数）
    assert captured["session_id"] == "sess-ws"
    assert captured["user_id"] == "user-ws"

    # 导出产物挪进上传暂存根后回灌导入，WS 入口全链路可用
    staged_dir = assets_upload_root() / "ws-roundtrip"
    staged_dir.mkdir(parents=True, exist_ok=True)
    staged_zip = staged_dir / Path(captured["file_path"]).name
    staged_zip.write_bytes(Path(captured["file_path"]).read_bytes())

    resp = _run(swarm._handle_assets_package_request(
        _make_ws_request(ReqMethod.ASSETS_IMPORT, {"path": staged_zip.as_posix()})
    ))
    assert resp.ok is True
    assert resp.payload == {
        "kind": "agent_template",
        "id": "my-expert",
        "pending_connectors": ["crm"],
    }


def test_runtime_asset_transfer_does_not_create_session(
    workspace, isolated_registry, agent_source, monkeypatch,
):
    from unittest.mock import AsyncMock

    from jiuwenswarm.common.schema.agent import AgentRequest
    from jiuwenswarm.common.schema.message import ReqMethod
    from jiuwenswarm.runtime import AgentRuntime
    from jiuwenswarm.server.runtime.agent_adapter.interface import JiuWenSwarm
    from jiuwenswarm.server.runtime.session import session_metadata

    monkeypatch.setattr(
        service, "_build_export_download_info",
        lambda *args, **kwargs: {"download_url": "/file-api/download?token=fake"},
    )
    adapter = _FakeAdapter(source_dir=agent_source)
    isolated_registry.register_asset_adapter(adapter)
    sessions_dir = workspace / "sessions"
    monkeypatch.setattr(session_metadata, "get_agent_sessions_dir", lambda: sessions_dir)
    runtime = AgentRuntime(initializer=AsyncMock())

    async def get_agent_for_request(request, *, mode, sub_mode, admit_request):
        admit_request()
        return JiuWenSwarm()

    monkeypatch.setattr(runtime.agent_manager, "get_agent_for_request", get_agent_for_request)

    async def invoke(method, params):
        events = await runtime.invoke(
            AgentRequest(
                request_id=method.value,
                channel_id="web",
                session_id=f"sess_{method.name.lower()}",
                req_method=method,
                params=params,
            ),
            trigger_hook=False,
        )
        response = events[-1]
        assert response.ok, response.payload
        assert session_metadata.flush_pending_writes()
        assert not list(sessions_dir.glob("*/metadata.json")), method
        return response.payload

    async def roundtrip():
        try:
            exported = await invoke(
                ReqMethod.ASSETS_EXPORT, {"kind": "agent_template", "local_id": "my-expert"},
            )
            assert exported["filename"] == "my-expert.zip"
            (archive_path,) = assets_export_root().glob("*/my-expert.zip")
            with zipfile.ZipFile(archive_path) as archive:
                assert archive.read("my-expert/expert.json") == (agent_source / "expert.json").read_bytes()

            staged = await invoke(ReqMethod.ASSETS_STAGE_LOCAL, {"path": str(archive_path)})
            staged_path = staged["path"]
            assert Path(staged_path).read_bytes() == archive_path.read_bytes()
            imported = await invoke(ReqMethod.ASSETS_IMPORT, {"path": staged_path})
            assert imported == {"kind": "agent_template", "id": "my-expert", "pending_connectors": ["crm"]}
            assert adapter.imported_files["expert.json"] == (agent_source / "expert.json").read_bytes()

            # 发布说明别名走同一个 AgentRuntime.invoke 路径：同样不得产生会话 metadata，
            # 且导出结果与 assets.export(kind=agent_template) 等价。
            aliased = await invoke(ReqMethod.AGENT_TEMPLATES_EXPORT_LOCAL, {"local_id": "my-expert"})
            assert aliased["filename"] == exported["filename"]
        finally:
            await runtime.close()

    _run(roundtrip())


def test_asset_export_aliases_are_stateless() -> None:
    """agent_templates/agent_groups export_local 别名必须与 assets.export 同属无状态 RPC。

    别名不在 is_stateless_method_request 的显式元组里，靠 ``agent_templates.`` /
    ``agent_groups.`` 前缀命中；这里把判定钉住，避免前缀规则被收窄后悄悄退回
    “走会话准备、给不存在的 session 写 metadata”。
    """
    from jiuwenswarm.common.schema.agent import AgentRequest
    from jiuwenswarm.common.schema.message import ReqMethod
    from jiuwenswarm.runtime.service import is_stateless_method_request

    for method in (
        ReqMethod.ASSETS_EXPORT,
        ReqMethod.AGENT_TEMPLATES_EXPORT_LOCAL,
        ReqMethod.AGENT_GROUPS_EXPORT_LOCAL,
    ):
        request = AgentRequest(
            request_id=method.value,
            channel_id="web",
            session_id="sess_alias_stateless",
            req_method=method,
            params={},
        )
        assert is_stateless_method_request(request) is True, method

    # 负向对照：会话类 RPC 仍是“要走会话准备”的一侧，确认判定不是恒真。
    session_request = AgentRequest(
        request_id="session.create",
        channel_id="web",
        session_id="sess_alias_stateless",
        req_method=ReqMethod.SESSION_CREATE,
        params={},
    )
    assert is_stateless_method_request(session_request) is False


def test_ws_adapter_error_convergence_and_passthrough(workspace, isolated_registry):
    from jiuwenswarm.common.schema.message import ReqMethod
    from jiuwenswarm.server.runtime.agent_adapter import interface as interface_module

    isolated_registry.register_asset_adapter(_FakeAdapter(missing=True))
    swarm = interface_module.JiuWenSwarm()

    # 契约异常：与 HTTP 入口同错同码
    resp = _run(swarm._handle_assets_package_request(
        _make_ws_request(
            ReqMethod.ASSETS_EXPORT, {"kind": "agent_template", "local_id": "ghost"}
        )
    ))
    assert resp.ok is False
    assert resp.payload["code"] == "ASSET_NOT_FOUND"

    # 参数非法 → INVALID_PARAMS
    resp = _run(swarm._handle_assets_package_request(
        _make_ws_request(ReqMethod.ASSETS_IMPORT, {})
    ))
    assert resp.ok is False
    assert resp.payload["code"] == "INVALID_PARAMS"

    # 非 assets.* 方法不归本入口处理
    assert _run(swarm._handle_assets_package_request(
        _make_ws_request(ReqMethod.SESSION_ASSETS_LIST, {})
    )) is None


# ------------------------------------------------- 发布说明 export_local 别名


def test_handler_export_aliases_match_release_note(workspace, isolated_registry, agent_source, monkeypatch):
    from jiuwenswarm.server.handlers.assets import (
        handle_agent_groups_export_local,
        handle_agent_templates_export_local,
    )

    monkeypatch.setattr(
        service, "_build_export_download_info",
        lambda *args, **kwargs: {"download_url": "/file-api/download?token=fake"},
    )
    isolated_registry.register_asset_adapter(_FakeAdapter(source_dir=agent_source))
    isolated_registry.register_asset_adapter(_FakeAdapter(kind=AssetKind.AGENT_GROUP, source_dir=agent_source))

    ctx = _make_ctx({"local_id": "my-expert"}, session_id="sess-9", metadata={"trace-id": "t-9"})
    _run(handle_agent_templates_export_local(ctx))
    response = ctx.sink.responses[0]
    assert response.ok is True
    assert response.metadata == {"trace-id": "t-9"}
    assert response.payload["filename"] == "my-expert.zip"

    # 包管理目录 RPC 惯用的 id 键兼容为统一契约的 local_id
    ctx = _make_ctx({"id": "my-expert"})
    _run(handle_agent_templates_export_local(ctx))
    assert ctx.sink.responses[0].ok is True
    assert ctx.sink.responses[0].payload["filename"] == "my-expert.zip"

    ctx = _make_ctx({"local_id": "my-group"})
    _run(handle_agent_groups_export_local(ctx))
    assert ctx.sink.responses[0].ok is True
    assert ctx.sink.responses[0].payload["filename"] == "my-group.zip"

    # 别名已锁定 kind：显式传入不匹配的 kind 拒绝为 INVALID_PARAMS
    ctx = _make_ctx({"kind": "agent_group", "local_id": "my-expert"})
    _run(handle_agent_templates_export_local(ctx))
    assert ctx.sink.responses[0].ok is False
    assert ctx.sink.responses[0].payload["code"] == "INVALID_PARAMS"


def test_ws_adapter_export_aliases(workspace, isolated_registry, agent_source, monkeypatch):
    from jiuwenswarm.common.schema.message import ReqMethod
    from jiuwenswarm.server.runtime.agent_adapter import interface as interface_module

    monkeypatch.setattr(
        service, "_build_export_download_info",
        lambda *args, **kwargs: {"download_url": "/file-api/download?token=fake"},
    )
    isolated_registry.register_asset_adapter(_FakeAdapter(source_dir=agent_source))
    isolated_registry.register_asset_adapter(_FakeAdapter(kind=AssetKind.AGENT_GROUP, source_dir=agent_source))
    swarm = interface_module.JiuWenSwarm()

    from_template = _run(swarm._handle_assets_package_request(
        _make_ws_request(ReqMethod.AGENT_TEMPLATES_EXPORT_LOCAL, {"local_id": "my-expert"}, user_id="user-ws")
    ))
    assert from_template.ok is True
    assert from_template.payload["filename"] == "my-expert.zip"

    from_group = _run(swarm._handle_assets_package_request(
        _make_ws_request(ReqMethod.AGENT_GROUPS_EXPORT_LOCAL, {"id": "my-group"})
    ))
    assert from_group.ok is True
    assert from_group.payload["filename"] == "my-group.zip"

    # 入参里的 kind 与别名不一致 → INVALID_PARAMS（与 HTTP 入口同错同码）
    mismatch = _run(swarm._handle_assets_package_request(
        _make_ws_request(
            ReqMethod.AGENT_TEMPLATES_EXPORT_LOCAL,
            {"kind": "agent_group", "local_id": "my-expert"},
        )
    ))
    assert mismatch.ok is False
    assert mismatch.payload["code"] == "INVALID_PARAMS"


def test_export_asset_alias_rejects_unknown_method(workspace, isolated_registry):
    with pytest.raises(ValueError, match="unsupported export alias method"):
        service.export_asset_alias("agent_templates.unknown", {"local_id": "x"})
