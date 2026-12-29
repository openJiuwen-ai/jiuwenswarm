"""Regression tests for malformed /file-api and malformed static-path requests.

Each case used to raise inside the request handler, escape ``do_GET`` /
``do_POST`` / ``send_head`` and drop the connection without a response (the
client sees an empty reply and the gateway logs a traceback per request).
They must now be answered with a ``400`` JSON body instead.
"""

from __future__ import annotations

import io
import logging
import sys
from pathlib import Path

import pytest

from jiuwenswarm.channels.web import app_web
from jiuwenswarm.channels.web.app_web import _BadRequestError, _SpaStaticHandler


class _FileApiHandlerHarness(_SpaStaticHandler):
    """Bind the real handlers onto a minimal request double.

    ``SimpleHTTPRequestHandler.__init__`` needs a socket/request triad, so the
    constructor is replaced; the file-api helpers only rely on the attributes
    set below.
    """

    workspace_root = Path("/nonexistent")
    agent_teams_root = Path("/nonexistent")
    logs_root = Path("/nonexistent")
    auto_harness_root = Path("/nonexistent")

    def __init__(
        self,
        *,
        project_root: Path,
        path: str,
        command: str = "GET",
        headers: dict[str, str] | None = None,
        body: bytes = b"",
    ) -> None:
        self.project_root = project_root
        self.directory = str(project_root)
        self.command = command
        self.path = path
        self.headers = headers or {}
        self.rfile = io.BytesIO(body)
        self.wfile = io.BytesIO()
        self.logger = logging.getLogger("test-web-file-api")
        # 不要叫 ``responses``：那会遮蔽 BaseHTTPRequestHandler.responses
        # （状态码 -> 报文 的类属性字典），让走到 send_error() 的分支变成
        # IndexError 而掩盖真实错误。
        self.sent_responses: list[tuple[int, dict | None]] = []

    def send_response(self, status: int) -> None:
        self.sent_responses.append((status, None))

    def send_header(self, name: str, value: str) -> None:
        return None

    def end_headers(self) -> None:
        return None

    def _write_json(self, status: int, payload: dict) -> None:
        self.sent_responses.append((status, payload))


def _make_handler(tmp_path: Path, path: str, **kwargs) -> _FileApiHandlerHarness:
    # Every allowed root must be an absolute path on the same drive, otherwise
    # ``_is_path_under_allowed_root`` mixes roots and ``os.path.commonpath``
    # raises ValueError (which the real class catches and reports as denied).
    root = tmp_path.resolve()
    _FileApiHandlerHarness.workspace_root = root
    _FileApiHandlerHarness.agent_teams_root = (root / ".agent_teams").resolve()
    _FileApiHandlerHarness.logs_root = (root / ".logs").resolve()
    _FileApiHandlerHarness.auto_harness_root = (root / "auto-harness").resolve()
    _FileApiHandlerHarness.organizations_root = (root / ".organizations").resolve()
    return _FileApiHandlerHarness(project_root=tmp_path, path=path, **kwargs)


def _last(handler: _FileApiHandlerHarness) -> tuple[int, dict | None]:
    assert handler.sent_responses, "handler produced no response"
    return handler.sent_responses[-1]


def test_resolve_project_path_rejects_embedded_nul(tmp_path: Path) -> None:
    handler = _make_handler(tmp_path, "/file-api/list-files")
    with pytest.raises(_BadRequestError) as excinfo:
        handler._resolve_project_path("bad\x00name")
    assert str(excinfo.value) == "invalid_path"


