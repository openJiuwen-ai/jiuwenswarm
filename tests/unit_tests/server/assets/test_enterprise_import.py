# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""企业版 assets.import / assets.stage_url 收紧。"""

from __future__ import annotations

import uuid
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from jiuwenswarm.server.runtime.assets import service
from jiuwenswarm.server.runtime.assets.contract import AssetKind
from jiuwenswarm.server.runtime.assets.errors import AssetError, AssetErrorCode
from jiuwenswarm.server.runtime.assets.registry import ImportOutcome
from jiuwenswarm.common.safe_archive import ArchiveLimits
from jiuwenswarm.server.runtime.assets.staging import assets_upload_root


class _FakeAdapter:
    def __init__(self, kind: AssetKind = AssetKind.AGENT_TEMPLATE) -> None:
        self.kind = kind

    def sniff_package(self, package_dir: Path) -> bool:
        manifest = package_dir / "manifest.json"
        if not manifest.is_file():
            return False
        text = manifest.read_text(encoding="utf-8")
        return f'"package_type": "{self.kind.value}"' in text or (
            self.kind == AssetKind.SKILL and (package_dir / "SKILL.md").is_file()
        )

    def import_package(self, package_dir: Path) -> ImportOutcome:
        return ImportOutcome(asset_id=package_dir.name)


def _stage_zip(name: str, files: dict[str, str], root_name: str) -> Path:
    upload_root = assets_upload_root()
    dest_dir = upload_root / uuid.uuid4().hex
    dest_dir.mkdir(parents=True, exist_ok=True)
    zip_path = dest_dir / name
    with zipfile.ZipFile(zip_path, "w") as archive:
        for relative, content in files.items():
            archive.writestr(f"{root_name}/{relative}", content)
    return zip_path


@pytest.fixture
def workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    root = tmp_path / "ws"
    root.mkdir()
    monkeypatch.setattr("jiuwenswarm.common.paths.get_workspace_dir", lambda: root)
    return root


@pytest.fixture
def isolated_registry(monkeypatch: pytest.MonkeyPatch):
    from jiuwenswarm.server.runtime.assets import registry

    monkeypatch.setattr(registry, "_ADAPTERS", {})
    return registry


def test_enterprise_import_requires_kind(workspace, isolated_registry, monkeypatch):
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    zip_path = _stage_zip(
        "expert.zip",
        {"manifest.json": '{"package_type": "agent_template"}'},
        "expert",
    )
    isolated_registry.register_asset_adapter(_FakeAdapter())
    with pytest.raises(AssetError) as excinfo:
        service.import_asset({"path": zip_path.as_posix()})
    assert excinfo.value.code == AssetErrorCode.KIND_REQUIRED


def test_enterprise_import_rejects_skill_kind(workspace, isolated_registry, monkeypatch):
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    zip_path = _stage_zip("skill.zip", {"SKILL.md": "# demo\n"}, "skill")
    isolated_registry.register_asset_adapter(_FakeAdapter(AssetKind.SKILL))
    with pytest.raises(AssetError) as excinfo:
        service.import_asset({"path": zip_path.as_posix(), "kind": "skill"})
    assert excinfo.value.code == AssetErrorCode.KIND_NOT_ALLOWED


def test_enterprise_import_rejects_kind_mismatch(workspace, isolated_registry, monkeypatch):
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    zip_path = _stage_zip(
        "team.zip",
        {"manifest.json": '{"package_type": "agent_group"}'},
        "team",
    )
    isolated_registry.register_asset_adapter(_FakeAdapter(AssetKind.AGENT_TEMPLATE))
    isolated_registry.register_asset_adapter(_FakeAdapter(AssetKind.AGENT_GROUP))
    with pytest.raises(AssetError) as excinfo:
        service.import_asset({"path": zip_path.as_posix(), "kind": "agent_template"})
    assert excinfo.value.code == AssetErrorCode.KIND_NOT_ALLOWED


def test_enterprise_import_rejects_skills_without_flag(
    workspace, isolated_registry, monkeypatch
):
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    zip_path = _stage_zip(
        "expert.zip",
        {
            "manifest.json": '{"package_type": "agent_template", "skills": ["demo"]}',
            "skills/demo/SKILL.md": "# demo\n",
        },
        "expert",
    )
    isolated_registry.register_asset_adapter(_FakeAdapter())
    with pytest.raises(AssetError) as excinfo:
        service.import_asset(
            {"path": zip_path.as_posix(), "kind": "agent_template"},
            metadata={},
        )
    assert excinfo.value.code == AssetErrorCode.UPLOAD_SKILL_DISABLED


def test_enterprise_import_allows_skills_with_flag(
    workspace, isolated_registry, monkeypatch
):
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    zip_path = _stage_zip(
        "expert.zip",
        {
            "manifest.json": '{"package_type": "agent_template", "skills": ["demo"]}',
            "skills/demo/SKILL.md": "# demo\n",
        },
        "expert",
    )
    isolated_registry.register_asset_adapter(_FakeAdapter())
    payload = service.import_asset(
        {"path": zip_path.as_posix(), "kind": "agent_template"},
        metadata={"allow_local_skill_upload": True},
    )
    assert payload["id"] == "expert"


