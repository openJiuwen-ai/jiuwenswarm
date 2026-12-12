from __future__ import annotations

import base64
import builtins
import hashlib
import hmac
import io
import json
import logging
import mimetypes
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, quote, urlsplit
from functools import partial
from http.client import HTTPConnection
import http.client
import socket
import struct

import pytest

# 母仓 agent_http_bridge 是 gateway 实现的转发别名，resolver 的模块级状态只在
# gateway 模块内；patch 必须落在真正执行读取的模块上。
from agent_gateway.common.client import agent_http_bridge
from jiuwenswarm.agents.harness.common.tools import web_file_download
from jiuwenswarm.agents.harness.common.tools.verified_download_assets import (
    VerifiedDownloadAssetOwner,
)
from jiuwenswarm.agents.harness.common.tools.web_file_download import (
    WebFileDownloadManager,
)
from jiuwenswarm.channels.web import app_web
from jiuwenswarm.channels.web.app_web import _SpaStaticHandler
from jiuwenswarm.server.agent_ws_server import _parse_single_byte_range


class _DownloadHandlerStub:
    def __init__(
        self,
        *,
        command: str = "HEAD",
        headers: dict[str, str] | None = None,
    ) -> None:
        self.command = command
        self.headers = headers or {}
        self.wfile = io.BytesIO()
        self.status: int | None = None
        self.response_headers: dict[str, str] = {}
        self.headers_ended = False
        self.logger = logging.getLogger("test-web-file-download")

    def send_response(self, status: int) -> None:
        self.status = status

    def send_header(self, name: str, value: str) -> None:
        self.response_headers[name] = value

    def end_headers(self) -> None:
        self.headers_ended = True

    def _write_json(self, status: int, payload: dict) -> None:
        raise AssertionError(f"unexpected JSON response: {status} {payload}")

    def log_error(self, message: str, *args: object) -> None:
        raise AssertionError(message % args)

    # 复用真实 Gateway 代理逻辑（stub 提供其依赖的 self 接口）
    _proxy_file_download = _SpaStaticHandler._proxy_file_download
    _DOCUMENT_MIME_TYPES = _SpaStaticHandler._DOCUMENT_MIME_TYPES
    _apply_raw_file_security_headers = (
        _SpaStaticHandler._apply_raw_file_security_headers
    )


class _UploadHandlerStub:
    def __init__(self, body: bytes) -> None:
        self.headers = {"Content-Length": str(len(body))}
        self.rfile = io.BytesIO(body)
        self.logger = logging.getLogger("test-web-file-upload")
        self.response: tuple[int, dict] | None = None

    def _write_json(self, status: int, payload: dict) -> None:
        self.response = (status, payload)