def test_resolve_project_path_rejects_nul_without_resolve_raising(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """NUL 判定不能依赖 ``resolve()``：Windows 各 Python 版本行为不一致。"""
    monkeypatch.setattr(Path, "resolve", lambda self, strict=False: self)
    handler = _make_handler(tmp_path, "/file-api/list-files")
    with pytest.raises(_BadRequestError):
        handler._resolve_project_path("bad\x00name")


def test_parse_content_length_variants() -> None:
    handler = _FileApiHandlerHarness(project_root=Path("/tmp"), path="/")
    assert handler._parse_content_length() == 0
    handler.headers = {"Content-Length": "12"}
    assert handler._parse_content_length() == 12
    handler.headers = {"Content-Length": "abc"}
    with pytest.raises(_BadRequestError) as excinfo:
        handler._parse_content_length()
    assert str(excinfo.value) == "invalid_content_length"


def test_read_request_body_rejects_invalid_content_length() -> None:
    handler = _FileApiHandlerHarness(
        project_root=Path("/tmp"),
        path="/file-api/skills/upload-temp",
        command="POST",
        headers={"Content-Length": "not-a-number"},
    )
    with pytest.raises(_BadRequestError):
        handler._read_request_body()


def test_file_api_get_nul_path_returns_400(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(app_web, "_uses_agentos_routing", lambda: False)
    handler = _make_handler(tmp_path, "/file-api/list-files?dir=bad%00dir")

    handler.do_GET()

    status, payload = _last(handler)
    assert status == 400
    assert payload == {"error": "invalid_path"}


def test_file_api_get_unknown_encoding_returns_400(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(app_web, "_uses_agentos_routing", lambda: False)
    (tmp_path / "note.md").write_text("hello", encoding="utf-8")
    handler = _make_handler(tmp_path, "/file-api/file-content?path=note.md&encoding=not-a-codec")

    handler.do_GET()

    status, payload = _last(handler)
    assert status == 400
    assert payload is not None and payload["error"] == "invalid_encoding"


def test_file_api_get_undecodable_content_returns_400(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(app_web, "_uses_agentos_routing", lambda: False)
    (tmp_path / "note.md").write_bytes(b"\xff\xfe\x00binary")
    handler = _make_handler(tmp_path, "/file-api/file-content?path=note.md&encoding=ascii")

    handler.do_GET()

    status, payload = _last(handler)
    assert status == 400
    assert payload is not None and payload["error"] == "invalid_encoding"


def test_file_api_get_valid_encoding_returns_200(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(app_web, "_uses_agentos_routing", lambda: False)
    (tmp_path / "note.md").write_text("hello", encoding="utf-8")
    handler = _make_handler(tmp_path, "/file-api/file-content?path=note.md&encoding=utf-8")

    handler.do_GET()

    status, _payload = _last(handler)
    assert status == 200


def test_file_api_get_auto_undecodable_returns_500(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """encoding=auto 且探测与全部 CJK 回退失败 → 500 而不是断连。

    回归：_decode_bytes_auto 曾在 except 块外引用 decode_exc（Python 在
    except 块结束自动删除该变量），此路径抛 UnboundLocalError，handler
    无响应、连接直接断开（客户端收到空回复 + 网关 traceback）。
    """
    monkeypatch.setattr(app_web, "_uses_agentos_routing", lambda: False)
    data = b"\x9e\x1b\xfa\xf7\x8e\xc6\x00\n" * 20
    for enc in ("utf-8", "gbk", "gb2312", "big5", "shift_jis", "euc_kr"):
        with pytest.raises(UnicodeDecodeError):
            data.decode(enc)
    (tmp_path / "note.md").write_bytes(data)
    handler = _make_handler(tmp_path, "/file-api/file-content?path=note.md&encoding=auto")

    handler.do_GET()

    status, payload = _last(handler)
    assert status == 500
    assert payload is not None
    assert payload["error"] == "Unable to decode file with any known encoding"


def test_file_api_post_invalid_content_length_returns_400(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(app_web, "_uses_agentos_routing", lambda: False)
    handler = _make_handler(
        tmp_path,
        "/file-api/ws-debug-config",
        command="POST",
        headers={"Content-Length": "abc"},
    )

    handler.do_POST()

    status, payload = _last(handler)
    assert status == 400
    assert payload == {"error": "invalid_content_length"}


def test_file_api_post_valid_ws_debug_config_returns_200(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(app_web, "_uses_agentos_routing", lambda: False)
    body = b'{"wsDisableCompress": true}'
    handler = _make_handler(
        tmp_path,
        "/file-api/ws-debug-config",
        command="POST",
        headers={"Content-Length": str(len(body))},
        body=body,
    )

    handler.do_POST()

    status, _payload = _last(handler)
    assert status == 200


@pytest.mark.parametrize(
    "body",
    [pytest.param(b"\xff", id="invalid-utf8"), pytest.param(b"[]", id="json-array"), pytest.param(b"null", id="json-null")],
)
def test_file_api_post_ws_debug_config_malformed_body_returns_400(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, body: bytes
) -> None:
    """非法 UTF-8 与非对象 JSON 原先抛 UnicodeDecodeError/AttributeError 逃出 do_POST。"""
    monkeypatch.setattr(app_web, "_uses_agentos_routing", lambda: False)
    handler = _make_handler(
        tmp_path,
        "/file-api/ws-debug-config",
        command="POST",
        headers={"Content-Length": str(len(body))},
        body=body,
    )

    handler.do_POST()

    assert _last(handler) == (400, {"error": "invalid_json"})


@pytest.mark.parametrize(
    "body",
    [pytest.param(b"\xff", id="invalid-utf8"), pytest.param(b"[]", id="json-array"), pytest.param(b"null", id="json-null")],
)
def test_file_api_post_file_content_malformed_body_returns_400(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, body: bytes
) -> None:
    """file-content POST 的畸形 JSON 必须返回 400，而不是断连。"""
    monkeypatch.setattr(app_web, "_uses_agentos_routing", lambda: False)
    handler = _make_handler(
        tmp_path,
        "/file-api/file-content",
        command="POST",
        headers={"Content-Length": str(len(body))},
        body=body,
    )

    handler.do_POST()

    assert _last(handler) == (400, {"error": "invalid_json"})


def test_send_head_embedded_nul_returns_400(tmp_path: Path) -> None:
    """``/%00`` must not escape ``send_head``.

    ``handle_one_request`` only catches ``TimeoutError``; a ``ValueError`` from
    ``Path.resolve()`` / ``os.path.commonpath`` reaches ``socketserver``'s error
    handler and the connection is closed with no HTTP response at all. NUL is
    rejected explicitly because ``resolve()`` only raises on POSIX.
    """
    handler = _make_handler(tmp_path, "/%00")

    assert handler.send_head() is None
    assert _last(handler) == (400, {"error": "invalid_path"})


def test_send_head_nul_rejected_even_when_resolve_does_not_raise(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """不能依赖 ``Path.resolve()`` 抛异常：Windows 各 Python 版本行为不一致。

    3.11 在 NUL 处静默截断、3.13 原样返回含 NUL 的路径，只有 POSIX 一定抛
    ValueError。把 resolve 打桩成不抛异常后，NUL 仍必须被挡成 400。
    """
    monkeypatch.setattr(Path, "resolve", lambda self, strict=False: self)
    handler = _make_handler(tmp_path, "/%00")

    assert handler.send_head() is None
    assert _last(handler) == (400, {"error": "invalid_path"})


@pytest.mark.skipif(sys.platform != "win32", reason="cross-drive paths only exist on Windows")
def test_send_head_cross_drive_path_returns_400(tmp_path: Path) -> None:
    """``/D:/x`` resolves onto another drive, so ``commonpath`` raises ValueError."""
    handler = _make_handler(tmp_path, "/D:/x")

    assert handler.send_head() is None
    assert _last(handler) == (400, {"error": "invalid_path"})


def test_send_head_clean_path_is_untouched(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A well-formed path must still fall through to the static branch, unguarded."""

    def _stub(_self):
        return io.BytesIO()

    monkeypatch.setattr(app_web.SimpleHTTPRequestHandler, "send_head", _stub)
    (tmp_path / "note.md").write_text("hi", encoding="utf-8")
    handler = _make_handler(tmp_path, "/note.md")

    assert handler.send_head() is not None
    assert handler.sent_responses == []


def test_harness_does_not_shadow_base_response_table() -> None:
    """``responses`` 必须仍是 BaseHTTPRequestHandler 的状态码表。

    测试桩曾用 ``self.responses = []`` 遮蔽它，使 send_error() 分支炸
    IndexError 而掩盖真实错误。
    """
    handler = _FileApiHandlerHarness(project_root=Path("/tmp"), path="/")
    assert isinstance(handler.responses, dict)
    assert handler.responses is _SpaStaticHandler.responses
    assert handler.sent_responses == []


def test_file_api_post_cross_site_rejected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Sec-Fetch-Site: cross-site must not reach mutating /file-api handlers."""
    monkeypatch.setattr(app_web, "_uses_agentos_routing", lambda: False)
    called = {"create": False}

    def _boom(self) -> None:  # noqa: ANN001
        called["create"] = True
        raise AssertionError("create-from-knowledge must not run for cross-site")

    monkeypatch.setattr(
        _SpaStaticHandler,
        "_handle_skills_create_from_knowledge",
        _boom,
    )
    handler = _make_handler(
        tmp_path,
        "/file-api/skills/create-from-knowledge",
        command="POST",
        headers={"Sec-Fetch-Site": "cross-site", "Content-Length": "2"},
        body=b"{}",
    )
    from urllib.parse import urlparse

    handler._handle_file_api_post(urlparse(handler.path))
    status, payload = _last(handler)
    assert status == 403
    assert payload == {"error": "forbidden_origin"}
    assert called["create"] is False


def test_file_api_post_same_origin_not_blocked_by_fetch_site(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """same-origin Sec-Fetch-Site must still reach the route handler."""
    monkeypatch.setattr(app_web, "_uses_agentos_routing", lambda: False)
    called = {"n": 0}

    def _ok(self) -> None:  # noqa: ANN001
        called["n"] += 1
        self._write_json(200, {"ok": True})

    monkeypatch.setattr(
        _SpaStaticHandler,
        "_handle_skills_create_from_knowledge",
        _ok,
    )
    handler = _make_handler(
        tmp_path,
        "/file-api/skills/create-from-knowledge",
        command="POST",
        headers={"Sec-Fetch-Site": "same-origin", "Content-Length": "2"},
        body=b"{}",
    )
    from urllib.parse import urlparse

    handler._handle_file_api_post(urlparse(handler.path))
    status, payload = _last(handler)
    assert status == 200
    assert payload == {"ok": True}
    assert called["n"] == 1


def test_file_api_post_missing_fetch_site_still_allowed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Non-browser clients omit Sec-Fetch-Site; keep existing behavior."""
    monkeypatch.setattr(app_web, "_uses_agentos_routing", lambda: False)
    called = {"n": 0}

    def _ok(self) -> None:  # noqa: ANN001
        called["n"] += 1
        self._write_json(200, {"ok": True})

    monkeypatch.setattr(
        _SpaStaticHandler,
        "_handle_skills_create_from_knowledge",
        _ok,
    )
    handler = _make_handler(
        tmp_path,
        "/file-api/skills/create-from-knowledge",
        command="POST",
        headers={"Content-Length": "2"},
        body=b"{}",
    )
    from urllib.parse import urlparse

    handler._handle_file_api_post(urlparse(handler.path))
    status, payload = _last(handler)
    assert status == 200
    assert called["n"] == 1


def test_get_user_workspace_dir_returns_canonical_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``JIUWENSWARM_DATA_DIR`` 带 ``..`` 段时必须返回 canonical 形态。

    file-api allowlist 的根（auto-harness/.organizations）从该目录派生，并与
    ``Path.resolve()`` 后的 target 做词法比对：根若不 canonical，数据目录里的
    符号链接段、``..`` 段或 Windows 盘符大小写都会让比对失败，好端端的文件
    被 fail-closed 403。``..`` 段在这里等价替代符号链接段——两者对 resolve()
    的效果相同（都能展开），且不需要平台特权。
    """
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(tmp_path / "sub" / ".." / "data"))
    assert str(app_web._get_user_workspace_dir()) == str(data.resolve())


@pytest.mark.skipif(sys.platform != "win32", reason="Windows 盘符大小写形态")
def test_get_user_workspace_dir_normalizes_drive_letter_case(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """小写盘符的环境变量（``d:/data``）必须归一成文件系统的实际大小写。"""
    configured = str(tmp_path)
    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", configured[0].lower() + configured[1:])
    assert str(app_web._get_user_workspace_dir()) == str(tmp_path.resolve())


def test_get_user_workspace_dir_survives_resolve_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """resolve() 抛 OSError/RuntimeError 时降级词法归一，启动不崩。

    Windows 上不可访问的网络/映射盘、损坏 junction 会让 resolve 抛 OSError，
    符号链接循环抛 RuntimeError——若无守卫，整个 web 通道初始化直接异常，
    影响面比原 403 缺陷更大。守卫回退 ``os.path.abspath``（至少消 ``..`` 段）
    并记 warning；剩余非 canonical 形态退回旧行为（fail-closed 403）。
    """
    import os

    def _raise(self, strict: bool = False) -> Path:
        raise OSError("unreachable network drive")

    monkeypatch.setattr(Path, "resolve", _raise)
    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(tmp_path / "sub" / ".." / "data"))

    with caplog.at_level(logging.WARNING, logger="jiuwenswarm.channels.web.app_web"):
        result = app_web._get_user_workspace_dir()

    assert ".." not in result.parts
    assert result == Path(os.path.abspath(tmp_path / "sub" / ".." / "data"))
    assert any("falling back to lexical normalization" in r.message for r in caplog.records)


def test_file_api_reaches_roots_derived_from_noncanonical_data_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """数据目录带 ``..`` 段时，auto-harness/.organizations 文件仍可经 file-api 访问。

    根集合按 main() 的派生方式从环境变量现场推导（workspace/agent_teams/logs
    自带 resolve，auto-harness/.organizations 从类体 ``project_root`` 派生），
    复现"target 先 resolve 而根保持词法形态"的不对称。
    """
    monkeypatch.setattr(app_web, "_uses_agentos_routing", lambda: False)
    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(tmp_path / "sub" / ".." / "data"))
    data_root = app_web._get_user_workspace_dir()
    monkeypatch.setattr(
        _FileApiHandlerHarness,
        "workspace_root",
        (app_web._profile_data_root() / "agent").resolve(),
    )
    monkeypatch.setattr(
        _FileApiHandlerHarness, "agent_teams_root", app_web._get_agent_teams_root()
    )
    monkeypatch.setattr(_FileApiHandlerHarness, "logs_root", app_web._get_logs_dir().resolve())
    monkeypatch.setattr(_FileApiHandlerHarness, "auto_harness_root", data_root / "auto-harness")
    monkeypatch.setattr(_FileApiHandlerHarness, "organizations_root", data_root / ".organizations")

    for subdir in ("auto-harness", ".organizations"):
        family = data_root / subdir
        family.mkdir(parents=True, exist_ok=True)
        (family / "note.md").write_text("# ok", encoding="utf-8")
        handler = _FileApiHandlerHarness(
            project_root=data_root,
            path=f"/file-api/list-markdown?dir={subdir}",
        )

        handler.do_GET()

        status, payload = _last(handler)
        assert status == 200, (subdir, payload)
        assert payload is not None
        assert [item["name"] for item in payload["files"]] == ["note.md"]