def _metadata_from_headers(headers: dict[str, str]) -> dict:
    from starlette.requests import Request

    from jiuwenswarm.server.agent_http_routes import _rebuild_identity_from_headers

    request = Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/api/v1/assets/import",
            "headers": [
                (name.lower().encode("latin-1"), value.encode("latin-1"))
                for name, value in headers.items()
            ],
        }
    )
    _user_id, metadata = _rebuild_identity_from_headers(request)
    return metadata or {}


@pytest.mark.parametrize(
    ("headers", "allowed"),
    [
        ({"X-Jiuwenswarm-Allow-Local-Skill-Upload": "1"}, True),
        ({"X-Jiuwenswarm-Allow-Local-Skill-Upload": "0"}, False),
        ({}, False),
    ],
)
def test_enterprise_import_skill_flag_from_rest_headers(
    workspace, isolated_registry, monkeypatch, headers, allowed
):
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    zip_path = _stage_zip(
        "expert.zip",
        {
            "manifest.json": '{"package_type": "agent_group", "skills": ["demo"]}',
            "skills/demo/SKILL.md": "# demo\n",
        },
        "expert",
    )
    isolated_registry.register_asset_adapter(_FakeAdapter(AssetKind.AGENT_GROUP))
    metadata = _metadata_from_headers({"X-User-Id": "u", **headers})
    params = {"path": zip_path.as_posix(), "kind": "agent_group"}
    if allowed:
        assert service.import_asset(params, metadata=metadata)["id"] == "expert"
        return
    with pytest.raises(AssetError) as excinfo:
        service.import_asset(params, metadata=metadata)
    assert excinfo.value.code == AssetErrorCode.UPLOAD_SKILL_DISABLED


def test_stage_url_rejects_foreign_prefix(workspace, monkeypatch):
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")

    class _Store:
        @classmethod
        def from_env(cls):
            return cls()

        def read(self, url: str, prefix: str) -> bytes:
            raise ValueError("attachment does not belong to the current context")

    monkeypatch.setattr(
        "jiuwenswarm.common.obs_files.AttachmentStore",
        _Store,
    )
    monkeypatch.setattr(
        "jiuwenswarm.enterprise.tenant.tenant_identity.extract_triple",
        lambda request: ("g", "b", "u"),
    )
    request = SimpleNamespace(metadata={})
    with pytest.raises(AssetError) as excinfo:
        service.stage_url_asset(
            {"url": "https://obs.example/other.zip", "name": "expert.zip"},
            request,
        )
    assert excinfo.value.code == AssetErrorCode.UNSAFE_PATH


def test_stage_url_writes_into_upload_root(workspace, monkeypatch):
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    payload_bytes = b"PK\x03\x04fake-zip"

    class _Store:
        @classmethod
        def from_env(cls):
            return cls()

        def read(self, url: str, prefix: str) -> bytes:
            assert prefix.startswith("uploads/")
            return payload_bytes

    monkeypatch.setattr("jiuwenswarm.common.obs_files.AttachmentStore", _Store)
    monkeypatch.setattr(
        "jiuwenswarm.enterprise.tenant.tenant_identity.extract_triple",
        lambda request: ("g", "b", "u"),
    )
    result = service.stage_url_asset(
        {"url": "https://obs.example/expert.zip", "name": "expert.zip"},
        SimpleNamespace(),
    )
    staged = Path(result["path"])
    assert staged.is_file()
    assert staged.read_bytes() == payload_bytes
    assert staged.resolve().is_relative_to(assets_upload_root().resolve())


def test_stage_url_rejects_personal_edition(workspace, monkeypatch):
    monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)
    with pytest.raises(AssetError) as excinfo:
        service.stage_url_asset(
            {"url": "https://obs.example/expert.zip", "name": "expert.zip"},
            SimpleNamespace(),
        )
    assert excinfo.value.code == AssetErrorCode.KIND_NOT_ALLOWED


def test_stage_url_rejects_oversize(workspace, monkeypatch):
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    payload_bytes = b"PK\x03\x04too-big"

    class _Store:
        @classmethod
        def from_env(cls):
            return cls()

        def read(self, url: str, prefix: str) -> bytes:
            return payload_bytes

    monkeypatch.setattr("jiuwenswarm.common.obs_files.AttachmentStore", _Store)
    monkeypatch.setattr(
        "jiuwenswarm.enterprise.tenant.tenant_identity.extract_triple",
        lambda request: ("g", "b", "u"),
    )
    with pytest.raises(AssetError) as excinfo:
        service.stage_url_asset(
            {"url": "https://obs.example/expert.zip", "name": "expert.zip"},
            SimpleNamespace(),
            limits=ArchiveLimits(zip_bytes=4),
        )
    assert excinfo.value.code == AssetErrorCode.LIMIT_EXCEEDED
