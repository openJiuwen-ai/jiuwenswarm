# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""静态资源 Cache-Control 头行为测试。

打包桌面端的前端产物由该静态服务提供；Vite 哈希资产需要 immutable 长缓存
（浏览器跳过条件请求，二次启动免全部资源往返），index.html 与 SPA fallback
必须 no-cache 回源验证。用真实 ThreadingHTTPServer 断言线上路径的头行为。
"""

from __future__ import annotations

import http.client
import json
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import pytest

from jiuwenswarm.channels.web.app_web import _SpaStaticHandler


class _QuietSpaHandler(_SpaStaticHandler):
    def log_message(self, format: str, *args) -> None:  # noqa: A002
        pass


@pytest.fixture()
def static_server(tmp_path: Path):
    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text("<html>app</html>", encoding="utf-8")
    (tmp_path / "assets" / "index-Byh9IHKO.js").write_text("console.log(1)", encoding="utf-8")
    (tmp_path / "assets" / "index-DbwWYrAX.css").write_text("body{}", encoding="utf-8")
    (tmp_path / "assets" / "spreadsheetPreview.worker-CK4ZsbC3.js").write_text("w()", encoding="utf-8")
    (tmp_path / "logo.svg").write_text("<svg/>", encoding="utf-8")

    handler = partial(_QuietSpaHandler, directory=str(tmp_path))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _request(base_url: str, path: str, extra_headers: dict[str, str] | None = None):
    netloc = urlsplit(base_url).netloc
    conn = http.client.HTTPConnection(netloc)
    try:
        conn.request("GET", path, headers=extra_headers or {})
        response = conn.getresponse()
        body = response.read()
        headers = {key.lower(): value for key, value in response.getheaders()}
        return response.status, headers, body
    finally:
        conn.close()


def test_hashed_assets_are_immutable(static_server: str) -> None:
    status, headers, body = _request(static_server, "/assets/index-Byh9IHKO.js")
    assert status == 200
    assert body == b"console.log(1)"
    assert headers["cache-control"] == "public, max-age=31536000, immutable"

    # 含点号/多段名的哈希资产（worker chunk）同样命中
    status, headers, _ = _request(static_server, "/assets/spreadsheetPreview.worker-CK4ZsbC3.js")
    assert status == 200
    assert headers["cache-control"] == "public, max-age=31536000, immutable"


def test_webui_release_checks_package_resources_on_each_request(static_server, tmp_path, monkeypatch):
    from jiuwenswarm.common import config, paths
    from jiuwenswarm.extensions_v2.config import resolve_install_dir
    from jiuwenswarm.extensions_v2.management.webui_package_manager import WebUIPackageManager

    workspace = tmp_path / "workspace"
    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(workspace))
    monkeypatch.setattr(paths, "_workspace_base_dir", None)
    monkeypatch.setattr(
        config, "get_config_without_symphony", lambda: {"extensions": {"install_dir": "custom/versions"}},
    )
    monkeypatch.setenv("EXTENSION_INSTALL_DIR", str(tmp_path / "unused"))
    install_dir = resolve_install_dir()
    assert install_dir == (workspace / "custom/versions").resolve()
    publisher = WebUIPackageManager(workspace, host_version="0.2.10")
    roots = {}
    for package_id in ("demo.alpha", "demo.beta"):
        root = install_dir / package_id / "1.0.0"
        (root / "assets").mkdir(parents=True)
        (root / "assets/main.mjs").write_bytes(b"export function register() {}")
        (root / "assets/index.json").write_bytes(b'{"value":1}')
        (root / "manifest.json").write_text(json.dumps({
            "schemaVersion": 1, "package_type": "extension",
            "package": {"id": package_id, "version": "1.0.0", "domain": "webui"},
            "frontend": {"entry": "assets/main.mjs"},
        }), encoding="utf-8")
        (root / "assets/start.html").write_bytes(b"<html>Ready</html>")
        roots[package_id] = root
    publisher.publish_managed(roots, commit=lambda: None)
    startup = json.loads(_request(static_server, "/webui/current.json")[2])
    index_url = startup["indexUrl"]
    assert "immutable" in _request(static_server, index_url)[1]["cache-control"]
    alpha, beta = (index_url.removesuffix("index.json") + f"packages/{name}/1.0.0/assets/index.json"
                   for name in roots)
    status, headers, body = _request(static_server, alpha)
    assert (status, headers["cache-control"], body) == (200, "no-store", b'{"value":1}')
    status, headers, _ = _request(static_server, alpha.replace("index.json", "start.html"))
    assert status == 200
    policy = headers["content-security-policy"]
    assert "sandbox allow-scripts;" in policy and "connect-src 'none'" in policy
    assert "frame-ancestors 'self'" in policy and alpha.removesuffix("index.json") in policy
    assert _request(static_server, "/")[1]["content-security-policy"] == "frame-ancestors 'none'"
    alpha_root = roots["demo.alpha"]
    (alpha_root / "assets/unlisted.json").write_bytes(b"{}")
    assert _request(static_server, alpha.replace("index.json", "unlisted.json"))[0] == 404
    (alpha_root / "assets/unlisted.json").unlink()
    (alpha_root / "assets/index.json").write_bytes(b'{"value":2}')
    assert _request(static_server, alpha)[0] == 404
    legacy_copy = workspace / alpha.lstrip("/")
    legacy_copy.parent.mkdir(parents=True)
    legacy_copy.write_bytes(b'{"value":1}')
    assert _request(static_server, alpha)[0] == 404

    (alpha_root / "assets/index.json").write_bytes(b'{"value":1}')
    assert _request(static_server, alpha)[0] == 200
    publisher.publish_managed({"demo.beta": roots["demo.beta"]}, commit=lambda: None)
    assert _request(static_server, alpha)[0] == 404
    assert _request(static_server, beta)[0] == 200
    assert legacy_copy.read_bytes() == b'{"value":1}'
    assert not (workspace / beta.lstrip("/")).exists()


def test_first_paint_matches_the_spa_and_keeps_pending_and_blocked_distinct(
    static_server: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jiuwenswarm.common import paths
    from jiuwenswarm.extensions_v2.management.webui_package_manager import WebUIPackageManager

    workspace = tmp_path / "workspace"
    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(workspace))
    monkeypatch.setattr(paths, "_workspace_base_dir", None)
    monkeypatch.setenv("JIUWENSWARM_WEBUI_BASE_PATH", "/demo")
    (tmp_path / "index.html").write_text("<!-- workswarm-webui-startup -->", encoding="utf-8")
    endpoint = "/webui/current.json?view=first-paint"
    assert json.loads(_request(static_server, endpoint)[2]) == {"deploymentPath": "/demo"}
    package = tmp_path / "brand"
    (package / "assets").mkdir(parents=True)
    (package / "assets/boot.svg").write_bytes(b"<svg/>")
    manifest = {
        "schemaVersion": 1,
        "package_type": "extension",
        "package": {"id": "demo.brand", "version": "1.0.0", "domain": "webui"},
        "appearance": {"identity": {"splash": {"kind": "image", "src": "assets/boot.svg"}}},
    }
    (package / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    WebUIPackageManager(workspace).publish_managed({"demo.brand": package}, commit=lambda: None)
    status, headers, data = _request(static_server, endpoint)
    assert (status, headers["cache-control"]) == (200, "no-store")
    descriptor = json.loads(data)
    document = _request(static_server, "/demo/chat/new")[2].decode()
    assert descriptor == json.loads(document.split(">", 1)[1].split("<", 1)[0])
    assert descriptor["identities"][0]["identity"]["splash"]["src"].startswith("/demo/webui/releases/")
    conflicts = ({"zh": "内置插件冲突", "en": "Built-in conflict"},)
    monkeypatch.setattr(_QuietSpaHandler, "builtin_conflicts", conflicts)
    blocked = json.loads(_request(static_server, endpoint)[2])
    assert blocked["builtin_conflicts"] == list(conflicts)
    assert "identities" not in blocked
    monkeypatch.setattr(_QuietSpaHandler, "desktop_token", "locked")
    assert _request(static_server, endpoint)[0] == 403


def test_webui_startup_wait_returns_only_after_publication_commit(static_server, tmp_path, monkeypatch):
    from watchdog import observers

    from jiuwenswarm.extensions_v2.management.webui_package_manager import WebUIPackageManager

    workspace = tmp_path / "new-workspace"
    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(workspace))
    watching = threading.Event()
    committing = threading.Event()
    release_commit = threading.Event()
    observer_type = observers.Observer

    class Observed(observer_type):
        def start(self) -> None:
            super().start()
            watching.set()

    def commit() -> None:
        committing.set()
        assert release_commit.wait(5)

    monkeypatch.setattr(observers, "Observer", Observed)
    with ThreadPoolExecutor(max_workers=2) as executor:
        read = executor.submit(_request, static_server, "/webui/current.json", {"Prefer": "wait=15"})
        assert watching.wait(5)
        publish = executor.submit(WebUIPackageManager(workspace).publish_prepared, {}, commit=commit)
        try:
            assert committing.wait(5)
            with pytest.raises(TimeoutError):
                read.result(timeout=0.1)
        finally:
            release_commit.set()
        assert publish.result(timeout=5)
        status, headers, body = read.result(timeout=5)
    assert status == 200
    assert headers["cache-control"] == "no-store"
    descriptor = json.loads(body)
    assert descriptor["indexUrl"]
    status, _, index = _request(static_server, descriptor["indexUrl"])
    assert status == 200
    assert json.loads(index)["packages"] == []


def test_webui_startup_wait_can_return_pending_without_returning_an_empty_index(static_server, tmp_path, monkeypatch):
    from jiuwenswarm.channels.web import webui_startup

    workspace = tmp_path / "new-workspace"
    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(workspace))
    wait = webui_startup.wait_for_webui_startup
    monkeypatch.setattr(webui_startup, "wait_for_webui_startup", lambda root, timeout: wait(root, timeout=0))

    status, headers, body = _request(static_server, "/webui/current.json", {"Prefer": "wait=15"})

    assert status == 204
    assert headers["cache-control"] == "no-store"
    assert not body
    status, _, body = _request(static_server, "/webui/current.json")
    assert status == 200
    assert json.loads(body) == {"schemaVersion": 1, "indexUrl": None}


def test_index_and_root_files_revalidate(static_server: str) -> None:
    status, headers, body = _request(static_server, "/")
    assert status == 200
    assert body == b"<html>app</html>"
    assert headers["cache-control"] == "no-cache"

    status, headers, body = _request(static_server, "/logo.svg")
    assert status == 200
    assert headers["cache-control"] == "no-cache"


def test_spa_fallback_serves_index_with_revalidate(static_server: str) -> None:
    status, headers, body = _request(static_server, "/some/client/route")
    assert status == 200
    assert body == b"<html>app</html>"
    assert headers["cache-control"] == "no-cache"


def test_route_prefixed_static_paths_resolve_to_static_root(static_server: str) -> None:
    # Electron builds reference assets relatively, so a full page reload on a
    # nested route requests ``/chat/assets/...`` and must still reach the file.
    status, headers, body = _request(static_server, "/chat/assets/index-Byh9IHKO.js")
    assert status == 200
    assert body == b"console.log(1)"
    assert headers["cache-control"] == "public, max-age=31536000, immutable"

    status, headers, body = _request(static_server, "/chat/settings/logo.svg")
    assert status == 200
    assert body == b"<svg/>"
    assert headers["cache-control"] == "no-cache"


def test_route_prefixed_missing_asset_returns_404(static_server: str) -> None:
    status, _, body = _request(static_server, "/chat/assets/index-STALE123.js")
    assert status == 404
    assert body != b"<html>app</html>"


def test_conditional_request_for_asset_returns_304_with_immutable(static_server: str) -> None:
    _, headers, _ = _request(static_server, "/assets/index-Byh9IHKO.js")
    last_modified = headers["last-modified"]
    assert last_modified

    status, headers, body = _request(
        static_server,
        "/assets/index-Byh9IHKO.js",
        {"If-Modified-Since": last_modified},
    )
    assert status == 304
    assert body == b""
    assert headers["cache-control"] == "public, max-age=31536000, immutable"


@pytest.mark.parametrize("route", ["/", "/chat/", "/chat/new", "/chat/web_probe", "/design/project/session/"])
def test_cold_load_resolves_relative_assets(static_server: str, tmp_path: Path, route: str) -> None:
    (tmp_path / "index.html").write_text(
        '<script type="module" src="./assets/index-Byh9IHKO.js"></script>'
        '<link rel="stylesheet" href="./assets/index-DbwWYrAX.css">',
        encoding="utf-8",
    )
    status, headers, body = _request(static_server, route)
    assert status == 200
    assert headers["content-type"].startswith("text/html")
    references = re.findall(r'(?:src|href)="([^"]+)"', body.decode())
    for reference, expected_type in zip(references, ["text/javascript", "text/css"], strict=True):
        asset_path = urlsplit(urljoin(static_server + route, reference)).path
        status, headers, body = _request(static_server, asset_path + "?v=1")
        assert status == 200
        assert headers["content-type"].startswith(expected_type)
        assert headers["cache-control"] == "public, max-age=31536000, immutable"
        assert b"<script" not in body


@pytest.mark.parametrize("path", ["/assets/missing.js", "/chat/assets/missing.css", "/missing.svg", "/chat/missing.js"])
def test_missing_static_resource_returns_404(static_server: str, path: str) -> None:
    status, _, body = _request(static_server, path)
    assert status == 404
    assert body != b"<html>app</html>"


def test_prefixed_asset_cannot_escape_assets_directory(static_server: str) -> None:
    status, _, body = _request(static_server, "/chat/assets/%2e%2e/logo.svg")
    assert status == 404
    assert body != b"<svg/>"


def test_prefixed_asset_conditional_request(static_server: str) -> None:
    path = "/chat/assets/spreadsheetPreview.worker-CK4ZsbC3.js"
    status, headers, body = _request(static_server, path)
    assert status == 200
    assert body == b"w()"
    status, headers, body = _request(static_server, path, {"If-Modified-Since": headers["last-modified"]})
    assert status == 304
    assert body == b""
    assert headers["cache-control"] == "public, max-age=31536000, immutable"


@pytest.mark.parametrize("path", ["/chat/logo.svg", "/design/project/session/logo.svg"])
def test_public_file_prefix_uses_static_root(static_server: str, path: str) -> None:
    status, headers, body = _request(static_server, path)
    assert status == 200
    assert body == b"<svg/>"
    assert headers["content-type"].startswith("image/svg+xml")
    assert headers["cache-control"] == "no-cache"


@pytest.mark.parametrize("suffix", ["wasm", "onnx"])
def test_prefixed_binary_assets_remain_in_assets(static_server: str, tmp_path: Path, suffix: str) -> None:
    (tmp_path / "assets" / f"model-01234567.{suffix}").write_bytes(b"binary-model")
    status, _, body = _request(static_server, f"/chat/assets/model-01234567.{suffix}")
    assert status == 200
    assert body == b"binary-model"


def test_public_fallback_does_not_escape_static_root(static_server: str, tmp_path: Path) -> None:
    outside = tmp_path.parent / f"{tmp_path.name}-outside.svg"
    outside.write_text("outside", encoding="utf-8")
    (tmp_path / "escape.svg").symlink_to(outside)
    status, _, body = _request(static_server, "/chat/escape.svg")
    assert status == 404
    assert body != b"outside"
