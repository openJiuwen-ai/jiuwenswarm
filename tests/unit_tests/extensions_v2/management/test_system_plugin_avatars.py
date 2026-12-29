# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Local system plugin images use signed downloads or bounded inline SVGs."""

import json
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest

from jiuwenswarm.common.file_download_token import WebFileDownloadManager
from jiuwenswarm.extensions_v2.management import adapter, catalog

from .support import write_package


def test_local_avatar_and_preview_use_signed_downloads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = WebFileDownloadManager(secret="system-plugin-avatar-test")
    monkeypatch.setattr(WebFileDownloadManager, "_instance", manager)
    monkeypatch.setattr("jiuwenswarm.common.paths._workspace_base_dir", tmp_path)
    root = write_package(tmp_path / "installed")
    manifest = root / "manifest.json"
    document = json.loads(manifest.read_text(encoding="utf-8"))
    document["display"]["avatar"] = "assets/avatar.png"
    manifest.write_text(json.dumps(document), encoding="utf-8")
    image = b"x" * (1024 * 1024)
    (root / "assets").mkdir()
    (root / "assets/avatar.png").write_bytes(image)
    preview = b"p" * (5 * 1024 * 1024)
    (root / "assets/preview.png").write_bytes(preview)
    state = SimpleNamespace(active=[], installed=[root])
    cards = catalog.list_mine(tmp_path / "examples", state)
    entry = catalog.entry_from_root(root)
    assert entry is not None
    detail = catalog.project_detail(entry, state)
    assert "preview" not in cards[0]
    for source, expected in (
        (cards[0]["avatar"], image),
        (detail["avatar"], image),
        (detail["preview"], preview),
    ):
        url = urlsplit(source)
        assert url.path == "/file-api/download"
        query = parse_qs(url.query)
        assert query["inline"] == ["1"]
        claims = manager.validate_token(query["token"][0])
        assert claims is not None and Path(claims["path"]).read_bytes() == expected


def test_local_preview_rejects_missing_oversized_and_symlinked_images(tmp_path: Path) -> None:
    root = tmp_path / "pkg"
    assets = root / "assets"
    assets.mkdir(parents=True)
    preview = assets / "preview.png"
    assert catalog._preview_image(root) is None
    preview.write_bytes(b"x" * (5 * 1024 * 1024 + 1))
    assert catalog._preview_image(root) is None
    preview.unlink()
    target = root / "other.png"
    target.write_bytes(b"image")
    preview.symlink_to(target)
    assert catalog._preview_image(root) is None


def test_local_avatar_limits_and_path_boundaries(tmp_path: Path) -> None:
    package = tmp_path / "pkg"
    package.mkdir()
    original = tmp_path / "outside.png"
    original.write_bytes(b"outside")
    (package / "link.png").symlink_to(original)
    (package / "big.png").write_bytes(b"x" * (1024 * 1024 + 1))
    (package / "other.gif").write_bytes(b"image")
    (package / "big.svg").write_bytes(b"x" * (64 * 1024 + 1))
    for name in ("../outside.png", str(original), "link.png", "big.png", "other.gif", "big.svg"):
        assert catalog._avatar(package, {"avatar": name}) is None


def test_inline_svg_budget_applies_per_page_without_mutating_cards(tmp_path: Path) -> None:
    (tmp_path / "icon.svg").write_bytes(b"<svg/>".ljust(64 * 1024))
    avatar = catalog._avatar(tmp_path, {"avatar": "icon.svg"})
    assert avatar and avatar.startswith("data:image/svg+xml;base64,")
    cards = [{"id": str(i), "avatar": avatar} for i in range(30)]
    cards.append({"id": "remote", "avatar": "https://example.test/icon.png"})
    for page, size in ((None, None), (1, 15), (2, 15)):
        request = adapter._Request(scope="mine", page=page, page_size=size)
        result = adapter._finalize_system_catalog(cards, request)
        items = result["items"]
        assert items == result["packages"] and result["total"] == len(cards)
        assert items[0]["avatar"] == avatar
        assert sum(len(item["avatar"] or "") for item in items if item["id"] != "remote") <= 512 * 1024
        assert any(item["avatar"] is None for item in items)
        if page is None:
            assert items[-1] == cards[-1]
    assert all(item["avatar"] == avatar for item in cards[:-1])