class _FakeAgentDownloadServer(BaseHTTPRequestHandler):
    """模拟目标 AgentServer 的 ``/file-api/download`` 端点。

    复用真实的 ``_parse_single_byte_range``（AgentServer 侧解析函数），其余
    响应构造保持与 AgentServer 端点（inline/RFC5987/Range/206/416）一致，
    用于验证 Gateway 代理的透传行为。
    """

    file_path: Path | None = None
    omit_headers: frozenset[str] = frozenset()

    def do_GET(self) -> None:  # noqa: N802
        query = parse_qs(urlsplit(self.path).query)
        if "token" not in query:
            self._plain(400, b"missing_token")
            return
        if self.file_path is None or not self.file_path.is_file():
            self._plain(404, b"file_not_found")
            return
        file_size = self.file_path.stat().st_size
        mime_type, _ = mimetypes.guess_type(self.file_path.name)
        raw_inline = query.get("inline")
        if isinstance(raw_inline, list):
            raw_inline = raw_inline[0] if raw_inline else ""
        inline = str(raw_inline or "").strip().lower() in {"1", "true"}
        disposition = "inline" if inline else "attachment"
        encoded = quote(self.file_path.name, safe="")
        base_headers = {
            "Content-Type": mime_type or "application/octet-stream",
            "Content-Disposition": f"{disposition}; filename*=UTF-8''{encoded}",
            "Accept-Ranges": "bytes",
        }
        base_headers = {
            name: value
            for name, value in base_headers.items()
            if name not in self.omit_headers
        }
        range_header = self.headers.get("Range")
        byte_range = _parse_single_byte_range(range_header, file_size) if range_header else None
        if range_header and byte_range is None:
            self.send_response(416)
            self.send_header("Content-Range", f"bytes */{file_size}")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        start, end = byte_range or (0, max(0, file_size - 1))
        with open(self.file_path, "rb") as f:
            f.seek(start)
            body = f.read(end - start + 1)
        self.send_response(206 if byte_range is not None else 200)
        for name, value in base_headers.items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(body)))
        if byte_range is not None:
            self.send_header("Content-Range", f"bytes {start}-{end}/{file_size}")
        self.end_headers()
        self.wfile.write(body)

    def _plain(self, status: int, body: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        pass


@pytest.fixture
def fake_agent_server(tmp_path: Path):
    _FakeAgentDownloadServer.omit_headers = frozenset()
    server = ThreadingHTTPServer(("127.0.0.1", 0), _FakeAgentDownloadServer)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server
    server.shutdown()
    server.server_close()


def _serve_file(
    monkeypatch: pytest.MonkeyPatch,
    fake_agent_server: ThreadingHTTPServer,
    file_path: Path,
    query: dict[str, str],
    *,
    command: str = "HEAD",
    headers: dict[str, str] | None = None,
    omit_headers: tuple[str, ...] = (),
) -> _DownloadHandlerStub:
    """Phase 2 迁移后：Gateway 为薄代理，stub token 校验失败走纯代理路径。"""
    monkeypatch.setattr(
        web_file_download,
        "validate_file_download_token",
        lambda _token, **_kwargs: None,
    )
    _FakeAgentDownloadServer.file_path = file_path
    _FakeAgentDownloadServer.omit_headers = frozenset(omit_headers)
    monkeypatch.setattr(
        app_web,
        "_resolve_agent_http_base",
        lambda: f"http://127.0.0.1:{fake_agent_server.server_address[1]}",
    )
    handler = _DownloadHandlerStub(command=command, headers=headers)
    _SpaStaticHandler._handle_file_download(handler, query)
    return handler


def test_package_avatar_url_downloads_original_image(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from jiuwenswarm.server.runtime.package_avatars import resolve_package_avatar_url

    monkeypatch.setattr("jiuwenswarm.common.paths._workspace_base_dir", tmp_path)
    monkeypatch.setattr(WebFileDownloadManager, "_instance", WebFileDownloadManager(secret="s" * 32))
    monkeypatch.delenv("JIUWENSWARM_AGENT_DOWNLOAD_HTTP_BASE", raising=False)
    monkeypatch.delenv("JIUWENSWARM_AGENT_HTTP_BASE", raising=False)
    monkeypatch.setattr(app_web, "_uses_agentos_routing", lambda: False)
    image = b"\x89PNG\r\n\x1a\noriginal-avatar"
    url = resolve_package_avatar_url("data:image/png;base64," + base64.b64encode(image).decode("ascii"))
    query = {key: values[0] for key, values in parse_qs(urlsplit(url).query).items()}
    handler = _DownloadHandlerStub(command="GET")

    _SpaStaticHandler._handle_file_download(handler, query)

    assert handler.status == 200
    assert handler.response_headers["Content-Type"] == "image/png"
    assert handler.response_headers["Content-Disposition"].startswith("inline;")
    assert handler.wfile.getvalue() == image


def test_non_expiring_download_info_stays_valid(tmp_path: Path) -> None:
    file_path = tmp_path / "deliverable.txt"
    file_path.write_text("ok", encoding="utf-8")
    info = web_file_download.build_file_download_info(
        str(file_path), "deliverable.txt", "session-1"
    )
    payload = web_file_download.validate_file_download_token(info["download_token"])
    assert payload is not None
    assert "exp" not in payload


def _signed_token(secret: str, payload: object) -> str:
    encoded = base64.urlsafe_b64encode(
        json.dumps(payload, separators=(",", ":")).encode("utf-8")
    ).decode("ascii")
    signature = hmac.new(
        secret.encode("utf-8"), encoded.encode("ascii"), hashlib.sha256
    ).hexdigest()
    return f"{encoded}.{signature}"


def test_agent_http_bases_use_trusted_resolver(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """可信 resolver 可按 token payload 将请求路由到用户 sandbox。"""
    monkeypatch.setenv(
        "JIUWENSWARM_AGENT_DOWNLOAD_HTTP_BASE", "http://agent-a.invalid:18092"
    )
    monkeypatch.setenv(
        "JIUWENSWARM_AGENT_UPLOAD_HTTP_BASE", "http://agent-a.invalid:18093"
    )
    download_token = web_file_download.generate_file_download_token("/tmp/a.txt", "s1")
    upload_token = web_file_download.generate_file_upload_token("agent/workspace/a.txt", "s1")
    monkeypatch.setattr(
        agent_http_bridge,
        "_agent_http_base_resolver",
        lambda payload, endpoint: (
            "http://agent-a:18092" if endpoint == "download" else "http://agent-a:18093"
        ),
    )

    download_payload = web_file_download.validate_file_download_token(download_token)
    assert download_payload is not None
    assert download_payload["download_http_base"] == "http://agent-a.invalid:18092"

    assert (
        app_web.resolve_agent_http_base_for_token(
            download_token, endpoint="download"
        )
        == "http://agent-a:18092"
    )
    assert (
        app_web.resolve_agent_http_base_for_token(
            upload_token, endpoint="upload"
        )
        == "http://agent-a:18093"
    )


@pytest.mark.parametrize(
    ("endpoint", "url_field"),
    [("download", "download_http_base"), ("upload", "upload_http_base")],
)
def test_agent_http_base_does_not_trust_unsigned_token_payload(
    monkeypatch: pytest.MonkeyPatch,
    endpoint: str,
    url_field: str,
) -> None:
    """Client-controlled bridge URLs must not redirect Gateway requests."""
    monkeypatch.setenv("JIUWENSWARM_AGENT_HTTP_BASE", "http://trusted-agent:18092")
    monkeypatch.setattr(agent_http_bridge, "_agent_http_base_resolver", None)
    token = web_file_download.generate_file_download_token("/tmp/a.txt", "s1")
    payload = WebFileDownloadManager.get_instance().validate_token(token)
    assert payload is not None
    payload[url_field] = "http://169.254.169.254/latest/meta-data"

    tampered_payload = json.dumps(payload, separators=(",", ":")).encode()
    import base64

    forged_token = (
        base64.urlsafe_b64encode(tampered_payload).rstrip(b"=").decode()
        + ".attacker-controlled-signature"
    )

    assert (
        app_web.resolve_agent_http_base_for_token(forged_token, endpoint=endpoint)
        == ""
    )


def test_upload_base_does_not_reuse_download_http_base(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("JIUWENSWARM_AGENT_UPLOAD_HTTP_BASE", raising=False)
    monkeypatch.delenv("JIUWENSWARM_AGENT_HTTP_PORT", raising=False)
    monkeypatch.setenv(
        "JIUWENSWARM_AGENT_HTTP_BASE", "http://agent-a.invalid:18092"
    )
    monkeypatch.setenv("AGENT_SERVER_PORT", "18092")

    assert app_web._resolve_agent_upload_base() == "http://127.0.0.1:18093"

    token = web_file_download.generate_file_upload_token("agent/workspace/a.txt", "s1")
    payload = WebFileDownloadManager.get_instance().validate_token(token)
    assert payload is not None
    assert "upload_http_base" not in payload


@pytest.mark.parametrize("inline_value", ["1"])
def test_download_handler_uses_inline_disposition_for_preview(
    tmp_path,
    fake_agent_server,
    monkeypatch: pytest.MonkeyPatch,
    inline_value: str,
) -> None:
    file_path = tmp_path / "preview sample.pdf"
    file_path.write_bytes(b"%PDF-1.7")
    handler = _serve_file(
        monkeypatch,
        fake_agent_server,
        file_path,
        {"token": "signed-token", "inline": inline_value},
    )

    assert handler.status == 200
    assert handler.headers_ended is True
    assert handler.response_headers["Content-Type"] == "application/pdf"
    assert handler.response_headers["Accept-Ranges"] == "bytes"
    assert handler.response_headers["Content-Disposition"] == (
        "inline; filename*=UTF-8''preview%20sample.pdf"
    )


def test_download_handler_keeps_attachment_disposition_for_download(
    tmp_path,
    fake_agent_server,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    file_path = tmp_path / "report.pdf"
    file_path.write_bytes(b"%PDF-1.7")
    handler = _serve_file(
        monkeypatch, fake_agent_server, file_path, {"token": "signed-token"}
    )

    assert handler.status == 200
    assert handler.response_headers["Content-Disposition"] == (
        "attachment; filename*=UTF-8''report.pdf"
    )


def test_inline_proxy_sandboxes_document_without_upstream_disposition(
    tmp_path,
    fake_agent_server,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A legacy upstream may omit Content-Disposition; the request flag wins."""
    file_path = tmp_path / "report.html"
    file_path.write_text("<script>alert(1)</script>", encoding="utf-8")
    handler = _serve_file(
        monkeypatch,
        fake_agent_server,
        file_path,
        {"token": "signed-token", "inline": "1"},
        omit_headers=("Content-Disposition",),
    )

    assert handler.status == 200
    assert handler.response_headers["Content-Type"] == "text/html"
    assert "Content-Disposition" not in handler.response_headers
    assert handler.response_headers["X-Content-Type-Options"] == "nosniff"
    assert handler.response_headers["Content-Security-Policy"] == (
        "sandbox allow-scripts allow-popups"
    )


def test_inline_proxy_treats_missing_content_type_as_document(
    tmp_path,
    fake_agent_server,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Without a declared type the browser sniffs a document, so keep the CSP."""
    file_path = tmp_path / "report.html"
    file_path.write_text("<script>alert(1)</script>", encoding="utf-8")
    handler = _serve_file(
        monkeypatch,
        fake_agent_server,
        file_path,
        {"token": "signed-token", "inline": "1"},
        omit_headers=("Content-Disposition", "Content-Type"),
    )

    assert handler.status == 200
    assert "Content-Type" not in handler.response_headers
    assert handler.response_headers["X-Content-Type-Options"] == "nosniff"
    assert handler.response_headers["Content-Security-Policy"] == (
        "sandbox allow-scripts allow-popups"
    )


def test_proxy_sandboxes_document_without_inline_flag_or_disposition(
    tmp_path,
    fake_agent_server,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A missing disposition renders inline even when the client asked to save."""
    file_path = tmp_path / "report.html"
    file_path.write_text("<script>alert(1)</script>", encoding="utf-8")
    handler = _serve_file(
        monkeypatch,
        fake_agent_server,
        file_path,
        {"token": "signed-token"},
        omit_headers=("Content-Disposition",),
    )

    assert handler.status == 200
    assert handler.response_headers["Content-Type"] == "text/html"
    assert handler.response_headers["X-Content-Type-Options"] == "nosniff"
    assert handler.response_headers["Content-Security-Policy"] == (
        "sandbox allow-scripts allow-popups"
    )


def test_proxy_leaves_attachment_downloads_without_sandbox_csp(
    tmp_path,
    fake_agent_server,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An explicit attachment response is saved, so it needs no sandbox."""
    file_path = tmp_path / "report.html"
    file_path.write_text("<script>alert(1)</script>", encoding="utf-8")
    handler = _serve_file(
        monkeypatch,
        fake_agent_server,
        file_path,
        {"token": "signed-token"},
    )

    assert handler.status == 200
    assert "attachment" in handler.response_headers["Content-Disposition"]
    assert handler.response_headers["X-Content-Type-Options"] == "nosniff"
    assert "Content-Security-Policy" not in handler.response_headers


@pytest.mark.parametrize(
    ("range_header", "expected_body", "expected_content_range"),
    [
        ("bytes=2-5", b"2345", "bytes 2-5/10"),
        ("bytes=-3", b"789", "bytes 7-9/10"),
    ],
)
def test_download_handler_serves_single_byte_range(
    tmp_path,
    fake_agent_server,
    monkeypatch: pytest.MonkeyPatch,
    range_header: str,
    expected_body: bytes,
    expected_content_range: str,
) -> None:
    file_path = tmp_path / "media.bin"
    file_path.write_bytes(b"0123456789")
    handler = _serve_file(
        monkeypatch,
        fake_agent_server,
        file_path,
        {"token": "signed-token", "inline": "1"},
        command="GET",
        headers={"Range": range_header},
    )

    assert handler.status == 206
    assert handler.response_headers["Content-Length"] == str(len(expected_body))
    assert handler.response_headers["Accept-Ranges"] == "bytes"
    assert handler.response_headers["Content-Range"] == expected_content_range
    assert handler.wfile.getvalue() == expected_body


@pytest.mark.parametrize(
    "range_header",
    [
        "items=0-1",
        "bytes=10-12",
        "bytes=0-1,3-4",
    ],
)
def test_download_handler_rejects_invalid_byte_range(
    tmp_path,
    fake_agent_server,
    monkeypatch: pytest.MonkeyPatch,
    range_header: str,
) -> None:
    file_path = tmp_path / "media.bin"
    file_path.write_bytes(b"0123456789")
    handler = _serve_file(
        monkeypatch,
        fake_agent_server,
        file_path,
        {"token": "signed-token", "inline": "1"},
        command="GET",
        headers={"Range": range_header},
    )

    assert handler.status == 416
    assert handler.response_headers["Content-Range"] == "bytes */10"
    assert handler.wfile.getvalue() == b""


def test_download_handler_proxies_agent_server_403(
    tmp_path,
    fake_agent_server,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """上游 403（越界/token 无效）原样透传，不误报 503。"""
    file_path = tmp_path / "forbidden.txt"
    file_path.write_bytes(b"secret")

    class _ForbiddenServer(_FakeAgentDownloadServer):
        def do_GET(self) -> None:  # noqa: N802
            self.send_response(403)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(b"path_outside_workspace")))
            self.end_headers()
            self.wfile.write(b"path_outside_workspace")

    server = ThreadingHTTPServer(("127.0.0.1", 0), _ForbiddenServer)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        monkeypatch.setattr(
            web_file_download,
            "validate_file_download_token",
            lambda _token, **_kwargs: None,
        )
        monkeypatch.setattr(
            app_web,
            "_resolve_agent_http_base",
            lambda: f"http://127.0.0.1:{server.server_address[1]}",
        )
        handler = _DownloadHandlerStub(command="GET")
        _SpaStaticHandler._handle_file_download(
            handler, {"token": "signed-token"}
        )
        assert handler.status == 403
        assert handler.wfile.getvalue() == b"path_outside_workspace"
    finally:
        server.shutdown()
        server.server_close()


def test_verified_single_user_download_fallback_keeps_range_support(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    file_path = tmp_path / "legacy-range.txt"
    file_path.write_bytes(b"legacy-content")
    monkeypatch.setattr(web_file_download, "validate_file_download_token", lambda _token, **_kwargs: {"path": str(file_path)})
    monkeypatch.setattr(web_file_download, "is_path_within_user_dirs", lambda _path: True)

    def _unexpected_proxy(*_args, **_kwargs):
        raise AssertionError("legacy local download must not proxy to the WS port")

    monkeypatch.setattr(_DownloadHandlerStub, "_proxy_file_download", _unexpected_proxy)
    handler = _DownloadHandlerStub(command="GET")
    handler.headers["Range"] = "bytes=0-5"

    _SpaStaticHandler._handle_file_download(handler, {"token": "legacy-token"})

    assert handler.status == 206
    assert handler.wfile.getvalue() == b"legacy"


@pytest.mark.parametrize(
    "file_name,content,expected_content_type",
    [
        ("快速排序算法介绍.md", "# 快速排序算法介绍\n".encode("utf-8"), "text/markdown; charset=utf-8"),
        ("历史说明.md", (b"A" * 65536) + "中文".encode("gbk"), "text/markdown; charset=gb18030"),
        ("事件.jsonl", '{"message":"中文"}\n'.encode("utf-8"), "application/x-ndjson; charset=utf-8"),
        ("日志.log", "中文日志\n".encode("utf-8"), "text/plain; charset=utf-8"),
        ("数据.csv", "列,值\n中文,1\n".encode("utf-8"), "text/csv; charset=utf-8"),
        ("写入中.md", "中文正文\n".encode("utf-8") + b"\xe4\xb8", "text/markdown; charset=utf-8"),
    ],
    ids=["utf8-markdown", "long-gbk-markdown", "jsonl", "log", "csv", "incomplete-utf8"],
)
def test_local_download_declares_charset_for_text_artifacts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    file_name: str, content: bytes, expected_content_type: str,
) -> None:
    """The desktop built-in browser navigates this URL directly.

    A text artifact served without ``charset`` is decoded with the browser
    default and renders as mojibake (issue #5435).
    """
    # Sealed assets have no extension; the token retains the original name.
    file_path = tmp_path / "sealed-object"
    file_path.write_bytes(content)
    monkeypatch.setattr(
        web_file_download,
        "validate_file_download_token",
        lambda _token, **_kwargs: {
            "path": str(file_path), "kind": "verified_asset_v1", "name": file_name,
        },
    )
    monkeypatch.setattr(
        app_web.mimetypes, "guess_type", lambda _name: ("application/octet-stream", None)
    )

    def _unexpected_proxy(*_args, **_kwargs):
        raise AssertionError("a verified local artifact must not be proxied")

    monkeypatch.setattr(_DownloadHandlerStub, "_proxy_file_download", _unexpected_proxy)
    handler = _DownloadHandlerStub(command="GET")

    _SpaStaticHandler._handle_file_download(
        handler, {"token": "signed-token", "inline": "1"}
    )

    assert handler.status == 200
    assert handler.response_headers["Content-Type"] == expected_content_type
    assert handler.response_headers["Content-Disposition"].startswith("inline;")
    assert handler.wfile.getvalue() == content


def test_verified_agentos_token_uses_bridge_when_gateway_cannot_see_user_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """共享密钥不应让 Gateway 把容器内路径误判为本地 404。"""
    container_only_path = tmp_path / "not-mounted-in-gateway" / "report.txt"
    monkeypatch.setenv(
        "JIUWENSWARM_AGENT_DOWNLOAD_HTTP_BASE",
        "http://agentserver-for-user.invalid:18092",
    )
    token = web_file_download.generate_file_download_token(
        str(container_only_path), "session-1"
    )
    calls: list[tuple[str, bool]] = []

    def _proxy(_self, token: str, *, inline: bool = False) -> bool:
        calls.append((token, inline))
        return True

    monkeypatch.setattr(_DownloadHandlerStub, "_proxy_file_download", _proxy)
    handler = _DownloadHandlerStub(command="GET")

    _SpaStaticHandler._handle_file_download(handler, {"token": token})

    assert calls == [(token, False)]


def test_verified_single_user_upload_persists_without_http_bridge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(app_web, "_uses_agentos_routing", lambda: False)
    # 会话轨迹收敛 profile 布局：token 相对路径为 profile/agent/sessions/…
    monkeypatch.setattr(
        web_file_download,
        "validate_file_download_token",
        lambda _token, **_kwargs: {"path": "profile/agent/sessions/s1/uploads/report.txt"},
    )
    # app_web 为函数内局部 import（from common.utils import …），patch 需落
    # utils 命名空间；paths 层一并重定向保证边界校验根一致
    monkeypatch.setattr(
        "jiuwenswarm.common.utils.get_user_workspace_dir", lambda: tmp_path
    )
    monkeypatch.setattr(
        "jiuwenswarm.common.paths.get_user_workspace_dir", lambda: tmp_path
    )
    handler = _UploadHandlerStub(b"legacy upload")

    _SpaStaticHandler._handle_file_upload_proxy(
        handler, SimpleNamespace(query="token=legacy-upload-token")
    )

    target = tmp_path / "profile" / "agent" / "sessions" / "s1" / "uploads" / "report.txt"
    assert target.read_bytes() == b"legacy upload"
    assert handler.response == (200, {"path": str(target), "size": 13})


@pytest.mark.parametrize("reference_only", [False, True])
def test_verified_asset_retry_range_and_concurrent_get_use_registered_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    reference_only: bool,
) -> None:
    source = tmp_path / "media.bin"
    source.write_bytes(b"0123456789")
    owner = VerifiedDownloadAssetOwner(
        root=tmp_path / "assets",
        start_sweeper=False,
    )
    asset = owner.stage(
        source,
        file_name=source.name,
        expires_at=0 if reference_only else time.time() + 60,
        reference_only=reference_only,
    )
    manager = WebFileDownloadManager("s" * 32, asset_owner=owner)
    monkeypatch.setattr(WebFileDownloadManager, "_instance", manager)
    token = manager.generate_verified_asset_token(
        asset,
        file_name=source.name,
        session_id="session-a",
    )
    source.write_bytes(b"changed-after-capture")
    expected = b"changed-after-capture" if reference_only else b"0123456789"

    def fetch(headers: dict[str, str] | None = None) -> _DownloadHandlerStub:
        handler = _DownloadHandlerStub(command="GET", headers=headers)
        _SpaStaticHandler._handle_file_download(handler, {"token": token})
        return handler

    first = fetch()
    retry = fetch()
    partial = fetch({"Range": "bytes=2-5"})
    head = _DownloadHandlerStub(command="HEAD")
    _SpaStaticHandler._handle_file_download(head, {"token": token})
    with ThreadPoolExecutor(max_workers=4) as executor:
        concurrent_bodies = tuple(
            executor.map(lambda _index: fetch().wfile.getvalue(), range(4))
        )

    assert first.status == retry.status == 200
    assert first.wfile.getvalue() == retry.wfile.getvalue() == expected
    assert head.status == 200
    assert head.response_headers["Content-Length"] == str(len(expected))
    assert head.wfile.getvalue() == b""
    assert partial.status == 206
    assert partial.wfile.getvalue() == expected[2:6]
    assert concurrent_bodies == (expected,) * 4


@pytest.mark.parametrize("command", ["GET", "HEAD"])
def test_legacy_expired_artifact_can_still_be_downloaded(tmp_path, monkeypatch, command):
    file_path = tmp_path / "历史产物.txt"
    file_path.write_bytes(b"historical artifact")
    manager = WebFileDownloadManager(secret="s" * 32)
    monkeypatch.setattr(WebFileDownloadManager, "_instance", manager)
    token = manager.generate_token(str(file_path), "history-session", expires_in=-60)
    assert manager.validate_token(token) is None
    handler = _DownloadHandlerStub(command=command)

    _SpaStaticHandler._handle_file_download(handler, {"token": token})

    assert handler.status == 200
    assert handler.response_headers["Content-Length"] == str(file_path.stat().st_size)
    assert handler.wfile.getvalue() == (b"historical artifact" if command == "GET" else b"")


def test_expired_skill_image_remains_rejected(monkeypatch):
    manager = WebFileDownloadManager(secret="s" * 32)
    monkeypatch.setattr(WebFileDownloadManager, "_instance", manager)
    token = manager.generate_skill_content_image_token(
        name="example", version=None, relative_path="image.png",
        session_id="s1", expires_in=-60,
    )
    handler = _DownloadHandlerStub()
    responses = []
    handler._write_json = lambda status, body: responses.append((status, body))

    _SpaStaticHandler._handle_file_download(handler, {"token": token, "session_id": "s1"})

    assert responses == [(403, {"error": "invalid_or_expired_token"})]


def test_expired_asset_export_token_is_rejected(monkeypatch, tmp_path):
    monkeypatch.delenv("JIUWENSWARM_AGENT_DOWNLOAD_HTTP_BASE", raising=False)
    monkeypatch.delenv("JIUWENSWARM_AGENT_HTTP_BASE", raising=False)
    manager = WebFileDownloadManager(secret="s" * 32)
    monkeypatch.setattr(WebFileDownloadManager, "_instance", manager)
    file_path = tmp_path / "my-expert.zip"
    file_path.write_bytes(b"zip-bytes")
    info = web_file_download.build_file_download_info(
        str(file_path), "my-expert.zip", expires_in=-60, purpose="asset_export",
    )
    token = info["download_token"]
    # 过期豁免只属于交付产物 token：签名与路径均有效，purpose 标记过期即 403
    assert manager.validate_token(token, check_expiry=False)["purpose"] == "asset_export"
    handler = _DownloadHandlerStub()
    responses = []
    handler._write_json = lambda status, body: responses.append((status, body))

    _SpaStaticHandler._handle_file_download(handler, {"token": token})

    assert responses == [(403, {"error": "invalid_or_expired_token"})]


def test_valid_asset_export_token_still_downloads(monkeypatch, tmp_path):
    manager = WebFileDownloadManager(secret="s" * 32)
    monkeypatch.setattr(WebFileDownloadManager, "_instance", manager)
    file_path = tmp_path / "my-expert-1.2.0.zip"
    file_path.write_bytes(b"zip-bytes")
    token = manager.generate_token(str(file_path), expires_in=600, purpose="asset_export")
    handler = _DownloadHandlerStub(command="GET")

    _SpaStaticHandler._handle_file_download(handler, {"token": token})

    assert handler.status == 200
    assert handler.wfile.getvalue() == b"zip-bytes"
    # 落盘 basename 即契约文件名，通用文件桥据此生成 Content-Disposition
    assert handler.response_headers["Content-Disposition"] == (
        "attachment; filename*=UTF-8''my-expert-1.2.0.zip"
    )


def test_asset_export_download_declares_canonical_zip_mime(
    monkeypatch, tmp_path,
) -> None:
    """The response must not inherit the host registry MIME for .zip."""
    manager = WebFileDownloadManager(secret="s" * 32)
    monkeypatch.setattr(WebFileDownloadManager, "_instance", manager)
    file_path = tmp_path / "my-expert.zip"
    file_path.write_bytes(b"zip-bytes")
    token = manager.generate_token(str(file_path), expires_in=600, purpose="asset_export")
    monkeypatch.setattr(
        app_web.mimetypes,
        "guess_type",
        lambda _name: ("application/x-zip-compressed", None),
    )
    handler = _DownloadHandlerStub(command="GET")

    _SpaStaticHandler._handle_file_download(handler, {"token": token})

    assert handler.status == 200
    assert handler.response_headers["Content-Type"] == "application/zip"


def test_expired_upload_remains_invalid_after_artifact_download(monkeypatch, tmp_path):
    manager = WebFileDownloadManager(secret="s" * 32)
    monkeypatch.setattr(WebFileDownloadManager, "_instance", manager)
    file_path = tmp_path / "artifact.txt"
    file_path.write_bytes(b"ok")
    artifact = manager.generate_token(str(file_path), expires_in=-60)
    upload = manager.generate_token("agent/workspace/upload.txt", expires_in=-60)

    _SpaStaticHandler._handle_file_download(_DownloadHandlerStub(), {"token": artifact})

    assert web_file_download.validate_file_download_token(upload) is None
    encoded, signature = artifact.split(".")
    altered = encoded + "." + ("0" if signature[0] != "0" else "1") + signature[1:]
    assert web_file_download.validate_file_download_token(altered, check_expiry=False) is None


class _BrokenWriteStream(io.BytesIO):
    """下游连接中断的 wfile 替身：响应头已发出后 body 写入即失败。"""

    def write(self, data) -> int:
        raise BrokenPipeError("client went away mid-download")


def test_download_proxy_mid_stream_failure_does_not_append_second_response(
    monkeypatch: pytest.MonkeyPatch, fake_agent_server, tmp_path: Path
) -> None:
    """响应头已写出后 body 中途写失败：不得在残响应上追加第二条响应。

    基线缺陷：``_proxy_file_download`` 在 copyfileobj 抛错后统一返回 False，
    调用方随即回退补写本地文件或 503 JSON——同一 socket 上出现第二个 HTTP
    响应，浏览器按声明 Content-Length 收到损坏文件。修复后标记连接关闭并
    返回 True（响应已终止），截断本身就是客户端可见的失败信号。
    """
    monkeypatch.setattr(
        web_file_download,
        "validate_file_download_token",
        lambda _token, **_kwargs: None,
    )
    file_path = tmp_path / "payload.bin"
    file_path.write_bytes(b"persistent-download-body")
    _FakeAgentDownloadServer.file_path = file_path
    monkeypatch.setattr(
        app_web,
        "_resolve_agent_http_base",
        lambda: f"http://127.0.0.1:{fake_agent_server.server_address[1]}",
    )
    handler = _DownloadHandlerStub(command="GET")
    handler.wfile = _BrokenWriteStream()
    second_responses: list[tuple[int, dict]] = []
    handler._write_json = lambda status, payload: second_responses.append((status, payload))

    _SpaStaticHandler._handle_file_download(handler, {"token": "tok"})

    assert handler.status == 200
    assert handler.headers_ended is True
    # 修复语义：连接标记关闭，调用方不再补写第二条响应（基线在此追加 503）。
    assert getattr(handler, "close_connection", False) is True
    assert second_responses == []


def test_download_proxy_unreachable_upstream_still_reports_retryable_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """上游网络级不可达（响应头未写出）仍返回 False，保留回退/503 契约。"""
    probe = ThreadingHTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler)
    unreachable_port = probe.server_address[1]
    probe.server_close()
    monkeypatch.setattr(
        app_web,
        "_resolve_agent_http_base",
        lambda: f"http://127.0.0.1:{unreachable_port}",
    )
    handler = _DownloadHandlerStub(command="GET")

    result = _SpaStaticHandler._proxy_file_download(handler, "tok")

    assert result is False
    assert handler.headers_ended is False
    assert getattr(handler, "close_connection", False) is not True


def test_agentos_download_proxy_streams_upstream_body(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """AgentOS 下载分支走流式转发：上游未写完时下游已开始接收。

    上游写出第一段后等待下游确认才继续写第二段——流式实现下客户端在
    上游结束前就能收到数据；整包 ``resp.read()`` 实现会互相等待直至
    客户端读超时（红）。客户端用标准库 ``http.client``（其按
    Content-Length 短读；httpx/h11 对 HTTP/1.0 响应按连接关闭读体，
    与本用例的流式断言语义不兼容）。
    """
    monkeypatch.setattr(app_web, "_uses_agentos_routing", lambda: True)
    part1 = b"A" * 16384
    part2 = b"B" * 16384
    release = threading.Event()
    upstream_requests: list[str] = []

    class StreamingUpstream(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            upstream_requests.append(self.path)
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(len(part1) + len(part2)))
            self.end_headers()
            self.wfile.write(part1)
            self.wfile.flush()
            if not release.wait(timeout=5):
                raise AssertionError("client never received the first streamed chunk")
            self.wfile.write(part2)
            self.wfile.flush()

        def log_message(self, format, *args) -> None:  # noqa: A002
            pass

    (tmp_path / "index.html").write_text("<html>SPA entry</html>", encoding="utf-8")
    upstream = ThreadingHTTPServer(("127.0.0.1", 0), StreamingUpstream)
    upstream.daemon_threads = True
    upstream_thread = threading.Thread(target=upstream.serve_forever, daemon=True)
    upstream_thread.start()
    try:
        class FrontendHandler(_SpaStaticHandler):
            api_target = f"http://127.0.0.1:{upstream.server_address[1]}"

            def log_message(self, format, *args) -> None:  # noqa: A002
                pass

        frontend = ThreadingHTTPServer(
            ("127.0.0.1", 0), partial(FrontendHandler, directory=str(tmp_path))
        )
        frontend.daemon_threads = True
        frontend_thread = threading.Thread(target=frontend.serve_forever, daemon=True)
        frontend_thread.start()
        connection = HTTPConnection("127.0.0.1", frontend.server_address[1], timeout=10)
        try:
            connection.request("GET", "/file-api/download?token=tok&user_id=u1")
            response = connection.getresponse()
            assert response.status == 200
            assert response.getheader("Content-Type") == "application/octet-stream"
            head = response.read(1024)
            release.set()
            tail = response.read()
        finally:
            connection.close()
            frontend.shutdown()
            frontend_thread.join(timeout=5)
            frontend.server_close()
        assert head + tail == part1 + part2
        assert "user_id=u1" in upstream_requests[0]
    finally:
        upstream.shutdown()
        upstream_thread.join(timeout=5)
        upstream.server_close()


def _agentos_streaming_frontend(
    tmp_path: Path, upstream: ThreadingHTTPServer
) -> tuple[ThreadingHTTPServer, threading.Thread]:
    """AgentOS 下载链路端到端台架：真实 `_SpaStaticHandler` + api_target 指向 mock 上游。"""
    (tmp_path / "index.html").write_text("<html>SPA entry</html>", encoding="utf-8")

    class FrontendHandler(_SpaStaticHandler):
        api_target = f"http://127.0.0.1:{upstream.server_address[1]}"

        def log_message(self, format, *args) -> None:  # noqa: A002
            pass

    frontend = ThreadingHTTPServer(
        ("127.0.0.1", 0), partial(FrontendHandler, directory=str(tmp_path))
    )
    frontend.daemon_threads = True
    thread = threading.Thread(target=frontend.serve_forever, daemon=True)
    thread.start()
    return frontend, thread


def test_agentos_download_proxy_mid_stream_upstream_reset_is_observable(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """AgentOS 流式下载中途上游硬断开：失败可观测，且不追加第二条响应。

    基线缺陷：``_proxy_http`` 流式转发分支把 body 中途的
    OSError/HTTPException 静默吞掉——无日志、无 close_connection 标记，与
    同 PR ``_proxy_file_download`` 的修复语义（warning + 截断即失败信号）
    不一致。上游用 SO_LINGER(0) 发 RST 模拟"头已透传后 body 中途断开"
    （干净 EOF 不抛错、走不到该分支）。修复后：记 warning 并标记连接
    关闭；客户端恰好收到已转发的字节，短读可见，无 503 JSON 粘包。
    """
    monkeypatch.setattr(app_web, "_uses_agentos_routing", lambda: True)
    part1 = b"A" * 16384
    release = threading.Event()

    class ResettingUpstream(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(len(part1) + 8))
            self.end_headers()
            self.wfile.write(part1)
            self.wfile.flush()
            assert release.wait(timeout=5), "client never received the streamed chunk"
            # Hard mid-body failure: RST so the gateway's read loop raises
            # instead of treating the truncation as a normal end of stream.
            self.connection.setsockopt(
                socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0)
            )
            self.connection.close()

        def log_message(self, format, *args) -> None:  # noqa: A002
            pass

    upstream = ThreadingHTTPServer(("127.0.0.1", 0), ResettingUpstream)
    upstream.daemon_threads = True
    upstream_thread = threading.Thread(target=upstream.serve_forever, daemon=True)
    upstream_thread.start()
    frontend, frontend_thread = _agentos_streaming_frontend(tmp_path, upstream)
    connection = HTTPConnection("127.0.0.1", frontend.server_address[1], timeout=10)
    try:
        with caplog.at_level(logging.WARNING):
            connection.request("GET", "/file-api/download?token=tok&user_id=u1")
            response = connection.getresponse()
            assert response.status == 200
            head = response.read(1024)
            release.set()
            with pytest.raises(http.client.IncompleteRead) as incomplete:
                response.read()
    finally:
        connection.close()
        frontend.shutdown()
        frontend_thread.join(timeout=5)
        frontend.server_close()
        upstream.shutdown()
        upstream_thread.join(timeout=5)
        upstream.server_close()

    received = head + incomplete.value.partial
    assert received == part1, "client must get exactly the bytes forwarded (no second response)"
    assert any(
        "流式代理中断" in record.getMessage() for record in caplog.records
    ), "mid-stream download failure must be logged"


def test_agentos_download_proxy_upstream_truncation_appends_no_second_response(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """AgentOS 流式下载上游干净截断（EOF）：恰好收到已转发字节，无粘包。

    上游声明 Content-Length 后只写出部分 body 即正常关闭：read1 循环按
    EOF 正常结束，客户端短读可见（IncompleteRead），响应流上不出现第二条
    HTTP 响应——issue #7191 的粘包形态不在该路径复现。守护用例：修复前
    后均应通过。
    """
    monkeypatch.setattr(app_web, "_uses_agentos_routing", lambda: True)
    part1 = b"A" * 16384

    class TruncatingUpstream(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(len(part1) + 8))
            self.end_headers()
            # Write only part of the declared body, then close cleanly (EOF).
            self.wfile.write(part1)
            self.wfile.flush()

        def log_message(self, format, *args) -> None:  # noqa: A002
            pass

    upstream = ThreadingHTTPServer(("127.0.0.1", 0), TruncatingUpstream)
    upstream.daemon_threads = True
    upstream_thread = threading.Thread(target=upstream.serve_forever, daemon=True)
    upstream_thread.start()
    frontend, frontend_thread = _agentos_streaming_frontend(tmp_path, upstream)
    connection = HTTPConnection("127.0.0.1", frontend.server_address[1], timeout=10)
    try:
        connection.request("GET", "/file-api/download?token=tok&user_id=u1")
        response = connection.getresponse()
        assert response.status == 200
        head = response.read(1024)
        with pytest.raises(http.client.IncompleteRead) as incomplete:
            response.read()
    finally:
        connection.close()
        frontend.shutdown()
        frontend_thread.join(timeout=5)
        frontend.server_close()
        upstream.shutdown()
        upstream_thread.join(timeout=5)
        upstream.server_close()

    assert head + incomplete.value.partial == part1


class _LocalDownloadHandlerStub:
    """把真实 ``_serve_verified_local_download`` 绑到记录型 stub 上。"""

    def __init__(self, *, command: str = "GET", headers: dict[str, str] | None = None) -> None:
        self.command = command
        self.headers = headers or {}
        self.wfile = io.BytesIO()
        self.status: int | None = None
        self.response_headers: dict[str, str] = {}
        self.headers_ended = False
        self.json_responses: list[tuple[int, dict]] = []
        self.close_connection = False
        self.logger = logging.getLogger("test-local-download")

    def send_response(self, status: int) -> None:
        self.status = status

    def send_header(self, name: str, value: str) -> None:
        self.response_headers[name] = value

    def end_headers(self) -> None:
        self.headers_ended = True

    def log_error(self, message: str, *args: object) -> None:
        self.logger.warning(message, *args)

    def _write_json(self, status: int, payload: dict) -> None:
        self.json_responses.append((status, payload))

    _serve_verified_local_download = _SpaStaticHandler._serve_verified_local_download
    _apply_raw_file_security_headers = _SpaStaticHandler._apply_raw_file_security_headers
    _DOCUMENT_MIME_TYPES = _SpaStaticHandler._DOCUMENT_MIME_TYPES


def test_local_download_stream_failure_after_headers_appends_no_second_response(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """本地下载流式读盘中途失败：响应头已写出后不得追加第二条响应。

    基线缺陷：``_serve_verified_local_download`` 在 ``end_headers()`` 之后的
    ``open/seek/read`` 抛 OSError 时，最终 except 无条件 ``_write_json(500)``
    ——向已写出 200/206 响应头的流上再写一条 JSON 响应，客户端下载流被
    粘包破坏。修复语义与 ``_proxy_file_download`` 的 ``headers_sent`` 防护
    对齐：标记连接关闭，截断本身即失败信号，不追加第二条响应。
    """
    file_path = tmp_path / "deliverable.bin"
    file_path.write_bytes(b"\x00\x01\x02payload")

    real_open = builtins.open

    def failing_open(file, mode="r", *args, **kwargs):
        if mode == "rb" and str(file) == str(file_path):
            raise OSError("simulated mid-stream read failure")
        return real_open(file, mode, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", failing_open)

    handler = _LocalDownloadHandlerStub(command="GET")
    handler._serve_verified_local_download(str(file_path), inline=False)

    assert handler.status == 200
    assert handler.headers_ended, "the 200 response head must have been written first"
    assert handler.json_responses == [], (
        "a second response must not be appended after headers were sent"
    )
    assert handler.close_connection is True, (
        "the connection must be marked for closure so the truncation is visible"
    )


def test_local_download_header_flush_failure_appends_no_second_response(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """``end_headers()`` 刷写半途失败：不得向半截响应头追加第二条响应。

    ``end_headers()`` 会把缓冲的响应头真正刷到 socket（可能分多次 write），
    客户端断连/BrokenPipe 等会让它在写出部分头部后抛错。若 ``headers_sent``
    在刷写之后才置位，except 分支会误判"响应头尚未写出"而追加一条 500
    JSON——同一 socket 上出现第二条 HTTP 响应。修复语义：只要开始写头就
    置位标记，从此不再追加任何响应。
    """
    file_path = tmp_path / "deliverable.bin"
    file_path.write_bytes(b"\x00\x01\x02payload")

    def failing_end_headers() -> None:
        raise BrokenPipeError("client went away during header flush")

    handler = _LocalDownloadHandlerStub(command="GET")
    handler.end_headers = failing_end_headers
    handler._serve_verified_local_download(str(file_path), inline=False)

    assert handler.status == 200
    assert handler.json_responses == [], (
        "no second response may be appended once the header flush has started"
    )
    assert handler.close_connection is True, (
        "the connection must be marked for closure so the truncation is visible"
    )
