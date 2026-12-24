# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import asyncio
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import sys
import threading
import zipfile

import httpx
import pytest
from packaging.tags import Tag

from jiuwenswarm.common import paths, ptc_native
from jiuwenswarm.common.ptc_native_manifest import parse_manifest


@pytest.fixture
def release(tmp_path, monkeypatch):
    root = tmp_path / "cache" / "ptc-v8"
    wheels = root / "wheels"
    wheels.mkdir(parents=True)
    filename = "jiuwenswarm_ptc_v8-0.1.0-cp311-abi3-win_amd64.whl"
    wheel = wheels / filename
    dist_info = "jiuwenswarm_ptc_v8-0.1.0.dist-info"
    with zipfile.ZipFile(wheel, "w") as archive:
        archive.writestr(f"{dist_info}/METADATA", "Name: jiuwenswarm-ptc-v8\nVersion: 0.1.0\n")
        archive.writestr(f"{dist_info}/WHEEL", "Root-Is-Purelib: false\nTag: cp311-abi3-win_amd64\n")
    manifest = {"schema_version": 1, "native_version": "0.1.0", "artifacts": [{
        "filename": filename, "size": wheel.stat().st_size, "sha256": hashlib.sha256(wheel.read_bytes()).hexdigest(),
        "urls": ["https://artifacts.example/primary", "https://artifacts.example/mirror"],
    }]}
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    monkeypatch.setattr(ptc_native, "_MANIFEST", manifest_path)
    monkeypatch.setattr(ptc_native, "_TASKS", {})
    monkeypatch.setattr(ptc_native, "sys_tags", lambda: iter([Tag("cp311", "abi3", "win_amd64")]))
    monkeypatch.setattr(paths, "get_root_dir", lambda: tmp_path)
    return root, wheel, manifest


def _fake_install(wheel, target):
    target.mkdir()
    (target / "jiuwenswarm_ptc_v8.py").write_text("VALUE = 42\n", encoding="utf-8")


@pytest.mark.parametrize("field,value", [
    ("filename", "../jiuwenswarm_ptc_v8-0.1.0-cp311-abi3-win_amd64.whl"),
    ("filename", "jiuwenswarm_ptc_v8-0.2.0-cp311-abi3-win_amd64.whl"),
    ("filename", "jiuwenswarm_ptc_v8-0.1.0-py3-none-any.whl"),
    ("size", -1), ("sha256", "bad"), ("urls", ["http://artifacts.example/file"]),
])
def test_reject_invalid_manifest(release, field, value):
    _, _, manifest = release
    manifest["artifacts"][0][field] = value
    with pytest.raises(ValueError):
        parse_manifest(manifest)


def test_unsupported_platform_does_not_download(release, monkeypatch):
    root, _, _ = release
    monkeypatch.setattr(ptc_native, "sys_tags", lambda: iter([Tag("cp311", "abi3", "macosx_11_0_arm64")]))
    with pytest.raises(ptc_native.NativePreparationError, match="No compatible"):
        ptc_native._prepare(root)


def test_offline_cache_reuse_and_repair(release, monkeypatch):
    root, wheel, _ = release
    monkeypatch.setattr(ptc_native, "_install", _fake_install)
    monkeypatch.setattr(ptc_native, "_download", lambda *args: pytest.fail("offline should not download"))
    original = ptc_native._prepare(root)
    assert ptc_native._prepare(root) == original
    (original / "jiuwenswarm_ptc_v8.py").write_text("corrupt", encoding="utf-8")
    repaired = ptc_native._prepare(root)
    assert repaired != original
    assert (repaired / "jiuwenswarm_ptc_v8.py").read_text() == "VALUE = 42\n"
    wheel.unlink()
    assert ptc_native._prepare(root) == repaired


def test_mirror_fallback_after_hash_failure(release, monkeypatch):
    root, wheel, _ = release
    data = wheel.read_bytes()
    wheel.unlink()
    calls = []
    real_client = httpx.Client

    def respond(request):
        calls.append(str(request.url))
        content = b"x" * len(data) if request.url.path == "/primary" else data
        return httpx.Response(200, content=content)

    monkeypatch.setattr(ptc_native.httpx, "Client", lambda **kw: real_client(transport=httpx.MockTransport(respond), **kw))
    monkeypatch.setattr(ptc_native, "_install", _fake_install)
    assert ptc_native._prepare(root).is_dir()
    assert calls == ["https://artifacts.example/primary", "https://artifacts.example/mirror"]


def test_failed_install_leaves_no_ready_record_and_retries(release, monkeypatch):
    root, _, _ = release

    def failed(wheel, target):
        _fake_install(wheel, target)
        raise RuntimeError("installation failed")

    monkeypatch.setattr(ptc_native, "_install", failed)
    with pytest.raises(ptc_native.NativePreparationError):
        asyncio.run(ptc_native.prepare_native())
    assert not list(root.glob("**/ready.json"))
    monkeypatch.setattr(ptc_native, "_install", _fake_install)
    assert asyncio.run(ptc_native.prepare_native()).is_dir()


def test_cross_worker_lock_reuses_generation(release, monkeypatch):
    root, _, _ = release
    calls = []

    def install(wheel, target):
        calls.append(target)
        _fake_install(wheel, target)

    monkeypatch.setattr(ptc_native, "_install", install)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(ptc_native._prepare, root)
        second = pool.submit(ptc_native._prepare, root)
        assert first.result() == second.result()
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_shared_preparation_survives_waiter_cancellation(release, monkeypatch):
    root, _, _ = release
    started, proceed = threading.Event(), threading.Event()
    calls = []

    def install(wheel, target):
        calls.append(target)
        started.set()
        assert proceed.wait(10)
        _fake_install(wheel, target)

    monkeypatch.setattr(ptc_native, "_install", install)
    first = asyncio.create_task(ptc_native.prepare_native())
    try:
        assert await asyncio.to_thread(started.wait, 5)
        second = asyncio.create_task(ptc_native.prepare_native())
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
    finally:
        proceed.set()
    assert await second == await ptc_native.prepare_native()
    assert len(calls) == 1


def test_explicit_component_import_rejects_other_generation(release, monkeypatch):
    root, _, _ = release
    monkeypatch.setattr(ptc_native, "_install", _fake_install)
    monkeypatch.delitem(sys.modules, "jiuwenswarm_ptc_v8", raising=False)
    installed = ptc_native._prepare(root)
    try:
        module = ptc_native.load_native_module(installed)
        assert module.VALUE == 42
        assert ptc_native.load_native_module(installed) is module
        with pytest.raises(ImportError, match="another component"):
            ptc_native.load_native_module(installed.parent / "different")
    finally:
        sys.modules.pop("jiuwenswarm_ptc_v8", None)

